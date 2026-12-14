"""55 F01 / T-CHAT-15: unavailable governance must not accept paid turns."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from starlette.requests import Request

from sparkrise.common.contracts.errors import NotFoundError, PolicyNotConfiguredError
from sparkrise.modules.conversation.api.routes import conversation


def _request() -> Request:
    request = Request({"type": "http", "headers": [(b"if-match", b"1")]})
    request.scope["app"] = SimpleNamespace(state=SimpleNamespace(sr=SimpleNamespace(engine=object())))
    request.state.auth = SimpleNamespace(actor=SimpleNamespace(
        actor_id="account-a",
        scope=SimpleNamespace(tenant_id="tenant-a", workspace_id="work-a", library_id="lib-a"),
        capabilities=("conversation_use",),
    ))
    return request


@pytest.mark.parametrize("quote", [{}, {"quote_id": "forged"}, {
    "quote_id": "expired", "cost_points": 0, "signature": "forged", "expires_at": "2000-01-01",
}])
async def test_turn_unavailable_governance_rejects_without_writes(monkeypatch, quote):
    monkeypatch.setattr(conversation, "ensure_private_root", AsyncMock())
    db = AsyncMock()
    db.execute.side_effect = AssertionError("unavailable admission reached business SQL")

    @asynccontextmanager
    async def scope(_):
        yield db

    monkeypatch.setattr("sparkrise.common.db.session_scope", scope)
    monkeypatch.setattr(conversation, "_load_conversation", AsyncMock(return_value={
        "status": "active", "revision": 1, "workspace_id": "work-a", "library_id": "lib-a",
        "business_node_id": "node-a", "privacy_epoch": 1,
    }))
    with pytest.raises(PolicyNotConfiguredError):
        await conversation.create_turn(
            "conv-a", conversation.TurnCreateRequest(content_text="audit synthetic question", quote=quote), _request(),
        )
    db.execute.assert_not_awaited()
    db.commit.assert_not_awaited()


async def test_turn_other_owner_is_not_disclosed_as_policy_status(monkeypatch):
    monkeypatch.setattr(conversation, "ensure_private_root", AsyncMock())
    @asynccontextmanager
    async def scope(_):
        yield AsyncMock()

    monkeypatch.setattr("sparkrise.common.db.session_scope", scope)
    monkeypatch.setattr(conversation, "_load_conversation", AsyncMock(side_effect=NotFoundError(message="missing")))
    with pytest.raises(NotFoundError):
        await conversation.create_turn(
            "other", conversation.TurnCreateRequest(content_text="audit", quote={"quote_id": "forged"}), _request(),
        )


async def test_worker_registered_raw_adapter_does_not_enable_paid_generation(monkeypatch):
    from sparkrise.common import external_ports
    from sparkrise.modules.conversation.application import tasks

    port = AsyncMock()
    old = external_ports.get_port(external_ports.CAP_CONVERSATION_TURN)
    external_ports.register_port(external_ports.CAP_CONVERSATION_TURN, port)
    repo = SimpleNamespace(get=AsyncMock(return_value={"status": "running"}), finish=AsyncMock())
    monkeypatch.setattr(tasks, "ConversationTurnRepository", lambda: repo)
    try:
        with pytest.raises(PolicyNotConfiguredError):
            await tasks.handle_turn(object(), SimpleNamespace(
                scope=SimpleNamespace(tenant_id="tenant-a"), payload={"turn_id": "turn-a"},
            ))
        port.assert_not_awaited()
        repo.finish.assert_not_awaited()
    finally:
        external_ports.unregister_port(external_ports.CAP_CONVERSATION_TURN)
        if old is not None:
            external_ports.register_port(external_ports.CAP_CONVERSATION_TURN, old)
