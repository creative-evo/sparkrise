"""登录/登出路由（`31` §52-53 的 AC-01）。

依据：
- `31` §53：``account POST /sessions``，body ``account_name!, password!, nonce!``，
  返回 ``SessionView / 200``
- `31` §52：``GET /sessions`` 查当前会话，需要 preauth 或已登录证明
- `31` §410：登录失败**统一提示** + 限流，防账号枚举
- `27` §5：Cookie ``__Host-sr_customer``
- `26` §3.3：会话字段

## 路径映射的说明

`31` 写的是 ``/sessions``（纯 API 视角）。本项目实际路径为
``/api/v1/account/auth/login``——这是**H5 前端契约**（见 `03` §6.3 AC-01）。
两者语义一致，路径不同是既有约定；路由注释里标注对应关系，不改契约。
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from sparkrise.common.contracts.errors import (
    ForbiddenError,
    RateLimitedError,
    ReasonCode,
    UnauthenticatedError,
    ValidationError,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.account.application.password_service import (
    dummy_verify,
    needs_rehash,
    verify_password,
)
from sparkrise.modules.account.application.session_service import (
    CUSTOMER_COOKIE,
    IDLE_TIMEOUT,
    cookie_attrs,
)
from sparkrise.modules.account.infrastructure.persistence.audit_repository import (
    ActorType,
    AuditAction,
    AuditReason,
    AuditRepository,
    Decision,
    hash_identifier,
)
from sparkrise.modules.account.infrastructure.persistence.repositories import (
    AccountRepository,
)

log = get_logger("account.auth")

router = APIRouter(prefix="/api/v1/account/auth", tags=["account"])


def _jti_of(token: str) -> str:
    """token → 吊销表里的 ``jti``（sha256 hex，与 ``sr:session:v1:{hash}`` 同口径）。

    本系统的会话 token 是 CSPRNG 随机串，没有 JWT 的 jti 三元组；把它的 sha256
    作为「签发域内唯一的令牌 ID」，满足 ``uk_token_revocation(issuer, jti)``，
    且不落明文 token（`26` §3.3）。
    """
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _parse_dt(value: str) -> datetime:
    """ISO8601 → datetime（会话里存的是字符串）。"""
    return datetime.fromisoformat(value)


# ---------------------------------------------------------------------------
# 登录 nonce（防重放）
# ---------------------------------------------------------------------------


#: 服务端签发 nonce 的前缀。**不是安全边界**——真正的一次性来自 Redis 里的
#: 存在性（``GETDEL`` 拿到值才算数）。前缀只用于区分两条路径：
#: 带前缀 = 「服务端签发的挑战」，必须能在 Redis 里被原子取出，取不到就是
#: 重放或伪造，**不允许回退到客户端自编路径**。
PREAUTH_NONCE_PREFIX = "srp_"


class LoginNonceStore:
    """登录 nonce：**服务端挑战签发 + 一次性消费**（`03` §1 / `31` §52-53、§411）。

    ## 为什么必须真的校验

    `03` §1：「客户登录/新账号邀请领取采用 GET /sessions 建立的短时 preauth
    事务/CSRF 与 Origin，**不能因无登录会话省略防护**」。`31` §411：
    「同源 CSRF/preauth 与一次性 nonce 沿 03/27」。契约把 nonce 定为
    **请求体必填**字段（``account_name!, password!, nonce!``）；只在 DTO 里
    声明却不校验，等于把防重放降级成「客户端自觉」——抓到一个登录包就能
    无限重放。

    ## 两条路径，两条各自的强度

    | nonce 形态 | 来源 | 校验方式 | 强度 |
    | --- | --- | --- | --- |
    | ``srp_...`` | :meth:`issue`，由 **``GET /sessions``** 签发 | Redis ``GETDEL``：取到才算数 | **挑战-应答**：服务端没签过就一定被拒 |
    | 其它 | 前端 ``createLoginNonce()`` 本地生成 | Redis ``SET NX`` 一次性占位 | 只防请求重放，挡不住自编 |

    为什么保留第二条：登录流程已联调，直接拒自编 nonce 会把现有前端与 e2e
    全部打挂。所以保留为**兼容路径**，但每次落一条
    ``auth.login.nonce.client_generated`` 日志——灰度结束后据日志量决定何时
    下线（届时这条分支改成硬拒即可）。

    ## ``GETDEL`` 是这里唯一正确的原子操作

    先 ``GET`` 再 ``DEL`` 有「两个请求同时读到同一个值」的窗口，两个都能登录
    成功。``GETDEL`` 是单条命令的原子「取出并删除」，第二个请求必然拿到
    ``None``——这就是「同一 nonce 只能登录一次」的实现基础。

    ## 为什么在验口令之前消费

    先消费再验口令：口令错也把票据用掉，避免「一次 nonce + 无限次口令猜测」。
    前端每次提交都会取新票据，用户体验不受影响。
    """

    #: 消费窗口（占位标记 TTL）：10 分钟，与 ``SUGGESTED_TTL[KeyKind.NONCE]`` 一致
    TTL_SECONDS = 10 * 60
    #: 服务端签发挑战的有效期：**5 分钟**，比消费窗口短——它是挑战不是会话
    ISSUE_TTL_SECONDS = 5 * 60

    def __init__(self, redis: Any, environment: Any) -> None:
        self._redis = redis
        self._env = environment

    def _digest(self, nonce: str) -> str:
        # nonce 是凭据类数据，不落 Redis key 明文
        return hashlib.sha256(nonce.encode("utf-8")).hexdigest()

    def _issued_key(self, nonce: str) -> str:
        from sparkrise.common.transport.redis_keys import KeyKind, key

        return key(
            KeyKind.NONCE, "login-issued", self._digest(nonce), environment=self._env
        )

    def _used_key(self, nonce: str) -> str:
        from sparkrise.common.transport.redis_keys import KeyKind, key

        return key(
            KeyKind.NONCE, "login-used", self._digest(nonce), environment=self._env
        )

    # -- 签发 ---------------------------------------------------------------

    async def issue(self) -> dict[str, str]:
        """签发一个 preauth 挑战：``{nonce, csrf_token, expires_at}``。

        - ``nonce``：服务端 CSPRNG 生成，带 :data:`PREAUTH_NONCE_PREFIX` 前缀；
        - ``csrf_token``：**preauth 域**的一次性 CSRF，与登录后的会话 CSRF
          不同域（那一个由 ``SessionService`` 在登录成功时下发）。本次登录
          提交用完即废；
        - Redis 里 ``issued_key → csrf_token``，TTL 5 分钟。

        端点未登录可访问，所以 **绝不** 放任何会话/账号信息进响应体。
        """
        import secrets

        from sparkrise.common.contracts.errors import DependencyUnavailableError

        if self._redis is None:
            raise DependencyUnavailableError(
                message="认证服务未就绪",
                reason=ReasonCode.DEPENDENCY_TIMEOUT,
            )
        nonce = PREAUTH_NONCE_PREFIX + secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)
        try:
            await self._redis.set(
                self._issued_key(nonce),
                csrf_token,
                ex=self.ISSUE_TTL_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001
            raise DependencyUnavailableError(
                message="认证服务未就绪",
                reason=ReasonCode.DEPENDENCY_TIMEOUT,
            ) from exc

        expires_at = (
            datetime.now(UTC) + timedelta(seconds=self.ISSUE_TTL_SECONDS)
        ).isoformat()
        return {"nonce": nonce, "csrf_token": csrf_token, "expires_at": expires_at}

    # -- 消费 ---------------------------------------------------------------

    async def consume(self, nonce: str, csrf_token: str | None = None) -> bool:
        """消费一次 nonce；重放/伪造抛 401。返回是否**服务端签发**。

        ``csrf_token`` 由路由从 ``X-CSRF-Token`` 头取来：服务端签发的挑战会
        校验它与 Redis 里存的值一致；未带则只做一次性校验（兼容路径）。
        """
        from sparkrise.common.contracts.errors import DependencyUnavailableError

        if self._redis is None:
            # fail-closed：宁可登录不可用，也不在无防重放能力时放行
            raise DependencyUnavailableError(
                message="认证服务未就绪",
                reason=ReasonCode.DEPENDENCY_TIMEOUT,
            )

        if nonce.startswith(PREAUTH_NONCE_PREFIX):
            # ---- 服务端挑战：GETDEL 原子取出；取不到 = 重放或伪造 ----
            try:
                stored = await self._redis.getdel(self._issued_key(nonce))
            except Exception as exc:  # noqa: BLE001
                raise DependencyUnavailableError(
                    message="认证服务未就绪",
                    reason=ReasonCode.DEPENDENCY_TIMEOUT,
                ) from exc
            if stored is None:
                log.warning(
                    "服务端签发的 nonce 不存在（重放或伪造）",
                    extra=log_extra(event_name="auth.login.nonce.replayed"),
                )
                raise UnauthenticatedError(
                    message="登录凭据已失效，请刷新页面后重试",
                    reason=ReasonCode.AUTH_CSRF_INVALID,
                )
            expected = (
                stored.decode("utf-8") if isinstance(stored, bytes) else str(stored)
            )
            if csrf_token is not None and csrf_token != expected:
                log.warning(
                    "preauth CSRF 不匹配",
                    extra=log_extra(event_name="auth.login.preauth_csrf.mismatch"),
                )
                raise UnauthenticatedError(
                    message="登录凭据已失效，请刷新页面后重试",
                    reason=ReasonCode.AUTH_CSRF_INVALID,
                )
            return True

        # ---- 客户端自编 nonce：一次性占位（兼容路径，可下线）----
        try:
            ok = await self._redis.set(
                self._used_key(nonce), "1", nx=True, ex=self.TTL_SECONDS
            )
        except Exception as exc:  # noqa: BLE001
            # Redis 故障不能降级为「跳过校验」
            raise DependencyUnavailableError(
                message="认证服务未就绪",
                reason=ReasonCode.DEPENDENCY_TIMEOUT,
            ) from exc
        if not ok:
            log.warning(
                "登录 nonce 重复使用（疑似重放）",
                extra=log_extra(event_name="auth.login.nonce_replayed"),
            )
            raise UnauthenticatedError(
                message="登录凭据已失效，请刷新页面后重试",
                reason=ReasonCode.AUTH_CSRF_INVALID,
            )
        log.info(
            "登录使用客户端自编 nonce（兼容路径）",
            extra=log_extra(event_name="auth.login.nonce.client_generated"),
        )
        return False


# ---------------------------------------------------------------------------
# DTO
# ---------------------------------------------------------------------------


class LoginRequest(BaseModel):
    """`31` §53：``account_name!, password!, nonce!``。

    ``nonce`` 由前端从 ``GET /sessions`` 或页面加载时取，防重放。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    account_name: str = Field(min_length=1, max_length=191)
    password: str = Field(min_length=1, max_length=128)
    nonce: str = Field(min_length=8, max_length=128)
    #: 可选的租户选择（多租户账号）。不传则用第一个 active 成员关系。
    tenant_id: str | None = Field(default=None, max_length=150)

    @field_validator("account_name")
    @classmethod
    def _normalize_name(cls, v: str) -> str:
        """`26` §2.1：登录名 NFKC + 去首尾空白 + casefold 归一。

        **显示值原样保留**——这里只归一比对用的键。
        """
        import unicodedata

        return unicodedata.normalize("NFKC", v).strip().casefold()


