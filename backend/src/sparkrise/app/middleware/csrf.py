"""CSRF 防护中间件（双提交 + Origin 校验）。

依据：
- `31` §15：「write 要求 CSRF/Origin 及 Idempotency-Key」
- `26` §3.3：会话存 ``csrf_token_hash``，前端拿明文放 ``X-CSRF-Token``
- `27` §5：Cookie ``SameSite=Lax``（跨站 POST 不带 Cookie）
- `21` §3：Nginx 校验 Host/Origin，web 侧再校验一次

## 三层防护，缺一不可

| 层 | 机制 | 挡什么 |
| --- | --- | --- |
| 1 | ``SameSite=Lax`` | 跨站表单 POST 不带 Cookie |
| 2 | **Origin/Referer 校验** | 老浏览器不支持 SameSite、或同站不同子域攻击 |
| 3 | **双提交 CSRF token** | 同站 XSS 以外的场景（XSS 本身 CSRF token 也挡不住） |

**为什么不能只靠 SameSite**：
- 老浏览器（IE11、旧 Safari）不认
- ``SameSite=None`` 的第三方集成场景必须降级
- 同站不同子域（如 ``evil.example.com`` vs ``app.example.com``）不受保护

## 为什么不校验 GET

GET 必须**幂等且无副作用**（`31` §15 隐含要求）。若某 GET 有副作用，
那是接口设计错误，不该靠 CSRF 兜底。

## 豁免清单

登录/登出/回调等路径不需要 CSRF：
- 登录：还没有会话，无法有 csrf token
- 回调：平台签名校验替代

清单本身**唯一定义在 `public_paths` 模块**，本文件只做重新导出。
"""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from starlette.responses import JSONResponse

# 免 CSRF 路径的**唯一定义**在 `public_paths` 模块——本文件只做重新导出。
from sparkrise.app.middleware.public_paths import CSRF_EXEMPT as CSRF_EXEMPT
from sparkrise.common.contracts.errors import (
    ErrorCode,
    ErrorData,
    ErrorEnvelope,
    ReasonCode,
    error_payload,
)
from sparkrise.common.observability.logging import get_logger, log_extra

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Receive, Scope, Send

log = get_logger("app.csrf")

#: 需要 CSRF 校验的方法（**只校验状态变更**）
UNSAFE_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: 允许的 Origin 来源（由配置注入；此处留空表示用 ``allowed_origins`` 参数）
CSRF_HEADER = "x-csrf-token"


class CsrfMiddleware:
    """CSRF 防护（纯 ASGI）。

    ``allowed_origins``：允许的前端源（如 ``https://app.example.com``）。
    为空时**只做 token 校验**，跳过 Origin（本地开发）。生产必须配置。
    """

    def __init__(self, app: ASGIApp, *, allowed_origins: tuple[str, ...] = ()) -> None:
        self.app = app
        self.allowed_origins = tuple(o.rstrip("/") for o in allowed_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = scope.get("method", "GET").upper()
        path = scope.get("path", "")

        if method not in UNSAFE_METHODS or any(path.startswith(p) for p in CSRF_EXEMPT):
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}

        # ---- 1. Origin / Referer 校验 ----
        origin = headers.get("origin")
        referer = headers.get("referer")

        if self.allowed_origins:
            candidate = origin or (urlparse(referer).scheme + "://" + urlparse(referer).netloc if referer else None)
            if not candidate:
                # 既无 Origin 也无 Referer：拒绝（可能是构造的请求）
                await self._reject(scope, send, "缺少 Origin/Referer", ReasonCode.VALIDATION_FAILED)
                return
            if candidate.rstrip("/") not in self.allowed_origins:
                log.warning(
                    "Origin 不在允许列表",
                    extra=log_extra(event_name="csrf.origin.rejected", error_type="origin_mismatch"),
                )
                await self._reject(scope, send, "来源不被允许", ReasonCode.AUTH_SCOPE_MISSING, status=403)
                return

        # ---- 2. 双提交 token 校验 ----
        auth = (scope.get("state") or {}).get("auth")
        session = getattr(auth, "session", None) if auth else None

        # 未认证的写请求：由 AuthGuard 已拦（这里是防御性检查）
        if session is None:
            await self.app(scope, receive, send)
            return

        provided = headers.get(CSRF_HEADER)
        if not provided:
            await self._reject(scope, send, "缺少 CSRF token", ReasonCode.VALIDATION_FAILED, status=403)
            return

        import hashlib

        got = hashlib.sha256(provided.encode()).hexdigest()
        if not secrets.compare_digest(got, session.csrf_token_hash):
            log.warning(
                "CSRF token 不匹配",
                extra=log_extra(event_name="csrf.token.rejected", error_type="token_mismatch"),
            )
            await self._reject(scope, send, "CSRF token 无效", ReasonCode.VALIDATION_FAILED, status=403)
            return

        await self.app(scope, receive, send)

    async def _reject(
        self,
        scope: Scope,
        send: Send,
        message: str,
        reason: ReasonCode,
        *,
        status: int = 400,
    ) -> None:
        tid = (scope.get("state") or {}).get("trace_id") or secrets.token_hex(16)
        code = ErrorCode.FORBIDDEN if status == 403 else ErrorCode.INVALID_ARGUMENT
        env = ErrorEnvelope(
            code=code,
            message=message,
            trace_id=tid,
            data=ErrorData(reason=reason),
        )
        resp = JSONResponse(
            status_code=status,
            content=error_payload(env),
            headers={"X-Trace-Id": tid},
        )
        await resp(scope, lambda: None, send)  # type: ignore[arg-type]
