"""``SuggestionApplyPort`` 的 plan 侧实现（`apply_suggestion` **唯一写入口**）。

依据：

- `03` §4：``apply_suggestion`` 归 plan（「不由 insight 写 plan 库」）。
- `31` §6：当前授权**先于**幂等回执；同键异 hash 拒绝；结束源 UoW 再调目标独立 UoW。
- `31` §7.1：Inbox ``(source_service, event_id, consumer)`` 唯一且 payload_hash 一致。
- `31` §16.1 / `AGENTS.md`：不持锁等其它模块；跨模块只走 typed port。

## 事务与锁顺序（为什么是这个顺序）

1. **先授权、后开事务**：``AuthorizationPort.assert_capability`` 自开 account UoW。
   放在 plan 事务之前，才不会「持着 plan 行锁等 account 查询」。
2. 开 plan UoW → Inbox 占位（``plan_inbox_receipt``）→ ``lock_row(plan_plan)``
   → 复核 → 条件 UPDATE → ``mark_processed`` → 一次 ``commit``。
3. 被拒绝（权限/版本/状态/范围）的分支**不落任何业务行**：显式 ``rollback`` 掉
   Inbox 占位后返回安全回执。下次同一命令重投会重新复核——不会出现
   「一条失败收据把后来的合法重试永久挡死」。
4. 别的写者留下的 ``failed`` 收据：``InboxRepository`` 没有 failed→processed 的迁移，
   同 hash 时删除该失败收据后重新占位（``failed`` 允许重试）；异 hash 一律
   ``duplicate_conflict`` 且不覆盖。

## Inbox 去重键是**租户级**（不是库级）

`common.outbox._scope()` 按「library > workspace > tenant」选 `scope_key`；若按
library 传入，同 `command_id` 换个库/工作空间就是**另一条收据**，同一命令会在
另一个计划上二次生效（P1-2）。所以 `begin()` 只传 `tenant_id`（`scope_key =
tenant_id`），`workspace_id` / `library_id` 留在 `canonical_payload` 里进
`payload_hash`：同租户内同 `command_id` 换库/换空间 → 命中原收据、hash 不同 →
`duplicate_conflict`；完全相同的命令 → `replayed`。`plan_inbox_receipt` 的唯一键
`(scope_key, source_service, consumer_name, event_id)` 不用改。

`INSERT ... SELECT ... WHERE NOT EXISTS` 不是原子的：并发同 event 两个占位都通过
`NOT EXISTS` 时，后者撞唯一键抛 `IntegrityError`。`_begin_or_existing()` 捕获后
回滚该语句并按唯一键重读原收据，再走同一套 hash/状态判定（replayed /
duplicate_conflict），不把并发变成 500。

## 为什么不写 Outbox 事件

``plan_outbox_event.destination`` 必须是**已注册的 Celery 任务名**
（见 ``tests/unit/test_outbox_destinations.py``）。本仓没有「建议已应用」的消费者
任务，写模块名（如 ``insight``）只会变成必转 dead 的毒事件；本轮不新增任务名/队列，
所以只落 Inbox 回执 + 计划行，不发事件。
"""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING, Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from sparkrise.common.contracts.errors import ConflictError
from sparkrise.common.db import session_scope
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.outbox import InboxRepository, payload_hash
from sparkrise.modules.plan.application.ports.suggestion_apply import (
    APPLICABLE_PLAN_STATUS,
    CONSUMER_NAME,
    REQUIRED_CAPABILITY,
    SOURCE_SERVICE,
    SUGGESTION_APPLY_OUTCOMES,
    SUCCESS_OUTCOMES,
    SuggestionApplyCommand,
    SuggestionApplyOutcome,
    SuggestionApplyReceipt,
    canonical_payload,
    stable_event_id,
)
from sparkrise.modules.plan.infrastructure.persistence.repositories import PlanRepository

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

    from sparkrise.modules.account.application.ports.authorization import (
        AuthorizationPort,
    )

log = get_logger("plan.suggestion_apply")

_MODULE = "plan"

