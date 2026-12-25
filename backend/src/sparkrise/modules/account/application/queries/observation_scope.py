"""Current account facts for read-only observation; no asset tables or sessions."""

from datetime import UTC, datetime

from sparkrise.common.contracts.envelopes import ActorContext, Realm
from sparkrise.common.contracts.errors import ForbiddenError, ReasonCode
from sparkrise.common.contracts.observations import NodeGrant, ScopeFacts
from sparkrise.common.db import read_snapshot
from sparkrise.modules.account.infrastructure.persistence.billing_repositories import MembershipScopeRepository
from sparkrise.modules.account.infrastructure.persistence.repositories import AccountRepository


class AccountObservationScope:
    def __init__(self, engine):
        self._engine = engine

    async def read(self, actor: ActorContext) -> ScopeFacts:
        tenant_id = actor.scope.tenant_id
        if actor.realm is not Realm.CUSTOMER or not tenant_id:
            raise ForbiddenError(message="不可访问此范围", reason=ReasonCode.AUTH_SCOPE_MISSING)
        repo = AccountRepository()
        async with read_snapshot(self._engine) as db:
            account = await repo.get_account(db, actor.actor_id)
            tenant = await repo.get_tenant(db, tenant_id)
            member = await repo.get_membership(db, tenant_id, actor.actor_id)
            if (account is None or not account.is_enabled or tenant is None or tenant.status.value != "active"
                    or member is None or member.status.value != "active"):
                raise ForbiddenError(message="不可访问此范围", reason=ReasonCode.AUTH_SCOPE_MISSING)
            caps = await repo.list_capabilities(db, tenant_id, (member.role_code,))
            grants = await MembershipScopeRepository().list_for_membership(
                db, tenant_id=tenant_id, membership_id=member.membership_id,
            )
        allowed = {row.capability for row in caps if row.allowed}
        denied = {row.capability for row in caps if not row.allowed}
        now = datetime.now(UTC)
        # D-2 续：库级 grant（`resource_type=library`, 含 `read`）应覆盖该库内的
        # 业务节点——与 authorization_port 的库级写权复核同口径：自助注册/开通
        # 只种了 library grant，没有逐节点 business_node grant。没有这条兜底，
        # observation_scope.node_ids 恒为空 → CH-01/CH-05/plan run 观测全部 404。
        library_ids = {
            str(g["resource_id"])
            for g in grants
            if g["resource_type"] == "library"
            and "read" in (g["actions"] or [])
            and (g["expires_at"] is None or g["expires_at"] > now)
        }
        nodes = tuple(
            NodeGrant(str(g["resource_id"]), bool(g["include_descendants"]))
            for g in grants
            if g["resource_type"] == "business_node"
            and "read" in (g["actions"] or [])
            and (g["expires_at"] is None or g["expires_at"] > now)
        )
        return ScopeFacts(frozenset(allowed - denied), nodes, library_ids=frozenset(library_ids))
