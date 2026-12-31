"""市场查询 worker 任务（``sr.insight.market_query.integration``；宿主现有
``insight.sync.integration`` 队列，13 队列不变）。

## 为什么任务不能自己"发新调用"

- 真实外呼闸（``market_chanmama_real_calls_enabled``）默认关闭；关闭时任务
  直接防御性拒绝（**不**发任何供应商请求），查询保持 ``accepted`` 等人工/
  闸开后处理。
- 幂等：同一 query 的 call 记录 ``(query_id, attempt)`` 唯一；投递重复时先看
  最新 call 是否已终结，终态不重跑。
- 未知/超时：不重试、不释放预占、不写空缓存——状态 ``unknown``，等核对。
- 完成后写：evidence（有期限）+ query 结果/状态 + call 收尾（同 UoW）。

## 不建 workflow_run

市场查询是"资源型受理"（31 §4），进度只走 IN-10；不套 RunAccepted/SSE。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    NotFoundError,
    PolicyNotConfiguredError,
    ReasonCode,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.insight.application.market import capabilities as caps_mod
from sparkrise.modules.insight.application.market.router import (
    EVIDENCE_TTL_HOURS,
    MARKET_TASK_NAME,
    QUERY_EXPIRY_HOURS,
)
from sparkrise.modules.insight.application.ports.market_data import (
    MarketQueryInput,
)

from sparkrise.modules.insight.infrastructure.adapters.market.providers.chanmama import (
    mapper as chanmama_mapper,
)
from sparkrise.modules.insight.infrastructure.adapters.market.providers.chanmama.client import (
    ProviderTransportError,
    RealCallsDisabledError,
)
from sparkrise.modules.insight.infrastructure.adapters.market.providers.chanmama.error_classifier import (
    DEFINITE_FAILURE_OUTCOMES,
)
from sparkrise.modules.insight.infrastructure.persistence.market_queries import (
    MarketBudgetRepository,
    MarketCallRepository,
    MarketEvidenceRepository,
    MarketQueryRepository,
)

log = get_logger("insight.market.tasks")

#: 与 router.MARKET_TASK_NAME 一致（Outbox destination）
TASK_NAME = MARKET_TASK_NAME

#: 警告码（31 §4 WarningCode 注册枚举）
_WARN_UNKNOWN = "MARKET_PROVIDER_UNKNOWN"
_WARN_REMINDER = "MARKET_SESSION_CONFIRMATION_REQUIRED"
_WARN_SAMPLE = "MARKET_SAMPLE_BIAS"
_WARN_BUDGET = "MARKET_BUDGET_FROZEN"
#: 榜单/检索样本偏差标记与统一文案（与 router / adapter 同源）
_SAMPLE_BIAS_MARKER = "热门样本参考"
_SAMPLE_BIAS_MESSAGE = "热门样本参考（非行业全量），不可推断行业分位"


class MarketTaskPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query_id: str = Field(min_length=1, max_length=150)


class _Semantics:
    """适配器返回的附加语义标记（``_classification`` 等，非公开 DTO 字段）。"""

    @staticmethod
    def classification(result: Any) -> str:
        return str(getattr(result, "classification", "") or "")


def _now() -> datetime:
    return datetime.now(UTC)


def _policy_from_settings() -> caps_mod.MarketPolicy:
    """生产 worker 无 ``ctx.market_policy`` 注入时的真实政策来源。

    测试/离线契约注入 ``ctx.market_policy`` 时不走这里；生产由 ``get_settings()``
    （worker bootstrap 已缓存的同一 Settings）取三开关/试点/预算。
    """
    from sparkrise.common.config.settings import get_settings

    return caps_mod.MarketPolicy.from_settings(get_settings())


def _sha256(data: str) -> str:
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _row_params(row: dict[str, Any]) -> dict[str, Any]:
    params = row.get("params_snapshot")
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except ValueError:
            params = {}
    return params if isinstance(params, dict) else {}


def _page_of(params: dict[str, Any]) -> int:
    """页码：游标解析已写入 ``params["page"]``（缺省/非法 → 1）。"""
    try:
        page = int(params.get("page") or 1)
    except (TypeError, ValueError):
        return 1
    return page if page >= 1 else 1


def _to_input(row: dict[str, Any]) -> MarketQueryInput:
    params = _row_params(row)
    window = params.get("window") or ("", "")
    start, end = (window if isinstance(window, (list, tuple)) else (window.get("start", ""), window.get("end", "")))
    raw_filters = params.get("filters")
    filters: dict[str, str] = {}
    if isinstance(raw_filters, dict):
        filters = {str(k): str(v) for k, v in raw_filters.items() if isinstance(v, str) and v}
    return MarketQueryInput(
        platform=str(row.get("platform") or "douyin"),
        capability=str(row.get("capability") or ""),
        kind=str(row.get("kind") or ""),
        keyword=params.get("keyword"),
        category_id=params.get("category_id"),
        content_id=params.get("content_id"),
        window_start=start,
        window_end=end,
        sort=params.get("sort"),
        filters=filters,
        page=_page_of(params),
        follower_band=params.get("follower_band"),
    )


async def _seen_in_chain(
    session: Any, *, tenant_id: str, from_query: str | None, max_hops: int = 10
) -> set[str]:
    """沿 ``cursor_binding.from_query`` 逐跳回读历史页 ``result_items`` 的 content_id（防环/限跳）。"""
    queries = MarketQueryRepository()
    seen: set[str] = set()
    visited: set[str] = set()
    current = str(from_query or "").strip()
    hops = 0
    while current and current not in visited and hops < max_hops:
        visited.add(current)
        hops += 1
        prev = await queries.get(session, tenant_id=tenant_id, query_id=current)
        if prev is None:
            break
        raw_items = prev.get("result_items")
        if isinstance(raw_items, (bytes, bytearray)):
            raw_items = raw_items.decode("utf-8", "replace")
        if isinstance(raw_items, str):
            try:
                raw_items = json.loads(raw_items)
            except ValueError:
                raw_items = []
        for entry in raw_items or []:
            if isinstance(entry, dict):
                content_id = str(entry.get("content_id") or "")
                if content_id:
                    seen.add(content_id)
        binding = _row_params(prev).get("cursor_binding")
        current = str(binding.get("from_query") or "") if isinstance(binding, dict) else ""
    return seen


def _parse_next_page(value: Any) -> int | None:
    """适配器给出的下一页页码（如 ``"2"``）；空/非数字/≤0 一律视为无下一页（不报错）。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        number = int(text)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


