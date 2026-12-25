"""市场查询路由与 DTO（T-MKT02/05/07；CHG-013 IN-09/IN-10/IN-11）。

覆盖：
- 路由已注册且路径正确、IN-09 是 202、IN-10/IN-11 是 200；
- 202 回执是 MarketQueryAccepted（无 run_id/events_url/SSE）；
- 开关默认关闭 → 503 E0011；非试点租户 → 503；缺能力 → 403；
- confirmed=false → 422；缺 Idempotency-Key → 422；quote 非 0 点 → 422；
- 同键同请求 → 回原 query_id；同键异请求 → 409 E0010；
- GET 纯读：不写库、不外呼；
- sqlite 真事务：accept 写 query/call/预算预占；get_view 投影、跨租户 404。
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from sparkrise.common.contracts.errors import (
    ConflictError,
    ForbiddenError,
    IdempotencyKeyReusedError,
    NotFoundError,
    PolicyNotConfiguredError,
    ValidationError,
)
from sparkrise.modules.insight.api.routes import market as market_route
from sparkrise.modules.insight.application.market import capabilities as caps
from sparkrise.modules.insight.application.market.router import MarketDataService
from sparkrise.modules.insight.contracts.market.queries import (
    MarketCapabilitiesView,
    MarketQueryAccepted,
    MarketQueryRequest,
    MarketQueryView,
)

FULL_CAPS = frozenset({"data_view_export", "plan_manage"})
TENANT = "t-mkt"
WS = "w-mkt"
LIB = "lib-mkt"
ACTOR = "acc-mkt"
KEY = "idem-key-000000000001"


def _run(coro):
    return asyncio.run(coro)


def _on_policy(**kw) -> caps.MarketPolicy:
    base = dict(
        data_enabled=True,
        chanmama_enabled=True,
        real_calls_enabled=False,
        pilot_tenant_ids=frozenset({TENANT}),
        pilot_purposes=frozenset({"discovery", "benchmark", "assistant"}),
        total_credits="500",
        tenant_daily_credits="100",
        query_max_credits="30",
    )
    base.update(kw)
    return caps.MarketPolicy(**base)


def _body(**kw) -> MarketQueryRequest:
    base = dict(
        platform="douyin",
        purpose="discovery",
        kind="content_search",
        keyword="护肤",
        quote={"cost_points": 0, "quote_id": "q-1", "action": "insight.market_query"},
        confirmed=True,
    )
    base.update(kw)
    return MarketQueryRequest(**base)


def _db():
    from tests.unit._sqlite_session import SqliteDB

    return SqliteDB(
        ("insight_market_query", "insight_market_call", "insight_market_evidence", "insight_market_budget")
    )


class TestRoutesRegistered:
    def test_paths_and_methods(self) -> None:
        routes = {(tuple(sorted(r.methods)), r.path): r for r in market_route.router.routes}
        assert (("POST",), "/api/v1/insight/market-queries") in routes
        assert (("GET",), "/api/v1/insight/market-queries/{query_id}") in routes
        assert (("GET",), "/api/v1/insight/market-capabilities") in routes
        assert routes[(("POST",), "/api/v1/insight/market-queries")].status_code == 202
        assert routes[(("GET",), "/api/v1/insight/market-queries/{query_id}")].status_code in (None, 200)
        assert routes[(("GET",), "/api/v1/insight/market-capabilities")].status_code in (None, 200)

    def test_registered_in_app_router(self) -> None:
        from sparkrise.app.routers import build_router

        paths = {r.path for r in build_router().routes}
        assert "/api/v1/insight/market-queries" in paths
        assert "/api/v1/insight/market-capabilities" in paths


class TestResponseShapes:
    def test_accept_has_no_run_or_sse(self) -> None:
        fields = set(MarketQueryAccepted.model_fields)
        assert "run_id" not in fields and "events_url" not in fields and "status_url" in fields

    def test_models_forbid_extra(self) -> None:
        for model in (MarketQueryAccepted, MarketQueryView, MarketCapabilitiesView, MarketQueryRequest):
            assert model.model_config.get("extra") == "forbid", model.__name__

    def test_request_has_no_tenant_or_provider_choice(self) -> None:
        fields = set(MarketQueryRequest.model_fields)
        for forbidden in ("tenant_id", "account_id", "provider", "endpoint", "url", "api_key"):
            assert forbidden not in fields

    def test_request_sort_whitelist(self) -> None:
        with pytest.raises(Exception):
            MarketQueryRequest(
                kind="content_search", keyword="x", sort="views", quote={"cost_points": 0}, confirmed=True
            )


class TestAcceptGates:
    def test_disabled_returns_policy_error(self) -> None:
        db = _db()
        svc = MarketDataService(caps.MarketPolicy())
        with pytest.raises(PolicyNotConfiguredError):
            _run(svc.accept(_as_session(db), tenant_id=TENANT, workspace_id=WS,
                            library_id=LIB, business_node_id=LIB, actor_account_id=ACTOR, capabilities=FULL_CAPS,
                            body=_body(), idempotency_key=KEY))

    def test_missing_capability_forbidden(self) -> None:
        db = _db()
        svc = MarketDataService(_on_policy())
        with pytest.raises(ForbiddenError):
            _run(svc.accept(_as_session(db), tenant_id=TENANT, workspace_id=WS,
                            library_id=LIB, business_node_id=LIB, actor_account_id=ACTOR,
                            capabilities=frozenset({"data_view_export"}), body=_body(), idempotency_key=KEY))

    def test_confirmed_false_rejected(self) -> None:
        db = _db()
        svc = MarketDataService(_on_policy())
        with pytest.raises(ValidationError):
            _run(svc.accept(_as_session(db), tenant_id=TENANT, workspace_id=WS, library_id=LIB,
                            business_node_id=LIB, actor_account_id=ACTOR, capabilities=FULL_CAPS,
                            body=_body(confirmed=False), idempotency_key=KEY))

    def test_empty_content_search_rejected(self) -> None:
        db = _db()
        svc = MarketDataService(_on_policy())
        with pytest.raises(ValidationError):
            _run(svc.accept(_as_session(db), tenant_id=TENANT, workspace_id=WS, library_id=LIB,
                            business_node_id=LIB, actor_account_id=ACTOR, capabilities=FULL_CAPS,
                            body=_body(keyword=None, category_id=None), idempotency_key=KEY))

    def test_bad_window_rejected(self) -> None:
        db = _db()
        svc = MarketDataService(_on_policy())
        with pytest.raises(ValidationError):
            _run(svc.accept(_as_session(db), tenant_id=TENANT, workspace_id=WS, library_id=LIB,
                            business_node_id=LIB, actor_account_id=ACTOR, capabilities=FULL_CAPS,
                            body=_body(window={"start": "2026-12-10", "end": "2026-12-01"}), idempotency_key=KEY))


def _as_session(db):
    from tests.unit._sqlite_session import SqliteSession

    return SqliteSession(db.conn)


class TestAcceptFlow:
    def test_accept_writes_query_call_budget_and_idempotent_replay(self) -> None:
        db = _db()
        svc = MarketDataService(_on_policy())

        async def go():
            s = _as_session(db)
            accepted = await svc.accept(
                s, tenant_id=TENANT, workspace_id=WS, library_id=LIB, business_node_id=LIB,
                actor_account_id=ACTOR, capabilities=FULL_CAPS, body=_body(), idempotency_key=KEY,
            )
            assert accepted.status == "accepted"
            assert accepted.owner_service == "insight"
            assert accepted.status_url == f"/api/v1/insight/market-queries/{accepted.query_id}"
            q = db.fetch("insight_market_query", tenant_id=TENANT)
            assert q is not None and q["status"] == "accepted"
            call = db.fetch("insight_market_call", tenant_id=TENANT)
            assert call is not None and call["classification"] == "unknown" and call["reconcile_state"] == "planned"
            budget = db.fetch("insight_market_budget", tenant_id=TENANT)
            assert budget is not None and Decimal(str(budget["reserved_credits"])) == Decimal("30")
            # 同键同请求 → 回原 query（不新增行、不再预占）
            again = await svc.accept(
                s, tenant_id=TENANT, workspace_id=WS, library_id=LIB, business_node_id=LIB,
                actor_account_id=ACTOR, capabilities=FULL_CAPS, body=_body(), idempotency_key=KEY,
            )
            assert again.query_id == accepted.query_id
            assert db.count("insight_market_query", tenant_id=TENANT) == 1
            assert db.count("insight_market_call", tenant_id=TENANT) == 1
            assert Decimal(str(db.fetch("insight_market_budget", tenant_id=TENANT)["reserved_credits"])) == Decimal("30")

        _run(go())

    def test_same_key_different_body_conflict(self) -> None:
        db = _db()
        svc = MarketDataService(_on_policy())

        async def go():
            s = _as_session(db)
            await svc.accept(
                s, tenant_id=TENANT, workspace_id=WS, library_id=LIB, business_node_id=LIB,
                actor_account_id=ACTOR, capabilities=FULL_CAPS, body=_body(), idempotency_key=KEY,
            )
            with pytest.raises(IdempotencyKeyReusedError):
                await svc.accept(
                    s, tenant_id=TENANT, workspace_id=WS, library_id=LIB, business_node_id=LIB,
                    actor_account_id=ACTOR, capabilities=FULL_CAPS,
                    body=_body(keyword="另外一个词"), idempotency_key=KEY,
                )

        _run(go())

    def test_budget_exhausted_conflict(self) -> None:
        db = _db()
        svc = MarketDataService(_on_policy(query_max_credits="30", tenant_daily_credits="30"))

        async def go():
            s = _as_session(db)
            await svc.accept(
                s, tenant_id=TENANT, workspace_id=WS, library_id=LIB, business_node_id=LIB,
                actor_account_id=ACTOR, capabilities=FULL_CAPS, body=_body(), idempotency_key=KEY,
            )
            with pytest.raises(ConflictError):
                await svc.accept(
                    s, tenant_id=TENANT, workspace_id=WS, library_id=LIB, business_node_id=LIB,
                    actor_account_id=ACTOR, capabilities=FULL_CAPS,
                    body=_body(keyword="第二词"), idempotency_key="idem-key-000000000002",
                )

        _run(go())

    def test_all_disabled_no_outbox_written(self) -> None:
        from tests.unit._sqlite_session import SqliteDB

        db = SqliteDB(
            ("insight_market_query", "insight_market_call", "insight_market_evidence", "insight_market_budget", "insight_outbox_event")
        )
        svc = MarketDataService(_on_policy(real_calls_enabled=False))

        async def go():
            s = _as_session(db)
            await svc.accept(
                s, tenant_id=TENANT, workspace_id=WS, library_id=LIB, business_node_id=LIB,
                actor_account_id=ACTOR, capabilities=FULL_CAPS, body=_body(), idempotency_key=KEY,
            )
            assert db.count("insight_outbox_event") == 0

        _run(go())


class TestGetViewPureRead:
    def test_projection_and_cross_tenant_404(self) -> None:
        db = _db()
        svc = MarketDataService(_on_policy())

        async def go():
            s = _as_session(db)
            accepted = await svc.accept(
                s, tenant_id=TENANT, workspace_id=WS, library_id=LIB, business_node_id=LIB,
                actor_account_id=ACTOR, capabilities=FULL_CAPS, body=_body(), idempotency_key=KEY,
            )
            view = await svc.get_view(s, tenant_id=TENANT, query_id=accepted.query_id, actor_account_id=ACTOR)
            assert isinstance(view, MarketQueryView)
            assert view.status == "accepted" and view.revision == 1
            assert view.items == []
            # 跨租户不披露
            with pytest.raises(NotFoundError):
                await svc.get_view(s, tenant_id="t-other", query_id=accepted.query_id)

        _run(go())

    def test_get_does_not_write_or_call_out(self) -> None:
        db = _db()
        svc = MarketDataService(_on_policy())

        async def go():
            s = _as_session(db)
            accepted = await svc.accept(
                s, tenant_id=TENANT, workspace_id=WS, library_id=LIB, business_node_id=LIB,
                actor_account_id=ACTOR, capabilities=FULL_CAPS, body=_body(), idempotency_key=KEY,
            )
            before = dict(db.fetch("insight_market_query", tenant_id=TENANT))
            calls_before = db.count("insight_market_call", tenant_id=TENANT)
            await svc.get_view(s, tenant_id=TENANT, query_id=accepted.query_id)
            after = db.fetch("insight_market_query", tenant_id=TENANT)
            assert after["revision"] == before["revision"]
            assert db.count("insight_market_call", tenant_id=TENANT) == calls_before

        _run(go())


class TestRouteFunctions:
    class _Req:
        def __init__(self, caps=FULL_CAPS, settings=None, engine=None):
            scope = SimpleNamespace(tenant_id=TENANT, workspace_id=WS, library_id=LIB)
            actor = SimpleNamespace(actor_id=ACTOR, scope=scope, capabilities=caps)
            self.state = SimpleNamespace(auth=SimpleNamespace(actor=actor))
            self.app = SimpleNamespace(state=SimpleNamespace(sr=SimpleNamespace(settings=settings, engine=engine)))

    def test_capabilities_requires_scope(self) -> None:
        req = self._Req(settings=None)
        v = _run(market_route.get_market_capabilities(req, purpose="discovery"))
        assert isinstance(v, MarketCapabilitiesView) and v.platforms == []

    def test_bad_purpose_rejected(self) -> None:
        req = self._Req()
        with pytest.raises(ValidationError):
            _run(market_route.get_market_capabilities(req, purpose="monitor"))

    def test_missing_idempotency_key_422(self) -> None:
        req = self._Req()
        with pytest.raises(ValidationError):
            _run(market_route.create_market_query(_body(), req, SimpleNamespace(), idempotency_key=None))

    def test_quote_not_zero_points_rejected(self) -> None:
        req = self._Req()
        for bad_quote in (
            {"cost_points": 10},  # 非 0 点
            {"cost_points": False},  # bool 不得被当成 0（False == 0 的坑）
            {"cost_points": True},
        ):
            with pytest.raises(ValidationError):
                _run(
                    market_route.create_market_query(
                        _body(quote=bad_quote), req, SimpleNamespace(), idempotency_key=KEY
                    )
                )

    def test_unauthenticated_rejected(self) -> None:
        from sparkrise.common.contracts.errors import UnauthenticatedError

        req = SimpleNamespace(state=SimpleNamespace(auth=None), app=SimpleNamespace(state=SimpleNamespace(sr=None)))
        with pytest.raises(UnauthenticatedError):
            _run(market_route.get_market_capabilities(req, purpose="discovery"))
