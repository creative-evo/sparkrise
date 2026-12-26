"""AS-09 media lane verification. No parse task or provider charge."""
from types import SimpleNamespace
from typing import Any

from sparkrise.common.config.settings import get_settings
from sparkrise.common.contracts.errors import NotFoundError, ReasonCode, ValidationError
from sparkrise.common.storage import build_object_storage
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.asset.infrastructure.persistence.repositories import ObjectManifestRepository


async def execute_upload_verify(session: Any, run: dict, envelope: Any, ctx: Any = None,
                                *, lease: dict) -> dict:
    tenant = envelope.scope.tenant_id
    repo = ObjectManifestRepository()
    intent = run["input_ref"]
    row = await repo.get(session, tenant_id=tenant, object_id=intent)
    if (not row or row["library_id"] != run["library_id"] or row["workspace_id"] != run["workspace_id"]
            or row["owner_service"] != "asset" or row["bucket_alias"] != "asset"
            or row["status"] not in ("pending", "active")):
        raise NotFoundError(message="验证意图已失效")
    evidence = run.get("scope_snapshot") or {}
    if row["status"] == "pending":
        from sparkrise.modules.asset.application.object_location import select_storage

        location = await repo.location(session, manifest=row, pending=True)
        if not location:
            raise NotFoundError(message="待验证位置缺失")
        settings = get_settings()
        storage = select_storage(settings, row["bucket_alias"], location,
                                 default=build_object_storage(settings))
        await session.commit()
        source = await _verify_object(
            storage, row,
            SimpleNamespace(object_version=evidence.get("object_version"),
                            object_etag=evidence.get("object_etag"), sha256=row["sha256_hex"]),
            size_bytes=int(row["size_bytes"]),
        )
        if source != "content":
            raise RuntimeError("upload_verification_unknown")
        await repo.verify_seal(session, manifest=row, run_id=run["run_id"],
                               location_id=location["location_id"])
        await repo.mark_ready(
            session, tenant_id=tenant, object_id=intent, expected_revision=int(row["revision"]),
            size_bytes=int(row["size_bytes"]), sha256=bytes.fromhex(row["sha256_hex"]),
            location_id=location["location_id"],
            object_version=row.get("verified_version"), object_etag=row.get("verified_etag"),
        )
    await WorkflowRunRepository("asset").finish(
        session, tenant_id=tenant, run_id=run["run_id"], lease_epoch=int(lease["lease_epoch"]),
        from_status="running", status="succeeded",
    )
    return {"status": "ready", "run_status": "succeeded", "run_id": run["run_id"]}


async def _verify_object(
    storage: Any,
    manifest: dict,
    body: Any,
    *,
    size_bytes: int,
) -> str:
    """读对象元数据 + **独立计算内容 SHA-256** 做服务端校验（66 BUG-03）。

    返回校验依据：

    - ``content``   —— 读到了完整内容、长度与 SHA-256 都与声明一致
    - ``unknown``   —— 读不到（head None / 读取失败）→ 调用方**不得**转 active
      （保留 pending 待复核，绝不拿声明值直接登记）
    - 长度不符 / 摘要不符 → 抛 ``ValidationError``（同长度不同内容必须拒）

    ## None 是「无法确认」，不是「不存在」

    ``common/storage`` 里 ``head_object`` 的文档写得很明确：返回 None 表示
    无法确认，调用方必须当作未知处理，**不能当作不存在**。
    """
    bucket = str(manifest["bucket_alias"])
    object_key = str(manifest["object_key"])
    head = await storage.head_object(bucket=bucket, object_key=object_key)
    if head is None:
        return "unknown"
    head_size = head.get("content_length", head.get("size_bytes", head.get("size")))
    if head.get("content_type") and head["content_type"].split(";")[0].strip() != manifest["mime"]:
        raise ValidationError(message="存储 MIME 不匹配", reason=ReasonCode.VALIDATION_FAILED)
    if body.object_version and body.object_version != head.get("version_id"):
        raise ValidationError(message="存储版本不匹配", reason=ReasonCode.VALIDATION_FAILED)
    if getattr(body, "object_etag", None) and body.object_etag != str(head.get("etag") or "").strip('"'):
        raise ValidationError(message="上传 ETag 不匹配", reason=ReasonCode.VALIDATION_FAILED)
    if head_size is not None and int(head_size) != size_bytes:
        raise ValidationError(
            message=f"对象大小与上报不符（存储 {head_size}，上报 {size_bytes}）",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    # 独立读取内容计算完整 SHA-256（不信客户端声明值）。
    # 用内网预签名 GET，流式读、边读边哈希，避免把大文件整个读进内存。
    actual_sha, actual_size = await _read_object_sha256(storage, bucket, object_key)
    if actual_sha is None:
        # 读不到（网络/403/超时）→ 不能确认，保留待验证，不转 active
        return "unknown"
    if actual_size is not None and int(actual_size) != size_bytes:
        raise ValidationError(
            message=f"对象实际大小与上报不符（存储 {actual_size}，上报 {size_bytes}）",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if actual_sha != body.sha256:
        raise ValidationError(
            message="对象内容摘要与声明不符（SHA-256 不一致）",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    after = await storage.head_object(bucket=bucket, object_key=object_key)
    if not after or any(after.get(k) != head.get(k) for k in ("etag", "version_id", "size", "content_length", "content_type")):
        return "unknown"
    manifest["verified_version"] = head.get("version_id")
    manifest["verified_etag"] = head.get("etag")
    return "content"


async def _read_object_sha256(storage: Any, bucket: str, object_key: str) -> tuple[str | None, int | None]:
    """流式读取对象内容并计算 SHA-256，返回 ``(hex_digest, size)``。

    任何读取失败都返回 ``(None, None)`` —— 由调用方按 unknown 处理，
    不在这里抛（读不到 ≠ 对象不存在，见 ``head_object`` 的三态语义）。
    """
    import hashlib

    import httpx

    try:
        signed = await storage.presign_get_internal(bucket=bucket, object_key=object_key)
    except Exception:
        return (None, None)
    digest = hashlib.sha256()
    total = 0
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(60.0), follow_redirects=False) as client:
            async with client.stream("GET", signed.url) as resp:
                if resp.status_code != 200:
                    return (None, None)
                async for chunk in resp.aiter_bytes():
                    if chunk:
                        digest.update(chunk)
                        total += len(chunk)
                        if total > 512 * 1024 * 1024:
                            return (None, None)
    except Exception:
        return (None, None)
    return (digest.hexdigest(), total)
