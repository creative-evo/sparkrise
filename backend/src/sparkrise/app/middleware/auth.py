"""认证状态加载（供 ``AuthGuardMiddleware`` 与测试使用）。

> 中间件本体是 ``auth_guard.AuthGuardMiddleware``（纯 ASGI）。
> 旧的 ``AuthMiddleware``（BaseHTTPMiddleware 版）已删除——它全仓零实例化，
> 且复核逻辑缺 ``is_token_revoked`` 校验，留着只是一份会漂移的副本。

``load_auth_state``：Cookie token → 会话 → 复核 → ``AuthState``。

依据：
- `27` §5：每次请求复核 ``credential_version``、membership/tenant 状态
- `24` §2：权限判定只读 ``role_capability`` 展开的 ``capabilities[]``
- `21` §3：两 realm 双重拒跨域（路径 + Cookie 用途都不同）
- `31` §17：未登录 E0002，越权 E0003
- `AGENTS.md`：禁止硬编码角色、禁止按 UI 推断

## 中间件做四件事

1. **取 token**：按 realm 选 Cookie（customer: ``__Host-sr_customer``）
2. **加载会话**：``SessionService.load()``（含两级过期）
3. **复核**：查 DB 拿最新 ``credential_version`` + membership + capabilities
4. **挂到 request.state**：``request.state.actor`` / ``session``

## 为什么复核要查 DB（不能只信会话）

会话是 Redis 里的快照。若不同步 DB：

- 管理员把某人降级/停用 → Redis 里 capabilities 还是旧的 → **撤权失效**
- 改口令 → ``credential_version`` 变了但会话不知道 → 旧设备仍可用

`27` §5 明确「每次访问复核 membership/tenant 及当前对象范围」。
代价是每请求一次 DB 查询（走主键索引，约 1ms），这是必须付的成本。

## 为什么放在中间件而非依赖注入

FastAPI 的 ``Depends`` 每个路由要写一遍。中间件保证**所有**路由（含未来新增）
自动受保护，不会因为某个路由忘了加依赖而裸奔。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
from typing import TYPE_CHECKING

from sparkrise.app.middleware.public_paths import PUBLIC_EXACT as PUBLIC_EXACT
from sparkrise.app.middleware.public_paths import PUBLIC_PREFIXES as PUBLIC_PREFIXES
from sparkrise.common.contracts.envelopes import ActorContext, Realm, Scope
from sparkrise.common.contracts.errors import ReasonCode
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.account.application.session_service import SessionData

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from sqlalchemy.ext.asyncio import AsyncSession

    from sparkrise.modules.account.infrastructure.persistence.repositories import (
        AccountRepository,
    )

log = get_logger("app.auth")

# 免认证路径前缀**唯一定义在 `public_paths`**，本文件只做重新导出
# （测试断言 `PUBLIC_PREFIXES is public_paths.PUBLIC_PREFIXES`）。


@dataclass
class AuthState:
    """挂在 ``request.state.auth`` 上。"""

    session: SessionData | None
    actor: ActorContext | None
    #: 会话 token（用于 touch / 登出）
    token: str | None
    #: 失败信息 (message, reason, http_status)；None 表示成功
    error: tuple[str, ReasonCode, int] | None = None


def _build_platform_actor(data: SessionData) -> ActorContext:
    """平台域 actor（无租户）。**能力为空**——平台权限由 operator 表另查。"""
    return ActorContext(
        realm=Realm.CONSOLE if data.realm == "platform_admin" else Realm.CUSTOMER,
        actor_id=data.account_id,
        scope=Scope(tenant_id=None),
        roles=(),
        capabilities=(),
        authenticated_at=datetime.now(UTC),
    )


# ---------------------------------------------------------------------------
# 供 ASGI 中间件复用的加载函数
# ---------------------------------------------------------------------------


def _jti_of(token: str) -> str:
    """token → 吊销表里的 ``jti``（sha256 hex）。

    与 ``sr:session:v1:{sha256(token)}`` 同口径：本系统 token 是 CSPRNG 随机串，
    没有 JWT 的 jti，用 sha256 作签发域内唯一令牌 ID，且不落明文。
    """
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def load_auth_state(state, token: str) -> AuthState:
    """按 token 加载并复核会话，返回 ``AuthState``（失败时 ``error`` 非空）。

    ``state`` 是 ``AppState``（含 engine/repo/sessions）。
    被 ``AuthGuardMiddleware``（纯 ASGI）与测试直接调用。
    """
    data = await state.sessions.load(token)
    if data is None:
        return AuthState(
            session=None,
            actor=None,
            token=None,
            error=("会话已过期，请重新登录", ReasonCode.AUTH_SESSION_EXPIRED, 401),
        )

    from sparkrise.common.db import session_scope

    try:
        async with session_scope(state.engine) as db:
            account = await state.repo.get_account(db, data.account_id)
            if account is None or not account.is_enabled:
                return AuthState(
                    None, None, None,
                    ("账号不可用", ReasonCode.AUTH_SESSION_EXPIRED, 401),
                )
            if account.credential_version != data.credential_version:
                return AuthState(
                    None, None, None,
                    ("凭据已变更，请重新登录", ReasonCode.AUTH_SESSION_EXPIRED, 401),
                )

            # `UE-auth-revoke-01`：单条 token 的吊销凭据在库里，必须查。
            # 只靠 Redis 会话键不够——Redis 重启/驱逐/主从切换后已吊销 token
            # 会在 TTL 内复活，而这条路径上没有任何东西会拦。
            # 查询走 uk_token_revocation(issuer, jti) 唯一索引 + expires_at 过滤，
            # 代价是一次主键级索引查找（可接受，且命中即 401 早退）。
            if await state.repo.is_token_revoked(db, _jti_of(token)):
                return AuthState(
                    None, None, None,
                    ("会话已注销，请重新登录", ReasonCode.AUTH_SESSION_EXPIRED, 401),
                )

            if data.tenant_id is None:
                return AuthState(
                    session=data,
                    actor=_build_platform_actor(data),
                    token=token,
                )

            membership = await state.repo.get_membership(
                db, data.tenant_id, data.account_id
            )
            if membership is None or membership.status.value != "active":
                return AuthState(
                    None, None, None,
                    ("成员状态不可用", ReasonCode.AUTH_SCOPE_MISSING, 403),
                )
            if membership.permission_version != data.permission_version:
                return AuthState(
                    None, None, None,
                    ("权限已变更，请重新登录", ReasonCode.AUTH_SESSION_EXPIRED, 401),
                )

            rows = await state.repo.list_capabilities(
                db, data.tenant_id, (membership.role_code,)
            )
            allowed = {c.capability for c in rows if c.allowed}
            denied = {c.capability for c in rows if not c.allowed}

            actor = ActorContext(
                realm=Realm(data.realm),
                actor_id=data.account_id,
                scope=Scope(
                    tenant_id=data.tenant_id,
                    workspace_id=data.workspace_id,
                    library_id=data.library_id,
                ),
                roles=(membership.role_code,),
                capabilities=tuple(sorted(allowed - denied)),
                authenticated_at=datetime.fromisoformat(data.created_at),
                mfa_verified_at=None,
            )
            return AuthState(session=data, actor=actor, token=token)
    except Exception as exc:  # noqa: BLE001
        log.error(
            "认证复核失败（依赖不可用）",
            extra=log_extra(
                event_name="auth.check.failed",
                error_type=type(exc).__name__,
            ),
        )
        return AuthState(
            None, None, None,
            ("服务暂不可用", ReasonCode.DEPENDENCY_TIMEOUT, 503),
        )
