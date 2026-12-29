"""平台 OIDC 授权码流程（MG-01 起点 / MG-02 回调）。

## 依据（逐条对应实现，不是概述）

- `03` §9.1 `deliverables/03-技术方案.md:267`（MG-01）：`purpose=login|step_up`，
  「固定受信issuer/redirect，创建一次性state/nonce/PKCE；仅console私网入口」
- `03` §9.1 `03:268`（MG-02）：`code/state`，「不记查询参数日志」，
  「服务端兑换与完整OIDC/MFA验证，通过后签发platform_admin不透明Cookie」
- `03` §9.3 `03:297`：「核签/issuer/aud/exp/nonce和MFA的acr/amr/auth_time。
  MG-01 step_up绑定当前operator并强制新的MFA」
- `27:71`：「声明缺失或不可信即拒绝，不能把OIDC成功当MFA已经生效」
- `27:125`：「issuer和redirect URI由受审配置固定，**不信客户端URL/JWT jku/x5u**」
- `27:277`：IdP 不可信时「拒新登录/step-up」，不得降级

## 四件必须做对的事

| 项 | 做法 | 为什么 |
| --- | --- | --- |
| state | Redis 一次性键（`getdel`）+ 仅存摘要 | 防登录 CSRF；重放必失败 |
| nonce | 随 state 一起服务端保管，比对 ID Token 的 `nonce` | 防 token 注入/重放 |
| PKCE | 只发 `code_challenge_method=S256` | `plain` 等于把 verifier 明文放前端 |
| 绑定会话 | state 里记 `purpose`/`return_to`/`operator_id` | 回调不受理「别人的」state |

**state 记录存 Redis 而不是 Cookie**：回调来自 IdP 的跨站重定向，
后台 Cookie 是 `SameSite=Strict`（`admin_session_service.admin_cookie_attrs`），
浏览器**不会**带它；靠 Cookie 传 state 会在真实浏览器里必然失败。
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Mapping
from urllib.parse import urlencode

import httpx

from sparkrise.common.auth.mfa import has_mfa
from sparkrise.common.auth.oidc_jwt import (
    IdTokenClaims,
    IdTokenInvalid,
    IdTokenVerifier,
    PublicKey,
    parse_jwks,
)
from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ForbiddenError,
    ReasonCode,
    UnauthenticatedError,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.transport.redis_keys import KeyKind
from sparkrise.common.transport.redis_keys import key as cache_key

if TYPE_CHECKING:
    from redis.asyncio.client import Redis

    from sparkrise.common.config.settings import Environment, Settings

log = get_logger("account.oidc")

#: 允许的 purpose（`03:267`）
PURPOSES: frozenset[str] = frozenset({"login", "step_up"})

#: PKCE 只允许 S256（`03:297`）
PKCE_METHOD = "S256"

#: JWKS 进程内缓存时长（秒）。key rotation 时靠「unknown kid 重取一次」兜底。
JWKS_CACHE_SECONDS = 300


def _digest(text: str) -> str:
    """state/nonce 类凭据只以摘要形式落在 Redis key 里（不入明文）。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _pkce_challenge(verifier: str) -> str:
    """RFC 7636 §4.2：``BASE64URL(SHA256(ASCII(verifier)))``。"""
    raw = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OidcConfig:
    """MG-01/MG-02 的受控配置（**只能来自 Settings**，不接受请求参数）。"""

    issuer: str
    client_id: str
    client_secret: str
    redirect_uri: str
    authorize_endpoint: str
    token_endpoint: str
    jwks_uri: str
    scope: str
    acr_values: str
    return_path: str
    timeout_seconds: float
    state_ttl_seconds: int
    #: ID Token 的 ``auth_time`` 允许的最大年龄（秒）
    max_auth_age_seconds: int

    @classmethod
    def from_settings(cls, settings: Settings) -> OidcConfig | None:
        """配置不全 → ``None``（调用方据此返回 503，不是猜默认值）。"""
        secret = settings.oidc_client_secret
        client_secret = (
            secret.get_secret_value() if hasattr(secret, "get_secret_value") else str(secret)
        )
        values = {
            "issuer": settings.oidc_issuer.strip(),
            "client_id": settings.oidc_client_id.strip(),
            "client_secret": client_secret,
            "redirect_uri": settings.oidc_redirect_uri.strip(),
            "authorize_endpoint": settings.oidc_authorize_endpoint.strip(),
            "token_endpoint": settings.oidc_token_endpoint.strip(),
            "jwks_uri": settings.oidc_jwks_uri.strip(),
        }
        missing = [name for name, value in values.items() if not value]
        if missing:
            log.info(
                "平台 OIDC 未配置",
                extra=log_extra(event_name="admin.oidc.not_configured"),
            )
            return None
        scope = settings.oidc_scope.strip() or "openid"
        if "openid" not in scope.split():
            # 没有 openid 就不是 OIDC，ID Token 都不会返回——早失败好过运行期空指针
            raise ValueError("SPARKRISE_OIDC_SCOPE 必须包含 openid")
        return cls(
            issuer=values["issuer"],
            client_id=values["client_id"],
            client_secret=values["client_secret"],
            redirect_uri=values["redirect_uri"],
            authorize_endpoint=values["authorize_endpoint"],
            token_endpoint=values["token_endpoint"],
            jwks_uri=values["jwks_uri"],
            scope=scope,
            acr_values=settings.oidc_acr_values.strip(),
            return_path=settings.oidc_login_return_path.strip() or "/tenants",
            timeout_seconds=settings.oidc_http_timeout_seconds,
            state_ttl_seconds=settings.oidc_state_ttl_seconds,
            max_auth_age_seconds=settings.oidc_max_auth_age_seconds,
        )

    def authorize_url(self, *, state: str, nonce: str, code_challenge: str) -> str:
        """拼授权请求 URL（参数全部服务端生成）。"""
        params: dict[str, str] = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "scope": self.scope,
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": PKCE_METHOD,
        }
        if self.acr_values:
            params["acr_values"] = self.acr_values
        sep = "&" if "?" in self.authorize_endpoint else "?"
        return f"{self.authorize_endpoint}{sep}{urlencode(params)}"


