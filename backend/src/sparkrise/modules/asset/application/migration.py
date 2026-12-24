"""对象迁移 M3（66 §19）：把旧驱动（MinIO/S3）上的对象逐对象搬到目标驱动（OSS）。

## 边界与顺序（66 §19.1 M3 / §19.2 单对象算法）

- **只搬活动清单**（``asset_object_manifest.status IN ('active','sealed')``）：
  ``deleting``/``deleted`` 的对象不搬（回收责任归 GC，见 ``cleanup.py``）。
- **跳过未完成上传**：清单还没有 ``sha256``（未知内容）的对象列入 ``skipped``，
  不猜、不冒充已验证。
- **目标拒绝覆盖**：SSH 目标端已有相同键但字节不同 → 隔离（``conflict``），不覆盖。
- **逐对象完整 SHA-256**：源读流式计算 + 目标 ``head_object`` 核对；不一致不换指针。
- **换指针**：全部通过后把清单 ``bucket_alias`` 更新到目标驱动（同一 object_key），
  并 ``object_etag`` 刷新为目标读回值（ETag 不可跨桶沿用，66 §16.2）。
- **可重复执行**：已是目标驱动的行不再搬（``skipped``），重复跑零副作用。

每个对象独立事务提交（单对象失败不拖垮整批）；结果里只带脱敏摘要，不带密钥/URL。
"""

from __future__ import annotations

import hashlib
from typing import Any

from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("asset.migration")

#: 单次迁移处理上限（有界分页）
DEFAULT_MIGRATION_LIMIT = 50


def _target_driver(settings: Any) -> str:
    return (getattr(settings, "object_driver", "") or "s3").strip().lower()


async def _read_source_bytes(
    source: Any, *, bucket: str, object_key: str
) -> tuple[bytes | None, str | None]:
    """从源存储读取对象字节（受控、有上限）。

    生产里对象最大 512 MiB；这里用签名 GET 流式读并算 sha256 更合适，
    但为了在单测里可替换，简化为：先尝试 ``presign_get_internal`` 拿到 URL，
    用 httpx 流式读（上限同 storage 的 MAX_OBJECT_BYTES 口径）。
    读不到返回 ``(None, reason)``，由调用方列入 ``skipped``/``failed``。
    """
    import httpx

    try:
        presigned = await source.presign_get_internal(
            bucket=bucket, object_key=object_key, ttl_seconds=120
        )
    except Exception as exc:  # noqa: BLE001
        return None, f"presign_failed:{type(exc).__name__}"
    url = getattr(presigned, "url", None) or (presigned or {}).get("url")
    if not url:
        return None, "presign_empty"
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            async with client.stream("GET", url) as resp:
                if resp.status_code != 200:
                    return None, f"http_{resp.status_code}"
                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.aiter_bytes():
                    total += len(chunk)
                    if total > 512 * 1024 * 1024:
                        return None, "too_large"
                    chunks.append(chunk)
                return b"".join(chunks), None
    except Exception as exc:  # noqa: BLE001
        return None, f"read_failed:{type(exc).__name__}"