async def handle_market_query(
    session: Any,
    envelope: Any,
    ctx: Any = None,
) -> dict[str, Any]:
    """执行一次市场查询（仅当真实外呼闸开启时才会被派发到）。

    ``envelope.payload`` 必须含 ``query_id``；``ctx`` 可注入 ``policy`` 与
    ``adapter``（测试/离线契约）；缺省从 Settings 构造（真实闸关闭 → 拒绝）。
    """
    payload = MarketTaskPayload.model_validate(envelope.payload or {})
    query_id = payload.query_id
    tenant_id = str(getattr(getattr(envelope, "scope", None), "tenant_id", "") or "")
    if not tenant_id:
        raise NotFoundError(message="市场查询任务缺少租户范围", reason=ReasonCode.VALIDATION_FAILED)

    policy: caps_mod.MarketPolicy = getattr(ctx, "market_policy", None) or _policy_from_settings()
    if not policy.real_calls_enabled:
        # 真实外呼闸关闭：不发任何供应商请求（防御性拒绝，不写状态）
        raise PolicyNotConfiguredError(
            message="市场数据真实外呼未启用（MV：真实调用闸关闭）",
            reason=ReasonCode.POLICY_MISSING,
        )

    queries = MarketQueryRepository()
    calls = MarketCallRepository()
    evidence = MarketEvidenceRepository()
    budget = MarketBudgetRepository()

    row = await queries.get(session, tenant_id=tenant_id, query_id=query_id)
    if row is None:
        raise NotFoundError(message="市场查询不存在" )
    status = str(row.get("status") or "")
    if status in ("succeeded", "partial", "failed", "expired", "unknown"):
        # unknown/timeout 是终态：只待人工核对，重投不重发（62 §0.2）
        return {"query_id": query_id, "status": status, "unchanged": True}
    if status == "awaiting_confirmation":
        # 提醒暂停：必须等用户确认（session_acknowledge）后由新命令推进，不自动续发
        return {"query_id": query_id, "status": status, "unchanged": True}
    if status == "running":
        # 另一持有者正在执行（或上次崩溃未收敛）：由 SQL 租约/control 恢复，
        # 重复投递不并发外呼（不重复付费）
        return {"query_id": query_id, "status": status, "unchanged": True}
    # CAS accepted → running（认领）：只有认领成功者才外呼
    claimed = await queries.update_status(
        session,
        tenant_id=tenant_id,
        query_id=query_id,
        expected_revision=int(row["revision"]),
        fields={"status": "running"},
    )
    if claimed is None:
        return {"query_id": query_id, "status": "running", "unchanged": True}
    row = claimed
    # 执行上限：max_execute_per_query（默认 1）；超过则不再新建 attempt
    existing_calls = await calls.list_for_query(session, tenant_id=tenant_id, query_id=query_id)
    if len(existing_calls) > policy.max_execute_per_query and policy.max_execute_per_query > 0:
        await queries.update_status(
            session, tenant_id=tenant_id, query_id=query_id, expected_revision=int(row["revision"]),
            fields={"status": "unknown"},
        )
        await session.commit()
        return {"query_id": query_id, "status": "unknown", "unchanged": True}
    await session.commit()

    if getattr(ctx, "market_adapter", None) is not None:
        adapter = ctx.market_adapter
    else:
        from sparkrise.common.external_ports import CAP_INSIGHT_MARKET, require_port

        # 生产真实路径：适配器由 provider_registry 按「三开关 + 凭据挂载」装配注册
        # （credential_port 读 Settings.cmm_api_key，仅 worker-integration 有值）。
        # 未注册即 PortNotConfiguredError（E0007/503），不伪造外呼。
        adapter = require_port(CAP_INSIGHT_MARKET, task_name=TASK_NAME)
    query_input = _to_input(row)
    # 跨页去重：翻页查询沿游标链回读历史页已见 content_id（只读本域 query 行）
    seen_ids: set[str] = set()
    cursor_binding = _row_params(row).get("cursor_binding")
    if isinstance(cursor_binding, dict) and cursor_binding.get("from_query"):
        seen_ids = await _seen_in_chain(
            session, tenant_id=tenant_id, from_query=str(cursor_binding["from_query"])
        )
    # 受理时已建 planned call（attempt=1）：复用它并把状态推进到 sent；
    # 仅当没有可用 planned call 时才新建一条（重复投递不重复建 call）。
    planned = [c for c in existing_calls if str(c.get("reconcile_state") or "") == "planned"]
    if planned:
        call_row = planned[0]
        attempt_no = int(call_row["attempt"])
        await calls.mark_sent(
            session,
            tenant_id=tenant_id,
            call_id=str(call_row["call_id"]),
            sent_at=_now(),
            request_digest=_sha256(
                json.dumps(query_input.__dict__, ensure_ascii=False, sort_keys=True, default=str)
            ),
        )
    else:
        attempt_no = await calls.next_attempt(session, tenant_id=tenant_id, query_id=query_id)
        call_row = await calls.create(
            session,
            tenant_id=tenant_id,
            workspace_id=str(row.get("workspace_id") or ""),
            library_id=row.get("library_id"),
            business_node_id=row.get("business_node_id"),
            query_id=query_id,
            attempt=attempt_no,
            endpoint=str(row.get("capability") or ""),
            request_digest=_sha256(
                json.dumps(query_input.__dict__, ensure_ascii=False, sort_keys=True, default=str)
            ),
            classification="unknown",
            sent_at=_now(),
            cost_status="frozen" if row.get("budget_ref") else "estimated",
            reconcile_state="sent",
        )
    await session.commit()

    # ---- 调用适配器（异常均按未知/确定失败收敛，不重发）----
    classification: str
    result: Any = None
    try:
        if query_input.capability == "get_content":
            result = await adapter.get_content(query_input)
        elif query_input.capability == "get_ranking":
            result = await adapter.get_ranking(query_input)
        else:
            result = await adapter.search_content(query_input)
        classification = _Semantics.classification(result) or "ok"
    except RealCallsDisabledError:
        classification = "unknown"
    except ProviderTransportError as exc:
        classification = "timeout" if exc.timed_out else "unknown"
    except Exception as exc:  # noqa: BLE001 - 外部适配器失败一律归 unknown/停发
        log.warning(
            "市场查询外呼异常（未知）",
            extra=log_extra(event_name="market.query.call_error", error_type=type(exc).__name__),
        )
        classification = "unknown"

    call_id = str(call_row["call_id"])
    budget_id = row.get("budget_ref")
    reserve_amount = _budget_amount(row, policy)
    session_summary = None
    warnings: list[dict[str, str]] = []
    items: list[Any] = []
    cost_status = "unknown"
    cost_summary_out: dict[str, Any] = {"estimated_credits": None, "settled_credits": None, "cost_status": "unknown"}
    cursor_ref: str | None = None
    as_of: datetime | None = None

    if classification == "ok" and result is not None:
        # 1) 页内按 content_id 去重（保序，后出现丢弃），再剔除游标链已见项
        page_seen: set[str] = set()
        retained: list[Any] = []
        dropped = 0
        for content in list(result.items):
            content_id = str(getattr(content, "content_id", "") or "")
            if not content_id or content_id in page_seen or content_id in seen_ids:
                dropped += 1
                continue
            page_seen.add(content_id)
            retained.append(content)
        items = retained
        session_summary = result.session
        warnings = _warnings_from(result, items, str(row.get("capability") or ""))
        cost_status = "estimated"
        await calls.finish(
            session,
            tenant_id=tenant_id,
            call_id=call_id,
            classification="ok",
            response_sha256=None,
            cost_credits=Decimal(result.cost_credits) if result.cost_credits else None,
            cost_status="estimated",
            reconcile_state="done",
        )
        # 证据落库（有期限；按 scope+平台+供应商+内容+窗口+观测时间去重）
        observed_at = _now()
        window = _window_dates(row)
        license_version = "pilot-0-points"
        expires_at = observed_at + timedelta(hours=EVIDENCE_TTL_HOURS)
        for content in items:
            metrics_dict = content.metrics.model_dump(mode="json") if content.metrics else {}
            existing = await evidence.find_existing(
                session,
                tenant_id=tenant_id,
                platform=content.platform,
                provider=content.provider,
                content_id=content.content_id,
                window_start=window[0],
                window_end=window[1],
                caliber_version=chanmama_mapper.CALIBER_VERSION,
                observed_at=observed_at,
            )
            if existing is not None:
                continue
            await evidence.create(
                session,
                tenant_id=tenant_id,
                workspace_id=str(row.get("workspace_id") or ""),
                library_id=row.get("library_id"),
                business_node_id=row.get("business_node_id"),
                query_id=query_id,
                call_id=call_id,
                platform=content.platform,
                provider=content.provider,
                content_id=content.content_id,
                content_type=content.content_type,
                metrics=metrics_dict,
                observed_at=observed_at,
                window_start=window[0],
                window_end=window[1],
                caliber_version=chanmama_mapper.CALIBER_VERSION,
                provider_version=content.provider_version,
                license_version=license_version,
                expires_at=expires_at,
            )
        new_status = "succeeded" if items else ("partial" if classification == "ok" else "failed")
        # 3) 下一页游标：token 只写 cursor_ref，由 IN-10 读取时才拼成不透明 next_cursor
        next_page = _parse_next_page(result.next_cursor)
        as_of = _now()
        cursor_ref = json.dumps(
            {
                "token": secrets.token_hex(8) if next_page is not None else None,
                "next_page": next_page,
                "expires_at": (as_of + timedelta(hours=QUERY_EXPIRY_HOURS)).isoformat(),
                "page": query_input.page,
                "duplicates_dropped": dropped,
            },
            sort_keys=True,
        )
        if budget_id and reserve_amount > 0:
            # 已知估算消耗：结算预占（真实最终以对账为准）
            settled_ok = await budget.settle(session, tenant_id=tenant_id, budget_id=str(budget_id), amount=reserve_amount)
            if settled_ok:
                cost_summary_out["settled_credits"] = str(reserve_amount)
                cost_summary_out["cost_status"] = "settled"
    elif classification == "no_result_confirmed":
        new_status = "succeeded"
        warnings = [{"code": _WARN_SAMPLE, "message": "供应商确认本次无匹配结果"}]
        cost_status = "unknown"
        await calls.finish(
            session, tenant_id=tenant_id, call_id=call_id, classification="no_result_confirmed",
            cost_status="unknown", reconcile_state="done",
        )
    elif classification in DEFINITE_FAILURE_OUTCOMES:
        new_status = "failed"
        warnings = [{"code": _WARN_UNKNOWN, "message": "供应商明确拒绝了本次调用"}]
        # 31 §4 cost_status ∈ estimated/settled/unknown/frozen；明确失败已释放 →
        # 不是"已结算"，投影用 unknown（不声称扣费/免费），释放动作在 call 与预算行体现
        cost_status = "unknown"
        await calls.finish(
            session, tenant_id=tenant_id, call_id=call_id, classification=classification,
            cost_status="released", reconcile_state="done",
        )
        if budget_id and reserve_amount > 0:
            # 明确失败才释放预占（一次）
            await budget.release(session, tenant_id=tenant_id, budget_id=str(budget_id), amount=reserve_amount)
    else:
        # unknown/timeout：不写空缓存、不重试、不释放预占
        new_status = "unknown"
        warnings = [{"code": _WARN_UNKNOWN, "message": "供应商结果未知，已停止并待核对（不重发）"}]
        cost_status = "unknown"
        await calls.finish(
            session, tenant_id=tenant_id, call_id=call_id, classification=classification or "unknown",
            cost_status="unknown", reconcile_state="pending",
        )

    # 提醒：notify=true → 暂停等用户确认
    if isinstance(session_summary, dict) and session_summary.get("notify") is True:
        new_status = "awaiting_confirmation"
        warnings = list(warnings) + [
            {"code": _WARN_REMINDER, "message": "供应商提示本次会话已到提醒次数，请确认后再继续"}
        ]
    if any(str(w.get("code")) == _WARN_BUDGET for w in warnings):
        cost_status = "frozen"
    await queries.update_status(
        session,
        tenant_id=tenant_id,
        query_id=query_id,
        expected_revision=int(row["revision"]),
        fields={
            "status": new_status,
            "result_items": [i.model_dump(mode="json") for i in items],
            "result_warnings": warnings,
            "session_summary": session_summary,
            "cost_summary": {**cost_summary_out, "cost_status": cost_status if cost_status in ("estimated", "settled", "unknown", "frozen") else "unknown"},
            "as_of": as_of or _now(),
            "cursor_ref": cursor_ref,
        },
    )
    await session.commit()
    return {"query_id": query_id, "status": new_status, "items": len(items), "classification": classification}


