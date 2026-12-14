"""异步 202 的 ``status_url`` / ``events_url`` 契约与端点测试（`03` §11）。

`03` §11 原文：「异步接受202并返回
`{owner_service,run_id,status_url,events_url}`」。

这里守四件事，错了都不会报错、只会静默失效：

1. 12 个异步接口的响应模型**都**带这四个字段（少一个前端就要拼路径）
2. ``status_url`` 真的 GET 得到（不是编出来的地址）
3. ``events_url`` 是 ``text/event-stream`` 且带 ``X-Accel-Buffering: no``
   （缺这行 Nginx 会把 SSE 缓冲成一次性返回，等于没实现）
4. 越权/不存在统一 404；``Last-Event-ID`` 非法 400
"""

from __future__ import annotations

import ast
import inspect
import io
import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from sparkrise.common.contracts.run_refs import (
    TERMINAL_STATUSES,
    RunRefs,
    RunSnapshot,
    is_terminal,
    run_links,
    run_refs,
)

BACKEND = Path(__file__).resolve().parents[2]
SRC = BACKEND / "src" / "sparkrise"

#: `03` §11 规定的四个键。**一个都不能少**。
RUN_REF_KEYS = {"owner_service", "run_id", "status_url", "events_url"}

#: 12 个异步受理接口（`03` §2 / §2.1）。
ASYNC_PATHS = (
    "/api/v1/plan/plans/{plan_id}/generation-requests",
    "/api/v1/plan/plans/{plan_id}/export-requests",
    "/api/v1/plan/content-items/{content_id}/reversion-requests",
    "/api/v1/production/generation-tasks",
    "/api/v1/production/edit-versions/{edit_id}/confirmation-requests",
    "/api/v1/production/edit-versions/{edit_id}/shot-regeneration-requests",
    "/api/v1/production/edit-versions/{edit_id}/audio-generation-requests",
    "/api/v1/viral/viral-items/{viral_id}/rewrite-requests",
    "/api/v1/viral/viral-versions/{version_id}/production-handoffs",
    "/api/v1/conversation/conversations/{conversation_id}/turns",
    "/api/v1/account/recharge-orders/{order_id}/refund-requests",
    "/api/v1/conversation/conversations/{conversation_id}",
)

#: 有异步返回的响应模型源文件（用于静态核对「每个 return 都带字段」）。
MODEL_FILES = (
    "modules/plan/api/routes/plans.py",
    "modules/plan/api/routes/contents.py",
    "modules/production/api/routes/tasks.py",
    "modules/production/api/routes/edits.py",
    "modules/viral/api/routes/viral.py",
    "modules/account/api/routes/billing.py",
    "modules/conversation/api/routes/conversation.py",
)

ASYNC_MODEL_NAMES = (
    "RunAccepted",
    "ReversionAccepted",
    "GenerationTaskAccepted",
    "RewriteAcceptedResponse",
    "HandoffAcceptedResponse",
    "TurnAcceptedResponse",
    "RefundResponse",
    "DeleteConversationResponse",
)


# ---------------------------------------------------------------------------
# 契约层
# ---------------------------------------------------------------------------


class TestRunRefsContract:
    def test_run_refs_has_four_keys(self) -> None:
        refs = run_refs("plan", "run_abc")
        assert set(refs) == RUN_REF_KEYS
        assert refs["status_url"] == "/api/v1/plan/runs/run_abc"
        assert refs["events_url"] == "/api/v1/plan/runs/run_abc/events"
        assert refs["owner_service"] == "plan"
        assert refs["run_id"] == "run_abc"

    def test_run_links_omits_run_id(self) -> None:
        """已有 ``run_id`` 的模型只能拿 3 个键——否则 ``**`` 会重复键报错。"""
        links = run_links("production", "run_abc")
        assert set(links) == RUN_REF_KEYS - {"run_id"}

    def test_model_forbids_extra(self) -> None:
        with pytest.raises(Exception):  # noqa: B017 - pydantic ValidationError
            RunRefs(
                owner_service="plan",
                run_id="r1",
                status_url="/s",
                events_url="/e",
                unexpected=1,
            )

    def test_snapshot_forbids_extra_and_bounds_progress(self) -> None:
        with pytest.raises(Exception):  # noqa: B017
            RunSnapshot(
                owner_service="plan", run_id="r1", status="queued",
                terminal=False, unexpected=1,
            )
        with pytest.raises(Exception):  # noqa: B017
            RunSnapshot(
                owner_service="plan", run_id="r1", status="queued",
                terminal=False, progress=101,
            )

    def test_is_terminal_matches_declared_set(self) -> None:
        for s in TERMINAL_STATUSES:
            assert is_terminal(s)
        for s in ("queued", "running", "refunding", "adapting"):
            assert not is_terminal(s)


# ---------------------------------------------------------------------------
# 12 个接口的响应模型都带四字段
# ---------------------------------------------------------------------------


class TestAllAsyncResponsesCarryRunRefs:
    def test_all_twelve_routes_are_202_and_declare_fields(self) -> None:
        from sparkrise.app.routers import build_router

        routes = build_router().routes
        for path in ASYNC_PATHS:
            # 同一路径可能还有 GET（CH-02 的读接口），只挑写方法那条
            candidates = [
                r
                for r in routes
                if getattr(r, "path", "") == path
                and getattr(r, "methods", set()) & {"POST", "DELETE"}
            ]
            assert candidates, f"路由未挂载：{path}"
            route = candidates[0]
            assert route.status_code == 202, path
            model = route.response_model
            assert model is not None, f"{path} 缺 response_model"
            missing = RUN_REF_KEYS - set(model.model_fields)
            assert not missing, f"{path} 的 {model.__name__} 缺 {sorted(missing)}"
            assert model.model_config.get("extra") == "forbid", path

    def test_snapshot_model_used_by_status_endpoint(self) -> None:
        from sparkrise.app.run_observation import router

        status_routes = [r for r in router.routes if r.path.endswith("runs/{run_id}")]
        assert status_routes, "缺 run 快照端点"
        assert status_routes[0].response_model is RunSnapshot


