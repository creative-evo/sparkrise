"""account 口令修改（`AC-18` ``POST /password-changes``）。

依据 `03` §2、`27` §5、`31` §172：

| ID | 方法/路径 | 请求 | 契约要求 |
| --- | --- | --- | --- |
| AC-18 | ``POST /password-changes`` | 旧口令/新口令/近期会话与 CSRF | 递增 ``credential_version``、撤旧会话并轮换；**Redis 故障提示已改口令需重新登录，不伪造保持登录** |

## 顺序为什么必须是这样

```
校验旧口令 → 递增 credential_version → 撤销旧会话 → 轮换新会话
```

1. **先校验旧口令**：否则拿到别人已登录的浏览器就能改口令接管账号。
2. **递增 ``credential_version``**：中间件每次请求都比对它，
   旧设备在下一次请求必然 401。**这是真正的撤权**，
   不依赖 Redis 里那条会话记录还在不在。
3. **再撤销旧会话**：主动清理 Redis（双保险），并让「记住我」之类的
   下游凭据一起失效。
4. **最后轮换新会话**：给当前设备发一个新 token，用户不用重新输口令。

## Redis 故障时为什么不能装成功

前 3 步里，1-2 步是 DB 事务（成功即已生效），3-4 步依赖 Redis。

若 Redis 不可用：口令**已经改了**，但旧会话没被主动清、新会话发不出来。
此时如果返回 ``authenticated=true``（假装还登录着），用户会以为一切正常，
而实际上下一次刷新就会 401——更糟的是，如果 ``credential_version`` 没生效
（例如改的是别的路径），旧会话还可能真的继续有效。

所以这里返回 ``kind=anonymous`` + ``notice``，明确告诉前端：
**口令已改，请重新登录**。这是诚实的部分成功，而不是伪造的完整成功。
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    ReasonCode,
    UnauthenticatedError,
    ValidationError,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.account.api.routes.billing import current_scope
from sparkrise.modules.account.api.routes.session_context import (
    CurrentSessionView,
    SessionAccountView,
)
from sparkrise.modules.account.application.password_service import (
    hash_password,
    verify_password,
)
from sparkrise.modules.account.application.session_service import (
    CUSTOMER_COOKIE,
    IDLE_TIMEOUT,
)
from sparkrise.modules.account.infrastructure.persistence.audit_repository import (
    ActorType,
    AuditAction,
    AuditReason,
    AuditRepository,
    Decision,
)
from sparkrise.modules.account.infrastructure.persistence.repositories import (
    AccountRepository,
)

log = get_logger("account.credentials")

router = APIRouter(prefix="/api/v1/account", tags=["account"])

#: Redis 故障时的提示文案（前端直接展示）。
PARTIAL_SUCCESS_NOTICE = "口令已修改成功，但旧会话未能自动撤销，请重新登录"


class PasswordChangeRequest(BaseModel):
    """`31` §172：``old_password!``、``new_password!``。

    **CSRF 不在 body 里**：`CsrfMiddleware` 校验 ``X-CSRF-Token`` 头 +
    Origin/Referer（POST 属不安全方法，带会话时强制校验）。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    old_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)


# ---------------------------------------------------------------------------
# AC-18
# ---------------------------------------------------------------------------


