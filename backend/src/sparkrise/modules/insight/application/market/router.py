"""市场数据服务编排（IN-09 受理 / IN-10 读 / IN-11 能力；`31` §3/§4）。

## 分层

```
api/routes/market.py（HTTP 入口）
  → MarketQueryService（本文件）
      ├─ 权限/开关/白名单/kind 校验（capabilities.resolve_policy）
      ├─ 预算预占（MarketBudgetRepository）
      ├─ 幂等（MarketQueryRepository；同键异 hash 409 E0010）
      └─ 写 query + call(planned) + Outbox（同 UoW）
  → worker：handle_market_query（application/market/tasks.py）
      └─ 真实外呼闸开 → 供应商适配器 → 映射 → 写 evidence + query 状态 + call 收尾
```

## 为什么路由里绝不外呼

外部调用可能数秒到上百秒；web 事务里同步等外部响应会占死连接。受理只
提交意图，由 integration worker（现有 ``sr.task.v1.{env}.insight.sync.integration``
宿主，非队列任务名 ``sr.insight.market_query.integration``，13 队列不变）
执行。**GET 纯读**：不推进状态、不外呼、不改预算。

## 状态机（`62` §3.1）

``accepted → running → succeeded/partial/failed/unknown/expired``；
收到 ``notify=true`` → ``awaiting_confirmation``（暂停，等用户确认后沿原 session 继续）。
``unknown``/``timeout`` 保持预占、不自动释放、不重发。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    ForbiddenError,
    IdempotencyKeyReusedError,
    NotFoundError,
    PolicyNotConfiguredError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.outbox import OutboxRepository
from sparkrise.modules.insight.application.market import capabilities as caps_mod
from sparkrise.modules.insight.application.market import groups as groups_mod
from sparkrise.modules.insight.application.market import query_rules
from sparkrise.modules.insight.application.ports.market_data import (
    CAP_GET_CONTENT,
    CAP_GET_RANKING,
    CAP_RESOLVE_CONTENT,
    CAP_SEARCH_CONTENT,
    MarketQueryInput,
)
from sparkrise.modules.insight.contracts.market.content import MarketContent
from sparkrise.modules.insight.contracts.market.queries import (
    MarketCapabilitiesView,
    MarketCostSummary,
    MarketEstimatedCost,
    MarketEvidenceRef,
    MarketQueryAccepted,
    MarketQueryRequest,
    MarketQueryView,
    MarketQueryWarning,
    MarketSessionSummary,
)
from sparkrise.modules.insight.infrastructure.persistence.market_queries import (
    MarketBudgetRepository,
    MarketCallRepository,
    MarketEvidenceRepository,
    MarketQueryRepository,
)

#: 非队列任务名（宿主 insight.sync.integration；13 队列不变）
MARKET_TASK_NAME = "sr.insight.market_query.integration"

#: 订单/查询默认有效期
QUERY_EXPIRY_HOURS = 24
#: 证据许可有效期（默认 24h；真实许可合同未核前保守）
EVIDENCE_TTL_HOURS = 24
#: 试点对客户 0 点动作名（D3：先不向客户扣点）
MARKET_QUOTE_ACTION = "insight.market_query"

#: 翻页游标（不透明）：``{query_id}.{token}``；token = secrets.token_hex(8)（16 hex）
_CURSOR_RE = re.compile(r"^(mkt_[0-9a-f]{24})\.([0-9a-f]{16})$")
#: 游标失效统一文案（不区分原因、不泄露历史查询/游标是否存在）
_CURSOR_EXPIRED_MESSAGE = "翻页游标无效或已过期，请从第一页重新查询"
#: 游标绑定比较时排除的键（不进条件一致性比较）
_CURSOR_IGNORED_PARAM_KEYS = frozenset({"cursor_ref", "page", "cursor_binding"})

#: 榜单/热门样本警告（与 tasks / adapter 同一文案与 code）
_SAMPLE_BIAS_CODE = "MARKET_SAMPLE_BIAS"
_SAMPLE_BIAS_MARKER = "热门样本参考"
_SAMPLE_BIAS_MESSAGE = "热门样本参考（非行业全量），不可推断行业分位"

#: 适配器分类 → 31 §4 MarketEvidenceRef.status_class（无原文/无空结果成功）
_STATUS_CLASS = {
    "ok": "no_result_confirmed",
    "no_result_confirmed": "no_result_confirmed",
    "param_error": "param_error",
    "permission": "permission",
    "timeout": "timeout",
    "rate_limit": "rate_limit",
    "credits_exhausted": "credits_exhausted",
    "malformed": "malformed",
    "unknown": "provider_unknown_error",
}


def _status_class(classification: str | None) -> str:
    return _STATUS_CLASS.get(str(classification or "unknown"), "provider_unknown_error")


def _as_aware(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    return _now()

_KIND_TO_CAPABILITY = {
    "content_search": CAP_SEARCH_CONTENT,
    "content_detail": CAP_GET_CONTENT,
    "benchmark_cohort": CAP_GET_RANKING,
}


def _now() -> datetime:
    return datetime.now(UTC)


def _dec(value: str | None, default: str = "0") -> Decimal:
    try:
        return Decimal(value if value not in (None, "") else default)
    except InvalidOperation:
        return Decimal(default)


def _hash_payload(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _parse_dt(value: Any) -> datetime | None:
    """宽容解析时间戳（带时区 datetime / ISO 串）；无法解析 → None。"""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", "replace")
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return None


def _parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", "replace")
    if isinstance(value, str) and value.strip():
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    """JSON 列/文本容错解析成 dict；坏数据 → ``{}``（读接口绝不因此 500）。"""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _int_or(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        try:
            return int(value.strip())
        except ValueError:
            return default
    return default


def _none_if_empty(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if text != "" else None


def _cursor_expired() -> ConflictError:
    return ConflictError(
        message=_CURSOR_EXPIRED_MESSAGE,
        reason=ReasonCode.CURSOR_EXPIRED,
        http_status=409,
    )


def _cursor_comparable_params(params: dict[str, Any]) -> dict[str, Any]:
    """游标条件一致性比较用：排除游标/页码/绑定键，其余（关键词/类目/窗口/筛选/排序/粉丝档/用途/平台）参与。"""
    return {
        key: value
        for key, value in (params or {}).items()
        if key not in _CURSOR_IGNORED_PARAM_KEYS
    }


def _window_end_date(params: dict[str, Any], row: dict[str, Any]) -> date | None:
    """分组的窗口末日期：``params.window[1]`` → 失败回落到 ``as_of`` 日期 → 再失败 None（省略分组）。"""
    window = params.get("window")
    raw_end: Any = None
    if isinstance(window, (list, tuple)) and len(window) >= 2:
        raw_end = window[1]
    elif isinstance(window, dict):
        raw_end = window.get("end")
    parsed = _parse_date(raw_end)
    if parsed is not None:
        return parsed
    return _parse_date(row.get("as_of"))


class MarketDataService:
    """市场查询应用服务（路由与 worker 共用；无状态，per-call 传 session）。"""

    def __init__(self, policy: caps_mod.MarketPolicy) -> None:
        self._policy = policy
        self._queries = MarketQueryRepository()
        self._calls = MarketCallRepository()
        self._evidence = MarketEvidenceRepository()
        self._budget = MarketBudgetRepository()

    # ------------------------------------------------------------------
    # IN-11 能力（纯读）
    # ------------------------------------------------------------------

    def capabilities_view(
        self, *, tenant_id: str, purpose: str, capabilities: frozenset[str]
    ) -> MarketCapabilitiesView:
        return caps_mod.MarketCapabilitiesService(self._policy).view(
            tenant_id=tenant_id, purpose=purpose, capabilities=capabilities
        )

    # ------------------------------------------------------------------
    # IN-09 受理（写：只提交意图，不外呼）
    # ------------------------------------------------------------------

    def _resolve_spec(self, body: MarketQueryRequest) -> tuple[str, str, dict[str, Any]]:
        """把请求规则化为 (capability, kind, 规范参数)。

        有界校验全部复用 C0 纯函数 `query_rules`：未知筛选键/榜单带筛选或排序
        → 422 ``MARKET_CAPABILITY_UNSUPPORTED``；非法值域/粉丝档 → 422
        ``VALIDATION_FAILED``（统一 E0001 信封，不把参数静默吞掉）。
        """
        kind = body.kind
        try:
            capability = query_rules.effective_capability(kind, body.keyword, body.category_id)
            if kind == "content_detail" and not body.content_id:
                raise query_rules.MarketQueryRuleError(
                    "content_detail 需要 content_id", query_rules.REASON_VALIDATION_FAILED
                )
            filters = query_rules.normalize_filters(capability, kind, body.filters)
            sort = query_rules.validate_sort(capability, body.sort)
            follower_band = query_rules.validate_follower_band(kind, body.follower_band)
        except query_rules.MarketQueryRuleError as exc:
            reason = (
                ReasonCode.MARKET_CAPABILITY_UNSUPPORTED
                if exc.reason == query_rules.REASON_CAPABILITY_UNSUPPORTED
                else ReasonCode.VALIDATION_FAILED
            )
            raise ValidationError(message=exc.message, reason=reason, http_status=422) from None
        # 窗口校验（YYYY-MM-DD；缺省近 7 天）
        window = self._normalize_window(body.window)
        params: dict[str, Any] = {
            "kind": kind,
            "keyword": body.keyword,
            "category_id": body.category_id,
            "content_id": body.content_id,
            "sort": sort,
            "filters": filters,
            "window": window,
            "follower_band": follower_band,
            "cursor_ref": body.cursor_ref,
            "page": 1,
        }
        return capability, kind, params

    async def _resolve_cursor(
        self,
        session: Any,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str | None,
        business_node_id: str | None,
        actor_account_id: str,
        provider: str,
        body: MarketQueryRequest,
        params: dict[str, Any],
    ) -> tuple[str, int]:
        """解析并校验翻页游标；成功则把 page/cursor_binding 写进 ``params``（进幂等 hash）。

        任何不合法（语法/归属不同/条件变更/供应商变化/token 不符/过期/前序非
        succeeded|partial）统一 409 ``CURSOR_EXPIRED``——不区分原因，不泄露
        历史查询或游标是否存在；失败发生在写库/预占之前，不建 query 行。
        """
        raw = (body.cursor_ref or "").strip()
        match = _CURSOR_RE.fullmatch(raw)
        if match is None:
            raise _cursor_expired()
        prev_query_id, token = match.group(1), match.group(2)
        prev = await self._queries.get(session, tenant_id=tenant_id, query_id=prev_query_id)
        if prev is None:
            raise _cursor_expired()
        # 游标绑定 scope/身份/用途/平台/供应商：任一不同即作废（不跨人/跨范围复用）
        if str(prev.get("actor_account_id") or "") != str(actor_account_id):
            raise _cursor_expired()
        if str(prev.get("workspace_id") or "") != str(workspace_id):
            raise _cursor_expired()
        if _none_if_empty(prev.get("library_id")) != _none_if_empty(library_id):
            raise _cursor_expired()
        if _none_if_empty(prev.get("business_node_id")) != _none_if_empty(business_node_id):
            raise _cursor_expired()
        if str(prev.get("purpose") or "") != body.purpose:
            raise _cursor_expired()
        if str(prev.get("platform") or "") != body.platform:
            raise _cursor_expired()
        if str(prev.get("provider") or "") != provider:
            raise _cursor_expired()
        if str(prev.get("status") or "") not in ("succeeded", "partial"):
            raise _cursor_expired()
        # 条件一致性：去掉游标/页码/绑定后，规范 JSON 逐字相等（换条件复用 → 409）
        prev_params = _parse_json_dict(prev.get("params_snapshot"))
        if _hash_payload(_cursor_comparable_params(prev_params)) != _hash_payload(
            _cursor_comparable_params(params)
        ):
            raise _cursor_expired()
        # 游标本体：token 一致、存在下一页（>=2）、未过期
        ref = _parse_json_dict(prev.get("cursor_ref"))
        if str(ref.get("token") or "") != token:
            raise _cursor_expired()
        next_page = _int_or(ref.get("next_page"), 0)
        if next_page < 2:
            raise _cursor_expired()
        now = _now()
        ref_expires = _parse_dt(ref.get("expires_at"))
        if ref_expires is None or now > ref_expires:
            raise _cursor_expired()
        row_expires = _parse_dt(prev.get("expires_at"))
        if row_expires is not None and now > row_expires:
            raise _cursor_expired()
        # 写入页码与绑定（进 params → 进幂等 hash：换页是新意图，需新幂等键）
        params["page"] = next_page
        params["cursor_binding"] = {"from_query": prev_query_id}
        return prev_query_id, next_page

    @staticmethod
    def _normalize_window(window: dict[str, str] | None) -> tuple[str, str]:
        if not window:
            end = (date.today() - timedelta(days=1)).isoformat()
            start = (date.today() - timedelta(days=7)).isoformat()
            return start, end
        start = str(window.get("start") or "").strip()
        end = str(window.get("end") or "").strip()
        try:
            date.fromisoformat(start)
            date.fromisoformat(end)
        except ValueError:
            raise ValidationError(
                message="window.start/window.end 必须是 YYYY-MM-DD",
                reason=ReasonCode.VALIDATION_FAILED,
            ) from None
        if end < start:
            raise ValidationError(
                message="window.end 不能早于 window.start",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        return start, end

    async def _resume_awaiting_query(
        self,
        session: Any,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str | None,
        business_node_id: str | None,
        row: dict[str, Any],
    ) -> dict[str, Any]:
        """确认后恢复原暂停查询：``awaiting_confirmation → accepted``。

        真实外呼闸开启时补写一条 ``MarketQueryRequested`` outbox，让 worker
        沿原 query 行继续（同 key 重放不再停留在旧暂停行）；闸关闭时只改
        状态、不派发外呼（与受理路径一致）。
        """
        query_id = str(row["query_id"])
        updated = await self._queries.update_status(
            session,
            tenant_id=tenant_id,
            query_id=query_id,
            expected_revision=int(row["revision"]),
            fields={"status": "accepted"},
        )
        if self._policy.real_calls_enabled:
            # outbox 唯一键含 aggregate_revision：恢复后 revision 已递增，
            # 用新 revision 才能写入新的待发事件（否则被幂等去重，worker 不会被唤醒）。
            revision = int((updated or row).get("revision") or 1)
            await OutboxRepository("insight").append(
                session,
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                library_id=library_id,
                business_node_id=business_node_id,
                aggregate_type="market_query",
                aggregate_id=query_id,
                aggregate_revision=revision,
                event_type="MarketQueryRequested",
                destination=MARKET_TASK_NAME,
                payload={
                    "query_id": query_id,
                    "platform": str(row.get("platform") or ""),
                    "capability": str(row.get("capability") or ""),
                    "purpose": str(row.get("purpose") or ""),
                },
            )
        if updated is not None:
            return updated
        refreshed = await self._queries.get(
            session, tenant_id=tenant_id, query_id=query_id
        )
        return refreshed or row

    async def _close_awaiting_queries(
        self, session: Any, *, tenant_id: str, rows: list[dict[str, Any]]
    ) -> None:
        """关闭已被确认延续/替代的暂停查询（``expired``），避免闸永久拦住后续查询。"""
        for row in rows:
            try:
                await self._queries.update_status(
                    session,
                    tenant_id=tenant_id,
                    query_id=str(row["query_id"]),
                    expected_revision=int(row["revision"]),
                    fields={"status": "expired"},
                )
            except ConflictError:
                # 并发下状态已变化（已被确认/核销）：不阻断本次受理
                continue

    async def accept(
        self,
        session: Any,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str | None,
        business_node_id: str | None,
        actor_account_id: str,
        capabilities: frozenset[str],
        body: MarketQueryRequest,
        idempotency_key: str,
    ) -> MarketQueryAccepted:
        # 1) 开关/白名单/角色能力（先于任何写/查询）
        disabled = caps_mod.resolve_policy(
            self._policy, tenant_id=tenant_id, purpose=body.purpose, capabilities=capabilities
        )
        if disabled is not None:
            if disabled == "capability_missing":
                raise ForbiddenError(
                    message="需要 data_view_export 与 plan_manage 能力",
                    reason=ReasonCode.AUTH_SCOPE_MISSING,
                )
            if disabled == "market_disabled":
                raise PolicyNotConfiguredError(
                    message="市场数据功能未开通（总开关/供应商开关未启用）",
                    reason=ReasonCode.MARKET_DISABLED,
                )
            raise ForbiddenError(
                message="当前租户或用途不在市场数据试点白名单内",
                reason=ReasonCode.MARKET_NOT_AUTHORIZED,
            )
        # 2) 确认闸（付费供应商调用需显式确认）
        if body.confirmed is not True:
            raise ValidationError(
                message="市场查询需要显式确认（confirmed=true）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        # 2.1 会话提醒暂停：必须显式 session_acknowledge=true 才能继续
        #     （否则 409 MARKET_SESSION_CONFIRMATION_REQUIRED；不放行自动续发）。
        #     闸是 (tenant, actor) 级：不能只查当前 Idempotency-Key（换新键即可绕过）。
        paused_rows = await self._queries.list_awaiting_confirmation(
            session, tenant_id=tenant_id, actor_account_id=actor_account_id
        )
        if paused_rows and not body.session_acknowledge:
            raise ConflictError(
                message="上次会话已触发提醒，需确认后继续（session_acknowledge=true）",
                reason=ReasonCode.MARKET_SESSION_CONFIRMATION_REQUIRED,
            )
        # 3) 请求规则化 + 规范化摘要（幂等异 hash 判定）
        try:
            capability, kind, params = self._resolve_spec(body)
        except caps_mod.MarketRoutingError as exc:  # pragma: no cover
            raise ValidationError(message=str(exc), reason=ReasonCode.VALIDATION_FAILED) from exc
        try:
            provider = caps_mod.route_provider(platform=body.platform, capability=capability, purpose=body.purpose)
        except caps_mod.MarketRoutingError as exc:
            raise ValidationError(
                message=f"该平台/用途不支持此操作：{exc}",
                reason=ReasonCode.MARKET_CAPABILITY_UNSUPPORTED,
            ) from exc
        # 3.1) 翻页游标：绑定 scope/条件/供应商/有效期；失败统一 409 CURSOR_EXPIRED。
        #      必须在算幂等 hash 之前写入 page/cursor_binding（换页 → 新 hash）。
        if body.cursor_ref:
            await self._resolve_cursor(
                session,
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                library_id=library_id,
                business_node_id=business_node_id,
                actor_account_id=actor_account_id,
                provider=provider,
                body=body,
                params=params,
            )
        idem_hash = _hash_payload(
            {
                "actor_account_id": actor_account_id,
                "purpose": body.purpose,
                "platform": body.platform,
                "capability": capability,
                "params": params,
                "filters": params["filters"],
            }
        )
        # 4) 幂等：同键同 hash 回原回执；异 hash 409 E0010
        existing = await self._queries.get_by_idempotency(
            session, tenant_id=tenant_id, actor_account_id=actor_account_id, idempotency_key=idempotency_key
        )
        if existing is not None:
            stored = existing.get("request_hash")
            stored_hex = stored.hex() if isinstance(stored, (bytes, bytearray)) else str(stored or "")
            if stored_hex != idem_hash:
                raise IdempotencyKeyReusedError(
                    message="幂等键已用于不同的市场查询请求",
                    reason=ReasonCode.IDEMPOTENCY_KEY_HASH_MISMATCH,
                )
            # 同键 + session_acknowledge=true 重放暂停查询：确认后恢复原查询
            # （置回 accepted 并按真实闸决定是否重新入队），而不是原样返回暂停行。
            if body.session_acknowledge and str(existing.get("status") or "") == "awaiting_confirmation":
                resumed = await self._resume_awaiting_query(
                    session,
                    tenant_id=tenant_id,
                    workspace_id=workspace_id,
                    library_id=library_id,
                    business_node_id=business_node_id,
                    row=existing,
                )
                await self._close_awaiting_queries(
                    session,
                    tenant_id=tenant_id,
                    rows=[
                        r for r in paused_rows
                        if str(r.get("query_id") or "") != str(existing["query_id"])
                    ],
                )
                return MarketQueryAccepted(
                    query_id=str(resumed["query_id"]),
                    status="accepted",
                    status_url=f"/api/v1/insight/market-queries/{resumed['query_id']}",
                    expires_at=resumed.get("expires_at"),
                )
            return MarketQueryAccepted(
                query_id=str(existing["query_id"]),
                status=str(existing["status"]),  # type: ignore[arg-type]
                status_url=f"/api/v1/insight/market-queries/{existing['query_id']}",
                expires_at=existing.get("expires_at"),
            )
        # 5) 硬预算：任一限额未配置(<=0)即 503 硬拒绝（默认 fail-closed）；
        #    预占额 = min(quote.max_credits, total, daily, query_max)
        limit = caps_mod.budget_limit(self._policy)
        if limit is None:
            raise PolicyNotConfiguredError(
                message="市场查询硬预算未配置（试点总额/日额/单次上限须均大于 0）",
                reason=ReasonCode.MARKET_BUDGET_EXHAUSTED,
            )
        total_limit = _dec(self._policy.total_credits, "0")
        daily_limit = _dec(self._policy.tenant_daily_credits, "0")
        query_max = _dec(self._policy.query_max_credits, "0")
        today = _now().date()
        budget = await self._budget.get_or_create(
            session, tenant_id=tenant_id, purpose=body.purpose, window_date=today, limit_credits=limit
        )
        quote_max = _dec(str(body.quote.get("max_credits") or ""), "0")
        amounts = [quote_max] if quote_max > 0 else []
        amounts += [query_max, daily_limit, total_limit]
        reserve_amount = min(amounts)
        ok = await self._budget.reserve(
            session, tenant_id=tenant_id, budget_id=str(budget["budget_id"]), amount=reserve_amount
        )
        if not ok:
            raise ConflictError(
                message="市场查询预算已用尽（试点硬预算），已拒绝新查询",
                reason=ReasonCode.MARKET_BUDGET_EXHAUSTED,
            )
        # 6) 同 UoW 写 query + call(planned) + Outbox
        expires_at = _now() + timedelta(hours=QUERY_EXPIRY_HOURS)
        row = await self._queries.create(
            session,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            library_id=library_id,
            business_node_id=business_node_id,
            actor_account_id=actor_account_id,
            idempotency_key=idempotency_key,
            purpose=body.purpose,
            platform=body.platform,
            provider=provider,
            capability=capability,
            kind=kind,
            params_snapshot=params,
            idem_hash=idem_hash,
            expires_at=expires_at,
            budget_ref=str(budget["budget_id"]),
            quote_ref=body.quote,
        )
        await self._calls.create(
            session,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            library_id=library_id,
            business_node_id=business_node_id,
            query_id=str(row["query_id"]),
            attempt=1,
            endpoint=capability,
            request_digest=idem_hash,
            classification="unknown",
            cost_status="frozen" if reserve_amount > 0 else "estimated",
            reconcile_state="planned",
        )
        # 7) Outbox 事件：destination 必须是已注册的 Celery 任务名
        if self._policy.real_calls_enabled:
            await OutboxRepository("insight").append(
                session,
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                library_id=library_id,
                business_node_id=business_node_id,
                aggregate_type="market_query",
                aggregate_id=str(row["query_id"]),
                aggregate_revision=1,
                event_type="MarketQueryRequested",
                destination=MARKET_TASK_NAME,
                payload={
                    "query_id": str(row["query_id"]),
                    "platform": body.platform,
                    "capability": capability,
                    "purpose": body.purpose,
                },
            )
        elif self._policy.chanmama_enabled and not self._policy.real_calls_enabled:
            # 真实外呼闸关闭：受理后**不派发外呼**，由查询保持 accepted 并由
            # 读取侧显示"外呼未启用"。不写 Outbox（避免任务在无闸时被领取）。
            pass
        # 带 session_acknowledge=true 的新查询已获确认：把旧的暂停行关闭，
        # 否则旧行会永久留在 awaiting_confirmation 继续拦后续未确认查询。
        if body.session_acknowledge and paused_rows:
            await self._close_awaiting_queries(
                session, tenant_id=tenant_id, rows=paused_rows
            )
        return MarketQueryAccepted(
            query_id=str(row["query_id"]),
            status="accepted",
            status_url=f"/api/v1/insight/market-queries/{row['query_id']}",
            estimated_cost=MarketEstimatedCost(
                min_credits="0", max_credits=str(reserve_amount), unit="provider_credits", bill_to="platform"
            ),
            expires_at=expires_at,
        )

    # ------------------------------------------------------------------
    # IN-10 读（纯读投影；不外呼/不推进）
    # ------------------------------------------------------------------

    async def get_view(
        self,
        session: Any,
        *,
        tenant_id: str,
        query_id: str,
        actor_account_id: str | None = None,
        workspace_id: str | None = None,
    ) -> MarketQueryView:
        row = await self._queries.get(session, tenant_id=tenant_id, query_id=query_id)
        if row is None:
            raise NotFoundError(message="市场查询不存在" )
        # 私有来源/查询必须本人（26 REL-438）：同租户他人不可读
        if actor_account_id is not None and str(row.get("actor_account_id") or "") != str(actor_account_id):
            raise NotFoundError(message="市场查询不存在" )
        if workspace_id is not None and str(row.get("workspace_id") or "") != str(workspace_id):
            raise NotFoundError(message="市场查询不存在" )
        params = _parse_json_dict(row.get("params_snapshot"))
        items = await self._content_for_query(session, tenant_id=tenant_id, query_id=query_id)
        calls = await self._calls.list_for_query(session, tenant_id=tenant_id, query_id=query_id)
        evidences = await self._evidence.list_for_query(session, tenant_id=tenant_id, query_id=query_id)
        status = str(row.get("status") or "accepted")
        warnings: list[MarketQueryWarning] = []
        raw_warnings = row.get("result_warnings")
        if isinstance(raw_warnings, str):
            try:
                raw_warnings = json.loads(raw_warnings)
            except ValueError:
                raw_warnings = []
        for w in raw_warnings or []:
            if isinstance(w, dict) and w.get("code") and w.get("message"):
                warnings.append(MarketQueryWarning(code=w["code"], message=str(w["message"])))
        session_summary = row.get("session_summary")
        if isinstance(session_summary, str):
            try:
                session_summary = json.loads(session_summary)
            except ValueError:
                session_summary = None
        cost_summary = row.get("cost_summary")
        if isinstance(cost_summary, str):
            try:
                cost_summary = json.loads(cost_summary)
            except ValueError:
                cost_summary = None

        now = _now()
        last_call = calls[-1] if calls else None
        call_status_class = _status_class(last_call.get("classification") if last_call else None)
        evidence_refs: list[MarketEvidenceRef] = []
        expired_any = False
        for ev in evidences:
            exp = ev.get("expires_at")
            if exp is not None and _as_aware(exp) < now:
                expired_any = True
                continue  # 过期证据隐藏（许可到期不可读）
            evidence_refs.append(
                MarketEvidenceRef(
                    evidence_id=str(ev["evidence_id"]),
                    query_ref=str(ev["query_id"]),
                    call_ref=str(ev.get("call_id")) if ev.get("call_id") else None,
                    provider=str(ev["provider"]),
                    capability=str(row.get("capability") or ""),
                    status_class=call_status_class,
                    observed_at=ev.get("observed_at"),
                    caliber_version=ev.get("caliber_version"),
                    license_version=ev.get("license_version"),
                    expires_at=exp,
                    request_hash=_hash_payload({"query_id": str(ev["query_id"]), "content_id": ev["content_id"]}),
                )
            )
        if expired_any:
            warnings.append(MarketQueryWarning(code="MARKET_EVIDENCE_EXPIRED", message="部分证据已过许可期，已隐藏"))
        capability = str(row.get("capability") or "")
        ref = _parse_json_dict(row.get("cursor_ref"))
        # 榜单能力或任一条目 limitations 含"热门样本参考" → 偏样本必标（不拼全局排名/分位）
        sample_bias = capability == CAP_GET_RANKING or any(
            _SAMPLE_BIAS_MARKER in str(limitation or "")
            for item in items
            for limitation in (item.limitations or [])
        )
        if sample_bias and not any(w.code == _SAMPLE_BIAS_CODE for w in warnings):
            warnings.append(MarketQueryWarning(code=_SAMPLE_BIAS_CODE, message=_SAMPLE_BIAS_MESSAGE))
        next_cursor: str | None = None
        if status in ("succeeded", "partial"):
            token = str(ref.get("token") or "")
            ref_expires = _parse_dt(ref.get("expires_at"))
            row_expires = _parse_dt(row.get("expires_at"))
            if (
                token
                and ref_expires is not None
                and ref_expires > now
                and row_expires is not None
                and row_expires > now
            ):
                # 对用户不透明的游标：query_id.token（不暴露供应商原始页码）
                next_cursor = f"{row['query_id']}.{token}"
        coverage: dict[str, Any] = {
            "items": len(items),
            "calls": len(calls),
            "page": _int_or(ref.get("page"), 1),
            "duplicates_dropped": _int_or(ref.get("duplicates_dropped"), 0),
            "provider_order": params.get("sort") or "provider_default",
            "total_known": False,
            "sample_bias": sample_bias,
        }
        # 低粉高互动分组：只进 coverage；任何异常只省略该键，读接口绝不 500
        window_end = _window_end_date(params, row)
        if window_end is not None:
            try:
                summary = groups_mod.summarize_groups(items, window_end=window_end)
                coverage["groups"] = summary["groups"]
                coverage["groups_excluded"] = summary["excluded"]
            except Exception:  # noqa: BLE001 - 分组是附加投影，不阻断读接口
                coverage.pop("groups", None)
                coverage.pop("groups_excluded", None)
        return MarketQueryView(
            query_id=str(row["query_id"]),
            platform=str(row["platform"]),
            provider=str(row["provider"]),
            capability=capability,
            status=status,  # type: ignore[arg-type]
            items=items,
            next_cursor=next_cursor,
            as_of=row.get("as_of"),
            coverage=coverage,
            warnings=warnings,
            session=MarketSessionSummary(**session_summary) if isinstance(session_summary, dict) else None,
            cost=MarketCostSummary(**cost_summary) if isinstance(cost_summary, dict) else MarketCostSummary(),
            evidence_refs=evidence_refs,
            expires_at=row.get("expires_at"),
            revision=int(row["revision"]),
        )

    async def _content_for_query(self, session: Any, *, tenant_id: str, query_id: str) -> list[MarketContent]:
        """从证据/结果投影读出内容列表（由 worker 写 ``result_items`` 到 query 或 evidence）。"""
        row = await self._queries.get(session, tenant_id=tenant_id, query_id=query_id)
        if row is None:
            return []
        raw_items = row.get("result_items")
        if isinstance(raw_items, str):
            try:
                raw_items = json.loads(raw_items)
            except ValueError:
                raw_items = []
        out: list[MarketContent] = []
        for item in raw_items or []:
            try:
                out.append(MarketContent.model_validate(item))
            except Exception:  # noqa: BLE001 - 损坏投影跳过
                continue
        return out


#: 报价确认（D3：试点 0 点；不向客户扣点，只校验形状）
def validate_market_quote(quote: Any) -> None:
    """校验 ``quote`` 是最小合法形状（本域试点 0 点动作；D3 不向客户扣点）。

    兼容两种形状：
    - AC-12 真报价 ``QuoteView``：``pricing_policy_id/quoted_points/cost_points``；
    - 试点期最小形状 ``{"cost_points": 0, "quote_id": ..., "action": "insight.market_query"}``。

    任何非 0 点定价一律拒绝（试点 0 点策略，不猜价、不套视频价）。
    """
    if not isinstance(quote, dict):
        raise ValidationError(message="quote 必须是对象", reason=ReasonCode.VALIDATION_FAILED)
    points = quote.get("quoted_points", quote.get("cost_points"))
    if points not in (0, "0", 0.0, Decimal(0)) or isinstance(points, bool):
        raise ValidationError(
            message="试点期市场查询只允许 0 点报价（不向客户扣点）",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if "quote_id" not in quote and "pricing_policy_id" not in quote:
        raise ValidationError(message="quote 缺少 quote_id/pricing_policy_id", reason=ReasonCode.VALIDATION_FAILED)


__all__ = [
    "EVIDENCE_TTL_HOURS",
    "MARKET_QUOTE_ACTION",
    "MARKET_TASK_NAME",
    "MarketDataService",
    "QUERY_EXPIRY_HOURS",
    "validate_market_quote",
]