#: 非成功 outcome → 对外 wire 错误码（C6 据此映射 HTTP）；成功与 ``replayed`` 为 None
_ERROR_CODE_BY_OUTCOME: dict[str, str] = {
    "forbidden": "E0003",
    "plan_not_found": "E0004",
    "plan_state_conflict": "E0005",
    "plan_revision_conflict": "E0009",
    "duplicate_conflict": "E0010",
}


def _reject(
    outcome: SuggestionApplyOutcome,
    *,
    detail: str,
    plan_id: str | None = None,
) -> SuggestionApplyReceipt:
    return SuggestionApplyReceipt(
        outcome=outcome,
        plan_id=plan_id,
        plan_revision_after=None,
        applied_plan_id=None,
        error_code=_ERROR_CODE_BY_OUTCOME.get(outcome),
        detail=detail,
    )


def _not_converged() -> SuggestionApplyReceipt:
    """同 event_id 的既有收据还没收敛到终态（或缺失）：保守拒绝，不重复生效。"""
    return _reject(
        "duplicate_conflict", detail="同一命令已有未收敛的收据，拒绝重复生效"
    )


def _forbidden(auth_reason: str) -> SuggestionApplyReceipt:
    # auth_reason 是 account 端口的 4 个稳定码之一（不含内部 ID），可安全进回执
    return _reject(
        "forbidden",
        detail=f"当前账号缺少 {REQUIRED_CAPABILITY} 写权限（{auth_reason}）",
    )


