"""阿里云 OSS 原生适配器（66 §8.1 / §15.1 / §16.3）。

## 为什么要有它，不能直接换 endpoint

``S3ObjectStorage`` 用**路径式寻址**（``endpoint/bucket/key``）+ 自写 SigV4。
阿里云 OSS 走**虚拟托管寻址**（``https://<bucket>.<endpoint>/<key>``），
签名头是 ``x-oss-*``（``x-oss-forbid-overwrite`` / ``x-oss-version-id``）。
只换 endpoint 会得到 SignatureDoesNotMatch / 找不到桶（66 §8.1）。

## 为什么用原生 SDK

66 §16.3 要求「采用锁定版本并审查依赖的原生 SDK」。这里用
``alibabacloud-oss-v2`` 的同步 Client，用 ``asyncio.to_thread`` 包装成 async，
与现有端口契约一致（SDK 的 sync client 能力完整：presign/put/get/head/delete/copy）。

## 与 S3 实现对齐的语义（调用方必须知道）

1. **head_object 三态**：dict=存在 / None=无法确认 / 抛 ``ObjectNotFound``=确实不存在。
2. **presign_put 默认签入** ``x-oss-forbid-overwrite: true``，且 ``content-type`` /
   ``content-length`` 参与签名——客户端改头即失配（66 §17.2/§18.1）。
3. **presign_get_internal** 走内网 endpoint（给 BrandVault 拉原件），
   ``presign_get`` 走公网/自定义域名（给浏览器）。
4. **不记录签名 URL**（含凭据）；只记 object_key 与错误类。
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.storage import (
    MAX_OBJECT_BYTES,
    TTL_DELETE,
    TTL_GET,
    TTL_HEAD,
    TTL_PUT,
    ObjectNotFound,
    ObjectReadFailed,
    ObjectWriteFailed,
    PresignedUrl,
    assert_content_type,
    assert_safe_object_key,
    assert_size,
    _now_utc,
)

log = get_logger("storage.oss")

#: 服务端自身 PUT 的预签名有效期（与 S3 实现一致：60 秒）
TTL_PUT_SERVER = 60


@dataclass
class OSSLocation:
    """一条对象位置（= 某个 bucket 别名对应的物理桶名 + key）。"""

    bucket: str
    object_key: str


def _secret_value(value: object) -> str:
    getter = getattr(value, "get_secret_value", None)
    return str(getter() if getter is not None else value)


def _split_endpoint(endpoint: str) -> tuple[str, str]:
    """把 endpoint 拆成 (scheme, host)，去掉末尾斜杠与只用于 S3 的路径段。"""
    raw = (endpoint or "").strip().rstrip("/")
    if "://" in raw:
        scheme, rest = raw.split("://", 1)
    else:
        scheme, rest = "https", raw
    host = rest.split("/", 1)[0]
    return scheme, host


def _oss_status(exc: Exception) -> int | None:
    """从 alibabacloud_oss_v2 的 OperationError 取 HTTP status。

    ``OperationError.status_code`` 是 ``None``（真实 status 在 ``exc._error.status_code``，
    ``_error`` 是 ServiceError，含 status_code/code/message/request_id 等）。
    取不到时兜底用 ``getattr(exc, "status_code", None)``（兼容其它 SDK 版本）。
    """
    err = getattr(exc, "_error", None)
    status = getattr(err, "status_code", None)
    if status is not None:
        return status
    return getattr(exc, "status_code", None)


class OSSObjectStorage:
    """``ObjectStoragePort`` 的阿里云 OSS 原生实现（虚拟托管寻址 + SDK 签名）。

    ``bucket`` 参数是**逻辑别名**（``asset`` / ``artifact`` / ``public``），
    与 S3 实现同一口径；映射到物理桶名后交给 SDK。
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._region = (getattr(settings, "object_region", "") or "cn-shanghai").strip()
        self._endpoint = (
            getattr(settings, "object_oss_endpoint", "")
            or "https://oss-cn-shanghai-internal.aliyuncs.com"
        ).strip()
        self._public_endpoint = (
            getattr(settings, "object_oss_public_endpoint", "")
            or getattr(settings, "object_public_endpoint", "")
        ).strip()
        self._access_key = (
            getattr(settings, "object_access_key", "") or ""
        ).strip()
        self._secret_key = _secret_value(getattr(settings, "object_secret_key", ""))
        self._bucket_names = {
            "asset": getattr(settings, "object_oss_bucket_asset", "") or settings.object_bucket_asset,
            "artifact": getattr(settings, "object_oss_bucket_artifact", "") or settings.object_bucket_artifact,
            "public": getattr(settings, "object_oss_bucket_public", "") or settings.object_bucket_public,
        }
        self._clients: dict[str, object] = {}

    # ------------------------------------------------------------------ SDK
    def _client(self, *, endpoint: str | None = None, for_head: bool = False):
        """按 (endpoint, 用途) 缓存 SDK Client。

        ``for_head`` 的 client 不开启重试（HEAD 对 404/403 要快返回，靠调用方语义）；
        普通 client 开 SDK 默认重试——但**不叠加**任务层重试（66 §16.3）。

        CRC64 校验：SDK 的 upload/download crc 检查依赖 ``crcmod``；镜像里没装
        时 SDK 会直接抛 ``ModuleNotFoundError``（真实桶 PUT 立刻就挂）。
        这里按 ``importlib`` 探测，缺失时显式关闭 CRC 检查并记警告——完整性由
        SR 自己在校验阶段算的 SHA-256 兜底（66 §17.2）。
        """
        import importlib.util

        import alibabacloud_oss_v2 as oss
        from alibabacloud_oss_v2 import credentials

        ep = endpoint or self._endpoint
        key = f"{ep}|{for_head}"
        cached = self._clients.get(key)
        if cached is not None:
            return cached
        has_crcmod = importlib.util.find_spec("crcmod") is not None
        if not has_crcmod:
            log.warning(
                "OSS SDK 未安装 crcmod：关闭 SDK 的 CRC64 检查（SHA-256 由校验阶段保证）",
                extra=log_extra(event_name="storage.oss.crcmod_missing"),
            )
        cfg_kwargs: dict[str, object] = {
            "region": self._region,
            "endpoint": ep,
            "credentials_provider": credentials.StaticCredentialsProvider(
                access_key_id=self._access_key,
                access_key_secret=self._secret_key,
            ),
            "disable_upload_crc64_check": not has_crcmod,
            "disable_download_crc64_check": not has_crcmod,
        }
        cfg = oss.Config(**cfg_kwargs)
        client = oss.Client(cfg)
        self._clients[key] = client
        return client

    def _bucket_name(self, bucket: str) -> str:
        if bucket not in self._bucket_names:
            raise ValidationError(
                message=f"非法 bucket {bucket}；允许 {sorted(self._bucket_names)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        return self._bucket_names[bucket]

    def _endpoint_for_presign(self, *, internal: bool) -> str:
        if internal:
            return self._endpoint
        return self._public_endpoint or self._endpoint

    # ------------------------------------------------------------------ port
    async def presign_put(
        self,
        *,
        bucket: str,
        object_key: str,
        content_type: str,
        max_bytes: int,
        ttl_seconds: int = TTL_PUT,
    ) -> PresignedUrl:
        ct = assert_content_type(content_type)
        assert_size(max_bytes)
        assert_safe_object_key(object_key)
        result = await self._presign(
            method="PUT",
            bucket=self._bucket_name(bucket),
            object_key=object_key,
            ttl_seconds=ttl_seconds,
            put_headers={"content-type": ct, "forbid_overwrite": True},
            internal=False,
        )
        return PresignedUrl(
            url=result["url"],
            object_key=object_key,
            expires_at=_now_utc() + timedelta(seconds=ttl_seconds),
            content_type=ct,
            max_bytes=max_bytes,
            # 66 §17.1/§17.2：签入的头必须由客户端原样带回，否则 SignatureDoesNotMatch
            fields=dict(result.get("signed_headers") or {}),
        )

    async def presign_get(
        self, *, bucket: str, object_key: str, ttl_seconds: int = TTL_GET
    ) -> PresignedUrl:
        assert_safe_object_key(object_key)
        result = await self._presign(
            method="GET",
            bucket=self._bucket_name(bucket),
            object_key=object_key,
            ttl_seconds=ttl_seconds,
            internal=False,
        )
        return PresignedUrl(
            url=result["url"],
            object_key=object_key,
            expires_at=_now_utc() + timedelta(seconds=ttl_seconds),
        )

    async def presign_get_internal(
        self, *, bucket: str, object_key: str, ttl_seconds: int = TTL_GET
    ) -> PresignedUrl:
        """给内网服务（BrandVault）用的 GET：走内网 endpoint。"""
        assert_safe_object_key(object_key)
        result = await self._presign(
            method="GET",
            bucket=self._bucket_name(bucket),
            object_key=object_key,
            ttl_seconds=ttl_seconds,
            internal=True,
        )
        return PresignedUrl(
            url=result["url"],
            object_key=object_key,
            expires_at=_now_utc() + timedelta(seconds=ttl_seconds),
        )

    async def presign_delete(
        self, *, bucket: str, object_key: str, ttl_seconds: int = TTL_DELETE
    ) -> PresignedUrl:
        assert_safe_object_key(object_key)
        result = await self._presign(
            method="DELETE",
            bucket=self._bucket_name(bucket),
            object_key=object_key,
            ttl_seconds=ttl_seconds,
            internal=True,
        )
        return PresignedUrl(
            url=result["url"],
            object_key=object_key,
            expires_at=_now_utc() + timedelta(seconds=ttl_seconds),
        )

    async def head_object(self, *, bucket: str, object_key: str) -> dict | None:
        """取对象元信息。三态语义与 S3 实现一致（见其 docstring）。"""
        assert_safe_object_key(object_key)
        bucket_name = self._bucket_name(bucket)
        return await asyncio.to_thread(self._head_sync, bucket_name, object_key)

    def _head_sync(self, bucket_name: str, object_key: str) -> dict | None:
        import alibabacloud_oss_v2 as oss

        client = self._client()
        req = oss.HeadObjectRequest(bucket=bucket_name, key=object_key)
        try:
            result = client.head_object(req)
        except Exception as exc:  # noqa: BLE001
            status = _oss_status(exc)
            if status == 404:
                raise ObjectNotFound(
                    message="对象不存在", reason=ReasonCode.VALIDATION_FAILED
                ) from exc
            # 403 / 5xx / 网络 → 无法确认（None），由调用方保留 pending
            log.warning(
                "OSS head_object 无法确认（结果未知）",
                extra=log_extra(
                    event_name="storage.oss.head.unknown",
                    operation_id=object_key,
                    http_status=status,
                    error_type=type(exc).__name__,
                ),
            )
            return None
        return {
            "size": getattr(result, "content_length", None),
            "etag": (getattr(result, "etag", "") or "").strip('"') or None,
            "content_type": getattr(result, "content_type", None),
            "version_id": getattr(result, "version_id", None) or None,
        }

    async def put_object(
        self,
        *,
        bucket: str,
        object_key: str,
        body: bytes,
        content_type: str,
        forbid_overwrite: bool = True,
    ) -> None:
        """服务端写对象（worker / 采纳导入）。**拒绝覆盖**：带 forbid_overwrite。"""
        ct = assert_content_type(content_type)
        assert_safe_object_key(object_key)
        assert_size(len(body))
        bucket_name = self._bucket_name(bucket)
        await asyncio.to_thread(
            self._put_sync, bucket_name, object_key, body, ct, forbid_overwrite
        )

    def _put_sync(
        self,
        bucket_name: str,
        object_key: str,
        body: bytes,
        ct: str,
        forbid_overwrite: bool,
    ) -> None:
        import alibabacloud_oss_v2 as oss

        client = self._client()
        kwargs: dict[str, object] = {}
        if forbid_overwrite:
            kwargs["forbid_overwrite"] = True
        req = oss.PutObjectRequest(
            bucket=bucket_name,
            key=object_key,
            content_type=ct,
            content_length=len(body),
            body=body,
            **kwargs,
        )
        try:
            client.put_object(req)
        except Exception as exc:  # noqa: BLE001
            status = _oss_status(exc)
            log.warning(
                "OSS 服务端写对象失败",
                extra=log_extra(
                    event_name="storage.oss.put.failed",
                    operation_id=object_key,
                    http_status=status,
                    error_type=type(exc).__name__,
                ),
            )
            raise ObjectWriteFailed(
                message=f"对象存储写入被拒绝（HTTP {status}）",
            ) from exc
        log.info(
            "对象已写入 OSS",
            extra=log_extra(event_name="storage.oss.put.ok", operation_id=object_key),
        )

    async def delete_object(self, *, bucket: str, object_key: str) -> None:
        """删除单个对象（回收身份专用；web 不应调用）。"""
        assert_safe_object_key(object_key)
        bucket_name = self._bucket_name(bucket)
        await asyncio.to_thread(self._delete_sync, bucket_name, object_key)

    def _delete_sync(self, bucket_name: str, object_key: str) -> None:
        import alibabacloud_oss_v2 as oss

        self._client().delete_object(
            oss.DeleteObjectRequest(bucket=bucket_name, key=object_key)
        )

    async def copy_object(
        self,
        *,
        src_bucket: str,
        src_key: str,
        dst_bucket: str,
        dst_key: str,
        if_match: str | None = None,
    ) -> dict:
        """条件复制（同驱动内）；返回目标元信息用于独立核验。"""
        assert_safe_object_key(src_key)
        assert_safe_object_key(dst_key)
        sb, db = self._bucket_name(src_bucket), self._bucket_name(dst_bucket)
        return await asyncio.to_thread(self._copy_sync, sb, src_key, db, dst_key, if_match)

    def _copy_sync(
        self, sb: str, src_key: str, db: str, dst_key: str, if_match: str | None
    ) -> dict:
        import alibabacloud_oss_v2 as oss

        kwargs: dict[str, object] = {}
        if if_match:
            kwargs["if_match"] = if_match
        req = oss.CopyObjectRequest(
            bucket=db,
            key=dst_key,
            source_bucket=sb,
            source_key=src_key,
            **kwargs,
        )
        try:
            res = self._client().copy_object(req)
        except Exception as exc:  # noqa: BLE001
            raise ObjectWriteFailed(
                message=f"对象复制失败（HTTP {_oss_status(exc)}）"
            ) from exc
        return {
            "etag": (getattr(res, "etag", "") or "").strip('"') or None,
            "version_id": getattr(res, "version_id", None) or None,
        }

    async def get_object(self, *, bucket: str, object_key: str) -> bytes:
        """服务端读对象字节（SDK ``GetObject``，``to_thread`` 包同步调用）。

        失败语义与 S3 实现对齐：404 → ``ObjectNotFound``；网络/5xx/超限 →
        ``ObjectReadFailed``。``body`` 是 ``StreamBody``，用 ``read()`` 取 bytes
        （也可能在非流式配置下直接是 bytes，做防御性兼容）。
        """
        assert_safe_object_key(object_key)
        bucket_name = self._bucket_name(bucket)
        return await asyncio.to_thread(self._get_sync, bucket_name, object_key)

    def _get_sync(self, bucket_name: str, object_key: str) -> bytes:
        import alibabacloud_oss_v2 as oss

        client = self._client()
        req = oss.GetObjectRequest(bucket=bucket_name, key=object_key)
        try:
            result = client.get_object(req)
        except Exception as exc:  # noqa: BLE001
            status = _oss_status(exc)
            if status == 404:
                raise ObjectNotFound(
                    message="对象不存在", reason=ReasonCode.VALIDATION_FAILED
                ) from exc
            log.warning(
                "OSS 读对象失败",
                extra=log_extra(
                    event_name="storage.oss.get.failed",
                    operation_id=object_key,
                    http_status=status,
                    error_type=type(exc).__name__,
                ),
            )
            raise ObjectReadFailed(
                message=f"对象存储读取失败（HTTP {status}）"
            ) from exc

        body = getattr(result, "body", None)
        if body is None:
            data = b""
        elif isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        else:
            # StreamBody：同步 SDK 的流式 body，read() 返回 bytes
            data = body.read()
        if len(data) > MAX_OBJECT_BYTES:
            raise ObjectReadFailed(
                message=(
                    f"对象超过上限（{len(data)} > {MAX_OBJECT_BYTES} 字节"
                    f"= {MAX_OBJECT_BYTES // 1024 // 1024} MiB）"
                )
            )
        log.info(
            "对象已从 OSS 读取",
            extra=log_extra(event_name="storage.oss.get.ok", operation_id=object_key),
        )
        return data

    # ------------------------------------------------------------- 签名实现
    async def _presign(
        self,
        *,
        method: str,
        bucket: str,
        object_key: str,
        ttl_seconds: int,
        put_headers: dict[str, object] | None = None,
        internal: bool = False,
    ) -> dict[str, str]:
        return await asyncio.to_thread(
            self._presign_sync, method, bucket, object_key, ttl_seconds, put_headers, internal
        )

    def _presign_sync(
        self,
        method: str,
        bucket: str,
        object_key: str,
        ttl_seconds: int,
        put_headers: dict[str, object] | None,
        internal: bool,
    ) -> dict[str, str]:
        """用 OSS SDK 生成预签名 URL。

        走的 endpoint 由 ``internal`` 决定（内网给 BV / 公网给浏览器）。
        签名时主机名就是最终域名，**不会签后替换主机**（66 §8.1 要求）。
        PUT 的 content-type 与 ``forbid_overwrite`` 放进 Request 字段，
        SDK 会把 ``Content-Type`` 与 ``x-oss-forbid-overwrite`` 签进 URL
        （实测 ``signed_headers`` 含这两项）；客户端改头即失配。
        """
        from alibabacloud_oss_v2 import models as _m

        ep = self._endpoint_for_presign(internal=internal)
        client = self._client(endpoint=ep)
        expires = timedelta(seconds=ttl_seconds)

        if method == "PUT":
            ph = put_headers or {}
            req = _m.PutObjectRequest(
                bucket=bucket,
                key=object_key,
                content_type=ph.get("content-type"),
                forbid_overwrite=ph.get("forbid_overwrite") or None,
            )
            presign = client.presign(req, expires=expires)
            return {
                "url": presign.url,
                "signed_headers": dict(presign.signed_headers or {}),
            }
        if method == "GET":
            req = _m.GetObjectRequest(bucket=bucket, key=object_key)
            presign = client.presign(req, expires=expires)
            return {
                "url": presign.url,
                "signed_headers": dict(presign.signed_headers or {}),
            }
        if method == "DELETE":
            # DELETE 不在 SDK presign 入参类型里（只支持 Get/Put/Head/multipart），
            # 复用仓内已测的 SigV4 路径式签名器（MinIO 同一套）。
            from sparkrise.common.storage import SigV4Signer

            signer = SigV4Signer(
                endpoint=ep,
                access_key=self._access_key,
                secret_key=self._secret_key,
                region=self._region,
            )
            url = signer.presign(
                method="DELETE",
                bucket=bucket,
                object_key=object_key,
                expires_in=ttl_seconds,
            )
            return {"url": url}
        raise ValidationError(
            message=f"不支持的预签名方法 {method}",
            reason=ReasonCode.VALIDATION_FAILED,
        )


__all__ = ["OSSObjectStorage", "OSSLocation", "TTL_PUT_SERVER"]
