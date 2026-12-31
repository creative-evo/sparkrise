"""``AuthorizationPort`` 的 account 侧实现（**只读**）。

## 为什么自开 ``session_scope(engine)``

`AGENTS.md` 禁止跨模块共享 Session。调用方（plan 的 suggestion_apply 适配器）
在**自己的写事务之外**调用这里：不持 plan 行锁等 account 查询
（`31` §6「当前授权先于幂等回执」；`31` §16.1 不持锁等外部模块）。

## 解析口径（与 ``app/middleware/auth.py`` 同源，以仓库实际查询为准）

1. ``account_account``：账号不存在或非 ``enabled`` → ``ACCOUNT_DISABLED``
   （中间件 ``auth.py``「账号不可用」同口径；在途命令不能靠旧会话继续写）
2. ``account_tenant``：租户不存在或非 ``active`` → ``TENANT_INACTIVE``
   （``observation_scope.py`` 同口径：租户停用即拒绝）
3. ``account_membership``：成员不存在或 ``status != 'active'`` → ``MEMBERSHIP_MISSING``
4. ``account_role_capability``：按成员 ``role_code`` 展开能力，**显式拒绝优先**
   （``allowed - denied``，与中间件同一行逻辑），缺能力 → ``CAPABILITY_MISSING``
5. ``account_workspace``：给了 ``workspace_id`` 就必须是本租户的 ``active`` 工作空间，
   否则 ``SCOPE_MISSING``（跨租户/停用/不存在对外不区分）
6. ``account_membership_scope``：给了 ``library_id`` 就必须有该成员对该库的
   未过期库级授权，且动作含写（``write`` 或能力码本身），否则 ``SCOPE_MISSING``

第 5/6 步是**缺省拒绝**：不把角色能力当成全机构万能权限（`26` DBT-009 注）。
``library_id is None`` 时只校验账号/租户/成员/能力与（若有）工作空间。

**库级授权从哪来**：

- 建库成功后 ``tenant_provisioning.provision_library``（``engine`` 必填）会对
  **当时所有 active 成员**补种库级 ``["read", "write"]`` grant
  （``seed_scope_grants.py``，合并式幂等，不覆盖既有授权；失败只记 notes 不回滚）。
  自助注册路径成员先建、再建库，因此注册即用。
- 邀请领取（``invitations.claim_invitation``）在同一个事务里给新成员补种该租户
  现有未软删库的库级 ``["read", "write"]`` grant，并落邀请里显式声明的 grants
  （显式 ``business_node`` grant 与库级 grant 并存，不互斥）。
- ``tenant.create`` / CLI 开通在补种时点只有 pending 邀请、没有 active 成员，
  首管理员领取邀请时由上面的邀请领取补种覆盖。

## 只读

本适配器只经 account 既有仓储执行 SELECT，不写任何表、不 commit。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sparkrise.common.db import session_scope
from sparkrise.modules.account.application.ports.authorization import (
    REASON_ACCOUNT_DISABLED,
    REASON_CAPABILITY_MISSING,
    REASON_MEMBERSHIP_MISSING,
    REASON_OK,
    REASON_SCOPE_MISSING,
    REASON_TENANT_INACTIVE,
    WRITE_ACTION,
    AuthorizationDecision,
)
from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
    MembershipScopeRepository,
    WorkspaceRepository,
)
from sparkrise.modules.account.infrastructure.persistence.repositories import (
    AccountRepository,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

_ACTIVE = "active"


def _deny(reason: str) -> AuthorizationDecision:
    return AuthorizationDecision(allowed=False, reason=reason)


def _library_grant_allows(
    grants: list[dict[str, Any]],
    *,
    library_id: str,
    capability: str,
    now: datetime,
) -> bool:
    """该成员是否持有目标库的**有效写授权**。

    只认 ``resource_type == "library"`` 且 ``resource_id == library_id`` 的精确行：
    别的库 / 别的资源类型（``workspace`` / ``business_node``）不隐含库写权。
    过期授权视为无效但不删行（``MembershipScopeRepository.check`` 同口径，保留审计痕迹）。
    """
    for g in grants:
        if str(g.get("resource_type")) != "library":
            continue
        if str(g.get("resource_id")) != library_id:
            continue
        expires_at = g.get("expires_at")
        if expires_at is not None and expires_at <= now:
            continue
        actions = {str(a) for a in (g.get("actions") or [])}
        if WRITE_ACTION in actions or capability in actions:
            return True
    return False


async def _node_grant_allows(
    grants: list[dict[str, Any]],
    *,
    tenant_id: str,
    library_id: str,
    business_node_id: str,
    capability: str,
    now: datetime,
    node_subtree: Any,
) -> bool:
    """该成员是否持有目标节点的有效写授权（库级兜底 + 节点级精确/子树）。

    库级 grant 覆盖库内所有节点；节点级 grant 认
    ``resource_type == "business_node"`` 且：
    - ``resource_id == business_node_id`` 的精确行；
    - ``include_descendants`` 为真且 ``business_node_id`` 在授权节点子树内（经
      ``node_subtree`` 端口用 asset 闭包表判断）。
    过期授权视为无效但不删行（同 ``_library_grant_allows`` 口径）。
    """
    if _library_grant_allows(
        grants, library_id=library_id, capability=capability, now=now
    ):
        return True
    for g in grants:
        if str(g.get("resource_type")) != "business_node":
            continue
        resource_id = str(g.get("resource_id"))
        if resource_id == business_node_id:
            pass  # 精确节点
        elif g.get("include_descendants") and node_subtree is not None:
            in_subtree = await node_subtree.is_in_subtree(
                tenant_id=tenant_id,
                library_id=library_id,
                node_id=business_node_id,
                ancestor_node_id=resource_id,
            )
            if not in_subtree:
                continue
        else:
            continue
        expires_at = g.get("expires_at")
        if expires_at is not None and expires_at <= now:
            continue
        actions = {str(a) for a in (g.get("actions") or [])}
        if WRITE_ACTION in actions or capability in actions:
            return True
    return False


class AccountAuthorizationAdapter:
    """用 account 自己的仓储实现 ``AuthorizationPort``。**只读、自开 UoW**。"""

    def __init__(self, engine: AsyncEngine, node_subtree: Any = None) -> None:
        self._engine = engine
        self._node_subtree = node_subtree

    async def assert_capability(
        self,
        *,
        tenant_id: str,
        account_id: str,
        workspace_id: str | None,
        library_id: str | None,
        capability: str,
        business_node_id: str | None = None,
    ) -> AuthorizationDecision:
        if not tenant_id or not tenant_id.strip():
            return _deny(REASON_TENANT_INACTIVE)
        if not account_id or not account_id.strip():
            return _deny(REASON_ACCOUNT_DISABLED)
        if not capability or not capability.strip():
            return _deny(REASON_CAPABILITY_MISSING)

        accounts = AccountRepository()
        async with session_scope(self._engine) as db:
            # 先复核账号与租户的**启用态**：停用账号/停用租户的在途命令不能靠旧会话继续写
            account = await accounts.get_account(db, account_id)
            if account is None or not account.is_enabled:
                return _deny(REASON_ACCOUNT_DISABLED)

            tenant = await accounts.get_tenant(db, tenant_id)
            if tenant is None or tenant.status.value != _ACTIVE:
                return _deny(REASON_TENANT_INACTIVE)

            member = await accounts.get_membership(db, tenant_id, account_id)
            if member is None or member.status.value != _ACTIVE:
                return _deny(REASON_MEMBERSHIP_MISSING)

            caps = await accounts.list_capabilities(db, tenant_id, (member.role_code,))
            allowed = {c.capability for c in caps if c.allowed}
            denied = {c.capability for c in caps if not c.allowed}
            if capability not in (allowed - denied):
                return _deny(REASON_CAPABILITY_MISSING)

            if workspace_id is not None:
                ws = await WorkspaceRepository().get(
                    db, tenant_id=tenant_id, workspace_id=workspace_id
                )
                if ws is None or str(ws.get("status")) != _ACTIVE:
                    return _deny(REASON_SCOPE_MISSING)

            if library_id is not None:
                grants = await MembershipScopeRepository().list_for_membership(
                    db,
                    tenant_id=tenant_id,
                    membership_id=member.membership_id,
                )
                if business_node_id is not None:
                    allowed = await _node_grant_allows(
                        grants,
                        tenant_id=tenant_id,
                        library_id=library_id,
                        business_node_id=business_node_id,
                        capability=capability,
                        now=datetime.now(UTC),
                        node_subtree=self._node_subtree,
                    )
                else:
                    allowed = _library_grant_allows(
                        grants,
                        library_id=library_id,
                        capability=capability,
                        now=datetime.now(UTC),
                    )
                if not allowed:
                    return _deny(REASON_SCOPE_MISSING)

        return AuthorizationDecision(allowed=True, reason=REASON_OK)


__all__ = ["AccountAuthorizationAdapter", "WRITE_ACTION"]