def _dump_receipt(receipt: SuggestionApplyReceipt) -> str:
    """回执 → 安全 JSON（存入 Inbox ``result_ref``，≤1024；无正文/堆栈）。"""
    return json.dumps(
        {
            "outcome": receipt.outcome,
            "plan_id": receipt.plan_id,
            "plan_revision_after": receipt.plan_revision_after,
            "applied_plan_id": receipt.applied_plan_id,
            "error_code": receipt.error_code,
            "detail": receipt.detail,
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def _receipt_from_ref(raw: Any) -> SuggestionApplyReceipt | None:
    """解析 Inbox ``result_ref``；损坏/未知 outcome 返回 ``None``（不猜）。"""
    if not raw:
        return None
    try:
        data = json.loads(raw) if isinstance(raw, (str, bytes, bytearray)) else raw
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    outcome = data.get("outcome")
    if outcome not in SUGGESTION_APPLY_OUTCOMES:
        return None
    rev = data.get("plan_revision_after")
    if rev is not None:
        try:
            rev = int(rev)
        except (TypeError, ValueError):
            return None
    plan_id = data.get("plan_id")
    applied_plan_id = data.get("applied_plan_id")
    error_code = data.get("error_code")
    detail = data.get("detail")
    return SuggestionApplyReceipt(
        outcome=outcome,
        plan_id=str(plan_id) if plan_id is not None else None,
        plan_revision_after=rev,
        applied_plan_id=str(applied_plan_id) if applied_plan_id is not None else None,
        error_code=str(error_code) if error_code is not None else None,
        detail=str(detail) if detail is not None else "",
    )


def _check_target(
    row: dict[str, Any] | None, command: SuggestionApplyCommand
) -> tuple[SuggestionApplyOutcome, str] | None:
    """复核目标计划行；通过返回 ``None``，否则 ``(outcome, 安全短句)``。

    顺序有讲究：先「存在且同范围」再「版本」再「状态」——跨租户/跨库/跨节点
    一律按**不存在**处理（不披露存在性），版本冲突与状态冲突才区分。
    """
    if row is None or row.get("deleted_at") is not None:
        return "plan_not_found", "目标计划不存在"
    if (
        str(row.get("workspace_id")) != command.workspace_id
        or str(row.get("library_id")) != command.library_id
        or str(row.get("business_node_id")) != command.business_node_id
    ):
        return "plan_not_found", "目标计划不存在"
    if int(row["revision"]) != command.target_plan_revision:
        return "plan_revision_conflict", "目标计划版本已变化，请刷新后重试"
    if str(row["status"]) not in APPLICABLE_PLAN_STATUS:
        return "plan_state_conflict", "目标计划当前状态不可应用建议"
    return None


def _replayed(stored: SuggestionApplyReceipt) -> SuggestionApplyReceipt:
    if stored.outcome not in SUCCESS_OUTCOMES:
        return _reject(
            "duplicate_conflict",
            detail="同一命令的既有回执不是成功结局，拒绝覆盖",
        )
    return SuggestionApplyReceipt(
        outcome="replayed",
        plan_id=stored.plan_id,
        plan_revision_after=stored.plan_revision_after,
        applied_plan_id=stored.applied_plan_id,
        error_code=None,
        detail="同一命令已应用，返回原回执（重放）",
    )


async def _existing_payload_hash(db: AsyncSession, receipt_id: str) -> bytes | None:
    """读既有 Inbox 收据的 ``payload_hash``（plan 本模块表）。

    ``InboxRepository.begin`` 的未命中分支只回 status/result_ref，不回 hash；
    异 hash 必须与「同 hash 已完成」区分开（`31` §7.1），所以直接读本表这一列。
    """
    row = (
        await db.execute(
            text(
                "SELECT payload_hash FROM plan_inbox_receipt"
                " WHERE receipt_id = :rid LIMIT 1"
            ),
            {"rid": receipt_id},
        )
    ).mappings().first()
    if not row or row.get("payload_hash") is None:
        return None
    raw = row["payload_hash"]
    return bytes(raw) if not isinstance(raw, str) else raw.encode("utf-8")


async def _delete_failed_receipt(db: AsyncSession, receipt_id: str) -> None:
    """删除一条同 hash 的 ``failed`` 收据，让本次重投可以重新占位（failed 允许重试）。"""
    await db.execute(
        text(
            "DELETE FROM plan_inbox_receipt"
            " WHERE receipt_id = :rid AND status = 'failed'"
        ),
        {"rid": receipt_id},
    )


async def _read_existing_receipt(
    db: AsyncSession,
    *,
    scope_key: str,
    source_service: str,
    consumer_name: str,
    event_id: str,
) -> dict[str, Any] | None:
    """按 Inbox 唯一键直读既有收据（并发唯一键冲突后的重读，形状同 ``begin`` 未命中）。"""
    row = (
        await db.execute(
            text(
                "SELECT receipt_id, status, result_ref FROM plan_inbox_receipt"
                " WHERE scope_key = :skey AND source_service = :svc"
                "   AND consumer_name = :cname AND event_id = :eid LIMIT 1"
            ),
            {
                "skey": scope_key,
                "svc": source_service,
                "cname": consumer_name,
                "eid": event_id,
            },
        )
    ).mappings().first()
    if not row:
        return None
    return {
        "claimed": False,
        "receipt_id": row["receipt_id"],
        "status": row["status"],
        "result_ref": row["result_ref"],
    }


async def _begin_or_existing(db: AsyncSession, inbox: InboxRepository, **kwargs: Any) -> dict[str, Any]:
    """``InboxRepository.begin`` + 并发唯一键兜底。

    ``INSERT ... SELECT ... WHERE NOT EXISTS`` 非原子：并发同 event 时后者可能撞
    唯一键（SQLAlchemy 抛 ``IntegrityError``；sqlite 替身直接抛
    ``sqlite3.IntegrityError``）。回滚这条失败语句后按唯一键重读既有收据，
    交给调用方按 hash/状态判 replayed / duplicate_conflict——并发不表现成 500。
    """
    try:
        return await inbox.begin(db, **kwargs)
    except (IntegrityError, sqlite3.IntegrityError):
        await db.rollback()
        existing = await _read_existing_receipt(
            db,
            scope_key=str(kwargs["tenant_id"]),
            source_service=str(kwargs["source_service"]),
            consumer_name=str(kwargs["consumer_name"]),
            event_id=str(kwargs["event_id"]),
        )
        # 读不到（对方又回滚了）：不猜，按「未收敛」交调用方决定重投
        return existing or {
            "claimed": False,
            "receipt_id": None,
            "status": None,
            "result_ref": None,
        }


async def _inspect_existing(
    db: AsyncSession, begun: dict[str, Any], payload: dict[str, Any]
) -> tuple[SuggestionApplyReceipt | None, str | None]:
    """检查既有 Inbox 收据：返回 ``(终态回执, 可重试的失败收据 ID)``，两者恰有一个非空。

    - 异 hash（无论旧收据什么状态）→ ``duplicate_conflict``，不覆盖（`31` §7.1）
    - 同 hash + ``processed`` → 原回执重放（``replayed``）
    - 同 hash + ``failed`` → 交回调用方删除后重占位（允许重试）
    - 同 hash + ``received``（他者未收敛）或收据缺失 → 保守拒绝，不重复生效
    """
    receipt_id = begun.get("receipt_id")
    if not receipt_id:
        return _not_converged(), None
    rid = str(receipt_id)
    if await _existing_payload_hash(db, rid) != payload_hash(payload):
        return (
            _reject(
                "duplicate_conflict",
                detail="同一命令号已用于不同的载荷，拒绝覆盖原回执",
            ),
            None,
        )
    status = begun.get("status")
    if status == "processed":
        stored = _receipt_from_ref(begun.get("result_ref"))
        if stored is None:
            return (
                _reject(
                    "duplicate_conflict",
                    detail="同一命令的既有回执不可解析，拒绝覆盖",
                ),
                None,
            )
        return _replayed(stored), None
    if status == "failed":
        return None, rid
    return _not_converged(), None


class PlanSuggestionApplyAdapter:
    """用 plan 自己的仓储实现 ``SuggestionApplyPort``。**自开 UoW，不接收外部 Session**。"""

    def __init__(self, engine: AsyncEngine, authz: AuthorizationPort) -> None:
        self._engine = engine
        self._authz = authz

    # ---------------- 授权（事务外） ----------------

    async def _authorize(self, command: SuggestionApplyCommand):
        # 当前写权走 account 的只读端口（自开 UoW）；异常不吞，由调用方映射 503
        return await self._authz.assert_capability(
            tenant_id=command.tenant_id,
            account_id=command.actor_account_id,
            workspace_id=command.workspace_id,
            library_id=command.library_id,
            capability=REQUIRED_CAPABILITY,
        )

    # ---------------- 只读预检 ----------------

    async def precheck_apply(
        self, command: SuggestionApplyCommand
    ) -> SuggestionApplyReceipt:
        """只读预检：目标计划可应用 + actor 当前有写权。**不写任何表**。"""
        decision = await self._authorize(command)
        if not decision.allowed:
            return _forbidden(decision.reason)

        repo = PlanRepository()
        async with session_scope(self._engine) as db:
            row = await repo.get(
                db, tenant_id=command.tenant_id, plan_id=command.target_plan_id
            )
        problem = _check_target(row, command)
        if problem is not None:
            outcome, detail = problem
            return _reject(
                outcome,
                detail=detail,
                plan_id=(
                    command.target_plan_id if outcome != "plan_not_found" else None
                ),
            )
        # 预检未写库：outcome 取成功集合里的值，但版本/已应用 ID 留空（不得当「已应用」展示）
        return SuggestionApplyReceipt(
            outcome="applied",
            plan_id=command.target_plan_id,
            plan_revision_after=None,
            applied_plan_id=None,
            error_code=None,
            detail="预检通过（只读，未写入）",
        )

    # ---------------- 写入 ----------------

    async def apply_suggestion(
        self, command: SuggestionApplyCommand
    ) -> SuggestionApplyReceipt:
        # 1) 当前写权：在本域写事务之前完成（不持 plan 行锁等 account）
        decision = await self._authorize(command)
        if not decision.allowed:
            log.info(
                "建议应用被拒：当前无写权",
                extra=log_extra(
                    event_name="plan.suggestion_apply.forbidden",
                    operation_id=command.command_id,
                    safe_code=decision.reason,
                ),
            )
            return _forbidden(decision.reason)

        payload = canonical_payload(command)
        event_id = stable_event_id(command.command_id)
        inbox = InboxRepository(_MODULE)
        repo = PlanRepository()

        # 2) plan 自开 UoW：Inbox 占位 → 锁行 → 复核 → 条件更新 → 回执 → 一次提交
        async with session_scope(self._engine) as db:
            terminal, receipt_id = await self._claim_receipt(
                db, inbox, command, event_id=event_id, payload=payload
            )
            if terminal is not None:
                # 重放/冲突：不写业务，显式回滚关掉 Inbox 探测留下的空事务
                await db.rollback()
                return terminal
            assert receipt_id is not None  # _claim_receipt 的约定：claimed 时必给 receipt_id

            row = await repo.lock_for_suggestion_apply(
                db, tenant_id=command.tenant_id, plan_id=command.target_plan_id
            )
            problem = _check_target(row, command)
            if problem is not None:
                outcome, detail = problem
                # 失败不落业务、也不留收据占位：整 UoW 回滚后返回安全拒绝
                await db.rollback()
                return _reject(
                    outcome,
                    detail=detail,
                    plan_id=(
                        command.target_plan_id if outcome != "plan_not_found" else None
                    ),
                )

            try:
                applied = await repo.apply_suggestion_link(
                    db,
                    tenant_id=command.tenant_id,
                    plan_id=command.target_plan_id,
                    expected_revision=command.target_plan_revision,
                    suggestion_id=command.suggestion_id,
                )
            except ConflictError:
                # 锁内复核之后仍被改（或行已消失）：整 UoW 回滚，按版本冲突返回
                await db.rollback()
                return _reject(
                    "plan_revision_conflict",
                    detail="目标计划版本已变化，请刷新后重试",
                    plan_id=command.target_plan_id,
                )

            receipt = SuggestionApplyReceipt(
                outcome="applied",
                plan_id=command.target_plan_id,
                plan_revision_after=int(applied["revision"]),
                applied_plan_id=command.target_plan_id,
                error_code=None,
                detail="建议已应用到目标计划",
            )
            await inbox.mark_processed(
                db, receipt_id=receipt_id, result_ref=_dump_receipt(receipt)
            )
            await db.commit()
            log.info(
                "建议已应用",
                extra=log_extra(
                    event_name="plan.suggestion.applied",
                    operation_id=command.command_id,
                ),
            )
            return receipt

    # ---------------- Inbox 去重 ----------------

    async def _claim_receipt(
        self,
        db: AsyncSession,
        inbox: InboxRepository,
        command: SuggestionApplyCommand,
        *,
        event_id: str,
        payload: dict[str, Any],
    ) -> tuple[SuggestionApplyReceipt | None, str | None]:
        """Inbox 占位。返回 ``(终态回执, None)`` 或 ``(None, receipt_id)``。

        去重键是**租户级**：只传 ``tenant_id``（不传 workspace/library），同租户内
        同 ``command_id`` 换库/换空间也命中原收据；workspace/library 在
        ``canonical_payload`` 里进 hash，所以换库/换空间是异 hash → 冲突而非二次生效。

        未命中既有收据时 ``begin`` 能区分 claimed/not-claimed，但拿不到 hash；
        这里补读本表 ``payload_hash``：
        - 异 hash（无论旧收据什么状态）→ ``duplicate_conflict``，不覆盖
        - 同 hash + ``processed`` → 原回执重放（``replayed``）
        - 同 hash + ``failed`` → 删除失败收据后重新占位（允许重试）
        - 同 hash + ``received``（他者未收敛）→ ``duplicate_conflict``
        并发同 event 撞唯一键由 ``_begin_or_existing`` 兜底转成同上的重读判定。
        """
        kwargs: dict[str, Any] = {
            "event_id": event_id,
            "source_service": SOURCE_SERVICE,
            "consumer_name": CONSUMER_NAME,
            "payload": payload,
            # 只给 tenant_id：_scope 推导出 ("tenant", tenant_id)，跨库/跨空间同键
            "tenant_id": command.tenant_id,
        }
        begun = await _begin_or_existing(db, inbox, **kwargs)
        if begun["claimed"]:
            return None, str(begun["receipt_id"])

        terminal, failed_rid = await _inspect_existing(db, begun, payload)
        if failed_rid is None:
            return terminal, None

        # 同 hash 的 failed 收据：删除后重占位一次（failed 允许重试）
        await _delete_failed_receipt(db, failed_rid)
        begun = await _begin_or_existing(db, inbox, **kwargs)
        if begun["claimed"]:
            return None, str(begun["receipt_id"])
        terminal, failed_rid = await _inspect_existing(db, begun, payload)
        if failed_rid is not None:
            # 重占位被并发者抢先且仍是失败态：不无限重试，交调用方稍后再投
            return _not_converged(), None
        return terminal, None


__all__ = ["PlanSuggestionApplyAdapter"]
