"""库级写授权补种：建库成功后给该租户所有 active 成员补 `["write"]` 库级 grant。

背景（47 §415 / DATA-023）：开通/邀请流程只种 ``account_role_capability``
（能做什么），从没种 ``account_membership_scope``（能在哪做）；BUG-06 节点级授权
上线后要求 scope grant，导致「未授权操作该业务节点」403。这里在默认库建成功后
补种，让注册用户「注册即用」，无需管理员额外授权。

能力 gate 仍在 ``assert_capability`` 先于 scope 检查：没有对应能力的角色即使
拿到 `["write"]` 库级 grant 也会被 deny，所以本补种不放大越权。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import text

from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
    MembershipScopeRepository,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

#: 库级写动作（与 authorization_port.WRITE_ACTION 一致，覆盖所有库级写能力判定）
WRITE_ACTION = "write"


async def seed_library_write_grants_for_library(
    session: AsyncSession, *, tenant_id: str, library_id: str
) -> int:
    """给租户内所有 active 成员补目标库的库级 `["write"]` grant（幂等）。

    返回补种成员数。``MembershipScopeRepository.grant`` 按
    ``uk (tenant, membership_id, resource_type, resource_id)`` upsert，
    重复调用不产生重复行。
    """
    rows = (
        await session.execute(
            text(
                "SELECT membership_id FROM account_membership "
                "WHERE tenant_id = :t AND status = 'active'"
            ),
            {"t": tenant_id},
        )
    ).mappings().all()

    repo = MembershipScopeRepository()
    count = 0
    for row in rows:
        await repo.grant(
            session,
            tenant_id=tenant_id,
            membership_id=str(row["membership_id"]),
            resource_type="library",
            resource_id=library_id,
            actions=[WRITE_ACTION],
            include_descendants=False,
        )
        count += 1
    return count