@router.post("/password-changes", response_model=CurrentSessionView)
async def change_password(
    body: PasswordChangeRequest, request: Request, response: Response
) -> CurrentSessionView:
    """`AC-18`：改口令并轮换会话。

    旧口令错误返回 **400**（不是 401）：401 会让前端把用户踢出登录态，
    而用户其实还登录着，只是这一个表单填错了。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    auth = getattr(request.state, "auth", None)
    session = getattr(auth, "session", None) if auth is not None else None
    if session is None:
        raise UnauthenticatedError(
            message="请先登录", reason=ReasonCode.AUTH_SESSION_EXPIRED
        )

    state = request.app.state.sr
    if state.sessions is None:
        raise DependencyUnavailableError(
            message="认证服务未就绪", reason=ReasonCode.DEPENDENCY_TIMEOUT
        )

    repo = AccountRepository()

    # ---- 1. 校验旧口令 + 2. 递增 credential_version（同事务）----
    async with session_scope(state.engine) as db:
        account = await repo.get_account(db, scope.account_id)
        if account is None:
            raise UnauthenticatedError(
                message="账号不可用", reason=ReasonCode.AUTH_SESSION_EXPIRED
            )
        if not verify_password(account.password_hash, body.old_password):
            # **不区分「口令错」与「哈希坏」**：`31` §410 统一提示
            raise ValidationError(
                message="旧口令不正确", reason=ReasonCode.VALIDATION_FAILED
            )
        if body.old_password == body.new_password:
            raise ValidationError(
                message="新口令不能与旧口令相同", reason=ReasonCode.VALIDATION_FAILED
            )

        # 强度校验在 hash_password 内（不足 12 位/过简单直接抛，DB 未被触碰）
        new_hash = hash_password(body.new_password)

        rows = await repo.change_password(
            db,
            account_id=account.account_id,
            password_hash=new_hash,
            expected_revision=account.revision,
        )
        if rows != 1:
            # CAS 失败：另一请求刚改过账号（口令或状态），本次必须重来
            raise ConflictError(message="账号状态已变更，请重新登录后再试")

        await AuditRepository().record_safely(
            db,
            action=AuditAction.PASSWORD_CHANGED,
            decision=Decision.ALLOW,
            reason_code=AuditReason.OK,
            trace_id=_trace_of(request),
            tenant_id=scope.tenant_id,
            actor_type=ActorType.CUSTOMER,
            actor_id=account.account_id,
            target_id=account.account_id,
            metadata={"realm": "customer"},
            # `UE-audit-02`：改密是幂等写操作（双击/超时重试都会到这儿），
            # 审计必须挂到那条命令上，否则「一次改密三条审计」判不出
            # 是重试还是三次点击。
            command_id=request.headers.get("X-Idempotency-Key"),
        )
        await db.commit()
        account_id = account.account_id
        display_name = account.display_name
        new_credential_version = account.credential_version + 1

    # ---- 3-4. Redis 段：撤销旧会话 + 轮换新会话（任一步失败都不许装成功）----
    try:
        await state.sessions.revoke_all_for_account(account_id)
        issued = await state.sessions.issue(
            account_id=account_id,
            credential_version=new_credential_version,
            tenant_id=session.tenant_id,
            permission_version=session.permission_version,
            workspace_id=session.workspace_id,
            library_id=session.library_id,
            realm=session.realm,
        )
    except Exception as exc:  # noqa: BLE001
        log.error(
            "口令已改但会话轮换失败（Redis 不可用）",
            extra=log_extra(
                event_name="password.changed.session_rotate_failed",
                error_type=type(exc).__name__,
            ),
        )
        response.delete_cookie(
            CUSTOMER_COOKIE, path="/", secure=True, httponly=True, samesite="lax"
        )
        return CurrentSessionView(
            kind="anonymous",
            authenticated=False,
            notice=PARTIAL_SUCCESS_NOTICE,
        )

    response.set_cookie(**issued.cookie_attrs)  # type: ignore[arg-type]
    log.info("口令已修改并轮换会话", extra=log_extra(event_name="password.changed"))

    return CurrentSessionView(
        kind="customer",
        authenticated=True,
        account=SessionAccountView(account_id=account_id, display_name=display_name),
        session_expires_at=_idle_expires_at(issued.data.last_active_at),
        # 轮换后新的 CSRF token：前端必须立刻替换旧值
        csrf_token=issued.csrf_token,
    )


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _idle_expires_at(last_active_at: str) -> str | None:
    """空闲到期时间；用户已取消空闲超时（``IDLE_TIMEOUT is None``）→ ``None``。"""
    from datetime import datetime

    if IDLE_TIMEOUT is None:
        return None
    return (datetime.fromisoformat(last_active_at) + IDLE_TIMEOUT).isoformat()


def _trace_of(request: Request) -> str:
    """取 trace_id，缺失时生成（不返回全 0）。"""
    import secrets

    return getattr(request.state, "trace_id", None) or secrets.token_hex(16)