def require_config(settings: Settings | None) -> OidcConfig:
    """取配置或抛 503（`33` EXT-09：IdP 是外部待验证依赖）。"""
    config = OidcConfig.from_settings(settings) if settings is not None else None
    if config is None:
        raise DependencyUnavailableError(
            message=(
                "平台单点登录未启用：需要先配置受信 OIDC IdP（issuer/JWKS/"
                "client 凭据）与 MFA 通道，再开放 MG-01/MG-02"
            ),
            reason=ReasonCode.NOT_IMPLEMENTED,
        )
    return config


# ---------------------------------------------------------------------------
# 回调后的站内跳转目标（防开放重定向）
# ---------------------------------------------------------------------------


def safe_return_to(value: str | None, default: str) -> str:
    """只接受**站内绝对路径**，其余一律回落 ``default``。

    挡的是四类真实写法（任一命中就回落）：

    - ``https://evil.com``  外站绝对 URL（``://``）
    - ``//evil.com``        协议相对 URL（很多浏览器照样跳外站）
    - ``/\\evil.com``       反斜杠变体（部分浏览器把 ``\\`` 当 ``/``）
    - ``/\\t/evil`` 等控制字符/空白前缀

    只做 ``startswith("/")`` 是不够的：``//evil.com`` 也满足它。
    """
    if not value or not isinstance(value, str):
        return default
    if len(value) > 512:
        return default
    if "://" in value or value.startswith("//") or "\\" in value:
        return default
    if any(ord(ch) < 0x21 for ch in value):  # 控制字符/空格：不可能是合法路径
        return default
    if not value.startswith("/"):
        return default
    return value


# ---------------------------------------------------------------------------
# 一次性 state / nonce / PKCE
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PendingAuthorization:
    """MG-01 的返回值（`31:292`：location/state/nonce/challenge 四项）。"""

    location: str
    state: str
    nonce: str
    code_challenge: str
    code_challenge_method: str = PKCE_METHOD


