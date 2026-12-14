"""Bounded checks of web's required local resources (55 D).

This probe checks DB/cache and local assembly, never model/provider availability.
In production it additionally requires an accepted, unexpired signed config
snapshot (see ``common/config/bootstrap.py``). It still does not attest
deployment, migrations or real secret-file permissions.
"""

from __future__ import annotations

import asyncio
from typing import Protocol

from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from sparkrise.common.config.settings import Environment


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

    def _config_usable(self) -> bool:
        """生产必须有未过期的已验签配置快照（§12.2：过期停新准入）。

        非生产没有闸门（``signed_config is None``），不受此项约束；
        生产分支由 ``lifespan`` 保证闸门存在，缺了就是**不 ready**，不是放过。
        """
        state = self._state
        settings = getattr(state, "settings", None)
        if settings is None or settings.environment is not Environment.PRODUCTION:
            return True
        gate = getattr(state, "signed_config", None)
        return bool(gate is not None and gate.is_usable())

    async def is_ready(self) -> bool:
        state = self._state
        if not state.ready or any(value is None for value in (
            state.engine, state.cache, state.sessions, state.limiter, state.repo, state.ports,
        )):
            return False
        if not self._config_usable():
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
