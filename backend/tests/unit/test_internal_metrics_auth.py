"""`GET /internal/metrics` 三件校验测试（`31` §17/§22、`24` §21、`59` §3.1）。

三件缺一即 403/404，**不返回 200 空体**：
1. 来源：TCP 对端必须落在受审 Nginx 白名单（不看 X-Forwarded-For）
2. 用途凭据：metrics-proxy header 常量时间比较；未配置 = 一律拒
3. 路由与方法：仅 GET 该路径；未启用即 404

这里是**离线**单元测试（httpx ASGI 传输），不等价于 T-7/T-8 的真实 mTLS 验收。
"""

from __future__ import annotations

import inspect
import os
from types import SimpleNamespace

import httpx
import pytest

from sparkrise.app import internal_metrics as im
from sparkrise.common.observability import metrics

TRUSTED_PEER = ("10.0.5.7", 41111)
UNTRUSTED_PEER = ("203.0.113.9", 41111)
HEADER_VALUE = "synthetic-metrics-proxy-token"
PROXY_CIDRS = "10.0.5.0/24,127.0.0.1"


@pytest.fixture()
def base_env(monkeypatch: pytest.MonkeyPatch) -> None:
    env = {
        "SPARKRISE_RELEASE_ID": "test-release-1",
        "SPARKRISE_DB_USER": "sr_web",
        "SPARKRISE_DB_PASSWORD": "test-db-pwd",
        "SPARKRISE_REDIS_CACHE_PASSWORD": "test-cache-pwd",
        "SPARKRISE_REDIS_WORK_PASSWORD": "test-work-pwd",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    for key in list(os.environ):
        if key.startswith("SPARKRISE_") and key not in env:
            monkeypatch.delenv(key, raising=False)


class _NoopHeartbeat:
    """替身心跳：单测不启后台线程。"""

    def __init__(self, *args, **kwargs) -> None:
        self.failures = 0

    def start(self) -> None:
        return None

    def beat(self) -> bool:
        return True

    def stop(self, **kwargs) -> None:
        return None


class _FakePool:
    """替身 SQLAlchemy 池：pool_stats 只读这四个内存计数（不发 SQL）。"""

    def size(self) -> int:
        return 4

    def checkedin(self) -> int:
        return 3

    def checkedout(self) -> int:
        return 1

    def overflow(self) -> int:
        return -2


@pytest.fixture()
def make_client(base_env: None, monkeypatch: pytest.MonkeyPatch):
    """构造 {peer: httpx 客户端} 的工厂；同时把 web 心跳换成空实现。"""
    from fastapi import FastAPI

    from sparkrise.app.middleware.error_handler import register_error_handlers
    from sparkrise.common.config.settings import Settings

    metrics.reset_registry()
    monkeypatch.setattr(im, "Heartbeat", _NoopHeartbeat)
    monkeypatch.setattr(im, "_web_heartbeat", None)

    def _build(**overrides):
        params = {
            "metrics_enabled": True,
            "metrics_proxy_header_value": HEADER_VALUE,
            "metrics_trusted_proxy_cidrs": PROXY_CIDRS,
            "release_id": "rel-test-1",
        }
        params.update(overrides)
        settings = Settings(**params)
        app = FastAPI(lifespan=None)
        register_error_handlers(app)
        app.include_router(im.router)
        app.state.sr = SimpleNamespace(settings=settings, ready=True)

        def client(peer: tuple[str, int]):
            return httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=peer),
                base_url="https://metrics.internal",
            )

        return app, client

    yield _build
    metrics.reset_registry()


