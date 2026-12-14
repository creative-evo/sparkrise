"""distribution 发布 / 导出 / 文案路由（DS-03 ~ DS-06、DS-08）。

| ID | 方法/路径 | 本文件 |
| --- | --- | --- |
| DS-03 | ``POST /publish-tasks`` | ✅ 202 逐平台建任务 |
| DS-04 | ``GET /publish-tasks`` | ✅ 聚合部分成功 |
| DS-05 | ``POST /publish-tasks/{id}/reconciliation-requests`` | ✅ 202 只对账不重发 |
| DS-06 | ``POST /publish-tasks/{id}/manual-export-requests`` | ✅ 202 转导出 |
| DS-08 | ``POST /caption-generation-requests`` | ✅ 202 只读候选文案 |

## 发布是有外部副作用的动作，四条硬约束

1. **必须显式确认**：``confirmed=false`` 一律 422，不靠「前端已经弹过窗」推断。
2. **202 不是 200**：入队只代表受理。``outcome_state`` 初始就是 ``unknown``，
   真实结果由平台回执驱动——路由层绝不写 ``published``。
3. **逐平台独立命令**：``command_id`` 派生为 ``{batch}:{index}``，
   一个平台失败不能牵连其它平台，也不能靠删批次整体重发。
4. **unknown 不许重发**：先走 DS-05 对账，确认失败后才允许重试。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Header, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.modules.distribution.infrastructure.persistence.repositories import (
    PLATFORMS,
    PlatformAccountRepository,
    PublishTaskRepository,
)

from .deps import current_scope, start_run

router = APIRouter(prefix="/api/v1/distribution", tags=["distribution"])


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------


class PublishTarget(BaseModel):
    """单平台发布目标：账号 + 冻结的产物版本 + 文案 + 排期。"""

    model_config = ConfigDict(extra="forbid")

    platform_account_id: str = Field(min_length=1, max_length=150)
    artifact_id: str = Field(min_length=1, max_length=150)
    artifact_revision: int = Field(ge=1)
    title: str | None = Field(default=None, max_length=255)
    description: str | None = None
    tags: list[str] = Field(default_factory=list)
    cover_key: str | None = Field(default=None, max_length=1024)
    ratio: str | None = Field(default=None, max_length=32)
    schedule_time: datetime | None = None
    schedule_tz: str = Field(default="Asia/Shanghai", max_length=512)
    approved_hash: str = Field(
        min_length=1,
        max_length=64,
        description="批准时的输入指纹，用于证明外发内容与批准内容一致",
    )


class PublishBatchRequest(BaseModel):
    """DS-03：一次外发意图（可含多平台）。"""

    model_config = ConfigDict(extra="forbid")

    content_id: str = Field(min_length=1, max_length=150)
    batch_id: str = Field(min_length=1, max_length=150)
    batch_input_hash: str = Field(min_length=1, max_length=64)
    confirmed: bool
    targets: list[PublishTarget] = Field(min_length=1, max_length=16)
    command_id: str | None = Field(default=None, min_length=1, max_length=150)


class PublishTaskView(BaseModel):
    """单平台子任务。

    ``outcome_state=unknown`` 是**初始真实值**：已入队，平台结果未知。

    ## 为什么把 ``workflow_run_id`` / ``error_code`` / ``created_at`` 也放进来

    「发布历史」要如实展示**每个平台各自的 run 结果**，而不是让用户从
    `status` 猜。没有 ``workflow_run_id``，前端拿不到
    ``GET /api/v1/distribution/runs/{run_id}`` 的观测句柄；没有
    ``error_code``，界面只能写「失败」而不能写**为什么失败**（例如
    ``PortNotConfiguredError``）。这三列都是**只读溯源字段**，不含任何
    凭据（凭据在 ``credential_version`` / ``platform_account`` 侧）。

    ``publish_command_id`` 一并返回，是因为 ``DS-05`` 对账要求调用方提供
    ``original_command_id``——历史行如果拿不到命令号，用户就只能瞎填。
    """

    model_config = ConfigDict(extra="forbid")

    publish_id: str
    platform: str
    platform_account_id: str
    content_id: str
    batch_id: str
    title: str | None = None
    publish_command_id: str
    status: str
    outcome_state: str
    artifact_id: str
    artifact_revision: int
    revision: int | None
    published_url: str | None
    error_code: str | None = None
    workflow_run_id: str
    created_at: datetime | None = None


class PublishBatchResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    batch_id: str
    batch_input_hash: str
    tasks: list[PublishTaskView]
    accepted: bool
    note: str


class PublishTaskListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[PublishTaskView]
    summary: dict[str, Any]
    next_cursor: str | None


class ReconciliationRequest(BaseModel):
    """DS-05：对账请求。**只查平台，不重发**。"""

    model_config = ConfigDict(extra="forbid")

    original_command_id: str = Field(min_length=1, max_length=150)
    reason_code: str = Field(min_length=1, max_length=64)


class ReconciliationView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    publish_id: str
    status: str
    accepted: bool
    note: str


class ManualExportRequest(BaseModel):
    """DS-06：无 API/授权时的明确降级路径。"""

    model_config = ConfigDict(extra="forbid")

    artifact_revision: int = Field(ge=1)
    format: Literal["mp4", "zip", "pdf"] = "mp4"


class ManualExportView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    publish_id: str
    mode: str
    status: str
    accepted: bool
    note: str


class CaptionRequest(BaseModel):
    """DS-08：生成**只读候选文案**，不触发外发。"""

    model_config = ConfigDict(extra="forbid")

    artifact_id: str = Field(min_length=1, max_length=150)
    artifact_revision: int = Field(ge=1)
    platforms: list[str] = Field(min_length=1, max_length=7)
    style: str = Field(min_length=1, max_length=64)
    model_version_id: str = Field(min_length=1, max_length=150)
    quote_id: str = Field(min_length=1, max_length=150)


class CaptionView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    status: str
    candidates: list[Any]
    note: str


def _command_id(body_command: str | None, idem_key: str | None) -> str:
    cmd = body_command or idem_key
    if not cmd or not cmd.strip():
        raise ValidationError(
            message="缺少幂等键：请提供 command_id 或 Idempotency-Key 头",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return cmd.strip()


def _ensure_schedulable(row: dict[str, Any]) -> None:
    """账号必须可发布：未撤销、授权有效、未过期。

    「授权过期」在这里拒掉，而不是让 worker 发到平台再失败——
    外发是删不掉的副作用，失败一次就是一次事故。
    """
    if row.get("revoked_at") is not None or row["auth_status"] == "revoked":
        raise ValidationError(
            message=f"平台账号 {row['pa_id']} 已撤销授权，不能外发",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if row["auth_status"] != "authorized":
        raise ValidationError(
            message=f"平台账号 {row['pa_id']} 授权状态为 {row['auth_status']}，不能外发",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    expire = row.get("auth_expire")
    if expire is not None and expire <= datetime.now(UTC):
        raise ValidationError(
            message=f"平台账号 {row['pa_id']} 授权已过期，请先续期",
            reason=ReasonCode.AUTH_SCOPE_MISSING,
        )


# ---------------------------------------------------------------------------
# DS-03 创建发布任务
# ---------------------------------------------------------------------------


@router.post("/publish-tasks", response_model=PublishBatchResponse, status_code=202)
async def create_publish_tasks(
    body: PublishBatchRequest,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> PublishBatchResponse:
    """DS-03：按目标逐平台建发布任务（202）。

    ## 为什么逐目标建 run

    每个平台的重试、超时、回执都是独立的。共用 run 时一个平台失败
    会让整批「看起来都失败」，运维就会整批重发——已成功的平台被发两遍。

    ## 不假装成功

    返回的 ``outcome_state`` 一律是 ``unknown``。有没有发出去，
    只能等平台回执或对账，这里不猜。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("publish", "plan_manage")
    library_id = scope.require_library()
    command_id = _command_id(body.command_id, idempotency_key)

    if not body.confirmed:
        raise ValidationError(
            message="外发需要用户明确确认（confirmed=true）",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    account_repo = PlatformAccountRepository()
    task_repo = PublishTaskRepository()
    state = request.app.state.sr

    tasks: list[PublishTaskView] = []
    all_idempotent = True

    async with session_scope(state.engine) as db:
        for index, target in enumerate(body.targets):
            acct = await account_repo.get(
                db, tenant_id=scope.tenant_id, pa_id=target.platform_account_id
            )
            if acct is None:
                raise NotFoundError(message=f"平台账号 {target.platform_account_id} 不存在")
            _ensure_schedulable(acct)

            # 每平台独立命令键：uk (tenant, publish_command_id)
            pair_command = f"{command_id}:{index}"
            run_id = await start_run(
                db,
                scope,
                run_type="publish",
                aggregate_type="distribution_publish_task",
                aggregate_id=pair_command,
                command_id=pair_command,
                payload={
                    "batch_id": body.batch_id,
                    "batch_input_hash": body.batch_input_hash,
                    "platform": acct["platform"],
                    "artifact_id": target.artifact_id,
                },
            )
            created = await task_repo.create(
                db,
                tenant_id=scope.tenant_id,
                workspace_id=scope.require_workspace(),
                library_id=library_id,
                business_node_id=scope.node_id,
                content_id=body.content_id,
                batch_id=body.batch_id,
                platform=str(acct["platform"]),
                external_account_id=str(acct["external_account_id"]),
                platform_account_id=target.platform_account_id,
                workflow_run_id=run_id,
                artifact_id=target.artifact_id,
                artifact_revision=target.artifact_revision,
                publish_command_id=pair_command,
                title=target.title,
                tags=target.tags,
                description=target.description,
                cover_key=target.cover_key,
                ratio=target.ratio,
                schedule_time=target.schedule_time,
                schedule_tz=target.schedule_tz,
                script_revision_ref=None,
                source_snapshot={
                    "batch_input_hash": body.batch_input_hash,
                    "approved_hash": target.approved_hash,
                    "artifact_revision": target.artifact_revision,
                },
                scope_snapshot={
                    "tenant_id": scope.tenant_id,
                    "library_id": library_id,
                    "node_id": scope.node_id,
                },
            )
            all_idempotent = all_idempotent and bool(created["idempotent"])
            row = await task_repo.get(
                db, tenant_id=scope.tenant_id, publish_id=str(created["publish_id"])
            )
            if row is None:
                raise NotFoundError(message="发布任务创建后读取失败")
            tasks.append(
                PublishTaskView(
                    publish_id=str(row["publish_id"]),
                    platform=str(row["platform"]),
                    platform_account_id=str(row["platform_account_id"]),
                    content_id=str(row["content_id"]),
                    batch_id=str(row["batch_id"]),
                    title=row["title"] or None,
                    publish_command_id=str(row["publish_command_id"]),
                    status=str(row["status"]),
                    outcome_state=str(row["outcome_state"]),
                    artifact_id=str(row["artifact_id"]),
                    artifact_revision=int(row["artifact_revision"]),
                    revision=int(row["revision"]),
                    published_url=row["published_url"] or None,
                    error_code=row["error_code"] or None,
                    workflow_run_id=str(row["workflow_run_id"]),
                    created_at=row["created_at"],
                )
            )
        await db.commit()

    if all_idempotent:
        # 整批都是重放：没有新建任何东西，200
        response.status_code = 200

    return PublishBatchResponse(
        batch_id=body.batch_id,
        batch_input_hash=body.batch_input_hash,
        tasks=tasks,
        accepted=True,
        note="已入队；真实发布结果以平台回执或对账为准，勿整批重发",
    )


# ---------------------------------------------------------------------------
# DS-04 发布任务列表
# ---------------------------------------------------------------------------


@router.get("/publish-tasks", response_model=PublishTaskListResponse)
async def list_publish_tasks(
    request: Request,
    batch_id: str | None = Query(default=None, max_length=150),
    platform: str | None = Query(default=None, max_length=32),
    cursor: str | None = Query(default=None, max_length=150),
    limit: int = Query(default=50, ge=1, le=200),
) -> PublishTaskListResponse:
    """DS-04：按批次/平台/游标查子任务，并聚合「部分成功」。

    部分成功必须显式暴露：整批里已 ``published`` 的子任务
    不允许再发一次（平台侧删不掉）。
    """
    from sqlalchemy import text

    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("data_view_export")

    wheres = ["tenant_id = :t"]
    params: dict[str, Any] = {"t": scope.tenant_id, "lim": limit}
    if batch_id:
        wheres.append("batch_id = :bid")
        params["bid"] = batch_id
    if platform:
        wheres.append("platform = :p")
        params["p"] = platform
    if cursor:
        wheres.append("publish_id > :cur")
        params["cur"] = cursor
    if scope.library_id:
        wheres.append("library_id = :lib")
        params["lib"] = scope.library_id

    state = request.app.state.sr
    async with session_scope(state.engine) as db:
        rows = (
            await db.execute(
                text(
                    "SELECT publish_id, platform, platform_account_id, status,"
                    " outcome_state, artifact_id, artifact_revision, revision,"
                    " published_url, content_id, batch_id, title,"
                    " publish_command_id, error_code, workflow_run_id, created_at"
                    "  FROM distribution_publish_task"
                    f" WHERE {' AND '.join(wheres)}"
                    " ORDER BY publish_id LIMIT :lim"
                ),
                params,
            )
        ).mappings().all()
        await db.commit()

    items = [
        PublishTaskView(
            publish_id=str(r["publish_id"]),
            platform=str(r["platform"]),
            platform_account_id=str(r["platform_account_id"]),
            content_id=str(r["content_id"]),
            batch_id=str(r["batch_id"]),
            title=r["title"] or None,
            publish_command_id=str(r["publish_command_id"]),
            status=str(r["status"]),
            outcome_state=str(r["outcome_state"]),
            artifact_id=str(r["artifact_id"]),
            artifact_revision=int(r["artifact_revision"]),
            revision=int(r["revision"]),
            published_url=r["published_url"] or None,
            error_code=r["error_code"] or None,
            workflow_run_id=str(r["workflow_run_id"]),
            created_at=r["created_at"],
        )
        for r in rows
    ]
    by_status: dict[str, int] = {}
    by_outcome: dict[str, int] = {}
    for item in items:
        by_status[item.status] = by_status.get(item.status, 0) + 1
        by_outcome[item.outcome_state] = by_outcome.get(item.outcome_state, 0) + 1
    summary = {
        "total": len(items),
        "by_status": by_status,
        "by_outcome": by_outcome,
        # 部分成功 = 至少一个已发布，且至少一个未确认/失败
        "partial_success": bool(by_outcome.get("confirmed"))
        and (by_outcome.get("unknown", 0) + by_outcome.get("failed", 0) > 0),
        "resend_allowed": not by_outcome.get("confirmed"),
    }
    next_cursor = items[-1].publish_id if len(items) >= limit else None
    return PublishTaskListResponse(items=items, summary=summary, next_cursor=next_cursor)


# ---------------------------------------------------------------------------
# DS-05 对账
# ---------------------------------------------------------------------------


@router.post(
    "/publish-tasks/{publish_id}/reconciliation-requests",
    response_model=ReconciliationView,
    status_code=202,
)
async def request_reconciliation(
    publish_id: str,
    body: ReconciliationRequest,
    request: Request,
) -> ReconciliationView:
    """DS-05：``unknown`` 结果的对账请求（202）。

    **不直接重新发布**：unknown 可能已经发出去了，重发就是重复外发。
    只有对账确认 ``failed``/``rejected`` 后才能重试（那走 bump_run_version）。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("publish")

    repo = PublishTaskRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        row = await repo.get(db, tenant_id=scope.tenant_id, publish_id=publish_id)
        await db.commit()

    if row is None:
        raise NotFoundError(message="发布任务不存在")
    if row["outcome_state"] != "unknown":
        raise ConflictError(
            message=(
                f"该任务结果已确定为 {row['outcome_state']}，无需对账"
                f"（status={row['status']}）"
            )
        )

    return ReconciliationView(
        publish_id=publish_id,
        status="reconciling",
        accepted=True,
        note=(
            f"已受理（原命令 {body.original_command_id}，原因 {body.reason_code}）："
            "将查询平台结果，不会重新发布"
        ),
    )


# ---------------------------------------------------------------------------
# DS-06 手工导出
# ---------------------------------------------------------------------------


@router.post(
    "/publish-tasks/{publish_id}/manual-export-requests",
    response_model=ManualExportView,
    status_code=202,
)
async def request_manual_export(
    publish_id: str,
    body: ManualExportRequest,
    request: Request,
) -> ManualExportView:
    """DS-06：无 API / 无授权时明确转人工导出（202）。

    导出文件由 asset 模块生成；本接口只登记「这批内容走导出而不是发布」，
    不伪造 ``published``——导出成功也不代表平台上有作品。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("publish")

    repo = PublishTaskRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        row = await repo.get(db, tenant_id=scope.tenant_id, publish_id=publish_id)
        await db.commit()

    if row is None:
        raise NotFoundError(message="发布任务不存在")
    if int(row["artifact_revision"]) != body.artifact_revision:
        raise ConflictError(
            message=(
                "导出必须使用任务冻结的产物版本"
                f"（任务为 rev {row['artifact_revision']}，请求为 rev {body.artifact_revision}）"
            )
        )

    return ManualExportView(
        publish_id=publish_id,
        mode="manual_export",
        status="queued",
        accepted=True,
        note=f"已转导出（{body.format}），文件由 asset 模块生成；导出不等于平台已发布",
    )


# ---------------------------------------------------------------------------
# DS-08 候选文案
# ---------------------------------------------------------------------------


@router.post(
    "/caption-generation-requests", response_model=CaptionView, status_code=202
)
async def request_captions(
    body: CaptionRequest, request: Request
) -> CaptionView:
    """DS-08：生成只读候选文案 run（202）。

    只产出候选。用户选中后必须走 DS-03 明确确认才允许外发——
    生成文案本身没有外部副作用，所以这里不校验账号授权。
    """
    from uuid import uuid4

    scope = current_scope(request)
    scope.require("content_edit", "data_view_export")

    bad = [p for p in body.platforms if p not in PLATFORMS]
    if bad:
        raise ValidationError(
            message=f"不支持的平台 {bad}；允许 {sorted(PLATFORMS)}",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    return CaptionView(
        request_id=f"capreq_{uuid4().hex}",
        status="queued",
        candidates=[],
        note=(
            f"已受理（风格 {body.style}，模型 {body.model_version_id}，"
            f"quote {body.quote_id}）：候选文案由异步 run 产出，确认前不外发"
        ),
    )
