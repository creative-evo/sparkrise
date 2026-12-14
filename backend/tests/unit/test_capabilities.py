"""``common/auth`` 权限矩阵测试。

依据 `03` §17-26 的 4×8 矩阵，逐格断言。
这是**权限系统的回归基线**——矩阵改动必须同步改这里，不能只改代码。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from sparkrise.common.auth.capabilities import (
    DEFAULT_ROLE_CAPABILITIES,
    Capability,
    Role,
    capabilities_for_roles,
    has_capability,
    matrix_snapshot,
    require_capability,
    require_realm,
    require_tenant_scope,
)
from sparkrise.common.contracts.envelopes import ActorContext, Realm, Scope
from sparkrise.common.contracts.errors import ForbiddenError, UnauthenticatedError


def _actor(
    roles: tuple[str, ...] = (),
    *,
    realm: Realm = Realm.CUSTOMER,
    tenant_id: str | None = "t1",
    use_db_caps: bool = False,
) -> ActorContext:
    caps = tuple(c.value for c in capabilities_for_roles(roles))
    return ActorContext(
        realm=realm,
        actor_id="acc_1",
        scope=Scope(tenant_id=tenant_id),
        roles=roles,
        capabilities=caps,
        authenticated_at=datetime.now(UTC),
    )


class TestMatrix:
    """`03` §17 原表逐格核对。"""

    def test_eight_capabilities(self) -> None:
        assert len(list(Capability)) == 8

    def test_four_roles(self) -> None:
        assert len(list(Role)) == 4

    @pytest.mark.parametrize(
        ("role", "expected_count"),
        [
            (Role.ADMIN, 8),
            (Role.PLANNER, 7),
            (Role.EDITOR, 3),
            (Role.VIEWER, 1),
        ],
    )
    def test_capability_counts(self, role: Role, expected_count: int) -> None:
        assert len(DEFAULT_ROLE_CAPABILITIES[role]) == expected_count

    def test_viewer_only_has_data_view(self) -> None:
        assert DEFAULT_ROLE_CAPABILITIES[Role.VIEWER] == frozenset(
            {Capability.DATA_VIEW_EXPORT}
        )

    def test_editor_cannot_publish(self) -> None:
        assert Capability.PUBLISH not in DEFAULT_ROLE_CAPABILITIES[Role.EDITOR]

    def test_editor_cannot_manage_brand(self) -> None:
        assert Capability.BRAND_PROFILE not in DEFAULT_ROLE_CAPABILITIES[Role.EDITOR]

    def test_planner_can_publish_but_not_account(self) -> None:
        planner = DEFAULT_ROLE_CAPABILITIES[Role.PLANNER]
        assert Capability.PUBLISH in planner
        assert Capability.ACCOUNT_MANAGE not in planner

    def test_only_admin_manages_account(self) -> None:
        for role in (Role.PLANNER, Role.EDITOR, Role.VIEWER):
            assert Capability.ACCOUNT_MANAGE not in DEFAULT_ROLE_CAPABILITIES[role]

    def test_snapshot_is_stable(self) -> None:
        snap = matrix_snapshot()
        assert snap["admin"] == sorted(snap["admin"])  # 顺序稳定
        assert len(snap["admin"]) == 8


class TestRoleExpansion:
    def test_unknown_role_ignored(self) -> None:
        """未知角色不报错，但也不产生任何能力（不会因此放行）。"""
        assert capabilities_for_roles(("ghost_role",)) == frozenset()

    def test_multiple_roles_union(self) -> None:
        assert capabilities_for_roles(("editor", "viewer")) == frozenset(
            {Capability.ASSET_MANAGE, Capability.CONTENT_EDIT,
             Capability.CONVERSATION_USE, Capability.DATA_VIEW_EXPORT}
        )


class TestRequireCapability:
    def test_editor_can_edit(self) -> None:
        require_capability(_actor(("editor",)), Capability.CONTENT_EDIT)

    def test_editor_cannot_publish(self) -> None:
        with pytest.raises(ForbiddenError) as ei:
            require_capability(_actor(("editor",)), Capability.PUBLISH)
        assert ei.value.http_status == 403

    def test_viewer_cannot_edit(self) -> None:
        with pytest.raises(ForbiddenError):
            require_capability(_actor(("viewer",)), Capability.CONTENT_EDIT)

    def test_none_actor_is_401_not_403(self) -> None:
        """未登录必须是 401，不能是 403 —— 前端要能区分去登录。"""
        with pytest.raises(UnauthenticatedError) as ei:
            require_capability(None, Capability.CONTENT_EDIT)
        assert ei.value.http_status == 401

    def test_db_capabilities_win_over_role(self) -> None:
        """只读 ``capabilities``，不看 ``roles``。

        模拟：DB 里撤销了 editor 的 publish，即使 roles 仍是 editor 也必须拒。
        """
        actor = ActorContext(
            realm=Realm.CUSTOMER,
            actor_id="acc_1",
            scope=Scope(tenant_id="t1"),
            roles=("editor",),
            capabilities=(),  # DB 里被清空
            authenticated_at=datetime.now(UTC),
        )
        with pytest.raises(ForbiddenError):
            require_capability(actor, Capability.CONTENT_EDIT)

    def test_has_capability_reads_capabilities_only(self) -> None:
        actor = _actor(("viewer",))
        assert has_capability(actor, Capability.DATA_VIEW_EXPORT)
        assert not has_capability(actor, Capability.CONTENT_EDIT)


class TestRequireRealm:
    """`21` §3：两 realm 双重拒跨域。"""

    def test_same_realm_ok(self) -> None:
        require_realm(_actor(realm=Realm.CONSOLE), Realm.CONSOLE)

    def test_cross_realm_rejected(self) -> None:
        with pytest.raises(ForbiddenError, match="跨 realm"):
            require_realm(_actor(realm=Realm.CUSTOMER), Realm.CONSOLE)


class TestRequireTenantScope:
    def test_bound_tenant_returns_id(self) -> None:
        assert require_tenant_scope(_actor(tenant_id="t1")) == "t1"

    def test_missing_tenant_rejected(self) -> None:
        with pytest.raises(ForbiddenError):
            require_tenant_scope(_actor(tenant_id=None))

    def test_none_actor_is_401(self) -> None:
        with pytest.raises(UnauthenticatedError):
            require_tenant_scope(None)
