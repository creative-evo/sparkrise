"""产物与导出路由（`AS-24` ~ `AS-29`）。

| ID | 方法/路径 | 实现 |
| --- | --- | --- |
| AS-24 | ``POST /api/v1/asset/asset-transfer-requests`` | ✅ |
| AS-25 | ``GET /api/v1/asset/artifacts`` | ✅ |
| AS-26 | ``GET /api/v1/asset/artifacts/{artifact_id}`` | ✅ |
| AS-26 | ``PATCH /api/v1/asset/artifacts/{artifact_id}`` | ✅（归档 / 软删元数据） |
| AS-27 | ``POST /api/v1/asset/download-grants`` | ⚠️ 503（缺对象存储签名器） |
| AS-28 | ``POST /api/v1/asset/export-requests`` | ✅（202，未完成不报成功） |
| AS-29 | ``POST /api/v1/asset/preview-3d-requests`` | ⚠️ 503（缺受控预览执行器） |

## 产物库为什么不由生产域写最终元数据

`AS-25` 原文「不重复由生产域写最终对象元数据」。生产者只登记
``object_id`` 与溯源信息（哪个服务、哪次 run、哪次 attempt、什么租约），
最终元数据归 asset。两边都写会导致同一份产物有两种互相矛盾的身份。

## 导出「未完成不报成功」

`AS-28` 原文。导出要渲染、打包、传对象存储，可能耗时数十秒。
所以建记录时 ``status='pending'``、返回 **202**，真实状态由导出 run 推进。
返回 200 + ``success`` 会让前端立刻下载到一个还不存在的文件。

## 下载授权为什么每次重新签名

`AS-27` 原文「每次重新授权和许可校验后签名，URL 不写业务表」。
签名 URL 是临时凭据：写进业务表就等于永久泄露（谁读到表谁就能下载）。
`common/observability/logging.py` 的脱敏白名单里专门列了 ``signed_url``，
说明这条约束在日志侧已经落地，只是签名器本身还没实现。
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.auth.capabilities import Capability
from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.common.db import session_scope
from sparkrise.common.storage import assert_owns_key
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.asset.api.routes.shared import (
    Page,
    current_scope,
    engine_of,
    idempotency_key,
    if_match_revision,
    not_implemented,
    resolve_library,
    storage_of,
    workspace_of,
)
from sparkrise.modules.asset.infrastructure.persistence.artifact_repository import (
    ArtifactRepository,
    ExportRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.knowledge_repository import (
    MigrationRecordRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.pagination import (
    filter_fingerprint,
)
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    LibraryRepository,
    ObjectManifestRepository,
)

router = APIRouter(prefix="/api/v1/asset", tags=["asset"])

#: 产物默认桶（`asset_artifact.file_key` 也可能落 asset 桶，按清单为准）
BUCKET_ASSET = "asset"


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------


class TransferRequest(BaseModel):
    """`AS-24`：素材迁移（复制或移动）。

    **只允许同 tenant**：跨租户搬素材是另一份合同的事，
    这里连目标租户都不出现在请求模型里。
    """

    model_config = ConfigDict(extra="forbid")

    business_node_id: str = Field(min_length=1, max_length=150)
    object_type: str = Field(min_length=1, max_length=32)
    object_id: str = Field(min_length=1, max_length=150)
    source_library_id: str = Field(min_length=1, max_length=150)
    target_library_id: str = Field(min_length=1, max_length=150)
    action: str = Field(default="move", pattern="^(copy|move)$")
    source_revision: RevisionInt = Field(default=1, ge=1)
    command_id: str | None = Field(default=None, max_length=150)


class TransferAcceptedView(BaseModel):
    """`AS-24`：迁移已受理（202）。"""

    model_config = ConfigDict(extra="forbid")

    migration_id: str
    status: str
    accepted: bool
    idempotent: bool


class ArtifactView(BaseModel):
    """`AS-25`（列表）/ `AS-26`（详情）：产物视图，**列表与详情共用**。

    ``producer_*`` 暴露给前端是为了展示「谁产的、第几次尝试」——
    这也是 `26` 强调的生产溯源：任何产物都能追到具体 worker 的某次尝试。

    列表沿用同一个模型（`31:109` 明写 ``Page<ArtifactView>``）：两套视图
    迟早会漂移，前端就得按数据来源分叉解析。
    """

    model_config = ConfigDict(extra="forbid")

    artifact_id: str
    library_id: str
    business_node_id: str
    content_id: str | None
    task_id: str | None
    version_no: int
    status: str
    archived: bool
    file_key: str
    cover_key: str | None
    ai_label: bool
    model_version_id: str | None
    producer_service: str
    producer_run_id: str
    producer_attempt_id: str
    edit_version_ref: str | None
    object_id: str | None
    revision: RevisionInt
    created_at: datetime
    updated_at: datetime


class ArtifactPatchRequest(BaseModel):
    """`AS-26` PATCH：归档 / 软删元数据（**不覆盖版本内容**）。"""

    model_config = ConfigDict(extra="forbid")

    archived: bool = True


class DownloadGrantRequest(BaseModel):
    """`AS-27`：下载授权（**对象或产物版本 + 用途**，二选一）。

    契约只写「对象/产物版本/用途」三样，所以这里**没有** ``asset_version_id``。
    """

    model_config = ConfigDict(extra="forbid")

    object_id: str | None = Field(default=None, max_length=150)
    artifact_id: str | None = Field(default=None, max_length=150)
    purpose: str = Field(min_length=1, max_length=64)
    command_id: str | None = Field(default=None, max_length=150)


class DownloadGrantView(BaseModel):
    """`AS-27`：短签名下载地址（**不落业务表**）。

    ``download_url`` 含签名，前端不得写进日志/上报（`37` §13.1）。
    """

    model_config = ConfigDict(extra="forbid")

    download_url: str
    object_key: str
    expires_at: datetime
    purpose: str


class ExportRequest(BaseModel):
    """`AS-28`：导出申请。"""

    model_config = ConfigDict(extra="forbid")

    business_node_id: str = Field(min_length=1, max_length=150)
    source_service: str = Field(min_length=1, max_length=64)
    artifact_id: str | None = Field(default=None, max_length=150)
    content_id: str | None = Field(default=None, max_length=150)
    source_revision: RevisionInt = Field(default=1, ge=1)
    formats: list[str] = Field(default_factory=lambda: ["pdf"])
    command_id: str | None = Field(default=None, max_length=150)


class ExportAcceptedView(BaseModel):
    """`AS-28`：导出已受理（202，``status='pending'``）。"""

    model_config = ConfigDict(extra="forbid")

    record_id: str
    status: str
    accepted: bool
    idempotent: bool
    formats: list[str]


class ExportStatusView(BaseModel):
    """`AS-28` 导出记录查询（状态 + 下载地址）。"""

    model_config = ConfigDict(extra="forbid")

    record_id: str
    #: ``pending`` / ``completed`` / ``failed``
    status: str
    formats: list[str]
    size_bytes: int | None = None
    #: 只有 ``completed`` 才非空（签名短时效）
    download_url: str | None = None
    download_expires_at: datetime | None = None


class Preview3DRequest(BaseModel):
    """`AS-29`：3D 预览申请（受控素材版本 / 角度 / 模板）。"""

    model_config = ConfigDict(extra="forbid")

    asset_version_id: str = Field(min_length=1, max_length=150)
    angles: list[str] = Field(default_factory=list)
    template: str = Field(default="default", max_length=64)
    command_id: str | None = Field(default=None, max_length=150)


class Preview3DAcceptedView(BaseModel):
    """`AS-29`：预览已受理。**不执行任意模型代码**。"""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    status: str
    accepted: bool


# ---------------------------------------------------------------------------
# AS-24 迁移申请
# ---------------------------------------------------------------------------


@router.post(
    "/asset-transfer-requests", response_model=TransferAcceptedView, status_code=202
)
async def create_transfer_request(
    body: TransferRequest,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> TransferAcceptedView:
    """`AS-24` POST：发起素材迁移（202）。

    ## 双侧都要有权

    ``source_library_id`` 与 ``target_library_id`` 都必须能在本租户查到时
    才放行。只校验来源会让「往别家库搬」变成写操作绕过。

    幂等由 ``asset_migration_record`` 的 ``(tenant, command_id)`` 唯一键保证。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)
    command_id = idempotency_key(request, body.command_id)

    libraries = LibraryRepository()
    migrations = MigrationRecordRepository()
    async with session_scope(engine_of(request)) as db:
        for one in (body.source_library_id, body.target_library_id):
            if await libraries.get(db, tenant_id=scope.tenant_id, library_id=one) is None:
                raise NotFoundError(message=f"素材库 {one} 不存在")
        created = await migrations.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_of(scope),
            library_id=lib,
            business_node_id=body.business_node_id,
            command_id=command_id,
            object_type=body.object_type,
            object_id=body.object_id,
            from_library=body.source_library_id,
            to_library=body.target_library_id,
            action=body.action,
            source_revision=body.source_revision,
        )
        await db.commit()

    return TransferAcceptedView(
        migration_id=str(created["migration_id"]),
        status="pending",
        accepted=True,
        idempotent=bool(created.get("idempotent")),
    )


