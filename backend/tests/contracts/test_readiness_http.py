"""55 F04: HTTP readiness must represent required dependencies, not startup."""

from types import SimpleNamespace

import httpx
from fastapi import FastAPI

from sparkrise.app.routers import build_router
from sparkrise.common.contracts.errors import DependencyUnavailableError


async def test_ready_flag_without_a_dependency_probe_is_not_ready():
    router = build_router()
    endpoint = next(r.endpoint for r in router.routes if r.path == "/readyz")
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(sr=SimpleNamespace(
        ready=True, engine=None, cache=None, startup_errors=["db_engine: failure"], readiness=None,
    ))))
    import pytest

    with pytest.raises(DependencyUnavailableError):
        await endpoint(request)


async def test_liveness_does_not_query_database():
    router = build_router()
    app = FastAPI()
    app.state.sr = SimpleNamespace(ready=False, engine=None)
    app.add_api_route("/healthz", next(r.endpoint for r in router.routes if r.path == "/healthz"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://audit") as client:
        response = await client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