@dataclass(frozen=True, slots=True)
class AuthorizationState:
    """回调时从 Redis 取回的一次性上下文。"""

    purpose: str
    return_to: str
    nonce: str
    code_verifier: str
    operator_id: str | None
    created_at: str
    #: ``step_up`` 专用：发起时当前会话的 ``auth_time``（epoch 秒）。
    #: 回调要求新 token 的 ``auth_time`` **严格晚于**它 = 真的又做了一次 MFA。
    prev_auth_time: float | None = None


class OidcStateStore:
    """一次性 state 存储（`KeyKind.NONCE` → cache Redis）。

    一次性靠 ``GETDEL``：**取即删**，重放必然拿不到记录。
    取不到 → 401 ``AUTH_CSRF_INVALID``（state 是防登录 CSRF 的机制）。
    """

    def __init__(
        self,
        cache: Redis,
        *,
        ttl_seconds: int,
        environment: Environment | None = None,
    ) -> None:
        self._cache = cache
        self._ttl = int(ttl_seconds)
        # 单测不传 environment → 用 ``dev``；生产由路由传真实值
        # （Redis 键按 environment 分期，`24` §22）
        from sparkrise.common.config.settings import Environment as _Environment

        self._env = environment or _Environment.DEV

    def _key(self, state: str) -> str:
        return cache_key(
            KeyKind.NONCE, "oidc-state", _digest(state), environment=self._env
        )

    async def begin(
        self,
        config: OidcConfig,
        *,
        purpose: str,
        return_to: str | None,
        operator_id: str | None = None,
        prev_auth_time: float | None = None,
    ) -> PendingAuthorization:
        if purpose not in PURPOSES:
            raise ValueError(f"未知 purpose: {purpose!r}")
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        challenge = _pkce_challenge(verifier)
        record = AuthorizationState(
            purpose=purpose,
            return_to=safe_return_to(return_to, config.return_path),
            nonce=nonce,
            code_verifier=verifier,
            operator_id=operator_id if purpose == "step_up" else None,
            created_at=datetime.now(UTC).isoformat(),
            prev_auth_time=prev_auth_time if purpose == "step_up" else None,
        )
        await self._cache.set(
            self._key(state),
            json.dumps(
                {
                    "purpose": record.purpose,
                    "return_to": record.return_to,
                    "nonce": record.nonce,
                    "code_verifier": record.code_verifier,
                    "operator_id": record.operator_id,
                    "created_at": record.created_at,
                    "prev_auth_time": record.prev_auth_time,
                }
            ),
            ex=self._ttl,
        )
        log.info(
            "已签发 OIDC 授权请求",
            extra=log_extra(event_name="admin.oidc.start", safe_code=purpose),
        )
        return PendingAuthorization(
            location=config.authorize_url(
                state=state, nonce=nonce, code_challenge=challenge
            ),
            state=state,
            nonce=nonce,
            code_challenge=challenge,
        )

    async def consume(self, state: str | None) -> AuthorizationState:
        """取回并**立即删除**。取不到 = 重放/伪造 → 401。"""
        if not state or not isinstance(state, str) or len(state) > 256:
            raise UnauthenticatedError(
                message="登录状态无效，请重新发起登录",
                reason=ReasonCode.AUTH_CSRF_INVALID,
            )
        raw = await self._cache.getdel(self._key(state))
        if raw is None:
            log.warning(
                "OIDC state 不存在（重放或伪造）",
                extra=log_extra(event_name="admin.oidc.state_replayed"),
            )
            raise UnauthenticatedError(
                message="登录状态已失效，请重新发起登录",
                reason=ReasonCode.AUTH_CSRF_INVALID,
            )
        try:
            payload = json.loads(raw)
            record = AuthorizationState(
                purpose=str(payload["purpose"]),
                return_to=str(payload["return_to"]),
                nonce=str(payload["nonce"]),
                code_verifier=str(payload["code_verifier"]),
                operator_id=payload.get("operator_id"),
                created_at=str(payload.get("created_at", "")),
                prev_auth_time=payload.get("prev_auth_time"),
            )
        except (ValueError, KeyError, TypeError):
            # 记录损坏：不猜、不放行
            raise UnauthenticatedError(
                message="登录状态已失效，请重新发起登录",
                reason=ReasonCode.AUTH_CSRF_INVALID,
            ) from None
        if record.purpose not in PURPOSES:
            raise UnauthenticatedError(
                message="登录状态已失效，请重新发起登录",
                reason=ReasonCode.AUTH_CSRF_INVALID,
            )
        return record


