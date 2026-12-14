"""ai 模块应用层编排：一次模型调用的完整生命周期。

**这是把 WL-146/147 的 9 个仓储真正串起来的那一层。**
仓储只保证单表不变量，编排负责跨表的顺序、事务边界与失败恢复。

## 完整链路（对齐 `24` §5 主业务链）

```
                     ┌─ 1. 报价（resolve 模型版本 + 定价）
                     │
                     ├─ 2. 预约（reserve_amount 在预算账户上占额度）
   begin_call ───────┤
                     ├─ 3. 建调用行（ai_provider_call，先落，带预生成 rsv id）
                     │
                     └─ 4. 建冻结行（ai_budget_reservation，FK 指向已存在的调用）
                              ↓
                        （返回 call_id / 租约信息，交给 worker 真正外呼）
                              ↓
   finish_call ──────┬─ 5. complete（写终态 + **清槽位**）
                     ├─ 6. 记费用分录（provider_charge_key 去重）
                     └─ 7. 结算（账户 reserved→spent）+ 冻结行 mark_settled
                              ↓
                     ┌─ 8. 追加 Outbox 事件（与结算同事务）

   abort_call ───────┴─ 释放冻结 + 清槽位（不产生费用）
```

## 三个刻意的设计决定

### 1. 「占额度」与「建冻结行」必须都在**同一个事务**里

`begin_call` 里先 `reserve_amount` 再插两行。若拆成两个事务：

- 第一段成功、第二段失败 → 额度被占了但没有任何冻结记录，
  **这笔额度永久泄漏**（没有 `expires_at` 可回收）
- 所以必须是「账户占额 + 冻结行落库」一起提交或一起回滚

### 2. 调用行**先于**冻结行插入

`ai_budget_reservation` 有 FK 指向 `ai_provider_call(tenant, call_id, currency)`，
而 `ai_provider_call.budget_reservation_id` **没有 FK**（WL-146 已核实）。
所以顺序是「先调用、后冻结」，冻结行的 FK 才指向已存在的父行。

### 3. `finish_call` 里的 Outbox 必须与结算**同事务**

若先提交结算、再单独写 Outbox：

- 结算成功但 Outbox 写失败 → 下游永远收不到「调用完成」事件，
  但它已经花了钱——两边数据永久不一致
- 反之若 Outbox 先提交、结算回滚 → 下游收到「已完成」去查，
  发现账户没扣钱

同事务提交后，Outbox 的 poller 会保证至少一次投递，消费侧用 Inbox 去重。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    PolicyNotConfiguredError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.db import to_db_naive
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.outbox import OutboxRepository
from sparkrise.modules.ai.application.dispatch import (
    DESTINATION_CALL_FINISHED,
    EVENT_CALL_REQUESTED,
    build_call_finished_envelope,
    build_provider_task_envelope,
    destination_for_lane,
    extract_prompt,
)
from sparkrise.modules.ai.application.finished_handler import CallFinishedPayload
from sparkrise.modules.ai.infrastructure.persistence.repositories import (
    BudgetAccountRepository,
    BudgetReservationRepository,
    CostEntryRepository,
    ModelVersionRepository,
    ProviderAccountRepository,
    ProviderCallRepository,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("ai.orchestrator")

#: 调用终态
TERMINAL_STATUSES: frozenset[str] = frozenset(
    {"succeeded", "failed", "timeout", "cancelled"}
)

#: Outbox 目的地 = 下行通知的任务名。
#:
#: **定义在 ``dispatch.py``**（唯一来源，与 ``EXTRA_TASK_SPECS`` 的键必须一致）：
#: 这里只是重导出，``tests/unit/test_ai_orchestrator.py`` 仍从这里 import。
#: 它**不是** 13 个队列任务名之一——在 ``runtime/celery_app.EXTRA_TASK_SPECS``
#: 里复用 ``ai.provider.batch`` 队列，由
#: ``modules/ai/application/finished_handler.py`` 消费。
#: 调用完成后通知下游模块做后续处理（asset 登记、production 推进等）。

#: 默认冻结额外余量（相对预估费用）。
#: 预估价通常低估（输出长度不可控），留 20% 余量避免频繁
#: 「结算额 > 冻结额」导致账户 reserved 被 GREATEST 截断。
DEFAULT_RESERVE_HEADROOM = Decimal("1.20")


def _j(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        default=lambda o: o.isoformat() if isinstance(o, datetime) else str(o),
    )


@dataclass(slots=True)
class CallPlan:
    """报价结果：一次调用**在真正外呼之前**能算出来的全部信息。"""

    model_version_id: str
    provider_code: str
    provider_account_ref: str
    currency: str
    pricing: dict
    estimated_cost: Decimal
    reserve_amount: Decimal


@dataclass(slots=True)
class CallHandle:
    """`begin_call` 的产物，交给 worker 去真正外呼。"""

    call_id: str
    budget_reservation_id: str
    budget_account_id: str
    tenant_id: str
    caller_service: str
    parent_run_id: str
    parent_step_key: str
    logical_call_key: str
    provider_code: str
    provider_account_ref: str
    model_version_id: str
    currency: str
    estimated_cost: Decimal
    reserved_amount: Decimal
    deadline_at: datetime
    revision: int
    reused: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class FinishResult:
    """`finish_call` 的产物。"""

    call_id: str
    status: str
    actual_cost: Decimal
    settled: bool
    cost_entry_id: str | None
    cost_duplicate: bool
    budget_account_id: str
    spent_amount: Decimal
    available_amount: Decimal
    outbox_event_id: str | None
    outbox_appended: bool


class AiCallOrchestrator:
    """一次模型调用的编排器。

    **无状态**：所有方法都接收 `session`，由调用方控制事务边界。
    这样 worker 里可以「一个任务一个事务」，测试里可以「一个用例一个事务」。
    """

    def __init__(
        self,
        *,
        budget: BudgetAccountRepository | None = None,
        reservation: BudgetReservationRepository | None = None,
        call: ProviderCallRepository | None = None,
        cost: CostEntryRepository | None = None,
        provider_account: ProviderAccountRepository | None = None,
        model_version: ModelVersionRepository | None = None,
        outbox: OutboxRepository | None = None,
    ) -> None:
        self._budget = budget or BudgetAccountRepository()
        self._reservation = reservation or BudgetReservationRepository()
        self._call = call or ProviderCallRepository()
        self._cost = cost or CostEntryRepository()
        self._provider_account = provider_account or ProviderAccountRepository()
        self._model_version = model_version or ModelVersionRepository()
        # ai 模块的 outbox 表
        self._outbox = outbox or OutboxRepository("ai")

    # ------------------------------------------------------------------
    # 1. 报价
    # ------------------------------------------------------------------

    async def quote(
        self,
        session: AsyncSession,
        *,
        provider_code: str,
        model_code: str,
        version_tag: str,
        estimated_input_tokens: int,
        estimated_output_tokens: int,
        owner_tenant_id: str | None = None,
    ) -> CallPlan:
        """算这次调用要花多少钱、该冻结多少。

        ## 定价取不到就**拒绝**，不默认 0

        ``PolicyNotConfiguredError`` 而非「按 0 计费」：按 0 计费会让
        所有调用免费跑，而预算账户一分不扣——发现时已经烧掉大量成本。
        这属于「宁可不可用也不能算错钱」。

        ## 定价字段

        ``pricing`` 是版本相关的 JSON，约定字段：

        ```json
        {"input_per_1k": "0.000002", "output_per_1k": "0.000006"}
        ```

        允许只给其一（纯 embedding 模型没有输出）。
        """
        if estimated_input_tokens < 0 or estimated_output_tokens < 0:
            raise ValidationError(
                message="预估 token 数不能为负", reason=ReasonCode.VALIDATION_FAILED
            )

        mv = await self._model_version.resolve(
            session,
            provider_code=provider_code,
            model_code=model_code,
            version_tag=version_tag,
            owner_tenant_id=owner_tenant_id,
        )
        if mv is None:
            raise PolicyNotConfiguredError(
                message=f"模型 {provider_code}/{model_code}@{version_tag} 未登记",
                reason=ReasonCode.POLICY_MISSING,
            )
        if mv.get("status") != "active":
            raise PolicyNotConfiguredError(
                message=f"模型版本状态为 {mv.get('status')}，不可调用",
                reason=ReasonCode.POLICY_MISSING,
            )

        pricing = mv.get("pricing") or {}
        in_price = pricing.get("input_per_1k")
        out_price = pricing.get("output_per_1k")
        if in_price is None and out_price is None:
            raise PolicyNotConfiguredError(
                message="模型版本没有定价（input_per_1k / output_per_1k 均为空）",
                reason=ReasonCode.POLICY_MISSING,
            )

        try:
            cost = (
                Decimal(str(in_price or 0))
                * Decimal(estimated_input_tokens)
                / Decimal(1000)
                + Decimal(str(out_price or 0))
                * Decimal(estimated_output_tokens)
                / Decimal(1000)
            )
        except Exception as exc:  # noqa: BLE001
            raise PolicyNotConfiguredError(
                message=f"模型定价格式非法：{exc}",
                reason=ReasonCode.POLICY_MISSING,
            ) from exc

        cost = cost.quantize(Decimal("0.000001"))
        reserve = (cost * DEFAULT_RESERVE_HEADROOM).quantize(Decimal("0.000001"))
        # 冻结额至少 0.000001——零冻结会被 reserve_amount 拒绝
        if reserve <= 0:
            reserve = Decimal("0.000001")

        # 供应商账户：租户私有优先，取不到用平台
        acct = await self._provider_account.find(
            session, provider_code=provider_code, owner_tenant_id=owner_tenant_id
        )
        if acct is None:
            raise PolicyNotConfiguredError(
                message=f"供应商 {provider_code} 没有可用账户",
                reason=ReasonCode.POLICY_MISSING,
            )
        if acct.get("status") != "active":
            raise PolicyNotConfiguredError(
                message=f"供应商账户 {acct['provider_account_id']} 状态为 "
                f"{acct.get('status')}",
                reason=ReasonCode.POLICY_MISSING,
            )

        return CallPlan(
            model_version_id=str(mv["model_version_id"]),
            provider_code=provider_code,
            provider_account_ref=str(acct["provider_account_id"]),
            currency=str(mv.get("currency") or "CNY"),
            pricing=pricing,
            estimated_cost=cost,
            reserve_amount=reserve,
        )

    # ------------------------------------------------------------------
    # 2. 开始调用（预约 + 落两行）
    # ------------------------------------------------------------------

    async def begin_call(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        caller_service: str,
        parent_run_id: str,
        parent_step_key: str,
        logical_call_key: str,
        request_payload: dict,
        provider_code: str,
        model_code: str,
        version_tag: str,
        estimated_input_tokens: int,
        estimated_output_tokens: int,
        budget_period_start: datetime,
        budget_period_end: datetime,
        budget_limit: Decimal,
        parent_lease_epoch: int,
        parent_input_hash: bytes,
        parent_token_limit: int,
        parent_cost_limit: Decimal,
        owner_tenant_id: str | None = None,
        prompt_version_id: str | None = None,
        workspace_id: str | None = None,
        library_id: str | None = None,
        business_node_id: str | None = None,
        access_scope: str = "tenant",
        private_account_id: str | None = None,
        conversation_id: str | None = None,
        deadline_seconds: int = 120,
        reservation_ttl_seconds: int = 600,
        lane: str = "batch",
    ) -> CallHandle:
        """预约额度、建立调用记录，并**投出一条"请去外呼"的事件**。

        ## 幂等

        先用 ``(tenant, caller_service, parent_run_id, logical_call_key)``
        查一次。命中说明是**同一次业务意图的重试**，直接返回原调用句柄，
        **不再冻结额度**——否则每次重试都多冻一份钱。
        同一命中也**不会再投一条事件**（事件写在新建路径上，
        且 outbox 的唯一键 ``(scope, aggregate_type, aggregate_id,
        aggregate_revision, event_type)`` 会拦住重复）。

        ## 事务边界

        本方法内的所有写操作必须在**同一个事务**内提交。理由见模块文档 §1。

        ## 顺序不可换

        ```
        reserve_amount → new ids → INSERT call → INSERT reservation → Outbox(requested)
        ```

        外呼事件**最后**写：它是"前面都成立"的结果，不是前置条件。
        若中途失败回滚，事件一起消失——不会出现"消息已发、调用行不存在"
        让 worker 查不到 call_id 的情况。

        ## ``lane`` 决定投到哪个队列

        ``interactive`` → ``sr.ai.provider.interactive``（用户等在页面上）
        ``batch`` → ``sr.ai.provider.batch``（计划/生成类后台任务）
        
        换任意一步都会因 FK 或额度校验失败。
        """
        # ---- 幂等前置检查：同逻辑调用直接复用 ----
        existing = await self._find_by_logical_key(
            session,
            tenant_id=tenant_id,
            caller_service=caller_service,
            parent_run_id=parent_run_id,
            logical_call_key=logical_call_key,
        )
        if existing is not None:
            log.info(
                "逻辑调用已存在，复用",
                extra=log_extra(event_name="ai.orchestrator.reuse"),
            )
            return existing

        # ---- 外呼信封的前置校验（**必须在冻结额度之前**）----
        # 没有 prompt 的调用注定在 worker 侧失败；提前拒绝就一分钱都不用冻、
        # 一条消息都不用投。未知 lane 同理（写错队列名 Celery 只丢消息不报错）。
        destination = destination_for_lane(lane)
        extract_prompt(request_payload)

        # ---- 报价 ----
        plan = await self.quote(
            session,
            provider_code=provider_code,
            model_code=model_code,
            version_tag=version_tag,
            estimated_input_tokens=estimated_input_tokens,
            estimated_output_tokens=estimated_output_tokens,
            owner_tenant_id=owner_tenant_id,
        )

        # ---- 槽位前置检查（**必须在冻结额度之前**）----
        # `ProviderCallRepository.create` 也会查一次并抛 CALL_SLOT_OCCUPIED，
        # 但那是「冻结之后」。中途抛错要回滚，而回滚会连带撤掉
        # reserve_amount——虽然账面上没损失，但整条链路白白多跑一次
        # 条件更新（有行锁竞争）。冲突是**高频正常路径**（重试、
        # 上游并发），所以提前拦住更划算。
        await self._assert_slot_free(
            session,
            tenant_id=tenant_id,
            caller_service=caller_service,
            parent_run_id=parent_run_id,
            parent_step_key=parent_step_key,
        )

        # ---- 预算账户（不存在则按本次上限建） ----
        acct = await self._budget.get_or_create(
            session,
            tenant_id=tenant_id,
            provider_code=provider_code,
            period_start=budget_period_start,
            period_end=budget_period_end,
            limit_amount=budget_limit,
            currency=plan.currency,
        )
        bid = str(acct["budget_account_id"])
        rev = int(acct["revision"])

        # ---- 冻结额度（占住钱，防并发超支） ----
        await self._budget.reserve_amount(
            session,
            tenant_id=tenant_id,
            budget_account_id=bid,
            amount=plan.reserve_amount,
            expected_revision=rev,
        )

        # ---- 预生成两个 id ----
        # 必须先有 id 才能「先插调用、后插冻结」
        cid = self._call.new_call_id()
        rsid = self._reservation.new_reservation_id()

        # ---- 先插调用行 ----
        # budget_reservation_id 填预生成值：该列 NOT NULL 但**没有 FK**，
        # 所以可以指向本事务稍后才存在的冻结行（WL-146 已核实）
        created = await self._call.create(
            session,
            call_id=cid,
            tenant_id=tenant_id,
            caller_service=caller_service,
            parent_run_id=parent_run_id,
            parent_step_key=parent_step_key,
            logical_call_key=logical_call_key,
            model_version_id=plan.model_version_id,
            provider_account_ref=plan.provider_account_ref,
            provider_code=plan.provider_code,
            budget_reservation_id=rsid,
            request_payload=request_payload,
            parent_lease_epoch=parent_lease_epoch,
            parent_input_hash=parent_input_hash,
            parent_token_limit=parent_token_limit,
            parent_cost_limit=parent_cost_limit,
            parent_cost_currency=plan.currency,
            deadline_seconds=deadline_seconds,
            workspace_id=workspace_id,
            library_id=library_id,
            business_node_id=business_node_id,
            prompt_version_id=prompt_version_id,
            access_scope=access_scope,
            private_account_id=private_account_id,
            conversation_id=conversation_id,
        )

        # ---- 再插冻结行（FK 指向刚插的调用） ----
        await self._reservation.create(
            session,
            tenant_id=tenant_id,
            budget_account_id=bid,
            call_id=cid,
            reserved_amount=plan.reserve_amount,
            currency=plan.currency,
            ttl_seconds=reservation_ttl_seconds,
            budget_reservation_id=rsid,
        )

        deadline_at = datetime.now(UTC) + timedelta(seconds=deadline_seconds)

        # ---- 最后：投一条「请去外呼」事件（与前面同事务） ----
        # **这条曾整段缺失**（UE-port-24）：没有任何生产代码把
        # ``sr.ai.provider.*`` 投进 Celery，配好 key 也永远不会有人调用模型。
        # 事件载荷就是 worker 的 kwargs（TaskEnvelopeV3 形状，extra=forbid），
        # 由 runtime/outbox_dispatch.py 的 CeleryTransport 原样 send_task 出去。
        requested = await self._outbox.append(
            session,
            aggregate_type="ai_provider_call",
            aggregate_id=cid,
            aggregate_revision=1,  # 建行即 revision 1（pending）
            event_type=EVENT_CALL_REQUESTED,
            payload=build_provider_task_envelope(
                tenant_id=tenant_id,
                call_id=cid,
                lane=lane,
                request_payload=request_payload,
                run_id=parent_run_id,
                step_id=parent_step_key,
            ),
            destination=destination,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            library_id=library_id,
            business_node_id=business_node_id,
        )

        log.info(
            "调用已预约",
            extra=log_extra(
                event_name="ai.orchestrator.begin",
                operation_id=cid,
            ),
        )
        return CallHandle(
            call_id=cid,
            budget_reservation_id=rsid,
            budget_account_id=bid,
            tenant_id=tenant_id,
            caller_service=caller_service,
            parent_run_id=parent_run_id,
            parent_step_key=parent_step_key,
            logical_call_key=logical_call_key,
            provider_code=plan.provider_code,
            provider_account_ref=plan.provider_account_ref,
            model_version_id=plan.model_version_id,
            currency=plan.currency,
            estimated_cost=plan.estimated_cost,
            reserved_amount=plan.reserve_amount,
            deadline_at=deadline_at,
            revision=int(created["revision"]),
            reused=False,
            extra={
                "pricing": plan.pricing,
                "request_event_id": str(requested["event_id"]),
                "request_event_appended": bool(requested["appended"]),
            },
        )

    async def _assert_slot_free(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        caller_service: str,
        parent_run_id: str,
        parent_step_key: str,
    ) -> None:
        """槽位前置检查：同父步骤已有活跃调用就直接拒绝。

        **与 `ProviderCallRepository.create` 里的检查重复**，但职责不同：

        | 位置 | 作用 |
        | --- | --- |
        | 这里（编排层） | 在**冻结额度之前**拦住，避免白白占额再回滚 |
        | 仓储层 | 兜底——防止绕过编排器直接调仓储 |

        两层都留着：编排层保性能，仓储层保正确性。
        """
        from sqlalchemy import text

        slot = f"{parent_run_id}:{parent_step_key}"
        row = (
            await session.execute(
                text(
                    """
                    SELECT call_id, status
                      FROM ai_provider_call
                     WHERE tenant_id = :t AND caller_service = :svc
                       AND active_parent_slot = :slot
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "svc": caller_service, "slot": slot},
            )
        ).mappings().first()
        if row:
            raise ConflictError(
                message=(
                    f"父步骤 {parent_step_key} 已有活跃调用 {row['call_id']}"
                    f"（status={row['status']}）；等它结束后重试"
                ),
                reason=ReasonCode.CALL_SLOT_OCCUPIED,
            )

    async def _find_by_logical_key(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        caller_service: str,
        parent_run_id: str,
        logical_call_key: str,
    ) -> CallHandle | None:
        """按逻辑调用键找已有调用，找到就还原成句柄（**不再冻结**）。"""
        from sqlalchemy import text

        row = (
            await session.execute(
                text(
                    """
                    SELECT c.call_id, c.budget_reservation_id, c.provider_code,
                           c.provider_account_ref, c.model_version_id,
                           c.currency, c.estimated_cost, c.status, c.revision,
                           c.deadline_at, c.parent_step_key,
                           r.budget_account_id, r.reserved_amount
                      FROM ai_provider_call c
                      LEFT JOIN ai_budget_reservation r
                        ON r.tenant_id = c.tenant_id AND r.call_id = c.call_id
                     WHERE c.tenant_id = :t AND c.caller_service = :svc
                       AND c.parent_run_id = :prid
                       AND c.logical_call_key = :lkey
                     LIMIT 1
                    """
                ),
                {
                    "t": tenant_id,
                    "svc": caller_service,
                    "prid": parent_run_id,
                    "lkey": logical_call_key,
                },
            )
        ).mappings().first()
        if not row:
            return None
        if row["status"] in TERMINAL_STATUSES:
            # 已终结的调用不能再「复用」——那等于假装它还在跑。
            # 上层若想重试，必须换一个 logical_call_key（真正的第二次调用）。
            raise ConflictError(
                message=(
                    f"逻辑调用 {logical_call_key} 已终结（status={row['status']}），"
                    "不能再复用；如需重试请使用新的 logical_call_key"
                ),
                # 用 CONFLICT 语义的 reason：这是「同一逻辑调用已终结，
                # 不能当作重试复用」，属于业务状态冲突而非参数错误
                reason=ReasonCode.VALIDATION_FAILED,
            )
        return CallHandle(
            call_id=str(row["call_id"]),
            budget_reservation_id=str(row["budget_reservation_id"] or ""),
            budget_account_id=str(row["budget_account_id"] or ""),
            tenant_id=tenant_id,
            caller_service=caller_service,
            parent_run_id=parent_run_id,
            parent_step_key=str(row["parent_step_key"]),
            logical_call_key=logical_call_key,
            provider_code=str(row["provider_code"]),
            provider_account_ref=str(row["provider_account_ref"]),
            model_version_id=str(row["model_version_id"]),
            currency=str(row["currency"]),
            estimated_cost=Decimal(str(row["estimated_cost"] or 0)),
            reserved_amount=Decimal(str(row["reserved_amount"] or 0)),
            deadline_at=row["deadline_at"],
            revision=int(row["revision"]),
            reused=True,
        )

    # ------------------------------------------------------------------
    # 3. 完成调用（终态 + 费用分录 + 结算 + Outbox）
    # ------------------------------------------------------------------

    async def finish_call(
        self,
        session: AsyncSession,
        *,
        handle: CallHandle,
        status: str,
        usage: dict | None = None,
        actual_cost: Decimal | None = None,
        result_ref: str | None = None,
        external_task_id: str | None = None,
        provider_charge_key: str | None = None,
        command_id: str | None = None,
        outbox_payload: dict | None = None,
        # 已废弃：``CallFinishedPayload`` 的字段应直接传；保留是为兼容旧调用方
        # （本仓无调用方），且它现在会被**放进** CallFinishedPayload 一起校验。
        occurred_at: datetime | None = None,
    ) -> FinishResult:
        """结束一次调用并结算。

        ## 四步顺序

        ```
        1. complete()       写终态 + 清槽位（必须最先，否则槽位一直占着）
        2. cost.record()    记费用分录（provider_charge_key 去重）
        3. budget.settle()  账户 reserved→spent + 冻结行 mark_settled
        4. outbox.append()  通知下游（与前面同事务）
        ```

        **第 1 步必须最先**：`complete` 会清 `active_parent_slot`。
        若放在最后，中途任一步抛错导致回滚，槽位会一直占着——
        该父步骤永远无法重试。

        ## 实际费用为 0 时不记分录

        0 元分录没有对账价值，还会污染 `sum_by_call`。但**冻结仍要释放**，
        所以 `settle` 用 `actual_amount=0` 照常调用。

        ## ``provider_charge_key`` 缺省行为

        没给就由 ``call_id + command_id`` 派生一个稳定值。这样同一调用
        同一条命令重投，仍会被 `uk(provider_account_ref, provider_charge_key)`
        拦住；不同调用不会互撞。
        """
        if status not in TERMINAL_STATUSES:
            raise ValidationError(
                message=f"finish_call 只接受终态，收到 {status}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        actual = (actual_cost or Decimal("0")).quantize(Decimal("0.000001"))
        if actual < 0:
            raise ValidationError(
                message="actual_cost 不能为负", reason=ReasonCode.VALIDATION_FAILED
            )
        cmd = command_id or f"settle:{handle.call_id}"
        charge_key = provider_charge_key or hashlib.sha256(
            f"{handle.call_id}:{cmd}".encode("utf-8")
        ).hexdigest()[:48]

        # ---- 1. 写终态 + 清槽位 ----
        cur = await self._call.get(
            session, tenant_id=handle.tenant_id, call_id=handle.call_id
        )
        if cur is None:
            raise NotFoundError(message="调用记录不存在")
        await self._call.complete(
            session,
            tenant_id=handle.tenant_id,
            call_id=handle.call_id,
            expected_revision=int(cur["revision"]),
            status=status,
            usage=usage,
            estimated_cost=handle.estimated_cost,
            actual_cost=actual,
            result_ref=result_ref,
            external_task_id=external_task_id,
        )

        # ---- 2. 费用分录（0 元跳过） ----
        entry_id: str | None = None
        dup = False
        if actual > 0:
            rec = await self._cost.record(
                session,
                tenant_id=handle.tenant_id,
                call_id=handle.call_id,
                budget_account_id=handle.budget_account_id,
                command_id=cmd,
                entry_kind="settle",
                amount_delta=actual,
                currency=handle.currency,
                provider_account_ref=handle.provider_account_ref,
                provider_charge_key=charge_key,
                pricing_snapshot=handle.extra.get("pricing") or {},
                usage_snapshot=usage or {},
                budget_reservation_id=handle.budget_reservation_id or None,
                occurred_at=occurred_at,
            )
            entry_id = str(rec["cost_entry_id"])
            dup = bool(rec["duplicate"])

        # ---- 3. 结算账户 + 冻结行 ----
        # 用当前 revision：前面 complete 改的是 ai_provider_call，
        # 与 ai_budget_account 的 revision 无关，但 begin_call 之后
        # 可能有别的调用也动过账户，所以**重新取一次**快照。
        snap = await self._budget.snapshot(
            session, tenant_id=handle.tenant_id,
            budget_account_id=handle.budget_account_id,
        )
        if snap is None:
            raise NotFoundError(message="预算账户不存在")
        rev_now = await self._budget_current_revision(
            session, tenant_id=handle.tenant_id,
            budget_account_id=handle.budget_account_id,
        )
        after = await self._budget.settle(
            session,
            tenant_id=handle.tenant_id,
            budget_account_id=handle.budget_account_id,
            reserved_amount=handle.reserved_amount,
            actual_amount=actual,
            expected_revision=rev_now,
        )

        # 冻结行状态：有费用 -> settled，无费用 -> released
        rsid = handle.budget_reservation_id
        if rsid:
            rrev = await self._reservation_current_revision(
                session, tenant_id=handle.tenant_id, budget_reservation_id=rsid
            )
            if rrev is not None:
                if actual > 0:
                    await self._reservation.mark_settled(
                        session,
                        tenant_id=handle.tenant_id,
                        budget_reservation_id=rsid,
                        expected_revision=rrev,
                        settled_amount=actual,
                    )
                else:
                    await self._reservation.mark_released(
                        session,
                        tenant_id=handle.tenant_id,
                        budget_reservation_id=rsid,
                        expected_revision=rrev,
                    )

        # ---- 4. Outbox（与结算同事务） ----
        # 载荷**收紧成 CallFinishedPayload**（extra="forbid"）：以前这里是自由
        # dict（``**(outbox_payload or {})``），调用方随手多塞一个键，消费端
        # 的契约就悄悄漂移了。现在「产端构造 / 消费端校验」共用一个模型。
        finished_payload = CallFinishedPayload(
            call_id=handle.call_id,
            tenant_id=handle.tenant_id,
            caller_service=handle.caller_service,
            parent_run_id=handle.parent_run_id,
            parent_step_key=handle.parent_step_key,
            provider_code=handle.provider_code,
            status=status,
            actual_cost=str(actual),
            currency=handle.currency,
            result_ref=result_ref,
            **(outbox_payload or {}),
        )
        appended_flag = False
        event_id: str | None = None
        if status == "succeeded":
            # 只用成功调用通知下游——失败/超时由调用方自己重试，
            # 广播出去会让下游反复拉起注定失败的处理
            res = await self._outbox.append(
                session,
                aggregate_type="ai_provider_call",
                aggregate_id=handle.call_id,
                aggregate_revision=2,  # pending(1) -> 终态(2)
                event_type="ai.call.succeeded",
                # 信封（不是裸业务 dict）：dispatcher 直接把 payload 当 Celery
                # kwargs，而 worker 侧 TaskEnvelopeV3 是 extra="forbid"。
                payload=build_call_finished_envelope(
                    tenant_id=handle.tenant_id,
                    call_id=handle.call_id,
                    payload=finished_payload,
                    run_id=handle.parent_run_id,
                    step_id=handle.parent_step_key,
                ),
                destination=DESTINATION_CALL_FINISHED,
                tenant_id=handle.tenant_id,
            )
            event_id = str(res["event_id"])
            appended_flag = bool(res["appended"])

        log.info(
            "调用已结算",
            extra=log_extra(
                event_name="ai.orchestrator.finish",
                operation_id=handle.call_id,
                safe_reason=status,
            ),
        )
        return FinishResult(
            call_id=handle.call_id,
            status=status,
            actual_cost=actual,
            settled=True,
            cost_entry_id=entry_id,
            cost_duplicate=dup,
            budget_account_id=handle.budget_account_id,
            spent_amount=after.spent_amount,
            available_amount=after.available,
            outbox_event_id=event_id,
            outbox_appended=appended_flag,
        )

    # ------------------------------------------------------------------
    # 4. 中止调用（释放，不产生费用）
    # ------------------------------------------------------------------

    async def abort_call(
        self,
        session: AsyncSession,
        *,
        handle: CallHandle,
        reason: str = "aborted",
    ) -> FinishResult:
        """中止调用：清槽位 + 释放全部冻结额度。

        **不等同于失败结算**：中止意味着「这次外呼没有发生或结果作废」，
        因此不记分录、不扣钱，把额度原样还回去。

        用途：外呼前的参数校验失败、供应商连接超时且确定未计费、
        用户取消。
        """
        cur = await self._call.get(
            session, tenant_id=handle.tenant_id, call_id=handle.call_id
        )
        if cur is None:
            raise NotFoundError(message="调用记录不存在")

        # 1. 清槽位（用 cancelled 终态）
        await self._call.complete(
            session,
            tenant_id=handle.tenant_id,
            call_id=handle.call_id,
            expected_revision=int(cur["revision"]),
            status="cancelled",
            usage={"abort_reason": reason},
        )

        # 2. 释放账户冻结
        rev_now = await self._budget_current_revision(
            session, tenant_id=handle.tenant_id,
            budget_account_id=handle.budget_account_id,
        )
        after = None
        if rev_now is not None and handle.reserved_amount > 0:
            await self._budget.release(
                session,
                tenant_id=handle.tenant_id,
                budget_account_id=handle.budget_account_id,
                amount=handle.reserved_amount,
                expected_revision=rev_now,
            )
            after = await self._budget.snapshot(
                session, tenant_id=handle.tenant_id,
                budget_account_id=handle.budget_account_id,
            )

        # 3. 冻结行置 released
        rsid = handle.budget_reservation_id
        if rsid:
            rrev = await self._reservation_current_revision(
                session, tenant_id=handle.tenant_id, budget_reservation_id=rsid
            )
            if rrev is not None:
                await self._reservation.mark_released(
                    session,
                    tenant_id=handle.tenant_id,
                    budget_reservation_id=rsid,
                    expected_revision=rrev,
                )

        return FinishResult(
            call_id=handle.call_id,
            status="cancelled",
            actual_cost=Decimal("0"),
            settled=False,
            cost_entry_id=None,
            cost_duplicate=False,
            budget_account_id=handle.budget_account_id,
            spent_amount=after.spent_amount if after else Decimal("0"),
            available_amount=after.available if after else Decimal("0"),
            outbox_event_id=None,
            outbox_appended=False,
        )

    # ------------------------------------------------------------------
    # 内部：取当前 revision
    # ------------------------------------------------------------------

    async def _budget_current_revision(
        self, session: AsyncSession, *, tenant_id: str, budget_account_id: str
    ) -> int | None:
        from sqlalchemy import text

        return (
            await session.execute(
                text(
                    "SELECT revision FROM ai_budget_account "
                    "WHERE tenant_id = :t AND budget_account_id = :bid"
                ),
                {"t": tenant_id, "bid": budget_account_id},
            )
        ).scalar()

    async def _reservation_current_revision(
        self, session: AsyncSession, *, tenant_id: str, budget_reservation_id: str
    ) -> int | None:
        from sqlalchemy import text

        return (
            await session.execute(
                text(
                    "SELECT revision FROM ai_budget_reservation "
                    "WHERE tenant_id = :t AND budget_reservation_id = :rid"
                ),
                {"t": tenant_id, "rid": budget_reservation_id},
            )
        ).scalar()
