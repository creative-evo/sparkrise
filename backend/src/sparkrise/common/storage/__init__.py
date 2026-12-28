"""对象存储端口：直传签名、对象校验、受控读取链接。

**这是素材库的入口**——没有它用户无法上传任何素材（`UE-storage-01`，P0）。

## 为什么用「预签名直传」而不是「经后端转发」

| 方案 | 问题 |
| --- | --- |
| 客户端 → 后端 → 对象存储 | 大文件要占后端内存/带宽；50MB 素材同时传 10 个就把 web 进程打满 |
| **客户端 → 对象存储（预签名）** | 后端只签一个 URL，字节流不经过应用 |

`AS-08` 原文「返回 pending manifest 与**短签名上传地址**」——就是这个模式。

## 四类签名，四种有效期

| 方法 | 用途 | 默认 TTL | 理由 |
| --- | --- | --- | --- |
| ``presign_put`` | 客户端上传 | **10 分钟** | 长到够传完一个 50MB 视频，短到 URL 泄漏窗口可控 |
| ``presign_get`` | 受控下载 | **5 分钟** | 下载比上传快，窗口应更短 |
| ``presign_head`` | 客户端校验自己传上去的东西 | 5 分钟 | 同 get |
| ``presign_delete`` | 运维清理 | 2 分钟 | 破坏性操作，窗口越短越好 |

**都不许进日志**——`observability/logging` 的脱敏白名单里已有 `signed_url`，
说明当初就预留了「URL 不能落日志」的意图（`37` §13.1）。

## 为什么不引入 boto3

`boto3` 是个重依赖（~50MB），而我们只需要 **SigV4 签名**这一个功能——
用 `hmac` + `hashlib` 手写 SigV4 约 100 行，无第三方依赖。

**SigV4 的规范很容易写错**（特别是 canonical request 的格式、URL 编码规则），
所以本文件把每一步拆开并注明规范出处，同时用「已知向量」做测试。

## 对象键的构造规则

```
{prefix}/{tenant_id}/{yyyy}/{mm}/{uuid}.{ext}
```

**前缀里必须带 tenant**：否则一个租户拿到别人的 key 就能签自己的 URL
（只要知道 key 长什么样）。带 tenant 后，`_assert_owns_key` 能校验归属。

`yyyy/mm` 分段是为了避免单目录下对象过多（S3 的顺序扫描会很慢）。
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol
from urllib.parse import quote, urlparse

import httpx

from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ForbiddenError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.observability.logging import get_logger, log_extra

from sparkrise.common.config.settings import Environment, Settings

log = get_logger("storage")


class ObjectNotFound(NotFoundError):
    """对象确实不存在。

    **与 ``head_object`` 返回 ``None`` 严格区分**：
    - ``None`` = 无法确认（网络失败/未配置），调用方应保留 pending 待重试
    - 本异常 = 确实不存在，调用方应报 404

    混用会让「网络抖一下」变成「对象被判缺失」，上传链路随机 409。
    """

#: 允许的桶（与 `Settings` 的三项一致）
BUCKETS: frozenset[str] = frozenset({"asset", "artifact", "public"})

#: 允许的对象键前缀（按桶分）
PREFIX_BY_BUCKET: dict[str, str] = {
    "asset": "assets",
    "artifact": "artifacts",
    "public": "public",
}

#: 导出产物的**逻辑桶**（`PL-08` / `AS-28`）。
#:
#: 导出文件是「编译后的交付物」，与 production 的成片/分镜同性质 → 落
#: ``artifact`` 桶。这个常量放在 ``common/`` 而不是某个模块里，是因为
#: **写入方与签名方在不同模块**：plan 的导出执行器写对象、asset 的导出
#: 适配器签下载 URL。两边各写一个字面量 ``"artifact"`` 时，只要有人改了
#: 一边，就会出现「写入进 bucket A、签名指向 bucket B」——下载恒 403 而
#: 上传链路一切正常，排查成本极高。
EXPORT_FILE_BUCKET: str = "artifact"

#: 内容类型白名单——**不信客户端声明的 MIME**（`AS-08` 原文「不信扩展名」）
ALLOWED_CONTENT_TYPES: frozenset[str] = frozenset(
    {
        # 图片
        "image/jpeg",
        "image/png",
        "image/webp",
        "image/gif",
        "image/avif",
        # 视频
        "video/mp4",
        "video/quicktime",
        "video/webm",
        # 音频
        "audio/mpeg",
        "audio/wav",
        "audio/aac",
        # 文档 / 数据
        "text/csv",
        "application/json",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/pdf",
        # 压缩包（素材批量导入）
        "application/zip",
        # 字幕（B10 渲染产物字幕文件）
        "application/x-subrip",
        "text/vtt",
    }
)

#: 单个对象上限（字节）。**在签名时就拒绝**，不要等传完才发现太大。
MAX_OBJECT_BYTES: int = 512 * 1024 * 1024  # 512 MiB

#: 各用途的 TTL（秒）
TTL_PUT = 600
TTL_GET = 300
TTL_HEAD = 300
TTL_DELETE = 120


def _now_utc() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class PresignedUrl:
    """签名结果。

    ``url`` 里含签名，**不可落日志**（`37` §13.1）；
    ``object_key`` / ``expires_at`` 可以记。
    """

    url: str
    object_key: str
    expires_at: datetime
    content_type: str | None = None
    max_bytes: int | None = None
    fields: dict[str, str] = field(default_factory=dict)


class ObjectStoragePort(Protocol):
    """对象存储端口。**实现可替换**（MinIO / S3 / OSS / 测试内存实现）。

    ## 为什么需要服务端 ``put_object``（UE-port-22 缺口 2）

    预签名是「客户端直传」：后端只签 URL，字节流不过后端。
    但有一类写入**没有客户端**——worker 拿到模型输出后要落一份原始结果
    （``ai_provider_call.result_ref`` 指向它）。那种场景下 worker 自己就是
    写入方，只能由后端真正把字节 PUT 上去。

    没有这个方法时，适配器只能让 ``result_ref`` 留空：调用成功了，
    结果却没地方放，``ai_provider_call`` 只有 ``request_hash``——
    等于「钱花了，产物丢了」。
    """

    async def presign_put(
        self,
        *,
        bucket: str,
        object_key: str,
        content_type: str,
        max_bytes: int,
        ttl_seconds: int = TTL_PUT,
    ) -> PresignedUrl: ...

    async def presign_get(
        self, *, bucket: str, object_key: str, ttl_seconds: int = TTL_GET
    ) -> PresignedUrl: ...

    async def presign_get_internal(
        self, *, bucket: str, object_key: str, ttl_seconds: int = TTL_GET
    ) -> PresignedUrl:
        """给**内网服务**（brandvault）用的 GET：按 ``object_endpoint`` 签名。

        ``presign_get`` 签的是浏览器可达的公网端点；服务到服务若也用它，会绕公网
        再回来（还要信任自签证书），而且公网端点的 nginx 规则是给浏览器设计的。
        """
        ...

    async def head_object(
        self, *, bucket: str, object_key: str
    ) -> dict | None: ...

    async def put_object(
        self,
        *,
        bucket: str,
        object_key: str,
        body: bytes,
        content_type: str,
    ) -> None: ...

    async def get_object(
        self, *, bucket: str, object_key: str
    ) -> bytes:
        """服务端读对象字节（worker 发平台 / 本地处理用）。

        **不是预签名 URL**：预签名是给浏览器/内网服务「自己去拉」；
        本方法是后端自己把字节读回内存。失败语义与 ``head_object`` 对齐：
        404 → :class:`ObjectNotFound`；网络/5xx/超限 → :class:`ObjectReadFailed`
        （**不返回空串**——空串会让调用方把「读失败」当成「对象是空的」）。
        """
        ...


# ---------------------------------------------------------------------------
# 对象键
# ---------------------------------------------------------------------------


_UUID_RE = re.compile(r"^[0-9a-f]{32}$")
_SAFE_EXT_RE = re.compile(r"^[a-z0-9]{1,10}$")


def build_object_key(
    *,
    bucket: str,
    tenant_id: str,
    ext: str,
    at: datetime | None = None,
) -> str:
    """构造对象键：``{prefix}/{tenant}/{yyyy}/{mm}/{uuid}.{ext}``。

    ## 三条约束

    1. **必须含 tenant**：否则 `_assert_owns_key` 无从校验归属，
       任何租户知道 key 形态就能签别人的对象
    2. **不能用客户端给的文件名**：`../../etc/passwd`、`a/../../b`、
       超长名、含控制字符的名字都是注入面。只用随机 uuid + 白名单扩展名
    3. **`yyyy/mm` 分段**：避免单目录对象过多（S3 顺序扫描会变慢）
    """
    if bucket not in BUCKETS:
        raise ValidationError(
            message=f"非法 bucket {bucket}；允许 {sorted(BUCKETS)}",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if not tenant_id or not tenant_id.strip():
        raise ValidationError(
            message="tenant_id 不能为空（对象键必须能归属到租户）",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    clean_ext = ext.strip().lower().lstrip(".")
    if not _SAFE_EXT_RE.match(clean_ext):
        raise ValidationError(
            message=f"非法扩展名 {ext!r}（只允许小写字母数字，1-10 位）",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    t = (at or _now_utc()).astimezone(UTC)
    # tenant_id 本身来自受信上下文，但仍做一次字符净化，
    # 防有人绕过上游把带 "/" 的值塞进来
    safe_tenant = re.sub(r"[^A-Za-z0-9_-]", "_", tenant_id)[:64]
    return (
        f"{PREFIX_BY_BUCKET[bucket]}/{safe_tenant}/"
        f"{t.year:04d}/{t.month:02d}/{secrets.token_hex(16)}.{clean_ext}"
    )


def assert_owns_key(*, object_key: str, tenant_id: str, bucket: str) -> None:
    """校验对象键属于该租户。

    **在签 get/delete 之前必须调用**——否则租户 A 拿到租户 B 的 key
    就能签出一个能下载 B 对象的 URL。

    这是「对象键含 tenant」的意义所在：**归属可从 key 本身验证，不必查库**。
    """
    if bucket not in BUCKETS:
        raise ValidationError(
            message=f"非法 bucket {bucket}", reason=ReasonCode.VALIDATION_FAILED
        )
    prefix = PREFIX_BY_BUCKET[bucket]
    safe_tenant = re.sub(r"[^A-Za-z0-9_-]", "_", tenant_id)[:64]
    expected = f"{prefix}/{safe_tenant}/"
    if not object_key.startswith(expected):
        # **不暴露「存在但不属于你」**——统一报无权限
        raise ForbiddenError(
            message="无权访问该对象", reason=ReasonCode.AUTH_SCOPE_MISSING
        )


def assert_content_type(content_type: str) -> str:
    """内容类型白名单校验。**不信客户端声明**，但签名时只能按声明签。"""
    ct = content_type.strip().lower()
    # 去掉 charset 等参数
    ct = ct.split(";")[0].strip()
    if ct not in ALLOWED_CONTENT_TYPES:
        raise ValidationError(
            message=(
                f"不支持的内容类型 {content_type!r}；"
                f"允许 {len(ALLOWED_CONTENT_TYPES)} 种常见素材类型"
            ),
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return ct


def assert_size(size: int) -> int:
    """大小上限校验。**在签名时拒绝**，不要等传完才发现太大。"""
    if size <= 0:
        raise ValidationError(
            message="对象大小必须 > 0", reason=ReasonCode.VALIDATION_FAILED
        )
    if size > MAX_OBJECT_BYTES:
        raise ValidationError(
            message=(
                f"对象超过上限（{size} > {MAX_OBJECT_BYTES} 字节 "
                f"= {MAX_OBJECT_BYTES // 1024 // 1024} MiB）"
            ),
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return size


class ObjectWriteFailed(DependencyUnavailableError):
    """服务端写对象失败（网络/权限/5xx）。

    **与 ``ValidationError`` 严格区分**：那是「你的 key/类型不合法」，
    本异常是「上游此刻不给写」。前者调用方应改参数，后者应告警或稍后重试。
    """


class ObjectReadFailed(DependencyUnavailableError):
    """服务端读对象失败（网络/权限/5xx/超限）。

    **与 ``ObjectNotFound`` 严格区分**：那是「确定不存在」（404）；
    本异常是「上游此刻读不回来」。调用方应告警或稍后重试，不能当成对象缺失。
    """


#: 服务端写用的一次性签名有效期（秒）。
#: 短：URL 只在这一次 PUT 里有效，泄漏窗口最小（且**绝不入日志**）。
TTL_PUT_SERVER = 60

_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]{1,150}$")


def assert_safe_object_key(object_key: str) -> str:
    """校验调用方拼出来的对象键**不可做路径穿越**。

    ## 为什么服务端写要比预签名更严

    预签名的 key 来自 ``build_object_key``（全随机）；但服务端写场景
    的 key 往往含业务 ID（``tenant_id`` / ``call_id``），这些值来自上下文
    而非客户端，仍不能假设干净——一旦某个 ID 里混进 ``/`` 或 ``..``，
    就能写到别的租户目录下。

    规则：非空、不以 ``/`` 开头、无 ``\\``、不含 ``..`` 段、
    不含空段、总长 <= 1024（与 DDL ``result_ref VARCHAR(1024)`` 一致）。
    """
    if not object_key or not object_key.strip():
        raise ValidationError(
            message="object_key 不能为空", reason=ReasonCode.VALIDATION_FAILED
        )
    if len(object_key) > 1024:
        raise ValidationError(
            message="object_key 超过 1024 字符（result_ref 列宽）",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if object_key.startswith("/") or "\\" in object_key:
        raise ValidationError(
            message="object_key 不允许绝对路径或反斜杠",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    segments = object_key.split("/")
    for seg in segments:
        if seg in {"", ".", ".."}:
            raise ValidationError(
                message=f"object_key 含非法路径段 {seg!r}（防路径穿越）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
    return object_key


def assert_safe_id_segment(value: str, *, field: str, max_len: int = 64) -> str:
    """业务 ID 进对象键之前的净化校验（``tenant_id`` / ``call_id`` 等）。

    **只接受** ``[A-Za-z0-9._-]``：这样它拼进 key 后不可能改变目录层级，
    也不会出现 ``..``（单段里两个点会在下面的显式判断里被拒）。
    """
    if not _SEGMENT_RE.match(value or ""):
        raise ValidationError(
            message=f"{field} 含非法字符（只允许字母数字与 ._-，1-{max_len}）",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if value in {".", ".."}:
        raise ValidationError(
            message=f"{field} 不能是 {value!r}", reason=ReasonCode.VALIDATION_FAILED
        )
    if len(value) > max_len:
        raise ValidationError(
            message=f"{field} 超过 {max_len} 字符", reason=ReasonCode.VALIDATION_FAILED
        )
    return value


# ---------------------------------------------------------------------------
# SigV4 签名
# ---------------------------------------------------------------------------
#
# 规范：AWS Signature Version 4（S3 用 ``s3`` 作为 service，``UNSIGNED-PAYLOAD``
# 作为 payload hash 是 S3 的扩展，避免大文件要先算整个文件的 hash）。
#
# 六步：
#   1. canonical request = METHOD\nCANONICAL_URI\nCANONICAL_QUERY\n
#                           CANONICAL_HEADERS\nSIGNED_HEADERS\nPAYLOAD_HASH
#   2. string to sign    = ALGORITHM\nTIMESTAMP\nSCOPE\nSHA256(canonical_request)
#   3. signing key       = HMAC 链：AWS4+secret → date → region → service → aws4_request
#   4. signature         = HEX(HMAC(signing_key, string_to_sign))
#   5. 拼 Authorization 头
#   6. 查询串签名（预签名 URL）：把 signature 与 X-Amz-* 放进 query
#
# **易错点（都写在下面代码旁边）**：
#   - URI 编码必须对 path 的每一段单独编码，且 ``/`` 不编码
#   - 空 query 也要有 ``?`` 后的空串参与签名（canonical_query = ""）
#   - 头名必须小写、值要去首尾空格并合并内部连续空格
#   - signed_headers 要与 canonical_headers 里的头**顺序一致**


def _uri_encode(value: str, *, encode_slash: bool = True) -> str:
    """SigV4 的 URI 编码。

    **与 ``urllib.parse.quote`` 不同**：SigV4 规定只保留
    ``A-Za-z0-9-_.~`` 不编码，其余全编码（包括 ``!*'()``）；
    而 default 的 ``quote`` 会保留 ``/``。

    ``encode_slash=False`` 用于路径（``/`` 分段之间保留），
    ``True`` 用于 query 的 key/value。
    """
    safe = "-_.~" if encode_slash else "-_.~/"
    return quote(value, safe=safe)


def _canonical_headers(headers: dict[str, str]) -> tuple[str, str]:
    """返回 ``(canonical_headers, signed_headers)``。

    **头名小写、按字典序、值去首尾空格并合并内部连续空格**——
    这三条任何一条不满足，签名就与服务器算的不一致。
    """
    items = sorted((k.lower().strip(), re.sub(r"\s+", " ", v.strip())) for k, v in headers.items())
    canonical = "".join(f"{k}:{v}\n" for k, v in items)
    signed = ";".join(k for k, _ in items)
    return canonical, signed


def _signing_key(secret: str, date_stamp: str, region: str, service: str) -> bytes:
    """派生签名密钥（HMAC 四层链）。"""
    k_date = hmac.new(
        f"AWS4{secret}".encode(), date_stamp.encode(), hashlib.sha256
    ).digest()
    k_region = hmac.new(k_date, region.encode(), hashlib.sha256).digest()
    k_service = hmac.new(k_region, service.encode(), hashlib.sha256).digest()
    return hmac.new(k_service, b"aws4_request", hashlib.sha256).digest()


@dataclass
class SigV4Signer:
    """SigV4 预签名 URL 生成器（S3 兼容）。

    ``endpoint`` 可带 path 前缀（如 MinIO 在反向代理后挂在 ``/s3``），
    签名时要把它算进 canonical URI。
    """

    endpoint: str
    access_key: str
    secret_key: str
    region: str = "us-east-1"
    service: str = "s3"

    def presign(
        self,
        *,
        method: str,
        bucket: str,
        object_key: str,
        expires_in: int,
        extra_query: dict[str, str] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> str:
        """生成预签名 URL（query 签名）。

        ``X-Amz-SignedHeaders`` 里只放**参与签名的头**。对于预签名 PUT，
        客户端必须原样带上 ``Content-Type``，否则服务端算出的签名不一致。
        所以这里把 ``content-type`` 一起签进去。
        """
        if expires_in <= 0 or expires_in > 604800:
            # SigV4 上限 7 天。超过会被服务端拒绝，不如早报错。
            raise ValidationError(
                message="expires_in 必须在 1..604800 秒（SigV4 上限 7 天）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        now = _now_utc()
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")

        base = urlparse(self.endpoint)
        base_path = base.path.rstrip("/")
        # 路径：endpoint 前缀 + /bucket/object_key；每段单独编码，"/" 保留
        raw_path = f"{base_path}/{bucket}/{object_key.lstrip('/')}"
        canonical_uri = "/".join(
            _uri_encode(seg, encode_slash=False) for seg in raw_path.split("/")
        )
        if not canonical_uri.startswith("/"):
            canonical_uri = "/" + canonical_uri

        # query 按 key 字典序
        q: dict[str, str] = {
            "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
            "X-Amz-Credential": f"{self.access_key}/{date_stamp}/{self.region}/{self.service}/aws4_request",
            "X-Amz-Date": amz_date,
            "X-Amz-Expires": str(expires_in),
            "X-Amz-SignedHeaders": "",  # 下面填
        }
        if extra_query:
            q.update(extra_query)

        headers = {"host": base.netloc}
        if extra_headers:
            headers.update({k.lower(): v for k, v in extra_headers.items()})
        canonical_headers, signed_headers = _canonical_headers(headers)
        q["X-Amz-SignedHeaders"] = signed_headers

        canonical_query = "&".join(
            f"{_uri_encode(k)}={_uri_encode(v)}" for k, v in sorted(q.items())
        )

        # S3 的扩展：预签名可用 UNSIGNED-PAYLOAD，避免要先读整个文件算 hash
        payload_hash = "UNSIGNED-PAYLOAD"
        canonical_request = "\n".join(
            [
                method.upper(),
                canonical_uri,
                canonical_query,
                canonical_headers,
                signed_headers,
                payload_hash,
            ]
        )

        scope = f"{date_stamp}/{self.region}/{self.service}/aws4_request"
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                scope,
                hashlib.sha256(canonical_request.encode()).hexdigest(),
            ]
        )
        key = _signing_key(self.secret_key, date_stamp, self.region, self.service)
        signature = hmac.new(
            key, string_to_sign.encode(), hashlib.sha256
        ).hexdigest()

        scheme = base.scheme or "https"
        return (
            f"{scheme}://{base.netloc}{canonical_uri}"
            f"?{canonical_query}&X-Amz-Signature={signature}"
        )


# ---------------------------------------------------------------------------
# 实现
# ---------------------------------------------------------------------------


class S3ObjectStorage:
    """S3 兼容实现（MinIO / AWS S3 / 阿里云 OSS 的 S3 兼容端点）。"""

    def __init__(self, settings: Settings) -> None:
        secret = settings.object_secret_key
        secret_value = secret.get_secret_value() if hasattr(secret, "get_secret_value") else str(secret)
        # 服务端自己访问对象存储走 object_endpoint（容器内网 sr-minio:9000）；
        # 返回给浏览器的预签名 URL 必须用浏览器可达的 object_public_endpoint
        # （如 https://<host>/s3，由 nginx 反代到 MinIO，Host 头保持对外域名）。
        self._signer = SigV4Signer(
            endpoint=settings.object_endpoint,
            access_key=settings.object_access_key,
            secret_key=secret_value,
            region=settings.object_region,
        )
        public_endpoint = (getattr(settings, "object_public_endpoint", "") or "").strip()
        self._public_signer = (
            SigV4Signer(
                endpoint=public_endpoint,
                access_key=settings.object_access_key,
                secret_key=secret_value,
                region=settings.object_region,
            )
            if public_endpoint
            else self._signer
        )
        self._buckets = {
            "asset": settings.object_bucket_asset,
            "artifact": settings.object_bucket_artifact,
            "public": settings.object_bucket_public,
        }

    def _bucket_name(self, bucket: str) -> str:
        if bucket not in self._buckets:
            raise ValidationError(
                message=f"非法 bucket {bucket}；允许 {sorted(self._buckets)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        return self._buckets[bucket]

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
        url = self._public_signer.presign(
            method="PUT",
            bucket=self._bucket_name(bucket),
            object_key=object_key,
            expires_in=ttl_seconds,
            # **把 content-type 与长度上限签进去**：客户端伪造类型或
            # 塞超大文件都会让签名失配
            extra_headers={
                "content-type": ct,
                "content-length": str(max_bytes),
            },
        )
        log.info(
            "签发上传地址",
            extra=log_extra(
                event_name="storage.presign.put",
                operation_id=object_key,
            ),
        )
        return PresignedUrl(
            url=url,
            object_key=object_key,
            # **now + TTL**，不是签发时刻（见 presign_get 的注释）
            expires_at=_now_utc() + timedelta(seconds=ttl_seconds),
            content_type=ct,
            max_bytes=max_bytes,
        )

    async def presign_get(
        self, *, bucket: str, object_key: str, ttl_seconds: int = TTL_GET
    ) -> PresignedUrl:
        url = self._public_signer.presign(
            method="GET",
            bucket=self._bucket_name(bucket),
            object_key=object_key,
            expires_in=ttl_seconds,
        )
        # **必须是 now + TTL，不是签发时刻**。
        # 早期的实现写成 ``_now_utc()``（签发时刻），调用方据此判断
        # 「链接是否还有效」时会得到「已经过期」的结论——
        # 而实际签名还有 ``ttl_seconds`` 秒可用（WL-181 由前端联调发现）。
        return PresignedUrl(
            url=url,
            object_key=object_key,
            expires_at=_now_utc() + timedelta(seconds=ttl_seconds),
        )

    async def presign_get_internal(
        self, *, bucket: str, object_key: str, ttl_seconds: int = TTL_GET
    ) -> PresignedUrl:
        url = self._signer.presign(
            method="GET",
            bucket=self._bucket_name(bucket),
            object_key=object_key,
            expires_in=ttl_seconds,
        )
        return PresignedUrl(
            url=url,
            object_key=object_key,
            expires_at=_now_utc() + timedelta(seconds=ttl_seconds),
        )

    async def presign_delete(
        self, *, bucket: str, object_key: str, ttl_seconds: int = TTL_DELETE
    ) -> PresignedUrl:
        url = self._signer.presign(
            method="DELETE",
            bucket=self._bucket_name(bucket),
            object_key=object_key,
            expires_in=ttl_seconds,
        )
        return PresignedUrl(
            url=url,
            object_key=object_key,
            # **now + TTL**，不是签发时刻（见 presign_get 的注释）
            expires_at=_now_utc() + timedelta(seconds=ttl_seconds),
        )

    async def head_object(
        self, *, bucket: str, object_key: str
    ) -> dict | None:
        """取对象元信息（存在性 + 大小 + ETag）。

        ## 为什么用签名 GET 而不是 HeadObject

        ``HeadObject`` 需要签 ``HEAD`` 方法，但很多 S3 兼容实现对 HEAD 的
        canonical request 处理有差异。用 ``GET`` + ``Range: bytes=0-0``
        只需读 1 字节就能拿到 ``Content-Length``，兼容性更好。

        ## 返回值的三态语义（**调用方必须区分**）

        | 返回 | 含义 |
        | --- | --- |
        | ``dict`` | 确认存在，含 ``size`` / ``etag`` / ``content_type`` |
        | ``None`` | **无法确认**（网络失败、未配置、实现不支持） |
        | **不存在** | **抛 ``ObjectNotFound``**，不是返回 None |

        **``None`` 绝不表示「不存在」**（`24` §16「unknown 不伪报」）。
        如果返回 None 让调用方当「不存在」，网络抖一下就会把已存在的
        对象判成缺失——上传链路会随机 409，而且不可复现。

        ## 用 ``Range: bytes=0-0`` 而不是 HEAD

        很多 S3 兼容实现对 HEAD 的 canonical request 处理有差异；
        带 Range 的 GET 只读 1 字节就能拿到 ``Content-Range`` 里的总长度，
        兼容性更好，代价几乎为零。
        """
        bucket_name = self._bucket_name(bucket)
        url = self._signer.presign(
            method="GET",
            bucket=bucket_name,
            object_key=object_key,
            expires_in=TTL_HEAD,
            extra_headers={"range": "bytes=0-0"},
        )
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(
                    url, headers={"Range": "bytes=0-0"}
                )
        except Exception as exc:  # noqa: BLE001
            # **网络失败 → 未知**，不是不存在。调用方据此保留 pending。
            log.warning(
                "head_object 网络失败（结果未知）",
                extra=log_extra(
                    event_name="storage.head.network_error",
                    operation_id=object_key,
                    error_type=type(exc).__name__,
                ),
            )
            return None

        if resp.status_code == 404:
            # **确实不存在**——用异常表达，避免调用方把 None 当不存在
            raise ObjectNotFound(
                message="对象不存在", reason=ReasonCode.VALIDATION_FAILED
            )
        if resp.status_code not in (200, 206):
            # 403（签名过期/权限）、5xx 等都属「无法确认」
            log.warning(
                "head_object 非预期状态（结果未知）",
                extra=log_extra(
                    event_name="storage.head.unexpected_status",
                    operation_id=object_key,
                    http_status=resp.status_code,
                ),
            )
            return None

        # 206 时总长度在 Content-Range: bytes 0-0/12345
        total: int | None = None
        cr = resp.headers.get("content-range")
        if cr and "/" in cr:
            tail = cr.rsplit("/", 1)[-1].strip()
            if tail.isdigit():
                total = int(tail)
        if total is None:
            cl = resp.headers.get("content-length")
            if cl and cl.isdigit():
                total = int(cl)

        return {
            "size": total,
            "etag": (resp.headers.get("etag") or "").strip('"') or None,
            "content_type": resp.headers.get("content-type"),
        }

    async def put_object(
        self,
        *,
        bucket: str,
        object_key: str,
        body: bytes,
        content_type: str,
    ) -> None:
        """服务端写对象（**复用已测试的签名器，不自造一套 SigV4 头签名**）。

        ## 为什么用「临时预签名 PUT 再由服务端 PUT」

        正确的服务端写需要给 ``Authorization`` 头算 SigV4（含 payload sha256）。
        那是一条**无法在本仓验证**的代码路径（没有真实 S3 凭证/端点），
        写错了只会在生产第一次调用时暴露。

        而 ``presign()`` 已被单测用已知向量验证过。所以这里：签一个
        **60 秒**的一次性 PUT URL，然后自己 PUT——字节流还是走我们，
        但签名逻辑只有一份，且是测过的那份。

        ``content-length`` 被签进 URL，所以必须按 ``len(body)`` 签、发同样的长度；
        这不是限制，因为我们本来就知道要写多少字节。

        ## 失败必须抛

        调用方要能区分「写成功」与「没写成功」——静默返回会让上游把
        ``result_ref`` 指向一个不存在的对象（比留空更糟：查询时会 404 且
        没人知道原因）。
        """
        ct = assert_content_type(content_type)
        assert_safe_object_key(object_key)
        assert_size(len(body))

        # **服务端写走内网端点**（与 head_object / presign_delete 一致）。
        # 以前复用 presign_put —— 那是给浏览器签的公网端点：容器里的 worker
        # 要绕到公网 nginx 再回 MinIO，公网是自签证书时 httpx 校验直接失败。
        presigned_url = self._signer.presign(
            method="PUT",
            bucket=self._bucket_name(bucket),
            object_key=object_key,
            expires_in=TTL_PUT_SERVER,
            extra_headers={"content-type": ct, "content-length": str(len(body))},
        )
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.put(
                    presigned_url,
                    content=body,
                    headers={
                        "Content-Type": ct,
                        "Content-Length": str(len(body)),
                    },
                )
        except Exception as exc:  # noqa: BLE001
            # **不记 URL**（含签名）。只记 key 与异常类型。
            log.warning(
                "服务端写对象网络失败",
                extra=log_extra(
                    event_name="storage.put.network_error",
                    operation_id=object_key,
                    error_type=type(exc).__name__,
                ),
            )
            raise ObjectWriteFailed(
                message=f"对象存储写入失败（{type(exc).__name__}）",
            ) from exc

        if resp.status_code not in (200, 201, 204):
            log.warning(
                "服务端写对象未成功",
                extra=log_extra(
                    event_name="storage.put.unexpected_status",
                    operation_id=object_key,
                    http_status=resp.status_code,
                ),
            )
            raise ObjectWriteFailed(
                message=f"对象存储写入被拒绝（HTTP {resp.status_code}）",
            )
        log.info(
            "对象已写入",
            extra=log_extra(event_name="storage.put.ok", operation_id=object_key),
        )

    async def delete_object(self, *, bucket: str, object_key: str) -> None:
        """物理删除对象（GC / 回收；66 §17.3）。**幂等**：不存在(404)也当成功。

        与服务端写同一做法：签一个短时 DELETE URL 再发请求（签名逻辑只有一份）。
        """
        assert_safe_object_key(object_key)
        presigned_url = self._signer.presign(
            method="DELETE",
            bucket=self._bucket_name(bucket),
            object_key=object_key,
            expires_in=TTL_DELETE,
        )
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.delete(presigned_url)
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "删除对象网络失败",
                extra=log_extra(
                    event_name="storage.delete.network_error",
                    operation_id=object_key,
                    error_type=type(exc).__name__,
                ),
            )
            raise ObjectWriteFailed(
                message=f"对象存储删除失败（{type(exc).__name__}）",
            ) from exc
        if resp.status_code not in (200, 202, 204, 404):
            log.warning(
                "删除对象未成功",
                extra=log_extra(
                    event_name="storage.delete.unexpected_status",
                    operation_id=object_key,
                    http_status=resp.status_code,
                ),
            )
            raise ObjectWriteFailed(
                message=f"对象存储删除被拒绝（HTTP {resp.status_code}）",
            )

    async def get_object(self, *, bucket: str, object_key: str) -> bytes:
        """服务端读对象字节（**内网端点**，与 head/put/delete 一致）。

        ## 为什么失败必须抛而不是返回空

        ``media_loader`` 拿空字节会把它当成「对象是空的」继续往下传，最坏把
        空文件发到平台。所以：404 → ``ObjectNotFound``；网络/非 200/206 → 抛
        ``ObjectReadFailed``，绝不静默返回 ``b""``。

        ## 读整对象，超时放宽

        ``head_object`` 只读 1 字节用 5s；这里是完整对象（可能几十 MB 视频），
        用与 ``put_object`` 对齐的 30s 内网传输超时。
        """
        assert_safe_object_key(object_key)
        presigned_url = self._signer.presign(
            method="GET",
            bucket=self._bucket_name(bucket),
            object_key=object_key,
            expires_in=TTL_GET,
        )
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.get(presigned_url)
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "读对象网络失败",
                extra=log_extra(
                    event_name="storage.get.network_error",
                    operation_id=object_key,
                    error_type=type(exc).__name__,
                ),
            )
            raise ObjectReadFailed(
                message=f"对象存储读取失败（{type(exc).__name__}）",
            ) from exc
        if resp.status_code == 404:
            raise ObjectNotFound(
                message="对象不存在", reason=ReasonCode.VALIDATION_FAILED
            )
        if resp.status_code not in (200, 206):
            log.warning(
                "读对象未成功",
                extra=log_extra(
                    event_name="storage.get.unexpected_status",
                    operation_id=object_key,
                    http_status=resp.status_code,
                ),
            )
            raise ObjectReadFailed(
                message=f"对象存储读取被拒绝（HTTP {resp.status_code}）",
            )
        data = resp.content
        if len(data) > MAX_OBJECT_BYTES:
            raise ObjectReadFailed(
                message=(
                    f"对象超过上限（{len(data)} > {MAX_OBJECT_BYTES} 字节"
                    f"= {MAX_OBJECT_BYTES // 1024 // 1024} MiB）"
                )
            )
        log.info(
            "对象已读取",
            extra=log_extra(event_name="storage.get.ok", operation_id=object_key),
        )
        return data


class InMemoryObjectStorage:
    """测试用内存实现：记录调用，不出网。"""

    def __init__(self) -> None:
        self.puts: list[dict] = []
        self.gets: list[dict] = []
        self.deletes: list[dict] = []
        self.objects: dict[tuple[str, str], dict] = {}
        #: 服务端写入记录（与客户端预签名 ``puts`` 区分开，别混着断言）
        self.server_puts: list[dict] = []
        #: 服务端写入的真实字节
        self.contents: dict[tuple[str, str], bytes] = {}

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
        self.puts.append(
            {
                "bucket": bucket,
                "object_key": object_key,
                "content_type": ct,
                "max_bytes": max_bytes,
                "ttl": ttl_seconds,
            }
        )
        return PresignedUrl(
            url=f"memory://{bucket}/{object_key}?sig=put",
            object_key=object_key,
            expires_at=_now_utc() + timedelta(seconds=ttl_seconds),
            content_type=ct,
            max_bytes=max_bytes,
        )

    async def presign_get(
        self, *, bucket: str, object_key: str, ttl_seconds: int = TTL_GET
    ) -> PresignedUrl:
        self.gets.append({"bucket": bucket, "object_key": object_key})
        return PresignedUrl(
            url=f"memory://{bucket}/{object_key}?sig=get",
            object_key=object_key,
            expires_at=_now_utc() + timedelta(seconds=ttl_seconds),
        )

    async def presign_get_internal(
        self, *, bucket: str, object_key: str, ttl_seconds: int = TTL_GET
    ) -> PresignedUrl:
        self.gets.append({"bucket": bucket, "object_key": object_key, "internal": True})
        return PresignedUrl(
            url=f"memory-internal://{bucket}/{object_key}?sig=get",
            object_key=object_key,
            expires_at=_now_utc() + timedelta(seconds=ttl_seconds),
        )

    async def presign_delete(
        self, *, bucket: str, object_key: str, ttl_seconds: int = TTL_DELETE
    ) -> PresignedUrl:
        self.deletes.append({"bucket": bucket, "object_key": object_key})
        return PresignedUrl(
            url=f"memory://{bucket}/{object_key}?sig=delete",
            object_key=object_key,
            expires_at=_now_utc() + timedelta(seconds=ttl_seconds),
        )

    async def head_object(
        self, *, bucket: str, object_key: str
    ) -> dict | None:
        return self.objects.get((bucket, object_key))

    async def put_object(
        self,
        *,
        bucket: str,
        object_key: str,
        body: bytes,
        content_type: str,
    ) -> None:
        """服务端写（**真的存字节**，让测试能读回来断言内容）。"""
        ct = assert_content_type(content_type)
        assert_safe_object_key(object_key)
        assert_size(len(body))
        self.server_puts.append(
            {
                "bucket": bucket,
                "object_key": object_key,
                "content_type": ct,
                "size": len(body),
            }
        )
        self.contents[(bucket, object_key)] = body
        self.objects[(bucket, object_key)] = {
            "size": len(body),
            "etag": hashlib.sha256(body).hexdigest()[:32],
            "content_type": ct,
        }

    async def delete_object(self, *, bucket: str, object_key: str) -> None:
        """物理删除（GC / 回收；66 §17.3）。幂等：不存在也当成功。"""
        self.objects.pop((bucket, object_key), None)
        self.contents.pop((bucket, object_key), None)

    async def get_object(self, *, bucket: str, object_key: str) -> bytes:
        """读服务端写入的字节（roundtrip 用）。缺失抛 ``ObjectNotFound``。"""
        assert_safe_object_key(object_key)
        data = self.contents.get((bucket, object_key))
        if data is None:
            raise ObjectNotFound(
                message="对象不存在", reason=ReasonCode.VALIDATION_FAILED
            )
        return data


def build_object_storage(settings: Settings) -> ObjectStoragePort:
    """按配置构造实现。

    **生产环境缺密钥直接抛异常**（`UE-storage-02`）：静默回落内存实现的后果是
    「没配被当成配好了」——进程正常启动、健康检查通过、上传也返回 200，但对象
    只活在这一个进程的字典里：web 与 6 个 worker 互相看不见，重启即丢，而库里
    的 asset/artifact 行仍在。所以生产必须在启动期失败，让人立刻发现漏配。

    非生产环境仍允许回落内存实现，便于本地开发与单测。

    **驱动选择**（66 §8.1/§15.1）：``object_driver`` = ``oss`` 时用阿里云 OSS
    原生适配器（虚拟托管寻址 + SDK 签名）；其余（默认 ``s3``）仍用 S3 兼容实现
    服务旧 MinIO。两者都读同一组 ``object_*`` 凭据/桶别名。
    """
    secret = settings.object_secret_key
    has_secret = bool(
        secret.get_secret_value() if hasattr(secret, "get_secret_value") else secret
    )
    has_creds = bool(settings.object_access_key and has_secret)
    driver = (getattr(settings, "object_driver", "") or "s3").strip().lower()
    if has_creds:
        if driver == "oss":
            from sparkrise.common.storage.oss import OSSObjectStorage

            return OSSObjectStorage(settings)
        return S3ObjectStorage(settings)
    if settings.environment is Environment.PRODUCTION:
        raise RuntimeError(
            "生产环境未配置对象存储密钥（object_access_key / object_secret_key），"
            "拒绝回落内存实现：内存实现跨进程不可见且重启丢数据"
        )
    log.info(
        "对象存储未配置密钥，使用内存实现（仅本地开发；数据不持久、跨进程不可见）",
        extra=log_extra(event_name="storage.memory.fallback"),
    )
    return InMemoryObjectStorage()