class TestEveryReturnSiteFillsTheFields:
    """**静态核对**：每个 ``return <异步响应>(...)`` 都展开 ``run_refs``。

    只测模型字段会漏掉「字段有、但某些分支忘了填」——那会在运行时
    抛 ValidationError 变成 500，前端拿到的是故障而不是受理回执。
    """

    @pytest.mark.parametrize("rel", MODEL_FILES)
    def test_every_async_return_fills_refs(self, rel: str) -> None:
        src = (SRC / rel).read_text(encoding="utf-8")
        tree = ast.parse(src)
        missing: list[int] = []
        total = 0
        for node in ast.walk(tree):
            if not isinstance(node, ast.Return) or node.value is None:
                continue
            call = node.value
            if not isinstance(call, ast.Call):
                continue
            fn = call.func
            name = getattr(fn, "id", None) or getattr(fn, "attr", None)
            if name not in ASYNC_MODEL_NAMES:
                continue
            total += 1
            snippet = ast.unparse(call)
            if "run_refs(" not in snippet and "run_links(" not in snippet:
                missing.append(call.lineno)
        assert total > 0, f"{rel} 没有异步响应构造点？"
        assert not missing, f"{rel} 第 {missing} 行的 return 未展开 run_refs/run_links"


# ---------------------------------------------------------------------------
# 端点：真的 GET 得到
# ---------------------------------------------------------------------------


def _build_app(snapshot):
    from datetime import timedelta
    import time
    from unittest.mock import AsyncMock
    from sparkrise.common.contracts.envelopes import ActorContext, Realm, Scope
    from sparkrise.common.contracts.observations import ObservedRun, ReadScope, ResourceScope
    from sparkrise.common.transport.sse import MemorySseQuota
    from sparkrise.app.run_observation import router
    from sparkrise.app.middleware.error_handler import register_error_handlers
    now=datetime.now(UTC)
    actor=ActorContext(realm=Realm.CUSTOMER,actor_id="a",scope=Scope(tenant_id="t",workspace_id="w",library_id="l"),authenticated_at=now)
    auth=SimpleNamespace(actor=actor,token="test-session",session=SimpleNamespace(absolute_expires_at=(now+timedelta(hours=1)).isoformat()),error=None)
    proof=ReadScope("t","a","w","l",frozenset({"n"}),frozenset(),time.monotonic()+60)
    record=None if snapshot is None else ObservedRun(ResourceScope("t","w","l","n"),RunSnapshot.model_validate(snapshot))
    app=FastAPI()
    app.state.sr=SimpleNamespace(ports=SimpleNamespace(observations={"plan":SimpleNamespace(read=AsyncMock(return_value=record))},observation_scope=SimpleNamespace(resolve=AsyncMock(return_value=proof))),sse_quota=MemorySseQuota(),stream_auth_loader=AsyncMock(return_value=auth))
    @app.middleware("http")
    async def attach(request,call_next):
        request.state.auth=auth
        return await call_next(request)
    register_error_handlers(app)
    app.include_router(router)
    return app


def _client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test")


@pytest.mark.parametrize("path",["/api/v1/plan/runs/r","/api/v1/plan/runs/r/events"])
async def test_unknown_or_unavailable_owner_returns_404(path):
    async with _client(_build_app(None)) as client:
        response=await client.get(path)
    assert response.status_code==404


async def test_status_and_terminal_stream_use_safe_port_snapshot():
    app=_build_app(dict(owner_service="plan",run_id="r",status="succeeded",terminal=True,last_event_seq="0",revision=1))
    async with _client(app) as client:
        response=await client.get("/api/v1/plan/runs/r")
        assert response.status_code==200 and response.json()["last_event_seq"]=="0"
        assert response.headers["cache-control"]=="no-store"
        stream=await client.get("/api/v1/plan/runs/r/events")
    assert stream.status_code==200
    assert stream.headers["x-accel-buffering"]=="no" and stream.headers["cache-control"]=="no-store"
    assert "event: run.snapshot" in stream.text and "id:" not in stream.text
    assert app.state.sr.sse_quota.active_count==0


@pytest.mark.parametrize("cursor",["bad","-1","18446744073709551616"])
async def test_bad_ordinary_cursor_rejected_before_stream(cursor):
    app=_build_app(dict(owner_service="plan",run_id="r",status="succeeded",terminal=True))
    async with _client(app) as client:
        response=await client.get("/api/v1/plan/runs/r/events",headers={"Last-Event-ID":cursor})
    assert response.status_code==400 and app.state.sr.sse_quota.active_count==0


def test_uint64_snapshot_keeps_decimal_precision():
    snapshot=RunSnapshot(owner_service="plan",run_id="r",status="running",terminal=False,last_event_seq=2**64-1)
    assert snapshot.model_dump()["last_event_seq"]=="18446744073709551615"


def test_snapshot_has_no_cursor_and_domain_frame_keeps_opaque_id():
    from sparkrise.common.transport.observation_stream import frame
    assert "id:" not in frame("run.snapshot",{"status":"running"})
    assert frame("message.final",{"seq":"1"},"pe1.k.body.mac").startswith("id: pe1.k.body.mac")
