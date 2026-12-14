"""HTTP read admission via fixed typed ports. No SQL or business/source cache."""

import asyncio

from fastapi import Request, Response

from sparkrise.common.auth.stream_guard import request_auth, session_expiry
from sparkrise.common.contracts.errors import DependencyUnavailableError, NotFoundError, ReasonCode


async def read_scope(request: Request):
    auth = request_auth(request)
    state = request.app.state.sr
    provider = getattr(getattr(state, "ports", None), "observation_scope", None)
    if provider is None:
        raise DependencyUnavailableError(message="当前范围查询不可用", reason=ReasonCode.DEPENDENCY_TIMEOUT)
    saved = getattr(request.state, "observation_scope", None)
    if (saved is not None and saved.account_id == auth.actor.actor_id and saved.tenant_id == auth.actor.scope.tenant_id
            and saved.workspace_id == auth.actor.scope.workspace_id and saved.library_id == auth.actor.scope.library_id and saved.is_current()):
        return saved
    scope = await provider.resolve(auth.actor)
    request.state.observation_scope = scope
    return scope


def observation_port(request: Request, owner: str):
    ports = getattr(request.app.state.sr, "ports", None)
    if ports is None:
        raise DependencyUnavailableError(message="任务查询不可用", reason=ReasonCode.DEPENDENCY_TIMEOUT)
    port = ports.observations.get(owner)
    if port is None:
        raise NotFoundError(message="run不存在")
    return port


async def read_observation(request: Request, owner: str, identifier: str, *, conversation_id=None, turn_id=None):
    try:
        async with asyncio.timeout(3):
            scope = await read_scope(request)
            observed = await observation_port(request, owner).read(scope, identifier)
    except TimeoutError:
        raise DependencyUnavailableError(message="任务查询超时", reason=ReasonCode.DEPENDENCY_TIMEOUT) from None
    if observed is None or not scope.is_current():
        raise NotFoundError(message="run不存在")
    binding = observed.private_binding
    view = observed.turn_view
    cid = binding.conversation_id if binding is not None else view.get("conversation_id") if view else None
    tid = binding.turn_id if binding is not None else view.get("turn_id") if view else None
    if (conversation_id is not None and cid != conversation_id) or (turn_id is not None and tid != turn_id):
        raise NotFoundError(message="轮次不存在")
    return observed, scope


def cursor_header(request: Request, response: Response, observed) -> None:
    response.headers["Cache-Control"] = "no-store"
    if observed.private_binding is not None:
        token = request.app.state.sr.private_event_cursors.issue(
            observed.private_binding, int(observed.snapshot.last_event_seq), session_expiry(request_auth(request)),
        )
        response.headers["X-SR-Event-Cursor"] = token


async def ensure_private_root(request: Request, conversation_id: str, *, allow_deleted: bool = False):
    try:
        async with asyncio.timeout(3):
            scope = await read_scope(request)
            private = getattr(request.app.state.sr.ports, "private_observations", None)
            if private is None:
                raise DependencyUnavailableError(message="会话查询不可用", reason=ReasonCode.DEPENDENCY_TIMEOUT)
            root = await private.root(scope, conversation_id, allow_deleted=allow_deleted)
    except TimeoutError:
        raise DependencyUnavailableError(message="会话查询超时", reason=ReasonCode.DEPENDENCY_TIMEOUT) from None
    if root is None:
        raise NotFoundError(message="会话不存在")
    return scope
