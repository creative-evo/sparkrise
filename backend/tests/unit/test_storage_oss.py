"""阿里云 OSS 原生适配器单测（66 §8.1/§15.1/§16.3）。

不连真实桶：验证的是「虚拟托管寻址 + 签入防覆盖头 + 三态 head_object +
工厂按 object_driver 选实现」这些可离线判定的合同点。真实桶读写归 M4（凭据后）。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from sparkrise.common.contracts.errors import ValidationError
from sparkrise.common.storage import S3ObjectStorage, build_object_storage
from sparkrise.common.storage.oss import OSSObjectStorage


def _settings(**kw):
    base = dict(
        environment=SimpleNamespace(value="staging"),
        object_driver="oss",
        object_region="cn-shanghai",
        object_endpoint="http://sr-minio:9000",
        object_public_endpoint="",
        object_oss_endpoint="https://oss-cn-shanghai-internal.aliyuncs.com",
        object_oss_public_endpoint="",
        object_access_key="AKTEST",
        object_secret_key="SKTEST",
        object_bucket_asset="sparkrise-assets",
        object_bucket_artifact="sparkrise-artifacts",
        object_bucket_public="sparkrise-public",
        object_oss_bucket_asset="sparkrise-assets",
        object_oss_bucket_artifact="sparkrise-artifacts",
        object_oss_bucket_public="sparkrise-public",
    )
    base.update(kw)
    return SimpleNamespace(**base)


class TestOssPresign:
    def test_presign_put_is_virtual_hosted_and_signs_forbid_overwrite(self):
        s = _settings()
        o = OSSObjectStorage(s)
        r = o._presign_sync(
            "PUT", "sparkrise-assets", "assets/t/2026/12/x.mp4", 600,
            {"content-type": "video/mp4", "forbid_overwrite": True}, False,
        )
        url = r["url"]
        # 虚拟托管寻址：bucket 作为子域，而不是路径 /bucket/key
        assert url.startswith("https://sparkrise-assets.oss-cn-shanghai-internal.aliyuncs.com/")
        assert "x-oss-signature-version=OSS4-HMAC-SHA256" in url
        assert "x-oss-forbid-overwrite" in url or "x-oss-forbid-overwrite" in r["signed_headers"]
        assert r["signed_headers"].get("x-oss-forbid-overwrite") == "true"
        assert r["signed_headers"].get("Content-Type") == "video/mp4"

    def test_presign_get_uses_internal_or_public_endpoint(self):
        o = OSSObjectStorage(_settings(object_oss_public_endpoint="https://cdn.example.com"))
        internal = o._presign_sync("GET", "sparkrise-assets", "k", 300, None, True)
        public = o._presign_sync("GET", "sparkrise-assets", "k", 300, None, False)
        assert "oss-cn-shanghai-internal.aliyuncs.com" in internal["url"]
        assert "cdn.example.com" in public["url"]

    async def test_presign_put_rejects_oversize_and_bad_content_type(self):
        o = OSSObjectStorage(_settings())
        with pytest.raises(ValidationError):
            await o.presign_put(bucket="asset", object_key="assets/t/1.mp4",
                                 content_type="application/x-evil", max_bytes=1)

    async def test_unknown_bucket_alias_rejected(self):
        o = OSSObjectStorage(_settings())
        with pytest.raises(ValidationError):
            await o.presign_get(bucket="nope", object_key="k")


class TestOssFactory:
    def test_driver_s3_returns_s3_impl(self):
        s = _settings(object_driver="s3")
        assert isinstance(build_object_storage(s), S3ObjectStorage)

    def test_driver_oss_returns_oss_impl(self):
        s = _settings(object_driver="oss")
        assert isinstance(build_object_storage(s), OSSObjectStorage)

    def test_oss_driver_without_creds_falls_back_in_staging_memory(self):
        from sparkrise.common.storage import InMemoryObjectStorage
        s = _settings(object_driver="oss", object_access_key="", object_secret_key="")
        assert isinstance(build_object_storage(s), InMemoryObjectStorage)


class TestOssGetObject:
    """OSS ``get_object`` 读字节（mock SDK client，不连网）。

    真实桶读写归 M4（凭据后）；这里只验证「把 ``StreamBody`` 读成 bytes」与
    「404 → ObjectNotFound」的合同。
    """

    def test_reads_stream_body(self, monkeypatch):
        class _Body:
            def read(self):
                return b"video-bytes"

        class _Result:
            body = _Body()

        class _Client:
            def get_object(self, req):
                return _Result()

        o = OSSObjectStorage(_settings())
        monkeypatch.setattr(o, "_client", lambda *a, **k: _Client())
        data = asyncio.run(o.get_object(bucket="asset", object_key="assets/t/1.mp4"))
        assert data == b"video-bytes"

    def test_404_raises_object_not_found(self, monkeypatch):
        from sparkrise.common.storage import ObjectNotFound

        class _OssError(Exception):
            def __init__(self):
                self._error = SimpleNamespace(status_code=404)

        class _Client:
            def get_object(self, req):
                raise _OssError()

        o = OSSObjectStorage(_settings())
        monkeypatch.setattr(o, "_client", lambda *a, **k: _Client())
        with pytest.raises(ObjectNotFound):
            asyncio.run(o.get_object(bucket="asset", object_key="assets/t/1.mp4"))

    def test_other_error_raises_object_read_failed(self, monkeypatch):
        from sparkrise.common.storage import ObjectReadFailed

        class _OssError(Exception):
            def __init__(self):
                self._error = SimpleNamespace(status_code=500)

        class _Client:
            def get_object(self, req):
                raise _OssError()

        o = OSSObjectStorage(_settings())
        monkeypatch.setattr(o, "_client", lambda *a, **k: _Client())
        with pytest.raises(ObjectReadFailed):
            asyncio.run(o.get_object(bucket="asset", object_key="assets/t/1.mp4"))
