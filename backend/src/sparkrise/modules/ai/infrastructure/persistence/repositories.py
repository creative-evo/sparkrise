"""ai 模块仓储（预算账户 / 预算冻结 / 供应商调用 / 费用分录）。

依据（真实 DDL 反查，2026-12-11）：

| 表 | 唯一键 | 语义 |
| --- | --- | --- |
| ``ai_budget_account`` | ``(tenant, provider_code, period_start, currency)`` | 按供应商+周期+币种 |
| ``ai_budget_reservation`` | ``(tenant, call_id)`` | 一调用一冻结 |
| ``ai_provider_call`` | ``(tenant, caller_service, parent_run_id, logical_call_key)``<br>``(tenant, caller_service, active_parent_slot)`` | 双重幂等 |
| ``ai_provider_cost_entry`` | ``(provider_account_ref, provider_charge_key)``<br>``(tenant, command_id)`` | 双重去重 |

## 五个核心设计

### 1. 三层金额模型：limit / reserved / spent

```
limit_amount    预算上限
reserved_amount 已冻结（调用进行中，尚未结算）
spent_amount    已花费（结算完成）

可用额度 = limit - spent - reserved
```

**为什么必须三层**：

| 只有 limit/spent | 问题 |
| --- | --- |
| 调用发起时不冻结 | 10 个并发调用同时通过「余额够」检查，都花出去后超支 |
| **三层** | 发起时冻结，别的调用看到 reserved 增加，自然排队/拒绝 |

这是与 `production_generate_task` 的点数三段式**同构但更严格**——
这里是真金白银，超支是事故。

### 2. ``provider_charge_key`` 去重 —— 防平台账单重复入账

``uk (provider_account_ref, provider_charge_key)``

**场景**：平台账单回调可能重复推送（网络重试），
也可能我方主动拉账单时与回调撞上。

若不去重 → **同一笔费用入账两次** → 预算被多扣。

``provider_charge_key`` 是平台侧的费用唯一标识（如 ``charge_id``）。

### 3. ``active_parent_slot`` —— 同父步骤只能一个活跃调用

``uk (tenant, caller_service, active_parent_slot)``

**场景**：父工作流步骤重试时，旧调用可能还在跑。
若不限制，两个调用同时跑 → 双倍费用 + 结果冲突。

``active_parent_slot`` 的值由「父运行 + 步骤」派生，非活跃调用置 NULL
（MySQL 的 UNIQUE 允许多个 NULL）。

### 4. ``logical_call_key`` —— 重试复用同一逻辑调用

``uk (tenant, caller_service, parent_run_id, logical_call_key)``

**与 ``active_parent_slot`` 的区别**：

| 键 | 作用 |
| --- | --- |
| ``logical_call_key`` | 逻辑调用的**身份**（重试是同一个逻辑调用） |
| ``active_parent_slot`` | **当前活跃**的调用（重试时旧的要先让位） |

所以设计是：重试时**复用同一 call_id**（逻辑身份不变），
只把 ``active_parent_slot`` 从旧的移到新的。

### 5. ``cost_entry`` 的 ``amount_delta`` 是增量

``entry_kind`` 可以是：

| kind | 含义 |
| --- | --- |
| ``reserve`` | 冻结（reserved +） |
| ``settle`` | 结算（reserved −, spent +） |
| ``refund`` | 退款（spent −） |
| ``adjust`` | 人工调整 |
| ``provider_charge`` | 平台账单入账 |

**用增量而非覆盖**：可审计。任何时刻的余额都能由分录累加得出。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from sparkrise.common.contracts.errors import (
    ConflictError,
    InsufficientBudgetError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.db import ensure_utc, to_db_naive
from sparkrise.common.db_cas import CasSpec, cas_update
from sparkrise.common.observability.logging import get_logger, log_extra

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("ai.repo")

#: 供应商白名单（`26` 未列举；新增需同步 DDL 注释）
PROVIDER_CODES: frozenset[str] = frozenset(
    {"openai", "anthropic", "azure_openai", "volcengine", "dashscope", "zhipu", "mock"}
)

#: 预算账户状态（`26` DBT-056 允许值：active / paused / closed）
#:
#: **没有 exhausted**——这是本轮修正的一处口径错误。
#:
#: 文档原文：「实际花费可超估，必须记账并**停止新预约**」，
#: 且「实际超估仍记录真实费用、停止新预约并告警，**不能用 CHECK 拒绝真实记账**」。
#:
#: 意思是：`spent >= limit` 时**不改变 status**，靠
#: `spent + reserved + new <= limit_amount` 这个条件自然拦住新预约。
#: 理由——
#:
#: | 若把 status 翻成 exhausted | 问题 |
#: | --- | --- |
#: | 真实费用已经把限额花完 | 后台对账补差、供应商回调补记仍必须能**记账** |
#: | status 是业务状态 | 只有人工能暂停（paused）或周期结束（closed） |
#: | 一旦翻成 exhausted | 就没有值能表达「额度用完但仍在正常周期内」 |
#:
#: 「额度用完」是一个**派生事实**（limit − spent − reserved <= 0），
#: 不是一个人工状态。把它降级成 status 会让状态机失去表达力。
BUDGET_STATUS: frozenset[str] = frozenset({"active", "paused", "closed"})

#: 冻结状态
RESERVATION_STATUS: frozenset[str] = frozenset(
    {"reserved", "settled", "released", "expired"}
)

#: 调用状态
CALL_STATUS: frozenset[str] = frozenset(
    {"pending", "running", "succeeded", "failed", "timeout", "cancelled"}
)

#: 费用状态
COST_STATUS: frozenset[str] = frozenset(
    {"pending", "estimated", "settled", "disputed"}
)

#: 提示词/工作流版本状态（`26` DBT-058 / DBT-064：允许值 draft/active/retired/disabled）
PROMPT_STATUS: frozenset[str] = frozenset({"draft", "active", "retired", "disabled"})
WORKFLOW_STATUS: frozenset[str] = frozenset({"draft", "active", "retired", "disabled"})

#: 模型版本状态
MODEL_STATUS: frozenset[str] = frozenset({"draft", "active", "retired", "disabled"})

#: 工作流恢复格式白名单。
#: **只允许 pipeline-resume.v1**——`26` DBT-064 明确「不使用 Redis Graph
#: 或第三方图检查点」。新增格式必须先改契约文档。
RESUME_FORMATS: frozenset[str] = frozenset({"pipeline-resume.v1"})

#: 回调状态
CALLBACK_STATUS: frozenset[str] = frozenset(
    {"received", "bound", "applied", "ignored", "rejected"}
)

#: 预算周期粒度
PERIOD_GRANULARITIES: frozenset[str] = frozenset({"month", "quarter", "year"})

#: 结转方式
CARRY_OVER_MODES: frozenset[str] = frozenset({"unused", "remaining_limit"})

#: 回调可信来源验证方式。
#: ``signature`` = 供应商签名；``authenticated_poll`` = 我方主动拉取。
#: **两者不可互冒**：把未验签回调标成轮询等于绕过验签。
VERIFICATION_METHODS: frozenset[str] = frozenset(
    {"signature", "authenticated_poll"}
)

#: 分录类型
ENTRY_KINDS: frozenset[str] = frozenset(
    {"reserve", "settle", "refund", "adjust", "provider_charge"}
)

#: 访问范围
ACCESS_SCOPES: frozenset[str] = frozenset({"tenant", "workspace", "private"})

#: 平台目录的 ``scope_key`` 保留值（`26` §48）。
#: **不是 ``"global"``**——文档原文是 ``platform``。
PLATFORM_SCOPE_KEY = "platform"

#: 租户目录 ``scope_key`` 前缀，完整值形如 ``tenant:tnt_xxx``。
TENANT_SCOPE_PREFIX = "tenant:"


def tenant_scope_key(tenant_id: str) -> str:
    """租户目录的 ``scope_key``：``tenant:<id>``。"""
    return f"{TENANT_SCOPE_PREFIX}{tenant_id.strip()}"


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


def _json_out(raw: Any) -> Any:
    if raw is None:
        return None
    if isinstance(raw, (dict, list, int, float, bool)):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:  # noqa: BLE001
            return None
    return None


def _j(value: Any) -> str:
    """序列化为 JSON 文本。

    **特殊处理 datetime**：``model_snapshot``/``scope_snapshot`` 这类快照
    天然含时间戳，而 ``json.dumps`` 默认遇到 datetime 直接抛
    ``TypeError``。这里统一转 ISO 8601，避免调用方各自写 default=。
    """
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        default=lambda o: o.isoformat() if isinstance(o, datetime) else str(o),
    )


def _money(value: Decimal, *, field: str) -> Decimal:
    """金额校验：必须非负，且不超 6 位小数（DECIMAL(18,6)）。"""
    if value < 0:
        raise ValidationError(
            message=f"{field} 不能为负", reason=ReasonCode.VALIDATION_FAILED
        )
    # 量化到 6 位，防精度漂移
    q = value.quantize(Decimal("0.000001"))
    if q != value:
        raise ValidationError(
            message=f"{field} 超过 6 位小数（DECIMAL(18,6)）",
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


@dataclass
class BudgetSnapshot:
    """预算账户快照。"""

    budget_account_id: str
    limit_amount: Decimal
    spent_amount: Decimal
    reserved_amount: Decimal
    currency: str

    @property
    def available(self) -> Decimal:
        """可用额度 = limit - spent - reserved。"""
        return self.limit_amount - self.spent_amount - self.reserved_amount


class BudgetAccountRepository:
    """预算账户（三层金额模型）。"""

    async def get_or_create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        provider_code: str,
        period_start: datetime,
        period_end: datetime,
        limit_amount: Decimal,
        currency: str = "CNY",
    ) -> dict:
        """取或建预算账户。

        ``uk (tenant, provider_code, period_start, currency)`` ——
        **同供应商同周期同币种只有一个账户**。
        """
        if provider_code not in PROVIDER_CODES:
            raise ValidationError(
                message=f"未知供应商 {provider_code}；允许 {sorted(PROVIDER_CODES)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if period_end <= period_start:
            raise ValidationError(
                message="period_end 必须晚于 period_start",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        lim = _money(limit_amount, field="limit_amount")
        cur = _currency(currency)

        # ---- 周期不允许与其他账户重叠（`26` DBT-056 本表规则）----
        # 「同 tenant/provider/currency 预算周期不可重叠」
        #
        # 重叠会导致同一段时间有两份额度，两边都能花——
        # 相当于限额被悄悄放大成两者之和，且没人知道总共花了多少。
        # 重叠判定：两个区间相交 <=> a.start < b.end AND a.end > b.start
        # 排除「起点完全相同」的情形——那是同一个账户，走下面的复用分支。
        conflict = (
            await session.execute(
                text(
                    """
                    SELECT budget_account_id, period_start, period_end
                      FROM ai_budget_account
                     WHERE tenant_id = :t AND provider_code = :p
                       AND currency = :c
                       AND period_start < :pe AND period_end > :ps
                       AND period_start <> :ps
                     LIMIT 1
                    """
                ),
                {
                    "t": tenant_id,
                    "p": provider_code,
                    "c": cur,
                    "ps": to_db_naive(period_start),
                    "pe": to_db_naive(period_end),
                },
            )
        ).mappings().first()
        if conflict:
            raise ValidationError(
                message=(
                    f"预算周期与已有账户重叠："
                    f"{conflict['budget_account_id']} "
                    f"[{conflict['period_start']} ~ {conflict['period_end']}]"
                ),
                reason=ReasonCode.UNIQUE_CONFLICT,
            )

        row = (
            await session.execute(
                text(
                    """
                    SELECT budget_account_id, period_start, period_end,
                           currency, limit_amount, spent_amount, reserved_amount,
                           status, revision
                      FROM ai_budget_account
                     WHERE tenant_id = :t AND provider_code = :p
                       AND period_start = :ps AND currency = :c
                     LIMIT 1
                    """
                ),
                {
                    "t": tenant_id,
                    "p": provider_code,
                    "ps": to_db_naive(period_start),
                    "c": cur,
                },
            )
        ).mappings().first()
        if row:
            return {**dict(row), "created": False}

        bid = _new_id("bad")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO ai_budget_account (
                    budget_account_id, tenant_id, provider_code,
                    period_start, period_end, currency,
                    limit_amount, spent_amount, reserved_amount,
                    status, created_at, updated_at, revision
                ) VALUES (
                    :bid, :t, :p, :ps, :pe, :c,
                    :lim, 0.000000, 0.000000,
                    'active', :now, :now, 1
                )
                """
            ),
            {
                "bid": bid,
                "t": tenant_id,
                "p": provider_code,
                "ps": to_db_naive(period_start),
                "pe": to_db_naive(period_end),
                "c": cur,
                "lim": lim,
                "now": to_db_naive(now),
            },
        )
        return {
            "budget_account_id": bid,
            "period_start": period_start,
            "period_end": period_end,
            "currency": cur,
            "limit_amount": lim,
            "spent_amount": Decimal("0"),
            "reserved_amount": Decimal("0"),
            "status": "active",
            "revision": 1,
            "created": True,
        }

    async def roll_period(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        provider_code: str,
        currency: str,
        at: datetime,
        limit_amount: Decimal,
        granularity: str = "month",
        close_previous: bool = False,
    ) -> dict:
        """周期滚动：若 ``at`` 落在新周期，就开一个新账户。

        ## 为什么必须「按 at 算周期」而不是「当前时间」

        对账/补账要能指定历史时点。若内部写死 ``datetime.now()``，
        补一笔上月的话就会落到本月账户，把两个周期的账混在一起。

        ## ``close_previous``

        | 值 | 行为 |
        | --- | --- |
        | ``False``（默认） | 只开新户，旧户保持 active |
        | ``True`` | 旧户置 ``closed`` |

        **默认不关旧户**是刻意的：旧户里可能还有未结算的冻结
        （``reserved > 0``），关掉会让 `reserve_amount` 的
        ``status = 'active'`` 条件拦住后续结算的补差记账。
        真正的关户应该由人类在确认无在途调用后手动触发。

        ## 返回

        ``{"budget_account_id", "period_start", "period_end", "created", ...}``
        """
        if granularity not in PERIOD_GRANULARITIES:
            raise ValidationError(
                message=f"非法 granularity {granularity}；"
                f"允许 {sorted(PERIOD_GRANULARITIES)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        ps, pe = period_bounds(at, granularity=granularity)
        cur = _currency(currency)
        lim = _money(limit_amount, field="limit_amount")

        acct = await self.get_or_create(
            session,
            tenant_id=tenant_id,
            provider_code=provider_code,
            period_start=ps,
            period_end=pe,
            limit_amount=lim,
            currency=cur,
        )

        if close_previous and acct["created"]:
            # 只关「结束时间早于新周期起点」的账户，且必须没有在途冻结
            await session.execute(
                text(
                    """
                    UPDATE ai_budget_account
                       SET status = 'closed', updated_at = :now,
                           revision = revision + 1
                     WHERE tenant_id = :t AND provider_code = :p
                       AND currency = :c
                       AND period_end <= :ps
                       AND status = 'active'
                       AND reserved_amount = 0
                    """
                ),
                {
                    "t": tenant_id,
                    "p": provider_code,
                    "c": cur,
                    "ps": to_db_naive(ps),
                    "now": to_db_naive(datetime.now(UTC)),
                },
            )
        return acct

    async def carry_over(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        from_budget_account_id: str,
        to_budget_account_id: str,
        mode: str = "unused",
    ) -> dict:
        """把上一周期的余额结转到新账户。

        ## 只允许结转**未用额度**，不允许结转冻结

        | mode | 结转额 |
        | --- | --- |
        | ``unused`` | ``limit - spent - reserved``（真正的剩余） |
        | ``remaining_limit`` | ``limit - spent``（含未释放的冻结） |

        **``remaining_limit`` 很危险**：冻结是给在途调用占的钱，
        结转过去等于同一笔钱被算了两遍。所以默认 ``unused``，
        且 ``remaining_limit`` 要求旧户 ``reserved = 0``。

        ## 结转额度算「新增限额」

        直接抬高新户的 ``limit_amount``，而不是伪造一条 spent 为负的分录。
        后者会让对账时的账本失去「非负」性质。
        """
        if mode not in CARRY_OVER_MODES:
            raise ValidationError(
                message=f"非法 mode {mode}；允许 {sorted(CARRY_OVER_MODES)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        src = await self.snapshot(
            session, tenant_id=tenant_id, budget_account_id=from_budget_account_id
        )
        dst = await self.snapshot(
            session, tenant_id=tenant_id, budget_account_id=to_budget_account_id
        )
        if src is None or dst is None:
            raise NotFoundError(message="预算账户不存在")
        if src.currency != dst.currency:
            raise ValidationError(
                message=f"不同币种不能结转（{src.currency} -> {dst.currency}）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        if mode == "remaining_limit" and src.reserved_amount > 0:
            raise ConflictError(
                message=(
                    f"旧账户仍有 {src.reserved_amount} 在途冻结，"
                    "不能按 remaining_limit 结转（会把同一笔钱算两遍）"
                ),
                # 旧账户仍有在途冻结 -> 业务状态冲突。
                # ReasonCode 是白名单，没有通用的 CONFLICT 值，
                # 用 UNIQUE_CONFLICT（「同一笔钱只能算一次」）最贴近。
                reason=ReasonCode.UNIQUE_CONFLICT,
            )

        amount = (
            src.available if mode == "unused"
            else (src.limit_amount - src.spent_amount)
        )
        if amount <= 0:
            return {
                "carried": Decimal("0"),
                "from": from_budget_account_id,
                "to": to_budget_account_id,
                "mode": mode,
            }

        await session.execute(
            text(
                "UPDATE ai_budget_account "
                "   SET limit_amount = limit_amount + :amt, updated_at = :now, "
                "       revision = revision + 1 "
                " WHERE tenant_id = :t AND budget_account_id = :bid"
            ),
            {
                "t": tenant_id,
                "bid": to_budget_account_id,
                "amt": amount,
                "now": to_db_naive(datetime.now(UTC)),
            },
        )
        log.info(
            "预算结转完成",
            extra=log_extra(
                event_name="ai.budget.carry_over",
                operation_id=to_budget_account_id,
            ),
        )
        return {
            "carried": amount,
            "from": from_budget_account_id,
            "to": to_budget_account_id,
            "mode": mode,
        }

    async def status_snapshot(
        self, session: AsyncSession, *, tenant_id: str, provider_code: str
    ) -> list[dict]:
        """按周期列出某供应商的全部预算账户（对账/看板用）。"""
        rows = (
            await session.execute(
                text(
                    """
                    SELECT budget_account_id, currency, period_start, period_end,
                           limit_amount, spent_amount, reserved_amount, status, revision
                      FROM ai_budget_account
                     WHERE tenant_id = :t AND provider_code = :p
                     ORDER BY period_start DESC
                    """
                ),
                {"t": tenant_id, "p": provider_code},
            )
        ).mappings().all()
        out = []
        for r in rows:
            limit = Decimal(str(r["limit_amount"]))
            spent = Decimal(str(r["spent_amount"]))
            reserved = Decimal(str(r["reserved_amount"]))
            out.append(
                {
                    **dict(r),
                    "limit_amount": limit,
                    "spent_amount": spent,
                    "reserved_amount": reserved,
                    "available_amount": limit - spent - reserved,
                    # 派生事实，不是 status——见 BUDGET_STATUS 的注释
                    "exhausted": spent >= limit,
                }
            )
        return out

    async def reserve_amount(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        budget_account_id: str,
        amount: Decimal,
        expected_revision: int,
    ) -> Decimal:
        """冻结额度。**必须校验可用额度**。

        ## 并发安全

        用条件更新 ``WHERE spent + reserved + amount <= limit``，
        由数据库保证原子性——比「先查再改」安全。

        返回更新后的 `reserved_amount`。
        """
        amt = _money(amount, field="amount")
        if amt == 0:
            raise ValidationError(
                message="冻结金额必须 > 0", reason=ReasonCode.VALIDATION_FAILED
            )

        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE ai_budget_account
                   SET reserved_amount = reserved_amount + :amt,
                       updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND budget_account_id = :bid
                   AND revision = :rev
                   AND status = 'active'
                   AND spent_amount + reserved_amount + :amt <= limit_amount
                """
            ),
            {
                "t": tenant_id,
                "bid": budget_account_id,
                "amt": amt,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            # 分别判断是「额度不足」还是「并发冲突」
            snap = await self.snapshot(
                session, tenant_id=tenant_id, budget_account_id=budget_account_id
            )
            if snap is None:
                raise NotFoundError(message="预算账户不存在")
            if snap.available < amt:
                # 含 status 已翻为 exhausted 的情形：可用额度确实不足，
                # 语义与「额度不够」一致，统一抛 InsufficientBudgetError，
                # 前端只需处理一种错误（不要在这里退化成 ConflictError，
                # 否则前端会把「没钱」显示成「请刷新重试」）。
                raise InsufficientBudgetError(
                    message=(
                        f"预算不足：可用 {snap.available}，需要 {amt}"
                        + ("（账户已用尽）" if snap.available <= 0 else "")
                    ),
                    reason=ReasonCode.BUDGET_EXCEEDED,
                )
            raise ConflictError(message="预算账户已被修改，请重试")

        cur = (
            await session.execute(
                text(
                    "SELECT reserved_amount FROM ai_budget_account "
                    "WHERE tenant_id = :t AND budget_account_id = :bid"
                ),
                {"t": tenant_id, "bid": budget_account_id},
            )
        ).scalar_one()
        return Decimal(str(cur))

    async def settle(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        budget_account_id: str,
        reserved_amount: Decimal,
        actual_amount: Decimal,
        expected_revision: int,
    ) -> BudgetSnapshot:
        """结算：``reserved -= reserved_amount``，``spent += actual_amount``。

        **``actual`` 可以小于 ``reserved``**（按实际用量，少冻结多退）。
        也可以略大（供应商上调价格）——但受 limit 约束。
        """
        res = _money(reserved_amount, field="reserved_amount")
        act = _money(actual_amount, field="actual_amount")

        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE ai_budget_account
                   SET reserved_amount = GREATEST(reserved_amount - :res, 0),
                       spent_amount = spent_amount + :act,
                       updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND budget_account_id = :bid
                   AND revision = :rev
                """
            ),
            {
                "t": tenant_id,
                "bid": budget_account_id,
                "res": res,
                "act": act,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="预算账户已被修改，请刷新后重试")

        snap = await self.snapshot(
            session, tenant_id=tenant_id, budget_account_id=budget_account_id
        )
        if snap is None:
            raise NotFoundError(message="预算账户不存在")
        if snap.spent_amount >= snap.limit_amount:
            # **不改 status**，只告警。
            #
            # `26` DBT-056：「实际超估仍记录真实费用、停止新预约并告警，
            # 不能用 CHECK 拒绝真实记账」。
            #
            # 「停止新预约」由 reserve_amount 的
            # `spent + reserved + :amt <= limit_amount` 条件自动实现
            # ——额度不够自然拒绝，不需要额外状态。
            #
            # 若在这里把 status 翻成某个「已用尽」值，会带来两个问题：
            # 1 真实费用补记（回调对账、供应商补单）无法表达为正常记账
            # 2 没有值能表示「额度用完但仍在正常周期内」，人工无法区分
            #   「等下一周期」和「账户被停用」
            log.warning(
                "预算已用尽，停止新预约（status 保持 active）",
                extra=log_extra(
                    event_name="ai.budget.exhausted",
                    operation_id=budget_account_id,
                ),
            )
        return snap

    async def release(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        budget_account_id: str,
        amount: Decimal,
        expected_revision: int,
    ) -> None:
        """释放冻结（调用失败/超时，不产生费用）。"""
        amt = _money(amount, field="amount")
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE ai_budget_account
                   SET reserved_amount = GREATEST(reserved_amount - :amt, 0),
                       updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND budget_account_id = :bid
                   AND revision = :rev
                """
            ),
            {
                "t": tenant_id,
                "bid": budget_account_id,
                "amt": amt,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="预算账户已被修改")

    async def snapshot(
        self, session: AsyncSession, *, tenant_id: str, budget_account_id: str
    ) -> BudgetSnapshot | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT budget_account_id, limit_amount, spent_amount,
                           reserved_amount, currency
                      FROM ai_budget_account
                     WHERE tenant_id = :t AND budget_account_id = :bid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "bid": budget_account_id},
            )
        ).mappings().first()
        if not row:
            return None
        return BudgetSnapshot(
            budget_account_id=str(row["budget_account_id"]),
            limit_amount=Decimal(str(row["limit_amount"])),
            spent_amount=Decimal(str(row["spent_amount"])),
            reserved_amount=Decimal(str(row["reserved_amount"])),
            currency=str(row["currency"]),
        )


class BudgetReservationRepository:
    """预算冻结（一调用一冻结）。

    ## 插入顺序：**必须先建调用，再建冻结**

    真实 DDL（`ddl-DB-03.sql` L248-270）只有一条外键：

    ```
    ai_budget_reservation.(tenant_id, call_id, currency)
        -> ai_provider_call.(tenant_id, call_id, currency)     [rel254]
    ```

    `ai_provider_call.budget_reservation_id` **没有外键**，
    它只是一个逻辑引用（注释写「来源/约束见本表关系项」）。

    **这里踩过一次坑**：我先看 `information_schema` 里
    `ai_provider_call` 只有 rel248/249/250 三条 FK（model_version /
    prompt_version / provider_account），却按「列名相似 = 互为外键」
    误判成环，把类文档写成「不可满足」并绕了很多弯路。
    结论：**判断 FK 必须以 `information_schema.key_column_usage` 的
    `referenced_table_name` 为准，不能靠列名推断。**

    因此正确编排是：

    ```
    1. BudgetAccountRepository.reserve_amount()   账户上占额度（防超支的真正机制）
    2. ProviderCallRepository.new_call_id()       预生成调用 id
    3. INSERT ai_provider_call                    先落调用行
    4. reservation.create(call_id=<上一步的 id>)  再落冻结行（FK 指向已存在的调用）
    5. UPDATE ai_provider_call
         SET budget_reservation_id = <冻结 id>    回填指针（指针后置，`26` §2.3）
    ```

    第 3 步落地时 `budget_reservation_id` 是 NOT NULL 但还没有真实值，
    所以由 `ProviderCallRepository.create` 接收 `call_id`，
    并允许 `budget_reservation_id` 先填**本事务稍后会创建的** id
    （因为该列无 FK，MySQL 不会拦）。第 5 步由 `link_reservation`
    完成，或直接在 create 时就把 id 传进去（推荐，省一次 UPDATE）。
    """

    @staticmethod
    def new_reservation_id() -> str:
        """预生成冻结 id（供调用行先落库时填写）。"""
        return _new_id("rsv")

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        budget_account_id: str,
        call_id: str,
        reserved_amount: Decimal,
        currency: str,
        ttl_seconds: int = 300,
        budget_reservation_id: str | None = None,
    ) -> dict:
        """建冻结记录。

        ``uk (tenant, call_id)`` —— 一调用一冻结，重复创建会撞键。

        ``budget_reservation_id`` 建议由 ``new_reservation_id()`` 预生成
        再传入——因为 ``ai_provider_call.budget_reservation_id``
        是 NOT NULL，调用行必须先带着这个 id 落库（该列无外键），
        冻结行才随后创建（它的 FK 指向已存在的调用行）。
        """
        amt = _money(reserved_amount, field="reserved_amount")
        cur = _currency(currency)
        if amt == 0:
            raise ValidationError(
                message="冻结金额必须 > 0", reason=ReasonCode.VALIDATION_FAILED
            )
        if ttl_seconds <= 0:
            raise ValidationError(
                message="ttl_seconds 必须 > 0", reason=ReasonCode.VALIDATION_FAILED
            )

        rid = budget_reservation_id or _new_id("rsv")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO ai_budget_reservation (
                    budget_reservation_id, tenant_id, budget_account_id,
                    call_id, reserved_amount, settled_amount, currency,
                    status, expires_at, created_at, updated_at, revision
                ) VALUES (
                    :rid, :t, :bid, :cid,
                    :amt, 0.000000, :c,
                    'reserved', :exp, :now, :now, 1
                )
                """
            ),
            {
                "rid": rid,
                "t": tenant_id,
                "bid": budget_account_id,
                "cid": call_id,
                "amt": amt,
                "c": cur,
                "exp": to_db_naive(now + timedelta(seconds=ttl_seconds)),
                "now": to_db_naive(now),
            },
        )
        return {
            "budget_reservation_id": rid,
            "reserved_amount": amt,
            "status": "reserved",
        }

    async def mark_settled(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        budget_reservation_id: str,
        expected_revision: int,
        settled_amount: Decimal,
    ) -> None:
        """标记已结算。"""
        amt = _money(settled_amount, field="settled_amount")
        spec = CasSpec(
            table="ai_budget_reservation",
            scope={"tenant_id": tenant_id, "budget_reservation_id": budget_reservation_id},
            assignments={"status": "settled", "settled_amount": amt},
            extra_where=["status = 'reserved'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="冻结记录不是 reserved 状态或已被修改",
        )

    async def mark_released(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        budget_reservation_id: str,
        expected_revision: int,
    ) -> None:
        """标记已释放（无费用）。"""
        spec = CasSpec(
            table="ai_budget_reservation",
            scope={"tenant_id": tenant_id, "budget_reservation_id": budget_reservation_id},
            assignments={"status": "released"},
            extra_where=["status = 'reserved'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="冻结记录不是 reserved 状态或已被修改",
        )


class ProviderCallRepository:
    """供应商调用（双唯一键幂等）。"""

    @staticmethod
    def new_call_id() -> str:
        """预生成调用 id。

        **必须先拿到 id 才能建冻结**——两条外键互为反向（见
        ``BudgetReservationRepository`` 的类文档）。正确顺序：

        ```
        cid = ProviderCallRepository.new_call_id()
        reserve_amount(...)                        # 账户占额度
        reservation.create(call_id=cid, ...)       # 冻结行（FK -> call 待建）
        call.create(call_id=cid, budget_reservation_id=...)
        ```
        """
        return _new_id("cal")

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        caller_service: str,
        parent_run_id: str,
        parent_step_key: str,
        logical_call_key: str,
        model_version_id: str,
        provider_account_ref: str,
        provider_code: str,
        budget_reservation_id: str,
        request_payload: dict,
        parent_lease_epoch: int,
        parent_input_hash: bytes,
        parent_token_limit: int,
        parent_cost_limit: Decimal,
        parent_cost_currency: str,
        call_id: str | None = None,
        deadline_seconds: int = 120,
        workspace_id: str | None = None,
        library_id: str | None = None,
        business_node_id: str | None = None,
        prompt_version_id: str | None = None,
        scope_snapshot: dict | None = None,
        access_scope: str = "tenant",
        private_account_id: str | None = None,
        conversation_id: str | None = None,
    ) -> dict:
        """建调用记录。

        ## 两个唯一键的第二个（``active_parent_slot``）才是关键

        ``uk (tenant, caller_service, active_parent_slot)`` ——
        **同一父步骤只能有一个活跃调用**。

        ``active_parent_slot`` 由 ``parent_run_id + parent_step_key`` 派生，
        且只在活跃时非 NULL。这样：
        - 同步骤的第二个调用会撞键 → 被拒
        - 旧调用结束后置 NULL → 释放槽位

        **这是防「同一父步骤重复调用导致双倍费用」的关键约束。**
        """
        if caller_service not in {
            "web", "control", "production", "insight", "conversation", "viral"
        }:
            raise ValidationError(
                message=f"未知 caller_service {caller_service}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if provider_code not in PROVIDER_CODES:
            raise ValidationError(
                message=f"未知供应商 {provider_code}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if parent_lease_epoch < 0:
            raise ValidationError(
                message="parent_lease_epoch 不能为负",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if len(parent_input_hash) != 32:
            raise ValidationError(
                message="parent_input_hash 必须是 32 字节",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if parent_token_limit < 0:
            raise ValidationError(
                message="parent_token_limit 不能为负",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        cost_lim = _money(parent_cost_limit, field="parent_cost_limit")
        if access_scope not in ACCESS_SCOPES:
            raise ValidationError(
                message=f"非法 access_scope {access_scope}",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        cid = call_id or _new_id("cal")
        now = datetime.now(UTC)
        rq_hash = hashlib.sha256(_j(request_payload).encode("utf-8")).digest()
        # active_parent_slot：父运行 + 步骤 的组合，保证同步骤唯一
        slot = f"{parent_run_id}:{parent_step_key}"

        # 先检查逻辑调用是否已存在（重试场景）
        existing = (
            await session.execute(
                text(
                    """
                    SELECT call_id, status, revision FROM ai_provider_call
                     WHERE tenant_id = :t AND caller_service = :svc
                       AND parent_run_id = :prid
                       AND logical_call_key = :lkey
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
        if existing:
            log.info(
                "逻辑调用已存在（重试复用）",
                extra=log_extra(event_name="ai.call.logical_reuse"),
            )
            return {
                "call_id": existing["call_id"],
                "status": existing["status"],
                "reused": True,
                "revision": int(existing["revision"]),
            }

        # 槽位前置检查：宁可在这里明确报 CALL_SLOT_OCCUPIED，
        # 也不要把 `uk (tenant, caller_service, active_parent_slot)` 的
        # 1062 撞键原样抛给上层。两者都拦得住，但前者能说清原因，
        # 且不会让整个事务因 IntegrityError 进入不可用状态。
        occupant = (
            await session.execute(
                text(
                    """
                    SELECT call_id, status, created_at, deadline_at
                      FROM ai_provider_call
                     WHERE tenant_id = :t AND caller_service = :svc
                       AND active_parent_slot = :slot
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "svc": caller_service, "slot": slot},
            )
        ).mappings().first()
        if occupant:
            # 已过 deadline 的残留槽位：调用方一定会崩溃在超时上，
            # 永远不会来清槽位。这里不自动清理（自动清理会和
            # 「真正在跑的长调用」抢槽位），只给出明确错误。
            raise ConflictError(
                message=(
                    f"父步骤 {parent_step_key} 已有活跃调用 {occupant['call_id']}"
                    f"（status={occupant['status']}）；"
                    "等它结束后重试，或先置为 timeout/failed"
                ),
                reason=ReasonCode.CALL_SLOT_OCCUPIED,
            )

        await session.execute(
            text(
                """
                INSERT INTO ai_provider_call (
                    call_id, tenant_id, workspace_id, library_id,
                    caller_service, parent_run_id, parent_step_key,
                    logical_call_key, model_version_id, prompt_version_id,
                    request_hash, external_task_id, status,
                    budget_reservation_id, `usage`, estimated_cost, actual_cost,
                    cost_status, currency, result_ref, deadline_at,
                    created_at, updated_at, revision,
                    provider_account_ref, provider_code,
                    parent_lease_epoch, parent_input_hash,
                    parent_token_limit, parent_cost_limit,
                    capability_expires_at, active_parent_slot,
                    business_node_id, scope_snapshot, access_scope,
                    private_account_id, conversation_id
                ) VALUES (
                    :cid, :t, :w, :lib,
                    :svc, :prid, :pskey,
                    :lkey, :mvid, :pvid,
                    :rhash, NULL, 'pending',
                    :rsvid, NULL, NULL, NULL,
                    'pending', :cur, NULL, :deadline,
                    :now, :now, 1,
                    :pref, :pcode,
                    :lepoch, :pihash,
                    :ptok, :pcost,
                    :capexp, :slot,
                    :node, CAST(:scope AS JSON), :ascope,
                    :paid, :conv
                )
                """
            ),
            {
                "cid": cid,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "svc": caller_service,
                "prid": parent_run_id,
                "pskey": parent_step_key,
                "lkey": logical_call_key,
                "mvid": model_version_id,
                "pvid": prompt_version_id,
                "rhash": rq_hash,
                "rsvid": budget_reservation_id,
                "cur": parent_cost_currency.strip().upper(),
                "deadline": to_db_naive(now + timedelta(seconds=deadline_seconds)),
                "now": to_db_naive(now),
                "pref": provider_account_ref,
                "pcode": provider_code,
                "lepoch": parent_lease_epoch,
                "pihash": parent_input_hash,
                "ptok": parent_token_limit,
                "pcost": cost_lim,
                "capexp": to_db_naive(now + timedelta(seconds=deadline_seconds + 60)),
                "slot": slot,
                "node": business_node_id,
                "scope": _j(scope_snapshot or {}),
                "ascope": access_scope,
                "paid": private_account_id,
                "conv": conversation_id,
            },
        )
        return {"call_id": cid, "status": "pending", "reused": False, "revision": 1}

    async def complete(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        call_id: str,
        expected_revision: int,
        status: str,
        usage: dict | None = None,
        estimated_cost: Decimal | None = None,
        actual_cost: Decimal | None = None,
        result_ref: str | None = None,
        external_task_id: str | None = None,
    ) -> None:
        """完成调用。

        **必须清 ``active_parent_slot``**——否则该步骤永远无法再次调用。
        """
        if status not in CALL_STATUS:
            raise ValidationError(
                message=f"非法 status {status}", reason=ReasonCode.VALIDATION_FAILED
            )
        if status in {"pending", "running"}:
            raise ValidationError(
                message="complete 只能用于终态（succeeded/failed/timeout/cancelled）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        assignments: dict[str, Any] = {
            "status": status,
            # **关键：释放槽位**，否则父步骤永久卡死
            "active_parent_slot": None,
        }
        if usage is not None:
            # `usage` 是 MySQL 保留字，列名必须带反引号，
            # 否则 UPDATE 语句 1064 语法错误（实测踩过）。
            assignments["`usage`"] = _j(usage)
        if estimated_cost is not None:
            assignments["estimated_cost"] = _money(estimated_cost, field="estimated_cost")
        if actual_cost is not None:
            assignments["actual_cost"] = _money(actual_cost, field="actual_cost")
            assignments["cost_status"] = "settled"
        if result_ref is not None:
            assignments["result_ref"] = result_ref
        if external_task_id is not None:
            assignments["external_task_id"] = external_task_id

        spec = CasSpec(
            table="ai_provider_call",
            scope={"tenant_id": tenant_id, "call_id": call_id},
            assignments=assignments,
            extra_where=["status IN ('pending', 'running')"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="调用已结束或已被修改",
        )

    async def get(
        self, session: AsyncSession, *, tenant_id: str, call_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT call_id, tenant_id, workspace_id, library_id,
                           caller_service, parent_run_id, parent_step_key,
                           logical_call_key, model_version_id, prompt_version_id,
                           request_hash, external_task_id, status,
                           budget_reservation_id, `usage`, estimated_cost, actual_cost,
                           cost_status, currency, result_ref, deadline_at,
                           created_at, updated_at, revision,
                           provider_account_ref, provider_code,
                           parent_lease_epoch, parent_input_hash,
                           parent_token_limit, parent_cost_limit,
                           capability_expires_at, active_parent_slot,
                           business_node_id, scope_snapshot, access_scope,
                           private_account_id, conversation_id
                      FROM ai_provider_call
                     WHERE tenant_id = :t AND call_id = :cid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "cid": call_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        for k in ("usage", "scope_snapshot"):
            d[k] = _json_out(d[k])
        for k in ("request_hash", "parent_input_hash"):
            d[k] = bytes(d[k]).hex() if d[k] else None
        for k in ("deadline_at", "created_at", "updated_at", "capability_expires_at"):
            d[k] = ensure_utc(d[k])
        return d

    async def list_by_parent(
        self, session: AsyncSession, *, tenant_id: str, parent_run_id: str
    ) -> list[dict]:
        """查某父运行的全部调用（**成本归集**）。"""
        rows = (
            await session.execute(
                text(
                    """
                    SELECT call_id, parent_step_key, logical_call_key,
                           provider_code, status, cost_status,
                           estimated_cost, actual_cost, currency, created_at
                      FROM ai_provider_call
                     WHERE tenant_id = :t AND parent_run_id = :prid
                     ORDER BY created_at
                    """
                ),
                {"t": tenant_id, "prid": parent_run_id},
            )
        ).mappings().all()
        return [
            {**dict(r), "created_at": ensure_utc(r["created_at"])} for r in rows
        ]


class CostEntryRepository:
    """费用分录（**增量账本**）。"""

    async def record(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        call_id: str,
        budget_account_id: str,
        command_id: str,
        entry_kind: str,
        amount_delta: Decimal,
        currency: str,
        provider_account_ref: str,
        provider_charge_key: str,
        pricing_snapshot: dict | None = None,
        usage_snapshot: dict | None = None,
        budget_reservation_id: str | None = None,
        provider_callback_ref: str | None = None,
        occurred_at: datetime | None = None,
    ) -> dict:
        """记一条费用分录。

        ## 双重幂等

        | 唯一键 | 防什么 |
        | --- | --- |
        | ``(provider_account_ref, provider_charge_key)`` | **平台账单重复入账** |
        | ``(tenant, command_id)`` | 我方命令重复 |

        **``provider_charge_key`` 是最重要的**：
        平台账单回调重试、或拉账单与回调撞上，会导致同一笔费用入账两次。
        用平台侧的唯一标识去重，才是真正的防线。

        ## ``amount_delta`` 是增量

        正数=增加费用，负数=退款/调整。**用增量不用覆盖**：
        任何时刻余额都能由分录累加得出，可审计。
        """
        if entry_kind not in ENTRY_KINDS:
            raise ValidationError(
                message=f"非法 entry_kind {entry_kind}；允许 {sorted(ENTRY_KINDS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        cur = _currency(currency)
        if not provider_charge_key.strip():
            raise ValidationError(
                message="provider_charge_key 不能为空（平台费用唯一标识）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        # 真 DDL：pricing_snapshot / usage_snapshot 都是 **NOT NULL JSON**。
        # 传 NULL 会 1048（无默认值），传 '' 会 3140（JSON 语法错误），
        # 所以无论调用方给不给，都必须落成合法的 JSON 对象 `{}`。
        psnap = _j(pricing_snapshot or {})
        usnap = _j(usage_snapshot or {})
        # amount_delta 可为负（refund/adjust），但绝对值要合规
        amt = amount_delta.quantize(Decimal("0.000001"))
        if amt != amount_delta:
            raise ValidationError(
                message="amount_delta 超过 6 位小数", reason=ReasonCode.VALIDATION_FAILED
            )

        eid = _new_id("cst")
        now = datetime.now(UTC)
        # 服务侧命令幂等：先查
        dup_cmd = (
            await session.execute(
                text(
                    "SELECT cost_entry_id FROM ai_provider_cost_entry "
                    "WHERE tenant_id = :t AND command_id = :cmd LIMIT 1"
                ),
                {"t": tenant_id, "cmd": command_id},
            )
        ).scalar()
        if dup_cmd:
            return {
                "cost_entry_id": str(dup_cmd),
                "duplicate": True,
                "reason": "command_id",
            }

        # 平台账单去重
        dup_charge = (
            await session.execute(
                text(
                    "SELECT cost_entry_id FROM ai_provider_cost_entry "
                    "WHERE provider_account_ref = :pref AND provider_charge_key = :ck "
                    "LIMIT 1"
                ),
                {"pref": provider_account_ref, "ck": provider_charge_key},
            )
        ).scalar()
        if dup_charge:
            log.info(
                "平台账单已入账（去重）",
                extra=log_extra(event_name="ai.cost.duplicate_charge"),
            )
            return {
                "cost_entry_id": str(dup_charge),
                "duplicate": True,
                "reason": "provider_charge_key",
            }

        await session.execute(
            text(
                """
                INSERT INTO ai_provider_cost_entry (
                    cost_entry_id, tenant_id, call_id, budget_account_id,
                    budget_reservation_id, command_id, entry_kind,
                    amount_delta, currency, provider_account_ref,
                    provider_charge_key, provider_callback_ref,
                    pricing_snapshot, usage_snapshot, occurred_at,
                    created_at, updated_at, revision
                ) VALUES (
                    :eid, :t, :cid, :bid,
                    :rsvid, :cmd, :kind,
                    :amt, :cur, :pref,
                    :ckey, :cbref,
                    CAST(:psnap AS JSON), CAST(:usnap AS JSON), :occ,
                    :now, :now, 1
                )
                """
            ),
            {
                "eid": eid,
                "t": tenant_id,
                "cid": call_id,
                "bid": budget_account_id,
                "rsvid": budget_reservation_id,
                "cmd": command_id,
                "kind": entry_kind,
                "amt": amt,
                "cur": cur,
                "pref": provider_account_ref,
                "ckey": provider_charge_key,
                "cbref": provider_callback_ref,
                "psnap": psnap,
                "usnap": usnap,
                "occ": to_db_naive(occurred_at or now),
                "now": to_db_naive(now),
            },
        )
        return {"cost_entry_id": eid, "duplicate": False, "reason": None}

    async def sum_by_call(
        self, session: AsyncSession, *, tenant_id: str, call_id: str
    ) -> Decimal:
        """汇总某调用的费用（**对账用**）。"""
        total = (
            await session.execute(
                text(
                    "SELECT COALESCE(SUM(amount_delta), 0) "
                    "FROM ai_provider_cost_entry "
                    "WHERE tenant_id = :t AND call_id = :cid"
                ),
                {"t": tenant_id, "cid": call_id},
            )
        ).scalar_one()
        return Decimal(str(total))

    async def sum_by_parent_run(
        self, session: AsyncSession, *, tenant_id: str, parent_run_id: str
    ) -> Decimal:
        """汇总某父运行的全部费用（**成本归集**）。"""
        total = (
            await session.execute(
                text(
                    """
                    SELECT COALESCE(SUM(e.amount_delta), 0)
                      FROM ai_provider_cost_entry e
                      JOIN ai_provider_call c
                        ON c.tenant_id = e.tenant_id AND c.call_id = e.call_id
                     WHERE e.tenant_id = :t AND c.parent_run_id = :prid
                    """
                ),
                {"t": tenant_id, "prid": parent_run_id},
            )
        ).scalar_one()
        return Decimal(str(total))


# ---------------------------------------------------------------------------
# 目录类（目录项，非租户业务数据）
#
# 这四张表与上面四张关键区别：它们**没有 tenant_id**，用
# ``catalog_scope`` + ``scope_key`` 表达可见范围。
#
# ``catalog_scope`` 取值 ``global`` / ``tenant``：
# - ``global``：平台预置（官方价格表、官方模型清单），``owner_tenant_id`` 为 NULL
# - ``tenant``：租户自定义，``owner_tenant_id`` 必须非空
#
# ``scope_key`` 是 **派生值**：global → ``"global"``；tenant → ``tenant_id``。
# 把 scope 拍平成一个字符串列的好处是唯一键可以统一为
# ``(scope_key, ...业务键...)``，不用为 global/tenant 写两套约束。
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class CatalogScope:
    """目录作用域。"""

    catalog_scope: str
    owner_tenant_id: str | None
    scope_key: str


def _catalog_scope(owner_tenant_id: str | None) -> CatalogScope:
    """生成 ``(catalog_scope, owner_tenant_id, scope_key)`` 三元组。

    ## ``scope_key`` 的取值格式（`26` §48 / DBT-058~060 / DBT-064）

    设计文档明确规定：``scope_key = platform`` 或 ``scope_key = tenant:<id>``。

    | ``catalog_scope`` | `owner_tenant_id` | `scope_key` |
    | --- | --- | --- |
    | ``global`` | NULL | ``"platform"`` |
    | ``tenant`` | 非空 | ``"tenant:<id>"`` |

    **为什么带前缀而不是裸租户 id**：裸 id 会和平台级固定值
    （``platform``）形成命名空间重名风险——哪天有个租户的 id 恰好
    是 ``"platform"``，两者就撞在一起了。带前缀后两个命名空间不相交。

    **为什么 global 的 scope_key 是 ``platform`` 而不是 ``global``**：
    这是 `26` 的原文口径，多处（§48、DBT-058~064）一致。搞错会让
    平台预置目录在按 `scope_key` 精确查询时全部查不到。

    **不允许 ``catalog_scope=tenant`` 但 ``owner_tenant_id`` 为空**：
    那会退化成「所有人可见的租户私有目录」，语义自相矛盾。
    """
    if owner_tenant_id is not None:
        tid = owner_tenant_id.strip()
        if not tid:
            raise ValidationError(
                message="owner_tenant_id 不能是空白字符串（global 请传 None）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if tid == "platform":
            # 裸 "platform" 作为租户 id 会让两个命名空间撞车
            raise ValidationError(
                message="owner_tenant_id 不能为 'platform'（与平台目录保留键冲突）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        return CatalogScope("tenant", tid, f"tenant:{tid}")
    return CatalogScope("global", None, PLATFORM_SCOPE_KEY)


class ProviderAccountRepository:
    """供应商账户（凭据引用，**不存明文密钥**）。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        provider_code: str,
        display_name: str,
        credential_ref: str,
        callback_verifier_ref: str,
        key_id: str,
        owner_tenant_id: str | None = None,
        region_policy: dict | None = None,
        status: str = "active",
    ) -> dict:
        """建供应商账户。

        ``uk (scope_key, provider_code, provider_account_id)`` 里含主键本身，
        实际约束等价于 ``(scope_key, provider_code)`` 唯一——
        **同一作用域同一供应商只能有一个活跃账户**，
        多账户轮换要靠 ``status`` 切换而不是建多条。

        ``credential_ref`` / ``callback_verifier_ref`` 存的是
        **密钥管理系统里的引用路径**，不是密钥本身。
        """
        if provider_code not in PROVIDER_CODES:
            raise ValidationError(
                message=f"未知供应商 {provider_code}；允许 {sorted(PROVIDER_CODES)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if status not in {"active", "disabled"}:
            raise ValidationError(
                message="status 只能是 active / disabled",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        for fname, v in (
            ("display_name", display_name),
            ("credential_ref", credential_ref),
            ("callback_verifier_ref", callback_verifier_ref),
            ("key_id", key_id),
        ):
            if not v or not v.strip():
                raise ValidationError(
                    message=f"{fname} 不能为空", reason=ReasonCode.VALIDATION_FAILED
                )
        # 明文密钥防呆：这些引用必须以 scheme 开头，形如 `sm://`/`env://`/`file://`
        if "://" not in credential_ref:
            raise ValidationError(
                message="credential_ref 必须是密钥引用（如 sm://ai/openai/prod），不能是明文",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        sc = _catalog_scope(owner_tenant_id)
        paid = _new_id("pacct")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO ai_provider_account (
                    provider_account_id, catalog_scope, owner_tenant_id, scope_key,
                    provider_code, display_name, credential_ref,
                    callback_verifier_ref, key_id, region_policy, status,
                    rotated_at, created_at, updated_at, revision
                ) VALUES (
                    :pid, :cs, :own, :skey,
                    :pcode, :dname, :cref,
                    :vref, :kid, CAST(:rpolicy AS JSON), :st,
                    NULL, :now, :now, 1
                )
                """
            ),
            {
                "pid": paid,
                "cs": sc.catalog_scope,
                "own": sc.owner_tenant_id,
                "skey": sc.scope_key,
                "pcode": provider_code,
                "dname": display_name,
                "cref": credential_ref,
                "vref": callback_verifier_ref,
                "kid": key_id,
                "rpolicy": _j(region_policy or {}),
                "st": status,
                "now": to_db_naive(now),
            },
        )
        return {
            "provider_account_id": paid,
            "catalog_scope": sc.catalog_scope,
            "scope_key": sc.scope_key,
            "provider_code": provider_code,
            "status": status,
            "revision": 1,
        }

    async def find(
        self,
        session: AsyncSession,
        *,
        provider_code: str,
        owner_tenant_id: str | None = None,
    ) -> dict | None:
        """按作用域查活跃账户。**租户私有优先于全局**。

        **注意**：这只做查询，不提交。若与写入同一事务内使用，
        必须自己 commit——否则外层 session_scope 结束时回滚，
        前面的 INSERT 会一起消失（本方法曾因测试脚本漏 commit 而查空）。
        """
        tid = (owner_tenant_id or "").strip()
        if tid:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT provider_account_id, provider_code, display_name,
                               scope_key, catalog_scope, status, revision
                          FROM ai_provider_account
                         WHERE scope_key = :skey AND provider_code = :pcode
                         LIMIT 1
                        """
                    ),
                    {"skey": tenant_scope_key(tid), "pcode": provider_code},
                )
            ).mappings().first()
            if row:
                return dict(row)
        row = (
            await session.execute(
                text(
                    """
                    SELECT provider_account_id, provider_code, display_name,
                           scope_key, catalog_scope, status, revision
                      FROM ai_provider_account
                     WHERE scope_key = :pkey AND provider_code = :pcode
                     LIMIT 1
                    """
                ),
                {"pkey": PLATFORM_SCOPE_KEY, "pcode": provider_code},
            )
        ).mappings().first()
        return dict(row) if row else None


class ModelVersionRepository:
    """模型版本（价格表随版本走，**换价必须发新版本**）。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        provider_code: str,
        model_code: str,
        version_tag: str,
        display_name: str,
        adapter_type: str,
        adapter_key: str,
        pricing: dict,
        currency: str,
        owner_tenant_id: str | None = None,
        provider_account_ref: str | None = None,
        capabilities: dict | None = None,
        region_policy: dict | None = None,
        adapter_config: dict | None = None,
        input_schema_version: str = "v1",
        legacy_model_id: str | None = None,
        status: str = "active",
    ) -> dict:
        """建模型版本。

        ## 为什么价格在版本里而不是单独的价格表

        ``(scope_key, provider_code, model_code, version_tag)`` 唯一。

        供应商调价时**必须发新 ``version_tag``**，而不是改旧版本的价格：
        改旧版本会让历史调用记录的成本无法复算——
        当时到底按什么价扣的钱，永久丢失。

        这正是 ``ai_provider_call.model_version_id`` 存在的意义：
        调用记录指向**当时那一刻的版本**，成本可追溯到具体价格。
        """
        if provider_code not in PROVIDER_CODES:
            raise ValidationError(
                message=f"未知供应商 {provider_code}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not pricing:
            raise ValidationError(
                message="pricing 不能为空（没有价格无法计费）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        cur = _currency(currency)
        sc = _catalog_scope(owner_tenant_id)
        mvid = _new_id("mver")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO ai_model_version (
                    model_version_id, catalog_scope, owner_tenant_id, scope_key,
                    legacy_model_id, provider_code, model_code, version_tag,
                    capabilities, input_schema_version, pricing, currency,
                    region_policy, status, created_at, updated_at, revision,
                    provider_account_ref, adapter_type, adapter_key,
                    adapter_config, display_name
                ) VALUES (
                    :mvid, :cs, :own, :skey,
                    :lmid, :pcode, :mcode, :vtag,
                    CAST(:caps AS JSON), :isv, CAST(:pricing AS JSON), :cur,
                    CAST(:rpolicy AS JSON), :st, :now, :now, 1,
                    :pref, :atype, :akey,
                    CAST(:aconf AS JSON), :dname
                )
                """
            ),
            {
                "mvid": mvid,
                "cs": sc.catalog_scope,
                "own": sc.owner_tenant_id,
                "skey": sc.scope_key,
                "lmid": legacy_model_id,
                "pcode": provider_code,
                "mcode": model_code,
                "vtag": version_tag,
                "caps": _j(capabilities or {}),
                "isv": input_schema_version,
                "pricing": _j(pricing),
                "cur": cur,
                "rpolicy": _j(region_policy or {}),
                "st": status,
                "now": to_db_naive(now),
                "pref": provider_account_ref,
                "atype": adapter_type,
                "akey": adapter_key,
                "aconf": _j(adapter_config or {}),
                "dname": display_name,
            },
        )
        return {
            "model_version_id": mvid,
            "scope_key": sc.scope_key,
            "pricing": pricing,
            "currency": cur,
            "revision": 1,
        }

    async def resolve(
        self,
        session: AsyncSession,
        *,
        provider_code: str,
        model_code: str,
        version_tag: str,
        owner_tenant_id: str | None = None,
    ) -> dict | None:
        """按 ``(供应商, 模型, 版本)`` 解析出**具体版本**。租户私有优先。"""
        tid = (owner_tenant_id or "").strip()
        keys = (
            [tenant_scope_key(tid), PLATFORM_SCOPE_KEY]
            if tid
            else [PLATFORM_SCOPE_KEY]
        )
        for skey in keys:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT model_version_id, provider_code, model_code,
                               version_tag, pricing, currency, capabilities,
                               adapter_type, adapter_key, status, scope_key
                          FROM ai_model_version
                         WHERE scope_key = :skey AND provider_code = :pcode
                           AND model_code = :mcode AND version_tag = :vtag
                         LIMIT 1
                        """
                    ),
                    {
                        "skey": skey,
                        "pcode": provider_code,
                        "mcode": model_code,
                        "vtag": version_tag,
                    },
                )
            ).mappings().first()
            if row:
                d = dict(row)
                d["pricing"] = _json_out(d["pricing"]) or {}
                d["capabilities"] = _json_out(d["capabilities"]) or {}
                return d
        return None


class PromptVersionRepository:
    """提示词版本（**模板不可变，改模板必须发新版本**）。

    ``uk (scope_key, prompt_key, version_tag)``
    """

    async def create(
        self,
        session: AsyncSession,
        *,
        prompt_key: str,
        version_tag: str,
        template_ref: str,
        template_body: str,
        output_schema_ref: str,
        owner_tenant_id: str | None = None,
        input_schema: dict | None = None,
        status: str = "draft",
    ) -> dict:
        """建提示词版本。

        ## ``template_hash`` 由服务端计算，不接受调用方传入

        ``template_hash`` 是「这份 prompt 就是当时那份」的证据。
        如果允许调用方传 hash，传一个对不上的值就能让篡改无法被发现。
        所以这里**接收模板原文、本地算 SHA256**。

        ## 为什么不存模板原文

        ``template_ref`` 指向受审的对象存储（``s3://`` / ``sm://``），
        表里只存 hash。原文和 hash 分离，是为了让原文可轮转存储位置
        而 hash 永远可验证。
        """
        if not prompt_key or not prompt_key.strip():
            raise ValidationError(
                message="prompt_key 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if not version_tag or not version_tag.strip():
            raise ValidationError(
                message="version_tag 不能为空（模板不可变，改模板必须发新版本）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not template_ref or "://" not in template_ref:
            raise ValidationError(
                message="template_ref 必须是受审对象引用（如 s3://ai/prompts/x.txt）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not template_body:
            raise ValidationError(
                message="template_body 不能为空（hash 必须由服务端从原文计算）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not output_schema_ref or not output_schema_ref.strip():
            raise ValidationError(
                message="output_schema_ref 不能为空（结构化输出必须声明 schema）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if status not in PROMPT_STATUS:
            raise ValidationError(
                message=f"非法 status {status}；允许 {sorted(PROMPT_STATUS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        sc = _catalog_scope(owner_tenant_id)
        pid = _new_id("pver")
        now = datetime.now(UTC)
        # 规范化后算 hash：行尾统一 LF，否则 Windows 编辑一次 hash 就变了
        normalized = template_body.replace("\r\n", "\n").replace("\r", "\n")
        thash = hashlib.sha256(normalized.encode("utf-8")).digest()

        await session.execute(
            text(
                """
                INSERT INTO ai_prompt_version (
                    prompt_version_id, catalog_scope, owner_tenant_id, scope_key,
                    prompt_key, version_tag, template_ref, template_hash,
                    input_schema, output_schema_ref, status,
                    created_at, updated_at, revision
                ) VALUES (
                    :pid, :cs, :own, :skey,
                    :pkey, :vtag, :tref, :thash,
                    CAST(:ischema AS JSON), :osref, :st,
                    :now, :now, 1
                )
                """
            ),
            {
                "pid": pid,
                "cs": sc.catalog_scope,
                "own": sc.owner_tenant_id,
                "skey": sc.scope_key,
                "pkey": prompt_key,
                "vtag": version_tag,
                "tref": template_ref,
                "thash": thash,
                "ischema": _j(input_schema or {}),
                "osref": output_schema_ref,
                "st": status,
                "now": to_db_naive(now),
            },
        )
        return {
            "prompt_version_id": pid,
            "scope_key": sc.scope_key,
            "version_tag": version_tag,
            "template_hash": thash.hex(),
            "status": status,
            "revision": 1,
        }

    async def resolve(
        self,
        session: AsyncSession,
        *,
        prompt_key: str,
        version_tag: str,
        owner_tenant_id: str | None = None,
    ) -> dict | None:
        """按 ``(prompt_key, version_tag)`` 解析。**租户私有优先**。"""
        tid = (owner_tenant_id or "").strip()
        keys = (
            [tenant_scope_key(tid), PLATFORM_SCOPE_KEY]
            if tid
            else [PLATFORM_SCOPE_KEY]
        )
        for skey in keys:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT prompt_version_id, prompt_key, version_tag,
                               template_ref, template_hash, input_schema,
                               output_schema_ref, status, scope_key
                          FROM ai_prompt_version
                         WHERE scope_key = :skey AND prompt_key = :pkey
                           AND version_tag = :vtag
                         LIMIT 1
                        """
                    ),
                    {"skey": skey, "pkey": prompt_key, "vtag": version_tag},
                )
            ).mappings().first()
            if row:
                d = dict(row)
                d["input_schema"] = _json_out(d["input_schema"]) or {}
                d["template_hash"] = (
                    bytes(d["template_hash"]).hex() if d["template_hash"] else None
                )
                return d
        return None

    async def verify_template(
        self,
        session: AsyncSession,
        *,
        prompt_version_id: str,
        template_body: str,
    ) -> dict:
        """校验「当前模板原文」是否仍是该版本登记的那份。

        **用途**：调用前自检，防止对象存储里的模板被误覆盖。
        hash 不算一致就不能用——否则同一 ``prompt_version_id``
        跑出两种结果，报告可复现性直接失效。
        """
        row = (
            await session.execute(
                text(
                    "SELECT template_hash FROM ai_prompt_version "
                    "WHERE prompt_version_id = :pid LIMIT 1"
                ),
                {"pid": prompt_version_id},
            )
        ).scalar()
        if row is None:
            raise NotFoundError(message="提示词版本不存在")
        normalized = template_body.replace("\r\n", "\n").replace("\r", "\n")
        actual = hashlib.sha256(normalized.encode("utf-8")).digest()
        expected = bytes(row)
        return {
            "ok": actual == expected,
            "expected": expected.hex(),
            "actual": actual.hex(),
        }

    async def publish(
        self,
        session: AsyncSession,
        *,
        prompt_version_id: str,
        expected_revision: int,
    ) -> None:
        """``draft`` → ``active``。

        **只允许从 draft 出发**：对已 active 的再 publish 是无效操作；
        对 retired 的 publish 会让历史接口静默复活。
        """
        spec = CasSpec(
            table="ai_prompt_version",
            scope={"prompt_version_id": prompt_version_id},
            assignments={"status": "active"},
            extra_where=["status = 'draft'"],
        )
        await cas_update(
            session,
            spec,
            expected_revision=expected_revision,
            conflict_message="提示词版本不是 draft 状态或已被修改",
        )


class WorkflowDefinitionRepository:
    """工作流版本（**``pipeline_hash`` 可验证，``resume_format`` 必须显式**）。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        workflow_key: str,
        version_tag: str,
        pipeline_spec_ref: str,
        pipeline_body: str,
        policy_version: str,
        owner_tenant_id: str | None = None,
        state_schema_version: str = "v1",
        resume_format: str = "pipeline-resume.v1",
        status: str = "draft",
    ) -> dict:
        """建工作流版本。

        ## ``resume_format`` 为什么必须显式写死

        工作流中断后要从「已提交的 step」恢复。恢复格式一旦变更
        （字段增删、编号规则变化），旧的检查点就**无法被新代码解释**。

        把它作为一列显式记录，恢复时先比对格式再恢复——
        对不上就明确报错，而不是按新格式硬解析出一堆错乱状态。

        ## ``pipeline_hash`` 同 ``template_hash``

        由服务端从原文计算，不接受调用方传入。
        """
        if not workflow_key or not workflow_key.strip():
            raise ValidationError(
                message="workflow_key 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if not version_tag or not version_tag.strip():
            raise ValidationError(
                message="version_tag 不能为空（定义不可变，改定义必须发新版本）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not pipeline_spec_ref or "://" not in pipeline_spec_ref:
            raise ValidationError(
                message="pipeline_spec_ref 必须是受审对象引用",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not pipeline_body:
            raise ValidationError(
                message="pipeline_body 不能为空（hash 必须由服务端从原文计算）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not policy_version or not policy_version.strip():
            raise ValidationError(
                message="policy_version 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if not state_schema_version or not state_schema_version.strip():
            raise ValidationError(
                message="state_schema_version 不能为空（显式步骤 IO schema 版本）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if resume_format not in RESUME_FORMATS:
            raise ValidationError(
                message=f"非法 resume_format {resume_format}；允许 {sorted(RESUME_FORMATS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if status not in WORKFLOW_STATUS:
            raise ValidationError(
                message=f"非法 status {status}",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        sc = _catalog_scope(owner_tenant_id)
        wid = _new_id("wver")
        now = datetime.now(UTC)
        normalized = pipeline_body.replace("\r\n", "\n").replace("\r", "\n")
        phash = hashlib.sha256(normalized.encode("utf-8")).digest()

        await session.execute(
            text(
                """
                INSERT INTO ai_workflow_definition (
                    workflow_version_id, catalog_scope, owner_tenant_id, scope_key,
                    workflow_key, version_tag, pipeline_spec_ref, pipeline_hash,
                    state_schema_version, resume_format, policy_version, status,
                    created_at, updated_at, revision
                ) VALUES (
                    :wid, :cs, :own, :skey,
                    :wkey, :vtag, :pref, :phash,
                    :ssv, :rfmt, :pver, :st,
                    :now, :now, 1
                )
                """
            ),
            {
                "wid": wid,
                "cs": sc.catalog_scope,
                "own": sc.owner_tenant_id,
                "skey": sc.scope_key,
                "wkey": workflow_key,
                "vtag": version_tag,
                "pref": pipeline_spec_ref,
                "phash": phash,
                "ssv": state_schema_version,
                "rfmt": resume_format,
                "pver": policy_version,
                "st": status,
                "now": to_db_naive(now),
            },
        )
        return {
            "workflow_version_id": wid,
            "scope_key": sc.scope_key,
            "version_tag": version_tag,
            "pipeline_hash": phash.hex(),
            "resume_format": resume_format,
            "status": status,
            "revision": 1,
        }

    async def resolve(
        self,
        session: AsyncSession,
        *,
        workflow_key: str,
        version_tag: str,
        owner_tenant_id: str | None = None,
    ) -> dict | None:
        """按 ``(workflow_key, version_tag)`` 解析。**租户私有优先**。"""
        tid = (owner_tenant_id or "").strip()
        keys = (
            [tenant_scope_key(tid), PLATFORM_SCOPE_KEY]
            if tid
            else [PLATFORM_SCOPE_KEY]
        )
        for skey in keys:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT workflow_version_id, workflow_key, version_tag,
                               pipeline_spec_ref, pipeline_hash,
                               state_schema_version, resume_format,
                               policy_version, status, scope_key
                          FROM ai_workflow_definition
                         WHERE scope_key = :skey AND workflow_key = :wkey
                           AND version_tag = :vtag
                         LIMIT 1
                        """
                    ),
                    {"skey": skey, "wkey": workflow_key, "vtag": version_tag},
                )
            ).mappings().first()
            if row:
                d = dict(row)
                d["pipeline_hash"] = (
                    bytes(d["pipeline_hash"]).hex() if d["pipeline_hash"] else None
                )
                return d
        return None

    async def verify_pipeline(
        self,
        session: AsyncSession,
        *,
        workflow_version_id: str,
        pipeline_body: str,
    ) -> dict:
        """校验当前 pipeline 原文是否仍是该版本登记的那份。"""
        row = (
            await session.execute(
                text(
                    "SELECT pipeline_hash FROM ai_workflow_definition "
                    "WHERE workflow_version_id = :wid LIMIT 1"
                ),
                {"wid": workflow_version_id},
            )
        ).scalar()
        if row is None:
            raise NotFoundError(message="工作流版本不存在")
        normalized = pipeline_body.replace("\r\n", "\n").replace("\r", "\n")
        actual = hashlib.sha256(normalized.encode("utf-8")).digest()
        expected = bytes(row)
        return {
            "ok": actual == expected,
            "expected": expected.hex(),
            "actual": actual.hex(),
        }

    async def check_resumable(
        self,
        session: AsyncSession,
        *,
        workflow_version_id: str,
        resume_format: str,
    ) -> dict:
        """恢复前检查格式是否匹配。

        **这是「拒绝恢复」而不是「尽力恢复」**：格式不匹配时强行按新
        格式解析，会把旧检查点里的字段错位映射成错误状态，
        比直接失败危险得多。
        """
        row = (
            await session.execute(
                text(
                    "SELECT resume_format, status FROM ai_workflow_definition "
                    "WHERE workflow_version_id = :wid LIMIT 1"
                ),
                {"wid": workflow_version_id},
            )
        ).mappings().first()
        if not row:
            raise NotFoundError(message="工作流版本不存在")
        return {
            "ok": row["resume_format"] == resume_format,
            "registered": row["resume_format"],
            "requested": resume_format,
            "status": row["status"],
        }


class ProviderCallbackRepository:
    """供应商回调（**按事件去重 + 验签状态 + 孤儿期**）。

    ``uk (provider_code, provider_account_ref, provider_event_id)``

    ## ``tenant_id`` / ``call_id`` 可空是刻意的

    回调可能**先于**我方调用落地（网络乱序、异步任务快返回）。
    此时无法可信地确定租户（回调自报的 tenant 不可信），
    所以 ``tenant_id`` 留 NULL，等关联到真实 call 后再补。

    **绝不按回调自报的 tenant 写入**——那是越权的经典入口。
    """

    async def receive(
        self,
        session: AsyncSession,
        *,
        provider_code: str,
        provider_account_ref: str,
        provider_event_id: str,
        payload: dict,
        verification_method: str,
        verified: bool,
        signature_verified: bool,
        call_id: str | None = None,
        tenant_id: str | None = None,
        provider_occurred_at: datetime | None = None,
        result_ref: str | None = None,
    ) -> dict:
        """收一条回调。**重复事件直接返回已存在记录**。"""
        if provider_code not in PROVIDER_CODES:
            raise ValidationError(
                message=f"未知供应商 {provider_code}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not provider_event_id or not provider_event_id.strip():
            raise ValidationError(
                message="provider_event_id 不能为空（事件去重键）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if verification_method not in VERIFICATION_METHODS:
            raise ValidationError(
                message=f"非法 verification_method {verification_method}；"
                f"允许 {sorted(VERIFICATION_METHODS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        # 签名方式必须 signature_verified 为真，否则视为未验证
        if verification_method == "signature" and verified and not signature_verified:
            raise ValidationError(
                message="verification_method=signature 时 verified 必须伴随 signature_verified=1",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        # 轮询方式不得伪装成签名
        if verification_method == "authenticated_poll" and signature_verified:
            raise ValidationError(
                message="authenticated_poll 不应有 signature_verified=1（不得把轮询伪装成签名）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if tenant_id is not None and not tenant_id.strip():
            raise ValidationError(
                message="tenant_id 不能是空白字符串（未知请传 None）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        existing = (
            await session.execute(
                text(
                    """
                    SELECT callback_id, status, revision FROM ai_provider_callback
                     WHERE provider_code = :pcode
                       AND provider_account_ref = :pref
                       AND provider_event_id = :peid
                     LIMIT 1
                    """
                ),
                {
                    "pcode": provider_code,
                    "pref": provider_account_ref,
                    "peid": provider_event_id,
                },
            )
        ).mappings().first()
        if existing:
            log.info(
                "回调事件重复（去重）",
                extra=log_extra(event_name="ai.callback.duplicate"),
            )
            return {
                "callback_id": existing["callback_id"],
                "status": existing["status"],
                "duplicate": True,
                "revision": int(existing["revision"]),
            }

        cbid = _new_id("cbk")
        now = datetime.now(UTC)
        phash = hashlib.sha256(_j(payload).encode("utf-8")).digest()

        await session.execute(
            text(
                """
                INSERT INTO ai_provider_callback (
                    callback_id, tenant_id, provider_code, provider_event_id,
                    provider_account_ref, call_id, payload_hash,
                    signature_verified, provider_occurred_at, received_at,
                    status, result_ref, created_at, updated_at, revision,
                    verification_method, verified
                ) VALUES (
                    :cbid, :t, :pcode, :peid,
                    :pref, :cid, :phash,
                    :sigver, :pocc, :now,
                    'received', :rref, :now, :now, 1,
                    :vmethod, :verified
                )
                """
            ),
            {
                "cbid": cbid,
                "t": tenant_id,
                "pcode": provider_code,
                "peid": provider_event_id,
                "pref": provider_account_ref,
                "cid": call_id,
                "phash": phash,
                "sigver": 1 if signature_verified else 0,
                "pocc": to_db_naive(provider_occurred_at) if provider_occurred_at else None,
                "now": to_db_naive(now),
                "rref": result_ref,
                "vmethod": verification_method,
                "verified": 1 if verified else 0,
            },
        )
        return {
            "callback_id": cbid,
            "status": "received",
            "duplicate": False,
            "revision": 1,
        }

    async def bind_call(
        self,
        session: AsyncSession,
        *,
        callback_id: str,
        tenant_id: str,
        call_id: str,
        expected_revision: int,
    ) -> None:
        """把孤儿回调关联到真实调用（**同时补 tenant_id**）。

        ``tenant_id`` 只能从**调用记录**取得，不能从回调自报值取。
        这里之所以要求调用方显式传 ``tenant_id``，是为了让调用方
        从 ``ai_provider_call`` 读出来后传入——而不是直接抄回调体。
        """
        if not tenant_id or not tenant_id.strip():
            raise ValidationError(
                message="tenant_id 必须从 ai_provider_call 读取后传入",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        spec = CasSpec(
            table="ai_provider_callback",
            scope={"callback_id": callback_id},
            assignments={"tenant_id": tenant_id, "call_id": call_id, "status": "bound"},
            extra_where=["call_id IS NULL"],
        )
        await cas_update(
            session,
            spec,
            expected_revision=expected_revision,
            conflict_message="回调已关联到其他调用或已被修改",
        )

    async def mark_applied(
        self,
        session: AsyncSession,
        *,
        callback_id: str,
        expected_revision: int,
        result_ref: str | None = None,
    ) -> None:
        """标记已应用到业务状态。

        **只有 ``verified=1`` 且已 ``bound`` 的才能应用**——
        未验签的回调不能改变任何业务状态。
        """
        assignments: dict[str, Any] = {"status": "applied"}
        if result_ref is not None:
            assignments["result_ref"] = result_ref
        spec = CasSpec(
            table="ai_provider_callback",
            scope={"callback_id": callback_id},
            assignments=assignments,
            extra_where=["status = 'bound'", "verified = 1"],
        )
        await cas_update(
            session,
            spec,
            expected_revision=expected_revision,
            conflict_message="回调未验签、未关联或已被应用",
        )

    async def list_orphans(
        self, session: AsyncSession, *, provider_code: str, limit: int = 100
    ) -> list[dict]:
        """列出待关联的孤儿回调（``call_id IS NULL``）。

        回调先于调用到达时落在这里，等调用建好后由关联任务补 tenant。
        """
        rows = (
            await session.execute(
                text(
                    """
                    SELECT callback_id, provider_event_id, provider_account_ref,
                           signature_verified, verified, received_at, revision
                      FROM ai_provider_callback
                     WHERE provider_code = :pcode AND call_id IS NULL
                     ORDER BY received_at
                     LIMIT :lim
                    """
                ),
                {"pcode": provider_code, "lim": int(limit)},
            )
        ).mappings().all()
        return [
            {**dict(r), "received_at": ensure_utc(r["received_at"])} for r in rows
        ]


def period_bounds(at: datetime, *, granularity: str = "month") -> tuple[datetime, datetime]:
    """算出 ``at`` 所在周期的 ``[start, end)``。

    ## 为什么半开区间 ``[start, end)``

    用闭区间 ``[start, end]`` 时，相邻两个月会在边界那一毫秒重叠
    （上月末 23:59:59.999999 与下月初 00:00:00.000000 若都用闭区间
    且精度到微秒，则 ``period_end`` 必须写成下月 1 日减 1 微秒，
    任何一处写错就成了重叠或空洞）。

    半开区间让「重叠判定」退化成一个干净的比较：

    ```
    相交  <=>  a.start < b.end  AND  a.end > b.start
    ```

    ## 边界必须对齐自然月

    不能用「每 30 天」。否则周期起点会逐月漂移，跨年后与
    财务月报完全对不上。
    """
    if granularity not in PERIOD_GRANULARITIES:
        raise ValidationError(
            message=f"非法 granularity {granularity}；允许 {sorted(PERIOD_GRANULARITIES)}",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if at.tzinfo is None:
        raise ValidationError(
            message="at 必须带时区（预算周期按 UTC 计算）",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    u = at.astimezone(UTC)
    if granularity == "month":
        start = datetime(u.year, u.month, 1, tzinfo=UTC)
        end = (
            datetime(u.year + 1, 1, 1, tzinfo=UTC)
            if u.month == 12
            else datetime(u.year, u.month + 1, 1, tzinfo=UTC)
        )
    elif granularity == "quarter":
        q_month = ((u.month - 1) // 3) * 3 + 1
        start = datetime(u.year, q_month, 1, tzinfo=UTC)
        end = (
            datetime(u.year + 1, 1, 1, tzinfo=UTC)
            if q_month == 10
            else datetime(u.year, q_month + 3, 1, tzinfo=UTC)
        )
    else:  # year
        start = datetime(u.year, 1, 1, tzinfo=UTC)
        end = datetime(u.year + 1, 1, 1, tzinfo=UTC)
    return start, end
