"""insight 报告 / 建议 / 事件路由（IN-05 ~ IN-08）。

| ID | 方法/路径 | 本文件 |
| --- | --- | --- |
| IN-05 | ``POST /report-requests`` | ✅ 固定 data_snapshot，202 |
| IN-06 | ``GET /reports/{id}`` | ✅ 结论 + 证据版本 + 模型/规则 |
| IN-07 | ``POST /suggestions/{id}/application-requests`` | ✅ 202 跨域 command |
| IN-08 | ``POST /events`` | ✅ 白名单载荷 + 服务端绑定范围 |

## 两个不许含糊的地方

### 1. 数据不足不许编造效果（IN-05）

证据窗口内没有观察记录时，``evidence_status=insufficient`` 且
**``conclusion`` 留空**。宁可在界面上显示「数据不足」，
也不能生成一句听起来合理、但没有任何数据支撑的结论。

### 2. 「已应用」不许提前报（IN-07）

应用的落地动作在 plan 模块。路由只受理命令（202）、
把 ``applied`` 报成 ``false``；真正置 ``applied=1`` 必须等
plan 侧确认。`03` §2 原文：「未确认不报已应用」。
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Header, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    ForbiddenError,
    IdempotencyKeyReusedError,
    NotFoundError,
    PolicyNotConfiguredError,
    ReasonCode,
    RevisionMismatchError,
    ValidationError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.common.contracts.run_refs import run_links, run_refs
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.insight.application.market import capabilities as market_caps
from sparkrise.modules.insight.application.market.router import MarketDataService
from sparkrise.modules.insight.application.queries.benchmark import (
    build_detail,
    build_self_values,
    evaluate_industry_benchmark,
    validate_points_quote,
)
from sparkrise.modules.insight.infrastructure.persistence.market_queries import (
    MarketQueryRepository,
)
from sparkrise.modules.insight.infrastructure.persistence.repositories import (
    APPLYABLE_SUGGESTION_STATUSES,
    EventRepository,
    IterationSuggestionRepository,
    MetricObservationRepository,
    ReportRepository,
)
from sparkrise.modules.plan.application.ports.suggestion_apply import (
    SUCCESS_OUTCOMES,
    SuggestionApplyCommand,
    SuggestionApplyReceipt,
)

from .deps import current_scope, start_run_with_created

router = APIRouter(prefix="/api/v1/insight", tags=["insight"])

#: IN-08 只采这些载荷键。其余键**丢弃**——客户端不能借 payload 扩权，
#: 也不能把手机号、地址这类字段塞进埋点。
EVENT_PAYLOAD_KEYS: frozenset[str] = frozenset(
    {
        "page",
        "action",
        "target_type",
        "target_id",
        "duration_ms",
        "result",
        "error_code",
    }
)


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------


#: industry_benchmark 允许的时区白名单（缺省 Asia/Shanghai）
BENCHMARK_TIMEZONES: frozenset[str] = frozenset({"Asia/Shanghai", "UTC"})
#: industry_benchmark 观察时长分档（R5：仅展示/限制标签，缺省 all）
OBSERVATION_AGES: frozenset[str] = frozenset(
    {"all", "le3d", "4-7d", "8-14d", "15-30d", "gt30d"}
)
#: 旧 5+1 类型不得出现的 industry_benchmark 专用字段（混传 422）
_BENCHMARK_ONLY_FIELDS: tuple[str, ...] = (
    "target_ids",
    "window_start",
    "window_end",
    "quote",
    "cohort_ref",
    "timezone",
    "observation_age",
)


class ReportRequest(BaseModel):
    """IN-05：报告意图（证据窗口 + 模型 + 模板）。

    - 旧 6 类型（content_performance/.../custom）沿用 ``target_id/date_from/date_to``；
    - ``industry_benchmark`` 走 31:148 增量字段 ``target_ids/window_start/window_end/
      quote/cohort_ref/timezone/observation_age``，两套字段混传一律 422。
    """

    model_config = ConfigDict(extra="forbid")

    report_type: Literal[
        "content_performance",
        "account_diagnosis",
        "competitor_analysis",
        "trend_forecast",
        "attribution",
        "custom",
        "industry_benchmark",
    ]
    target_id: str | None = Field(default=None, min_length=1, max_length=150)
    content_id: str | None = Field(default=None, max_length=150)
    date_from: date | None = None
    date_to: date | None = None
    caliber_version: str | None = Field(default=None, max_length=64)
    model_version_id: str | None = Field(default=None, max_length=150)
    prompt_version_id: str | None = Field(default=None, max_length=150)
    template_id: str | None = Field(default=None, max_length=150)
    command_id: str | None = Field(default=None, min_length=1, max_length=150)
    # ---- industry_benchmark 增量字段（R1 方案 A；旧类型不得出现）----
    target_ids: list[str] | None = Field(default=None, min_length=1, max_length=20)
    window_start: date | None = None
    window_end: date | None = None
    quote: dict[str, Any] | None = None
    cohort_ref: str | None = Field(default=None, max_length=150)
    timezone: str | None = Field(default=None, max_length=64)
    observation_age: str | None = None

    @model_validator(mode="after")
    def _validate_by_report_type(self) -> "ReportRequest":
        if self.report_type == "industry_benchmark":
            if (
                self.target_id is not None
                or self.date_from is not None
                or self.date_to is not None
            ):
                raise ValueError(
                    "industry_benchmark 不得混传 target_id/date_from/date_to"
                )
            if not self.target_ids:
                raise ValueError("industry_benchmark 必须提供 target_ids（1..20）")
            if len(set(self.target_ids)) != len(self.target_ids):
                raise ValueError("target_ids 不得重复")
            if any(
                (not isinstance(t, str)) or not t.strip() or len(t) > 150
                for t in self.target_ids
            ):
                raise ValueError("target_ids 每项须为 1..150 字符的作品标识")
            if self.window_start is None or self.window_end is None:
                raise ValueError("industry_benchmark 必须提供 window_start/window_end")
            if self.window_end < self.window_start:
                raise ValueError("证据窗口非法：window_end 早于 window_start")
            if not (self.caliber_version and self.caliber_version.strip()):
                raise ValueError("industry_benchmark 必须提供 caliber_version")
            if self.quote is None:
                raise ValueError("industry_benchmark 必须提供 quote（试点 0 点）")
            if not (self.cohort_ref and self.cohort_ref.strip()):
                raise ValueError("industry_benchmark 必须提供 cohort_ref")
            tz = self.timezone or "Asia/Shanghai"
            if tz not in BENCHMARK_TIMEZONES:
                raise ValueError(
                    f"timezone 只接受 {sorted(BENCHMARK_TIMEZONES)}"
                )
            self.timezone = tz
            age = self.observation_age or "all"
            if age not in OBSERVATION_AGES:
                raise ValueError(f"observation_age 只接受 {sorted(OBSERVATION_AGES)}")
            self.observation_age = age
            return self

        for name in _BENCHMARK_ONLY_FIELDS:
            if getattr(self, name) is not None:
                raise ValueError(
                    f"report_type={self.report_type} 不接受 industry_benchmark 专用字段 {name}"
                )
        if not self.target_id:
            raise ValueError("必须提供 target_id")
        if self.date_from is None or self.date_to is None:
            raise ValueError("必须提供 date_from/date_to")
        if self.date_to < self.date_from:
            raise ValueError("证据窗口非法：date_to 早于 date_from")
        return self


class ReportCreatedView(BaseModel):
    """报告受理视图（202）。

    补 `03` §11 的 run 引用：没有 ``run_id`` 时前端读不到
    ``error_code``，「报告生成失败」和「还在排队」在界面上无法区分
    （``IN-06`` 只回结论/证据，没有任务状态字段）。
    """

    model_config = ConfigDict(extra="forbid")

    report_id: str
    status: str
    evidence_status: str
    data_hash: str
    note: str
    owner_service: str | None = None
    run_id: str | None = None
    status_url: str | None = None
    events_url: str | None = None


class ReportView(BaseModel):
    """IN-06：结论 + 证据版本 + 可复现锚点。

    **不回 ``data_snapshot`` 全文**：快照里可能有逐行指标，
    前端只需要 ``data_hash`` 去核对「这份报告基于哪份数据」。
    """

    model_config = ConfigDict(extra="forbid")

    report_id: str
    report_type: str
    target_id: str
    conclusion: str | None
    evidence_status: str
    evidence: list[Any]
    data_hash: str | None
    model_version_id: str | None
    prompt_version_id: str | None
    result_schema_version: str
    revision: RevisionInt
    created_at: datetime
    # ---- `31:266` IN-05 对标投影（旧类型为默认值；不吐整个 detail）----
    cohort_ref: str | None = None
    evidence_refs: list[Any] = Field(default_factory=list)
    sample_summary: dict[str, Any] | None = None


class ApplyRequest(BaseModel):
    """IN-07：把建议应用到某个计划（精确对齐 `31:149`）。

    字段仅 ``target_plan_id`` / ``target_plan_revision`` / ``confirmed``：
    - 目标计划版本：``RevisionInt``（`31:27` 正十进制字符串，兼容旧前端 int，
      内部仍为 int，拒绝 0/负数/前导零/float/bool/超 ``2^64-1``）；
    - ``confirmed`` 是确认闸：``confirmed is not True`` 在路由里返回 422 E0001；
    - 幂等键**只从 ``Idempotency-Key`` 头取**，请求体不再接受 command_id/reason。
    """

    model_config = ConfigDict(extra="forbid")

    target_plan_id: str = Field(min_length=1, max_length=150)
    target_plan_revision: RevisionInt = Field(ge=1)
    confirmed: bool = Field(strict=True)


class ApplyView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suggestion_id: str
    status: str
    accepted: bool
    applied: bool
    command_id: str
    note: str
    #: `03` §11：202 必须给可轮询的 run 地址。**指向真实存在的 run**
    #: （本域 ``insight_workflow_run``），不是拼一个不存在的地址。
    owner_service: str | None = None
    run_id: str | None = None
    status_url: str | None = None
    events_url: str | None = None


class EventRequest(BaseModel):
    """IN-08：埋点上报。**没有 tenant_id / account_id 字段**。"""

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(min_length=1, max_length=191)
    event_type: str = Field(min_length=1, max_length=512)
    schema_version: int = Field(default=1, ge=1)
    payload: dict[str, Any] = Field(default_factory=dict)
    occurred_at: datetime | None = None
    session_id: str | None = Field(default=None, max_length=191)


class EventAcceptedView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str | None
    duplicate: bool


def _command_id(body_command: str | None, idem_key: str | None) -> str:
    cmd = body_command or idem_key
    if not cmd or not cmd.strip():
        raise ValidationError(
            message="缺少幂等键：请提供 command_id 或 Idempotency-Key 头",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return cmd.strip()


def _report_id_for_command(tenant_id: str, command_id: str) -> str:
    """IN-05 无 run 分支（insufficient）的确定性报告 ID：同键重放落到同一行。

    样本不足分支不建 workflow run，没有 ``workflow_run_id`` 可反查；
    ``insight_report`` 也没有 command_id 列（不改 DDL），因此用
    ``(tenant, command_id)`` 的 SHA256 派生稳定不透明 ID 做幂等去重。
    ``rpt_cmd_`` 前缀与普通随机 ID（``rpt_`` + 24 hex）不会相撞。
    """
    digest = hashlib.sha256(
        f"insight_report:{tenant_id}:{command_id}".encode("utf-8")
    ).hexdigest()[:24]
    return f"rpt_cmd_{digest}"


async def _report_row_for_run(
    db: Any, report_repo: ReportRepository, *, tenant_id: str, run_id: str
) -> dict[str, Any] | None:
    """按 ``workflow_run_id`` 取已有报告行（幂等重放时复用，不新建）。"""
    ref = await report_repo.get_by_run_id(db, tenant_id=tenant_id, run_id=run_id)
    if ref is None:
        return None
    return await report_repo.get(db, tenant_id=tenant_id, report_id=str(ref["report_id"]))


# ---------------------------------------------------------------------------
# W4 行业对标：证据前置校验（纯读，0 外呼；失败 → 409 REPORT_EVIDENCE_MISSING）
# ---------------------------------------------------------------------------


def _evidence_missing(message: str) -> ConflictError:
    """R3：证据不可用统一 409 E0005 + 新 reason，不建 run、不扣费、不写任何表。"""
    return ConflictError(message=message, reason=ReasonCode.REPORT_EVIDENCE_MISSING)


async def _load_benchmark_cohort(
    db: Any,
    *,
    scope: Any,
    cohort_ref: str,
    library_id: str,
    settings: Any,
) -> tuple[Any, dict[str, Any], list[Any]]:
    """读已完成的 ``kind=benchmark_cohort`` 查询（同租户/workspace/library/node/actor）。

    只读：``get_view`` 纯读投影 + ``MarketQueryRepository.get`` 只读复核
    ``kind/purpose`` 与范围；任何异常/为空/未完成/证据过期 → 409。
    """
    policy = market_caps.MarketPolicy.from_settings(settings)
    service = MarketDataService(policy)
    try:
        view = await service.get_view(
            db,
            tenant_id=scope.tenant_id,
            query_id=cohort_ref,
            actor_account_id=scope.account_id,
            workspace_id=scope.workspace_id,
        )
    except Exception as exc:  # noqa: BLE001 - 不存在/非本人/跨租户统一 409（不泄露存在性）
        raise _evidence_missing("对标样本证据不可用（不存在、非本人或已过期）") from exc

    row = await MarketQueryRepository().get(
        db, tenant_id=scope.tenant_id, query_id=cohort_ref
    )
    if row is None:
        raise _evidence_missing("对标样本证据不可用（不存在、非本人或已过期）")
    if str(row.get("kind") or "") != "benchmark_cohort" or str(row.get("purpose") or "") != "benchmark":
        raise _evidence_missing("cohort_ref 不是行业对标样本查询")
    if (
        str(row.get("actor_account_id") or "") != scope.account_id
        or str(row.get("workspace_id") or "") != str(scope.workspace_id)
        or str(row.get("library_id") or "") != library_id
        or str(row.get("business_node_id") or "") != scope.node_id
    ):
        raise _evidence_missing("对标样本证据不可用（不存在、非本人或已过期）")
    if str(row.get("status") or "") not in ("succeeded", "partial") or view.status not in (
        "succeeded",
        "partial",
    ):
        raise _evidence_missing("对标样本查询尚未完成，不能用于对标报告")

    now = datetime.now(UTC)
    valid_refs: list[Any] = []
    for ref in view.evidence_refs:
        expires_at = getattr(ref, "expires_at", None)
        if expires_at is not None:
            if not isinstance(expires_at, datetime):
                continue
            aware = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=UTC)
            if aware <= now:
                continue
        valid_refs.append(ref)
    if not valid_refs:
        raise _evidence_missing("对标样本证据缺失或已过期")
    if not view.items:
        raise _evidence_missing("对标样本为空，无法生成对标报告")
    return view, row, valid_refs


# ---------------------------------------------------------------------------
# IN-05 报告请求
# ---------------------------------------------------------------------------


@router.post("/report-requests", response_model=ReportCreatedView, status_code=202)
async def create_report_request(
    body: ReportRequest,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> ReportCreatedView:
    """IN-05：固定数据快照后起报告 run（202）。

    快照在此刻固化（观察记录 + 窗口 + 口径 + 模板）。
    以后数据再变，这份报告仍能复现——这是 `data_hash` 的意义。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    # `03` §2 IN-05：生成报告是付费动作，viewer 不可执行
    scope.require("data_view_export", "plan_manage")
    library_id = scope.require_library()
    command_id = _command_id(body.command_id, idempotency_key)

    obs_repo = MetricObservationRepository()
    report_repo = ReportRepository()
    state = request.app.state.sr

    # ---- W4 industry_benchmark：先校验证据、再建 run（顺序是硬要求）----
    if body.report_type == "industry_benchmark":
        target_ids = list(body.target_ids or ())
        window_start = body.window_start
        window_end = body.window_end
        caliber_version = (body.caliber_version or "").strip()
        cohort_ref = (body.cohort_ref or "").strip()
        timezone = body.timezone or "Asia/Shanghai"
        observation_age = body.observation_age or "all"
        if (
            not target_ids
            or window_start is None
            or window_end is None
            or not caliber_version
            or not cohort_ref
        ):
            raise ValidationError(
                message="industry_benchmark 请求缺少必要字段",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
        try:
            validate_points_quote(body.quote)
        except ValueError as exc:
            raise ValidationError(
                message=str(exc),
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            ) from exc

        async with session_scope(state.engine) as db:
            # 纯读：只读已完成的 benchmark_cohort 查询（0 外呼、0 写库）
            view, query_row, evidence_refs = await _load_benchmark_cohort(
                db,
                scope=scope,
                cohort_ref=cohort_ref,
                library_id=library_id,
                settings=getattr(state, "settings", None),
            )
            # R6：target_ids 只认本租户窗口内 IN-04 自有观测存在的 content_id
            bundles = []
            for content_id in target_ids:
                rows = await obs_repo.query_range(
                    db,
                    tenant_id=scope.tenant_id,
                    content_id=content_id,
                    date_from=window_start,
                    date_to=window_end,
                    caliber_version=caliber_version,
                    limit=1000,
                )
                if not rows:
                    raise ValidationError(
                        message="target_ids 中存在证据窗口内没有自有指标观测的作品",
                        reason=ReasonCode.VALIDATION_FAILED,
                        http_status=422,
                    )
                bundles.append(
                    build_self_values(
                        rows,
                        content_id=content_id,
                        date_from=window_start,
                        date_to=window_end,
                        caliber_version=caliber_version,
                    )
                )
            stats, snapshot = evaluate_industry_benchmark(
                cohort_ref=cohort_ref,
                cohort_items=view.items,
                self_bundles=bundles,
                window_start=window_start,
                window_end=window_end,
                caliber_version=caliber_version,
                timezone=timezone,
                provider=query_row.get("provider"),
                mode="snapshot",
                capability=view.capability,
                evidence_ids=[str(ref.evidence_id) for ref in evidence_refs],
                observation_age=observation_age,
                as_of=view.as_of,
                primary_content_id=target_ids[0],
            )
            detail = build_detail(
                stats=stats,
                snapshot=snapshot,
                evidence_refs=[ref.model_dump(mode="json") for ref in evidence_refs],
            )
            workspace_id = scope.require_workspace()
            if stats.status == "insufficient":
                # 样本不足：建报告行留空结论，不建 run、不调模型。
                # 幂等：report_id 由 (tenant, command_id) 确定性派生，同键重放
                # 返回原报告行，不重复建行。
                report_id = _report_id_for_command(scope.tenant_id, command_id)
                existing_report = await report_repo.get(
                    db, tenant_id=scope.tenant_id, report_id=report_id
                )
                if existing_report is None:
                    created = await report_repo.create(
                        db,
                        tenant_id=scope.tenant_id,
                        workspace_id=workspace_id,
                        library_id=library_id,
                        business_node_id=scope.node_id,
                        report_type="industry_benchmark",
                        target_id=target_ids[0],
                        data_snapshot=snapshot,
                        detail=detail,
                        model_version_id=body.model_version_id,
                        prompt_version_id=body.prompt_version_id,
                        workflow_run_id=None,
                        evidence_status="insufficient",
                        report_id=report_id,
                    )
                    existing_report = {
                        "report_id": str(created["report_id"]),
                        "data_hash": str(created["data_hash"]),
                        "evidence_status": "insufficient",
                    }
                    await db.commit()
                response.status_code = 202
                return ReportCreatedView(
                    report_id=str(existing_report["report_id"]),
                    status="insufficient",
                    evidence_status="insufficient",
                    data_hash=str(existing_report.get("data_hash") or ""),
                    note="样本不足（<30 条或 <10 位作者），未调用模型",
                )

            evidence_status = stats.status
            run = await start_run_with_created(
                db,
                scope,
                run_type="insight_report",
                aggregate_type="insight_report",
                aggregate_id=target_ids[0],
                command_id=command_id,
                payload={
                    "report_type": "industry_benchmark",
                    "target_id": target_ids[0],
                    "evidence_status": evidence_status,
                },
            )
            run_id = str(run["run_id"])
            # 幂等重放：同 command_id 的 run 已存在 → 复用其绑定的报告行，
            # 不再新建报告（否则会留孤儿 run 与新报告各一份）。
            existing_row = None
            if not run["created"]:
                existing_row = await _report_row_for_run(
                    db, report_repo, tenant_id=scope.tenant_id, run_id=run_id
                )
            if existing_row is not None:
                response.status_code = 202
                return ReportCreatedView(
                    report_id=str(existing_row["report_id"]),
                    status="queued",
                    evidence_status=str(existing_row["evidence_status"]),
                    data_hash=str(existing_row.get("data_hash") or ""),
                    note="已受理，分析与结论在后台生成",
                    **run_refs("insight", run_id),
                )
            created = await report_repo.create(
                db,
                tenant_id=scope.tenant_id,
                workspace_id=workspace_id,
                library_id=library_id,
                business_node_id=scope.node_id,
                report_type="industry_benchmark",
                target_id=target_ids[0],
                data_snapshot=snapshot,
                detail=detail,
                model_version_id=body.model_version_id,
                prompt_version_id=body.prompt_version_id,
                workflow_run_id=run_id,
                evidence_status=evidence_status,
            )
            await db.commit()
        response.status_code = 202
        return ReportCreatedView(
            report_id=str(created["report_id"]),
            status="queued",
            evidence_status=evidence_status,
            data_hash=str(created["data_hash"]),
            note="已受理，分析与结论在后台生成",
            **run_refs("insight", run_id),
        )

    # ---- 旧 6 类型：保持原字段与原语义（target_id/date_from/date_to）----
    target_id = body.target_id
    date_from = body.date_from
    date_to = body.date_to
    if target_id is None or date_from is None or date_to is None:
        raise ValidationError(
            message="缺少 target_id/date_from/date_to",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if date_to < date_from:
        raise ValidationError(
            message="证据窗口非法：date_to 早于 date_from",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    async with session_scope(state.engine) as db:
        rows = await obs_repo.query_range(
            db,
            tenant_id=scope.tenant_id,
            content_id=body.content_id,
            date_from=date_from,
            date_to=date_to,
            caliber_version=body.caliber_version,
            limit=500,
        )
        snapshot = {
            "window": {
                "date_from": date_from.isoformat(),
                "date_to": date_to.isoformat(),
            },
            "caliber_version": body.caliber_version,
            "template_id": body.template_id,
            "observations": [
                {
                    "observation_id": str(r["observation_id"]),
                    "metric_date": r["metric_date"].isoformat(),
                    "counts": r["counts"] or {},
                    "spend": str(r["spend"]) if r["spend"] is not None else None,
                    "revenue": str(r["revenue"]) if r["revenue"] is not None else None,
                    "currency": r["currency"],
                }
                for r in rows
            ],
        }
        # 证据不足就不进入「可下结论」状态；结论由 worker 在证据充足时回填
        evidence_status = "insufficient" if not rows else "sufficient"

        run = await start_run_with_created(
            db,
            scope,
            run_type="insight_report",
            aggregate_type="insight_report",
            aggregate_id=target_id,
            command_id=command_id,
            payload={
                "report_type": body.report_type,
                "target_id": target_id,
                "evidence_status": evidence_status,
            },
        )
        run_id = str(run["run_id"])
        # 幂等重放：同 command_id 的 run 已存在 → 复用绑定报告行，不新建。
        existing_row = None
        if not run["created"]:
            existing_row = await _report_row_for_run(
                db, report_repo, tenant_id=scope.tenant_id, run_id=run_id
            )
        if existing_row is not None:
            report_id = str(existing_row["report_id"])
            data_hash = str(existing_row.get("data_hash") or "")
            evidence_status = str(existing_row["evidence_status"])
        else:
            created = await report_repo.create(
                db,
                tenant_id=scope.tenant_id,
                workspace_id=scope.require_workspace(),
                library_id=library_id,
                business_node_id=scope.node_id,
                report_type=body.report_type,
                target_id=target_id,
                data_snapshot=snapshot,
                model_version_id=body.model_version_id,
                prompt_version_id=body.prompt_version_id,
                workflow_run_id=run_id,
                evidence_status=evidence_status,
            )
            report_id = str(created["report_id"])
            data_hash = str(created["data_hash"])
        await db.commit()

    response.status_code = 202
    note = (
        "证据窗口内无指标数据，结论留空（不编造效果）"
        if evidence_status == "insufficient"
        else "已受理，分析与结论在后台生成"
    )
    return ReportCreatedView(
        report_id=report_id,
        status="queued",
        evidence_status=evidence_status,
        data_hash=data_hash,
        note=note,
        **run_refs("insight", run_id),
    )


# ---------------------------------------------------------------------------
# IN-06 报告详情
# ---------------------------------------------------------------------------


@router.get("/reports/{report_id}", response_model=ReportView)
async def get_report(report_id: str, request: Request) -> ReportView:
    """IN-06：读报告结论与证据版本（跨租户 404，不泄露存在性）。"""
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("data_view_export")

    repo = ReportRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        row = await repo.get(db, tenant_id=scope.tenant_id, report_id=report_id)
        await db.commit()

    if row is None:
        raise NotFoundError(message="报告不存在")

    # 只投影三字段（不吐整个 detail）：旧类型 detail 为空 → 默认值
    detail = row.get("detail") if isinstance(row.get("detail"), dict) else {}
    cohort_ref = detail.get("cohort_ref")
    evidence_refs = detail.get("evidence_refs")
    sample_summary = detail.get("sample_summary")
    return ReportView(
        report_id=str(row["report_id"]),
        report_type=str(row["report_type"]),
        target_id=str(row["target_id"]),
        conclusion=row["conclusion"],
        evidence_status=str(row["evidence_status"]),
        evidence=row["evidence"] or [],
        data_hash=row["data_hash"],
        model_version_id=row["model_version_id"],
        prompt_version_id=row["prompt_version_id"],
        result_schema_version=str(row["result_schema_version"]),
        revision=int(row["revision"]),
        created_at=row["created_at"],
        cohort_ref=cohort_ref if isinstance(cohort_ref, str) else None,
        evidence_refs=evidence_refs if isinstance(evidence_refs, list) else [],
        sample_summary=sample_summary if isinstance(sample_summary, dict) else None,
    )


# ---------------------------------------------------------------------------
# IN-07 建议应用
# ---------------------------------------------------------------------------


def _apply_run_command_id(command_id: str) -> str:
    """run 的 ``command_id``（列宽 150）；同一请求键必落到同一 run。"""
    return f"run:{command_id}"[:150]


async def _find_apply_run(
    db: Any, *, tenant_id: str, command_id: str
) -> dict[str, Any] | None:
    """按命令键查已存在的应用 run（幂等重放/并发命中时返回同一个 run）。

    同时取 ``input_ref``：既是冻结载荷，也是**幂等键绑定记录的请求摘要**。
    """
    from sqlalchemy import text

    row = (
        await db.execute(
            text(
                "SELECT run_id, status, input_ref FROM insight_workflow_run"
                " WHERE tenant_id = :t AND command_id = :cmd LIMIT 1"
            ),
            {"t": tenant_id, "cmd": _apply_run_command_id(command_id)},
        )
    ).mappings().first()
    return dict(row) if row else None


#: 与幂等键绑定的请求摘要键（冻结在 run ``input_ref`` 里）
_APPLY_FINGERPRINT_KEYS: tuple[str, ...] = (
    "tenant_id",
    "workspace_id",
    "library_id",
    "business_node_id",
    "actor_account_id",
    "suggestion_id",
    "target_plan_id",
    "target_plan_revision",
)


def _apply_fingerprint(
    *,
    tenant_id: str,
    workspace_id: str,
    library_id: str,
    business_node_id: str,
    actor_account_id: str,
    suggestion_id: str,
    target_plan_id: str,
    target_plan_revision: int,
) -> dict[str, Any]:
    """本次请求的幂等摘要：同 key 只有摘要逐字段相等才允许重放原 run。"""
    return {
        "tenant_id": tenant_id,
        "workspace_id": workspace_id,
        "library_id": library_id,
        "business_node_id": business_node_id,
        "actor_account_id": actor_account_id,
        "suggestion_id": suggestion_id,
        "target_plan_id": target_plan_id,
        "target_plan_revision": target_plan_revision,
    }


def _stored_fingerprint(raw: Any) -> dict[str, Any] | None:
    """从既有 run 的 ``input_ref`` 读回摘要；缺失/损坏返回 ``None``（不猜）。"""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if any(k not in data for k in _APPLY_FINGERPRINT_KEYS):
        return None
    return {k: data[k] for k in _APPLY_FINGERPRINT_KEYS}


def _same_fingerprint(stored: dict[str, Any], expected: dict[str, Any]) -> bool:
    return all(stored.get(k) == expected[k] for k in _APPLY_FINGERPRINT_KEYS)


def _raise_for_precheck_failure(receipt: SuggestionApplyReceipt) -> None:
    """plan 预检失败 → 对外错误码；**不建 run、不写 outbox、不改 suggestion**。

    ``precheck_apply`` 成功也回 ``outcome="applied"``（只读），只表示预检通过；
    ``applied`` 必须等 worker 收到 ``apply_suggestion`` 回执后才置 1。
    """
    outcome = receipt.outcome
    if outcome in SUCCESS_OUTCOMES:
        return
    if outcome == "forbidden":
        raise ForbiddenError(
            message="当前账号缺少目标计划的写权限（plan_manage）",
            reason=ReasonCode.AUTH_SCOPE_MISSING,
        )
    if outcome == "plan_not_found":
        # 不披露存在性：不存在/跨租户/跨库/跨节点/已删除统一 404
        raise NotFoundError(message="目标计划不存在或不可访问")
    if outcome == "plan_revision_conflict":
        raise RevisionMismatchError(
            message="目标计划版本已变化，请刷新后重试",
            reason=ReasonCode.REVISION_CONFLICT,
        )
    if outcome == "plan_state_conflict":
        raise ConflictError(message="目标计划当前状态不可应用建议")
    if outcome == "duplicate_conflict":
        raise IdempotencyKeyReusedError(
            message="同一幂等键已用于不同的应用请求，拒绝覆盖"
        )
    raise ConflictError(message="目标计划当前不可应用建议")


@router.post(
    "/suggestions/{suggestion_id}/application-requests",
    response_model=ApplyView,
    status_code=202,
)
async def request_suggestion_application(
    suggestion_id: str,
    body: ApplyRequest,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    if_match: str | None = Header(default=None, alias="If-Match"),
) -> ApplyView:
    """IN-07：把建议应用到目标计划（**预检通过才建 run，收到回执才置 applied**）。

    ## 门禁顺序（为什么是这个顺序）

    1. **权限 + 确认闸 + 幂等键 + 受审开关**：客户入口在真实端到端验收前保持
       禁用；开关默认关闭时直接 503（E0011），不读表、不建 run、不写任何表。
    2. **源域复核 + 幂等键绑定摘要**：建议必须同租户且
       workspace/library/business_node 与当前已核 scope 一致；幂等键与本域 run
       冻结的请求摘要（scope/actor/suggestion/target）逐字段绑定：同 key 异摘要
       → 409（E0010），同 key 同摘要才重放原 run；源报告必须存在、同范围且
       ``revision >= source_report_revision``，否则 409（E0005），不建 run。
       建议状态仅允许 ``APPLYABLE_SUGGESTION_STATUSES``（draft/ready/failed）：
       ``failed`` 表示上次被 plan 拒绝未生效，可用**新幂等键**重新发起。
    3. **目标 plan 预检**（经 ``SuggestionApplyPort.precheck_apply``，本域事务外）：
       失败按 403/404/409 映射，**不建 run、不写 outbox、不改 suggestion**。
    4. 预检成功后才在本域 UoW 建 run + 把 suggestion CAS 置 ``applying`` 并提交。
       不再写 ``destination="plan"`` 的 outbox 事件（那是模块名不是任务名，必转 dead）；
       真正的 plan 写入由 worker 里的执行器经同一 port 的 ``apply_suggestion`` 完成。
    5. 路由始终如实返回 ``applied=false``；``applied=1`` 只由执行器在收到 plan
       成功回执后写入。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("data_view_export", "plan_manage")
    state = request.app.state.sr

    # 确认闸：应用会改计划，必须显式 confirmed=true（31:149）
    if body.confirmed is not True:
        raise ValidationError(
            message="confirmed 必须为 true（应用建议需要显式确认）",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    if not idempotency_key or not idempotency_key.strip():
        raise ValidationError(
            message="缺少幂等键：请提供 Idempotency-Key 头",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    command_id = _command_id(None, idempotency_key)

    # 受审开关默认关闭：未显式开启时 503 E0011，不建 run、不写任何表
    settings = getattr(state, "settings", None)
    if not bool(getattr(settings, "in07_apply_enabled", False)):
        raise PolicyNotConfiguredError(
            message="建议应用入口尚未受控开放（IN-07 开关关闭）",
            reason=ReasonCode.POLICY_MISSING,
        )

    workspace_id = scope.require_workspace()
    library_id = scope.require_library()
    node_id = scope.node_id
    suggestions = IterationSuggestionRepository()
    reports = ReportRepository()
    target_plan_id = body.target_plan_id
    target_plan_revision = body.target_plan_revision

    # ---- 源域只读复核（建议 + 源报告；任一不符即安全拒绝，不建 run）----
    async with session_scope(state.engine) as db:
        row = await suggestions.get_for_apply(
            db, tenant_id=scope.tenant_id, suggestion_id=suggestion_id
        )
        if row is None or (
            str(row["workspace_id"]) != workspace_id
            or str(row["library_id"]) != library_id
            or str(row["business_node_id"]) != node_id
        ):
            # 跨租户/跨库/跨节点/不存在统一 404，不泄露存在性
            raise NotFoundError(message="建议不存在")

        fingerprint = _apply_fingerprint(
            tenant_id=scope.tenant_id,
            workspace_id=str(row["workspace_id"]),
            library_id=str(row["library_id"]),
            business_node_id=str(row["business_node_id"]),
            actor_account_id=scope.account_id,
            suggestion_id=suggestion_id,
            target_plan_id=target_plan_id,
            target_plan_revision=target_plan_revision,
        )

        # 幂等键先于任何重放分支判定：把 key 与本域 run 的冻结摘要绑定。
        # 同 key 换建议/换目标 → 409 E0010（不建 run、不改任何行），
        # 不能因为当前建议 apply_command_id 不匹配就误走预检/建 run 拿旧 run。
        existing_run = await _find_apply_run(
            db, tenant_id=scope.tenant_id, command_id=command_id
        )
        if existing_run is not None:
            stored = _stored_fingerprint(existing_run.get("input_ref"))
            await db.commit()
            if stored is None or not _same_fingerprint(stored, fingerprint):
                raise IdempotencyKeyReusedError(
                    message="同一幂等键已用于不同的应用请求，拒绝覆盖",
                    reason=ReasonCode.IDEMPOTENCY_KEY_HASH_MISMATCH,
                )
            response.status_code = 200
            existing_run_id = str(existing_run["run_id"])
            already_applied = int(row["applied"]) == 1
            return ApplyView(
                suggestion_id=suggestion_id,
                status=str(row["status"]),
                accepted=False,
                applied=already_applied,
                command_id=command_id,
                note=(
                    "该建议此前已应用，未重复提交"
                    if already_applied
                    else "同一幂等键已受理，返回原 run（未重复建 run）"
                ),
                **run_links("insight", existing_run_id),
                run_id=existing_run_id,
            )

        if int(row["applied"]) == 1:
            # 重放（换新 key）：已应用的再打一次，返回真实状态而不是再受理一次
            await db.commit()
            response.status_code = 200
            return ApplyView(
                suggestion_id=suggestion_id,
                status=str(row["status"]),
                accepted=False,
                applied=True,
                command_id=command_id,
                note="该建议此前已应用，未重复提交",
            )

        if str(row["apply_command_id"] or "") == command_id:
            # 建议记着该键却没有对应 run：状态不一致，保守拒绝（不重复生效）
            raise ConflictError(message="应用命令状态不一致，请刷新后重试")

        if str(row["status"]) not in APPLYABLE_SUGGESTION_STATUSES:
            raise ValidationError(
                message=f"建议状态 {row['status']} 不允许应用",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if if_match is not None:
            try:
                expected = int(if_match.strip().strip('"'))
            except ValueError:
                raise ValidationError(
                    message="If-Match 必须是建议 revision 的整数",
                    reason=ReasonCode.VALIDATION_FAILED,
                ) from None
            if expected != int(row["revision"]):
                raise RevisionMismatchError(
                    message="建议已被修改，请刷新后重试",
                    reason=ReasonCode.REVISION_CONFLICT,
                )

        report_id = row["report_id"]
        if not report_id:
            raise ConflictError(
                message="源报告不可用：建议缺少来源报告",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        report = await reports.get(
            db, tenant_id=scope.tenant_id, report_id=str(report_id)
        )
        if (
            report is None
            or str(report["workspace_id"]) != str(row["workspace_id"])
            or str(report["library_id"]) != library_id
            or str(report["business_node_id"]) != node_id
        ):
            raise ConflictError(
                message="源报告不可用（不存在或范围不一致）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if int(report["revision"]) < int(row["source_report_revision"]):
            raise ConflictError(
                message="源报告版本早于建议引用的版本，请重新生成建议",
                reason=ReasonCode.REVISION_CONFLICT,
            )
        report_revision = int(report["revision"])
        source_report_hash = report.get("data_hash")
        source_report_hash = str(source_report_hash) if source_report_hash else None
        suggestion_revision = int(row["revision"])
        await db.commit()

    # ---- 目标 plan 预检（跨域只读；本域事务外调用，失败不落任何行）----
    port = getattr(getattr(state, "ports", None), "suggestion_apply", None)
    if port is None:
        raise DependencyUnavailableError(
            message="建议应用端口未装配，无法预检目标计划",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )

    def _command(run_id: str) -> SuggestionApplyCommand:
        # business_node_id 取建议行的真实值（不是 scope.library_id 顶替）
        return SuggestionApplyCommand(
            tenant_id=scope.tenant_id,
            workspace_id=str(row["workspace_id"]),
            library_id=str(row["library_id"]),
            business_node_id=str(row["business_node_id"]),
            actor_account_id=scope.account_id,
            suggestion_id=suggestion_id,
            suggestion_revision=suggestion_revision,
            report_id=str(report_id),
            report_revision=report_revision,
            source_report_hash=source_report_hash,
            target_plan_id=target_plan_id,
            target_plan_revision=target_plan_revision,
            command_id=command_id,
            run_id=run_id,
            trace_id=None,
        )

    # 预检只读：不落 Inbox，run_id 尚无意义；真正生效用建 run 后的同一业务键
    precheck_receipt = await port.precheck_apply(_command(""))
    _raise_for_precheck_failure(precheck_receipt)

    # ---- 预检通过：本域 UoW 建 run + suggestion 置 applying（一起提交）----
    runs = WorkflowRunRepository("insight")
    payload = {
        "tenant_id": scope.tenant_id,
        "workspace_id": str(row["workspace_id"]),
        "library_id": str(row["library_id"]),
        "business_node_id": str(row["business_node_id"]),
        "suggestion_id": suggestion_id,
        "report_id": str(report_id),
        "report_revision": report_revision,
        "source_report_hash": source_report_hash,
        "suggestion_revision": suggestion_revision,
        "target_plan_id": target_plan_id,
        "target_plan_revision": target_plan_revision,
        "command_id": command_id,
        "actor_account_id": scope.account_id,
    }
    # `{module}_workflow_run` 没有业务载荷列（只有 input_hash / input_ref），
    # 冻结载荷以 JSON 存进 input_ref（≤1024）；执行器用严格模型按同一形状校验。
    payload_ref = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    if len(payload_ref) > 1024:
        raise ValidationError(
            message="应用建议的冻结载荷超长，无法登记 run",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    async with session_scope(state.engine) as db:
        run = await runs.start(
            db,
            tenant_id=scope.tenant_id,
            run_type="insight.suggestion.apply",
            aggregate_type="insight_suggestion",
            aggregate_id=suggestion_id,
            aggregate_revision=max(suggestion_revision, 1),
            command_id=_apply_run_command_id(command_id),
            input_payload=payload,
            input_ref=payload_ref,
            max_steps=8,
            # 应用建议是纯写库动作（不调供应商），给最小非零 token 占位
            max_tokens=1,
            max_cost=Decimal("0"),
            workspace_id=str(row["workspace_id"]),
            library_id=str(row["library_id"]),
            # 修 :484/:509：用建议行真实 business_node_id，不用 scope.library_id 顶替
            business_node_id=str(row["business_node_id"]),
            scope_snapshot={
                "tenant_id": scope.tenant_id,
                "workspace_id": str(row["workspace_id"]),
                "library_id": str(row["library_id"]),
                "business_node_id": str(row["business_node_id"]),
            },
        )
        if run["created"]:
            await suggestions.mark_applying(
                db,
                tenant_id=scope.tenant_id,
                suggestion_id=suggestion_id,
                expected_revision=suggestion_revision,
                apply_command_id=command_id,
                target_plan_revision=target_plan_revision,
            )
        else:
            # 并发兜底：走到写 UoW 才发现同键 run 已存在，仍须核对摘要；
            # 异摘要 = 同键换请求 → 409 E0010，不覆盖、不改 suggestion。
            existing = await _find_apply_run(
                db, tenant_id=scope.tenant_id, command_id=command_id
            )
            stored = (
                _stored_fingerprint(existing.get("input_ref"))
                if existing is not None
                else None
            )
            if stored is None or not _same_fingerprint(stored, fingerprint):
                raise IdempotencyKeyReusedError(
                    message="同一幂等键已用于不同的应用请求，拒绝覆盖",
                    reason=ReasonCode.IDEMPOTENCY_KEY_HASH_MISMATCH,
                )
        await db.commit()

    if not run["created"]:
        # 并发/重复命中：同一命令已有 run，返回同一个 run（不二次改 suggestion）
        response.status_code = 200
    else:
        response.status_code = 202

    return ApplyView(
        suggestion_id=suggestion_id,
        status="applying",
        accepted=True,
        applied=False,
        command_id=command_id,
        note=(
            f"已受理：将把建议应用到计划 {target_plan_id}"
            f"（目标 revision {target_plan_revision}）；"
            "plan 模块确认后才会置为已应用"
        ),
        # `03` §11：202 必须给可轮询的 run 地址，且是**真实存在**的 run
        **run_links("insight", str(run["run_id"])),
        run_id=str(run["run_id"]),
    )


# ---------------------------------------------------------------------------
# IN-08 事件上报
# ---------------------------------------------------------------------------


@router.post("/events", response_model=EventAcceptedView, status_code=201)
async def record_event(
    body: EventRequest, request: Request, response: Response
) -> EventAcceptedView:
    """IN-08：上报埋点。

    ``tenant_id`` / ``account_id`` / 范围**全部由服务端绑定**；
    请求体里出现这些字段会因 ``extra="forbid"`` 直接 422——
    这样客户端无法通过改 body 把事件写进别人的租户。
    """
    from datetime import UTC

    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    library_id = scope.require_library()

    # 只采白名单键：未知键丢弃，而不是原样落库
    safe_payload = {k: v for k, v in body.payload.items() if k in EVENT_PAYLOAD_KEYS}

    repo = EventRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        result = await repo.record(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=scope.require_workspace(),
            library_id=library_id,
            business_node_id=scope.node_id,
            account_id=scope.account_id,
            event_type=body.event_type,
            source_event_id=body.event_id,
            payload=safe_payload,
            occurred_at=body.occurred_at or datetime.now(UTC),
            session_id=body.session_id,
            schema_version=body.schema_version,
        )
        await db.commit()

    if result["duplicate"]:
        # 源事件幂等命中：200，不新建
        response.status_code = 200
    return EventAcceptedView(
        event_id=str(result["event_id"]) if result["event_id"] else None,
        duplicate=bool(result["duplicate"]),
    )
