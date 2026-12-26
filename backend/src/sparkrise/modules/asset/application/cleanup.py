"""资产对象 GC（66 §17.3 产物回收 / 暂存清理）。

由 ``sr.asset.cleanup.media`` Celery 任务调用（``EXTRA_TASK_SPECS``），
在控制面把「已软删 + 进入 deleting」的对象物理清理：

1. ``ObjectManifestRepository.list_gc_eligible_objects`` 做**二次复核**
   （manifest deleting + 主档 deleted_at 非空 + 无活跃引用；有异常行抛 409 停机）。
2. 对每个对象调 ``storage.delete_object`` 物理删除（幂等，404 算成功）。
3. 把 manifest 从 ``deleting`` 推到 ``deleted``（CAS，重复执行只生效一次）。

**只对已通过二次复核的对象删除**：活跃素材的唯一副本不会因这里被删掉。
"""

from __future__ import annotations

from typing import Any

from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("asset.cleanup")

#: 单次 GC 处理上限（有界分页）
DEFAULT_GC_LIMIT = 50


async def handle_cleanup_media(session: Any, envelope: Any) -> dict[str, Any]:
    """`sr.asset.cleanup.media`：物理清理已进入 deleting 的对象（二次复核后）。"""
    from sparkrise.common.config.settings import get_settings
    from sparkrise.common.storage import build_object_storage
    from sparkrise.modules.asset.infrastructure.persistence.repositories import (
        ObjectManifestRepository,
    )

    tenant_id = str(envelope.scope.tenant_id)
    payload = getattr(envelope, "payload", None) or {}
    limit = int(payload.get("limit") or DEFAULT_GC_LIMIT)

    repo = ObjectManifestRepository()
    rows = await repo.list_gc_eligible_objects(session, tenant_id=tenant_id, limit=limit)
    if not rows:
        return {"tenant_id": tenant_id, "deleted": 0, "objects": 0}

    settings = get_settings()
    from sparkrise.modules.asset.application.object_location import select_storage

    default = build_object_storage(settings)
    deleted = 0
    failed = 0
    for r in rows:
        object_id = str(r["object_id"])
        try:
            location = await repo.location(session, manifest=r)
            storage = select_storage(settings, r["bucket_alias"], location, default=default)
            await storage.delete_object(
                bucket=str(r.get("bucket_alias") or "asset"),
                object_key=str(r["object_key"]),
            )
            await repo.mark_object_deleted(
                session,
                tenant_id=tenant_id,
                object_id=object_id,
                expected_revision=int(r["revision"]),
            )
            deleted += 1
        except Exception as exc:  # noqa: BLE001 - 单个失败不拖垮整批（下次再清）
            failed += 1
            log.warning(
                "对象 GC 失败（保留 deleting，下次重试）",
                extra=log_extra(
                    event_name="asset.cleanup.failed",
                    operation_id=object_id,
                    error_type=type(exc).__name__,
                ),
            )
    log.info(
        "对象 GC 完成",
        extra=log_extra(
            event_name="asset.cleanup.done",
            operation_id=tenant_id,
            safe_reason=f"deleted={deleted} failed={failed}",
        ),
    )
    return {"tenant_id": tenant_id, "deleted": deleted, "objects": len(rows), "failed": failed}


__all__ = ["handle_cleanup_media", "DEFAULT_GC_LIMIT"]