class SessionView(BaseModel):
    """`31` §52-53 的 ``SessionView``。

    **不含 token**——token 只通过 Set-Cookie 下发，不进响应体。
    """

    model_config = ConfigDict(extra="forbid")

    account_id: str
    account_name: str
    display_name: str | None
    realm: str
    tenant_id: str | None
    tenant_name: str | None
    workspace_id: str | None
    library_id: str | None
    roles: list[str]
    capabilities: list[str]
    csrf_token: str
    idle_expires_at: str | None = None
    absolute_expires_at: str


# ---------------------------------------------------------------------------
# preauth 挑战端点（`31` §52 ``GET /sessions``）
# ---------------------------------------------------------------------------

#: 契约路径是 ``/api/v1/account/sessions``，而本文件 ``router`` 的前缀是
#: ``/api/v1/account/auth``。两者不是同一棵树，所以单开一个 router 而不是
#: 改 ``router`` 的前缀——改前缀会把已经联调的 ``/auth/login`` 一起打挂。
preauth_router = APIRouter(prefix="/api/v1/account", tags=["account"])


class PreauthChallengeView(BaseModel):
    """``GET /sessions`` 的响应（未登录可访问）。

    **只有三件套**，不放任何会话/账号/能力字段：这个端点在没有身份的时候
    就能被调用，多一个字段就是多一个信息泄露面。
    """

    model_config = ConfigDict(extra="forbid")

    nonce: str
    csrf_token: str
    expires_at: str


