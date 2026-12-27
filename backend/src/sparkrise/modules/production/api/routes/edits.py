"""编辑版本路由（`PR-04`~`PR-09`）。

| ID | 方法/路径 | 实现 |
| --- | --- | --- |
| PR-04 | ``POST /api/v1/production/edit-versions`` | ✅ 201 |
| PR-05 | ``GET/PATCH /api/v1/production/edit-versions/{edit_id}`` | ✅ |
| PR-06 | ``POST /edit-versions/{edit_id}/confirmation-requests`` | ✅ 202 |
| PR-07 | ``POST /edit-versions/{edit_id}/shot-regeneration-requests`` | ✅ 202 |
| PR-08 | ``POST /edit-versions/{edit_id}/audio-generation-requests`` | ✅ 202 |
| PR-09 | ``GET /api/v1/production/edit-versions`` | ✅ 游标 |

## GET 从不自动新建版本

`03` 三处都写了这句（PR-04「明确创建；GET从不自动新建」、PR-09
「不因查询自动创建版本」）。原因很实际：编辑页会反复轮询，
若 GET 顺手落一个版本，版本号会随轮询暴涨，``timeline_hash`` 也会被
「刚建的空版本」冲掉，用户会看到内容莫名变空。

## 子 run 为什么不覆盖父编辑

镜头重生成 / 音频重生成都是**新子 run**，结果回来时按
``parent_edit_revision`` / ``expected_revision`` 与当前编辑比对；
不一致就**不应用**（`03`：「失败保旧画面」「不覆盖并发修改」）。
路由层负责把这两个版本号固定进 run 的输入，应用动作留给 worker。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from sparkrise.common.auth.capabilities import Capability
from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    NotFoundError,
    PolicyNotConfiguredError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.common.contracts.run_refs import run_links
from sparkrise.common.db import session_scope
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.production.api.routes.shared import (
    as_int,
    current_scope,
    decode_cursor,
    encode_cursor,
    engine_of,
    if_match_revision,
    idempotency_key,
)
from sparkrise.modules.production.infrastructure.persistence.repositories import (
    EditVersionRepository,
    GenerateTaskRepository,
    RegenShotRepository,
)

router = APIRouter(prefix="/api/v1/production", tags=["production"])

#: 单 run 的执行上限（运营常量）
RUN_MAX_STEPS = 6
RUN_MAX_TOKENS = 60_000


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------


class CreateEditVersionRequest(BaseModel):
    """`PR-04`：明确创建编辑版本（``parent_edit_id`` 构成草稿链）。"""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1, max_length=150)
    parent_edit_id: str | None = Field(default=None, max_length=150)
    edited_script: str | None = None
    replaced_clips: list[Any] = Field(default_factory=list)
    subtitles: list[Any] = Field(default_factory=list)
    tracks: list[Any] = Field(default_factory=list)
    style_params: dict[str, Any] = Field(default_factory=dict)
    voice: str | None = Field(default=None, max_length=512)
    bgm: str | None = Field(default=None, max_length=512)
    timeline_schema_version: str = Field(default="v1", max_length=64)
    source_snapshot: dict[str, Any] = Field(default_factory=dict)
    command_id: str | None = Field(default=None, max_length=1024)


class EditVersionView(BaseModel):
    """编辑版本白名单。``timeline_hash`` 暴露是因为前端要用它判断
    「我这版时间轴和服务端是否一致」。"""

    model_config = ConfigDict(extra="forbid")

    edit_id: str
    task_id: str
    version_no: int
    status: str
    is_draft: bool
    edited_script: str | None
    tracks: list[Any]
    style_params: dict[str, Any]
    subtitles: list[Any]
    voice: str | None
    bgm: str | None
    timeline_hash: str | None
    parent_edit_id: str | None
    artifact_id: str | None
    has_output: bool
    revision: RevisionInt
    created_at: datetime
    updated_at: datetime


class UpdateEditVersionRequest(BaseModel):
    """`PR-05` PATCH：Timeline JSON（轨道/样式/字幕同一次 CAS）。"""

    model_config = ConfigDict(extra="forbid")

    tracks: list[Any] | None = None
    style_params: dict[str, Any] | None = None
    subtitles: list[Any] | None = None


class ConfirmationRequest(BaseModel):
    """`PR-06`：固定版本 + 输入 hash，受控渲染/审核/登记 run。"""

    model_config = ConfigDict(extra="forbid")

    input_hash: str = Field(min_length=1, max_length=128)
    command_id: str | None = Field(default=None, max_length=1024)


class ShotRegenRequest(BaseModel):
    """`PR-07`：镜头重生成（**未配置动作定价不发供应商请求**）。"""

    model_config = ConfigDict(extra="forbid")

    shot_id: str = Field(min_length=1, max_length=150)
    parent_edit_revision: RevisionInt = Field(ge=1)
    regen_prompt: str | None = Field(default=None, max_length=8000)
    model_version_id: str | None = Field(default=None, max_length=150)
    pricing_policy_id: str | None = Field(default=None, max_length=150)
    quoted_points: int = Field(default=0, ge=0)
    command_id: str | None = Field(default=None, max_length=1024)


class AudioRegenRequest(BaseModel):
    """`PR-08`：音频重生成（voice / bgm 独立子 run + 真实计价）。"""

    model_config = ConfigDict(extra="forbid")

    kind: str = Field(pattern="^(voice|bgm)$")
    expected_revision: RevisionInt = Field(ge=1)
    voice: str | None = Field(default=None, max_length=512)
    bgm: str | None = Field(default=None, max_length=512)
    pricing_policy_id: str | None = Field(default=None, max_length=150)
    quoted_points: int = Field(default=0, ge=0)
    command_id: str | None = Field(default=None, max_length=1024)


class RunAccepted(BaseModel):
    """子 run 已受理（202）。**不代表画面/音频已更新。**

    ``status_url`` / ``events_url`` 由服务端给（`03` §11）：渲染是否完成
    只能问 run，不能由前端拼路径。
    """

    model_config = ConfigDict(extra="forbid")

    edit_id: str
    run_id: str
    run_type: str
    status: str
    accepted: bool
    note: str
    owner_service: str
    status_url: str
    events_url: str


class EditVersionSummary(BaseModel):
    """`PR-09`：同范围编辑版本列表（供对比/恢复）。"""

    model_config = ConfigDict(extra="forbid")

    edit_id: str
    task_id: str
    version_no: int
    status: str
    is_draft: bool
    parent_edit_id: str | None
    timeline_hash: str | None
    artifact_id: str | None
    created_at: datetime


class EditVersionListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[EditVersionSummary]
    next_cursor: str | None


# ---------------------------------------------------------------------------
# PR-04 建编辑版本
# ---------------------------------------------------------------------------


@router.post("/edit-versions", response_model=EditVersionView, status_code=201)
async def create_edit_version(
    body: CreateEditVersionRequest, request: Request, response: Response
) -> EditVersionView:
    """`PR-04`：**明确创建**编辑版本。

    ``version_no`` 在同一 task 内递增（仓储负责）。
    ``parent_edit_id`` 指向基于哪个版本，构成草稿链——
    没有它，用户改回来时无法表达「我基于 v3 改的」，
    只能挂在最新版上，历史对比就断了。
    """
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    idempotency_key(request, body.command_id)

    tasks = GenerateTaskRepository()
    edits = EditVersionRepository()

    async with session_scope(engine_of(request)) as db:
        task = await tasks.get(db, tenant_id=scope.tenant_id, task_id=body.task_id)
        if task is None:
            raise NotFoundError(message="生成任务不存在")
        if body.parent_edit_id is not None:
            parent = await _edit_row(
                db, tenant_id=scope.tenant_id, edit_id=body.parent_edit_id
            )
            if parent is None or str(parent["task_id"]) != body.task_id:
                raise ValidationError(
                    message="parent_edit_id 不属于该任务",
                    reason=ReasonCode.VALIDATION_FAILED,
                )

        # 品牌禁用词统一校验（53 §11.1）：编辑脚本/字幕命中品牌禁用词 → 422 E2002
        brand_rule = _brand_rule_of(request)
        for text, field in (
            (body.edited_script, "edited_script"),
            *((s, "subtitles") for s in (body.subtitles or [])),
        ):
            if text:
                await brand_rule.check_banned_words(
                    tenant_id=scope.tenant_id,
                    library_id=str(task["library_id"]),
                    business_node_id=str(task["business_node_id"]),
                    text=text,
                    field=field,
                )

        created = await edits.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=str(task["workspace_id"]),
            library_id=str(task["library_id"]),
            business_node_id=str(task["business_node_id"]),
            task_id=body.task_id,
            edited_script=body.edited_script,
            replaced_clips=body.replaced_clips,
            subtitles=body.subtitles,
            voice=body.voice,
            bgm=body.bgm,
            tracks=body.tracks,
            style_params=body.style_params,
            is_draft=True,
            parent_edit_id=body.parent_edit_id,
            timeline_schema_version=body.timeline_schema_version,
            source_snapshot=body.source_snapshot,
        )
        row = await _edit_row(
            db, tenant_id=scope.tenant_id, edit_id=str(created["edit_id"])
        )
        await db.commit()

    if row is None:
        raise NotFoundError(message="编辑版本创建后读不到")
    return _edit_view(row)


# ---------------------------------------------------------------------------
# PR-05 读 / 存草稿
# ---------------------------------------------------------------------------


@router.get("/edit-versions/{edit_id}", response_model=EditVersionView)
async def get_edit_version(edit_id: str, request: Request) -> EditVersionView:
    """`PR-05` GET：读一个编辑版本（**不自动创建**）。"""
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    async with session_scope(engine_of(request)) as db:
        row = await _edit_row(db, tenant_id=scope.tenant_id, edit_id=edit_id)
        await db.commit()
    if row is None:
        raise NotFoundError(message="编辑版本不存在")
    return _edit_view(row)


@router.patch("/edit-versions/{edit_id}", response_model=EditVersionView)
async def update_edit_version(
    edit_id: str, body: UpdateEditVersionRequest, request: Request
) -> EditVersionView:
    """`PR-05` PATCH：存草稿（``If-Match`` 必带）。

    ``tracks``/``style_params``/``subtitles`` **同一次 CAS 写入**：
    拆成三个接口会让「轨道改了但字幕没改」的中间态被渲染出来，
    并且 ``timeline_hash`` 会与三者的真实组合不一致。
    """
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    expected = if_match_revision(request)
    if body.tracks is None and body.style_params is None and body.subtitles is None:
        raise ValidationError(
            message="没有要修改的字段", reason=ReasonCode.VALIDATION_FAILED
        )

    edits = EditVersionRepository()
    async with session_scope(engine_of(request)) as db:
        row = await _edit_row(db, tenant_id=scope.tenant_id, edit_id=edit_id)
        if row is None:
            raise NotFoundError(message="编辑版本不存在")
        await edits.update_timeline(
            db,
            tenant_id=scope.tenant_id,
            edit_id=edit_id,
            expected_revision=expected,
            tracks=body.tracks,
            style_params=body.style_params,
            subtitles=body.subtitles,
        )
        updated = await _edit_row(db, tenant_id=scope.tenant_id, edit_id=edit_id)
        await db.commit()
    if updated is None:
        raise NotFoundError(message="编辑版本不存在")
    return _edit_view(updated)


# ---------------------------------------------------------------------------
# PR-06 确认（受控渲染）
# ---------------------------------------------------------------------------


@router.post(
    "/edit-versions/{edit_id}/confirmation-requests",
    response_model=RunAccepted,
    status_code=202,
)
async def confirm_edit_version(
    edit_id: str, body: ConfirmationRequest, request: Request, response: Response
) -> RunAccepted:
    """`PR-06`：固定版本 → 受控渲染/审核/登记 run（202）。

    ## 为什么要 ``input_hash``

    确认的是「这一份时间轴 + 样式 + 字幕」，不是「这个版本号」。
    版本号一样也可能内容被改过（同版本 PATCH 会把 ``revision`` 推高但
    ``version_no`` 不变）。把 ``input_hash`` 固定进 run 输入，
    worker 渲染前能再核对一次。

    ## ``render_run_id`` 落库

    ``production_edit_version.render_run_id`` 有外键指向 run，
    所以这一步同时把编辑打到 ``rendering`` 并登记 run——
    之后「谁在渲染」有据可查。
    """
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    key = idempotency_key(request, body.command_id)
    expected = if_match_revision(request)

    # BUG-07（66 §24.2）：本 run_type 还没有执行器时**受理前就拒绝**，
    # 不能先建 run 再让它在「没人执行」的队列里滞留（建了 run 也永远不会
    # 完成，状态停在 running，前端误以为在渲染）。
    _reject_if_no_executor("production.render_confirm")

    runs = WorkflowRunRepository("production")
    async with session_scope(engine_of(request)) as db:
        row = await _edit_row(db, tenant_id=scope.tenant_id, edit_id=edit_id)
        if row is None:
            raise NotFoundError(message="编辑版本不存在")
        if row["workspace_id"] != scope.workspace_id or row["library_id"] != scope.library_id:
            raise NotFoundError(message="编辑版本不存在")
        timeline_hash = bytes(row["timeline_hash"] or b"").hex()
        if not timeline_hash or timeline_hash != body.input_hash:
            raise ConflictError(message="时间轴已变化，请重新确认", reason=ReasonCode.REVISION_CONFLICT)
        if str(row["status"]) not in {"editing", "rendering"}:
            raise ConflictError(
                message=f"当前状态 {row['status']} 不能确认渲染",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        run = await runs.start(
            db,
            tenant_id=scope.tenant_id,
            run_type="production.render_confirm",
            aggregate_type="edit_version",
            aggregate_id=edit_id,
            aggregate_revision=expected,
            command_id=key,
            input_payload={
                "edit_id": edit_id,
                "task_id": str(row["task_id"]),
                "input_hash": body.input_hash,
                "timeline_hash": timeline_hash,
                "edit_revision": expected,
            },
            scope_snapshot={"timeline_hash": timeline_hash, "task_id": str(row["task_id"])},
            max_steps=RUN_MAX_STEPS,
            max_tokens=1,
            max_cost=_zero(),
            workspace_id=str(row["workspace_id"]),
            library_id=str(row["library_id"]),
            business_node_id=str(row["business_node_id"]),
        )
        if not run["created"]:
            await db.commit()
            response.status_code = 200
            return RunAccepted(
                edit_id=edit_id,
                run_id=str(run["run_id"]),
                run_type="production.render_confirm",
                status=str(run["status"]),
                accepted=True,
                note="幂等命中：返回已受理的同一渲染 run",
                **run_links("production", str(run["run_id"])),
            )

        result = await db.execute(
            text(
                "UPDATE production_edit_version"
                "   SET render_run_id = :rid, status = 'rendering',"
                "       updated_at = :now, revision = revision + 1"
                " WHERE tenant_id = :t AND edit_id = :eid AND revision = :rev"
                "   AND status = 'editing'"
            ),
            {
                "rid": str(run["run_id"]),
                "now": _now(),
                "t": scope.tenant_id,
                "eid": edit_id,
                "rev": expected,
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="编辑版本已被修改，请刷新后重试",
                reason=ReasonCode.REVISION_CONFLICT,
            )
        await db.commit()

    return RunAccepted(
        edit_id=edit_id,
        run_id=str(run["run_id"]),
        run_type="production.render_confirm",
        status=str(run["status"]),
        accepted=True,
        note="渲染已受理；审核通过后才登记为正式版本",
        **run_links("production", str(run["run_id"])),
    )


# ---------------------------------------------------------------------------
# PR-07 镜头重生成
# ---------------------------------------------------------------------------


@router.post(
    "/edit-versions/{edit_id}/shot-regeneration-requests",
    response_model=RunAccepted,
    status_code=202,
)
async def request_shot_regeneration(
    edit_id: str, body: ShotRegenRequest, request: Request, response: Response
) -> RunAccepted:
    """`PR-07`：单镜头重生成（新子 run，**失败保旧画面**）。

    ## 未配置动作定价 → 不发供应商请求

    `03` 原文「未配置动作定价不发供应商请求」。所以缺
    ``pricing_policy_id`` / ``quoted_points<=0`` 时直接 **503 E0011**，
    而不是「先发请求再算钱」——先发就是替客户花钱。

    ## 绑定 ``parent_edit_revision``

    结果回来时与编辑当前 ``revision`` 比对；不一致就丢弃结果
    （旧画面保留），这是「不覆盖并发修改」的落地。
    """
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    key = idempotency_key(request, body.command_id)
    _require_priced(body.pricing_policy_id, body.quoted_points, "镜头重生成")

    runs = WorkflowRunRepository("production")
    regens = RegenShotRepository()

    async with session_scope(engine_of(request)) as db:
        row = await _edit_row(db, tenant_id=scope.tenant_id, edit_id=edit_id)
        if row is None:
            raise NotFoundError(message="编辑版本不存在")
        if body.parent_edit_revision > as_int(row["revision"], 1):
            raise ConflictError(
                message="父编辑版本不存在（revision 超当前值）",
                reason=ReasonCode.REVISION_CONFLICT,
            )

        run = await runs.start(
            db,
            tenant_id=scope.tenant_id,
            run_type="production.regen_shot",
            aggregate_type="edit_version",
            aggregate_id=edit_id,
            aggregate_revision=body.parent_edit_revision,
            command_id=key,
            input_payload={
                "edit_id": edit_id,
                "shot_id": body.shot_id,
                "parent_edit_revision": body.parent_edit_revision,
                "regen_prompt": body.regen_prompt,
                "model_version_id": body.model_version_id,
                "pricing_policy_id": body.pricing_policy_id,
                "quoted_points": body.quoted_points,
            },
            max_steps=RUN_MAX_STEPS,
            max_tokens=RUN_MAX_TOKENS,
            max_cost=_zero(),
            workspace_id=str(row["workspace_id"]),
            library_id=str(row["library_id"]),
            business_node_id=str(row["business_node_id"]),
        )
        if not run["created"]:
            await db.commit()
            response.status_code = 200
            return RunAccepted(
                edit_id=edit_id,
                run_id=str(run["run_id"]),
                run_type="production.regen_shot",
                status=str(run["status"]),
                accepted=True,
                note="幂等命中：返回已受理的同一重生成 run",
                **run_links("production", str(run["run_id"])),
            )

        await regens.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=str(row["workspace_id"]),
            library_id=str(row["library_id"]),
            business_node_id=str(row["business_node_id"]),
            edit_id=edit_id,
            shot_id=body.shot_id,
            parent_edit_revision=body.parent_edit_revision,
            workflow_run_id=str(run["run_id"]),
            regen_prompt=body.regen_prompt,
            model_version_id=body.model_version_id,
        )
        await db.commit()

    return RunAccepted(
        edit_id=edit_id,
        run_id=str(run["run_id"]),
        run_type="production.regen_shot",
        status=str(run["status"]),
        accepted=True,
        note="镜头重生成已受理；失败时保留原画面，不替换整版",
        **run_links("production", str(run["run_id"])),
    )


# ---------------------------------------------------------------------------
# PR-08 音频重生成
# ---------------------------------------------------------------------------


@router.post(
    "/edit-versions/{edit_id}/audio-generation-requests",
    response_model=RunAccepted,
    status_code=202,
)
async def request_audio_generation(
    edit_id: str, body: AudioRegenRequest, request: Request, response: Response
) -> RunAccepted:
    """`PR-08`：音频重生成（独立子 run + 真实计价）。

    ## ``expected_revision`` 是应用闸门

    音频生成是异步的，回来时编辑可能已被改过。把提交时的
    ``expected_revision`` 固定进 run 输入，worker 应用前比对——
    不一致就不应用（`03`：「不覆盖并发修改」）。

    ## 未知先查单

    「未知先查单」指对账：报价未知/未配置时先查计费单，**不猜 0**。
    路由层能做的就是把缺价直接拒掉（503），把
    ``quoted_points`` 原样带进 run 让 worker 对账。
    """
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    key = idempotency_key(request, body.command_id)
    _require_priced(body.pricing_policy_id, body.quoted_points, "音频重生成")

    runs = WorkflowRunRepository("production")
    async with session_scope(engine_of(request)) as db:
        row = await _edit_row(db, tenant_id=scope.tenant_id, edit_id=edit_id)
        if row is None:
            raise NotFoundError(message="编辑版本不存在")
        current = as_int(row["revision"], 1)
        if body.expected_revision != current:
            raise ConflictError(
                message="编辑版本已变化，请刷新后重试",
                reason=ReasonCode.REVISION_CONFLICT,
            )

        run = await runs.start(
            db,
            tenant_id=scope.tenant_id,
            run_type="production.audio_generate",
            aggregate_type="edit_version",
            aggregate_id=edit_id,
            aggregate_revision=body.expected_revision,
            command_id=key,
            input_payload={
                "edit_id": edit_id,
                "kind": body.kind,
                "voice": body.voice,
                "bgm": body.bgm,
                "expected_revision": body.expected_revision,
                "pricing_policy_id": body.pricing_policy_id,
                "quoted_points": body.quoted_points,
            },
            max_steps=RUN_MAX_STEPS,
            max_tokens=RUN_MAX_TOKENS,
            max_cost=_zero(),
            workspace_id=str(row["workspace_id"]),
            library_id=str(row["library_id"]),
            business_node_id=str(row["business_node_id"]),
        )
        if not run["created"]:
            await db.commit()
            response.status_code = 200
            return RunAccepted(
                edit_id=edit_id,
                run_id=str(run["run_id"]),
                run_type="production.audio_generate",
                status=str(run["status"]),
                accepted=True,
                note="幂等命中：返回已受理的同一音频 run",
                **run_links("production", str(run["run_id"])),
            )
        await db.commit()

    return RunAccepted(
        edit_id=edit_id,
        run_id=str(run["run_id"]),
        run_type="production.audio_generate",
        status=str(run["status"]),
        accepted=True,
        note=f"{body.kind} 音频重生成已受理；完成后按原 edit revision 应用",
        **run_links("production", str(run["run_id"])),
    )


# ---------------------------------------------------------------------------
# PR-09 编辑版本列表
# ---------------------------------------------------------------------------


@router.get("/edit-versions", response_model=EditVersionListResponse)
async def list_edit_versions(
    request: Request,
    task_id: str | None = Query(default=None, max_length=150),
    artifact_id: str | None = Query(default=None, max_length=150),
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=50, ge=1, le=200),
) -> EditVersionListResponse:
    """`PR-09`：同范围编辑版本列表（对比/恢复用）。

    ``task_id`` 或 ``artifact_id`` **至少给一个**：不给就等于「查全租户
    所有编辑版本」，既慢又没有意义（前端永远按一个成片看历史）。
    """
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    if not task_id and not artifact_id:
        raise ValidationError(
            message="必须提供 task_id 或 artifact_id",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    where = ["tenant_id = :t"]
    params: dict[str, Any] = {"t": scope.tenant_id, "lim": limit + 1}
    if task_id:
        where.append("task_id = :tid")
        params["tid"] = task_id
    if artifact_id:
        where.append("artifact_id = :aid")
        params["aid"] = artifact_id
    decoded = decode_cursor(cursor)
    if decoded is not None:
        where.append(
            "(created_at < :c_at OR (created_at = :c_at AND edit_id < :c_id))"
        )
        params["c_at"] = decoded[0]
        params["c_id"] = decoded[1]

    async with session_scope(engine_of(request)) as db:
        rows = (
            await db.execute(
                text(
                    "SELECT edit_id, task_id, version_no, status, is_draft,"
                    " parent_edit_id, timeline_hash, artifact_id, created_at"
                    "  FROM production_edit_version"
                    f" WHERE {' AND '.join(where)}"
                    " ORDER BY created_at DESC, edit_id DESC LIMIT :lim"
                ),
                params,
            )
        ).mappings().all()
        await db.commit()

    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = (
        encode_cursor(page[-1]["created_at"], str(page[-1]["edit_id"]))
        if has_more and page
        else None
    )
    return EditVersionListResponse(
        items=[
            EditVersionSummary(
                edit_id=str(r["edit_id"]),
                task_id=str(r["task_id"]),
                version_no=as_int(r["version_no"], 1),
                status=str(r["status"]),
                is_draft=bool(as_int(r["is_draft"])),
                parent_edit_id=r["parent_edit_id"],
                timeline_hash=(
                    bytes(r["timeline_hash"]).hex() if r["timeline_hash"] else None
                ),
                artifact_id=r["artifact_id"],
                created_at=r["created_at"],
            )
            for r in page
        ],
        next_cursor=next_cursor,
    )


# ---------------------------------------------------------------------------
# 内部
# ---------------------------------------------------------------------------


def _brand_rule_of(request: Request) -> Any:
    """取 ``app/ports.py`` 装配的品牌禁用词检查端口（asset 域发布）。"""
    state = getattr(request.app.state, "sr", None)
    ports = getattr(state, "ports", None)
    port = getattr(ports, "brand_rule", None) if ports is not None else None
    if port is None:
        raise DependencyUnavailableError(
            message="跨模块品牌规则端口未装配（DB 未就绪或装配失败），禁用词校验不可用",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )
    return port


async def _edit_row(db, *, tenant_id: str, edit_id: str) -> dict[str, Any] | None:
    """读编辑版本（仓储只有 create/update/mark_ready/list，没有 get）。

    **只读本模块表**（``production_edit_version``），不跨模块。
    """
    row = (
        await db.execute(
            text(
                "SELECT tenant_id, workspace_id, library_id, edit_id, task_id,"
                " version_no, edited_script, replaced_clips, subtitles, voice, bgm,"
                " tracks, style_params, status, is_draft, output_key, created_at,"
                " updated_at, revision, parent_edit_id, timeline_schema_version,"
                " timeline_hash, artifact_id, business_node_id"
                "  FROM production_edit_version"
                " WHERE tenant_id = :t AND edit_id = :eid LIMIT 1"
            ),
            {"t": tenant_id, "eid": edit_id},
        )
    ).mappings().first()
    if not row:
        return None
    return dict(row)


def _json_list(raw: Any) -> list[Any]:
    import json

    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        return list(raw)
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    try:
        value = json.loads(raw)
    except Exception:  # noqa: BLE001
        return []
    return value if isinstance(value, list) else []


def _json_dict(raw: Any) -> dict[str, Any]:
    import json

    if raw is None:
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    try:
        value = json.loads(raw)
    except Exception:  # noqa: BLE001
        return {}
    return value if isinstance(value, dict) else {}


def _edit_view(row: dict[str, Any]) -> EditVersionView:
    return EditVersionView(
        edit_id=str(row["edit_id"]),
        task_id=str(row["task_id"]),
        version_no=as_int(row["version_no"], 1),
        status=str(row["status"]),
        is_draft=bool(as_int(row["is_draft"])),
        edited_script=row.get("edited_script"),
        tracks=_json_list(row.get("tracks")),
        style_params=_json_dict(row.get("style_params")),
        subtitles=_json_list(row.get("subtitles")),
        voice=row.get("voice") or None,
        bgm=row.get("bgm") or None,
        timeline_hash=(
            bytes(row["timeline_hash"]).hex() if row.get("timeline_hash") else None
        ),
        parent_edit_id=row.get("parent_edit_id"),
        artifact_id=row.get("artifact_id"),
        has_output=bool(row.get("output_key")),
        revision=as_int(row["revision"], 1),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _require_priced(policy_id: str | None, points: int, what: str) -> None:
    """动作定价必须存在，否则拒绝发供应商请求（503 E0011）。"""
    if not policy_id or points <= 0:
        raise PolicyNotConfiguredError(
            message=f"{what}未配置动作定价，暂不发起供应商请求",
            reason=ReasonCode.POLICY_MISSING,
        )


def _reject_if_no_executor(run_type: str) -> None:
    """BUG-07：该 run_type 没有登记执行器 → 受理前 503 拒绝。

    不能先建 run 再让它滞留在「没人执行」的状态：run 永远 running，
    前端误以为在渲染。等执行器真正落地后自动放行（同一函数无需改）。
    """
    from sparkrise.common.contracts.errors import DependencyUnavailableError
    from sparkrise.runtime.task_handlers import RUN_EXECUTOR_MAP

    if ("production", run_type) not in RUN_EXECUTOR_MAP:
        raise DependencyUnavailableError(
            message=(
                f"该渲染操作暂不可用：执行器尚未上线，请联系运维开通后重试"
                f"（需要：{run_type} 的执行器）"
            ),
            reason=ReasonCode.NOT_IMPLEMENTED,
        )


def _now() -> datetime:
    from datetime import UTC

    from sparkrise.common.db import to_db_naive

    return to_db_naive(datetime.now(UTC))


def _zero():
    from decimal import Decimal

    return Decimal("0")