# ---------------------------------------------------------------------------
# AS-25 产物列表
# ---------------------------------------------------------------------------


@router.get("/artifacts", response_model=Page[ArtifactView])
async def list_artifacts(
    request: Request,
    business_node_id: str = Query(min_length=1, max_length=150),
    archived: bool | None = Query(default=None),
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=50, ge=1, le=200),
) -> Page[ArtifactView]:
    """`AS-25` GET：按业务节点列产物（``Page<ArtifactView>``，`31:109`）。

    ``business_node_id`` 必填：产物挂在节点下，不按节点查等于全库扫描。

    ## 列表项用的是详情的 ``ArtifactView``

    合同这一行写的是 ``Page<ArtifactView>``，而``ArtifactView`` 本来就存在
    （`AS-26` 详情用它）。所以列表不再单独维护一套精简模型——两套视图迟早
    漂移，详情补了字段列表却没有，前端就得按「这条数据从哪个接口来的」
    分叉解析。代价是每行多几个溯源字段，与「少一次详情往返」相比划算。

    ## 归档过滤下推到 SQL

    原实现取一页后在内存过滤：``limit`` 数的是过滤前的行，过滤后本页变短
    而 ``next_cursor`` 仍非空，前端会看到「空页但还有下一页」。
    现在 ``archived`` 进 ``WHERE``，``limit + 1`` 判有无下一页才准。

    **不支持按产物类型过滤**：``asset_artifact`` 没有类型列，凭空映射一个
    只会返回错结果。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)

    # 指纹含租户 + 节点 + 归档过滤：换节点/换过滤却复用旧游标 → 422
    filters = filter_fingerprint(
        "asset.artifacts", scope.tenant_id, business_node_id, archived
    )
    repo = ArtifactRepository()
    async with session_scope(engine_of(request)) as db:
        rows, next_cursor = await repo.list_by_node(
            db,
            tenant_id=scope.tenant_id,
            business_node_id=business_node_id,
            archived=archived,
            cursor=cursor,
            filters=filters,
            limit=limit,
        )
        await db.commit()

    return Page[ArtifactView](
        items=[_artifact_view(r) for r in rows], next_cursor=next_cursor
    )


# ---------------------------------------------------------------------------
# AS-26 产物详情 / 元数据更新
# ---------------------------------------------------------------------------


@router.get("/artifacts/{artifact_id}", response_model=ArtifactView)
async def get_artifact(artifact_id: str, request: Request) -> ArtifactView:
    """`AS-26` GET：产物详情（**历史来源可追溯**）。"""
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    repo = ArtifactRepository()
    async with session_scope(engine_of(request)) as db:
        row = await repo.get(db, tenant_id=scope.tenant_id, artifact_id=artifact_id)
        await db.commit()
    if row is None or row["deleted_at"] is not None:
        raise NotFoundError(message="产物不存在")
    return _artifact_view(row)


@router.patch("/artifacts/{artifact_id}", response_model=ArtifactView)
async def patch_artifact(
    artifact_id: str, body: ArtifactPatchRequest, request: Request
) -> ArtifactView:
    """`AS-26` PATCH：归档 / 软删元数据（``If-Match`` 必带）。

    **不可变版本内容不覆盖**：仓储只有 ``soft_delete``（置 ``archived``
    与 ``deleted_at``），没有改 ``file_key``/``version_no`` 的入口——
    产物内容一旦生成就不再变，改内容应该产出新产物。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    expected_revision = if_match_revision(request)

    repo = ArtifactRepository()
    async with session_scope(engine_of(request)) as db:
        row = await repo.get(db, tenant_id=scope.tenant_id, artifact_id=artifact_id)
        if row is None or row["deleted_at"] is not None:
            await db.commit()
            raise NotFoundError(message="产物不存在")
        if not body.archived:
            raise ValidationError(
                message="产物只支持归档，不支持取消归档（请重新生成）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        await repo.soft_delete(
            db,
            tenant_id=scope.tenant_id,
            artifact_id=artifact_id,
            expected_revision=expected_revision,
        )
        updated = await repo.get(
            db, tenant_id=scope.tenant_id, artifact_id=artifact_id
        )
        await db.commit()
    if updated is None:
        raise NotFoundError(message="产物不存在")
    return _artifact_view(updated)