def _same_origin(request: Request, origin: str | None) -> bool:
    """Origin 与请求 Host 同源？

    `03` §1 要求 preauth 事务**绑 Origin**。这里不做「允许列表」（配置项
    未接线），而是用「同源」这个更窄的判断：跨站发起的 ``GET`` 拿不到本域
    Host 的 Origin，直接拒。

    无 ``Origin`` 头时放行：curl/服务端调用本来就不带 Origin，拒掉只会
    打挂 e2e 与运维脚本；浏览器发起的跨站请求**一定**带 Origin（
    ``Referer`` 在 HTTPS 下也必然带）。
    """
    if not origin:
        return True
    host = request.headers.get("host")
    if not host:
        return False
    parsed = urlparse(origin)
    if not parsed.netloc:
        return False
    return parsed.netloc.lower() == host.lower()


@preauth_router.get("/sessions", response_model=PreauthChallengeView)
async def issue_session_challenge(request: Request) -> PreauthChallengeView:
    """签发登录 preauth 挑战（`03` §1 / `31` §52 ``GET /sessions``）。

    契约原文：「客户登录/新账号邀请领取采用 GET /sessions 建立的短时
    preauth 事务/CSRF 与 Origin，**不能因无登录会话省略防护**」。

    这个端点就是那个「短时 preauth 事务」的入口：下发服务端生成的
    ``nonce``，登录时凭它换取会话。**它不建会话、不下 Cookie、不查库**，
    只是一个挑战。

    ## 为什么必须有它

    没有服务端签发，``nonce`` 只能由客户端自己编——服务端无从判断「这个
    nonce 是我发的还是攻击者编的」，防重放退化成「防同一个包重放两次」。
    有了签发，``srp_`` 开头的 nonce 必须能在 Redis 里被原子取出，取不到
    就是伪造/重放，直接 401。

    ## 不做的事

    不把 `nonce` 的签发与账号名绑定：签发时调用方还没提交账号，硬绑会
    强迫前端两段式调用；绑账号发生在登录消费那一刻（同一次请求内）。
    """
    state = getattr(request.app.state, "sr", None)
    if state is None:
        # 进程还没走完 lifespan（或起的不是本 app）：**不能**签一个假的挑战
        from sparkrise.common.contracts.errors import DependencyUnavailableError

        raise DependencyUnavailableError(
            message="认证服务未就绪",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )
    if not _same_origin(request, request.headers.get("origin")):
        log.warning(
            "preauth 挑战 Origin 不同源",
            extra=log_extra(event_name="auth.preauth.origin_rejected"),
        )
        raise ForbiddenError(
            message="请求来源不可信",
            reason=ReasonCode.AUTH_CSRF_INVALID,
        )

    store = LoginNonceStore(state.cache, state.settings.environment)
    issued = await store.issue()
    log.info(
        "签发 preauth 挑战",
        extra=log_extra(event_name="auth.preauth.issued"),
    )
    return PreauthChallengeView(**issued)


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------