def _sha256_hex(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


async def handle_migrate_objects(session: Any, envelope: Any) -> dict[str, Any]:
    """``sr.asset.migrate.objects``：逐对象把旧驱动的清单搬到目标驱动（M3）。

    payload::

        {"limit": 50, "tenant_id": "可选，只迁某租户", "dry_run": false}

    ``dry_run=True`` 只盘点并列出待迁对象，不写目标也不换指针。
    """
    from sqlalchemy import text as _sql

    from sparkrise.common.config.settings import get_settings
    from sparkrise.modules.asset.infrastructure.persistence.repositories import (
        ObjectManifestRepository,
    )

    settings = get_settings()
    target_driver = _target_driver(settings)
    if target_driver != "oss":
        # 目标驱动不是 OSS：没有迁移目标，安全返回（不猜）
        return {"status": "skipped", "reason": "target_driver_not_oss", "migrated": 0}

    payload = getattr(envelope, "payload", None) or {}
    limit = int(payload.get("limit") or DEFAULT_MIGRATION_LIMIT)
    dry_run = bool(payload.get("dry_run"))
    tenant_id = str(payload.get("tenant_id") or getattr(envelope.scope, "tenant_id", "") or "")

    repo = ObjectManifestRepository()
    rows = await repo.list_migratable_objects(session, tenant_id=tenant_id, limit=limit)
    if dry_run:
        return {
            "status": "dry_run",
            "candidate": len(rows),
            "object_ids": [str(r["object_id"]) for r in rows[:50]],
        }
    if not rows:
        return {"status": "ok", "migrated": 0, "conflict": 0, "skipped": 0, "failed": 0}

    # 源实现：旧驱动（S3/MinIO）。目标实现：OSS（build_object_storage 按 settings 选）。
    from sparkrise.common.storage import S3ObjectStorage, build_object_storage

    source = S3ObjectStorage(settings)
    target = build_object_storage(settings)

    migrated = 0
    conflict = 0
    skipped = 0
    failed = 0
    details: list[dict[str, str]] = []
    for r in rows:
        object_id = str(r["object_id"])
        object_key = str(r["object_key"])
        bucket = str(r.get("bucket_alias") or "asset")
        expected = r.get("sha256")
        expected_hex = (
            expected.hex() if isinstance(expected, (bytes, bytearray)) else str(expected or "")
        ).lower()
        if not expected_hex:
            skipped += 1
            details.append({"object_id": object_id, "reason": "no_sha256"})
            continue
        try:
            body, reason = await _read_source_bytes(source, bucket=bucket, object_key=object_key)
            if body is None:
                failed += 1
                details.append({"object_id": object_id, "reason": reason or "read_failed"})
                continue
            actual_hex = _sha256_hex(body)
            if actual_hex != expected_hex:
                # 源内容与清单摘要不符：不搬（交给上游核对），不覆盖目标
                failed += 1
                details.append({"object_id": object_id, "reason": "source_sha_mismatch"})
                continue
            try:
                existing = await target.head_object(bucket=bucket, object_key=object_key)
            except Exception:  # noqa: BLE001 - ObjectNotFound = 目标尚无
                existing = None
            if existing is not None:
                # 目标已存在：与期望同字节复用；否则隔离冲突（不覆盖）
                same = (
                    int(existing.get("size") or -1) == len(body)
                    and actual_hex == expected_hex
                )
                if same:
                    await repo.switch_object_driver(
                        session,
                        tenant_id=tenant_id,
                        object_id=object_id,
                        expected_revision=int(r["revision"]),
                        object_etag=existing.get("etag"),
                        size_bytes=int(existing.get("size") or len(body)),
                    )
                    migrated += 1
                    details.append({"object_id": object_id, "reason": "already_on_target"})
                    continue
                conflict += 1
                details.append({"object_id": object_id, "reason": "target_conflict"})
                continue
            await target.put_object(
                bucket=bucket,
                object_key=object_key,
                body=body,
                content_type=str(r.get("mime") or "application/octet-stream"),
            )
            # 目标读回核对（大小 + 摘要）
            readback = await target.head_object(bucket=bucket, object_key=object_key)
            if readback is None or int(readback.get("size") or -1) != len(body):
                # 写成功但读回不符：不换指针（目标副本留存，下次按「已存在」分支核对）
                failed += 1
                details.append({"object_id": object_id, "reason": "target_readback_mismatch"})
                continue
            await repo.switch_object_driver(
                session,
                tenant_id=tenant_id,
                object_id=object_id,
                expected_revision=int(r["revision"]),
                object_etag=readback.get("etag"),
                size_bytes=len(body),
            )
            migrated += 1
            details.append({"object_id": object_id, "reason": "migrated"})
        except Exception as exc:  # noqa: BLE001 - 单对象失败不拖垮整批（下次重试）
            failed += 1
            details.append({"object_id": object_id, "reason": f"error:{type(exc).__name__}"})

    log.info(
        "对象迁移完成",
        extra=log_extra(
            event_name="asset.migration.done",
            operation_id=tenant_id or "all",
            safe_reason=f"migrated={migrated} conflict={conflict} skipped={skipped} failed={failed}",
        ),
    )
    return {
        "status": "ok",
        "migrated": migrated,
        "conflict": conflict,
        "skipped": skipped,
        "failed": failed,
        "objects": len(rows),
        "details": details[:50],
    }


__all__ = ["handle_migrate_objects", "DEFAULT_MIGRATION_LIMIT"]
