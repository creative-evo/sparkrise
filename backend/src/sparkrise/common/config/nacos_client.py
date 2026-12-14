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

import asyncio
import contextlib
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

    def __init__(
        self,
        settings: Settings,
        *,
        timeout: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
        verify: Any = None,
    ) -> None:
        self._s = settings
        self._timeout = timeout
        # 只为单测注入替身传输层；生产留 None，走默认 httpx 传输
        self._transport = transport
        # 内网自签 CA 由本地 bootstrap 提供 SSLContext；None = 用系统信任库
        self._verify = verify
        # Nacos 地址形如 127.0.0.1:8848；不带 scheme 时补 http
        server = settings.nacos_server
        if not server.startswith(("http://", "https://")):
            server = f"http://{server}"
        self._base = server.rstrip("/")

    async def _access_token(self, client: httpx.AsyncClient) -> str | None:
        """取 Nacos accessToken（§12.1：生产没有「无鉴权」这一档）。

        用户名/口令来自只读挂载注入的 ``nacos_username``/``nacos_password``；
        未配置时返回 None —— 生产由本地 bootstrap 强制要求这两项存在，
        所以「没配」只可能发生在非生产。
        """
        if not self._s.nacos_username:
            return None
        try:
            resp = await client.post(
                f"{self._base}/nacos/v1/auth/login",
                data={
                    "username": self._s.nacos_username,
                    "password": self._s.nacos_password.get_secret_value(),
                },
            )
        except httpx.HTTPError as exc:
            raise DependencyUnavailableError(
                message="配置中心鉴权不可达",
                reason=ReasonCode.DEPENDENCY_TIMEOUT,
            ) from exc
        if resp.status_code != 200:
            raise DependencyUnavailableError(
                message=f"配置中心鉴权失败（{resp.status_code}）",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )
        try:
            token = resp.json().get("accessToken")
        except ValueError:
            token = None
        if not token:
            raise DependencyUnavailableError(
                message="配置中心未返回 accessToken（拒绝无鉴权继续）",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )
        return str(token)

    async def fetch_raw(self) -> str:
        """取 dataId 的原始文本。**不做任何默认值回退**。"""
        params = {
            "dataId": self._s.nacos_data_id,
            "group": self._s.nacos_group,
            "tenant": self._s.nacos_namespace,
        }
        url = f"{self._base}/nacos/v1/cs/configs"

        try:
            options: dict[str, Any] = {
                "timeout": self._timeout,
                "transport": self._transport,
            }
            if self._verify is not None:
                options["verify"] = self._verify
            async with httpx.AsyncClient(**options) as client:
                token = await self._access_token(client)
                if token:
                    params["accessToken"] = token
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


#: ``safe_config`` 允许的低风险键与值域（§12.1 固定 schema）。
#: 不在表内一律拒绝——地址/任意文件路径/身份/报价/预算放宽类字段本就不该出现。
SAFE_CONFIG_VALUES: dict[str, frozenset[str]] = {
    "log_level": frozenset({"DEBUG", "INFO", "WARNING", "ERROR"}),
}
SAFE_CONFIG_KEYS: frozenset[str] = frozenset(SAFE_CONFIG_VALUES)

#: 快照续期的默认周期（秒）。比 24h 有效窗口小两个数量级：任一快照
#: 在有效期内都有几十次续期机会，不会「差一点过期就全站停摆」。
DEFAULT_REFRESH_SECONDS = 300

#: 刷新失败后的退避起点（秒）：Nacos 抖动时先退一步，再翻倍到刷新周期。
RETRY_BACKOFF_SECONDS = 30


