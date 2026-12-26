"""上传意图路由（`AS-08` / `AS-09`）。

| ID | 方法/路径 | 实现 |
| --- | --- | --- |
| AS-08 | ``POST /api/v1/asset/upload-intents`` | ✅ |
| AS-09 | ``POST /api/v1/asset/upload-intents/{intent_id}/completion`` | ✅ |

## 上传意图就是 ``asset_object_manifest`` 的 pending 行

`03` §2 原文「返回 pending manifest 与短签名上传地址」——库里没有单独的
"upload_intent" 表，**pending 清单本身就是上传意图**。
所以 ``upload_intent_id`` 就是 ``object_id``，`AS-12` 登记版本时直接引用它。

## 「不信扩展名」怎么落

两件事分开：

1. **类型由 MIME 决定**：``assert_content_type`` 只放行白名单，
   签名时把 ``content-type`` 与 ``content-length`` **签进签名**，
   客户端上传时伪造会失配。
2. **对象键里的扩展名由 MIME 推导**，不用客户端给的文件名：
   ``../../etc/passwd``、超长名、含控制字符的名字都是注入面。

## 为什么直传而不是经后端

50MB 素材同时传 10 个就把 web 进程的内存和带宽打满。
后端只签一个 URL，字节流走对象存储。

## ``AS-09`` 只校验「对象真的在」

`03` §2 原文「仅服务端校验对象 ready，不登记重复版本/不隐式解析」：

- ``head_object`` 拿到对象大小/etag → 与清单比对
- **不隐式解析**：完成上传只把清单转 active，解析要显式走 `AS-16` 接单
- 重复上报 409（``mark_ready`` 的 CAS 条件含 ``status='pending'``）
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.auth.capabilities import Capability
from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.db import session_scope
from sparkrise.common.storage import (
    assert_content_type,
    assert_size,
    build_object_key,
)
from sparkrise.modules.asset.api.routes.shared import (
    current_scope,
    engine_of,
    idempotency_key,
    resolve_library,
    storage_of,
    workspace_of,
)
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    ObjectManifestRepository,
)

router = APIRouter(prefix="/api/v1/asset", tags=["asset"])

#: 桶名（与 ``common/storage.PREFIX_BY_BUCKET`` 一致）
BUCKET = "asset"

#: MIME → 扩展名。**扩展名由 MIME 推导，不信客户端给的扩展名。**
#: 未收录的新类型回落 ``bin``：扩展名只影响存储可读性，不影响安全校验。
EXT_BY_MIME: dict[str, str] = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
    "image/avif": "avif",
    "video/mp4": "mp4",
    "video/quicktime": "mov",
    "video/webm": "webm",
    "audio/mpeg": "mp3",
    "audio/wav": "wav",
    "audio/aac": "aac",
    "text/csv": "csv",
    "application/json": "json",
    "application/pdf": "pdf",
    "application/zip": "zip",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
}


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------


class UploadIntentRequest(BaseModel):
    """`AS-08`：申请上传（用途 / MIME / 长度 / hash）。

    **没有 ``ext`` / ``filename`` 字段**：文件名是注入面，扩展名由 MIME 推导。
    """

    model_config = ConfigDict(extra="forbid")

    file_name: str | None = Field(default=None, max_length=255)
    purpose: str = Field(min_length=1, max_length=32)
    mime: str = Field(min_length=1, max_length=128)
    size_bytes: int = Field(gt=0)
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    command_id: str | None = Field(default=None, max_length=150)


class UploadIntentView(BaseModel):
    """`AS-08`：pending 清单 + 短签名上传地址。

    ``upload_url`` 含签名，**前端拿到后不要写进日志/上报**（`37` §13.1）。

    66 §17.1 目标字段：``intent_id / upload_url / method / required_headers /
    expires_at / max_bytes / object_id``。为兼容现有前端与 AS-09 路径，同时
    保留 ``upload_intent_id``（= ``intent_id``）与 ``object_key``（服务端键，
    前端不该拼）。
    """

    model_config = ConfigDict(extra="forbid")

    #: 66 §17.1：意图 ID（= upload_intent_id，新名）
    intent_id: str
    upload_intent_id: str
    object_id: str
    object_key: str
    upload_url: str
    #: 66 §17.1：直传方法（固定 PUT）
    method: str = "PUT"
    expires_at: datetime
    content_type: str
    max_bytes: int
    #: 66 §17.1/§17.2：必须原样带回的请求头（如 OSS 签入的 Content-Type、
    #: ``x-oss-forbid-overwrite``）——不改头即签名失配；S3/MinIO 驱动为空字典。
    required_headers: dict[str, str] = Field(default_factory=dict)


class UploadCompletionRequest(BaseModel):
    """Optional storage evidence. Size and digest come from the original intent."""
    model_config = ConfigDict(extra="forbid")

    object_version: str | None = Field(default=None, max_length=255)
    object_etag: str | None = Field(default=None, max_length=255)
    command_id: str | None = Field(default=None, max_length=150)


class UploadCompletionView(BaseModel):
    """Local verification run with compatibility intent identifiers."""
    model_config = ConfigDict(extra="forbid")

    upload_intent_id: str
    object_id: str
    status: str
    run_id: str
    owner_service: str
    status_url: str
    events_url: str


# ---------------------------------------------------------------------------
# AS-08 申请上传
# ---------------------------------------------------------------------------


@router.post("/upload-intents", response_model=UploadIntentView, status_code=200)
async def create_upload_intent(
    body: UploadIntentRequest,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> UploadIntentView:
    """AS-08 returns a fresh short signature for the same pending intent on replay."""
    from sparkrise.common.contracts.errors import IdempotencyKeyReusedError
    from sparkrise.common.outbox import IdempotencyRepository
    from sparkrise.common.storage import build_object_storage
    from sparkrise.modules.asset.application.object_location import physical_bucket, select_storage, write_driver

    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)
    key = idempotency_key(request, body.command_id)
    mime = assert_content_type(body.mime)
    size = assert_size(body.size_bytes)
    if scope.library_id != lib:
        raise NotFoundError(message="上传目标不在当前素材库")
    settings = request.app.state.sr.settings
    storage = storage_of(request)
    manifests = ObjectManifestRepository()
    idem = IdempotencyRepository("asset")
    async with session_scope(engine_of(request)) as db:
        claim = await idem.begin(
            db, tenant_id=scope.tenant_id, workspace_id=workspace_of(scope), library_id=lib,
            caller_service="asset", operation="asset.upload", idempotency_key=key,
            request_payload={"actor": scope.account_id, "library": lib, "purpose": body.purpose,
                             "mime": mime, "size": size, "sha256": body.sha256},
        )
        if claim["state"] == "mismatch":
            raise IdempotencyKeyReusedError(message="上传意图参数不一致")
        if claim["state"] == "in_flight":
            raise ConflictError(message="上传意图正在创建")
        if claim["state"] == "replay":
            object_id = (claim.get("response") or {}).get("intent_id")
            manifest = await manifests.get(db, tenant_id=scope.tenant_id, object_id=object_id)
            if (not manifest or manifest["library_id"] != lib or manifest["workspace_id"] != workspace_of(scope)
                    or manifest["owner_service"] != "asset" or manifest["bucket_alias"] != BUCKET
                    or manifest["status"] != "pending" or manifest["sha256_hex"] != body.sha256):
                raise ConflictError(message="原上传意图已失效或已完成")
            location = await manifests.location(db, manifest=manifest, pending=True)
            if not location:
                raise ConflictError(message="原上传位置不存在")
            object_key = manifest["object_key"]
            storage = select_storage(settings, BUCKET, location, default=storage)
        else:
            driver = write_driver(settings, scope.tenant_id)
            if driver == "minio" and settings.object_driver == "oss":
                storage = build_object_storage(settings.model_copy(update={"object_driver": "s3"}))
            object_key = build_object_key(
                bucket=BUCKET, tenant_id=scope.tenant_id, ext=EXT_BY_MIME.get(mime, "bin"),
            )
            object_id = await manifests.register(
                db, tenant_id=scope.tenant_id, workspace_id=workspace_of(scope), library_id=lib,
                bucket_alias=BUCKET, object_key=object_key, purpose=body.purpose, owner_service="asset",
                size_bytes=size, mime=mime, sha256=bytes.fromhex(body.sha256), status="pending",
            )
            await manifests.stage_location(
                db, tenant_id=scope.tenant_id, object_id=object_id, driver=driver,
                region=settings.object_region, bucket=physical_bucket(settings, driver, BUCKET),
                key=object_key, digest=bytes.fromhex(body.sha256), size=size,
            )
            await idem.commit_result(
                db, record_id=claim["record_id"], owner_token=claim["owner_token"],
                http_status=200, response={"intent_id": object_id},
            )
        signed = await storage.presign_put(
            bucket=BUCKET, object_key=object_key, content_type=mime, max_bytes=size,
        )
        await db.commit()

    return UploadIntentView(
        intent_id=object_id,
        upload_intent_id=object_id,
        object_id=object_id,
        object_key=object_key,
        upload_url=signed.url,
        method="PUT",
        expires_at=signed.expires_at,
        content_type=mime,
        max_bytes=size,
        required_headers=dict(getattr(signed, "fields", None) or {}),
    )


# ---------------------------------------------------------------------------
# AS-09 完成上传
# ---------------------------------------------------------------------------


@router.post(
    "/upload-intents/{intent_id}/completion",
    response_model=UploadCompletionView,
    status_code=202,
)
async def complete_upload(
    intent_id: str, body: UploadCompletionRequest, request: Request
) -> UploadCompletionView:
    """Accept one verification run per tenant and intent, without reading object bytes in web."""
    from decimal import Decimal
    from hashlib import sha256
    from sparkrise.common.contracts.run_refs import run_links
    from sparkrise.common.db_cas import lock_row
    from sparkrise.common.workflow import WorkflowRunRepository

    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    idempotency_key(request, body.command_id)
    runs = WorkflowRunRepository("asset")
    async with session_scope(engine_of(request)) as db:
        row = await lock_row(db, table="asset_object_manifest",
                             scope={"tenant_id": scope.tenant_id, "object_id": intent_id})
        if (not row or scope.library_id != row["library_id"] or scope.workspace_id != row["workspace_id"]
                or row["owner_service"] != "asset" or row["bucket_alias"] != BUCKET):
            raise NotFoundError(message="上传意图不在当前范围")
        if row["status"] not in ("pending", "active"):
            raise ConflictError(message="上传意图已失效")
        evidence = {"object_version": body.object_version, "object_etag": body.object_etag}
        run = await runs.start(
            db, tenant_id=scope.tenant_id, workspace_id=row["workspace_id"], library_id=row["library_id"],
            business_node_id=row["business_node_id"], run_type="asset.upload_verify",
            aggregate_type="workflow_run", aggregate_id="", aggregate_revision=1,
            command_id="verify:" + sha256(intent_id.encode()).hexdigest(), input_ref=intent_id,
            input_payload={"intent_id": intent_id, **evidence}, scope_snapshot=evidence,
            max_steps=1, max_tokens=1, max_cost=Decimal(0),
            # 前端按 status_url 轮询本 run；观测读者对非 workspace 作用域的 run 返回 404
            # （`run不存在`），所以这里必须显式声明 workspace。
            access_scope="workspace",
        )
        if not run["created"]:
            existing = await runs.get(db, tenant_id=scope.tenant_id, run_id=run["run_id"])
            if (not existing or existing["run_type"] != "asset.upload_verify"
                    or existing["input_ref"] != intent_id or existing["scope_snapshot"] != evidence):
                raise ConflictError(message="验证输入与原请求不一致")
        elif row["status"] != "pending":
            raise ConflictError(message="历史对象无对应验证任务，需对账")
        else:
            manifests = ObjectManifestRepository()
            manifest = await manifests.get(db, tenant_id=scope.tenant_id, object_id=intent_id)
            location = await manifests.location(db, manifest=manifest, pending=True)
            if not location:
                raise ConflictError(message="待验证位置缺失，请先对账")
            created = await runs.get(db, tenant_id=scope.tenant_id, run_id=run["run_id"])
            await manifests.start_seal(db, manifest=manifest, run=created, location=location)
        await db.commit()
    return UploadCompletionView(upload_intent_id=intent_id, object_id=intent_id,
                                run_id=run["run_id"], status=run["status"],
                                **run_links("asset", run["run_id"]))
