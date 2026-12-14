"""Nacos 配置读取（纯 httpx，不使用官方 SDK）。

依据 `31` §795 与部署 §12.2：

- ``ConfigPort`` 只接受**规范 UTF-8 JSON ≤128KiB、``extra=forbid``** 的
  ``RuntimeConfigReleaseV1``
- Nacos 只存**非敏感**运行参数与 ``SecretRef``，**不存真实密钥/DSN/口令**
- **fail-closed**：无有效快照拒绝业务，不因「取不到配置」就放开

## 为什么不用 nacos-sdk-python

1. 文档明确「Nacos SDK 最终 failover / 默认 public/default 组**不作回退**」
   —— 即不允许 SDK 的自动重试与默认值行为
2. SDK 依赖 ``grpcio``（约 40 MB 且需编译）与 ``aiohttp``，显著拖慢安装
3. 实际需求只是「HTTP GET 一个 dataId 的内容 + 本地验签」，用 ``httpx`` 足够

## 签名校验顺序（`31` §795 原文）

    本地固定信任 kid/算法/签名 → 引导环境与地址绑定 → schema/值域/权限
    → issued_at 不未来超过 5 秒 → valid_until > now 且间隔 ≤24h
    → revision 不低于已接受水位，同 revision 必须同 release/hash

本模块实现到「取到内容 + 结构校验」；**RS256 验签由 ``common/secrets`` 的
FileKeyPort 提供公钥，在 ``verify_release_signature()`` 中完成**。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("config.nacos")

#: 31 §795：配置内容上限
MAX_CONFIG_BYTES = 128 * 1024

#: issued_at 不得超出现在 5 秒（时钟偏斜容忍）
MAX_FUTURE_SKEW = timedelta(seconds=5)

#: valid_until - issued_at 不得超过 24h
MAX_VALIDITY = timedelta(hours=24)


class Signature(BaseModel):
    """``signature={alg:'RS256', kid, value}``（`31` §795）。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    alg: Literal["RS256"]
    kid: str = Field(min_length=1, max_length=64)
    value: str = Field(min_length=1, description="base64url 编码的 RS256 签名")


