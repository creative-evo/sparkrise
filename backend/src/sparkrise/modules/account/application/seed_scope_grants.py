"""库级授权补种：建库/邀请领取后给成员补库级 `["read", "write"]` grant。

背景（47 §415 / DATA-023）：开通/邀请流程只种 ``account_role_capability``
（能做什么），从没种 ``account_membership_scope``（能在哪做）；BUG-06 节点级授权
上线后要求 scope grant，导致「未授权操作该业务节点」403。这里在建库成功后与
邀请领取时补种，让注册/受邀用户「注册即用」，无需管理员额外授权。

能力 gate 仍在 ``assert_capability`` 先于 scope 检查：没有对应能力的角色即使
拿到库级 grant 也会被 deny，所以本补种不放大越权。

## 为什么是「合并式」而不是直接 ``grant()``

``MembershipScopeRepository.grant()`` 是**覆盖写**（actions 替换为传入值、
``include_descendants`` 重置、``expires_at`` 清 NULL）。补种绝不能把管理员
既有的更宽授权收窄或把有期限的临时授权变成永久，所以这里：

- 无行 → 批量 INSERT（``insert_many``）；
- 有行且已含全部目标动作 → 跳过（幂等，不写）；
- 有行且缺动作、未过期 → 只合并 actions（``add_actions``），
  **不动** ``include_descendants`` / ``expires_at``；
- 有行但已过期 → 跳过并记 warning（不把有意过期的授权静默复活）。

另外：``observation_scope`` 的库级可见性只认 ``"read"``，所以补种必须同时带
``read`` 与 ``write``。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import text

from sparkrise.modules.account.application.ports.authorization import WRITE_ACTION
from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
    MembershipScopeRepository,
)
from sparkrise.common.observability.logging import get_logger, log_extra

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("account.scope_grants")

#: 库级只读动作名（observation_scope 的 library_ids 只认它）
READ_ACTION = "read"

#: 库级补种的默认动作集合（read 供可见性兜底，write 供写能力判定）
LIBRARY_SEED_ACTIONS: tuple[str, ...] = (READ_ACTION, WRITE_ACTION)


@dataclass(frozen=True)
class SeedResult:
    """一次补种的结果计数。"""

    inserted: int = 0
    updated: int = 0
    skipped: int = 0
    expired: int = 0

    @property
    def touched(self) -> int:
        return self.inserted + self.updated

    @property
    def members(self) -> int:
        return self.inserted + self.updated + self.skipped + self.expired


async def _merge_members(
    session: AsyncSession,
    *,
    tenant_id: str,
    library_id: str,
    membership_ids: list[str],
    actions: tuple[str, ...],
) -> SeedResult:
    """给给定成员集合合并式补种目标库的库级授权（实现见模块 docstring）。"""
    repo = MembershipScopeRepository()
    existing_rows = await repo.list_by_resource(
        session, tenant_id=tenant_id, resource_type="library", resource_id=library_id
    )
    existing = {str(r["membership_id"]): r for r in existing_rows}
    now = datetime.now(UTC)
    want = set(actions)

    to_insert: list[dict] = []
    inserted = updated = skipped = expired = 0

    for mid in membership_ids:
        row = existing.get(mid)
        if row is None:
            to_insert.append(
                {
                    "tenant_id": tenant_id,
                    "membership_id": mid,
                    "resource_type": "library",
                    "resource_id": library_id,
                    "actions": list(actions),
                }
            )
            inserted += 1
            continue
        exp = row.get("expires_at")
        if exp is not None and exp <= now:
            # 已过期：不复活，保留审计痕迹
            log.warning(
                "库级授权补种跳过已过期授权",
                extra=log_extra(
                    event_name="account.scope_grants.expired_skipped",
                    operation_id=mid,
                ),
            )
            expired += 1
            continue
        current = {str(a) for a in (row.get("actions") or [])}
        if want <= current:
            skipped += 1
            continue
        merged = sorted(current | want)
        await repo.add_actions(
            session,
            tenant_id=tenant_id,
            grant_id=str(row["grant_id"]),
            merged_actions=merged,
            expected_revision=int(row["revision"]),
        )
        updated += 1

    if to_insert:
        await repo.insert_many(session, to_insert)
    return SeedResult(
        inserted=inserted, updated=updated, skipped=skipped, expired=expired
    )


async def seed_library_write_grants_for_library(
    session: AsyncSession,
    *,
    tenant_id: str,
    library_id: str,
    actions: tuple[str, ...] = LIBRARY_SEED_ACTIONS,
) -> SeedResult:
    """给租户内所有 active 成员补目标库的库级授权（合并式幂等）。"""
    rows = (
        await session.execute(
            text(
                "SELECT membership_id FROM account_membership "
                "WHERE tenant_id = :t AND status = 'active'"
            ),
            {"t": tenant_id},
        )
    ).mappings().all()
    membership_ids = [str(r["membership_id"]) for r in rows]
    return await _merge_members(
        session,
        tenant_id=tenant_id,
        library_id=library_id,
        membership_ids=membership_ids,
        actions=actions,
    )


async def ensure_library_grants_for_membership(
    session: AsyncSession,
    *,
    tenant_id: str,
    membership_id: str,
    library_ids: list[str],
    actions: tuple[str, ...] = LIBRARY_SEED_ACTIONS,
) -> SeedResult:
    """给单个成员补多个库的库级授权（邀请领取用）。"""
    total = SeedResult()
    for library_id in library_ids:
        r = await _merge_members(
            session,
            tenant_id=tenant_id,
            library_id=library_id,
            membership_ids=[membership_id],
            actions=actions,
        )
        total = SeedResult(
            inserted=total.inserted + r.inserted,
            updated=total.updated + r.updated,
            skipped=total.skipped + r.skipped,
            expired=total.expired + r.expired,
        )
    return total
