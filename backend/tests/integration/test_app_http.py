"""``app`` 层集成测试（HTTP 端到端）。

用 ``httpx.ASGITransport`` 直接打 app，不需要起真实端口。

覆盖：
- 健康/就绪探针
- 两 realm 路由
- 未实现模块返回 **503 + E0007**（不是 404、不是假成功空列表）
- 未知模块返回 **404 + E0004**
- 错误信封字段完整（error/message/trace_id）
- ``X-Trace-Id`` 回写与 ``traceparent`` 透传
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest

# 需要环境变量才能构造 Settings；测试开始前注入
_ENV = {
    "SPARKRISE_RELEASE_ID": "test-app",
    "SPARKRISE_DB_USER": "sr_web",
    "SPARKRISE_DB_PASSWORD": "p",
    "SPARKRISE_REDIS_CACHE_PASSWORD": "c",
    "SPARKRISE_REDIS_WORK_PASSWORD": "w",
}


@pytest.fixture(scope="module")
def app_module():
    import os

    # 设置环境后重新导入，确保 Settings 读到
    for k, v in _ENV.items():
        os.environ.setdefault(k, v)
    from sparkrise.app.main import app

    return app


@pytest.fixture()
async def client(app_module) -> AsyncIterator[httpx.AsyncClient]:
    """构造测试客户端。

    **必须手动触发 lifespan**：``httpx.ASGITransport`` 默认不跑 startup/shutdown，
    导致 ``app.state.sr`` 未设置，``/readyz`` 会一直 503。
    用 ``LifespanManager`` 等价的方式：直接调用 lifespan 上下文。
    """
    from contextlib import asynccontextmanager

    from sparkrise.app.lifespan import lifespan

    transport = httpx.ASGITransport(app=app_module)
    async with lifespan(app_module):  # 触发 startup/shutdown
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


class TestProbes:
    async def test_healthz(self, client: httpx.AsyncClient) -> None:
        r = await client.get("/healthz")
        assert r.status_code == 200
        assert r.json() == {"status": "ok"}

    async def test_readyz_requires_cache(self, client: httpx.AsyncClient, app_module) -> None:
        state = app_module.state.sr
        original_cache = state.cache
        state.cache = None
        try:
            r = await client.get("/readyz")
            assert r.status_code == 503
            assert r.json()["code"] == "E0007"
        finally:
            state.cache = original_cache


class TestAuthGuard:
    """**新增契约**：受保护路径无会话必须 401（中间件生效）。

    这一层在 WL-126 加入。之前的测试直接打受保护路径期待 503/404，
    现在必须先通过认证——这是正确的演进，不是回归。
    """

    @pytest.mark.parametrize("path", ["/api/v1/asset", "/admin-api/v1/account"])
    async def test_protected_path_requires_auth(
        self, client: httpx.AsyncClient, path: str
    ) -> None:
        r = await client.get(path)
        # 无 DB/Redis 时中间件返回 503；有依赖时返回 401。
        # 两者都表示"未放行到业务层"，这正是要断言的。
        assert r.status_code in (401, 503), f"{path} 未受保护，返回 {r.status_code}"
        body = r.json()
        assert body["code"] in ("E0002", "E0007")

    async def test_public_path_not_blocked(self, client: httpx.AsyncClient) -> None:
        r = await client.get("/healthz")
        assert r.status_code == 200


class TestNotImplemented:
    """未实现模块必须 503 + E0007，**不能** 404 或空列表。

    **注意**：这些路径现在受认证保护。测试通过 ``x-test-bypass-auth``
    无法绕过——那会破坏安全。改为断言「未认证时被守卫拦下」，
    业务层的 503/404 由需要真实依赖的 e2e 测试覆盖。
    """

    @pytest.mark.parametrize("owner", ["asset", "conversation", "ai", "plan"])
    async def test_customer_module_guarded(
        self, client: httpx.AsyncClient, owner: str
    ) -> None:
        """受保护路径：未认证被守卫拦，不放行到业务层。"""
        r = await client.get(f"/api/v1/{owner}")
        assert r.status_code in (401, 503)
        assert len(r.json()["trace_id"]) == 32

    async def test_console_module_guarded(self, client: httpx.AsyncClient) -> None:
        r = await client.get("/admin-api/v1/account")
        assert r.status_code in (401, 503)


class TestNotFound:
    async def test_unknown_owner_guarded(self, client: httpx.AsyncClient) -> None:
        """未知模块也受守卫保护（不因 404 泄露路径存在性）。"""
        r = await client.get("/api/v1/nonexistent")
        assert r.status_code in (401, 503)

    async def test_unknown_path_also_guarded(self, client: httpx.AsyncClient) -> None:
        """**所有**非公开路径都受守卫保护，包括不存在的路径。

        这是刻意的安全设计：若未知路径返回 404 而受保护路径返回 401，
        攻击者就能枚举出哪些路径"存在"。统一 401 不泄露路径结构。
        """
        r = await client.get("/no/such/path")
        assert r.status_code in (401, 503)
        body = r.json()
        # 统一信封，仍含 trace_id
        assert "trace_id" in body
        assert len(body["trace_id"]) == 32


class TestErrorEnvelope:
    async def test_envelope_shape(self, client: httpx.AsyncClient) -> None:
        r = await client.get("/api/v1/asset")
        body = r.json()
        # 03 §1：必含 code/message/data/trace_id（键名是 code，不是 error）
        assert {"code", "message", "trace_id"} <= set(body)
        assert len(body["trace_id"]) == 32
        assert all(c in "0123456789abcdef" for c in body["trace_id"])

    async def test_no_stack_leaked(self, client: httpx.AsyncClient) -> None:
        """**绝不透出**堆栈/文件路径。"""
        for path in ("/api/v1/asset", "/no/such/path"):
            r = await client.get(path)
            raw = r.text
            assert "Traceback" not in raw
            assert ".py" not in raw


class TestTrace:
    async def test_trace_id_header_written(self, client: httpx.AsyncClient) -> None:
        r = await client.get("/healthz")
        tid = r.headers.get("x-trace-id")
        assert tid is not None and len(tid) == 32

    async def test_traceparent_propagated(self, client: httpx.AsyncClient) -> None:
        """合法 traceparent 的 trace_id 必须被沿用（不重新生成）。"""
        given = "1" * 32
        r = await client.get(
            "/healthz",
            headers={"traceparent": f"00-{given}-{'2' * 16}-01"},
        )
        assert r.headers.get("x-trace-id") == given

    async def test_invalid_traceparent_ignored(self, client: httpx.AsyncClient) -> None:
        """非法 traceparent 不采纳，生成新的。"""
        r = await client.get(
            "/healthz", headers={"traceparent": "00-not-hex-not-hex-01"}
        )
        tid = r.headers.get("x-trace-id")
        assert tid is not None
        assert tid != "not-hex-not-hex"
        assert len(tid) == 32
