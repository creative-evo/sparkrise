"""Compose account and asset read ports after each owner UoW has closed."""

import asyncio
import time

from sparkrise.common.contracts.envelopes import ActorContext
from sparkrise.common.contracts.errors import DependencyUnavailableError, ReasonCode
from sparkrise.common.contracts.observations import NodeScopePort, ReadScope, ScopeFactsPort


class ObservationScopeProvider:
    def __init__(self, account: ScopeFactsPort, asset: NodeScopePort):
        self._account = account
        self._asset = asset

    async def resolve(self, actor: ActorContext) -> ReadScope:
        started = time.monotonic()
        try:
            async with asyncio.timeout(3):
                facts = await self._account.read(actor)
                nodes = await self._asset.resolve(actor, facts.node_grants)
        except TimeoutError:
            raise DependencyUnavailableError(message="授权查询超时", reason=ReasonCode.DEPENDENCY_TIMEOUT) from None
        return ReadScope(str(actor.scope.tenant_id), actor.actor_id, actor.scope.workspace_id,
                         actor.scope.library_id, nodes, facts.capabilities, started + 5)
