"""Compose account and asset read ports after each owner UoW has closed."""

import asyncio
import time

from sparkrise.common.contracts.envelopes import ActorContext
from sparkrise.common.contracts.errors import DependencyUnavailableError, ReasonCode
from sparkrise.common.contracts.observations import NodeGrant, NodeScopePort, ReadScope, ScopeFactsPort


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
                # D-2 续：库级 read grant 覆盖该库全部节点（自助注册只种库级 grant）。
                # 仅当当前会话的 library_id 在该集合里才补齐；否则维持原逐节点授权。
                # NodeGrant 的 node_id 语义是「节点」，不能拿 library_id 顶替，
                # 这里直接向 asset 端口要「整库节点集」（祖先节点不参与，全部返回）。
                current_lib = actor.scope.library_id
                if current_lib and current_lib in facts.library_ids:
                    nodes = nodes | await self._asset.resolve_library(actor)
        except TimeoutError:
            raise DependencyUnavailableError(message="授权查询超时", reason=ReasonCode.DEPENDENCY_TIMEOUT) from None
        return ReadScope(str(actor.scope.tenant_id), actor.actor_id, actor.scope.workspace_id,
                         actor.scope.library_id, nodes, facts.capabilities, started + 5)
