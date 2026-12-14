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

    purpose: str = Field(min_length=1, max_length=64)
    mime: str = Field(min_length=1, max_length=128)
    size_bytes: int = Field(gt=0)
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    command_id: str | None = Field(default=None, max_length=150)


class UploadIntentView(BaseModel):
    """`AS-08`：pending 清单 + 短签名上传地址。

    ``upload_url`` 含签名，**前端拿到后不要写进日志/上报**（`37` §13.1）。
    """

    model_config = ConfigDict(extra="forbid")

    upload_intent_id: str
    object_id: str
    object_key: str
    upload_url: str
    expires_at: datetime
    content_type: str
    max_bytes: int


class UploadCompletionRequest(BaseModel):
    """`AS-09`：完成上报（对象版本 / 校验信息）。

    ``object_version`` 是对象存储返回的版本标识（S3 的 ``x-amz-version-id``
    或 etag）。它让「同名对象被覆盖」这件事可被发现。
    """

    model_config = ConfigDict(extra="forbid")

    object_version: str = Field(min_length=1, max_length=64)
    etag: str | None = Field(default=None, max_length=128)
    size_bytes: int = Field(gt=0)
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    command_id: str | None = Field(default=None, max_length=150)


class UploadCompletionView(BaseModel):
    """`AS-09`：完成结果。``object_id`` 供 `AS-12` 登记版本时引用。

    ``verified_source`` 说明校验依据：

    - ``head`` —— 服务端读到了对象元数据，大小已比对
    - ``unknown`` —— 无法确认对象是否存在（``head_object`` 未接入真实存储）。
      按客户端声明登记，但**明确标注未核实**，不假装"已服务端校验"。
    """

    model_config = ConfigDict(extra="forbid")

    upload_intent_id: str
    object_id: str
    status: str
    verified_source: str


# ---------------------------------------------------------------------------
# AS-08 申请上传
# ---------------------------------------------------------------------------


@router.post("/upload-intents", response_model=UploadIntentView, status_code=201)
async def create_upload_intent(
    body: UploadIntentRequest,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> UploadIntentView:
    """`AS-08` POST：申请上传意图（201）。

    顺序很重要：**先校验再签名**。``assert_size`` 现在就拒掉超大对象，
    不能等客户端传完 512MB 才发现超限。

    幂等：同 ``Idempotency-Key`` 重复提交会各建一行 pending 清单
    （每次签名都是一个新对象键）。真正的去重发生在 `AS-12` 登记版本时——
    同一个 ``object_id`` 重复登记只返回原绑定，不会产生两个版本。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)
    idempotency_key(request, body.command_id)

    mime = assert_content_type(body.mime)
    size = assert_size(body.size_bytes)
    object_key = build_object_key(
        bucket=BUCKET,
        tenant_id=scope.tenant_id,
        ext=EXT_BY_MIME.get(mime, "bin"),
    )
    storage = storage_of(request)
    signed = await storage.presign_put(
        bucket=BUCKET,
        object_key=object_key,
        content_type=mime,
        max_bytes=size,
    )

    manifests = ObjectManifestRepository()
    async with session_scope(engine_of(request)) as db:
        object_id = await manifests.register(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_of(scope),
            library_id=lib,
            bucket_alias=BUCKET,
            object_key=object_key,
            purpose=body.purpose,
            owner_service="asset",
            size_bytes=size,
            mime=mime,
            sha256=bytes.fromhex(body.sha256),
            status="pending",  # pending 才有资格被 AS-09 转 active
        )
        await db.commit()

    return UploadIntentView(
        upload_intent_id=object_id,
        object_id=object_id,
        object_key=object_key,
        upload_url=signed.url,
        expires_at=signed.expires_at,
        content_type=mime,
        max_bytes=size,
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
    """`AS-09` POST：服务端校验对象 ready（202 受理）。

    ## 三重比对

    1. 清单必须存在且在**本租户**内（跨租户 404，不泄露存在性）
    2. 上报的 ``size_bytes`` / ``sha256`` 必须与申请时登记的一致
       —— 否则客户端"换了个文件传"却复用了同一个意图
    3. ``head_object`` 读到的对象元数据也要对得上（真机）
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    idempotency_key(request, body.command_id)

    manifests = ObjectManifestRepository()
    async with session_scope(engine_of(request)) as db:
        manifest = await manifests.get(
            db, tenant_id=scope.tenant_id, object_id=intent_id
        )
        if manifest is None:
            await db.commit()
            raise NotFoundError(message="上传意图不存在")
        if manifest["status"] != "pending":
            await db.commit()
            raise ConflictError(
                message=f"上传意图已是 {manifest['status']}，无需重复完成",
                reason=ReasonCode.REVISION_CONFLICT,
            )
        _assert_declaration_matches(manifest, body)

        verified_source = await _verify_object(
            request, manifest, body, size_bytes=body.size_bytes
        )
        try:
            await manifests.mark_ready(
                db,
                tenant_id=scope.tenant_id,
                object_id=intent_id,
                object_version=body.object_version,
                object_etag=body.etag,
                size_bytes=body.size_bytes,
                sha256=bytes.fromhex(body.sha256),
                expected_revision=int(manifest["revision"]),
            )
        except ConflictError as exc:
            raise ConflictError(
                message=exc.message, reason=ReasonCode.REVISION_CONFLICT
            ) from exc
        await db.commit()

    return UploadCompletionView(
        upload_intent_id=intent_id,
        object_id=intent_id,
        status="ready",
        verified_source=verified_source,
    )


def _assert_declaration_matches(manifest: dict, body: UploadCompletionRequest) -> None:
    """上报值必须与申请时登记的一致。

    不一致说明「同一个意图被拿去传了另一个文件」——要么客户端有 bug，
    要么有人在绕过指纹校验。两种情况都该拒。
    """
    if int(manifest["size_bytes"] or 0) != body.size_bytes:
        raise ValidationError(
            message=(
                f"对象大小与上传意图不符（意图 {manifest['size_bytes']}，"
                f"上报 {body.size_bytes}）"
            ),
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if manifest.get("sha256_hex") != body.sha256:
        raise ValidationError(
            message="对象 sha256 与上传意图不符",
            reason=ReasonCode.VALIDATION_FAILED,
        )


async def _verify_object(
    request: Request,
    manifest: dict,
    body: UploadCompletionRequest,
    *,
    size_bytes: int,
) -> str:
    """读对象元数据做服务端校验，返回校验依据（``head`` / ``unknown``）。

    ## None 是「无法确认」，不是「不存在」

    ``common/storage`` 里 ``S3ObjectStorage.head_object`` 的文档写得很明确：
    「返回 None 表示无法确认，调用方必须当作未知处理，**不能当作不存在**」。
    所以这里不拒，而是按声明值登记并把 ``verified_source='unknown'``
    告诉调用方——真拒了会让所有线上上传都失败，假装校验过又是假的。

    对象真实存在性由后续 ``AS-16`` 解析阶段兜底：读不到对象时解析会失败，
    失败会显式报给用户，不会静默产出空结果。
    """
    storage = storage_of(request)
    head = await storage.head_object(
        bucket=str(manifest["bucket_alias"]), object_key=str(manifest["object_key"])
    )
    if head is None:
        return "unknown"
    head_size = head.get("content_length", head.get("size_bytes"))
    if head_size is not None and int(head_size) != size_bytes:
        raise ValidationError(
            message=f"对象大小与上报不符（存储 {head_size}，上报 {size_bytes}）",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return "head"
