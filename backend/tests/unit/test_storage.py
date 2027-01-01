"""对象存储端口契约测试。

`UE-storage-01`（P0）：素材库上传入口。

SigV4 正确性用 **AWS 官方测试向量**验证——这是唯一可信的验证方式，
自己拼一个 URL 看它长得像不像没有意义。
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import warnings
from datetime import UTC, datetime

import pytest

from sparkrise.common.contracts.errors import (
    ForbiddenError,
    ValidationError,
)
from sparkrise.common.storage import (
    ALLOWED_CONTENT_TYPES,
    BUCKETS,
    MAX_OBJECT_BYTES,
    TTL_DELETE,
    TTL_GET,
    TTL_PUT,
    InMemoryObjectStorage,
    SigV4Signer,
    _canonical_headers,
    _signing_key,
    _uri_encode,
    assert_content_type,
    assert_owns_key,
    assert_size,
    build_object_key,
)


class TestSigV4TestVectors:
    """**用 AWS 官方测试向量验证**，不是"看起来对"。"""

    def test_signing_key_matches_official_vector(self) -> None:
        """AWS SigV4 签名密钥派生链的官方示例值。

        源：AWS General Reference — Signature Version 4
        secret = ``wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY``
        date = 20120215, region = us-east-1, service = iam

        这是**四层 HMAC 链**（AWS4+secret → date → region → service →
        aws4_request）。任何一层参数顺序错了，结果就完全不同。
        """
        sk = _signing_key(
            "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY",
            "20120215",
            "us-east-1",
            "iam",
        )
        assert sk.hex() == (
            "f4780e2d9f65fa895f9c67b32ce1baf0"
            "b0d8a43505a000a1a9e090d414db404d"
        )

    def test_signing_key_differs_by_region(self) -> None:
        """region 变了密钥必须变——否则跨区域签名会混。"""
        a = _signing_key("s", "20260101", "us-east-1", "s3")
        b = _signing_key("s", "20260101", "cn-north-1", "s3")
        assert a != b

    def test_signing_key_differs_by_service(self) -> None:
        a = _signing_key("s", "20260101", "us-east-1", "s3")
        b = _signing_key("s", "20260101", "us-east-1", "iam")
        assert a != b


class TestUriEncode:
    """SigV4 的 URI 编码规则与标准 ``quote`` **不同**。"""

    def test_space_becomes_percent20(self) -> None:
        assert _uri_encode("a b") == "a%20b"

    def test_slash_is_encoded_for_query(self) -> None:
        assert _uri_encode("a/b") == "a%2Fb"

    def test_tilde_unreserved(self) -> None:
        """``~`` 是 RFC 3986 的非保留字符，**不能编码成 %7E**。

        标准 ``quote`` 默认保留 ``~``，但很多手写实现会编码它——
        一旦编码，签名就与服务端不一致。
        """
        assert _uri_encode("a~b") == "a~b"

    def test_star_and_quote_encoded(self) -> None:
        """``*`` 与 ``'`` 必须编码——标准 ``quote`` 默认**不编码**它们。

        这是最常踩的两个字符。
        """
        assert _uri_encode("a*b") == "a%2Ab"
        assert _uri_encode("a'b") == "a%27b"

    def test_slash_kept_for_path(self) -> None:
        """路径里 ``/`` 是分隔符，不编码。"""
        assert _uri_encode("a/b", encode_slash=False) == "a/b"


class TestCanonicalHeaders:
    def test_lowercased_and_sorted(self) -> None:
        c, signed = _canonical_headers(
            {"Content-Type": "video/mp4", "Host": "x.com", "X-Amz-Date": "D"}
        )
        assert c == (
            "content-type:video/mp4\nhost:x.com\nx-amz-date:D\n"
        )
        assert signed == "content-type;host;x-amz-date"

    def test_values_trimmed_and_collapsed(self) -> None:
        """值要去首尾空格并合并内部连续空格——否则 ``a  b`` 与 ``a b``
        会算出不同签名。"""
        c, _ = _canonical_headers({"X": "  a   b  "})
        assert c == "x:a b\n"

    def test_signed_headers_order_matches_canonical(self) -> None:
        """``signed_headers`` 的顺序必须与 canonical headers 一致。"""
        c, signed = _canonical_headers({"b": "1", "a": "2", "c": "3"})
        names = [ln.split(":")[0] for ln in c.strip().split("\n")]
        assert names == signed.split(";")


class TestPresignUrl:
    def test_contains_required_params(self) -> None:
        s = SigV4Signer(
            endpoint="http://127.0.0.1:9000", access_key="AK", secret_key="SK"
        )
        url = s.presign(
            method="PUT", bucket="b", object_key="k/a.mp4", expires_in=600
        )
        for p in (
            "X-Amz-Algorithm=AWS4-HMAC-SHA256",
            "X-Amz-Credential=",
            "X-Amz-Date=",
            "X-Amz-Expires=600",
            "X-Amz-SignedHeaders=",
            "X-Amz-Signature=",
        ):
            assert p in url, p

    def test_signature_is_64_hex(self) -> None:
        s = SigV4Signer(endpoint="http://h", access_key="AK", secret_key="SK")
        url = s.presign(method="GET", bucket="b", object_key="k", expires_in=60)
        sig = re.search(r"X-Amz-Signature=([0-9a-f]+)", url)
        assert sig is not None
        assert len(sig.group(1)) == 64

    def test_different_method_different_signature(self) -> None:
        """PUT 与 GET 的签名必须不同——否则可以用上传链接下载。"""
        s = SigV4Signer(endpoint="http://h", access_key="AK", secret_key="SK")
        put = s.presign(method="PUT", bucket="b", object_key="k", expires_in=60)
        get = s.presign(method="GET", bucket="b", object_key="k", expires_in=60)
        put_sig = re.search(r"X-Amz-Signature=([0-9a-f]+)", put).group(1)
        get_sig = re.search(r"X-Amz-Signature=([0-9a-f]+)", get).group(1)
        assert put_sig != get_sig

    def test_path_segments_encoded(self) -> None:
        """对象键里的特殊字符要编码，斜杠保留。"""
        s = SigV4Signer(endpoint="http://h", access_key="AK", secret_key="SK")
        url = s.presign(
            method="GET", bucket="b", object_key="a b/c d.mp4", expires_in=60
        )
        assert "a%20b/c%20d.mp4" in url

    def test_expires_upper_bound(self) -> None:
        """SigV4 上限 7 天（604800 秒）。超过早报错，不等服务端拒绝。"""
        s = SigV4Signer(endpoint="http://h", access_key="AK", secret_key="SK")
        with pytest.raises(ValidationError, match="604800"):
            s.presign(method="GET", bucket="b", object_key="k", expires_in=604801)

    def test_expires_lower_bound(self) -> None:
        s = SigV4Signer(endpoint="http://h", access_key="AK", secret_key="SK")
        with pytest.raises(ValidationError):
            s.presign(method="GET", bucket="b", object_key="k", expires_in=0)

    def test_endpoint_path_prefix_included(self) -> None:
        """MinIO 挂在反向代理下时 endpoint 带 path 前缀，必须算进签名。"""
        s = SigV4Signer(
            endpoint="http://h/s3-prefix", access_key="AK", secret_key="SK"
        )
        url = s.presign(method="GET", bucket="b", object_key="k", expires_in=60)
        assert "/s3-prefix/b/k" in url


class TestObjectKey:
    def test_contains_tenant(self) -> None:
        """**对象键必须含 tenant**——否则无法从 key 本身校验归属。"""
        k = build_object_key(bucket="asset", tenant_id="tnt_1", ext="mp4")
        assert k.startswith("assets/tnt_1/")

    def test_has_year_month(self) -> None:
        """`yyyy/mm` 分段——避免单目录对象过多（S3 顺序扫描会慢）。"""
        k = build_object_key(
            bucket="asset", tenant_id="t", ext="png",
            at=datetime(2026, 12, 11, tzinfo=UTC),
        )
        assert "/2026/12/" in k

    def test_random_name_not_client_filename(self) -> None:
        """**不用客户端文件名**——``../../etc/passwd`` 之类是注入面。"""
        k1 = build_object_key(bucket="asset", tenant_id="t", ext="png")
        k2 = build_object_key(bucket="asset", tenant_id="t", ext="png")
        assert k1 != k2
        assert ".." not in k1
        assert "/etc/" not in k1

    def test_rejects_path_traversal_in_ext(self) -> None:
        with pytest.raises(ValidationError, match="扩展名"):
            build_object_key(bucket="asset", tenant_id="t", ext="../../etc/passwd")

    def test_rejects_bad_bucket(self) -> None:
        with pytest.raises(ValidationError, match="bucket"):
            build_object_key(bucket="evil", tenant_id="t", ext="png")

    def test_rejects_empty_tenant(self) -> None:
        with pytest.raises(ValidationError, match="tenant_id"):
            build_object_key(bucket="asset", tenant_id="  ", ext="png")

    def test_prefix_per_bucket(self) -> None:
        assert build_object_key(
            bucket="asset", tenant_id="t", ext="p"
        ).startswith("assets/")
        assert build_object_key(
            bucket="artifact", tenant_id="t", ext="p"
        ).startswith("artifacts/")
        assert build_object_key(
            bucket="public", tenant_id="t", ext="p"
        ).startswith("public/")


class TestOwnsKey:
    """**签 get/delete 前必须校验归属**，否则可越权下载。"""

    def test_own_key_passes(self) -> None:
        k = build_object_key(bucket="asset", tenant_id="tnt_1", ext="mp4")
        assert_owns_key(object_key=k, tenant_id="tnt_1", bucket="asset")

    def test_other_tenant_key_rejected(self) -> None:
        """租户 A 拿到租户 B 的 key，必须拒绝。

        这是「对象键含 tenant」的直接用途——归属可从 key 验证，不必查库。
        """
        k = build_object_key(bucket="asset", tenant_id="tnt_2", ext="mp4")
        with pytest.raises(ForbiddenError, match="无权访问"):
            assert_owns_key(object_key=k, tenant_id="tnt_1", bucket="asset")

    def test_rejects_wrong_bucket_prefix(self) -> None:
        k = build_object_key(bucket="public", tenant_id="t", ext="p")
        with pytest.raises(ForbiddenError):
            assert_owns_key(object_key=k, tenant_id="t", bucket="asset")

    def test_error_does_not_leak_existence(self) -> None:
        """报「无权访问」而非「不存在」——不暴露存在性。"""
        k = "assets/other/x.png"
        with pytest.raises(ForbiddenError) as ei:
            assert_owns_key(object_key=k, tenant_id="mine", bucket="asset")
        assert "不存在" not in ei.value.message


class TestContentType:
    def test_allowed(self) -> None:
        assert assert_content_type("video/mp4") == "video/mp4"

    def test_strips_charset(self) -> None:
        assert assert_content_type("application/json; charset=utf-8") == "application/json"

    def test_case_insensitive(self) -> None:
        assert assert_content_type("IMAGE/PNG") == "image/png"

    def test_rejects_executable(self) -> None:
        """**不信客户端声明的 MIME**，但至少要挡住明显的可执行类型。"""
        for bad in ("application/x-msdownload", "text/html", "application/x-sh"):
            with pytest.raises(ValidationError):
                assert_content_type(bad)

    def test_whitelist_size_reasonable(self) -> None:
        """白名单要覆盖常见素材，但**不能做成万能放行**。"""
        assert len(ALLOWED_CONTENT_TYPES) < 40
        assert "video/mp4" in ALLOWED_CONTENT_TYPES
        assert "image/png" in ALLOWED_CONTENT_TYPES


class TestSize:
    def test_positive(self) -> None:
        assert assert_size(1) == 1

    def test_zero_rejected(self) -> None:
        with pytest.raises(ValidationError, match="> 0"):
            assert_size(0)

    def test_over_limit_rejected(self) -> None:
        """**在签名时拒绝**超大文件，不等传完才发现。"""
        with pytest.raises(ValidationError, match="超过上限"):
            assert_size(MAX_OBJECT_BYTES + 1)

    def test_at_limit_ok(self) -> None:
        assert assert_size(MAX_OBJECT_BYTES) == MAX_OBJECT_BYTES


class TestInMemoryImpl:
    @pytest.mark.asyncio
    async def test_records_puts(self) -> None:
        s = InMemoryObjectStorage()
        await s.presign_put(
            bucket="asset", object_key="k", content_type="video/mp4",
            max_bytes=1024,
        )
        assert len(s.puts) == 1
        assert s.puts[0]["content_type"] == "video/mp4"

    @pytest.mark.asyncio
    async def test_put_validates(self) -> None:
        s = InMemoryObjectStorage()
        with pytest.raises(ValidationError):
            await s.presign_put(
                bucket="asset", object_key="k", content_type="text/html",
                max_bytes=1,
            )

    @pytest.mark.asyncio
    async def test_head_none_means_unknown(self) -> None:
        """``head_object`` 返回 None 表示**未知**，不是「不存在」。

        `24` §16「unknown 不伪报」——调用方必须区分这两者。
        """
        s = InMemoryObjectStorage()
        assert await s.head_object(bucket="asset", object_key="nope") is None


class TestGetObject:
    """服务端读对象字节（worker 发平台 / 本地处理用）。

    P1：这是 media_loader 的前置——抖音官方直连要后端读成品字节再上传，
    不能只给签名 URL。
    """

    def test_declared_on_protocol(self) -> None:
        """读端口必须在 ``ObjectStoragePort`` 协议上声明，实现才对齐。"""
        from sparkrise.common.storage import ObjectStoragePort

        assert "get_object" in ObjectStoragePort.__dict__

    @pytest.mark.asyncio
    async def test_inmemory_roundtrip(self) -> None:
        """写进去的字节能原样读回。"""
        s = InMemoryObjectStorage()
        await s.put_object(
            bucket="asset", object_key="assets/t/1.mp4",
            body=b"video-bytes", content_type="video/mp4",
        )
        assert await s.get_object(bucket="asset", object_key="assets/t/1.mp4") == b"video-bytes"

    @pytest.mark.asyncio
    async def test_inmemory_missing_raises_object_not_found(self) -> None:
        """缺失必须抛 ``ObjectNotFound``，不是返回空串。"""
        from sparkrise.common.storage import ObjectNotFound

        s = InMemoryObjectStorage()
        with pytest.raises(ObjectNotFound):
            await s.get_object(bucket="asset", object_key="assets/t/nope.mp4")

    @pytest.mark.asyncio
    async def test_inmemory_rejects_unsafe_key(self) -> None:
        """读同样要走 ``assert_safe_object_key``，防路径穿越。"""
        s = InMemoryObjectStorage()
        with pytest.raises(ValidationError):
            await s.get_object(bucket="asset", object_key="../../etc/passwd")

    def test_s3_get_object_uses_internal_signer(self) -> None:
        """读对象必须走内网端点 ``self._signer``，不是公网 ``self._public_signer``。

        公网端点是给浏览器签名的（可能带自签证书），worker 读 bytes 绕公网
        会失败。与 ``put_object`` / ``delete_object`` 同口径。
        """
        import inspect

        from sparkrise.common.storage import S3ObjectStorage

        src = inspect.getsource(S3ObjectStorage.get_object)
        assert "self._signer.presign(" in src
        assert 'method="GET"' in src
        assert "self._public_signer" not in src


class TestTtlPolicy:
    def test_put_longer_than_get(self) -> None:
        """上传需要更长时间（大文件），下载更快——所以 PUT TTL 应更长。"""
        assert TTL_PUT > TTL_GET

    def test_delete_shortest(self) -> None:
        """破坏性操作窗口越短越好。"""
        assert TTL_DELETE < TTL_GET < TTL_PUT

    def test_all_within_sigv4_limit(self) -> None:
        for t in (TTL_PUT, TTL_GET, TTL_DELETE):
            assert 0 < t <= 604800


class TestBuckets:
    def test_three_buckets(self) -> None:
        assert BUCKETS == {"asset", "artifact", "public"}

    def test_matches_settings(self) -> None:
        """三个桶必须与 `Settings` 里定义的一致。"""
        from sparkrise.common.config.settings import Settings

        s = Settings()
        assert s.object_bucket_asset
        assert s.object_bucket_artifact
        assert s.object_bucket_public


class TestHeadObjectTriState:
    """``head_object`` 的**三态语义**——把 None 当"不存在"会让上传随机失败。

    这是 WL-166 修的一个真实设计缺陷：
    `S3ObjectStorage.head_object` 原本恒返回 None（未接 httpx），
    如果调用方按「None = 不存在」处理，**线上所有上传都会 409**，
    而且网络抖动也会让已存在的对象被判缺失。
    """

    def test_object_not_found_is_exception_not_none(self) -> None:
        """「确实不存在」用异常表达，不用 None。

        否则调用方无法区分「网络失败」与「真不存在」。
        """
        from sparkrise.common.storage import ObjectNotFound

        e = ObjectNotFound(message="对象不存在")
        assert "不存在" in e.message

    def test_object_not_found_is_notfound_error(self) -> None:
        """继承 ``NotFoundError``，路由层能直接翻成 404。"""
        from sparkrise.common.contracts.errors import NotFoundError
        from sparkrise.common.storage import ObjectNotFound

        assert issubclass(ObjectNotFound, NotFoundError)

    @pytest.mark.asyncio
    async def test_network_error_returns_none(self) -> None:
        """网络失败 → ``None``（未知），不是异常。"""
        import httpx

        from sparkrise.common.config.settings import Settings
        from sparkrise.common.storage import S3ObjectStorage

        s = Settings()
        storage = S3ObjectStorage(s)
        # 指向一个必然连不上的地址
        storage._signer.endpoint = "http://127.0.0.1:1"
        out = await storage.head_object(bucket="asset", object_key="a/b.mp4")
        assert out is None

    def test_uses_range_get_not_head(self) -> None:
        """用 ``Range: bytes=0-0`` 的 GET，不用 HEAD。

        很多 S3 兼容实现对 HEAD 的 canonical request 有差异。
        """
        import inspect

        from sparkrise.common.storage import S3ObjectStorage

        src = inspect.getsource(S3ObjectStorage.head_object)
        assert "bytes=0-0" in src
        assert "method=\"GET\"" in src

    def test_parses_total_from_content_range(self) -> None:
        """206 响应里总长度在 ``Content-Range: bytes 0-0/<total>``。

        直接读 ``content-length`` 会得到 1（只请求了 1 字节）——
        必须从 content-range 解析，否则大小校验永远失败。
        """
        import inspect

        from sparkrise.common.storage import S3ObjectStorage

        src = inspect.getsource(S3ObjectStorage.head_object)
        assert "content-range" in src
        assert 'rsplit("/", 1)' in src

    def test_404_raises_but_5xx_returns_none(self) -> None:
        """404 → 异常；403/5xx → None（未知）。

        签名过期导致的 403 不能当「不存在」，否则会把好对象误判。
        """
        import inspect

        from sparkrise.common.storage import S3ObjectStorage

        src = inspect.getsource(S3ObjectStorage.head_object)
        assert "status_code == 404" in src
        assert "ObjectNotFound(" in src
        assert "return None" in src  # 非 200/206 分支


class TestUploadChainContract:
    """上传链路三个接口的关键约束（由 route-asset 实现，此处锁契约）。"""

    def test_assert_owns_key_before_presign_get(self) -> None:
        """**签下载链接前必须校验归属**，否则可越权下载。

        断言顺序，不只是断言存在——顺序反了等于没校验。
        """
        from pathlib import Path

        src = (
            Path(__file__).resolve().parents[2]
            / "src" / "sparkrise" / "modules" / "asset"
            / "api" / "routes" / "artifacts.py"
        ).read_text(encoding="utf-8")
        i_own = src.find("assert_owns_key(")
        i_get = src.find("presign_get(")
        assert i_own > 0, "AS-27 必须校验归属"
        assert i_get > 0
        assert i_own < i_get, "assert_owns_key 必须在 presign_get 之前"

    def test_upload_intent_request_has_no_filename_field(self) -> None:
        """**请求模型里不许有 filename / object_key**——客户端不能指定存储路径。

        注意只查**请求**模型：响应模型（``UploadIntentView``）返回
        ``object_key`` 是必需的——客户端要知道往哪里 PUT。
        「请求里不许有」和「响应里必须有」是两件事。
        """
        from sparkrise.modules.asset.api.routes import uploads

        for name, obj in vars(uploads).items():
            if not (
                isinstance(obj, type)
                and hasattr(obj, "model_fields")
                and obj.__module__.startswith("sparkrise.modules.asset.api")
            ):
                continue
            # 只检查请求模型：名字以 Request 结尾
            if not name.endswith("Request"):
                continue
            fields = set(obj.model_fields)
            assert "filename" not in fields, f"{name} 含 filename 字段"
            assert "object_key" not in fields, f"{name} 含 object_key 字段"


class TestPresignedUrlExpiry:
    """`expires_at` 必须是 **now + TTL**，不是签发时刻。

    WL-181：早期实现写成 `expires_at=_now_utc()`（签发时刻），
    调用方据此判断「链接是否还有效」会得到「已经过期」的结论，
    而实际签名还有 TTL 秒可用。前端联调时发现（FE-05B 下载按钮）。

    **为什么主路径测试抓不到**：`PresignedUrl` 能正常构造、URL 能正常生成，
    只有真正去比较 `expires_at` 与当前时间才暴露。
    """

    @pytest.mark.asyncio
    async def test_presign_get_expires_in_future(self) -> None:
        from datetime import UTC, datetime

        from sparkrise.common.config.settings import Settings
        from sparkrise.common.storage import S3ObjectStorage

        storage = S3ObjectStorage(Settings())
        url = await storage.presign_get(
            bucket="asset", object_key="a/b.mp4", ttl_seconds=300
        )
        delta = (url.expires_at - datetime.now(UTC)).total_seconds()
        assert 290 < delta <= 301, (
            f"expires_at 距现在 {delta:.0f} 秒，应约 300（now + TTL），"
            f"若接近 0 说明写成了签发时刻"
        )

    @pytest.mark.asyncio
    async def test_presign_put_and_delete_also_future(self) -> None:
        """三类签名都要是 now + TTL，不能只有 get 对。"""
        from datetime import UTC, datetime

        from sparkrise.common.config.settings import Settings
        from sparkrise.common.storage import S3ObjectStorage

        storage = S3ObjectStorage(Settings())
        now = datetime.now(UTC)

        put = await storage.presign_put(
            bucket="asset", object_key="a/b.mp4",
            content_type="video/mp4", max_bytes=1024, ttl_seconds=600,
        )
        delete = await storage.presign_delete(
            bucket="asset", object_key="a/b.mp4", ttl_seconds=120
        )
        for name, u, ttl in (("put", put, 600), ("delete", delete, 120)):
            delta = (u.expires_at - now).total_seconds()
            assert ttl - 10 < delta <= ttl + 1, (
                f"presign_{name} 的 expires_at 距现在 {delta:.0f} 秒，应约 {ttl}"
            )


class TestBuildObjectStorageEnvironment:
    """`UE-storage-02`：生产环境缺对象存储密钥必须**启动失败**，不能静默回落内存。

    为什么这条必须存在：`build_object_storage()` 原来的行为是 key 为空就返回
    `InMemoryObjectStorage()` + 一条 WARNING。生产漏配时进程照常启动、健康检查通过、
    上传还返回 200，但对象只活在那一个进程的字典里——web 与 6 个 worker 互相看不见，
    重启即丢，而库里的 asset/artifact 行仍在。用户看到「传上去了，过一会儿没了」，
    日志只有一条 WARNING。性质是「没配被当成配好了」，属于错误归类而非崩溃。
    """

    #: 提示只打一次（autouse fixture 每条用例都会跑，重复刷屏会被忽略成噪音）。
    _ambient_notice_shown = False

    @pytest.fixture(autouse=True)
    def _warn_if_ambient_object_storage(self) -> None:
        """提示「本次是在带 S3 配置的环境里跑的」，**不删环境变量**。

        为什么不用 ``monkeypatch.delenv``：删掉之后「进程环境有值」这件事在测试里
        静默消失了，下一个写裸 ``Settings()`` 的人照样测不出问题 —— 那只是这次
        恰好没红，不是脆弱点被修掉。这里改成显式提示：既说明本次运行的前提，
        又保留「有人再依赖环境」时能被人看见的线索（CI 上出现这行提示 = 该复核）。
        """
        ambient = sorted(
            name
            for name in (
                "SPARKRISE_OBJECT_ENDPOINT",
                "SPARKRISE_OBJECT_ACCESS_KEY",
                "SPARKRISE_OBJECT_SECRET_KEY",
                "SPARKRISE_OBJECT_REGION",
            )
            if os.environ.get(name)
        )
        if ambient and not type(self)._ambient_notice_shown:
            type(self)._ambient_notice_shown = True
            warnings.warn(
                "本次运行环境带了对象存储配置（"
                + "、".join(ambient)
                + "）：本类用例已用显式 kwargs 钉死 object_access_key/"
                "object_secret_key，前提不依赖进程环境。"
                "若新增用例写裸 Settings()，它会重新变成「换个环境就换个结果」。",
                stacklevel=1,
            )

    def test_production_without_keys_refuses_to_start(self) -> None:
        from sparkrise.common.config.settings import Environment, Settings

        # Settings() 的 production 校验本身就会拦住——这是第一道闸门。
        # object_* 显式置空：init 参数优先级高于 SPARKRISE_OBJECT_* 环境变量。
        # 不置空的话，本机导出了 .env.e2e（真 MinIO 密钥）时校验会通过、用例转红，
        # 而 CI 里没配就绿——同一个断言两种结果，那不是测试。
        with pytest.raises(ValueError, match="object_access_key"):
            Settings(
                environment=Environment.PRODUCTION,
                secret_root="/run/secrets",
                key_root="/run/keys",
                object_access_key="",
                object_secret_key="",
            )

    def test_build_refuses_memory_fallback_in_production(self) -> None:
        """`build_object_storage()` 自己也要拦（不只靠 Settings 校验）。

        构造方式：先按 dev 建 Settings（绕过 production 强校验），再用
        `model_copy(update=...)` 把 environment 换成 PRODUCTION——这样测的是
        build 里的分支，而不是 Settings 的校验。

        object_* 同样显式置空（而不是用默认值）：``Settings()`` 会读
        ``SPARKRISE_OBJECT_*``，环境里有真密钥时 build 会走 S3 分支、这条断言
        就永远看不到「拒绝回落内存实现」那个分支。
        """
        from sparkrise.common.config.settings import Environment, Settings
        from sparkrise.common.storage import build_object_storage

        settings = Settings(
            object_access_key="", object_secret_key=""
        ).model_copy(update={"environment": Environment.PRODUCTION})
        assert settings.environment is Environment.PRODUCTION
        with pytest.raises(RuntimeError, match="拒绝回落内存实现"):
            build_object_storage(settings)

    def test_dev_falls_back_to_memory(self) -> None:
        from sparkrise.common.config.settings import Settings
        from sparkrise.common.storage import build_object_storage

        # 显式空密钥：靠默认值会被 SPARKRISE_OBJECT_* 覆盖，dev 下直接变 S3。
        storage = build_object_storage(
            Settings(object_access_key="", object_secret_key="")
        )
        assert isinstance(storage, InMemoryObjectStorage)

    def test_dev_with_keys_builds_s3(self) -> None:
        from sparkrise.common.config.settings import Settings
        from sparkrise.common.storage import S3ObjectStorage, build_object_storage

        # 默认驱动已切 ``oss``（d8b0b3a），本用例专测 ``object_driver="s3"`` 的旧 MinIO 分支。
        settings = Settings(
            object_access_key="AKIATEST",
            object_secret_key="secret-test-value",
            object_driver="s3",
        )
        assert isinstance(build_object_storage(settings), S3ObjectStorage)


class TestResolveStorageErrorClassification:
    """UE-storage-03：`_resolve_storage()` 不得把真异常伪装成「没配存储」。"""

    def test_unexpected_config_error_is_logged_as_misconfigured_not_absent(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """非配置缺失类异常走 ERROR/misconfigured 且保留 error_type。

        变异验证：把 tasks.py 改回 `except Exception` 全归 no_storage → 本条必红。
        注入的异常来自 build_object_storage（不是内存实现/工厂路径），
        才能覆盖 :131-144 那段分流。
        """
        from sparkrise.common.config import settings as settings_mod
        from sparkrise.modules.production.application import tasks as prod_tasks

        def _boom(_settings: object) -> None:
            raise RuntimeError("endpoint 无法解析")

        prod_tasks.reset_storage_factory()
        monkeypatch.setattr(settings_mod, "get_settings", lambda: object())
        monkeypatch.setattr(prod_tasks, "build_object_storage", _boom)
        try:
            # 捕获到 WARNING：变异成全归 no_storage 时要能看见那条被误报的记录
            with caplog.at_level("WARNING"):
                assert prod_tasks._resolve_storage() is None
        finally:
            prod_tasks.reset_storage_factory()

        events = [
            (r.levelname, getattr(r, "event_name", None), getattr(r, "error_type", None))
            for r in caplog.records
            if getattr(r, "event_name", None)
            in {"production.shots.storage.misconfigured", "production.shots.no_storage"}
        ]
        assert events == [
            ("ERROR", "production.shots.storage.misconfigured", "RuntimeError")
        ], f"非预期异常必须单独记 ERROR/misconfigured 且保留 error_type，实际：{events}"


class TestObjectPublicEndpoint:
    """浏览器预签名 URL 必须用对外的 object_public_endpoint（内网 sr-minio:9000 浏览器解析不了）。"""

    @pytest.mark.asyncio
    async def test_presign_put_uses_public_endpoint_when_configured(self) -> None:
        from sparkrise.common.config.settings import Settings
        from sparkrise.common.storage import S3ObjectStorage

        s = Settings(
            object_endpoint="http://sr-minio:9000",
            object_public_endpoint="https://47.117.60.42/s3",
            object_access_key="ak",
            object_secret_key="sk",
        )
        storage = S3ObjectStorage(s)
        signed = await storage.presign_put(
            bucket="asset", object_key="a/b.png", content_type="image/png", max_bytes=70
        )
        assert signed.url.startswith("https://47.117.60.42/s3/sparkrise-assets/a/b.png?")
        assert "sr-minio" not in signed.url
        # 服务端自检/清理仍走内网端点（不受 public 端点影响）
        assert storage._signer.endpoint == "http://sr-minio:9000"

    @pytest.mark.asyncio
    async def test_presign_get_uses_public_endpoint_and_delete_stays_internal(self) -> None:
        from sparkrise.common.config.settings import Settings
        from sparkrise.common.storage import S3ObjectStorage

        s = Settings(
            object_endpoint="http://sr-minio:9000",
            object_public_endpoint="https://47.117.60.42/s3",
            object_access_key="ak",
            object_secret_key="sk",
        )
        storage = S3ObjectStorage(s)
        got = await storage.presign_get(bucket="asset", object_key="a/b.png")
        assert got.url.startswith("https://47.117.60.42/s3/")
        deleted = await storage.presign_delete(bucket="asset", object_key="a/b.png")
        assert deleted.url.startswith("http://sr-minio:9000/")

    @pytest.mark.asyncio
    async def test_empty_public_endpoint_falls_back_to_internal(self) -> None:
        from sparkrise.common.config.settings import Settings
        from sparkrise.common.storage import S3ObjectStorage

        s = Settings(
            object_endpoint="http://sr-minio:9000",
            object_public_endpoint="",
            object_access_key="ak",
            object_secret_key="sk",
        )
        storage = S3ObjectStorage(s)
        signed = await storage.presign_put(
            bucket="asset", object_key="a/b.png", content_type="image/png", max_bytes=70
        )
        assert signed.url.startswith("http://sr-minio:9000/")
