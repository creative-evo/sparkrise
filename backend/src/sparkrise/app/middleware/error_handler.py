"""错误处理中间件：把 ``AppError`` 统一转成安全错误信封。

依据：
- `03` §223：所有错误含 ``trace_id`` 与可执行恢复路径
- `31` §17：``data`` 只含安全 ``reason``/``field_errors``/``retry_after_seconds``
- `37` §13.1：``safe_code`` 记日志，**不记**原始异常字符串/stack/locals

**为什么必须有这一层**：如果允许各路由自己 ``return JSONResponse(...)``，
错误格式会分裂成十几种，前端无法统一处理，且容易把内部堆栈透出去。
这里强制**唯一出口**。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from sparkrise.common.contracts.errors import (
    AppError,
    ErrorCode,
    ErrorData,
    ErrorEnvelope,
    InternalError,
    ReasonCode,
    error_payload,
)
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("app.error")


def _trace_id_of(request: Request) -> str:
    """取当前请求的 trace_id；缺失时用 32 个 0（不伪造随机值）。"""
    return getattr(request.state, "trace_id", None) or ("0" * 32)


def register_error_handlers(app: FastAPI) -> None:
    """注册全局异常处理器。**必须**在 ``app`` 创建后立即调用。"""

    # 注册**基类** AppError：Starlette 按 MRO 匹配，
    # 注册子类只能捕获那一个子类，兄弟异常（NotFound/Dependency 等）会漏到 500。
    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, AppError)
        trace_id = _trace_id_of(request)
        env = exc.to_envelope(trace_id)

        # 只记注册安全码，不记异常原文（37 §13.1）
        log.warning(
            "业务错误",
            extra=log_extra(
                event_name="http.error",
                safe_code=env.code.value,
                error_type=env.data.reason.value if env.data.reason else None,
                http_status=exc.http_status,
            ),
        )
        return JSONResponse(
            status_code=exc.http_status,
            content=error_payload(env),
        )

    @app.exception_handler(RequestValidationError)
    async def _request_validation(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """FastAPI 的请求体校验失败 → E0001 + 422 + field_errors。

        注意：这里**不**回显 ``exc.errors()`` 全文（可能含用户输入原文），
        只提取 ``loc`` 与 ``type`` 作为安全字段。
        """
        field_errors = []
        for e in exc.errors():
            loc = e.get("loc", ())
            # 去掉 'body'/'query' 前缀，拼成 a.b.c 形式
            path = ".".join(str(p) for p in loc if p not in ("body", "query", "path"))
            field_errors.append(
                {"path": path or "body", "rule": str(e.get("type", "invalid"))}
            )

        env = ErrorEnvelope(
            code=ErrorCode.INVALID_ARGUMENT,
            message="请求参数不合法",
            trace_id=_trace_id_of(request),
            data=ErrorData(
                reason=ReasonCode.VALIDATION_FAILED,
                field_errors=field_errors[:20],  # 最多 20 条，防响应体膨胀
            ),
        )
        return JSONResponse(status_code=422, content=error_payload(env))

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        """框架级 HTTP 异常（404/405 等）→ 映射到最近的系统码。"""
        mapping = {
            400: ErrorCode.INVALID_ARGUMENT,
            401: ErrorCode.UNAUTHENTICATED,
            403: ErrorCode.FORBIDDEN,
            404: ErrorCode.NOT_FOUND,
            405: ErrorCode.INVALID_ARGUMENT,
            409: ErrorCode.CONFLICT,
            413: ErrorCode.INVALID_ARGUMENT,
            415: ErrorCode.INVALID_ARGUMENT,
            422: ErrorCode.INVALID_ARGUMENT,
            429: ErrorCode.RATE_LIMITED,
            503: ErrorCode.DEPENDENCY_UNAVAILABLE,
        }
        code = mapping.get(exc.status_code, ErrorCode.INTERNAL)
        # 405/413/415 的 detail 是框架文案，不透出；其它也无必要透出
        messages = {
            ErrorCode.INVALID_ARGUMENT: "请求不合法",
            ErrorCode.UNAUTHENTICATED: "请先登录",
            ErrorCode.FORBIDDEN: "无权执行此操作",
            ErrorCode.NOT_FOUND: "资源不存在",
            ErrorCode.CONFLICT: "当前状态不允许此操作",
            ErrorCode.RATE_LIMITED: "请求过于频繁",
            ErrorCode.DEPENDENCY_UNAVAILABLE: "依赖服务暂时不可用",
            ErrorCode.INTERNAL: "服务内部错误",
        }
        env = ErrorEnvelope(
            code=code,
            message=messages[code],
            trace_id=_trace_id_of(request),
        )
        return JSONResponse(status_code=exc.status_code, content=error_payload(env))

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        """兜底：**绝不透出堆栈**，只记 error_type。

        注意：AppError 已被上面的处理器拦截，走到这里的一定是未预期异常。
        """
        trace_id = _trace_id_of(request)
        # 只记异常类名，不记 message/repr（可能含敏感数据）
        log.error(
            "未处理异常",
            extra=log_extra(
                event_name="http.unhandled",
                safe_code=ErrorCode.INTERNAL.value,
                error_type=type(exc).__name__,
                error_site="app.error_handler",
            ),
        )
        env = InternalError().to_envelope(trace_id)
        return JSONResponse(status_code=500, content=error_payload(env))


class TraceMiddleware(BaseHTTPMiddleware):
    """为每个请求生成/透传 trace_id，并写入日志上下文。

    - 接受合法的 W3C ``traceparent``（32 hex trace-id）
    - 非法或缺失时生成新的 32 hex
    - 响应回写 ``X-Trace-Id`` 供前端上报问题
    """

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable]
    ) -> object:
        import secrets

        from sparkrise.common.observability.logging import (
            clear_trace_context,
            set_trace_context,
        )

        trace_id: str | None = None
        traceparent = request.headers.get("traceparent")
        if traceparent:
            # 格式：00-{trace_id 32hex}-{span_id 16hex}-{flags}
            parts = traceparent.split("-")
            if len(parts) == 4 and len(parts[1]) == 32:
                cand = parts[1].lower()
                if all(c in "0123456789abcdef" for c in cand) and cand != "0" * 32:
                    trace_id = cand
        if trace_id is None:
            trace_id = secrets.token_hex(16)

        request.state.trace_id = trace_id
        set_trace_context(trace_id=trace_id, request_id=request.headers.get("x-request-id"))
        try:
            response = await call_next(request)
        finally:
            clear_trace_context()

        response.headers["X-Trace-Id"] = trace_id
        return response
