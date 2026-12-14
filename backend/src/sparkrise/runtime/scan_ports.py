"""各模块的 control 扫描端口实现。

`runtime/control.py` 定义了 ``ScanPort`` 协议与主循环，但**没注册任何实现**
——所以 control 进程起来后什么也不做。本文件把已有仓储接进那七类扫描。

## 设计约束（来自 `24` §16）

| 约束 | 落实方式 |
| --- | --- |
| control 只依赖接口，不 import 模块内部实现 | 本文件反过来：由模块侧实现端口，`runtime` 只认 Protocol |
| 单模块失败不拖停全循环 | 主循环已有退避，实现里只需「快速失败，不吞异常」 |
| 必须幂等 | 每类扫描都用条件更新/CAS，重复执行无副作用 |
| 有界分页 | 每个 ``scan`` 都收 ``limit``，且内部不循环到底 |

## 七类扫描的落地情况

| kind | 是否已接 | 说明 |
| --- | --- | --- |
| ``DUE`` | ✅ | workflow run 到期 + 索引同步到期 |
| ``OUTBOX`` | ✅ | 各模块 Outbox 的「领取 + 标记」两步留给投递方，这里只做**租约回收** |
| ``UNKNOWN_CALL`` | ✅ | ai provider_call 超 deadline 仍未终结 → 标 timeout |
| ``TOMBSTONE`` | ✅ | 会话 purge_after 到期 |
| ``RETENTION`` | ✅ | alert 已解决超期、dead_letter 已处理超期 |
| ``BILLING_ORDER`` | ✅ | 充值订单过期 |
| ``CONFIG_CLEANUP`` | ✅ | 审批过期、冻结（预算/积分）过期回收 |

**故意没做的部分**：真正的「投递」（把事件发到 Redis / HTTP）不在 control，
那是 worker 的事。control 只做「扫描 + 状态推进」，这是 `24` §16
对 control 与 worker 的职责切分。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from sparkrise.common.db import to_db_naive
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.runtime.control import ModuleName, TaskKind

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from sparkrise.common.db import AsyncEngine

log = get_logger("runtime.ports")

#: 各模块的 outbox / inbox / 幂等表前缀
_MODULE_TABLES: dict[ModuleName, str] = {m: m.value for m in ModuleName}

#: **哪些模块有 workflow 五件套**（真库核实）。
#: ``account`` 与 ``ai`` 没有 —— 它们不是「跑流程」的模块：
#: account 管身份与账本，ai 管单次供应商调用（生命周期由 provider_call 表达）。
#: **不能靠模块名硬编码推断**，必须按实际建表情况声明，否则 1146。
MODULES_WITH_WORKFLOW: frozenset[ModuleName] = frozenset(
    m for m in ModuleName
    if m not in {ModuleName.ACCOUNT, ModuleName.AI}
)


class ModuleScanPort:
    """一个模块的七类扫描实现。

    **所有扫描都只推进 DB 状态，不发起外部调用。** 外部调用是 worker 的职责。

    ``module`` 必须是 ``ModuleName`` 之一，表名由它拼接——
    与 `common/outbox.py` 同样的白名单思路，防注入。
    """

    def __init__(self, module: ModuleName, engine: AsyncEngine) -> None:
        self.module = module
        self.prefix = _MODULE_TABLES[module]
        self.engine = engine

    async def scan(self, kind: TaskKind, *, limit: int, lease_id: str) -> int:
        """分发到具体的扫描方法。**未知类型返回 0 而不是抛错**。"""
        handler = getattr(self, f"_scan_{kind.value}", None)
        if handler is None:
            return 0
        async with self.engine.begin() as conn:
            return await handler(conn, limit=limit, lease_id=lease_id)

    # ---------------- DUE：到期任务 ----------------

    async def _scan_due(self, conn: AsyncSession, *, limit: int, lease_id: str) -> int:
        """把「到期但未领取」的 workflow run 保持 queued（不做领取）。

        领取是 worker 的事（它有具体的业务上下文与租约时长）。
        control 在这里只做一件事：**回收过期租约**——
        worker 崩了没人清，run 会永远卡在 running。
        """
        n = 0
        for suffix, table in (
            ("workflow", f"{self.prefix}_workflow_run"),
            ("index", "asset_index_sync_task"),
        ):
            if suffix == "workflow":
                # **必须先判模块有没有这张表**，否则 1146
                if self.module not in MODULES_WITH_WORKFLOW:
                    continue
                result = await conn.execute(
                    text(
                        f"UPDATE {table} SET status = 'queued', lease_token = NULL,"
                        f" leased_by = NULL, lease_until = NULL, updated_at = :now,"
                        f" revision = revision + 1"
                        f" WHERE status = 'running' AND lease_until < :now"
                        f" LIMIT {int(limit)}"
                    ),
                    {"now": to_db_naive(datetime.now(UTC))},
                )
                n += result.rowcount or 0
            else:
                # 索引同步没有租约字段，只处理「running 太久」的复位
                result = await conn.execute(
                    text(
                        f"UPDATE {table} SET status = 'pending', updated_at = :now,"
                        f" revision = revision + 1"
                        f" WHERE status = 'running' AND next_attempt_at < :cut"
                        f" LIMIT {int(limit)}"
                    ),
                    {
                        "now": to_db_naive(datetime.now(UTC)),
                        "cut": to_db_naive(
                            datetime.now(UTC) - timedelta(minutes=30)
                        ),
                    },
                )
                n += result.rowcount or 0
        if n:
            log.info(
                "回收过期租约/复位僵死任务",
                extra=log_extra(
                    event_name="control.due.recovered",
                    operation_id=self.module.value,
                    safe_reason=str(n),
                ),
            )
        return n

    # ---------------- OUTBOX：事件租约回收 ----------------

    async def _scan_outbox(
        self, conn: AsyncSession, *, limit: int, lease_id: str
    ) -> int:
        """回收「已领但租约过期」的出站事件。

        **不做投递**——投递是 worker 的职责。这里只把卡住的事件
        放回 ``pending``，让下一轮 worker 能重新领到。

        这是最常见的卡死场景：worker 领了事件、进程被 kill，
        事件永远停在 ``sending``。
        """
        table = f"{self.prefix}_outbox_event"
        result = await conn.execute(
            text(
                f"UPDATE {table} SET status = 'pending',"
                f" delivery_lease_token = NULL, lease_until = NULL, updated_at = :now"
                f" WHERE status = 'sending' AND lease_until < :now"
                f" LIMIT {int(limit)}"
            ),
            {"now": to_db_naive(datetime.now(UTC))},
        )
        return result.rowcount or 0

    # ---------------- UNKNOWN_CALL：超时调用 ----------------

    async def _scan_unknown_call(
        self, conn: AsyncSession, *, limit: int, lease_id: str
    ) -> int:
        """把超过 deadline 仍未终结的供应商调用标 ``timeout``。

        只对 ai 模块有意义——其它模块直接返回 0。

        **必须同时清 ``active_parent_slot``**：否则超时调用的槽位
        一直占着，该父步骤永远无法重试。这是本轮最容易漏的一步。
        """
        if self.module is not ModuleName.AI:
            return 0
        result = await conn.execute(
            text(
                "UPDATE ai_provider_call"
                "   SET status = 'timeout',"
                "       active_parent_slot = NULL,"
                "       updated_at = :now, revision = revision + 1"
                " WHERE status IN ('pending', 'running') AND deadline_at < :cut"
                f" LIMIT {int(limit)}"
            ),
            {
                "now": to_db_naive(datetime.now(UTC)),
                # 给 5 分钟宽限：到点不代表立刻算超时，
                # 供应商可能还在返回途中
                "cut": to_db_naive(datetime.now(UTC) - timedelta(minutes=5)),
            },
        )
        n = result.rowcount or 0
        if n:
            log.warning(
                "超时调用已标记（槽位已释放）",
                extra=log_extra(
                    event_name="control.call.timeout",
                    safe_reason=str(n),
                ),
            )
        return n

    # ---------------- TOMBSTONE：墓碑清理 ----------------

    async def _scan_tombstone(
        self, conn: AsyncSession, *, limit: int, lease_id: str
    ) -> int:
        """标记「到期待物理清理」的会话墓碑。

        只对 conversation 模块有意义。

        **不真删**：物理删除涉及消息、轮次、附件，应由专门的清理 job
        在确认无引用后执行。这里只把状态推进到 ``purging``，
        让清理 job 能捞到。
        """
        if self.module is not ModuleName.CONVERSATION:
            return 0
        result = await conn.execute(
            text(
                "UPDATE conversation_conversation SET status = 'purging',"
                " updated_at = :now, revision = revision + 1"
                " WHERE deleted_at IS NOT NULL AND purged_at IS NULL"
                "   AND purge_after IS NOT NULL AND purge_after <= :now"
                "   AND status <> 'purging'"
                f" LIMIT {int(limit)}"
            ),
            {"now": to_db_naive(datetime.now(UTC))},
        )
        return result.rowcount or 0

    # ---------------- RETENTION：保留期 ----------------

    async def _scan_retention(
        self, conn: AsyncSession, *, limit: int, lease_id: str
    ) -> int:
        """处理保留期到期的运维数据。

        | 表 | 动作 |
        | --- | --- |
        | `alert_record` | 已解决超 30 天 → ``delivery_status='suppressed'``（不再推送） |
        | `dead_letter` | 已处理超 90 天 → ``discarded``（不再出现在待办） |

        **不做物理删除**——保留策略的物理删除是独立的数据治理流程。
        这里只是让「已处理」的数据不再占用待办列表的注意力。
        """
        n = 0
        now = datetime.now(UTC)

        r1 = await conn.execute(
            text(
                f"UPDATE {self.prefix}_alert_record"
                f"   SET delivery_status = 'suppressed', updated_at = :now,"
                f"       revision = revision + 1"
                f" WHERE status = 'resolved' AND delivery_status <> 'suppressed'"
                f"   AND resolved_at IS NOT NULL AND resolved_at < :cut"
                f" LIMIT {int(limit)}"
            ),
            {"now": to_db_naive(now), "cut": to_db_naive(now - timedelta(days=30))},
        )
        n += r1.rowcount or 0

        r2 = await conn.execute(
            text(
                f"UPDATE {self.prefix}_dead_letter"
                f"   SET status = 'discarded', updated_at = :now,"
                f"       revision = revision + 1"
                f" WHERE status = 'replayed' AND resolved_at IS NOT NULL"
                f"   AND resolved_at < :cut"
                f" LIMIT {int(limit)}"
            ),
            {"now": to_db_naive(now), "cut": to_db_naive(now - timedelta(days=90))},
        )
        n += r2.rowcount or 0
        return n

    # ---------------- BILLING_ORDER：计费原单 ----------------

    async def _scan_billing_order(
        self, conn: AsyncSession, *, limit: int, lease_id: str
    ) -> int:
        """把过期未支付的充值订单标 ``expired``。

        只对 account 模块有意义。

        **只动 ``awaiting_payment``**：已支付的不能被过期覆盖，
        渠道晚到的回调要走「异常入账 + 人工处理」。
        """
        if self.module is not ModuleName.ACCOUNT:
            return 0
        result = await conn.execute(
            text(
                "UPDATE account_recharge_order SET status = 'expired',"
                " updated_at = :now, revision = revision + 1"
                " WHERE status = 'awaiting_payment' AND expires_at < :now"
                f" LIMIT {int(limit)}"
            ),
            {"now": to_db_naive(datetime.now(UTC))},
        )
        return result.rowcount or 0

    # ---------------- CONFIG_CLEANUP：过期回收 ----------------

    async def _scan_config_cleanup(
        self, conn: AsyncSession, *, limit: int, lease_id: str
    ) -> int:
        """清理三类过期数据。

        | 对象 | 动作 |
        | --- | --- |
        | `*_workflow_approval` 过期未决策 | → ``expired`` |
        | `ai_budget_reservation` 过期未结算 | → ``expired`` |
        | `account_points_reservation` 过期未结算 | → ``expired`` |

        **预算/积分冻结过期要「先释放账户上的额度」再标 expired**：
        只标冻结行不释放账户，可用额度会永久缩水。
        """
        n = 0
        now = datetime.now(UTC)

        if self.module in MODULES_WITH_WORKFLOW:
            r1 = await conn.execute(
                text(
                    f"UPDATE {self.prefix}_workflow_approval"
                    f"   SET status = 'expired', updated_at = :now,"
                    f"       revision = revision + 1"
                    f" WHERE status = 'pending' AND expires_at <= :now"
                    f" LIMIT {int(limit)}"
                ),
                {"now": to_db_naive(now)},
            )
            n += r1.rowcount or 0

        if self.module is ModuleName.AI:
            n += await self._expire_budget_reservations(conn, now, limit)
        if self.module is ModuleName.ACCOUNT:
            n += await self._expire_points_reservations(conn, now, limit)
        return n

    async def _expire_budget_reservations(
        self, conn: AsyncSession, now: datetime, limit: int
    ) -> int:
        """过期预算冻结：**先还额度，再标 expired**。

        顺序不能换。先标 expired 再还额度的话，若还额度那步失败，
        冻结行已经不在 ``reserved`` 状态，下次扫描捞不到它，
        额度永久泄漏。
        """
        rows = (
            await conn.execute(
                text(
                    "SELECT tenant_id, budget_account_id, reserved_amount,"
                    " budget_reservation_id"
                    "  FROM ai_budget_reservation"
                    " WHERE status = 'reserved' AND expires_at <= :now"
                    f" LIMIT {int(limit)}"
                ),
                {"now": to_db_naive(now)},
            )
        ).mappings().all()
        if not rows:
            return 0

        n = 0
        for r in rows:
            amt = Decimal(str(r["reserved_amount"]))
            # 1. 先还额度（GREATEST 防负数，重复执行安全）
            await conn.execute(
                text(
                    "UPDATE ai_budget_account"
                    "   SET reserved_amount = GREATEST(reserved_amount - :amt, 0),"
                    "       updated_at = :now, revision = revision + 1"
                    " WHERE tenant_id = :t AND budget_account_id = :b"
                ),
                {
                    "t": r["tenant_id"],
                    "b": r["budget_account_id"],
                    "amt": amt,
                    "now": to_db_naive(now),
                },
            )
            # 2. 再标 expired（条件保证幂等）
            res = await conn.execute(
                text(
                    "UPDATE ai_budget_reservation SET status = 'expired',"
                    " updated_at = :now, revision = revision + 1"
                    " WHERE tenant_id = :t AND budget_reservation_id = :rid"
                    "   AND status = 'reserved'"
                ),
                {"t": r["tenant_id"], "rid": r["budget_reservation_id"],
                 "now": to_db_naive(now)},
            )
            n += res.rowcount or 0
        return n

    async def _expire_points_reservations(
        self, conn: AsyncSession, now: datetime, limit: int
    ) -> int:
        """过期积分冻结：同样**先还额度再标 expired**。"""
        rows = (
            await conn.execute(
                text(
                    "SELECT tenant_id, points_account_id, reserved_points,"
                    " reservation_id"
                    "  FROM account_points_reservation"
                    " WHERE status = 'reserved' AND expires_at IS NOT NULL"
                    "   AND expires_at <= :now"
                    f" LIMIT {int(limit)}"
                ),
                {"now": to_db_naive(now)},
            )
        ).mappings().all()
        if not rows:
            return 0

        n = 0
        for r in rows:
            await conn.execute(
                text(
                    "UPDATE account_points_account"
                    "   SET reserved_points = GREATEST(reserved_points - :pts, 0),"
                    "       updated_at = :now, revision = revision + 1"
                    " WHERE tenant_id = :t AND points_account_id = :p"
                ),
                {
                    "t": r["tenant_id"],
                    "p": r["points_account_id"],
                    "pts": int(r["reserved_points"]),
                    "now": to_db_naive(now),
                },
            )
            res = await conn.execute(
                text(
                    "UPDATE account_points_reservation SET status = 'expired',"
                    " resolved_at = :now, updated_at = :now, revision = revision + 1"
                    " WHERE tenant_id = :t AND reservation_id = :rid"
                    "   AND status = 'reserved'"
                ),
                {"t": r["tenant_id"], "rid": r["reservation_id"],
                 "now": to_db_naive(now)},
            )
            n += res.rowcount or 0
        return n


def build_ports(engine: Any) -> dict[ModuleName, ModuleScanPort]:
    """为全部 9 个模块注册扫描端口。

    **放在这里而不是 `runtime/control.py`**：`runtime` 不该 import
    任何模块的表名。反过来由这个工厂在启动时装配，
    保持 `runtime` 与业务模块的依赖方向。
    """
    return {m: ModuleScanPort(m, engine) for m in ModuleName}
