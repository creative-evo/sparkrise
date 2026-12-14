"""Bounded checks of web's required local resources (55 D).

This probe checks DB/cache and local assembly, never model/provider availability.
It does not attest deployment, migrations or the signed configuration bootstrap.
"""

from __future__ import annotations

import asyncio
from typing import Protocol

from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine


# A readiness request uses at most the existing three-second read budget (36 §3).
READINESS_TIMEOUT_SECONDS = 3.0


class ReadinessState(Protocol):
    ready: bool
    engine: AsyncEngine | None
    cache: Redis | None

    @property
    def sessions(self) -> object | None: ...

    @property
    def limiter(self) -> object | None: ...

    @property
    def repo(self) -> object | None: ...

    @property
    def ports(self) -> object | None: ...


class ReadinessProbe:
    """Use existing pools, one in-flight check, no cached success or extra engine."""

    def __init__(self, state: ReadinessState) -> None:
        self._state = state
        self._lock = asyncio.Lock()

    async def is_ready(self) -> bool:
        state = self._state
        if not state.ready or any(value is None for value in (
            state.engine, state.cache, state.sessions, state.limiter, state.repo, state.ports,
        )):
            return False
        try:
            # Include the lock wait in the deadline: concurrent probes cannot
            # consume the four-connection web pool or build an unbounded queue.
            async with asyncio.timeout(READINESS_TIMEOUT_SECONDS), self._lock:
                if not state.ready:
                    return False
                assert state.engine is not None and state.cache is not None
                async with state.engine.connect() as connection:
                    await connection.execute(text("SELECT 1"))
                if not await state.cache.ping():
                    return False
                return state.ready
        except Exception:
            # Probe failures are only an unavailable signal. No DSN, exception
            # repr or server detail is returned/logged; cancellation propagates.
            return False
