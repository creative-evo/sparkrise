"""Resolve read grants against current asset closure, without account SQL."""

from sqlalchemy import text

from sparkrise.common.contracts.envelopes import ActorContext
from sparkrise.common.contracts.errors import DependencyUnavailableError, ReasonCode
from sparkrise.common.contracts.observations import NodeGrant
from sparkrise.common.db import read_snapshot


class ObservationScopeRepository:
    def __init__(self, engine):
        self._engine = engine

    async def resolve(self, actor: ActorContext, grants: tuple[NodeGrant, ...]) -> frozenset[str]:
        if not actor.scope.workspace_id or not actor.scope.library_id or not grants:
            return frozenset()
        if len(grants) > 1000:
            raise DependencyUnavailableError(message="授权范围超过查询上限", reason=ReasonCode.DEPENDENCY_TIMEOUT)
        exact = {grant.node_id for grant in grants}
        subtree = {grant.node_id for grant in grants if grant.include_descendants}
        params = {"t": actor.scope.tenant_id, "w": actor.scope.workspace_id, "lib": actor.scope.library_id}
        predicates = []
        for prefix, ids in (("exact", sorted(exact)), ("sub", sorted(subtree))):
            if not ids:
                continue
            keys = []
            for i, node in enumerate(ids):
                name = f"{prefix}{i}"
                keys.append(":" + name)
                params[name] = node
            column = "n.node_id" if prefix == "exact" else "g.node_id"
            predicates.append(f"{column} IN ({','.join(keys)})")
        sql = """
            SELECT DISTINCT n.node_id
              FROM asset_business_node n
              JOIN asset_business_node_closure c ON c.tenant_id=n.tenant_id
               AND c.library_id=n.library_id AND c.descendant_node_id=n.node_id
              JOIN asset_business_node g ON g.tenant_id=c.tenant_id
               AND g.library_id=c.library_id AND g.node_id=c.ancestor_node_id
              JOIN asset_library l ON l.tenant_id=n.tenant_id AND l.library_id=n.library_id
             WHERE n.tenant_id=:t AND n.workspace_id=:w AND n.library_id=:lib
               AND n.deleted_at IS NULL AND g.deleted_at IS NULL
               AND l.workspace_id=:w AND l.status='enabled' AND l.deleted_at IS NULL AND (""" + " OR ".join(predicates) + ") LIMIT 1001"
        async with read_snapshot(self._engine) as db:
            rows = (await db.execute(text(sql), params)).scalars().all()
        if len(rows) > 1000:
            raise DependencyUnavailableError(message="授权范围超过查询上限", reason=ReasonCode.DEPENDENCY_TIMEOUT)
        return frozenset(str(node) for node in rows)

    async def resolve_library(self, actor: ActorContext) -> frozenset[str]:
        """当前会话库内全部未删除节点（库级 read grant 兜底，D-2 续）。

        与 ``resolve`` 同口径：租户/工作区/库启用且未删除、节点未删除。
        上限 1000 保守拒绝，不截断静默丢节点。
        """
        if not actor.scope.workspace_id or not actor.scope.library_id:
            return frozenset()
        params = {"t": actor.scope.tenant_id, "w": actor.scope.workspace_id, "lib": actor.scope.library_id}
        sql = """
            SELECT n.node_id
              FROM asset_business_node n
              JOIN asset_library l ON l.tenant_id=n.tenant_id AND l.library_id=n.library_id
             WHERE n.tenant_id=:t AND n.workspace_id=:w AND n.library_id=:lib
               AND n.deleted_at IS NULL
               AND l.workspace_id=:w AND l.status='enabled' AND l.deleted_at IS NULL
             LIMIT 1001
        """
        async with read_snapshot(self._engine) as db:
            rows = (await db.execute(text(sql), params)).scalars().all()
        if len(rows) > 1000:
            raise DependencyUnavailableError(message="授权范围超过查询上限", reason=ReasonCode.DEPENDENCY_TIMEOUT)
        return frozenset(str(node) for node in rows)