@preauth_router.post("/sessions")
@router.post("/login", deprecated=True)
async def login(
    body: LoginRequest, request: Request, response: Response
) -> SessionView:
    """登录（`31` §53 AC-01_post）。

    失败**统一提示**「账号或口令错误」，不区分账号不存在/口令错/被禁用
    （`31` §410：防账号枚举）。
    """
    state = request.app.state.sr
    if state.sessions is None or state.limiter is None or state.repo is None or state.engine is None:
        from sparkrise.common.contracts.errors import DependencyUnavailableError

        raise DependencyUnavailableError(
            message="认证服务未就绪",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )

    if not _same_origin(request, request.headers.get("origin")):
        raise ForbiddenError(message="登录来源不可信", reason=ReasonCode.AUTH_CSRF_INVALID)
    if not body.nonce.startswith(PREAUTH_NONCE_PREFIX) or not request.headers.get("x-csrf-token"):
        raise UnauthenticatedError(message="请先获取登录挑战", reason=ReasonCode.AUTH_CSRF_INVALID)
    client_ip = _client_ip(request)

    # ---- 0. 一次性 nonce（`03` §1：不能因无登录会话省略防护）----
    # 必须在限流之后、验口令之前：既让限流先挡住暴力尝试，
    # 又保证「一个 nonce 只能配一次口令校验」。
    nonce_store = LoginNonceStore(state.cache, state.settings.environment)

    # ---- 1. 限流预检（`31` §410：15 分钟内 5 次）----
    # Redis 故障 ≠ 配额已满：限流依赖不可用抛 LoginLimiterUnavailableError，
    # 这里转 503 E0007（fail-closed），不伪装成 429「尝试次数过多」。
    from sparkrise.modules.account.application.login_limiter import (
        LoginLimiterUnavailableError,
    )

    try:
        limit = await state.limiter.check(body.account_name, client_ip)
    except LoginLimiterUnavailableError as exc:
        if state.engine is not None:
            from sparkrise.common.db import session_scope as _ss

            async with _ss(state.engine) as _db:
                await AuditRepository().record_safely(
                    _db,
                    action=AuditAction.LOGIN_LIMITER_UNAVAILABLE,
                    decision=Decision.DENY,
                    reason_code=AuditReason.DEPENDENCY_UNAVAILABLE,
                    trace_id=_trace_of(request),
                    actor_type=ActorType.ANONYMOUS,
                    actor_id="anonymous",
                    metadata={
                        "client_ip": client_ip,
                        "account_name_hash": hash_identifier(body.account_name),
                        "error_code": "E0007",
                        "http_status": 503,
                        "realm": "customer",
                    },
                )
                await _db.commit()
        from sparkrise.common.contracts.errors import DependencyUnavailableError

        raise DependencyUnavailableError(
            message="登录服务暂时不可用，请稍后重试",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
            retry_after_seconds=900,
        ) from exc

    if not limit.allowed:
        if state.engine is not None:
            from sparkrise.common.db import session_scope as _ss

            async with _ss(state.engine) as _db:
                await AuditRepository().record_safely(
                    _db,
                    action=AuditAction.LOGIN_RATE_LIMITED,
                    decision=Decision.DENY,
                    reason_code=AuditReason.RATE_LIMITED,
                    trace_id=_trace_of(request),
                    actor_type=ActorType.ANONYMOUS,
                    actor_id="anonymous",
                    metadata={
                        "client_ip": client_ip,
                        "account_name_hash": hash_identifier(body.account_name),
                        "attempt_count": 0,
                        "window_seconds": limit.retry_after,
                    },
                )
                await _db.commit()
        raise RateLimitedError(
            message=f"尝试次数过多，请 {limit.retry_after} 秒后重试",
            reason=ReasonCode.RATE_LIMIT_EXCEEDED,
            # **参数名是 ``retry_after_seconds``**，不是 ``retry_after``。
            # `AppError.__init__` 没有 ``retry_after`` 形参，写错会抛 TypeError，
            # 让本应返回 429 E0008 的限流响应变成 500 E0006
            # （WL-175 由前端联调实测发现：Redis 不可用时 limiter fail-closed，
            #  任何登录都会撞上这条分支）。
            retry_after_seconds=limit.retry_after,
        )

    from sparkrise.common.db import session_scope

    # ---- 1.5 nonce 一次性消费（防重放；重复使用 → 401 AUTH_CSRF_INVALID）----
    # 服务端签发的 ``srp_`` nonce 走 GETDEL 挑战校验；自编 nonce 走一次性占位。
    # ``X-CSRF-Token`` 只在服务端签发路径上校验（preauth 域的一次性 token）。
    trusted_nonce = await nonce_store.consume(
        body.nonce, request.headers.get("x-csrf-token")
    )
    if not trusted_nonce:
        raise UnauthenticatedError(message="登录挑战无效", reason=ReasonCode.AUTH_CSRF_INVALID)

    async with session_scope(state.engine) as db:
        account = await state.repo.get_account_by_name(db, body.account_name)

        # ---- 2. 口令校验 ----
        if account is None:
            # 账号不存在：消耗等量时间，防时序枚举（31 §410）
            dummy_verify()
            await state.limiter.record_failure(body.account_name, client_ip)
            await _audit_fail(db, request, body.account_name, client_ip, AuditReason.NO_SUCH_ACCOUNT)
            raise UnauthenticatedError(
                message="账号或口令错误",
                reason=ReasonCode.AUTH_SESSION_EXPIRED,
            )

        if not verify_password(account.password_hash, body.password):
            await state.limiter.record_failure(body.account_name, client_ip)
            await _audit_fail(db, request, body.account_name, client_ip, AuditReason.BAD_PASSWORD)
            raise UnauthenticatedError(
                message="账号或口令错误",
                reason=ReasonCode.AUTH_SESSION_EXPIRED,
            )

        # ---- 3. 账号状态 ----
        if not account.is_enabled:
            await state.limiter.record_failure(body.account_name, client_ip)
            await _audit_fail(db, request, body.account_name, client_ip, AuditReason.ACCOUNT_DISABLED)
            # 提示与口令错一致，不透露账号存在
            raise UnauthenticatedError(
                message="账号或口令错误",
                reason=ReasonCode.AUTH_SESSION_EXPIRED,
            )

        # ---- 4. 选租户与成员 ----
        memberships = await state.repo.list_memberships(db, account.account_id)
        active = [m for m in memberships if m.status.value == "active"]
        if not active:
            # 无 active 成员：允许登录但无租户上下文（等邀请）
            chosen = None
        elif body.tenant_id:
            chosen = next((m for m in active if m.tenant_id == body.tenant_id), None)
            if chosen is None:
                raise ValidationError(
                    message="不在该租户内", reason=ReasonCode.AUTH_SCOPE_MISSING
                )
        else:
            chosen = active[0]

        tenant = None
        caps: set[str] = set()
        roles: list[str] = []
        if chosen is not None:
            tenant = await state.repo.get_tenant(db, chosen.tenant_id)
            if tenant is None or tenant.status.value != "active":
                raise UnauthenticatedError(
                    message="租户不可用", reason=ReasonCode.AUTH_SESSION_EXPIRED
                )
            roles = [chosen.role_code]
            rows = await state.repo.list_capabilities(
                db, chosen.tenant_id, (chosen.role_code,)
            )
            allowed = {c.capability for c in rows if c.allowed}
            denied = {c.capability for c in rows if not c.allowed}
            caps = allowed - denied

        # ---- 5. 口令参数升级（登录成功时顺便做）----
        if needs_rehash(account.password_hash):
            await state.repo.bump_credential_version(
                db, account.account_id, expected_revision=account.revision
            )
            log.info(
                "口令哈希参数需升级，已递增 credential_version",
                extra=log_extra(event_name="password.rehash_needed"),
            )

        # ---- 5.5 审计（成功路径，与业务同事务）----
        audit = AuditRepository()
        await audit.record_safely(
            db,
            action=AuditAction.LOGIN_SUCCESS,
            decision=Decision.ALLOW,
            reason_code=AuditReason.OK,
            trace_id=_trace_of(request),
            tenant_id=chosen.tenant_id if chosen else None,
            actor_type=ActorType.CUSTOMER,
            actor_id=account.account_id,
            target_id=account.account_id,
            metadata={
                "client_ip": client_ip,
                "account_name_hash": hash_identifier(body.account_name),
                "realm": "customer",
                "role_code": chosen.role_code if chosen else None,
            },
        )

        # ---- 6. 签发会话 ----
        issued = await state.sessions.issue(
            account_id=account.account_id,
            credential_version=account.credential_version,
            tenant_id=chosen.tenant_id if chosen else None,
            permission_version=chosen.permission_version if chosen else 0,
        )
        await db.commit()

    # ---- 7. 清限流计数（只清本账号；IP 维度随窗口自然过期）+ 写 Cookie ----
    await state.limiter.reset(body.account_name)

    # 直接用签发时构造好的属性（含 value）
    response.set_cookie(**issued.cookie_attrs)  # type: ignore[arg-type]

    log.info(
        "登录成功",
        extra=log_extra(event_name="auth.login.success"),
    )

    return SessionView(
        account_id=account.account_id,
        account_name=account.account_name,
        display_name=account.display_name,
        realm=issued.data.realm,
        tenant_id=issued.data.tenant_id,
        tenant_name=tenant.name if tenant else None,
        workspace_id=issued.data.workspace_id,
        library_id=issued.data.library_id,
        roles=roles,
        capabilities=sorted(caps),
        csrf_token=issued.csrf_token,
        idle_expires_at=(
            (
                datetime.fromisoformat(issued.data.last_active_at) + IDLE_TIMEOUT
            ).isoformat()
            if IDLE_TIMEOUT is not None
            else None
        ),
        absolute_expires_at=issued.data.absolute_expires_at,
    )


