"""Single-web SSE quotas and bounded transport. Not an authorization cache."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Protocol

from starlette.responses import StreamingResponse

from sparkrise.common.contracts.errors import DependencyUnavailableError, RateLimitedError, ReasonCode

ACCOUNT_STREAM_LIMIT = 4
WEB_STREAM_LIMIT = 128
HEARTBEAT_SECONDS = 15
SEND_TIMEOUT_SECONDS = 45


class SseQuotaPort(Protocol):
    def acquire(self, realm: str, account_id: str) -> SseLease: ...


@dataclass
class SseLease:
    _quota: MemorySseQuota
    key: tuple[str, str]
    created: float
    started: bool = False
    released: bool = False

    def start(self) -> None:
        if not self.started and self._quota._now() - self.created >= SEND_TIMEOUT_SECONDS:
            self.release()
        if self.released:
            raise DependencyUnavailableError(message="流连接额度已过期", reason=ReasonCode.DEPENDENCY_TIMEOUT)
        self.started = True

    def release(self) -> None:
        if not self.released:
            self.released = True
            self._quota._release(self)


class MemorySseQuota:
    """Atomic on the single ASGI loop; pending reservations expire before 200.

    Active connections are counted until their response actually closes. Never
    reap a live socket merely to make room for another connection.
    """

    def __init__(self, *, now=time.monotonic):
        self._now = now
        self._leases: dict[int, SseLease] = {}
        self._counts: dict[tuple[str, str], int] = {}

    def acquire(self, realm: str, account_id: str) -> SseLease:
        if realm not in {"customer", "console"} or not account_id:
            raise DependencyUnavailableError(message="流身份不可用", reason=ReasonCode.AUTH_SCOPE_MISSING)
        now = self._now()
        for lease in tuple(self._leases.values()):
            if not lease.started and now - lease.created >= SEND_TIMEOUT_SECONDS:
                lease.release()
        key = realm, account_id
        if len(self._leases) >= WEB_STREAM_LIMIT or self._counts.get(key, 0) >= ACCOUNT_STREAM_LIMIT:
            raise RateLimitedError(message="实时连接已达上限，请关闭其他页面后重试")
        lease = SseLease(self, key, now)
        self._leases[id(lease)] = lease
        self._counts[key] = self._counts.get(key, 0) + 1
        return lease

    def _release(self, lease: SseLease) -> None:
        self._leases.pop(id(lease), None)
        count = self._counts.get(lease.key, 0)
        if count <= 1:
            self._counts.pop(lease.key, None)
        else:
            self._counts[lease.key] = count - 1

    @property
    def active_count(self) -> int:
        return len(self._leases)


class QuotaStreamingResponse(StreamingResponse):
    def __init__(self, content, lease: SseLease, **kwargs):
        super().__init__(content, **kwargs)
        self._lease = lease

    async def __call__(self, scope, receive, send) -> None:
        try:
            self._lease.start()

            async def bounded_send(message):
                try:
                    async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
                        await send(message)
                except TimeoutError:
                    raise OSError("SSE write deadline exceeded") from None

            await super().__call__(scope, receive, bounded_send)
        finally:
            self._lease.release()
            close = getattr(self.body_iterator, "aclose", None)
            if close is not None:
                await close()
