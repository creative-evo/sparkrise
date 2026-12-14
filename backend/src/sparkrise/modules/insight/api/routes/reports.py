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

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Header, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.contracts.errors import (
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.contracts.run_refs import run_links, run_refs
from sparkrise.common.outbox import OutboxRepository
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.insight.infrastructure.persistence.repositories import (
    EventRepository,
    MetricObservationRepository,
    ReportRepository,
)

from .deps import current_scope, start_run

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


class ReportRequest(BaseModel):
    """IN-05：报告意图（证据窗口 + 模型 + 模板）。"""

    model_config = ConfigDict(extra="forbid")

    report_type: Literal[
        "content_performance",
        "account_diagnosis",
        "competitor_analysis",
        "trend_forecast",
        "attribution",
        "custom",
    ]
    target_id: str = Field(min_length=1, max_length=150)
    content_id: str | None = Field(default=None, max_length=150)
    date_from: date
    date_to: date
    caliber_version: str | None = Field(default=None, max_length=64)
    model_version_id: str | None = Field(default=None, max_length=150)
    prompt_version_id: str | None = Field(default=None, max_length=150)
    template_id: str | None = Field(default=None, max_length=150)
    command_id: str | None = Field(default=None, min_length=1, max_length=150)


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
    revision: int
    created_at: datetime


class ApplyRequest(BaseModel):
    """IN-07：把建议应用到某个计划（跨域 command）。"""

    model_config = ConfigDict(extra="forbid")

    target_plan_id: str = Field(min_length=1, max_length=150)
    expected_plan_revision: int = Field(ge=1)
    command_id: str | None = Field(default=None, min_length=1, max_length=150)
    reason: str | None = Field(default=None, max_length=512)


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

    if body.date_to < body.date_from:
        raise ValidationError(
            message="证据窗口非法：date_to 早于 date_from",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    obs_repo = MetricObservationRepository()
    report_repo = ReportRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        rows = await obs_repo.query_range(
            db,
            tenant_id=scope.tenant_id,
            content_id=body.content_id,
            date_from=body.date_from,
            date_to=body.date_to,
            caliber_version=body.caliber_version,
            limit=500,
        )
        snapshot = {
            "window": {
                "date_from": body.date_from.isoformat(),
                "date_to": body.date_to.isoformat(),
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

        run_id = await start_run(
            db,
            scope,
            run_type="insight_report",
            aggregate_type="insight_report",
            aggregate_id=body.target_id,
            command_id=command_id,
            payload={
                "report_type": body.report_type,
                "target_id": body.target_id,
                "evidence_status": evidence_status,
            },
        )
        created = await report_repo.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=scope.require_workspace(),
            library_id=library_id,
            business_node_id=scope.node_id,
            report_type=body.report_type,
            target_id=body.target_id,
            data_snapshot=snapshot,
            model_version_id=body.model_version_id,
            prompt_version_id=body.prompt_version_id,
            workflow_run_id=run_id,
            evidence_status=evidence_status,
        )
        await db.commit()

    response.status_code = 202
    note = (
        "证据窗口内无指标数据，结论留空（不编造效果）"
        if evidence_status == "insufficient"
        else "已受理，分析与结论在后台生成"
    )
    return ReportCreatedView(
        report_id=str(created["report_id"]),
        status="queued",
        evidence_status=evidence_status,
        data_hash=str(created["data_hash"]),
        note=note,
        **run_refs("insight", str(run_id)),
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
    )


# ---------------------------------------------------------------------------
# IN-07 建议应用
# ---------------------------------------------------------------------------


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
    """IN-07：把建议应用到目标计划（**跨域命令，先受理后生效**）。

    ## 为什么不在这里写 ``applied=1``

    改计划的是 plan 模块。路由拿不到 plan 的确认结果，
    在这里置 ``applied`` 就是「假装成功」——用户会以为计划已改。
    所以只返回 202 + ``applied=false``，由 plan 侧确认后回写。

    ## 也不能只是「返回 202 什么也不做」

    上一版就是那样：校验 ``If-Match``、返回一句「已受理」，**函数体里
    没有任何写库、没有 outbox**。用户看到「已受理」，plan 侧却永远收不到。
    现在这里做两件真事（同本域 UoW，一起提交）：

    1. **建本域 run**（``insight.suggestion.apply``）：``status_url`` /
       ``events_url`` 指向它，客户端能查到真实的 ``queued`` 进度，
       而不是一个不存在的地址。
    2. **写 Outbox 事件**（``insight.suggestion.apply.requested``，
       destination=``plan``）：跨域命令先落库、可重投，不靠「请求成功」
       这种口头承诺。

    `03` §4 把落地动作归 plan 的 ``apply_suggestion``；本接口只负责
    **把命令可靠地交出去**，并如实报 ``applied=false``。plan 侧处理器
    目前还不在本仓（与 ``plan.export.requested`` → asset 同一处境），
    所以这里**不假装已应用**，也不假装已生效。

    ``If-Match`` 承载建议自身的 ``revision``，用于检测
    「用户看到的建议」与「现在库里的是否同一版」。
    """
    from sqlalchemy import text

    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("plan_manage")
    command_id = _command_id(body.command_id, idempotency_key)
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        row = (
            await db.execute(
                text(
                    "SELECT suggestion_id, report_id, status, applied, revision,"
                    " target_plan_revision"
                    "  FROM insight_iteration_suggestion"
                    " WHERE tenant_id = :t AND suggestion_id = :s LIMIT 1"
                ),
                {"t": scope.tenant_id, "s": suggestion_id},
            )
        ).mappings().first()
        if not row:
            raise NotFoundError(message="建议不存在")
        await db.commit()

    if int(row["applied"]) == 1:
        # 重放：已应用的命令再打一次，返回真实状态而不是再受理一次
        response.status_code = 200
        return ApplyView(
            suggestion_id=suggestion_id,
            status=str(row["status"]),
            accepted=False,
            applied=True,
            command_id=command_id,
            note="该建议此前已应用，未重复提交",
        )
    if str(row["status"]) not in {"draft", "ready"}:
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
            raise ValidationError(
                message="建议已被修改，请刷新后重试",
                reason=ReasonCode.REVISION_CONFLICT,
                http_status=409,
            )

    # ---- 真受理：建 run + 写 Outbox（同本域 UoW，一起提交）----
    #
    # 两条都落库之后，这条 202 才不是空的：客户端能从 ``status_url``
    # 查到真实 ``queued`` 的 run；跨域命令在 outbox 里可重投。
    runs = WorkflowRunRepository("insight")
    outbox = OutboxRepository("insight")
    target_plan_id = body.target_plan_id
    expected_plan_revision = body.expected_plan_revision

    async with session_scope(state.engine) as db:
        run = await runs.start(
            db,
            tenant_id=scope.tenant_id,
            run_type="insight.suggestion.apply",
            aggregate_type="insight_suggestion",
            aggregate_id=suggestion_id,
            aggregate_revision=max(int(row["revision"]), 1),
            # run 的 command_id 列宽 150；派生自请求的稳定命令键
            command_id=f"run:{command_id}"[:150],
            input_payload={
                "suggestion_id": suggestion_id,
                "report_id": None if row["report_id"] is None else str(row["report_id"]),
                "suggestion_revision": int(row["revision"]),
                "target_plan_id": target_plan_id,
                "expected_plan_revision": int(expected_plan_revision),
            },
            max_steps=8,
            # 应用建议是纯写库动作（不调供应商），给最小非零 token 占位
            max_tokens=1,
            max_cost=Decimal("0"),
            workspace_id=scope.workspace_id,
            library_id=scope.library_id,
            business_node_id=scope.library_id,
        )

        if run["created"]:
            await outbox.append(
                db,
                aggregate_type="insight_suggestion",
                aggregate_id=suggestion_id,
                aggregate_revision=max(int(row["revision"]), 1),
                event_type="insight.suggestion.apply.requested",
                payload={
                    "suggestion_id": suggestion_id,
                    "suggestion_revision": int(row["revision"]),
                    "report_id": None
                    if row["report_id"] is None
                    else str(row["report_id"]),
                    "target_plan_id": target_plan_id,
                    "expected_plan_revision": int(expected_plan_revision),
                    "run_id": str(run["run_id"]),
                    "command_id": command_id,
                },
                destination="plan",
                tenant_id=scope.tenant_id,
                workspace_id=scope.workspace_id,
                library_id=scope.library_id,
                business_node_id=scope.library_id,
            )
        await db.commit()

    if not run["created"]:
        # 幂等命中：同一命令重复提交，返回**同一个 run**（不再写第二条事件）
        response.status_code = 200

    return ApplyView(
        suggestion_id=suggestion_id,
        status="applying",
        accepted=True,
        applied=False,
        command_id=command_id,
        note=(
            f"已受理：命令已入队并写入 plan 域事件箱，将把建议应用到计划 "
            f"{target_plan_id}（预期 revision {expected_plan_revision}）；"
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