def _get_scalar(value: Any) -> Any:
    if isinstance(value, list):
        return value
    if isinstance(value, tuple) and len(value) >= 2:
        return list(value)
    if isinstance(value, dict):
        return [value.get("start", ""), value.get("end", "")]
    return ["", ""]


def _window_dates(row: dict[str, Any]) -> tuple[datetime, datetime]:
    params = row.get("params_snapshot")
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except ValueError:
            params = {}
    window = (params or {}).get("window") or ["", ""]
    if isinstance(window, dict):
        window = [window.get("start", ""), window.get("end", "")]
    try:
        start = datetime.fromisoformat(str(window[0])).replace(tzinfo=UTC)
        end = datetime.fromisoformat(str(window[1])).replace(tzinfo=UTC)
    except (ValueError, IndexError, TypeError):
        now = _now()
        return now - timedelta(days=7), now
    return start, end


def _budget_amount(row: dict[str, Any], policy: caps_mod.MarketPolicy | None = None) -> Decimal:
    """预占额 = min(quote.max_credits, query_max_credits, tenant_daily_credits)。

    与 ``MarketDataService.accept`` 的预占算法保持一致（同一政策值）；
    缺省回落到 0（未预占则不结算/释放）。
    """
    quote = row.get("quote_ref")
    if isinstance(quote, str):
        try:
            quote = json.loads(quote)
        except ValueError:
            quote = None
    quote_max: Decimal | None = None
    if isinstance(quote, dict) and quote.get("max_credits"):
        try:
            quote_max = Decimal(str(quote["max_credits"]))
        except Exception:  # noqa: BLE001
            quote_max = None
    query_max = Decimal(str(getattr(policy, "query_max_credits", "0") or "0"))
    daily = Decimal(str(getattr(policy, "tenant_daily_credits", "0") or "0"))
    if quote_max is None and query_max <= 0 and daily <= 0:
        return Decimal("0")
    caps = [v for v in (quote_max, query_max if query_max > 0 else None, daily if daily > 0 else None) if v is not None]
    return min(caps) if caps else Decimal("0")


def _warnings_from(result: Any, items: Any = None, capability: str | None = None) -> list[dict[str, str]]:
    """适配器警告 + 榜单/热门样本必标（`能力=get_ranking` 或条目 limitations 含"热门样本参考"）。"""
    out: list[dict[str, str]] = []
    for text in getattr(result, "warnings", None) or []:
        text_str = str(text)
        if "热门样本" in text_str or "T+1" in text_str:
            out.append({"code": _WARN_SAMPLE, "message": text_str})
        else:
            out.append({"code": _WARN_UNKNOWN, "message": text_str})
    sample_bias = str(capability or "") == "get_ranking" or any(
        _SAMPLE_BIAS_MARKER in str(limitation or "")
        for item in (items or [])
        for limitation in (getattr(item, "limitations", None) or [])
    )
    if sample_bias and not any(w.get("code") == _WARN_SAMPLE for w in out):
        out.append({"code": _WARN_SAMPLE, "message": _SAMPLE_BIAS_MESSAGE})
    return out


__all__ = ["MarketTaskPayload", "TASK_NAME", "handle_market_query"]
