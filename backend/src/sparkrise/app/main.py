"""web 入口：``python -m sparkrise.app.main``。

依据 `24` §15.1：web 是**单 ASGI 进程**，entrypoint 固定为
``python -m sparkrise.app.main``。

启动方式：
- 开发：``python -m sparkrise.app.main``（本文件 ``__main__`` 用 uvicorn 起）
- 生产：``uvicorn sparkrise.app.main:app --host 0.0.0.0 --port 8000``
  （或 compose 里的 entrypoint，两者等价）

**不做**：多 worker、多进程、自签 JWT、内部 HTTP 回环（`24` §3 明确禁止）。
"""

from __future__ import annotations

from fastapi import FastAPI

from sparkrise.app.lifespan import lifespan
from sparkrise.app.middleware.error_handler import TraceMiddleware, register_error_handlers
from sparkrise.app.routers import register_realm_router

#: 全局 app 实例。uvicorn 用 ``sparkrise.app.main:app`` 引用。
app = FastAPI(
    title="SparkRise API",
    version="0.1.0",
    lifespan=lifespan,
    # 生产不暴露交互式文档（避免泄露内部路径结构）
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

# 1. 错误处理（最先注册，确保后续所有异常都走统一信封）
register_error_handlers(app)

# ---------------------------------------------------------------------------
# 中间件装配顺序（Starlette 语义：**后 add 的在外层**）
#
#   请求 → Trace → Auth → CSRF → 路由
#
# 为什么这个顺序：
# - Trace 最外：所有错误响应（含 Auth/CSRF 拒绝）都能带 trace_id
# - Auth 在 CSRF 外：CSRF 需要读 scope["state"]["auth"] 拿 session
#   （`31` §15：写操作校验会话里的 csrf_token_hash）
# - 路由最内
#
# 因此 add 顺序必须是**反向**：先 CSRF，再 Auth，最后 Trace。
# 反了会导致 CSRF 拿不到 auth，所有写请求被误拒。
# ---------------------------------------------------------------------------
from sparkrise.app.middleware.auth_guard import AuthGuardMiddleware
from sparkrise.app.middleware.csrf import CsrfMiddleware

# 先 add 的在内层
app.add_middleware(CsrfMiddleware)
app.add_middleware(AuthGuardMiddleware)
app.add_middleware(TraceMiddleware)  # 最外层

# 3. 路由
register_realm_router(app)



def main() -> None:
    """本地开发入口。生产用 uvicorn CLI 或 compose entrypoint。"""
    import uvicorn

    from sparkrise.common.config.settings import get_settings

    settings = get_settings()
    uvicorn.run(
        "sparkrise.app.main:app",
        host=settings.http_host,
        port=settings.http_port,
        # 单进程（24 §15.1）；不用 --workers
        workers=1,
        log_config=None,  # 日志由 lifespan 的 configure_logging 接管
        access_log=False,  # 访问日志由 Nginx 记，应用侧只记结构化事件
        # 默认 5s 太短：nginx upstream keepalive 池会拿到已关闭的连接 →
        # 用户「隔一会儿再用」偶发 502 / 网络异常。调到 65s，并让 nginx
        # 池空闲 4s 先淘汰；proxy_next_upstream error 再兜一层重试。
        timeout_keep_alive=65,
    )


if __name__ == "__main__":
    main()