@router.post("/logout", status_code=204, response_class=Response)
async def logout(request: Request, response: Response):
    """登出（幂等）。清除会话与 Cookie。

    **注意**：本函数**不能**标注返回类型（连 ``-> None`` 都不行），
    否则 FastAPI 会认为它要返回响应体，与 204 冲突并抛
    ``Status code 204 must not have a response body``。
    实际返回值被 ``response_class=Response`` 忽略。
    """
    state = request.app.state.sr
    token = request.cookies.get(CUSTOMER_COOKIE)
    if state.sessions is not None and token:
        auth = getattr(request.state, "auth", None)
        await state.sessions.revoke(token)
        if state.engine is not None and auth is not None and getattr(auth, "session", None):
            from sparkrise.common.db import session_scope as _ss

            async with _ss(state.engine) as _db:
                await AuditRepository().record_safely(
                    _db,
                    action=AuditAction.LOGOUT,
                    decision=Decision.ALLOW,
                    reason_code=AuditReason.OK,
                    trace_id=_trace_of(request),
                    tenant_id=auth.session.tenant_id,
                    actor_type=ActorType.CUSTOMER,
                    actor_id=auth.session.account_id,
                    target_id=auth.session.account_id,
                    metadata={"realm": auth.session.realm},
                    # `UE-audit-02`：把审计关联到那条幂等命令。
                    # `trace_id` 跨重试复用，替代不了 command_id——没有它，
                    # 「一次操作产生三条审计」到底是三次点击还是一次重试，
                    # 在审计里判定不了（审计表 append-only，写错了补不回来）。
                    command_id=request.headers.get("X-Idempotency-Key"),
                )
                # `UE-auth-revoke-01`：把吊销落库，不能只删 Redis。
                # 只删缓存的话，Redis 重启/驱逐/主从切换后这条 token 会在 TTL 内
                # 复活，而这条路径上没有任何东西会拦——`credential_version` 只
                # 兜底「全账号失效」，对「单条 token 吊销」无效。
                # `jti` 用 token 的 sha256 hex（与 sr:session:v1:{hash} 同口径）。
                await AccountRepository().record_token_revocation(
                    _db,
                    jti=_jti_of(token),
                    account_id=auth.session.account_id,
                    issuer=auth.session.realm,
                    expires_at=_parse_dt(auth.session.absolute_expires_at),
                    reason_code="logout",
                )
                await _db.commit()
    response.delete_cookie(
        CUSTOMER_COOKIE, path="/", secure=True, httponly=True, samesite="lax"
    )


