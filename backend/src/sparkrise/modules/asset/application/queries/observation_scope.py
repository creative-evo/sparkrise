"""Asset-owned current node query port, using its private repository."""

from sparkrise.common.contracts.envelopes import ActorContext
from sparkrise.common.contracts.observations import NodeGrant
from sparkrise.modules.asset.infrastructure.persistence.observation_scope_repository import ObservationScopeRepository


class AssetObservationScope:
    def __init__(self, engine):
        self._repo = ObservationScopeRepository(engine)

    async def resolve(self, actor: ActorContext, grants: tuple[NodeGrant, ...]) -> frozenset[str]:
        return await self._repo.resolve(actor, grants)

    async def resolve_library(self, actor: ActorContext) -> frozenset[str]:
        """整库节点集（库级 read grant 兜底，D-2 续）。"""
        return await self._repo.resolve_library(actor)
