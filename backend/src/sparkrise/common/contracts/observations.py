"""Read-only module observation contracts; no database or cross-module session."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from sparkrise.common.auth.private_events import CursorBinding
from sparkrise.common.contracts.envelopes import ActorContext
from sparkrise.common.contracts.run_refs import RunSnapshot


class ReplayUnavailable(Exception):
    """Committed source cannot be safely replayed; client must reload snapshot."""


@dataclass(frozen=True)
class NodeGrant:
    node_id: str
    include_descendants: bool


@dataclass(frozen=True)
class ScopeFacts:
    capabilities: frozenset[str]
    node_grants: tuple[NodeGrant, ...]
    #: 库级 grant（resource_type=library 且 actions 含 read）——覆盖该库全部节点
    library_ids: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ResourceScope:
    tenant_id: str
    workspace_id: str | None
    library_id: str | None
    business_node_id: str | None
    private_account_id: str | None = None


@dataclass(frozen=True)
class ReadScope:
    """Produced by trusted current account+asset ports, never client JSON."""

    tenant_id: str
    account_id: str
    workspace_id: str | None
    library_id: str | None
    node_ids: frozenset[str]
    capabilities: frozenset[str]
    expires_at: float

    def is_current(self) -> bool:
        return time.monotonic() < self.expires_at

    def allows(self, resource: ResourceScope) -> bool:
        return (
            self.is_current() and self.tenant_id == resource.tenant_id
            and self.workspace_id == resource.workspace_id and self.library_id == resource.library_id
            and resource.business_node_id in self.node_ids
            and (resource.private_account_id is None or resource.private_account_id == self.account_id)
        )


@dataclass(frozen=True)
class ObservedRun:
    scope: ResourceScope
    snapshot: RunSnapshot
    events: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    private_binding: CursorBinding | None = None
    first_event_seq: int = 1
    turn_view: dict[str, Any] | None = None


class ObservationPort(Protocol):
    async def read(self, scope: ReadScope, run_id: str, after_seq: int | None = None) -> ObservedRun | None: ...


class ScopeFactsPort(Protocol):
    async def read(self, actor: ActorContext) -> ScopeFacts: ...


class NodeScopePort(Protocol):
    async def resolve(self, actor: ActorContext, grants: tuple[NodeGrant, ...]) -> frozenset[str]: ...
    async def resolve_library(self, actor: ActorContext) -> frozenset[str]: ...