class TestHappyPath:
    @pytest.mark.asyncio
    async def test_trusted_proxy_with_credential_returns_prometheus_text(self, make_client) -> None:
        _app, client = make_client()
        async with client(TRUSTED_PEER) as c:
            resp = await c.get("/internal/metrics", headers={"x-metrics-proxy": HEADER_VALUE})

        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/plain")
        body = resp.text
        assert body.strip(), "不得返回 200 空体"
        assert len(resp.content) <= metrics.MAX_PAYLOAD_BYTES
        assert "sr_workload_info" in body
        assert "sr_workload_sample_timestamp_seconds" in body
        assert 'workload="web"' in body
        assert "sr_app_ready" in body

    @pytest.mark.asyncio
    async def test_app_ready_reflects_lifespan_flag_without_probing(self, make_client) -> None:
        """`sr_app_ready` 取内存标志，不调 readiness（否则每次抓取都开 DB 连接）。"""
        app, client = make_client()
        app.state.sr.ready = False  # 没有 engine/cache 也能量出 0，说明没去探依赖
        async with client(TRUSTED_PEER) as c:
            resp = await c.get("/internal/metrics", headers={"x-metrics-proxy": HEADER_VALUE})
        assert resp.status_code == 200
        assert 'sr_app_ready{environment="dev",workload="web"} 0' in resp.text
        assert 'status="unknown"' in resp.text  # 未 ready 报 unknown，不谎称 ok

    @pytest.mark.asyncio
    async def test_payload_bytes_recorded_for_next_scrape(self, make_client) -> None:
        _app, client = make_client()
        async with client(TRUSTED_PEER) as c:
            await c.get("/internal/metrics", headers={"x-metrics-proxy": HEADER_VALUE})
            second = await c.get("/internal/metrics", headers={"x-metrics-proxy": HEADER_VALUE})
        assert "sr_metrics_payload_bytes" in second.text
        assert "sr_metrics_render_duration_seconds_count" in second.text

    @pytest.mark.asyncio
    async def test_pool_stats_exported_when_engine_present(self, make_client) -> None:
        """M-22~M-25：有 engine 时导出 pool_stats 四个快照值（含可能为负的 overflow）。"""
        app, client = make_client()
        app.state.sr.engine = SimpleNamespace(pool=_FakePool())
        async with client(TRUSTED_PEER) as c:
            resp = await c.get("/internal/metrics", headers={"x-metrics-proxy": HEADER_VALUE})
        assert resp.status_code == 200
        assert 'sr_db_pool_size{environment="dev",workload="web"} 4' in resp.text
        assert 'sr_db_pool_checked_out{environment="dev",workload="web"} 1' in resp.text
        assert 'sr_db_pool_checked_in{environment="dev",workload="web"} 3' in resp.text
        # 未饱和时 overflow 为负，原样导出不 clamp
        assert 'sr_db_pool_overflow{environment="dev",workload="web"} -2' in resp.text

    @pytest.mark.asyncio
    async def test_pool_stats_absent_when_no_engine(self, make_client) -> None:
        """没有 engine（DB 未装配）时不写该组 series——不补 0 假装池在。"""
        _app, client = make_client()
        async with client(TRUSTED_PEER) as c:
            resp = await c.get("/internal/metrics", headers={"x-metrics-proxy": HEADER_VALUE})
        assert resp.status_code == 200
        assert "sr_db_pool_size" not in resp.text


class TestThreeChecks:
    @pytest.mark.asyncio
    async def test_missing_credential_header_is_403(self, make_client) -> None:
        _app, client = make_client()
        async with client(TRUSTED_PEER) as c:
            resp = await c.get("/internal/metrics")
        assert resp.status_code == 403
        assert "sr_" not in resp.text or "sr_workload_info" not in resp.text

    @pytest.mark.asyncio
    async def test_wrong_credential_header_is_403(self, make_client) -> None:
        _app, client = make_client()
        async with client(TRUSTED_PEER) as c:
            resp = await c.get("/internal/metrics", headers={"x-metrics-proxy": "guess"})
        assert resp.status_code == 403

    @pytest.mark.asyncio
    async def test_untrusted_peer_is_403_even_with_credential(self, make_client) -> None:
        _app, client = make_client()
        async with client(UNTRUSTED_PEER) as c:
            resp = await c.get("/internal/metrics", headers={"x-metrics-proxy": HEADER_VALUE})
        assert resp.status_code == 403

    @pytest.mark.asyncio
    async def test_xff_cannot_impersonate_trusted_source(self, make_client) -> None:
        """来源只看 TCP 对端：伪造 X-Forwarded-For 不足以通过。"""
        _app, client = make_client()
        async with client(UNTRUSTED_PEER) as c:
            resp = await c.get(
                "/internal/metrics",
                headers={
                    "x-metrics-proxy": HEADER_VALUE,
                    "x-forwarded-for": "10.0.5.7",
                    "x-real-ip": "10.0.5.7",
                },
            )
        assert resp.status_code == 403

    @pytest.mark.asyncio
    async def test_empty_whitelist_denies_everything(self, make_client) -> None:
        _app, client = make_client(metrics_trusted_proxy_cidrs="")
        async with client(TRUSTED_PEER) as c:
            resp = await c.get("/internal/metrics", headers={"x-metrics-proxy": HEADER_VALUE})
        assert resp.status_code == 403

    @pytest.mark.asyncio
    async def test_garbage_cidr_entry_is_not_a_wildcard(self, make_client) -> None:
        _app, client = make_client(metrics_trusted_proxy_cidrs="not-a-cidr,10.0.5.0/zz")
        async with client(TRUSTED_PEER) as c:
            resp = await c.get("/internal/metrics", headers={"x-metrics-proxy": HEADER_VALUE})
        assert resp.status_code == 403

    @pytest.mark.asyncio
    async def test_unconfigured_credential_denies_everything(self, make_client) -> None:
        """凭据没配 = 一律拒（fail-closed），不是"没配就放行"。"""
        _app, client = make_client(metrics_proxy_header_value="")
        async with client(TRUSTED_PEER) as c:
            resp = await c.get("/internal/metrics", headers={"x-metrics-proxy": ""})
        assert resp.status_code == 403

    @pytest.mark.asyncio
    async def test_custom_header_name_is_honoured(self, make_client) -> None:
        _app, client = make_client(metrics_proxy_header_name="x-sr-metrics")
        async with client(TRUSTED_PEER) as c:
            bad = await c.get("/internal/metrics", headers={"x-metrics-proxy": HEADER_VALUE})
            good = await c.get("/internal/metrics", headers={"x-sr-metrics": HEADER_VALUE})
        assert bad.status_code == 403
        assert good.status_code == 200

    @pytest.mark.asyncio
    async def test_disabled_metrics_is_404(self, make_client) -> None:
        _app, client = make_client(metrics_enabled=False)
        async with client(TRUSTED_PEER) as c:
            resp = await c.get("/internal/metrics", headers={"x-metrics-proxy": HEADER_VALUE})
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_only_get_is_allowed(self, make_client) -> None:
        _app, client = make_client()
        async with client(TRUSTED_PEER) as c:
            for method in ("post", "put", "patch", "delete"):
                resp = await getattr(c, method)(
                    "/internal/metrics", headers={"x-metrics-proxy": HEADER_VALUE}
                )
                assert resp.status_code == 405, method

    @pytest.mark.asyncio
    async def test_other_paths_under_internal_do_not_exist(self, make_client) -> None:
        _app, client = make_client()
        async with client(TRUSTED_PEER) as c:
            resp = await c.get("/internal/other", headers={"x-metrics-proxy": HEADER_VALUE})
        assert resp.status_code == 404