@router.get("/session")
async def current_session(request: Request) -> SessionView:
    """当前会话（`31` §52 AC-01_get）。

    认证由中间件完成；这里只读 ``request.state.auth``。
    """
    auth = getattr(request.state, "auth", None)
    if auth is None or auth.session is None or auth.actor is None:
        raise UnauthenticatedError(
            message="请先登录", reason=ReasonCode.AUTH_SESSION_EXPIRED
        )

    s = auth.session
    a = auth.actor
    return SessionView(
        account_id=s.account_id,
        account_name=a.actor_id,  # 中间件未回填 account_name，用 id 占位
        display_name=None,
        realm=s.realm,
        tenant_id=s.tenant_id,
        tenant_name=None,
        workspace_id=s.workspace_id,
        library_id=s.library_id,
        roles=list(a.roles),
        capabilities=list(a.capabilities),
        csrf_token="",  # 只能在登录时返回一次，这里不回显
        idle_expires_at=(
            (
                datetime.fromisoformat(s.last_active_at) + IDLE_TIMEOUT
            ).isoformat()
            if IDLE_TIMEOUT is not None
            else None
        ),
        absolute_expires_at=s.absolute_expires_at,
    )


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _client_ip(request: Request) -> str:
    """取客户端 IP。

    `21` §3：Nginx 覆盖代理头，**只信任最后一跳**（``X-Real-IP`` 或
    ``X-Forwarded-For`` 的最右项）。不取最左项——那是客户端可伪造的。
    """
    real = request.headers.get("x-real-ip")
    if real:
        return real.strip()
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        parts = [p.strip() for p in fwd.split(",") if p.strip()]
        if parts:
            return parts[-1]
    return request.client.host if request.client else "0.0.0.0"


async def _audit_fail(
    db, request: Request, account_name: str, client_ip: str, reason: AuditReason
) -> None:
    """记录登录失败（**双写**：审计表 + 日志）。

    账号名一律 hash——审计表与日志都比数据库更容易被拿走。
    """
    from sparkrise.modules.account.infrastructure.persistence.audit_repository import (
        ActorType,
        AuditAction,
        AuditRepository,
        Decision,
        hash_identifier,
    )

    audit = AuditRepository()
    await audit.record_safely(
        db,
        action=AuditAction.LOGIN_FAILED,
        decision=Decision.DENY,
        reason_code=reason,
        trace_id=_trace_of(request),
        actor_type=ActorType.ANONYMOUS,
        actor_id="anonymous",
        metadata={
            "client_ip": client_ip,
            "account_name_hash": hash_identifier(account_name),
            "realm": "customer",
        },
    )
    log.warning(
        "登录失败",
        extra=log_extra(
            event_name="auth.login.failed",
            error_type=reason.value,
            operation_id=hash_identifier(account_name),
        ),
    )


def _trace_of(request: Request) -> str:
    """取 trace_id，缺失时生成（不返回全 0）。"""
    import secrets

    return getattr(request.state, "trace_id", None) or secrets.token_hex(16)