# ---------------------------------------------------------------------------
# IdP 交互（token 兑换 + JWKS + ID Token 校验）
# ---------------------------------------------------------------------------


class OidcClient:
    """token 端点与 JWKS 的 HTTP 客户端。

    ``transport`` 只为测试注入（``httpx.MockTransport``/``ASGITransport``），
    生产走默认连接池。
    """

    def __init__(
        self,
        config: OidcConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._config = config
        self._transport = transport
        self._jwks: dict[str, PublicKey] | None = None
        self._jwks_at: datetime | None = None

    # -- JWKS ---------------------------------------------------------
    async def _fetch_jwks(self) -> dict[str, PublicKey]:
        async with httpx.AsyncClient(
            timeout=self._config.timeout_seconds, transport=self._transport
        ) as client:
            try:
                resp = await client.get(self._config.jwks_uri)
            except httpx.HTTPError as exc:
                log.error(
                    "拉取 JWKS 失败",
                    extra=log_extra(event_name="admin.oidc.jwks_unreachable"),
                )
                raise DependencyUnavailableError(
                    message="身份服务暂不可用（JWKS 无法获取）",
                    reason=ReasonCode.DEPENDENCY_TIMEOUT,
                ) from exc
        if resp.status_code != 200:
            raise DependencyUnavailableError(
                message="身份服务暂不可用（JWKS 返回异常）",
                reason=ReasonCode.DEPENDENCY_TIMEOUT,
            )
        try:
            keys = parse_jwks(resp.json())
        except (ValueError, IdTokenInvalid) as exc:
            # JWKS 结构不可用 = IdP 配置错误，**不是**客户端错误
            log.error(
                "JWKS 内容不可用",
                extra=log_extra(event_name="admin.oidc.jwks_invalid"),
            )
            raise DependencyUnavailableError(
                message="身份服务暂不可用（JWKS 不可信）",
                reason=ReasonCode.DEPENDENCY_TIMEOUT,
            ) from exc
        self._jwks = keys
        self._jwks_at = datetime.now(UTC)
        return keys

    async def keys(self, *, force: bool = False) -> dict[str, PublicKey]:
        fresh = (
            self._jwks is not None
            and self._jwks_at is not None
            and datetime.now(UTC) - self._jwks_at < timedelta(seconds=JWKS_CACHE_SECONDS)
        )
        if force or not fresh:
            return await self._fetch_jwks()
        assert self._jwks is not None
        return self._jwks

    # -- token 兑换 ----------------------------------------------------
    async def exchange_code(self, *, code: str, code_verifier: str) -> str:
        """服务端兑换授权码，返回 ``id_token`` 原文。

        client 凭据用 ``client_secret_post``（表单），这是 Keycloak/Auth0/
        Entra 都支持的最小交集；凭据**永远不出现在 URL 上**。
        """
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self._config.redirect_uri,
            "code_verifier": code_verifier,
            "client_id": self._config.client_id,
            "client_secret": self._config.client_secret,
        }
        async with httpx.AsyncClient(
            timeout=self._config.timeout_seconds, transport=self._transport
        ) as client:
            try:
                resp = await client.post(self._config.token_endpoint, data=data)
            except httpx.HTTPError as exc:
                log.error(
                    "token 端点不可达",
                    extra=log_extra(event_name="admin.oidc.token_unreachable"),
                )
                raise DependencyUnavailableError(
                    message="身份服务暂不可用（token 兑换失败）",
                    reason=ReasonCode.DEPENDENCY_TIMEOUT,
                ) from exc

        if resp.status_code != 200:
            # 不回显 IdP 的错误体：里面可能有 code/PKCE verifier 的片段
            log.warning(
                "token 兑换被拒",
                extra=log_extra(
                    event_name="admin.oidc.token_rejected",
                    http_status=resp.status_code,
                ),
            )
            raise UnauthenticatedError(
                message="登录失败，请重新发起登录",
                reason=ReasonCode.AUTH_REALM_MISMATCH,
            )
        try:
            payload = resp.json()
        except ValueError as exc:
            raise DependencyUnavailableError(
                message="身份服务暂不可用（token 响应不可解析）",
                reason=ReasonCode.DEPENDENCY_TIMEOUT,
            ) from exc
        id_token = payload.get("id_token") if isinstance(payload, Mapping) else None
        if not isinstance(id_token, str) or not id_token:
            # OIDC 授权码流必须返回 id_token；没有就是 flow 用错/IdP 不支持
            log.error(
                "token 响应缺少 id_token",
                extra=log_extra(event_name="admin.oidc.id_token_missing"),
            )
            raise UnauthenticatedError(
                message="登录失败，请重新发起登录",
                reason=ReasonCode.AUTH_REALM_MISMATCH,
            )
        return id_token

    # -- 校验 ---------------------------------------------------------
    async def verify_id_token(self, id_token: str, *, nonce: str) -> IdTokenClaims:
        """验签 + iss/aud/exp/nonce。

        key rotation 的处理：第一次 ``kid_unknown`` 时**强制重取一次 JWKS**，
        再失败才拒——否则换密钥当天所有人登不进来。
        """
        keys = await self.keys()
        verifier = IdTokenVerifier(
            keys,
            issuer=self._config.issuer,
            audience=self._config.client_id,
        )
        try:
            return verifier.verify(id_token, nonce=nonce)
        except IdTokenInvalid as exc:
            if exc.code != "kid_unknown":
                raise
            keys = await self.keys(force=True)
            verifier = IdTokenVerifier(
                keys,
                issuer=self._config.issuer,
                audience=self._config.client_id,
            )
            return verifier.verify(id_token, nonce=nonce)


