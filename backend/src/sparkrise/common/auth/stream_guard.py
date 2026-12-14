"""Current session revalidation for long HTTP streams; no source/body cache."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime

from fastapi import Request

from sparkrise.common.contracts.envelopes import Realm
from sparkrise.common.contracts.errors import DependencyUnavailableError, ReasonCode, UnauthenticatedError

AUTH_CHECK_SECONDS = 2.0
AUTH_CHECK_TIMEOUT_SECONDS = 3.0


def request_auth(request: Request):
    auth = getattr(request.state, "auth", None)
    actor = getattr(auth, "actor", None)
    if actor is None or actor.realm != Realm.CUSTOMER or not actor.scope.tenant_id:
        raise UnauthenticatedError(message="请先登录并选择租户")
    return auth


def session_expiry(auth) -> datetime:
    try:
        expiry = datetime.fromisoformat(auth.session.absolute_expires_at)
        if expiry.tzinfo is None or expiry <= datetime.now(UTC):
            raise ValueError("expired")
        return expiry
    except (AttributeError, ValueError):
        raise UnauthenticatedError(message="会话已过期") from None


class StreamGuard:
    def __init__(self, request: Request, initial_scope):
        self.request = request
        self.auth = request_auth(request)
        if not self.auth.token:
            raise UnauthenticatedError(message="会话不可用")
        session_expiry(self.auth)
        self._actor = self.auth.actor
        self._scope = initial_scope
        self._checked_at = time.monotonic()

    async def current_scope(self):
        session_expiry(self.auth)
        now = time.monotonic()
        if now - self._checked_at < AUTH_CHECK_SECONDS and self._scope.is_current():
            return self._scope
        state = self.request.app.state.sr
        try:
            async with asyncio.timeout(AUTH_CHECK_TIMEOUT_SECONDS):
                auth = await state.stream_auth_loader(self.auth.token)
                actor = auth.actor
                if auth.error is not None or actor is None or actor.realm != self._actor.realm or actor.actor_id != self._actor.actor_id or actor.scope != self._actor.scope:
                    raise UnauthenticatedError(message="当前流身份已失效")
                scope = await state.ports.observation_scope.resolve(actor)
                session_expiry(auth)
        except TimeoutError:
            raise DependencyUnavailableError(message="流身份复核不可用", reason=ReasonCode.DEPENDENCY_TIMEOUT) from None
        self.auth, self._scope, self._checked_at = auth, scope, now
        return scope
