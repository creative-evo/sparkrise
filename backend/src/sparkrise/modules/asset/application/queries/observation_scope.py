"""Asset-owned current node query port, using its private repository."""

from sparkrise.common.contracts.envelopes import ActorContext
from sparkrise.common.contracts.observations import NodeGrant
from sparkrise.modules.asset.infrastructure.persistence.observation_scope_repository import ObservationScopeRepository


class AssetObservationScope:
    def __init__(self, engine):
        self._repo = ObservationScopeRepository(engine)

    async def resolve(self, actor: ActorContext, grants: tuple[NodeGrant, ...]) -> frozenset[str]:
        return await self._repo.resolve(actor, grants)