def require_mfa(claims: IdTokenClaims) -> None:
    """MFA 闸门（`03:297` / `27:71` / `27:277`）。

    **不允许**在缺 MFA 时降级成普通登录：拒绝，且用注册 reason。
    """
    if not has_mfa(claims.amr, claims.acr):
        log.warning(
            "OIDC 声明缺少 MFA 标记",
            extra=log_extra(event_name="admin.oidc.mfa_missing"),
        )
        raise ForbiddenError(
            message="该操作需要多因子认证：请用支持 MFA 的身份提供方重新登录",
            reason=ReasonCode.AUTH_MFA_REQUIRED,
        )


def require_fresh_auth(
    claims: IdTokenClaims,
    *,
    max_age_seconds: int,
    must_be_after: float | None = None,
    now: int | None = None,
) -> None:
    """``auth_time`` 校验（`03:297` 要求验 MFA 的 ``auth_time``）。

    两件事：

    1. **不太旧**：超过 ``max_age_seconds`` 的认证不能当本次登录的 MFA 证据。
       IdP 侧「登录一次挂 8 小时」是常见配置，若照单全收，「MFA」就退化成
       「八小时内做过一次」——`27:73` 要求关键动作 5 分钟内 MFA，登录这里给
       10 分钟余量。
    2. **``step_up`` 必须是新的**：`03:297`「MG-01 step_up绑定当前operator
       并**强制新的MFA**」。拿旧 token 重放过回调不算再认证，必须严格晚于
       发起时记录的 ``auth_time``。
    """
    current = int(time.time()) if now is None else int(now)
    leeway = 60
    if claims.auth_time > current + leeway:
        # 未来时间 = 时钟异常或被构造，不能当新鲜证据
        raise _reauth_required("认证时间不可信")
    if current - claims.auth_time > max_age_seconds:
        raise _reauth_required("认证已超时，请重新完成多因子认证")
    if must_be_after is not None and claims.auth_time <= must_be_after:
        # 严格大于：等于说明还是同一次认证，没有「新的」MFA
        raise _reauth_required("需要完成一次新的多因子认证（step-up）")


def _reauth_required(message: str) -> Exception:
    """403 + ``AUTH_MFA_REQUIRED``：前端据此走 step-up（`03:433` 原文约定）。"""
    log.warning(
        "OIDC auth_time 不满足新鲜度要求",
        extra=log_extra(event_name="admin.oidc.auth_time_stale"),
    )
    return ForbiddenError(message=message, reason=ReasonCode.AUTH_MFA_REQUIRED)
