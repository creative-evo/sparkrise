"""抖音官方直连的成品媒体读取端口（P2：只视频，图文后置）。

## 契约

由 ``app/provider_registry.py`` 注入给 ``OfficialDouyinPublishAdapter``，
签名（``MediaLoader``）：

``loader(*, artifact_id, artifact_revision, source_snapshot, tenant_id) ->
{"video": {"filename", "content"}, "cover": {"filename", "content"} | None}``

**只返回 video + cover**：图文（有序图片组）按用户裁决后置，不在本期。
官方适配器里 ``is_image_text`` 恒为 False（bundle 无 ``images``、快照无
``image_refs``），故只走视频分支。

## 为什么必须自己读字节，不能只给签名 URL

抖音官方 ``video.upload_video`` 接口要后端直接上传字节
（``files={"video": (name, bytes)}``），签名 URL 只能给浏览器/内网服务自己拉，
抖音拿不到我们的内网 URL。所以这里把成品字节读回内存。

## 安全边界（与 ASR 源解析器同口径，见 provider_registry._make_asr_source_resolver）

1. **租户隔离**：按 ``tenant_id`` 查 ``asset_artifact`` 与 manifest，不跨租户。
2. **冻结版本校验**：``artifact.revision`` 必须等于发布冻结的
   ``artifact_revision``。前端 ``artifact_ref`` 的 ``:revision`` 就是行乐观锁
   ``revision``（见 PublishingPage.vue ``art.revision``）；不一致说明成品在发布后
   被改/归档，fail-closed 拒绝读错版本。
3. **对象键一致**：manifest.object_key 必须等于 artifact.file_key，防读错对象。
4. 状态：artifact.status=ready、未归档、未软删；manifest.status=active。
5. manifest.bucket_alias 必须是 ``artifact``（成品桶，见 production
   ``SHOTS_BUCKET="artifact"`` / brandvault ``put_object(bucket="artifact")``）。

## 失败语义

任何一步失败都**抛异常**（不返回空 dict）：调用方 ``OfficialDouyinPublishAdapter``
把异常转成 ``outcome_state=failed``，在发起任何平台 HTTP 前就终止，不伪造成功、
不外发空文件。
"""

from __future__ import annotations

from typing import Any

from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.errors import ReasonCode, ValidationError
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("distribution.adapters.media_loader")


def build_media_loader(settings: Settings) -> Any:
    """构造媒体读取端口（闭包捕获 settings，与 ASR 源解析器同模式）。

    返回的 loader 签名：
    ``loader(*, artifact_id, artifact_revision, source_snapshot, tenant_id)``。

    实现放函数内 import：避免 ``app/`` 装配层顶层 import 把整个 asset 模块树
    拉起来（与 ``provider_registry`` 里其它装配保持同一致）。
    """
    from sparkrise.common.db import session_scope
    from sparkrise.modules.asset.infrastructure.persistence.artifact_repository import (
        ArtifactRepository,
    )
    from sparkrise.runtime.tasks import _engine_or_none

    async def loader(
        *,
        artifact_id: str,
        artifact_revision: int,
        source_snapshot: dict[str, Any] | None,
        tenant_id: str,
    ) -> dict[str, Any]:
        engine = _engine_or_none()
        if not tenant_id or engine is None:
            raise ValidationError(
                message="发布媒体读取缺少租户或数据库引擎",
                reason=ReasonCode.VALIDATION_FAILED,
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

    return loader


async def _read_object(
    engine: Any,
    settings: Settings,
    *,
    tenant_id: str,
    object_id: Any,
    object_key: Any,
    label: str,
) -> dict[str, Any]:
    """读单个对象：manifest 校验 → location → select_storage → get_object。

    返回 ``{"filename": str, "content": bytes}``；任何一步失败抛异常（调用方
    会转成 ``failed``，不发平台请求）。
    """
    from sparkrise.common.db import session_scope
    from sparkrise.modules.asset.application.object_location import select_storage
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

    storage = select_storage(settings, manifest["bucket_alias"], location)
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


def _basename(object_key: Any) -> str:
    text = str(object_key)
    return text.rsplit("/", 1)[-1] if "/" in text else text


__all__ = ["build_media_loader"]