class RuntimeConfigReleaseV1(BaseModel):
    """运行配置整版快照（`31` §795，``extra=forbid``）。

    **``safe_config`` 只放低风险项**：日志级别、受限运行参数、ref 提示。
    不放业务 CFG / guard / 价格 / 权限，也不放任何 Secret 值。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["sparkrise-runtime.v1"]
    environment: Literal["dev", "staging", "production"]
    application: Literal["sparkrise"]
    namespace: str = Field(min_length=1)
    group: str = Field(min_length=1)
    data_id: str = Field(min_length=1)

    release_id: str = Field(min_length=1, max_length=64)
    revision: str = Field(description="十进制正整数，字符串形式（防 JS 精度丢失）")
    issued_at: datetime
    valid_until: datetime

    content_hash: str = Field(description="RFC8785 规范 safe_config 的 SHA256（64 小写 hex）")

    safe_config: dict[str, Any] = Field(
        description="低风险运行参数；不得含密钥/DSN/口令/任意文件路径"
    )
    signature: Signature

    # ---------------- 校验 ----------------

    @field_validator("revision")
    @classmethod
    def _check_revision(cls, v: str) -> str:
        if not v.isdigit() or v.startswith("0"):
            raise ValueError("revision 必须是十进制正整数字符串")
        return v

    @field_validator("content_hash")
    @classmethod
    def _check_hash(cls, v: str) -> str:
        if len(v) != 64 or any(c not in "0123456789abcdef" for c in v):
            raise ValueError("content_hash 必须是 64 位小写 hex")
        return v

    @field_validator("issued_at", "valid_until")
    @classmethod
    def _require_tz(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("时间必须带时区（UTC RFC3339）")
        return v.astimezone(UTC)

    @model_validator(mode="after")
    def _check_window(self) -> RuntimeConfigReleaseV1:
        now = datetime.now(UTC)
        if self.issued_at > now + MAX_FUTURE_SKEW:
            raise ValueError("issued_at 超过现在 5 秒以上（时钟不一致或伪造）")
        if self.valid_until <= self.issued_at:
            raise ValueError("valid_until 必须晚于 issued_at")
        if self.valid_until - self.issued_at > MAX_VALIDITY:
            raise ValueError("valid_until - issued_at 不得超过 24 小时")
        if self.valid_until <= now:
            raise ValueError("配置已过期（valid_until 早于现在）")
        return self

    def is_expired(self, *, now: datetime | None = None) -> bool:
        return (now or datetime.now(UTC)) >= self.valid_until


class NacosConfigClient:
    """极简 Nacos 配置客户端（只做 GET，不注册、不发现）。

    **不做**：服务注册、服务发现、配置发布、自动重试风暴、
    默认 public namespace 回退。全部按文档要求显式失败。
    """

    def __init__(self, settings: Settings, *, timeout: float = 5.0) -> None:
        self._s = settings
        self._timeout = timeout
        # Nacos 地址形如 127.0.0.1:8848；不带 scheme 时补 http
        server = settings.nacos_server
        if not server.startswith(("http://", "https://")):
            server = f"http://{server}"
        self._base = server.rstrip("/")

    async def fetch_raw(self) -> str:
        """取 dataId 的原始文本。**不做任何默认值回退**。"""
        params = {
            "dataId": self._s.nacos_data_id,
            "group": self._s.nacos_group,
            "tenant": self._s.nacos_namespace,
        }
        url = f"{self._base}/nacos/v1/cs/configs"

        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.get(url, params=params)
        except httpx.HTTPError as exc:
            # 依赖不可用 → 503，不是 500（部署 §12.2 fail-closed）
            raise DependencyUnavailableError(
                message="配置中心不可达",
                reason=ReasonCode.DEPENDENCY_TIMEOUT,
            ) from exc

        if resp.status_code == 404:
            # 文档要求：无有效快照拒绝业务，**不**用默认值兜底
            raise DependencyUnavailableError(
                message="配置不存在（fail-closed，不使用默认值）",
                reason=ReasonCode.POLICY_MISSING,
            )
        if resp.status_code >= 400:
            raise DependencyUnavailableError(
                message=f"配置中心返回 {resp.status_code}",
                reason=ReasonCode.DEPENDENCY_TIMEOUT,
            )

        body = resp.content
        if len(body) > MAX_CONFIG_BYTES:
            raise ValidationError(
                message=f"配置超过 128KiB 上限（{len(body)} B）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        return resp.text

    async def fetch_release(self) -> RuntimeConfigReleaseV1:
        """取并解析为 ``RuntimeConfigReleaseV1``。

        校验项：结构（extra=forbid）、字节上限、环境/应用/命名空间绑定、
        时间窗口。**签名校验需 FileKeyPort 提供公钥，见 verify_release_signature**。
        """
        raw = await self.fetch_raw()
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValidationError(
                message="配置不是合法 JSON",
                reason=ReasonCode.VALIDATION_FAILED,
            ) from exc

        try:
            release = RuntimeConfigReleaseV1.model_validate(data)
        except Exception as exc:  # pydantic ValidationError
            raise ValidationError(
                message=f"配置结构不合规：{exc}"[:200],
                reason=ReasonCode.VALIDATION_FAILED,
            ) from exc

        # 环境/应用/命名空间必须与本地 bootstrap 绑定一致（31 §795）
        if release.environment != self._s.environment.value:
            raise ValidationError(
                message="配置 environment 与本地不一致",
                reason=ReasonCode.AUTH_REALM_MISMATCH,
            )
        if release.namespace != self._s.nacos_namespace:
            raise ValidationError(
                message="配置 namespace 与本地不一致",
                reason=ReasonCode.AUTH_REALM_MISMATCH,
            )
        if release.group != self._s.nacos_group:
            raise ValidationError(
                message="配置 group 与本地不一致",
                reason=ReasonCode.AUTH_REALM_MISMATCH,
            )
        if release.data_id != self._s.nacos_data_id:
            raise ValidationError(
                message="配置 data_id 与本地不一致",
                reason=ReasonCode.AUTH_REALM_MISMATCH,
            )

        log.info(
            "配置快照已获取",
            extra=log_extra(
                event_name="config.release.fetched",
                error_type=None,
            ),
        )
        return release


def verify_release_signature(
    release: RuntimeConfigReleaseV1,
    *,
    public_key_pem: str,
    expected_kid: str,
) -> None:
    """校验 RS256 签名（`31` §795）。

    - ``kid`` 必须匹配**本地固定信任清单**里的值（不接受服务端自选）
    - 签名覆盖「除 ``signature.value`` 外的全部规范字段」（含 ``alg``/``kid``）
    - **不得**用 URL 指定公钥

    实现用 ``cryptography``；未安装时抛 ``DependencyUnavailableError``，
    调用方可据此走「无验签则拒绝启用」的路径（fail-closed）。
    """
    if release.signature.kid != expected_kid:
        raise ValidationError(
            message="签名 kid 不在本地信任清单",
            reason=ReasonCode.AUTH_SCOPE_MISSING,
        )

    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
        from cryptography.exceptions import InvalidSignature
    except ImportError as exc:  # pragma: no cover - 环境缺包
        raise DependencyUnavailableError(
            message="缺少 cryptography，无法验签（fail-closed）",
            reason=ReasonCode.DEPENDENCY_UNAVAILABLE.value,  # type: ignore[arg-type]
        ) from exc

    # 规范载荷：除 signature.value 外的全部字段
    payload = release.model_dump(mode="json")
    payload["signature"] = {"alg": release.signature.alg, "kid": release.signature.kid}
    canonical = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")

    import base64

    sig = base64.urlsafe_b64decode(release.signature.value + "=" * (-len(release.signature.value) % 4))

    key = serialization.load_pem_public_key(public_key_pem.encode())
    if not isinstance(key, rsa.RSAPublicKey):
        raise ValidationError(
            message="公钥不是 RSA", reason=ReasonCode.VALIDATION_FAILED
        )

    try:
        key.verify(sig, canonical, padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature as exc:
        raise ValidationError(
            message="配置签名校验失败",
            reason=ReasonCode.VALIDATION_FAILED,
        ) from exc