# ---------------------------------------------------------------------------
# AS-27 下载授权
# ---------------------------------------------------------------------------


@router.post("/download-grants", response_model=DownloadGrantView, status_code=201)
async def create_download_grant(
    body: DownloadGrantRequest, request: Request
) -> DownloadGrantView:
    """`AS-27` POST：签发短签名下载地址（201）。

    ## URL 不写业务表

    `03` §2 原文「每次重新授权和许可校验后签名，**URL 不写业务表**」。
    签名 URL 是临时凭据：一旦落表，任何能读表的人都能在有效期内下载。
    所以本接口**只返回不落库**，每次调用都重新签。

    ## 归属校验先于签名

    ``assert_owns_key`` 用对象键里的 tenant 段验证归属——所以对象键
    **必须**由 ``build_object_key`` 生成（键里带 tenant）。
    按别的方式拼出来的历史键会在这里 403，这是有意的收紧：
    「签不出别人的对象」比「兼容历史键格式」重要得多。

    ## 许可校验的现状

    ``AssetLicenseRepository.check_usable`` 需要 ``asset_version_id``，
    而 ``asset_object_manifest`` / ``asset_artifact`` 里都没有这一列，
    从 ``object_id`` 推不出来。所以本轮只做**归属 + 租户范围**校验，
    许可校验待 `asset_object_manifest` 补版本关联后再接（已报缺口）。
    """
    scope = current_scope(request)
    scope.require(Capability.DATA_VIEW_EXPORT)
    idempotency_key(request, body.command_id)
    _assert_one_target(body)

    manifests = ObjectManifestRepository()
    artifacts_repo = ArtifactRepository()
    bucket = BUCKET_ASSET
    object_key: str | None = None
    storage = storage_of(request)
    if body.object_id is not None:
        from sparkrise.modules.asset.application.object_location import select_storage

        async with session_scope(engine_of(request)) as db:
            manifest = await manifests.get(
                db, tenant_id=scope.tenant_id, object_id=body.object_id
            )
            if (not manifest or manifest["library_id"] != scope.library_id
                    or manifest["workspace_id"] != scope.workspace_id):
                raise NotFoundError(message="对象不在当前范围")
            location = await manifests.location(db, manifest=manifest)
            storage = select_storage(request.app.state.sr.settings, manifest["bucket_alias"],
                                     location, default=storage)
            await db.commit()
        if manifest is None:
            raise NotFoundError(message="对象不存在")
        if manifest["status"] != "active":
            raise ConflictError(
                message=f"对象尚未就绪（当前 {manifest['status']}）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        bucket = str(manifest["bucket_alias"])
        object_key = str(manifest["object_key"])
    else:
        async with session_scope(engine_of(request)) as db:
            artifact = await artifacts_repo.get(
                db, tenant_id=scope.tenant_id, artifact_id=str(body.artifact_id)
            )
            await db.commit()
        if artifact is None or artifact["deleted_at"] is not None:
            raise NotFoundError(message="产物不存在")
        object_key = artifact.get("file_key")
        if not object_key:
            raise NotFoundError(message="产物没有可下载的对象")

    assert_owns_key(object_key=object_key, tenant_id=scope.tenant_id, bucket=bucket)
    signed = await storage.presign_get(
        bucket=bucket, object_key=object_key
    )
    return DownloadGrantView(
        download_url=signed.url,
        object_key=signed.object_key,
        expires_at=signed.expires_at,
        purpose=body.purpose,
    )


def _assert_one_target(body: DownloadGrantRequest) -> None:
    """``object_id`` 与 ``artifact_id`` 必须二选一。

    两个都给会产生「签的是哪个」的歧义；都不给就无从签起。
    """
    given = sum([body.object_id is not None, body.artifact_id is not None])
    if given != 1:
        raise ValidationError(
            message="object_id 与 artifact_id 必须且只能给一个",
            reason=ReasonCode.VALIDATION_FAILED,
        )


# ---------------------------------------------------------------------------
# AS-28 导出申请
# ---------------------------------------------------------------------------


@router.post(
    "/export-requests", response_model=ExportAcceptedView, status_code=202
)
async def create_export_request(
    body: ExportRequest,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> ExportAcceptedView:
    """`AS-28` POST：建导出记录（202，``pending``）。

    ``authorization_snapshot`` 记录**申请当时的产物状态**：
    导出是异步的，等它跑完再取授权信息时产物可能已经被归档了。
    不冻结快照就会出现「导出了本来无权导出的内容」。
    """
    scope = current_scope(request)
    scope.require(Capability.DATA_VIEW_EXPORT)
    lib = resolve_library(library_id, scope)
    command_id = idempotency_key(request, body.command_id)

    artifacts = ArtifactRepository()
    exports = ExportRepository()
    async with session_scope(engine_of(request)) as db:
        snapshot: dict[str, Any] = {
            "source_service": body.source_service,
            "source_revision": body.source_revision,
        }
        if body.artifact_id is not None:
            artifact = await artifacts.get(
                db, tenant_id=scope.tenant_id, artifact_id=body.artifact_id
            )
            if artifact is None or artifact["deleted_at"] is not None:
                raise NotFoundError(message="产物不存在")
            snapshot |= {
                "artifact_id": str(artifact["artifact_id"]),
                "artifact_revision": int(artifact["revision"]),
                "artifact_status": str(artifact["status"]),
                "ai_label": bool(artifact["ai_label"]),
            }
        created = await exports.create_record(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_of(scope),
            library_id=lib,
            business_node_id=body.business_node_id,
            command_id=command_id,
            operator=scope.account_id,
            formats=body.formats,
            artifact_id=body.artifact_id,
            content_id=body.content_id,
            source_snapshot={
                "source_service": body.source_service,
                "source_revision": body.source_revision,
            },
            authorization_snapshot=snapshot,
            status="pending",
        )

        # AS-28 落地：起 asset.export run（同 command_id，执行器经
        # get_record_by_command_id 定位记录；run 落 queued 即派发 sr.run.dispatch.asset）
        await WorkflowRunRepository("asset").start(
            db,
            tenant_id=scope.tenant_id,
            run_type="asset.export",
            aggregate_type="asset_export_record",
            aggregate_id=str(created["record_id"]),
            aggregate_revision=1,
            command_id=command_id,
            input_payload={
                "record_id": str(created["record_id"]),
                "source_service": body.source_service,
            },
            max_steps=5,
            max_tokens=1,
            max_cost=Decimal("0"),
            workspace_id=workspace_of(scope),
            library_id=lib,
            business_node_id=body.business_node_id,
            scope_snapshot={
                "tenant_id": scope.tenant_id,
                "workspace_id": workspace_of(scope),
                "library_id": lib,
            },
        )
        await db.commit()

    return ExportAcceptedView(
        record_id=str(created["record_id"]),
        status="pending",
        accepted=True,
        idempotent=bool(created.get("idempotent")),
        formats=body.formats,
    )


@router.get("/export-requests/{record_id}", response_model=ExportStatusView)
async def get_export_request(record_id: str, request: Request) -> ExportStatusView:
    """`AS-28` 落地：查导出记录状态与下载地址（completed 才给签名 URL）。"""
    scope = current_scope(request)
    scope.require(Capability.DATA_VIEW_EXPORT)

    state = getattr(request.app.state, "sr", None)
    ports = getattr(state, "ports", None)
    port = getattr(ports, "export_records", None) if ports is not None else None
    if port is None:
        raise DependencyUnavailableError(
            message="跨模块导出端口未装配（DB 未就绪或装配失败），导出查询不可用",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )

    view = await port.describe(tenant_id=scope.tenant_id, record_id=record_id)
    if view is None:
        raise NotFoundError(message="导出记录不存在")

    return ExportStatusView(
        record_id=record_id,
        status=str(view.status),
        formats=list(view.formats),
        size_bytes=view.size_bytes,
        download_url=view.download_url,
        download_expires_at=view.download_expires_at,
    )


# ---------------------------------------------------------------------------
# AS-29 3D 预览
# ---------------------------------------------------------------------------


@router.post(
    "/preview-3d-requests", response_model=Preview3DAcceptedView, status_code=202
)
async def create_preview_3d_request(
    body: Preview3DRequest, request: Request
) -> Preview3DAcceptedView:
    """`AS-29` POST：多角度预览（202）。

    需要受控渲染执行器（模板 + 角度白名单）与 run 表登记。
    **不执行任意模型代码**是这个接口的前提条件——
    在没有沙箱执行器的情况下开这个口子，等于把任意代码执行暴露给前端。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    idempotency_key(request, body.command_id)
    raise not_implemented(
        "3D 预览",
        "受控预览执行器（模板/角度白名单 + 沙箱渲染 run 登记）",
    )


# ---------------------------------------------------------------------------
# 行 → 视图
# ---------------------------------------------------------------------------


def _artifact_view(row: dict[str, Any]) -> ArtifactView:
    return ArtifactView(
        artifact_id=str(row["artifact_id"]),
        library_id=str(row["library_id"]),
        business_node_id=str(row["business_node_id"]),
        content_id=row.get("content_id"),
        task_id=row.get("task_id"),
        version_no=int(row["version_no"]),
        status=str(row["status"]),
        archived=bool(row["archived"]),
        file_key=str(row["file_key"]),
        cover_key=row.get("cover_key"),
        ai_label=bool(row["ai_label"]),
        model_version_id=row.get("model_version_id"),
        producer_service=str(row["producer_service"]),
        producer_run_id=str(row["producer_run_id"]),
        producer_attempt_id=str(row["producer_attempt_id"]),
        edit_version_ref=row.get("edit_version_ref"),
        object_id=row.get("object_id"),
        revision=int(row["revision"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )
