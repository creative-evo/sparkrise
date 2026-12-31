"""认证守卫中间件（纯 ASGI，惰性读 ``app.state``）。

## 为什么用纯 ASGI 而非 ``BaseHTTPMiddleware``

``BaseHTTPMiddleware`` 在构造时就要拿到依赖对象，但那些对象在
``lifespan`` 启动阶段才创建。纯 ASGI 中间件的 ``__call__`` 在**每个请求**
执行，此时 ``app.state.sr`` 已就绪。

另外 ``BaseHTTPMiddleware`` 会包装 response，对 SSE/流式响应有已知问题
（`21` §3 有 SSE 端点），纯 ASGI 更安全。

## 职责

1. 公开路径直接放行（仍尝试加载会话，便于页面显示登录态）
2. 受保护路径：无有效会话 → 401
3. 通过后把 ``AuthState`` 挂到 ``request.state.auth``

业务层的权限判定（``require_capability``）在路由里做——
中间件只负责「你是谁」，不负责「你能做什么」。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from starlette.responses import JSONResponse

# 免认证路径前缀的**唯一定义**在 `public_paths` 模块——本文件只做重新导出，
# 避免三份副本各自演化（曾因此让 AC-17 的改动打进死代码、线上仍 401）。
from sparkrise.app.middleware.public_paths import PUBLIC_EXACT as PUBLIC_EXACT
from sparkrise.app.middleware.public_paths import PUBLIC_PREFIXES as PUBLIC_PREFIXES
from sparkrise.common.contracts.errors import (
    ErrorCode,
    ErrorData,
    ErrorEnvelope,
    ReasonCode,
    error_payload,
)

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Receive, Scope, Send


def _is_public(path: str) -> bool:
    # 精确放行（preauth 挑战）先判，避免前缀匹配把兄弟路径一起放行
    return path in PUBLIC_EXACT or any(
        path == p or path.startswith(p) for p in PUBLIC_PREFIXES
    )


class AuthGuardMiddleware:
    """ASGI 认证守卫。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # 取 app.state.sr（lifespan 已创建）
        app = scope.get("app")
        state = getattr(getattr(app, "state", None), "sr", None)

        path = scope.get("path", "")

        # ---- realm 与 Nginx 注入的 ``X-Realm`` 头一致性交叉校验（21 §3）----
        # 路径推出的 realm 必须与头一致，不一致直接 403（防止手工构造
        # ``X-Realm: console`` 混入管理端）。放在最前：与登录态无关。
        from starlette.requests import Request

        from sparkrise.app.routers import assert_realm_matches_header
        from sparkrise.common.contracts.errors import ValidationError

        request = Request(scope, receive=receive)
        try:
            assert_realm_matches_header(request)
        except ValidationError:
            await _send_error(
                scope,
                send,
                403,
                "realm 与路径不一致",
                ErrorCode.FORBIDDEN,
                ReasonCode.AUTH_REALM_MISMATCH,
            )
            return

        # ---- console realm（/admin-api/*）----
        # `03` §9.1：两入口共用 account 服务，但**不能共用客户 session**。
        # 后台身份是 `__Host-sr_admin`，由路由层 `current_operator` 逐请求复核
        # （岗位/版本/状态必须查库）。这里只做一件事：**不把客户会话引进来**——
        # 否则客户 Cookie 会被当成后台身份，是跨域越权。
        if path.startswith("/admin-api/"):
            scope.setdefault("state", {})
            scope["state"]["auth"] = None
            await self.app(scope, receive, send)
            return

        # 未装配（lifespan 未跑完或单测直连 app）→ 公开路径放行，其余 503
        if state is None or state.sessions is None:
            if _is_public(path):
                await self.app(scope, receive, send)
                return
            await _send_error(scope, send, 503, "认证服务未就绪", ErrorCode.DEPENDENCY_UNAVAILABLE)
            return

        token = request.cookies.get("__Host-sr_customer")

        auth_state = None
        if token:
            from sparkrise.app.middleware.auth import load_auth_state

            auth_state = await load_auth_state(state, token)

        # 公开路径：无论有无会话都放行
        if _is_public(path):
            scope.setdefault("state", {})
            scope["state"]["auth"] = auth_state
            await self.app(scope, receive, send)
            return

        # 受保护路径
        if auth_state is None:
            await _send_error(
                scope, send, 401, "请先登录",
                ErrorCode.UNAUTHENTICATED, ReasonCode.AUTH_SESSION_EXPIRED,
            )
            return
        if auth_state.error is not None:
            msg, reason, status = auth_state.error
            await _send_error(scope, send, status, msg, _code_for(status), reason)
            return

        scope.setdefault("state", {})
        scope["state"]["auth"] = auth_state

        # 刷新空闲时间（不阻塞主流程）
        if token:
            try:
                await state.sessions.touch(token)
            except Exception:  # noqa: BLE001
                pass

        await self.app(scope, receive, send)


def _code_for(status: int) -> ErrorCode:
    return ErrorCode.UNAUTHENTICATED if status == 401 else (
        ErrorCode.FORBIDDEN if status == 403 else ErrorCode.DEPENDENCY_UNAVAILABLE
    )


async def _send_error(
    scope: Scope,
    send: Send,
    status: int,
    message: str,
    code: ErrorCode,
    reason: ReasonCode | None = None,
) -> None:
    """发送统一错误信封。"""
    # trace_id 由 TraceMiddleware 写入 scope["state"]；但中间件栈是
    # TraceMiddleware -> AuthGuard -> app，所以 AuthGuard 执行时
    # TraceMiddleware 尚未写入 scope["state"]。
    # 兜底：生成一个真实 trace_id 并回写响应头，而不是返回全 0
    # （全 0 会让前端无法上报定位）。
    import secrets

    tid = (scope.get("state") or {}).get("trace_id")
    if not tid:
        tid = secrets.token_hex(16)
        scope.setdefault("state", {})
        scope["state"]["trace_id"] = tid
    env = ErrorEnvelope(
        code=code,
        message=message,
        trace_id=tid,
        # ``ErrorEnvelope.data`` 是 **非可空** 字段（默认 ``ErrorData()``）。
        # 早期写成 ``ErrorData(reason=reason) if reason else None``，
        # 在「认证服务未就绪」（reason=None 的 503 分支）会抛
        # pydantic ValidationError → 中间件里未捕获 → 每个受保护请求变成
        # 500 而不是 503，fail-closed 的语义反而丢了。
        data=ErrorData(reason=reason),
    )
    headers = {"X-Trace-Id": tid}
    resp = JSONResponse(status_code=status, content=error_payload(env), headers=headers)
    await resp(scope, lambda: None, send)  # type: ignore[arg-type]
