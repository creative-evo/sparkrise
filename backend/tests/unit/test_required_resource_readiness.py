"""55 D: deterministic dependency faults; no network or SQL server."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sparkrise.app import readiness


class Engine:
    def __init__(self):
        self.connection = SimpleNamespace(execute=AsyncMock())
        self.active = 0
        self.peak = 0

    @asynccontextmanager
    async def connect(self):
        self.active += 1
        self.peak = max(self.active, self.peak)
        try:
            yield self.connection
        finally:
            self.active -= 1


def state():
    return SimpleNamespace(
        ready=True, engine=Engine(), cache=SimpleNamespace(ping=AsyncMock(return_value=True)),
        sessions=object(), limiter=object(), repo=object(), ports=object(),
        startup_errors=["providers: optional capability unavailable"],
    )


async def test_required_resources_are_actually_probed_and_optional_providers_do_not_block():
    s = state()
    assert await readiness.ReadinessProbe(s).is_ready()
    s.engine.connection.execute.assert_awaited_once()
    assert str(s.engine.connection.execute.await_args.args[0]) == "SELECT 1"
    s.cache.ping.assert_awaited_once()
    assert s.engine.active == 0


@pytest.mark.parametrize("field", ["engine", "cache", "sessions", "limiter", "repo", "ports"])
async def test_missing_required_assembly_refuses_readiness(field):
    s = state()
    setattr(s, field, None)
    assert not await readiness.ReadinessProbe(s).is_ready()


async def test_database_failure_can_recover_without_restart(caplog):
    s = state()
    s.engine.connection.execute.side_effect = [RuntimeError("AUDIT_SECRET_MUST_NOT_LOG"), None]
    probe = readiness.ReadinessProbe(s)
    assert not await probe.is_ready()
    assert await probe.is_ready()
    assert s.engine.active == 0
    assert "AUDIT_SECRET_MUST_NOT_LOG" not in caplog.text


async def test_cache_failure_and_negative_ping_cannot_reuse_previous_success():
    s = state()
    s.cache.ping.side_effect = [True, OSError("unavailable"), False, True]
    probe = readiness.ReadinessProbe(s)
    assert await probe.is_ready()
    assert not await probe.is_ready()
    assert not await probe.is_ready()
    assert await probe.is_ready()


async def test_probe_timeout_releases_connection(monkeypatch):
    s = state()
    gate = asyncio.Event()
    async def blocked(*_):
        await gate.wait()

    s.engine.connection.execute.side_effect = blocked
    monkeypatch.setattr(readiness, "READINESS_TIMEOUT_SECONDS", 0.01)
    assert not await readiness.ReadinessProbe(s).is_ready()
    assert s.engine.active == 0


async def test_concurrent_probes_share_one_existing_pool_slot():
    s = state()
    entered, release, second_started = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def blocked(*_):
        entered.set()
        await release.wait()

    s.engine.connection.execute.side_effect = blocked
    probe = readiness.ReadinessProbe(s)
    first = asyncio.create_task(probe.is_ready())
    await entered.wait()

    async def second():
        second_started.set()
        return await probe.is_ready()

    other = asyncio.create_task(second())
    await second_started.wait()
    assert s.engine.peak == 1
    release.set()
    assert await asyncio.gather(first, other) == [True, True]
    assert s.engine.peak == 1 and s.engine.active == 0


async def test_shutdown_and_cancellation_do_not_report_success():
    s = state()
    entered, gate = asyncio.Event(), asyncio.Event()

    async def blocked(*_):
        entered.set()
        await gate.wait()

    s.engine.connection.execute.side_effect = blocked
    probe = readiness.ReadinessProbe(s)
    task = asyncio.create_task(probe.is_ready())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert s.engine.active == 0
    s.ready = False
    assert not await probe.is_ready()