class TestConstantTimeAndIsolation:
    def test_credential_compared_constant_time(self) -> None:
        """用途凭据必须常量时间比较（普通 != 会在首个不同字节提前返回）。"""
        source = inspect.getsource(im)
        assert "hmac.compare_digest" in source

    def test_no_database_access_in_metrics_endpoint(self) -> None:
        """只读内存（31 §17）：不 import sqlalchemy，也不查业务表。

        唯一允许的「池相关」是 ``db.pool_stats``（已有内存快照，用户已批准导出
        M-22~M-25）；它读的是 SQLAlchemy 池对象的内存计数，不发 SQL。
        所以约束写成「不直接 import sqlalchemy」+「不出现 query/execute/Session」，
        而不是把 pool_stats 也禁掉。
        """
        source = inspect.getsource(im)
        assert "import sqlalchemy" not in source
        assert "from sqlalchemy" not in source
        # 不查业务表：不执行任何 SQL / 不开 Session
        assert ".execute(" not in source
        assert "AsyncSession" not in source
        assert "pool_stats" in source

    def test_route_is_declared_once_without_schema(self) -> None:
        paths = [(tuple(r.methods), r.path) for r in im.router.routes]
        assert paths == [(("GET",), "/internal/metrics")]
        assert im.router.routes[0].include_in_schema is False

    def test_mounted_on_main_router(self) -> None:
        """W-13：`/internal/metrics` 必须挂在主 router 上（声明与实现不再不一致）。"""
        from sparkrise.app.routers import build_router

        paths = {r.path for r in build_router().routes}
        assert "/internal/metrics" in paths

    def test_settings_fail_closed_defaults(self, base_env: None) -> None:
        from sparkrise.common.config.settings import Settings

        s = Settings()
        assert s.metrics_enabled is False
        assert s.metrics_textfile_dir == ""
        assert s.metrics_proxy_header_value.get_secret_value() == ""
        assert s.metrics_trusted_proxy_cidrs == ""
        assert s.metrics_proxy_header_name == "x-metrics-proxy"
        assert s.metrics_stale_seconds == 30

    def test_secret_not_in_repr_or_safe_summary(self, base_env: None) -> None:
        from sparkrise.common.config.settings import Settings

        s = Settings(metrics_proxy_header_value=HEADER_VALUE)
        assert HEADER_VALUE not in repr(s)
        assert HEADER_VALUE not in str(s.safe_summary())
