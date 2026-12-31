"""account 模块剩余业务仓储：积分账 / 现金账 / 工作空间 / 通知 / 策略 / 运维操作。

依据（真库反查 2026-12-11）：

| 表 | 角色 | 关键约束 |
| --- | --- | --- |
| ``account_points_account`` | 积分余额 | ``uk (tenant, scope_kind, scope_key)`` |
| ``account_points_reservation`` | 积分冻结 | ``uk (tenant, owner_service, owner_run_id)`` + ``uk (tenant, command_id)`` |
| ``account_billing_record`` | 积分流水（**追加**） | ``uk (tenant, command_id)`` + ``uk (tenant, origin_bill_id, refund_kind)`` |
| ``account_cash_entry`` | 现金流水（**纯追加，无 revision**） | ``uk (merchant_ref, external_transaction_id)`` |
| ``account_recharge_order`` | 充值订单 | ``uk (tenant, creation_command_id)`` |
| ``account_workspace`` | 工作空间 | ``uk (legacy_project_id)`` |
| ``account_notification`` | 站内通知 | ``uk (tenant, account_id, source_service, source_event_id)`` |
| ``account_business_policy`` | 业务策略 | ``uk (scope_key, policy_key, version_no)`` + ``uk (scope_key, active_key)`` |
| ``account_admin_operation`` | 运维操作 | ``uk (command_id)`` + ``uk (requester, idempotency_key)`` |
| ``account_membership_scope`` | 成员资源授权 | ``uk (tenant, membership_id, resource_type, resource_id)`` |
| ``account_platform_operator`` | 平台运营身份 | ``uk (oidc_issuer, oidc_subject)`` |

## 五个核心设计

### 1. 积分账只有两层（total / reserved），**没有 spent**

```
total_points      总积分（含已用，只增不减，退款才加回）
reserved_points   冻结中的积分
可用 = total - reserved
```

与 ai 的现金账（limit/spent/reserved 三层）**不同**：积分的「已用」
不单独记，靠 `billing_record` 流水累加得出。

**为什么**：积分不是真金白银，余额由流水推导即可；
而现金必须有三层，因为「限额」是外部约定的概念，不能靠流水推。

### 2. ``account_cash_entry`` **没有 revision / updated_at**

真库反查确认：这张表只有 `created_at`，**没有 `updated_at` 也没有 `revision`**。

它是**纯追加账本**——一旦写入永不修改。任何「改现金流水」的需求
都必须用一条反向分录（`origin_entry_id` 指向原分录）实现。

这与 `distribution_credential_version` 属同类陷阱：**不能套用 CAS 基类**。

### 3. 积分冻结的两个唯一键

| 唯一键 | 防什么 |
| --- | --- |
| ``(tenant, owner_service, owner_run_id)`` | **同一 run 只能冻一次** —— 重试不能重复冻结 |
| ``(tenant, command_id)`` | 我方命令重复 |

第一个是关键：`production_generate_task` 重试时若再冻一次，
同一个生成任务就扣两份积分。

### 4. 流水用「增量 + 余额快照」双记录

``account_billing_record.change_points`` 是增量（负数=扣），
``balance_after`` 是**写入那一刻的余额**。

**为什么两个都要**：
- 只有增量 → 查余额要全表累加，慢且容易算错
- 只有余额 → 无法解释「为什么变了」

两个都有时，可用 ``balance_after`` 校验增量链是否连续（防并发漏写）。

### 5. 退款用 ``(origin_bill_id, refund_kind)`` 唯一

``uk (tenant, origin_bill_id, refund_kind)``

同一笔账单**每种退款类型只能退一次**。防止「重复退款」这种
最典型的资损场景。`refund_kind` 区分 `full` / `partial` / `goodwill`。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.db import ensure_utc, to_db_naive
from sparkrise.common.db_cas import CasSpec, cas_update
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.jsoncol import json_value as _json_out

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("account.billing")

#: 积分账户作用域（`26`：tenant / workspace）
POINTS_SCOPE_KINDS: frozenset[str] = frozenset({"tenant", "workspace"})

#: 积分冻结状态
POINTS_RESERVATION_STATUS: frozenset[str] = frozenset(
    {"reserved", "settled", "released", "expired"}
)

#: 积分操作类型
BILLING_OPERATIONS: frozenset[str] = frozenset(
    {"grant", "deduct", "refund", "adjust", "reserve", "settle"}
)

#: 退款类型（参与唯一键，防重复退款）
REFUND_KINDS: frozenset[str] = frozenset({"full", "partial", "goodwill"})

#: 现金分录类型
CASH_KINDS: frozenset[str] = frozenset(
    {"receipt", "refund", "chargeback", "adjustment"}
)

#: 充值订单状态
ORDER_STATUS: frozenset[str] = frozenset(
    {"awaiting_payment", "paid", "cancelled", "expired", "refunding", "refunded"}
)

#: 通知类型
NOTIFICATION_TYPES: frozenset[str] = frozenset(
    {"system", "task", "billing", "security", "review"}
)

#: 策略状态
POLICY_STATUS: frozenset[str] = frozenset({"draft", "active", "retired"})

#: 运维操作状态
ADMIN_OP_STATUS: frozenset[str] = frozenset(
    {"pending_approval", "approved", "rejected", "executed", "failed", "expired"}
)

#: 工作空间状态
WORKSPACE_STATUS: frozenset[str] = frozenset({"active", "archived"})

#: 平台运营状态
OPERATOR_STATUS: frozenset[str] = frozenset({"active", "suspended", "revoked"})


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


def _j(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        default=lambda o: o.isoformat() if isinstance(o, datetime) else str(o),
    )


def _hash32(data: Any) -> bytes:
    raw = data if isinstance(data, (bytes, bytearray)) else _j(data).encode("utf-8")
    return hashlib.sha256(raw).digest()


def _money(value: Decimal, *, field: str) -> Decimal:
    if value < 0:
        raise ValidationError(
            message=f"{field} 不能为负", reason=ReasonCode.VALIDATION_FAILED
        )
    q = value.quantize(Decimal("0.000001"))
    if q != value:
        raise ValidationError(
            message=f"{field} 超过 6 位小数（DECIMAL(20,6)）",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return q


def _currency(value: str) -> str:
    cur = value.strip().upper()
    if len(cur) != 3 or not cur.isalpha():
        raise ValidationError(
            message="currency 必须是 3 位 ISO 4217", reason=ReasonCode.VALIDATION_FAILED
        )
    return cur


# ---------------------------------------------------------------------------
# 积分账户
# ---------------------------------------------------------------------------


class PointsAccountRepository:
    """积分账户（**两层：total / reserved**）。"""

    async def get_or_create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        scope_kind: str = "tenant",
        scope_key: str | None = None,
        workspace_id: str | None = None,
        initial_points: int = 0,
    ) -> dict:
        """取或建积分账户。

        ## ``scope_key`` 是**普通列**，必须应用写

        ``scope_kind=tenant`` 时 ``scope_key = tenant_id``；
        ``scope_kind=workspace`` 时 ``scope_key = workspace_id``
        （`26` §524 原文）。

        **注意与 ai 的 `tenant:<id>` 前缀不同**——积分账用裸 id。
        这是两套表的既有口径差异，不是笔误。
        """
        if scope_kind not in POINTS_SCOPE_KINDS:
            raise ValidationError(
                message=f"非法 scope_kind {scope_kind}；"
                f"允许 {sorted(POINTS_SCOPE_KINDS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if initial_points < 0:
            raise ValidationError(
                message="initial_points 不能为负", reason=ReasonCode.VALIDATION_FAILED
            )

        if scope_kind == "tenant":
            skey = scope_key or tenant_id
            if workspace_id:
                raise ValidationError(
                    message="scope_kind=tenant 时 workspace_id 必须为空",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
        else:
            if not workspace_id:
                raise ValidationError(
                    message="scope_kind=workspace 时 workspace_id 必填",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            skey = scope_key or workspace_id

        row = (
            await session.execute(
                text(
                    "SELECT points_account_id, total_points, reserved_points,"
                    " scope_kind, scope_key, revision"
                    "  FROM account_points_account"
                    " WHERE tenant_id = :t AND scope_kind = :sk AND scope_key = :key"
                    " LIMIT 1"
                ),
                {"t": tenant_id, "sk": scope_kind, "key": skey},
            )
        ).mappings().first()
        if row:
            return {**dict(row), "created": False}

        paid = _new_id("pacct")
        now = datetime.now(UTC)
        await session.execute(
            text(
                "INSERT INTO account_points_account ("
                " tenant_id, workspace_id, updated_at, created_at, revision,"
                " points_account_id, scope_kind, scope_key,"
                " total_points, reserved_points"
                ") VALUES ("
                " :t, :w, :now, :now, 1, :pid, :sk, :key, :pts, 0)"
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "now": to_db_naive(now),
                "pid": paid,
                "sk": scope_kind,
                "key": skey,
                "pts": int(initial_points),
            },
        )
        return {
            "points_account_id": paid,
            "total_points": int(initial_points),
            "reserved_points": 0,
            "scope_kind": scope_kind,
            "scope_key": skey,
            "revision": 1,
            "created": True,
        }

    async def snapshot(
        self, session: AsyncSession, *, tenant_id: str, points_account_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    "SELECT points_account_id, total_points, reserved_points,"
                    " scope_kind, scope_key, revision"
                    "  FROM account_points_account"
                    " WHERE tenant_id = :t AND points_account_id = :p"
                ),
                {"t": tenant_id, "p": points_account_id},
            )
        ).mappings().first()
        if not row:
            return None
        total = int(row["total_points"])
        reserved = int(row["reserved_points"])
        return {
            **dict(row),
            "total_points": total,
            "reserved_points": reserved,
            "available_points": total - reserved,
        }

    async def reserve_points(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        points_account_id: str,
        points: int,
        expected_revision: int,
    ) -> int:
        """冻结积分。**条件更新防超冻**。

        ``reserved + new <= total``——不能用 ``<``，等于零可用时
        允许冻 0（但下面会拒绝 0 冻结）。

        返回更新后的 ``reserved_points``。
        """
        if points <= 0:
            raise ValidationError(
                message="冻结积分必须 > 0", reason=ReasonCode.VALIDATION_FAILED
            )
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                "UPDATE account_points_account"
                "   SET reserved_points = reserved_points + :pts,"
                "       updated_at = :now, revision = revision + 1"
                " WHERE tenant_id = :t AND points_account_id = :pid"
                "   AND revision = :rev"
                "   AND reserved_points + :pts <= total_points"
            ),
            {
                "t": tenant_id,
                "pid": points_account_id,
                "pts": int(points),
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            snap = await self.snapshot(
                session, tenant_id=tenant_id, points_account_id=points_account_id
            )
            if snap is None:
                raise NotFoundError(message="积分账户不存在")
            if snap["available_points"] < points:
                raise ConflictError(
                    message=(
                        f"积分不足：可用 {snap['available_points']}，需要 {points}"
                    ),
                    reason=ReasonCode.BUDGET_EXCEEDED,
                )
            raise ConflictError(
                message="积分账户已被修改，请重试",
                reason=ReasonCode.REVISION_CONFLICT,
            )
        cur = (
            await session.execute(
                text(
                    "SELECT reserved_points FROM account_points_account"
                    " WHERE tenant_id = :t AND points_account_id = :p"
                ),
                {"t": tenant_id, "p": points_account_id},
            )
        ).scalar_one()
        return int(cur)

    async def settle_points(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        points_account_id: str,
        reserved: int,
        actual: int,
        expected_revision: int,
    ) -> int:
        """结算：``reserved -= reserved``，``total -= actual``。

        ## **``total_points`` 是减少的**

        与 ai 的现金账不同：现金 ``spent`` 是累加，积分是 ``total`` 直接扣。
        因为积分余额语义就是「还剩多少」，不是「限额多少」。

        ## ``GREATEST(..., 0)`` 防负数

        重复结算或 ``reserved`` 大于当前冻结时会出负数，
        之后 ``available = total - reserved`` 就会虚高。
        """
        if reserved < 0 or actual < 0:
            raise ValidationError(
                message="结算积分不能为负", reason=ReasonCode.VALIDATION_FAILED
            )
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                "UPDATE account_points_account"
                "   SET reserved_points = GREATEST(reserved_points - :res, 0),"
                "       total_points = total_points - :act,"
                "       updated_at = :now, revision = revision + 1"
                " WHERE tenant_id = :t AND points_account_id = :pid"
                "   AND revision = :rev"
            ),
            {
                "t": tenant_id,
                "pid": points_account_id,
                "res": int(reserved),
                "act": int(actual),
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="积分账户已被修改", reason=ReasonCode.REVISION_CONFLICT
            )
        snap = await self.snapshot(
            session, tenant_id=tenant_id, points_account_id=points_account_id
        )
        return snap["reserved_points"] if snap else 0

    async def release_points(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        points_account_id: str,
        points: int,
        expected_revision: int,
    ) -> None:
        """释放冻结（失败/取消，不扣积分）。"""
        if points < 0:
            raise ValidationError(
                message="释放积分不能为负", reason=ReasonCode.VALIDATION_FAILED
            )
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                "UPDATE account_points_account"
                "   SET reserved_points = GREATEST(reserved_points - :pts, 0),"
                "       updated_at = :now, revision = revision + 1"
                " WHERE tenant_id = :t AND points_account_id = :pid"
                "   AND revision = :rev"
            ),
            {
                "t": tenant_id,
                "pid": points_account_id,
                "pts": int(points),
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="积分账户已被修改", reason=ReasonCode.REVISION_CONFLICT
            )


class PointsReservationRepository:
    """积分冻结（**一 run 一冻结**）。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        points_account_id: str,
        owner_service: str,
        owner_run_id: str,
        command_id: str,
        request_payload: dict,
        reserved_points: int,
        ttl_seconds: int = 900,
    ) -> dict:
        """建冻结。

        ## 两个唯一键的分工

        | 唯一键 | 防什么 |
        | --- | --- |
        | ``(tenant, owner_service, owner_run_id)`` | **同一 run 只能冻一次** |
        | ``(tenant, command_id)`` | 我方命令重复 |

        第一个是关键：`production_generate_task` 重试时若再冻一次，
        同一个生成任务就扣两份积分。

        ## 先查后插（不用 INSERT IGNORE）

        `INSERT IGNORE` 会静默吞掉其他错误（如 FK 不满足）。
        这里先按两个唯一键查，命中就返回原记录。
        """
        if reserved_points <= 0:
            raise ValidationError(
                message="冻结积分必须 > 0", reason=ReasonCode.VALIDATION_FAILED
            )
        if not owner_service.strip() or not owner_run_id.strip():
            raise ValidationError(
                message="owner_service / owner_run_id 不能为空",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if ttl_seconds <= 0:
            raise ValidationError(
                message="ttl_seconds 必须 > 0", reason=ReasonCode.VALIDATION_FAILED
            )

        existing = (
            await session.execute(
                text(
                    "SELECT reservation_id, status, reserved_points, settled_points,"
                    " revision FROM account_points_reservation"
                    " WHERE tenant_id = :t AND owner_service = :os"
                    "   AND owner_run_id = :orid LIMIT 1"
                ),
                {"t": tenant_id, "os": owner_service, "orid": owner_run_id},
            )
        ).mappings().first()
        if existing:
            log.info(
                "积分冻结已存在（同 run 复用）",
                extra=log_extra(
                    event_name="account.points.reuse",
                    operation_id=str(existing["reservation_id"]),
                ),
            )
            return {
                "reservation_id": str(existing["reservation_id"]),
                "status": str(existing["status"]),
                "reserved_points": int(existing["reserved_points"]),
                "revision": int(existing["revision"]),
                "reused": True,
            }

        dup_cmd = (
            await session.execute(
                text(
                    "SELECT reservation_id FROM account_points_reservation"
                    " WHERE tenant_id = :t AND command_id = :c LIMIT 1"
                ),
                {"t": tenant_id, "c": command_id},
            )
        ).scalar()
        if dup_cmd:
            return {
                "reservation_id": str(dup_cmd),
                "reused": True,
                "reason": "command_id",
            }

        rid = _new_id("prsv")
        now = datetime.now(UTC)
        await session.execute(
            text(
                "INSERT INTO account_points_reservation ("
                " reservation_id, tenant_id, points_account_id, owner_service,"
                " owner_run_id, command_id, request_hash, reserved_points,"
                " settled_points, status, expires_at, resolved_at,"
                " created_at, updated_at, revision"
                ") VALUES ("
                " :rid, :t, :pid, :os, :orid, :cmd, :rhash, :pts, 0,"
                " 'reserved', :exp, NULL, :now, :now, 1)"
            ),
            {
                "rid": rid,
                "t": tenant_id,
                "pid": points_account_id,
                "os": owner_service,
                "orid": owner_run_id,
                "cmd": command_id,
                "rhash": _hash32(request_payload),
                "pts": int(reserved_points),
                "exp": to_db_naive(now + timedelta(seconds=ttl_seconds)),
                "now": to_db_naive(now),
            },
        )
        return {
            "reservation_id": rid,
            "status": "reserved",
            "reserved_points": int(reserved_points),
            "revision": 1,
            "reused": False,
        }

    async def mark_settled(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        reservation_id: str,
        expected_revision: int,
        settled_points: int,
    ) -> None:
        if settled_points < 0:
            raise ValidationError(
                message="settled_points 不能为负",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        spec = CasSpec(
            table="account_points_reservation",
            scope={"tenant_id": tenant_id, "reservation_id": reservation_id},
            assignments={
                "status": "settled",
                "settled_points": int(settled_points),
                "resolved_at": to_db_naive(datetime.now(UTC)),
            },
            extra_where=["status = 'reserved'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="冻结不是 reserved 状态或已被修改",
        )

    async def mark_released(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        reservation_id: str,
        expected_revision: int,
    ) -> None:
        spec = CasSpec(
            table="account_points_reservation",
            scope={"tenant_id": tenant_id, "reservation_id": reservation_id},
            assignments={
                "status": "released",
                "resolved_at": to_db_naive(datetime.now(UTC)),
            },
            extra_where=["status = 'reserved'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="冻结不是 reserved 状态或已被修改",
        )

    async def get(
        self, session: AsyncSession, *, tenant_id: str, reservation_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    "SELECT reservation_id, points_account_id, owner_service,"
                    " owner_run_id, reserved_points, settled_points, status,"
                    " expires_at, resolved_at, revision"
                    "  FROM account_points_reservation"
                    " WHERE tenant_id = :t AND reservation_id = :r"
                ),
                {"t": tenant_id, "r": reservation_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        for k in ("expires_at", "resolved_at"):
            if d.get(k) is not None:
                d[k] = ensure_utc(d[k])
        return d


class BillingRecordRepository:
    """积分流水（**追加 + 余额快照**）。"""

    async def record(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        points_account_id: str,
        command_id: str,
        operation: str,
        change_points: int,
        balance_after: int,
        owner_service: str,
        request_payload: dict,
        idempotency_key: str | None = None,
        reservation_id: str | None = None,
        origin_bill_id: str | None = None,
        refund_kind: str | None = None,
        pricing_policy_id: str | None = None,
        actor_account_id: str | None = None,
        owner_run_id: str | None = None,
        workspace_id: str | None = None,
        library_id: str | None = None,
        business_node_id: str | None = None,
        scope_snapshot: dict | None = None,
    ) -> dict:
        """记一条积分流水。

        ## ``change_points`` 可为负

        `deduct` / `settle` 是负数（扣积分），`grant` / `refund` 是正数。

        ## 双重幂等

        | 键 | 防什么 |
        | --- | --- |
        | ``(tenant, command_id)`` | 我方命令重复 |
        | ``(tenant, origin_bill_id, refund_kind)`` | **同一账单的同类退款重复** |

        第二个是资损防线：退款重投会把钱退两次。
        """
        if operation not in BILLING_OPERATIONS:
            raise ValidationError(
                message=f"非法 operation {operation}；"
                f"允许 {sorted(BILLING_OPERATIONS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if refund_kind is not None and refund_kind not in REFUND_KINDS:
            raise ValidationError(
                message=f"非法 refund_kind {refund_kind}；允许 {sorted(REFUND_KINDS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if change_points == 0:
            raise ValidationError(
                message="change_points 不能为 0（无变化的流水没有审计价值）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if change_points < 0 and not origin_bill_id and operation == "refund":
            raise ValidationError(
                message="退款必须指明 origin_bill_id",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        dup = (
            await session.execute(
                text(
                    "SELECT bill_id FROM account_billing_record"
                    " WHERE tenant_id = :t AND command_id = :c LIMIT 1"
                ),
                {"t": tenant_id, "c": command_id},
            )
        ).scalar()
        if dup:
            return {"bill_id": str(dup), "duplicate": True, "reason": "command_id"}

        if origin_bill_id and refund_kind:
            dup_r = (
                await session.execute(
                    text(
                        "SELECT bill_id FROM account_billing_record"
                        " WHERE tenant_id = :t AND origin_bill_id = :ob"
                        "   AND refund_kind = :rk LIMIT 1"
                    ),
                    {"t": tenant_id, "ob": origin_bill_id, "rk": refund_kind},
                )
            ).scalar()
            if dup_r:
                log.warning(
                    "重复退款已拦截",
                    extra=log_extra(
                        event_name="account.billing.duplicate_refund",
                        operation_id=str(dup_r),
                    ),
                )
                return {
                    "bill_id": str(dup_r),
                    "duplicate": True,
                    "reason": "refund_already_exists",
                }

        bid = _new_id("bill")
        now = datetime.now(UTC)
        await session.execute(
            text(
                "INSERT INTO account_billing_record ("
                " tenant_id, workspace_id, bill_id, library_id, owner_run_id,"
                " change_points, balance_after, idempotency_key,"
                " created_at, updated_at, revision, points_account_id,"
                " reservation_id, command_id, origin_bill_id, operation,"
                " pricing_policy_id, request_hash, owner_service, refund_kind,"
                " actor_account_id, business_node_id, scope_snapshot,"
                " admin_operation_id, actor_operator_id"
                ") VALUES ("
                " :t, :w, :bid, :lib, :orun,"
                " :chg, :bal, :ikey,"
                " :now, :now, 1, :pid,"
                " :rsv, :cmd, :origin, :op,"
                " :pol, :rhash, :osvc, :rkind,"
                " :actor, :node, CAST(:snap AS JSON),"
                " NULL, NULL)"
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "bid": bid,
                "lib": library_id,
                "orun": owner_run_id,
                "chg": int(change_points),
                "bal": int(balance_after),
                "ikey": idempotency_key or command_id,
                "now": to_db_naive(now),
                "pid": points_account_id,
                "rsv": reservation_id,
                "cmd": command_id,
                "origin": origin_bill_id,
                "op": operation,
                "pol": pricing_policy_id,
                "rhash": _hash32(request_payload),
                "osvc": owner_service,
                "rkind": refund_kind,
                "actor": actor_account_id,
                "node": business_node_id,
                "snap": _j(scope_snapshot or {}),
            },
        )
        return {"bill_id": bid, "duplicate": False, "reason": None}

    async def list_for_account(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        points_account_id: str,
        limit: int = 100,
        after: tuple[datetime, str] | None = None,
    ) -> list[dict]:
        """按时间倒序**分页**列流水。

        用 ``idx (tenant, points_account_id, created_at, bill_id)`` 命中。

        ``after`` 是上一页最后一行的 ``(created_at, bill_id)``。keyset 条件
        **必须带主键消歧**：只按 ``created_at`` 过滤时，同一时刻的多条流水
        顺序不定，翻页会漏行或重复（`31` §1「同一 timestamp 以 ID 消歧」）。
        """
        where = "tenant_id = :t AND points_account_id = :p"
        params: dict[str, Any] = {
            "t": tenant_id, "p": points_account_id, "lim": int(limit)
        }
        if after is not None:
            where += (
                " AND (created_at < :after_t"
                " OR (created_at = :after_t AND bill_id < :after_i))"
            )
            params["after_t"], params["after_i"] = after[0], after[1]
        rows = (
            await session.execute(
                text(
                    "SELECT bill_id, operation, change_points, balance_after,"
                    " owner_service, reservation_id, origin_bill_id, refund_kind,"
                    " created_at"
                    f"  FROM account_billing_record WHERE {where}"
                    " ORDER BY created_at DESC, bill_id DESC LIMIT :lim"
                ),
                params,
            )
        ).mappings().all()
        return [
            {**dict(r), "created_at": ensure_utc(r["created_at"])} for r in rows
        ]

    @staticmethod
    def verify_chain(records_asc: list[dict], *, opening_balance: int) -> dict:
        """校验流水链的余额连续性。

        ``records_asc`` 必须按时间**升序**。逐条验证
        ``balance_after[i] == balance_after[i-1] + change_points[i]``。

        不连续说明有并发漏写或人工改过库——两种都必须查。
        """
        expected = opening_balance
        broken: list[dict] = []
        for r in records_asc:
            expected += int(r["change_points"])
            if int(r["balance_after"]) != expected:
                broken.append(
                    {
                        "bill_id": r.get("bill_id"),
                        "expected": expected,
                        "actual": int(r["balance_after"]),
                    }
                )
                # 以库中值为新基准继续，便于一次报出全部断点
                expected = int(r["balance_after"])
        return {"ok": not broken, "broken": broken, "final_balance": expected}


class CashEntryRepository:
    """现金分录（**纯追加，无 revision / updated_at**）。

    **真库反查确认这张表没有 `revision` 与 `updated_at`。**
    任何「修改现金流水」的需求都必须用反向分录实现。
    """

    async def record(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        order_id: str,
        kind: str,
        amount: Decimal,
        merchant_ref: str,
        external_transaction_id: str,
        evidence_ref: str,
        evidence_payload: dict,
        admin_operation_id: str,
        actor_operator_id: str,
        approver_operator_id: str,
        command_id: str,
        request_payload: dict,
        currency: str = "CNY",
        origin_entry_id: str | None = None,
        billing_record_id: str | None = None,
        settlement_slot: str | None = None,
        occurred_at: datetime | None = None,
    ) -> dict:
        """记一条现金分录。

        ## 三重幂等

        | 唯一键 | 防什么 |
        | --- | --- |
        | ``(merchant_ref, external_transaction_id)`` | **支付渠道重复回调** |
        | ``(tenant, command_id)`` | 我方命令重复 |
        | ``(tenant, origin_entry_id)`` | 同一笔的退款只能退一次 |

        ## ``admin_operation_id`` 与 ``uk_cash_entry_operation``

        ``uk (admin_operation_id)`` —— 一次运维操作只能产生一条现金分录。
        拒绝自我审批（``actor_operator_id <> approver_operator_id``）。
        """
        if kind not in CASH_KINDS:
            raise ValidationError(
                message=f"非法 kind {kind}；允许 {sorted(CASH_KINDS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        cur = _currency(currency)
        amt = _money(amount, field="amount")
        if amt == 0:
            raise ValidationError(
                message="amount 不能为 0", reason=ReasonCode.VALIDATION_FAILED
            )
        for fname, v in (
            ("merchant_ref", merchant_ref),
            ("external_transaction_id", external_transaction_id),
            ("evidence_ref", evidence_ref),
            ("admin_operation_id", admin_operation_id),
            ("actor_operator_id", actor_operator_id),
            ("approver_operator_id", approver_operator_id),
        ):
            if not v or not v.strip():
                raise ValidationError(
                    message=f"{fname} 不能为空", reason=ReasonCode.VALIDATION_FAILED
                )
        if actor_operator_id == approver_operator_id:
            raise ValidationError(
                message="操作人与审批人不能相同（职责分离）",
                reason=ReasonCode.AUTH_SELF_APPROVAL_DENIED,
            )

        # 支付渠道幂等
        dup = (
            await session.execute(
                text(
                    "SELECT entry_id FROM account_cash_entry"
                    " WHERE merchant_ref = :mr AND external_transaction_id = :ext"
                    " LIMIT 1"
                ),
                {"mr": merchant_ref, "ext": external_transaction_id},
            )
        ).scalar()
        if dup:
            return {"entry_id": str(dup), "duplicate": True, "reason": "channel_txn"}

        dup_cmd = (
            await session.execute(
                text(
                    "SELECT entry_id FROM account_cash_entry"
                    " WHERE tenant_id = :t AND command_id = :c LIMIT 1"
                ),
                {"t": tenant_id, "c": command_id},
            )
        ).scalar()
        if dup_cmd:
            return {"entry_id": str(dup_cmd), "duplicate": True, "reason": "command_id"}

        eid = _new_id("cash")
        now = datetime.now(UTC)
        occ = occurred_at or now
        await session.execute(
            text(
                "INSERT INTO account_cash_entry ("
                " entry_id, tenant_id, order_id, kind, amount, currency,"
                " merchant_ref, external_transaction_id, evidence_ref,"
                " evidence_hash, occurred_at, confirmed_at, admin_operation_id,"
                " actor_operator_id, approver_operator_id, origin_entry_id,"
                " billing_record_id, command_id, request_hash,"
                " settlement_slot, created_at"
                ") VALUES ("
                " :eid, :t, :oid, :kind, :amt, :cur,"
                " :mr, :ext, :eref,"
                " :ehash, :occ, :now, :aop,"
                " :actor, :approver, :origin,"
                " :brec, :cmd, :rhash,"
                " :slot, :now)"
            ),
            {
                "eid": eid,
                "t": tenant_id,
                "oid": order_id,
                "kind": kind,
                "amt": amt,
                "cur": cur,
                "mr": merchant_ref,
                "ext": external_transaction_id,
                "eref": evidence_ref,
                "ehash": _hash32(evidence_payload),
                "occ": to_db_naive(occ),
                "now": to_db_naive(now),
                "aop": admin_operation_id,
                "actor": actor_operator_id,
                "approver": approver_operator_id,
                "origin": origin_entry_id,
                "brec": billing_record_id,
                "cmd": command_id,
                "rhash": _hash32(request_payload),
                "slot": settlement_slot,
            },
        )
        return {"entry_id": eid, "duplicate": False, "reason": None}

    async def sum_by_order(
        self, session: AsyncSession, *, tenant_id: str, order_id: str
    ) -> Decimal:
        """汇总某订单的现金净额（对账用）。"""
        total = (
            await session.execute(
                text(
                    "SELECT COALESCE(SUM(amount), 0) FROM account_cash_entry"
                    " WHERE tenant_id = :t AND order_id = :o"
                ),
                {"t": tenant_id, "o": order_id},
            )
        ).scalar_one()
        return Decimal(str(total))

    async def list_for_order(
        self, session: AsyncSession, *, tenant_id: str, order_id: str
    ) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    "SELECT entry_id, kind, amount, currency, merchant_ref,"
                    " external_transaction_id, origin_entry_id, settlement_slot,"
                    " occurred_at, confirmed_at, created_at"
                    "  FROM account_cash_entry"
                    " WHERE tenant_id = :t AND order_id = :o"
                    " ORDER BY created_at, entry_id"
                ),
                {"t": tenant_id, "o": order_id},
            )
        ).mappings().all()
        return [
            {
                **dict(r),
                "occurred_at": ensure_utc(r["occurred_at"]),
                "confirmed_at": ensure_utc(r["confirmed_at"]),
                "created_at": ensure_utc(r["created_at"]),
            }
            for r in rows
        ]


class RechargeOrderRepository:
    """充值订单（``creation_command_id`` 幂等）。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        points_account_id: str,
        buyer_account_id: str,
        pricing_policy_id: str,
        offer_id: str,
        offer_snapshot: dict,
        cash_amount: Decimal,
        points: int,
        creation_command_id: str,
        request_payload: dict,
        ttl_seconds: int = 1800,
        currency: str = "CNY",
        workspace_id: str | None = None,
    ) -> dict:
        """建订单。``uk (tenant, creation_command_id)`` 幂等。

        **``offer_snapshot`` 必须存**：价格政策会变，订单必须记录
        下单那一刻的「多少钱换多少积分」，否则争议时无法对证。
        """
        if points <= 0:
            raise ValidationError(
                message="points 必须 > 0", reason=ReasonCode.VALIDATION_FAILED
            )
        amt = _money(cash_amount, field="cash_amount")
        if amt == 0:
            raise ValidationError(
                message="cash_amount 不能为 0", reason=ReasonCode.VALIDATION_FAILED
            )
        if not offer_snapshot:
            raise ValidationError(
                message="offer_snapshot 不能为空（须记录下单时的价格快照）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        cur = _currency(currency)
        if ttl_seconds <= 0:
            raise ValidationError(
                message="ttl_seconds 必须 > 0", reason=ReasonCode.VALIDATION_FAILED
            )

        existing = (
            await session.execute(
                text(
                    "SELECT order_id, status, revision FROM account_recharge_order"
                    " WHERE tenant_id = :t AND creation_command_id = :c LIMIT 1"
                ),
                {"t": tenant_id, "c": creation_command_id},
            )
        ).mappings().first()
        if existing:
            return {
                "order_id": str(existing["order_id"]),
                "status": str(existing["status"]),
                "revision": int(existing["revision"]),
                "created": False,
            }

        oid = _new_id("ord")
        now = datetime.now(UTC)
        await session.execute(
            text(
                "INSERT INTO account_recharge_order ("
                " order_id, tenant_id, workspace_id, points_account_id,"
                " buyer_account_id, pricing_policy_id, offer_id, offer_snapshot,"
                " cash_amount, currency, points, status, creation_command_id,"
                " request_hash, expires_at, paid_at, receipt_entry_id,"
                " refund_source_entry_id, refund_entry_id, refund_reservation_id,"
                " refund_operation_id, refund_reason_code, revision,"
                " created_at, updated_at"
                ") VALUES ("
                " :oid, :t, :w, :pid,"
                " :buyer, :pol, :offer, CAST(:snap AS JSON),"
                " :amt, :cur, :pts, 'awaiting_payment', :cmd,"
                " :rhash, :exp, NULL, NULL,"
                " NULL, NULL, NULL,"
                " NULL, NULL, 1,"
                " :now, :now)"
            ),
            {
                "oid": oid,
                "t": tenant_id,
                "w": workspace_id,
                "pid": points_account_id,
                "buyer": buyer_account_id,
                "pol": pricing_policy_id,
                "offer": offer_id,
                "snap": _j(offer_snapshot),
                "amt": amt,
                "cur": cur,
                "pts": int(points),
                "cmd": creation_command_id,
                "rhash": _hash32(request_payload),
                "exp": to_db_naive(now + timedelta(seconds=ttl_seconds)),
                "now": to_db_naive(now),
            },
        )
        return {
            "order_id": oid,
            "status": "awaiting_payment",
            "revision": 1,
            "created": True,
        }

    async def mark_paid(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        order_id: str,
        receipt_entry_id: str,
        expected_revision: int,
    ) -> None:
        """标记已支付。**只能从 ``awaiting_payment`` 出发**。

        已 expired / cancelled 的订单不允许再支付——渠道晚到的回调
        应走「异常入账 + 人工处理」，不能直接激活订单。
        """
        spec = CasSpec(
            table="account_recharge_order",
            scope={"tenant_id": tenant_id, "order_id": order_id},
            assignments={
                "status": "paid",
                "paid_at": to_db_naive(datetime.now(UTC)),
                "receipt_entry_id": receipt_entry_id,
            },
            extra_where=["status = 'awaiting_payment'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="订单不是待支付状态（可能已过期或取消）",
        )

    async def mark_cancelled(
        self, session: AsyncSession, *, tenant_id: str, order_id: str,
        expected_revision: int, reason_code: str | None = None,
    ) -> None:
        spec = CasSpec(
            table="account_recharge_order",
            scope={"tenant_id": tenant_id, "order_id": order_id},
            assignments={
                "status": "cancelled",
                "refund_reason_code": reason_code,
            },
            extra_where=["status = 'awaiting_payment'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="订单不是待支付状态",
        )

    async def mark_refund_requested(
        self, session: AsyncSession, *, tenant_id: str, order_id: str,
        expected_revision: int, reason_code: str | None = None,
    ) -> None:
        """标记退款已申请（`AC-21`）。**只能从 ``paid`` 出发**。

        ## 为什么不能复用 ``mark_cancelled``

        ``mark_cancelled`` 的语义是「**取消未支付订单**」，CAS 条件是
        ``status = 'awaiting_payment'``；而退款针对的才是 ``status = 'paid'``
        的订单。两个状态不相交——复用会让退款**永远**撞 CAS 失败
        （``rowcount == 0`` → 409，WL-180 实测）。

        给 ``mark_cancelled`` 加 ``from_status`` 参数也不行：调用方会以为自己在
        「取消」，实际在「申请退款」，语义就此混淆。

        ## 退款是「申请」不是「已出款」

        `03` AC-21 原文：「**只申请退款，不表示银行已出款**」。所以写
        ``refunding``（申请中），**不是** ``refunded``；``refund_entry_id``
        保持 NULL——真实出款由渠道回调 + 财务核验落资金分录后回填。
        """
        spec = CasSpec(
            table="account_recharge_order",
            scope={"tenant_id": tenant_id, "order_id": order_id},
            assignments={
                "status": "refunding",
                "refund_reason_code": reason_code,
            },
            extra_where=["status = 'paid'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="订单不是已支付状态，无法申请退款",
        )

    async def mark_refund_disbursed(
        self, session: AsyncSession, *, tenant_id: str, order_id: str,
        expected_revision: int, refund_entry_id: str,
    ) -> None:
        """确认退款已出款：``refunding → refunded`` 并回填 ``refund_entry_id``。

        ## 为什么必须由 ``refunding`` 出发

        ``refunded`` 只认**真实资金分录**（``refund_entry_id`` 非空，且该分录
        真实存在——DDL 有 FK 兜底）。所以这一步不能在客户申请退款（AC-21）时做，
        只能在「线下已汇款、系统内登记」时做。

        ## 为什么 ``refund_entry_id`` 由参数传入

        ``account_recharge_order.refund_entry_id`` 有 FK 指向
        ``account_cash_entry(tenant_id, entry_id)``，所以分录必须先插入，再回填。
        调用方在**同一个事务**里先写分录、再调这里做 CAS。
        """
        spec = CasSpec(
            table="account_recharge_order",
            scope={"tenant_id": tenant_id, "order_id": order_id},
            assignments={
                "status": "refunded",
                "refund_entry_id": refund_entry_id,
            },
            extra_where=["status = 'refunding'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="订单不是退款申请中状态，无法确认出款",
        )

    async def get(
        self, session: AsyncSession, *, tenant_id: str, order_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    "SELECT order_id, tenant_id, points_account_id, buyer_account_id,"
                    " pricing_policy_id, offer_id, offer_snapshot, cash_amount,"
                    " currency, points, status, expires_at, paid_at,"
                    " receipt_entry_id, refund_source_entry_id, refund_entry_id,"
                    " revision, created_at"
                    "  FROM account_recharge_order"
                    " WHERE tenant_id = :t AND order_id = :o"
                ),
                {"t": tenant_id, "o": order_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["offer_snapshot"] = _json_out(d["offer_snapshot"])
        d["cash_amount"] = Decimal(str(d["cash_amount"]))
        for k in ("expires_at", "paid_at", "created_at"):
            if d.get(k) is not None:
                d[k] = ensure_utc(d[k])
        return d


class WorkspaceRepository:
    """工作空间。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        name: str,
        description: str | None = None,
        legacy_project_id: str | None = None,
        status: str = "active",
        workspace_id: str | None = None,
    ) -> dict:
        """建工作空间。

        ``uk (legacy_project_id)`` **全局唯一**（不含 tenant）——
        这是为迁移期保留的旧项目 id 映射，全局唯一才能保证
        「一个旧项目只映射到一个新空间」。

        ``workspace_id`` 可显式指定（开通流程用**确定性 ID** 做幂等：
        同名的第二次执行要落到同一行，而不是造出第二个工作空间）。
        不传时随机生成，保持客户侧 `AC-07` POST 的既有行为。
        """
        if not name or not name.strip():
            raise ValidationError(
                message="name 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if status not in WORKSPACE_STATUS:
            raise ValidationError(
                message=f"非法 status {status}；允许 {sorted(WORKSPACE_STATUS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        wid = workspace_id or _new_id("wsp")
        now = datetime.now(UTC)
        await session.execute(
            text(
                "INSERT INTO account_workspace ("
                " workspace_id, tenant_id, legacy_project_id, name, status,"
                " created_at, updated_at, revision, description"
                ") VALUES (:wid, :t, :legacy, :name, :st, :now, :now, 1, :desc)"
            ),
            {
                "wid": wid,
                "t": tenant_id,
                "legacy": legacy_project_id,
                "name": name[:255],
                "st": status,
                "now": to_db_naive(now),
                "desc": description,
            },
        )
        return {
            "workspace_id": wid,
            "name": name,
            "status": status,
            "revision": 1,
        }

    async def get(
        self, session: AsyncSession, *, tenant_id: str, workspace_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    "SELECT workspace_id, tenant_id, legacy_project_id, name,"
                    " status, description, revision, created_at, updated_at"
                    "  FROM account_workspace"
                    " WHERE tenant_id = :t AND workspace_id = :w"
                ),
                {"t": tenant_id, "w": workspace_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        for k in ("created_at", "updated_at"):
            d[k] = ensure_utc(d[k])
        return d

    async def list_for_tenant(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        where = ["tenant_id = :t"]
        params: dict[str, Any] = {"t": tenant_id, "lim": int(limit)}
        if status:
            if status not in WORKSPACE_STATUS:
                raise ValidationError(
                    message=f"非法 status {status}",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            where.append("status = :st")
            params["st"] = status
        rows = (
            await session.execute(
                text(
                    "SELECT workspace_id, name, status, description, created_at"
                    f"  FROM account_workspace WHERE {' AND '.join(where)}"
                    " ORDER BY created_at DESC LIMIT :lim"
                ),
                params,
            )
        ).mappings().all()
        return [{**dict(r), "created_at": ensure_utc(r["created_at"])} for r in rows]

    async def list_page(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        limit: int,
        after: tuple[datetime, str] | None = None,
        status: str | None = None,
    ) -> list[dict]:
        """本租户工作空间列表（`AC-07` GET，游标分页）。

        与 ``list_for_tenant``（无游标、固定上限）不同：`AC-07` 是**集合**
        接口，`31` §1 要求 ``Page{items,next_cursor}``。只按 ``created_at``
        排序时同一秒建的两个空间顺序不定，翻页会重复或漏行，
        所以排序键带上主键（``created_at DESC, workspace_id DESC``）。

        **停用（``archived``）的空间照常返回并带状态**：`AC-07`/`AC-08`
        只说不级联删，没有说从列表里消失；调用方需要能看到「这个空间停了」。
        """
        where = ["tenant_id = :t"]
        params: dict[str, Any] = {"t": tenant_id, "lim": limit}
        if status:
            if status not in WORKSPACE_STATUS:
                raise ValidationError(
                    message=f"非法 status {status}",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            where.append("status = :st")
            params["st"] = status
        if after is not None:
            where.append(
                "(created_at < :after_t"
                " OR (created_at = :after_t AND workspace_id < :after_i))"
            )
            params["after_t"] = after[0]
            params["after_i"] = after[1]
        rows = (
            await session.execute(
                text(
                    "SELECT workspace_id, name, status, description, revision,"
                    " created_at, updated_at"
                    f"  FROM account_workspace WHERE {' AND '.join(where)}"
                    " ORDER BY created_at DESC, workspace_id DESC LIMIT :lim"
                ),
                params,
            )
        ).mappings().all()
        out: list[dict] = []
        for r in rows:
            d = dict(r)
            d["created_at"] = ensure_utc(d["created_at"])
            d["updated_at"] = ensure_utc(d.get("updated_at"))
            out.append(d)
        return out

    async def patch(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        expected_revision: int,
        name: str | None = None,
        status: str | None = None,
    ) -> None:
        """改名 / 改状态（`AC-08`，CAS）。

        **停用只改本行 ``status``，不级联删任何业务或账本记录**：
        工作空间停用后其历史账单、账单归属、素材引用全部保留，
        由各模块按 ``status`` 自行决定「只读可见」还是「不可选」。
        级联删除会让账本失去归属（`25` §2：账本只可追加，不可删）。
        """
        assignments: dict[str, Any] = {}
        if name is not None:
            assignments["name"] = name[:255]
        if status is not None:
            if status not in WORKSPACE_STATUS:
                raise ValidationError(
                    message=f"非法 status {status}；允许 {sorted(WORKSPACE_STATUS)}",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            assignments["status"] = status
        if not assignments:
            raise ValidationError(
                message="没有要修改的字段", reason=ReasonCode.VALIDATION_FAILED
            )
        await cas_update(
            session,
            CasSpec(
                table="account_workspace",
                scope={"tenant_id": tenant_id, "workspace_id": workspace_id},
                assignments=assignments,
            ),
            expected_revision=expected_revision,
            conflict_message="工作空间已被修改，请刷新后重试",
        )

    async def archive(
        self, session: AsyncSession, *, tenant_id: str, workspace_id: str,
        expected_revision: int,
    ) -> None:
        spec = CasSpec(
            table="account_workspace",
            scope={"tenant_id": tenant_id, "workspace_id": workspace_id},
            assignments={"status": "archived"},
            extra_where=["status = 'active'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="工作空间不是 active 状态或已被修改",
        )


class NotificationRepository:
    """站内通知（``source_event_id`` 幂等）。"""

    async def push(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        account_id: str,
        ntype: str,
        title: str,
        target_url: str,
        source_service: str,
        source_event_id: str,
        body: str | None = None,
        workspace_id: str | None = None,
        library_id: str | None = None,
        business_node_id: str | None = None,
        configuration_refs: dict | None = None,
    ) -> dict:
        """推一条通知。

        ``uk (tenant, account_id, source_service, source_event_id)``

        **同一事件不能给同一用户推两次**。事件系统是至少一次投递，
        消费方重投很常见，没有这个键会刷出重复通知。
        """
        if ntype not in NOTIFICATION_TYPES:
            raise ValidationError(
                message=f"非法 ntype {ntype}；允许 {sorted(NOTIFICATION_TYPES)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not title.strip():
            raise ValidationError(
                message="title 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if not target_url.strip():
            raise ValidationError(
                message="target_url 不能为空（通知必须可跳转）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not source_service.strip() or not source_event_id.strip():
            raise ValidationError(
                message="source_service / source_event_id 不能为空",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        existing = (
            await session.execute(
                text(
                    "SELECT notification_id FROM account_notification"
                    " WHERE tenant_id = :t AND account_id = :a"
                    "   AND source_service = :ss AND source_event_id = :se"
                    " LIMIT 1"
                ),
                {
                    "t": tenant_id, "a": account_id,
                    "ss": source_service, "se": source_event_id,
                },
            )
        ).scalar()
        if existing:
            return {"notification_id": str(existing), "duplicate": True}

        nid = _new_id("ntf")
        now = datetime.now(UTC)
        await session.execute(
            text(
                "INSERT INTO account_notification ("
                " tenant_id, workspace_id, notification_id, account_id,"
                " library_id, ntype, title, target_url, is_read,"
                " created_at, updated_at, revision, source_service,"
                " source_event_id, read_at, business_node_id, body,"
                " configuration_refs"
                ") VALUES ("
                " :t, :w, :nid, :a,"
                " :lib, :ntype, :title, :url, 0,"
                " :now, :now, 1, :ssvc,"
                " :seid, NULL, :node, :body,"
                " CAST(:crefs AS JSON))"
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "nid": nid,
                "a": account_id,
                "lib": library_id,
                "ntype": ntype,
                "title": title[:255],
                "url": target_url[:1024],
                "now": to_db_naive(now),
                "ssvc": source_service,
                "seid": source_event_id,
                "node": business_node_id,
                "body": body,
                "crefs": _j(configuration_refs or {}),
            },
        )
        return {"notification_id": nid, "duplicate": False}

    async def mark_read(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        notification_id: str,
        expected_revision: int,
    ) -> None:
        spec = CasSpec(
            table="account_notification",
            scope={"tenant_id": tenant_id, "notification_id": notification_id},
            assignments={
                "is_read": 1,
                "read_at": to_db_naive(datetime.now(UTC)),
            },
            extra_where=["is_read = 0"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="通知已读或已被修改",
        )

    async def list_unread(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        account_id: str,
        limit: int = 50,
    ) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    "SELECT notification_id, ntype, title, target_url, body,"
                    " created_at, source_service"
                    "  FROM account_notification"
                    " WHERE tenant_id = :t AND account_id = :a AND is_read = 0"
                    " ORDER BY created_at DESC LIMIT :lim"
                ),
                {"t": tenant_id, "a": account_id, "lim": int(limit)},
            )
        ).mappings().all()
        return [{**dict(r), "created_at": ensure_utc(r["created_at"])} for r in rows]

    async def unread_count(
        self, session: AsyncSession, *, tenant_id: str, account_id: str
    ) -> int:
        return int(
            (
                await session.execute(
                    text(
                        "SELECT COUNT(*) FROM account_notification"
                        " WHERE tenant_id = :t AND account_id = :a AND is_read = 0"
                    ),
                    {"t": tenant_id, "a": account_id},
                )
            ).scalar_one()
        )


class BusinessPolicyRepository:
    """业务策略（版本 + 活动指针，与 `common/ops.py` 的配置类似但更简单）。

    **这张表没有生成列**：``scope_key`` 是普通列，必须应用写。
    """

    async def publish(
        self,
        session: AsyncSession,
        *,
        tenant_id: str | None,
        policy_key: str,
        policy_body: dict,
        schema_version: str,
    ) -> dict:
        """发布新版本。

        ``uk (scope_key, policy_key, version_no)`` 与
        ``uk (scope_key, active_key)`` 双键：

        后者保证**同一策略同时只有一个 active**——``active_key``
        只在 ``status='active'`` 时等于 ``policy_key``，否则 NULL
        （NULL 不参与唯一判定，所以草稿和历史可以有任意多条）。
        """
        if not policy_key.strip():
            raise ValidationError(
                message="policy_key 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if not policy_body:
            raise ValidationError(
                message="policy_body 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if not schema_version.strip():
            raise ValidationError(
                message="schema_version 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        scope_key = tenant_id if tenant_id else "platform"
        catalog_scope = "tenant" if tenant_id else "global"

        vno = (
            await session.execute(
                text(
                    "SELECT COALESCE(MAX(version_no), 0) FROM account_business_policy"
                    " WHERE scope_key = :sk AND policy_key = :pk"
                ),
                {"sk": scope_key, "pk": policy_key},
            )
        ).scalar_one()
        next_no = int(vno) + 1

        pid = _new_id("pol")
        now = datetime.now(UTC)
        await session.execute(
            text(
                "INSERT INTO account_business_policy ("
                " policy_id, catalog_scope, owner_tenant_id, scope_key,"
                " policy_key, version_no, schema_version, policy_body,"
                " status, active_key, activated_at, created_at, updated_at,"
                " revision"
                ") VALUES ("
                " :pid, :cs, :own, :sk,"
                " :pk, :vno, :sver, CAST(:body AS JSON),"
                " 'draft', NULL, NULL, :now, :now,"
                " 1)"
            ),
            {
                "pid": pid,
                "cs": catalog_scope,
                "own": tenant_id,
                "sk": scope_key,
                "pk": policy_key,
                "vno": next_no,
                "sver": schema_version,
                "body": _j(policy_body),
                "now": to_db_naive(now),
            },
        )
        return {"policy_id": pid, "version_no": next_no, "status": "draft"}

    async def activate(
        self, session: AsyncSession, *, policy_id: str, expected_revision: int
    ) -> None:
        """激活。**先退旧、再激活新**，且 ``active_key`` 跟着置位。

        ``active_key = policy_key`` 是唯一键的另一半：只在 active 时非 NULL。
        激活前必须把旧的置回 NULL，否则撞 ``uk (scope_key, active_key)``。
        """
        row = (
            await session.execute(
                text(
                    "SELECT scope_key, policy_key FROM account_business_policy"
                    " WHERE policy_id = :p"
                ),
                {"p": policy_id},
            )
        ).mappings().first()
        if not row:
            raise NotFoundError(message="策略不存在")
        now = datetime.now(UTC)

        await session.execute(
            text(
                "UPDATE account_business_policy"
                "   SET status = 'retired', active_key = NULL,"
                "       updated_at = :now, revision = revision + 1"
                " WHERE scope_key = :sk AND policy_key = :pk"
                "   AND status = 'active'"
            ),
            {"sk": row["scope_key"], "pk": row["policy_key"], "now": to_db_naive(now)},
        )
        await cas_update(
            session,
            CasSpec(
                table="account_business_policy",
                scope={"policy_id": policy_id},
                assignments={
                    "status": "active",
                    "active_key": row["policy_key"],
                    "activated_at": to_db_naive(now),
                },
                extra_where=["status IN ('draft', 'retired')"],
            ),
            expected_revision=expected_revision,
            conflict_message="策略状态不允许激活或已被修改",
        )

    async def get_version(
        self, session: AsyncSession, *, policy_id: str
    ) -> dict | None:
        """按 ``policy_id`` 取**某一版**（含 body），供执行器复核用。

        与 ``get_active`` 的区别：这里不筛 ``status``——执行器要能读到
        ``draft`` 版本（激活前它就是 draft），并把「能不能激活」交给
        ``cas_update`` 的 ``status IN ('draft','retired')`` 判定。
        """
        row = (
            await session.execute(
                text(
                    "SELECT policy_id, scope_key, policy_key, version_no,"
                    " schema_version, policy_body, status, active_key, revision"
                    "  FROM account_business_policy WHERE policy_id = :p"
                ),
                {"p": policy_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["policy_body"] = _json_out(d["policy_body"]) or {}
        return d

    async def get_active(
        self, session: AsyncSession, *, policy_key: str, tenant_id: str | None = None
    ) -> dict | None:
        """取生效策略。**租户优先，回落到平台**。"""
        keys = [k for k in (tenant_id, "platform") if k]
        for sk in keys:
            row = (
                await session.execute(
                    text(
                        "SELECT policy_id, policy_key, version_no, schema_version,"
                        " policy_body, activated_at, revision"
                        "  FROM account_business_policy"
                        " WHERE scope_key = :sk AND policy_key = :pk"
                        "   AND status = 'active' LIMIT 1"
                    ),
                    {"sk": sk, "pk": policy_key},
                )
            ).mappings().first()
            if row:
                d = dict(row)
                d["policy_body"] = _json_out(d["policy_body"])
                d["scope_key"] = sk
                return d
        return None

    async def list_active(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        policy_key: str | None = None,
        limit: int = 50,
        after: tuple[datetime, str] | None = None,
    ) -> list[dict]:
        """分页列出本租户**生效中**的策略（租户优先、平台兜底）。

        ## 为什么平台行要 ``NOT EXISTS`` 去重

        同一个 ``policy_key`` 可能同时有租户版与平台版：直接 ``IN`` 两段
        ``scope_key`` 会让它在一个列表里出现两行，前端无从判断哪行真生效。
        所以平台行只在**租户没有同名 active 策略**时出现，
        与 ``get_active`` 的「租户优先，回落平台」逐行等价。

        ## 为什么用 ``scope_key`` 而不是 ``tenant_id``

        这张表没有 ``tenant_id`` 列（真库核实），归属统一用 ``scope_key``
        表达：租户行的 ``scope_key`` 就是 tenant_id。

        ``after`` 是上一页最后一行 ``(created_at, policy_id)``，带主键消歧——
        同一时刻发布的两条策略只按时间翻页会漏行。
        """
        where = (
            "p.status = 'active'"
            " AND (p.scope_key = :sk"
            "      OR (p.scope_key = 'platform'"
            "          AND NOT EXISTS ("
            "              SELECT 1 FROM account_business_policy q"
            "               WHERE q.scope_key = :sk AND q.status = 'active'"
            "                 AND q.policy_key = p.policy_key)))"
        )
        params: dict[str, Any] = {"sk": tenant_id, "lim": int(limit)}
        if policy_key is not None:
            where += " AND p.policy_key = :pk"
            params["pk"] = policy_key
        if after is not None:
            where += (
                " AND (p.created_at < :after_t"
                " OR (p.created_at = :after_t AND p.policy_id < :after_i))"
            )
            params["after_t"], params["after_i"] = after[0], after[1]
        rows = (
            await session.execute(
                text(
                    "SELECT p.policy_id, p.policy_key, p.version_no,"
                    " p.schema_version, p.policy_body, p.activated_at,"
                    " p.created_at, p.scope_key"
                    "  FROM account_business_policy p"
                    f" WHERE {where}"
                    " ORDER BY p.created_at DESC, p.policy_id DESC LIMIT :lim"
                ),
                params,
            )
        ).mappings().all()
        return [
            {
                **dict(r),
                "policy_body": _json_out(r["policy_body"]),
                "created_at": ensure_utc(r["created_at"]),
            }
            for r in rows
        ]

    async def list_versions(
        self, session: AsyncSession, *, policy_key: str, scope_key: str
    ) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    "SELECT policy_id, version_no, status, schema_version,"
                    " activated_at, created_at"
                    "  FROM account_business_policy"
                    " WHERE scope_key = :sk AND policy_key = :pk"
                    " ORDER BY version_no DESC"
                ),
                {"sk": scope_key, "pk": policy_key},
            )
        ).mappings().all()
        return [{**dict(r), "created_at": ensure_utc(r["created_at"])} for r in rows]


class AdminOperationRepository:
    """运维操作（**双人复核**）。"""

    async def request(
        self,
        session: AsyncSession,
        *,
        action_key: str,
        target_service: str,
        target_resource_type: str,
        requester_operator_id: str,
        request_body: dict,
        idempotency_key: str,
        command_id: str,
        authentication_context: dict,
        ttl_seconds: int = 1800,
        target_tenant_id: str | None = None,
        target_resource_id: str | None = None,
        approval_required: bool = True,
    ) -> dict:
        """发起运维操作。

        两个唯一键：
        - ``uk (requester_operator_id, idempotency_key)`` 幂等
        - ``uk (command_id)`` 全局命令幂等

        ``authentication_context`` 必存——运维操作必须能追溯
        「当时用的什么凭据、什么会话」，事后审计的唯一依据。
        """
        for fname, v in (
            ("action_key", action_key),
            ("target_service", target_service),
            ("target_resource_type", target_resource_type),
            ("requester_operator_id", requester_operator_id),
            ("idempotency_key", idempotency_key),
            ("command_id", command_id),
        ):
            if not v or not v.strip():
                raise ValidationError(
                    message=f"{fname} 不能为空", reason=ReasonCode.VALIDATION_FAILED
                )
        if not authentication_context:
            raise ValidationError(
                message="authentication_context 不能为空（审计必需）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if ttl_seconds <= 0:
            raise ValidationError(
                message="ttl_seconds 必须 > 0", reason=ReasonCode.VALIDATION_FAILED
            )

        existing = (
            await session.execute(
                text(
                    "SELECT operation_id, status, revision FROM account_admin_operation"
                    " WHERE requester_operator_id = :r AND idempotency_key = :ik"
                    " LIMIT 1"
                ),
                {"r": requester_operator_id, "ik": idempotency_key},
            )
        ).mappings().first()
        if existing:
            return {
                "operation_id": str(existing["operation_id"]),
                "status": str(existing["status"]),
                "revision": int(existing["revision"]),
                "created": False,
            }

        opid = _new_id("aop")
        now = datetime.now(UTC)
        await session.execute(
            text(
                "INSERT INTO account_admin_operation ("
                " operation_id, action_key, target_tenant_id, target_service,"
                " target_resource_type, target_resource_id, requester_operator_id,"
                " approver_operator_id, approval_required, request_body,"
                " request_hash, idempotency_key, command_id, status,"
                " authentication_context, expires_at, approved_at, executed_at,"
                " result_summary, error_code, created_at, updated_at, revision"
                ") VALUES ("
                " :opid, :ak, :tten, :tsvc,"
                " :trtype, :trid, :req,"
                " NULL, :appr, CAST(:body AS JSON),"
                " :rhash, :ikey, :cmd, :st,"
                " CAST(:actx AS JSON), :exp, NULL, NULL,"
                " NULL, NULL, :now, :now, 1)"
            ),
            {
                "opid": opid,
                "ak": action_key[:96],
                "tten": target_tenant_id,
                "tsvc": target_service,
                "trtype": target_resource_type,
                "trid": target_resource_id,
                "req": requester_operator_id,
                "appr": 1 if approval_required else 0,
                "body": _j(request_body),
                "rhash": _hash32(request_body),
                "ikey": idempotency_key[:128],
                "cmd": command_id,
                "st": "pending_approval" if approval_required else "approved",
                "actx": _j(authentication_context),
                "exp": to_db_naive(now + timedelta(seconds=ttl_seconds)),
                "now": to_db_naive(now),
            },
        )
        return {
            "operation_id": opid,
            "status": "pending_approval" if approval_required else "approved",
            "revision": 1,
            "created": True,
        }

    async def approve(
        self,
        session: AsyncSession,
        *,
        operation_id: str,
        approver_operator_id: str,
        expected_revision: int,
    ) -> None:
        """审批。**不能审批自己发起的**。"""
        if not approver_operator_id.strip():
            raise ValidationError(
                message="approver_operator_id 不能为空",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        now = datetime.now(UTC)
        spec = CasSpec(
            table="account_admin_operation",
            scope={"operation_id": operation_id},
            assignments={
                "status": "approved",
                "approver_operator_id": approver_operator_id,
                "approved_at": to_db_naive(now),
            },
            extra_where=[
                "status = 'pending_approval'",
                "expires_at > :__now",
                "requester_operator_id <> :approver",
            ],
        )
        sql, params = spec.build(expected_revision=expected_revision)
        params["approver"] = approver_operator_id
        result = await session.execute(text(sql), params)
        if (result.rowcount or 0) != 1:
            row = (
                await session.execute(
                    text(
                        "SELECT status, requester_operator_id FROM account_admin_operation"
                        " WHERE operation_id = :o"
                    ),
                    {"o": operation_id},
                )
            ).mappings().first()
            if row and row["requester_operator_id"] == approver_operator_id:
                raise ConflictError(
                    message="不能审批自己发起的运维操作（职责分离）",
                    reason=ReasonCode.AUTH_SELF_APPROVAL_DENIED,
                )
            raise ConflictError(
                message="操作不是待审批状态或已过期",
                reason=ReasonCode.REVISION_CONFLICT,
            )

    async def reject(
        self, session: AsyncSession, *, operation_id: str,
        approver_operator_id: str, expected_revision: int, error_code: str | None = None,
    ) -> None:
        spec = CasSpec(
            table="account_admin_operation",
            scope={"operation_id": operation_id},
            assignments={
                "status": "rejected",
                "approver_operator_id": approver_operator_id,
                "error_code": error_code,
            },
            extra_where=["status = 'pending_approval'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="操作不是待审批状态",
        )

    async def mark_executed(
        self,
        session: AsyncSession,
        *,
        operation_id: str,
        expected_revision: int,
        result_summary: dict | None = None,
        ok: bool = True,
        error_code: str | None = None,
    ) -> None:
        """标记已执行。**必须是 ``approved`` 才能执行**。"""
        now = datetime.now(UTC)
        spec = CasSpec(
            table="account_admin_operation",
            scope={"operation_id": operation_id},
            assignments={
                "status": "executed" if ok else "failed",
                "executed_at": to_db_naive(now),
                "result_summary": _j(result_summary) if result_summary else None,
                "error_code": error_code,
            },
            extra_where=["status = 'approved'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="操作未审批或已执行",
        )

    async def expire_stale(
        self, session: AsyncSession, *, limit: int = 100
    ) -> int:
        """把**已过期但仍停在非终态**的操作标 ``expired``。返回受影响行数。

        ## 为什么必须有人做这件事

        `MG-12` 在读取时会用 `is_expired()` 挡住「过期还想执行」，
        `approve()` 的 CAS 也带 `expires_at > :__now`——**这两个都是读时防御**。
        但 `account_admin_operation.status` 这一列本身**没人推进**：过期的
        ``pending_approval`` / ``approved`` 会永远停在原状态。

        后果不是安全漏洞（读时挡住了），而是**观测失真**：
        - `MG-13` 的 `RuntimeSummary.operations_by_status` 长期虚高 approved；
        - 运维看到「一堆待处理」去查，实际全是过期垃圾；
        - `NON_TERMINAL_STATUSES`（`admin_deps.py:488`）把它们当「仍在流程中」，
          于是任何「列表里还有未收敛操作」的判断都失真。

        ## 只扫非终态

        ``rejected`` / ``executed`` / ``failed`` / ``expired`` 都是终态，
        再扫一遍会不断刷 `revision`，导致前端 CAS 一直失败。

        ## 与 `common/workflow.py::expire_stale` 的区别

        那个是审批流的通用实现，只处理 ``pending``；本条要同时处理
        ``pending_approval`` 与 ``approved``（**已批准但过期未执行**——
        这正是 `MG-12` 缺适配器期间最常见的状态）。
        """
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                "UPDATE account_admin_operation"
                "   SET status = 'expired', updated_at = :now, revision = revision + 1"
                " WHERE status IN ('pending_approval', 'approved')"
                "   AND expires_at <= :now LIMIT :lim"
            ),
            {"now": to_db_naive(now), "lim": int(limit)},
        )
        return result.rowcount or 0

    async def get(
        self, session: AsyncSession, *, operation_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    "SELECT operation_id, action_key, target_tenant_id,"
                    " target_service, target_resource_type, target_resource_id,"
                    " requester_operator_id, approver_operator_id, status,"
                    " approval_required, request_body, authentication_context,"
                    " expires_at, approved_at, executed_at, result_summary,"
                    " error_code, revision, created_at"
                    "  FROM account_admin_operation WHERE operation_id = :o"
                ),
                {"o": operation_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        for k in ("request_body", "authentication_context", "result_summary"):
            d[k] = _json_out(d[k])
        for k in ("expires_at", "approved_at", "executed_at", "created_at"):
            if d.get(k) is not None:
                d[k] = ensure_utc(d[k])
        return d


class MembershipScopeRepository:
    """成员资源级授权。"""

    async def grant(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        membership_id: str,
        resource_type: str,
        resource_id: str,
        actions: list[str],
        include_descendants: bool = False,
        expires_at: datetime | None = None,
    ) -> dict:
        """授予资源权限。

        ``uk (tenant, membership_id, resource_type, resource_id)``
        ——一个成员对一个资源只有一条授权记录，改权限是 UPDATE 而非新增。

        ## ``include_descendants``

        层级资源（如素材分类树）是否把权限下延到子节点。
        默认 `False`：显式授权比隐式继承安全，
        尤其在有「共享给外部协作者」的语义时。
        """
        if not resource_type.strip() or not resource_id.strip():
            raise ValidationError(
                message="resource_type / resource_id 不能为空",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not actions:
            raise ValidationError(
                message="actions 不能为空（授权必须有具体动作）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        for a in actions:
            if not a or not a.strip():
                raise ValidationError(
                    message="actions 不能含空字符串",
                    reason=ReasonCode.VALIDATION_FAILED,
                )

        existing = (
            await session.execute(
                text(
                    "SELECT grant_id, revision FROM account_membership_scope"
                    " WHERE tenant_id = :t AND membership_id = :m"
                    "   AND resource_type = :rt AND resource_id = :rid"
                ),
                {
                    "t": tenant_id, "m": membership_id,
                    "rt": resource_type, "rid": resource_id,
                },
            )
        ).mappings().first()
        if existing:
            await cas_update(
                session,
                CasSpec(
                    table="account_membership_scope",
                    scope={"grant_id": existing["grant_id"]},
                    assignments={
                        "actions": _j(sorted(set(actions))),
                        "include_descendants": 1 if include_descendants else 0,
                        "expires_at": to_db_naive(expires_at) if expires_at else None,
                    },
                ),
                expected_revision=int(existing["revision"]),
                conflict_message="授权已被修改",
            )
            return {
                "grant_id": str(existing["grant_id"]),
                "updated": True,
            }

        gid = _new_id("grant")
        now = datetime.now(UTC)
        await session.execute(
            text(
                "INSERT INTO account_membership_scope ("
                " grant_id, tenant_id, membership_id, resource_type,"
                " resource_id, actions, expires_at, created_at, updated_at,"
                " revision, include_descendants"
                ") VALUES ("
                " :gid, :t, :m, :rt,"
                " :rid, CAST(:acts AS JSON), :exp, :now, :now,"
                " 1, :inc)"
            ),
            {
                "gid": gid,
                "t": tenant_id,
                "m": membership_id,
                "rt": resource_type,
                "rid": resource_id,
                "acts": _j(sorted(set(actions))),
                "exp": to_db_naive(expires_at) if expires_at else None,
                "now": to_db_naive(now),
                "inc": 1 if include_descendants else 0,
            },
        )
        return {"grant_id": gid, "updated": False}

    async def list_by_resource(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        resource_type: str,
        resource_id: str,
    ) -> list[dict]:
        """列出某资源上的全部授权行（补种/批量合并用）。"""
        rows = (
            await session.execute(
                text(
                    "SELECT grant_id, membership_id, actions, include_descendants,"
                    " expires_at, revision"
                    "  FROM account_membership_scope"
                    " WHERE tenant_id = :t AND resource_type = :rt"
                    "   AND resource_id = :rid"
                ),
                {"t": tenant_id, "rt": resource_type, "rid": resource_id},
            )
        ).mappings().all()
        out = []
        for r in rows:
            d = dict(r)
            d["actions"] = _json_out(d["actions"]) or []
            d["expires_at"] = ensure_utc(d["expires_at"]) if d["expires_at"] else None
            out.append(d)
        return out

    async def insert_many(
        self, session: AsyncSession, rows: list[dict]
    ) -> int:
        """批量插入授权行（executemany）。``rows`` 每项：
        ``membership_id / resource_type / resource_id / actions``。

        **不覆盖**已有行；调用方需先 ``list_by_resource`` 排除已存在的成员。
        """
        if not rows:
            return 0
        now = to_db_naive(datetime.now(UTC))
        payload = []
        for r in rows:
            payload.append(
                {
                    "gid": _new_id("grant"),
                    "t": r["tenant_id"],
                    "m": r["membership_id"],
                    "rt": r["resource_type"],
                    "rid": r["resource_id"],
                    "acts": _j(sorted(set(r["actions"]))),
                    "exp": None,
                    "now": now,
                    "inc": 0,
                }
            )
        await session.execute(
            text(
                "INSERT INTO account_membership_scope ("
                " grant_id, tenant_id, membership_id, resource_type,"
                " resource_id, actions, expires_at, created_at, updated_at,"
                " revision, include_descendants"
                ") VALUES ("
                " :gid, :t, :m, :rt,"
                " :rid, CAST(:acts AS JSON), :exp, :now, :now,"
                " 1, :inc)"
            ),
            payload,
        )
        return len(payload)

    async def add_actions(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        grant_id: str,
        merged_actions: list[str],
        expected_revision: int,
    ) -> None:
        """只更新 ``actions``（合并式补种）：**不动** ``include_descendants`` /
        ``expires_at``（保留管理员设置的下延与期限）。"""
        await cas_update(
            session,
            CasSpec(
                table="account_membership_scope",
                scope={"tenant_id": tenant_id, "grant_id": grant_id},
                assignments={"actions": _j(sorted(set(merged_actions)))},
            ),
            expected_revision=expected_revision,
            conflict_message="授权已被修改",
        )

    async def list_for_membership(
        self, session: AsyncSession, *, tenant_id: str, membership_id: str
    ) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    "SELECT grant_id, resource_type, resource_id, actions,"
                    " include_descendants, expires_at, revision"
                    "  FROM account_membership_scope"
                    " WHERE tenant_id = :t AND membership_id = :m"
                ),
                {"t": tenant_id, "m": membership_id},
            )
        ).mappings().all()
        out = []
        for r in rows:
            d = dict(r)
            d["actions"] = _json_out(d["actions"]) or []
            d["expires_at"] = ensure_utc(d["expires_at"]) if d["expires_at"] else None
            out.append(d)
        return out

    async def check(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        membership_id: str,
        resource_type: str,
        resource_id: str,
        action: str,
    ) -> dict:
        """检查某成员对某资源是否有某动作。

        **过期的授权视为无效**——不删行但拒绝，保留审计痕迹。
        """
        row = (
            await session.execute(
                text(
                    "SELECT grant_id, actions, expires_at FROM account_membership_scope"
                    " WHERE tenant_id = :t AND membership_id = :m"
                    "   AND resource_type = :rt AND resource_id = :rid"
                ),
                {
                    "t": tenant_id, "m": membership_id,
                    "rt": resource_type, "rid": resource_id,
                },
            )
        ).mappings().first()
        if not row:
            return {"allowed": False, "reason": "no_grant"}
        if row["expires_at"] is not None and ensure_utc(row["expires_at"]) <= datetime.now(UTC):
            return {"allowed": False, "reason": "expired"}
        acts = _json_out(row["actions"]) or []
        if action not in acts:
            return {"allowed": False, "reason": "action_not_granted"}
        return {"allowed": True, "reason": None, "grant_id": str(row["grant_id"])}

    async def revoke(
        self, session: AsyncSession, *, tenant_id: str, grant_id: str
    ) -> bool:
        """撤销授权（硬删，因为授权本身不是审计对象）。"""
        result = await session.execute(
            text(
                "DELETE FROM account_membership_scope"
                " WHERE tenant_id = :t AND grant_id = :g"
            ),
            {"t": tenant_id, "g": grant_id},
        )
        return (result.rowcount or 0) == 1


class PlatformOperatorRepository:
    """平台运营身份（OIDC 绑定）。"""

    async def upsert_from_oidc(
        self,
        session: AsyncSession,
        *,
        oidc_issuer: str,
        oidc_subject: str,
        display_name: str,
        role_codes: list[str],
        linked_account_id: str | None = None,
        status: str = "active",
    ) -> dict:
        """按 ``(issuer, subject)`` 建或更新。

        ``uk (oidc_issuer, oidc_subject)`` 是**身份的唯一真身**——
        同一 IdP 的同一 subject 只能对应一个运营身份。

        **角色变更要递增 ``permission_version``**：权限缓存与
        已签发的会话都靠这个版本号判断是否需要刷新。
        """
        if not oidc_issuer.strip() or not oidc_subject.strip():
            raise ValidationError(
                message="oidc_issuer / oidc_subject 不能为空",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not display_name.strip():
            raise ValidationError(
                message="display_name 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if status not in OPERATOR_STATUS:
            raise ValidationError(
                message=f"非法 status {status}；允许 {sorted(OPERATOR_STATUS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        for r in role_codes:
            if not r or not r.strip():
                raise ValidationError(
                    message="role_codes 不能含空字符串",
                    reason=ReasonCode.VALIDATION_FAILED,
                )

        row = (
            await session.execute(
                text(
                    "SELECT operator_id, role_codes, revision"
                    "  FROM account_platform_operator"
                    " WHERE oidc_issuer = :iss AND oidc_subject = :sub"
                ),
                {"iss": oidc_issuer, "sub": oidc_subject},
            )
        ).mappings().first()

        now = datetime.now(UTC)
        if row:
            old_roles = _json_out(row["role_codes"]) or []
            roles_changed = sorted(old_roles) != sorted(set(role_codes))
            await cas_update(
                session,
                CasSpec(
                    table="account_platform_operator",
                    scope={"operator_id": row["operator_id"]},
                    assignments={
                        "display_name": display_name[:255],
                        "role_codes": _j(sorted(set(role_codes))),
                        "status": status,
                        "linked_account_id": linked_account_id,
                        "last_login_at": to_db_naive(now),
                    },
                ),
                expected_revision=int(row["revision"]),
                conflict_message="运营身份已被修改",
            )
            if roles_changed:
                # **只有角色变了才递增权限版本**。
                # CasSpec 的 assignments 是「列 = 绑定值」，不能写表达式，
                # 所以这里单独发一条 UPDATE 做自增。
                await session.execute(
                    text(
                        "UPDATE account_platform_operator"
                        "   SET permission_version = permission_version + 1"
                        " WHERE operator_id = :o"
                    ),
                    {"o": row["operator_id"]},
                )
            return {
                "operator_id": str(row["operator_id"]),
                "roles_changed": roles_changed,
                "created": False,
            }

        oid = _new_id("opr")
        await session.execute(
            text(
                "INSERT INTO account_platform_operator ("
                " operator_id, linked_account_id, oidc_issuer, oidc_subject,"
                " display_name, role_codes, status, permission_version,"
                " last_login_at, created_at, updated_at, revision"
                ") VALUES ("
                " :oid, :link, :iss, :sub,"
                " :name, CAST(:roles AS JSON), :st, 1,"
                " :now, :now, :now, 1)"
            ),
            {
                "oid": oid,
                "link": linked_account_id,
                "iss": oidc_issuer,
                "sub": oidc_subject[:255],
                "name": display_name[:255],
                "roles": _j(sorted(set(role_codes))),
                "st": status,
                "now": to_db_naive(now),
            },
        )
        return {"operator_id": oid, "roles_changed": True, "created": True}

    async def get(
        self, session: AsyncSession, *, operator_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    "SELECT operator_id, linked_account_id, oidc_issuer,"
                    " oidc_subject, display_name, role_codes, status,"
                    " permission_version, last_login_at, revision, created_at"
                    "  FROM account_platform_operator WHERE operator_id = :o"
                ),
                {"o": operator_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["role_codes"] = _json_out(d["role_codes"]) or []
        for k in ("last_login_at", "created_at"):
            if d.get(k) is not None:
                d[k] = ensure_utc(d[k])
        return d

    async def find_for_login(
        self, session: AsyncSession, *, issuer: str, subject: str
    ) -> dict | None:
        """按 **``(issuer, subject)`` 精确匹配**取登录所需的最小字段。

        为什么不用 ``upsert_from_oidc`` 顺带取：那个方法会**按 claim 改写
        role_codes/status**，登录时这么做等于让 IdP 决定后台岗位——
        `27:71`「身份绑定(issuer,subject)，不按email同名自动合并」，
        岗位变更只能走 ``operator.set_roles`` 的双人审批（`27:247`）。

        也不按 email/display_name 匹配：那是最典型的账号接管面。

        ``status`` 一并返回，由调用方拒绝非 ``active``（**不在这里抛错**，
        仓储只负责取数，策略在 application 层）。
        """
        if not issuer or not subject:
            return None
        row = (
            await session.execute(
                text(
                    "SELECT operator_id, display_name, role_codes, status,"
                    " permission_version, revision, last_login_at"
                    "  FROM account_platform_operator"
                    " WHERE oidc_issuer = :iss AND oidc_subject = :sub"
                ),
                {"iss": issuer, "sub": subject},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["role_codes"] = _json_out(d["role_codes"]) or []
        if d.get("last_login_at") is not None:
            d["last_login_at"] = ensure_utc(d["last_login_at"])
        return d

    async def mark_login(
        self, session: AsyncSession, *, operator_id: str, at: datetime
    ) -> None:
        """记录「通过 MFA 并建立后台会话」的时间（`ddl-DB-01.sql:266` 列注释）。

        **只写 ``last_login_at``**：登录不是岗位变更，绝不能顺手改
        ``role_codes`` / ``permission_version`` / ``status``——
        那会把「谁能进后台」变成 IdP claim 说了算。
        """
        await session.execute(
            text(
                "UPDATE account_platform_operator"
                "   SET last_login_at = :now"
                " WHERE operator_id = :o"
            ),
            {"now": to_db_naive(at), "o": operator_id},
        )
