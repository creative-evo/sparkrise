"""成品/对象访问的资产域入口（供其它模块经 application 层调用，不共享 Session）。

- ``read_artifact_media``：发布/导出用的成品字节读取（artifact 校验 → manifest
  校验 → 对象字节）；distribution 的 media_loader 只做参数转发。
- ``presign_object_internal_get``：按 object_id 经清单签一个内部可达的预签名
  GET URL（B-studio 包装图给 BrandVault 后台下载用）。

失败语义与原先调用方一致：任何一步不满足都抛 ``ValidationError`` /
``NotFoundError``，不返回空值冒充成功。
"""

from __future__ import annotations

from typing import Any

from sparkrise.common.contracts.errors import NotFoundError, ReasonCode, ValidationError
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("asset.artifact_access")


async def read_artifact_media(
    engine: Any,
    settings: Any,
    *,
    tenant_id: str,
    artifact_id: str,
    artifact_revision: int,
) -> dict[str, Any]:
    """读成品视频与封面字节：``{"video": {...}, "cover": {...} | None}``。"""
    from sparkrise.common.db import session_scope
    from sparkrise.modules.asset.infrastructure.persistence.artifact_repository import (
        ArtifactRepository,
    )

    async with session_scope(engine) as db:
        artifact = await ArtifactRepository().get(
            db, tenant_id=tenant_id, artifact_id=artifact_id
        )

    if artifact is None:
        raise ValidationError(
            message="发布成品不存在", reason=ReasonCode.VALIDATION_FAILED
        )
    if (
        artifact["status"] != "ready"
        or artifact["archived"]
        or artifact["deleted_at"] is not None
    ):
        raise ValidationError(
            message="发布成品不是可外发状态（未就绪/已归档/已删除）",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if int(artifact["revision"]) != int(artifact_revision):
        raise ValidationError(
            message="发布成品版本已变化（冻结版本与当前不一致），请重新选择成品",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    video = await _read_object(
        engine,
        settings,
        tenant_id=tenant_id,
        object_id=artifact.get("object_id"),
        object_key=artifact.get("file_key"),
        label="视频",
    )

    cover = None
    if artifact.get("cover_key") and artifact.get("cover_object_id"):
        cover = await _read_object(
            engine,
            settings,
            tenant_id=tenant_id,
            object_id=artifact.get("cover_object_id"),
            object_key=artifact.get("cover_key"),
            label="封面",
        )

    return {"video": video, "cover": cover}


async def _read_object(
    engine: Any,
    settings: Any,
    *,
    tenant_id: str,
    object_id: Any,
    object_key: Any,
    label: str,
) -> dict[str, Any]:
    from sparkrise.common.db import session_scope
    from sparkrise.modules.asset.application import object_location
    from sparkrise.modules.asset.infrastructure.persistence.repositories import (
        ObjectManifestRepository,
    )

    if not object_id or not object_key:
        raise ValidationError(
            message=f"发布{label}缺少对象引用",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    repo = ObjectManifestRepository()
    async with session_scope(engine) as db:
        manifest = await repo.get(db, tenant_id=tenant_id, object_id=str(object_id))
        if manifest is None:
            raise ValidationError(
                message=f"发布{label}对象清单不存在",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if manifest["status"] != "active":
            raise ValidationError(
                message=f"发布{label}对象清单未激活",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if manifest["bucket_alias"] != "artifact":
            raise ValidationError(
                message=f"发布{label}对象不在成品桶",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if manifest["object_key"] != object_key:
            raise ValidationError(
                message=f"发布{label}对象键不一致",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        location = await repo.location(db, manifest=manifest)

    if location is None:
        raise ValidationError(
            message=f"发布{label}对象缺少物理位置",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    storage = object_location.select_storage(
        settings, manifest["bucket_alias"], location
    )
    content = await storage.get_object(
        bucket=manifest["bucket_alias"], object_key=object_key
    )
    log.info(
        "发布成品媒体已读取",
        extra=log_extra(
            event_name="distribution.publish.media_read",
            operation_id=object_key,
        ),
    )
    return {"filename": _basename(object_key), "content": content}


async def presign_object_internal_get(
    session: Any,
    settings: Any,
    *,
    tenant_id: str,
    object_id: str,
    default_storage: Any = None,
    ttl_seconds: int = 600,
    missing_message: str = "对象不存在或尚未就绪",
) -> str:
    """按 ``object_id`` 签一个内部可达的预签名 GET URL。"""
    from sparkrise.modules.asset.application.object_location import select_storage
    from sparkrise.modules.asset.infrastructure.persistence.repositories import (
        ObjectManifestRepository,
    )

    manifests = ObjectManifestRepository()
    manifest = await manifests.get(session, tenant_id=tenant_id, object_id=object_id)
    if not manifest or manifest["status"] != "active":
        raise NotFoundError(message=missing_message)
    location = await manifests.location(session, manifest=manifest)
    storage = select_storage(
        settings, manifest["bucket_alias"], location, default=default_storage
    )
    signed = await storage.presign_get_internal(
        bucket=str(manifest["bucket_alias"]),
        object_key=str(manifest["object_key"]),
        ttl_seconds=ttl_seconds,
    )
    return signed.url


def _basename(object_key: Any) -> str:
    text = str(object_key)
    return text.rsplit("/", 1)[-1] if "/" in text else text


__all__ = ["presign_object_internal_get", "read_artifact_media"]