class SignedConfigGate:
    """整版签署快照的接受闸门（部署 §12.2）。

    「整版原子替换」= 一次属性赋值换掉整个对象，不做逐字段半更新；
    ``revision`` 水位只增不退，同 revision 必须同 release/hash。
    过期即不可用——不延长有效期、不拿旧快照当永久可用。

    ## 续期（§12.2「非敏感本地已验快照仅在 valid_until 窗口内可作 LKG」）

    快照有 ``valid_until``，长跑进程必须**在到期前换新**，否则到期即全站停摆
    等重启。续期有两条路，按消费者能力选：

    - :meth:`run_refresh_loop` / :meth:`start_refresh`：常驻后台任务（web、control
      有 async 主循环，能挂）；
    - :meth:`ensure_usable`：入口按需单次续期（worker 的长期 loop 每任务后会被
      ``AsyncBridge`` 清空残留任务，挂不住常驻任务，所以改成任务入口按需续）。

    失败分两类，**都不采用新快照**，区别在于可恢复性：

    - **临时失败**（Nacos 不可达/超时）：旧快照继续用到 ``valid_until``，有界退避
      重试，不打爆配置中心；到期照常失效（不延长）。
    - **安全失败**（验签不过/环境不符/safe_config 越界/revision 倒退/同版异 hash）：
      **立即拒**并记 ERROR；旧快照仍只在其自身的 ``valid_until`` 内可用——
      被拒的是「候选快照」，本地已验签的旧快照完整性不受影响，拿它做 DoS
      等于「谁能写 Nacos 谁就能停全站」。到期末仍无合法新快照则照常停新准入。
    """

    def __init__(
        self,
        settings: Settings,
        *,
        kid: str,
        public_key_pem: str,
        client: NacosConfigClient | None = None,
        verify: Any = None,
        refresh_interval: float = DEFAULT_REFRESH_SECONDS,
    ) -> None:
        self._settings = settings
        self._kid = kid
        self._public_key_pem = public_key_pem
        self._client = client or NacosConfigClient(settings, verify=verify)
        self._snapshot: RuntimeConfigReleaseV1 | None = None
        self._revision = 0
        self._refresh_interval = refresh_interval
        # 同进程内可能有多处触发续期（后台任务 + 入口按需）：锁住「取+接受」这一段，
        # 避免两次刷新交错推进水位；跨进程仍由 revision 水位把住。
        self._lock = asyncio.Lock()
        self._refresh_task: asyncio.Task[None] | None = None
        self._failures = 0
        self._last_error_kind: str | None = None
        self._last_attempt_at: datetime | None = None

    @property
    def snapshot(self) -> RuntimeConfigReleaseV1 | None:
        return self._snapshot

    @property
    def revision(self) -> int:
        return self._revision

    @property
    def consecutive_failures(self) -> int:
        return self._failures

    @property
    def last_error_kind(self) -> str | None:
        """最近一次失败的类别：``transient`` / ``security`` / ``None``。"""
        return self._last_error_kind

    def is_usable(self, *, now: datetime | None = None) -> bool:
        """当前 RAM 快照还能否支撑新准入（过期即否）。"""
        return self._snapshot is not None and not self._snapshot.is_expired(now=now)

    async def refresh(self) -> RuntimeConfigReleaseV1:
        """取一次并接受。**验签不过/版本倒退一律抛**，由调用方拒启。

        同时维护失败计数与类别：成功清零，失败按类型记为 transient/security。
        """
        self._last_attempt_at = datetime.now(UTC)
        try:
            accepted = self.accept(await self._client.fetch_release())
        except Exception as exc:
            self._failures += 1
            self._last_error_kind = (
                "transient" if isinstance(exc, DependencyUnavailableError) else "security"
            )
            raise
        self._failures = 0
        self._last_error_kind = None
        return accepted

    # ---------------- 周期续期 ----------------

    def _next_delay(self) -> float:
        """下一次续期的等待秒数：失败退避、成功按周期且留足重试余量。"""
        if self._failures:
            # 有界指数退避：30s → 60 → 120 → … → 刷新周期
            return float(
                min(
                    self._refresh_interval,
                    RETRY_BACKOFF_SECONDS * 2 ** (self._failures - 1),
                )
            )
        snapshot = self._snapshot
        if snapshot is None:
            return float(RETRY_BACKOFF_SECONDS)
        remaining = (snapshot.valid_until - datetime.now(UTC)).total_seconds()
        if remaining <= 0:
            return float(RETRY_BACKOFF_SECONDS)  # 已过期：尽快重取，但不空转
        # 有效期的 1/3：保证到期前至少还有 2 次重试机会，且不超过固定周期
        return float(
            min(self._refresh_interval, max(RETRY_BACKOFF_SECONDS, remaining / 3))
        )

    async def run_refresh_loop(self) -> None:
        """受控后台续期。**不吞异常**：任何失败都记录并可观测，绝不静默停摆。"""
        while True:
            await asyncio.sleep(self._next_delay())
            try:
                async with self._lock:
                    await self.refresh()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 退出循环等于放弃续期，只能记后继续
                log.error(
                    "配置快照刷新失败（不采用新快照，旧快照按 valid_until 失效）",
                    extra=log_extra(
                        event_name="config.release.refresh_failed",
                        error_type=type(exc).__name__,
                        safe_reason=self._last_error_kind,
                    ),
                )

    def start_refresh(self) -> asyncio.Task[None]:
        """在当前 loop 上起后台续期任务（幂等：已有活任务就复用）。"""
        if self._refresh_task is None or self._refresh_task.done():
            self._refresh_task = asyncio.get_running_loop().create_task(
                self.run_refresh_loop(), name="sr-config-refresh"
            )
        return self._refresh_task

    async def stop_refresh(self) -> None:
        """停后台续期（随进程 shutdown 调用）。"""
        task, self._refresh_task = self._refresh_task, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def ensure_usable(self) -> bool:
        """入口按需续期：已可用直接 True；否则带冷却地试一次。

        冷却用 ``RETRY_BACKOFF_SECONDS``：一批任务同时发现快照过期时，只有一个
        真的去连 Nacos，其余直接按失败处理（不排队、不打爆配置中心）。
        """
        if self.is_usable():
            return True
        last = self._last_attempt_at
        if last is not None and (
            (datetime.now(UTC) - last).total_seconds() < RETRY_BACKOFF_SECONDS
        ):
            return False
        try:
            async with self._lock:
                if self.is_usable():  # 等锁期间别的触发点已经续上了
                    return True
                await self.refresh()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 续期失败就是不放过，由调用方拒新准入
            log.error(
                "按需续期失败（不采用新快照）",
                extra=log_extra(
                    event_name="config.release.refresh_failed",
                    error_type=type(exc).__name__,
                    safe_reason=self._last_error_kind,
                ),
            )
            return False
        return self.is_usable()

    def accept(self, release: RuntimeConfigReleaseV1) -> RuntimeConfigReleaseV1:
        verify_release_signature(
            release, public_key_pem=self._public_key_pem, expected_kid=self._kid
        )
        if release.environment != self._settings.environment.value:
            raise ValidationError(
                message="配置 environment 与本地不一致",
                reason=ReasonCode.AUTH_REALM_MISMATCH,
            )
        unknown = sorted(set(release.safe_config) - SAFE_CONFIG_KEYS)
        if unknown:
            raise ValidationError(
                message=f"safe_config 含未批准键：{unknown}"[:200],
                reason=ReasonCode.VALIDATION_FAILED,
            )
        bad_value = sorted(
            key
            for key, allowed in SAFE_CONFIG_VALUES.items()
            if key in release.safe_config and release.safe_config[key] not in allowed
        )
        if bad_value:
            raise ValidationError(
                message=f"safe_config 取值越界：{bad_value}"[:200],
                reason=ReasonCode.VALIDATION_FAILED,
            )
        revision = int(release.revision)
        if revision < self._revision:
            raise ValidationError(
                message=f"配置 revision 倒退（{revision} < {self._revision}）",
                reason=ReasonCode.REVISION_CONFLICT,
            )
        if revision == self._revision:
            current = self._snapshot
            if (
                current is None
                or current.release_id != release.release_id
                or current.content_hash != release.content_hash
            ):
                raise ValidationError(
                    message="同 revision 的 release/hash 不一致",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            return current  # 幂等：同版重取不换对象，也不推进水位

        self._snapshot = release  # 整版原子替换
        self._revision = revision
        log.info(
            "配置快照已接受",
            extra=log_extra(event_name="config.release.accepted", safe_reason=release.revision),
        )
        return release
