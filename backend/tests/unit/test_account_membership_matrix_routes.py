"""`AC-07` / `AC-09` / `AC-10` / `AC-16` 的路由级测试（真 SQL + sqlite 替身）。

## 为什么这些路由需要单独测

它们四个是 `03` §2 里的**契约接口**，此前**一个都没注册**：
`GET/POST /workspaces`、`GET/PATCH /memberships`、
`GET/PUT /role-capabilities`、`GET/POST /membership-invitations`。
契约测试只查「路径在不在」，查不出「注册了但逻辑反了」。

所以这里直接调**路由函数本身**（FastAPI 的装饰器返回原函数），
用 ``tests/unit/_sqlite_session.py`` 的替身接管 ``session_scope``：
请求体走真实 Pydantic 校验，SQL 走真实仓储语句，断言的是
「表里的行」与「抛出的错误」。

## 三条被反复验证的契约

1. **范围只来自认证上下文**——`tenant_id` 不能从 query/body 来；
2. **能力校验走 ``require``**——不按角色名分支；
3. **原 token 只出现一次**（`AC-16`）。
"""

from __future__ import annotations

import inspect
import re
from datetime import UTC, datetime
from types import SimpleNamespace
import pytest

from sparkrise.common.contracts.errors import (
    ConflictError,
    ForbiddenError,
    ValidationError,
)
from sparkrise.modules.account.api.routes import (
    invitations as invitations_routes,
)
from sparkrise.modules.account.api.routes import memberships as membership_routes
from sparkrise.modules.account.api.routes import role_capabilities as matrix_routes
from sparkrise.modules.account.api.routes import workspaces as workspace_routes
from sparkrise.modules.account.application.tenant_provisioning import (
    TenantProvisioner,
    TenantProvisionRequest,
    tenant_id_for,
)

from ._sqlite_session import SqliteDB

TENANT = tenant_id_for("测试租户")
WORKSPACE = "wsp_test_root"

TABLES = (
    "account_tenant",
    "account_account",
    "account_membership",
    "account_membership_scope",
    "account_role_capability",
    "account_workspace",
    "account_points_account",
    "account_customer_invitation",
)

ALL_CAPS = frozenset(
    {
        "brand_profile",
        "asset_manage",
        "plan_manage",
        "content_edit",
        "publish",
        "data_view_export",
        "account_manage",
        "conversation_use",
    }
)


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


@pytest.fixture()
def db() -> SqliteDB:
    d = SqliteDB(TABLES)
    try:
        yield d
    finally:
        d.close()


@pytest.fixture()
def patched(monkeypatch, db: SqliteDB):
    """让路由里的 ``session_scope(engine)`` 走 sqlite 替身。"""
    import sparkrise.common.db as db_mod

    monkeypatch.setattr(
        db_mod, "session_scope", lambda _engine: db.session_factory()()
    )
    return db


def request_with(caps: frozenset[str] | set[str] = ALL_CAPS, **headers: str):
    """构造最小 Request（只含路由真正用到的属性）。"""
    actor = SimpleNamespace(
        actor_id="acc_1",
        scope=SimpleNamespace(tenant_id=TENANT, workspace_id=WORKSPACE, library_id=None),
        capabilities=tuple(sorted(caps)),
    )
    state = SimpleNamespace(auth=SimpleNamespace(actor=actor, session=None))
    sr = SimpleNamespace(
        engine=object(),  # 已被 monkeypatch 的 session_scope 忽略
        settings=SimpleNamespace(public_base_url="https://app.example.com"),
    )
    app = SimpleNamespace(state=SimpleNamespace(sr=sr))
    return SimpleNamespace(
        state=state,
        app=app,
        headers={k.replace("_", "-"): v for k, v in headers.items()},
    )


async def _seed_tenant(db: SqliteDB) -> None:
    """把租户 + 32 行矩阵 + 一个账号/成员建好（开通事务本身已在别处测）。"""
    async with db.session_factory()() as s:
        await TenantProvisioner().provision_account(
            s,
            TenantProvisionRequest(
                tenant_name="测试租户",
                workspace_name="主工作空间",
                admin_login_name=None,
            ),
        )
        await s.commit()
    db.seed(
        "account_account",
        account_id="acc_1",
        account_name="owner@example.com",
        password_hash="$argon2id$fake",
        status="enabled",
        display_name="Owner",
        credential_version=1,
        revision=1,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    db.seed(
        "account_membership",
        membership_id="mem_1",
        tenant_id=TENANT,
        account_id="acc_1",
        role_code="admin",
        status="active",
        permission_version=1,
        revision=1,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )


# ---------------------------------------------------------------------------
# AC-07 workspaces
# ---------------------------------------------------------------------------


class TestWorkspaces:
    async def test_post_creates_workspace(self, patched: SqliteDB) -> None:
        await _seed_tenant(patched)
        body = workspace_routes.WorkspaceCreateRequest(
            name="品牌运营空间", description="华北团队"
        )
        view = await workspace_routes.create_workspace(
            body, request_with()
        )
        assert view.name == "品牌运营空间"
        assert view.status == "active"
        assert patched.count("account_workspace", name="品牌运营空间") == 1
        # **只建工作空间行**：`03` §2「workspace不是UI项目library」，
        # 建库是 asset 的 `AS-04` 职责，不在 account 的写路径上。
        assert view.workspace_id.startswith("wsp_")

    async def test_post_is_idempotent_by_name(self, patched: SqliteDB) -> None:
        await _seed_tenant(patched)
        body = workspace_routes.WorkspaceCreateRequest(name="同名空间")
        first = await workspace_routes.create_workspace(body, request_with())
        second = await workspace_routes.create_workspace(body, request_with())
        assert first.workspace_id == second.workspace_id
        assert patched.count("account_workspace", name="同名空间") == 1

    async def test_post_requires_account_manage(self, patched: SqliteDB) -> None:
        with pytest.raises(ForbiddenError):
            await workspace_routes.create_workspace(
                workspace_routes.WorkspaceCreateRequest(name="x"),
                request_with(caps={"data_view_export"}),
            )

    async def test_get_lists_with_cursor_shape(self, patched: SqliteDB) -> None:
        await _seed_tenant(patched)
        await workspace_routes.create_workspace(
            workspace_routes.WorkspaceCreateRequest(name="空间A"), request_with()
        )
        page = await workspace_routes.list_workspaces(request_with(), status=None, limit=50, cursor=None)
        assert page.next_cursor is None
        names = {w.name for w in page.items}
        assert "空间A" in names
        # 开通建的那个默认空间也在
        assert "主工作空间" in names

    async def test_get_allowed_for_viewer(self, patched: SqliteDB) -> None:
        """`AC-07` 只要求**写**有管理能力：读是每个成员都要用的选择器。"""
        await _seed_tenant(patched)
        page = await workspace_routes.list_workspaces(
            request_with(caps={"data_view_export"}), status=None, limit=50, cursor=None
        )
        assert page.items  # 不抛 403


# ---------------------------------------------------------------------------
# AC-09 memberships
# ---------------------------------------------------------------------------


class TestMemberships:
    async def test_get_lists_member_with_grants(self, patched: SqliteDB) -> None:
        await _seed_tenant(patched)
        patched.seed(
            "account_membership_scope",
            grant_id="grant_1",
            tenant_id=TENANT,
            membership_id="mem_1",
            resource_type="library",
            resource_id="lib_1",
            actions='["read", "write"]',
            include_descendants=0,
            revision=1,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
        page = await membership_routes.list_memberships(request_with(), limit=50, cursor=None)
        assert len(page.items) == 1
        item = page.items[0]
        assert item.membership_id == "mem_1"
        assert item.account_name == "owner@example.com"
        assert item.grants and item.grants[0].resource_id == "lib_1"
        assert item.grants[0].actions == ["read", "write"]

    async def test_get_requires_account_manage(self, patched: SqliteDB) -> None:
        with pytest.raises(ForbiddenError):
            await membership_routes.list_memberships(
                request_with(caps={"content_edit"}), limit=50, cursor=None
            )

    async def test_patch_rejects_removing_last_admin(
        self, patched: SqliteDB
    ) -> None:
        """**保护最后有效管理员**（`AC-09` 原文）。"""
        await _seed_tenant(patched)
        body = membership_routes.MembershipPatchRequest(
            membership_id="mem_1", role_code="viewer", expected_revision=1
        )
        with pytest.raises(ConflictError) as ei:
            await membership_routes.patch_membership(body, request_with())
        assert "最后" in str(ei.value.message)
        # 没有被改
        row = patched.fetch("account_membership", membership_id="mem_1")
        assert row is not None and row["role_code"] == "admin"

    async def test_patch_allows_demotion_when_another_admin(
        self, patched: SqliteDB
    ) -> None:
        await _seed_tenant(patched)
        patched.seed(
            "account_account",
            account_id="acc_2",
            account_name="second@example.com",
            password_hash="$argon2id$fake",
            status="enabled",
            credential_version=1,
            revision=1,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
        patched.seed(
            "account_membership",
            membership_id="mem_2",
            tenant_id=TENANT,
            account_id="acc_2",
            role_code="admin",
            status="active",
            permission_version=1,
            revision=1,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
        view = await membership_routes.patch_membership(
            membership_routes.MembershipPatchRequest(
                membership_id="mem_2", role_code="viewer", expected_revision=1
            ),
            request_with(),
        )
        assert view.role_code == "viewer"
        row = patched.fetch("account_membership", membership_id="mem_2")
        assert row is not None
        # 改角色 → 旧会话必须重建（中间件比对这个版本号）
        assert int(row["permission_version"]) == 2

    async def test_patch_rejects_stale_revision(self, patched: SqliteDB) -> None:
        await _seed_tenant(patched)
        with pytest.raises(ConflictError):
            await membership_routes.patch_membership(
                membership_routes.MembershipPatchRequest(
                    membership_id="mem_1", role_code="admin", expected_revision=99
                ),
                request_with(),
            )

    async def test_patch_requires_some_field(self, patched: SqliteDB) -> None:
        await _seed_tenant(patched)
        with pytest.raises(ValidationError):
            await membership_routes.patch_membership(
                membership_routes.MembershipPatchRequest(
                    membership_id="mem_1", expected_revision=1
                ),
                request_with(),
            )

    async def test_patch_rejects_unknown_role(self, patched: SqliteDB) -> None:
        await _seed_tenant(patched)
        with pytest.raises(ValidationError):
            await membership_routes.patch_membership(
                membership_routes.MembershipPatchRequest(
                    membership_id="mem_1",
                    role_code="platform_admin",  # 平台角色不能当客户角色
                    expected_revision=1,
                ),
                request_with(),
            )

    def test_cannot_reset_password(self) -> None:
        """`AC-09`「不重设全局口令」：请求体里根本没有口令字段。"""
        fields = set(membership_routes.MembershipPatchRequest.model_fields)
        for forbidden in ("password", "password_hash", "new_password"):
            assert forbidden not in fields


# ---------------------------------------------------------------------------
# AC-10 role-capabilities
# ---------------------------------------------------------------------------


class TestRoleMatrix:
    async def test_get_returns_32_entries(self, patched: SqliteDB) -> None:
        await _seed_tenant(patched)
        matrix = await matrix_routes.get_role_matrix(request_with())
        assert matrix.revision == 1
        assert len(matrix.entries) == 32
        assert {(e.role, e.capability) for e in matrix.entries} == {
            (r, c)
            for r in ("admin", "planner", "editor", "viewer")
            for c in ALL_CAPS
        }

    async def test_put_changes_matrix_and_bumps_revision(
        self, patched: SqliteDB
    ) -> None:
        await _seed_tenant(patched)
        body = matrix_routes.MatrixUpdateRequest(
            entries=[{"role": "editor", "capability": "publish", "allowed": True}]
        )
        updated = await matrix_routes.put_role_matrix(
            body, request_with(if_match="1")
        )
        assert updated.revision == 2
        entry = next(
            e
            for e in updated.entries
            if e.role == "editor" and e.capability == "publish"
        )
        assert entry.allowed is True

    async def test_put_bumps_membership_permission_version(
        self, patched: SqliteDB
    ) -> None:
        """**收权必须立刻生效**：不改成员版本，旧会话里的能力还是旧的。"""
        await _seed_tenant(patched)
        body = matrix_routes.MatrixUpdateRequest(
            entries=[{"role": "admin", "capability": "publish", "allowed": False}]
        )
        await matrix_routes.put_role_matrix(body, request_with(if_match="1"))
        row = patched.fetch("account_membership", membership_id="mem_1")
        assert row is not None
        assert int(row["permission_version"]) == 2

    async def test_put_requires_revision(self, patched: SqliteDB) -> None:
        await _seed_tenant(patched)
        with pytest.raises(ValidationError) as ei:
            await matrix_routes.put_role_matrix(
                matrix_routes.MatrixUpdateRequest(
                    entries=[
                        {"role": "viewer", "capability": "publish", "allowed": True}
                    ]
                ),
                request_with(),
            )
        assert ei.value.http_status == 428

    async def test_put_rejects_stale_revision(self, patched: SqliteDB) -> None:
        await _seed_tenant(patched)
        with pytest.raises(ConflictError):
            await matrix_routes.put_role_matrix(
                matrix_routes.MatrixUpdateRequest(
                    entries=[
                        {"role": "viewer", "capability": "publish", "allowed": True}
                    ]
                ),
                request_with(if_match="7"),
            )

    async def test_put_rejects_unknown_capability(self, patched: SqliteDB) -> None:
        await _seed_tenant(patched)
        with pytest.raises(ValidationError):
            await matrix_routes.put_role_matrix(
                matrix_routes.MatrixUpdateRequest(
                    entries=[
                        {"role": "admin", "capability": "root_all", "allowed": True}
                    ]
                ),
                request_with(if_match="1"),
            )

    async def test_put_rejects_duplicate_entries(self, patched: SqliteDB) -> None:
        await _seed_tenant(patched)
        with pytest.raises(ValidationError):
            await matrix_routes.put_role_matrix(
                matrix_routes.MatrixUpdateRequest(
                    entries=[
                        {"role": "admin", "capability": "publish", "allowed": True},
                        {"role": "admin", "capability": "publish", "allowed": False},
                    ]
                ),
                request_with(if_match="1"),
            )

    async def test_put_requires_account_manage(self, patched: SqliteDB) -> None:
        with pytest.raises(ForbiddenError):
            await matrix_routes.put_role_matrix(
                matrix_routes.MatrixUpdateRequest(
                    entries=[{"role": "viewer", "capability": "publish", "allowed": True}]
                ),
                request_with(caps={"data_view_export"}, if_match="1"),
            )

    async def test_uninitialised_matrix_is_404(self, patched: SqliteDB) -> None:
        """矩阵没种过 → 404（不是「版本冲突」：租户没开通完）。"""
        from sparkrise.common.contracts.errors import NotFoundError

        # 只建租户行，不种矩阵
        patched.seed(
            "account_tenant",
            tenant_id=TENANT,
            name="测试租户",
            status="active",
            settings_version=1,
            revision=1,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
        with pytest.raises(NotFoundError):
            await matrix_routes.put_role_matrix(
                matrix_routes.MatrixUpdateRequest(
                    entries=[{"role": "viewer", "capability": "publish", "allowed": True}]
                ),
                request_with(if_match="0"),
            )


# ---------------------------------------------------------------------------
# AC-16 membership-invitations
# ---------------------------------------------------------------------------


class TestInvitations:
    async def test_post_returns_claim_url_once(self, patched: SqliteDB) -> None:
        await _seed_tenant(patched)
        body = invitations_routes.InvitationIssueRequest(
            invitee_login_name="newbie@example.com",
            role_code="editor",
            scope_grants={
                "grants": [
                    {"resource_type": "library", "resource_id": "lib_1", "actions": ["read"]}
                ]
            },
        )
        issued = await invitations_routes.issue_membership_invitation(
            body, request_with()
        )
        assert issued.token_issued is True
        assert issued.claim_url is not None
        # token 在 fragment（不进 HTTP 请求行 / 访问日志）
        assert issued.claim_url.startswith("https://app.example.com/invite#token=")
        assert issued.status == "pending"
        assert issued.revision == 1
        assert patched.count("account_customer_invitation") == 1

    async def test_post_twice_does_not_return_token_again(
        self, patched: SqliteDB
    ) -> None:
        """`AC-16`：一次返回邀请链接，后续查询无原 token。"""
        await _seed_tenant(patched)
        body = invitations_routes.InvitationIssueRequest(
            invitee_login_name="newbie@example.com", role_code="editor"
        )
        first = await invitations_routes.issue_membership_invitation(
            body, request_with()
        )
        second = await invitations_routes.issue_membership_invitation(
            body, request_with()
        )
        assert first.invitation_id == second.invitation_id
        assert first.token_issued is True
        assert second.token_issued is False
        assert second.claim_url is None
        assert patched.count("account_customer_invitation") == 1

    async def test_get_has_no_token_fields(self, patched: SqliteDB) -> None:
        await _seed_tenant(patched)
        await invitations_routes.issue_membership_invitation(
            invitations_routes.InvitationIssueRequest(
                invitee_login_name="newbie@example.com", role_code="viewer"
            ),
            request_with(),
        )
        page = await invitations_routes.list_membership_invitations(request_with(), limit=50, cursor=None)
        assert len(page.items) == 1
        dumped = page.items[0].model_dump()
        assert "token" not in dumped
        assert "token_hash" not in dumped

    async def test_issue_requires_account_manage(self, patched: SqliteDB) -> None:
        with pytest.raises(ForbiddenError):
            await invitations_routes.issue_membership_invitation(
                invitations_routes.InvitationIssueRequest(
                    invitee_login_name="x@example.com", role_code="viewer"
                ),
                request_with(caps={"content_edit"}),
            )

    async def test_issue_rejects_unknown_role(self, patched: SqliteDB) -> None:
        await _seed_tenant(patched)
        with pytest.raises(ValidationError):
            await invitations_routes.issue_membership_invitation(
                invitations_routes.InvitationIssueRequest(
                    invitee_login_name="x@example.com", role_code="owner"
                ),
                request_with(),
            )

    async def test_issue_rejects_unusable_grants(self, patched: SqliteDB) -> None:
        """形状不对的 grant 不能「先签发、领取时静默丢掉」。"""
        await _seed_tenant(patched)
        with pytest.raises(ValidationError):
            await invitations_routes.issue_membership_invitation(
                invitations_routes.InvitationIssueRequest(
                    invitee_login_name="x@example.com",
                    role_code="viewer",
                    scope_grants={"grants": [{"resource_type": "library"}]},
                ),
                request_with(),
            )


# ---------------------------------------------------------------------------
# 静态护栏：禁硬编码角色 / 契约路径
# ---------------------------------------------------------------------------


class TestGuards:
    def test_no_hardcoded_role_branch_in_new_routes(self) -> None:
        for mod in (membership_routes, matrix_routes, workspace_routes):
            src = inspect.getsource(mod)
            assert not re.search(r'if\s+\w*role\w*\s*==\s*[\'"]admin', src), mod.__name__

    def test_contract_paths_registered(self) -> None:
        from sparkrise.app.routers import build_router

        mounted = {(tuple(sorted(r.methods)), getattr(r, "path", "")) for r in build_router().routes}
        for expected in (
            (("GET",), "/api/v1/account/workspaces"),
            (("POST",), "/api/v1/account/workspaces"),
            (("GET",), "/api/v1/account/memberships"),
            (("PATCH",), "/api/v1/account/memberships"),
            (("GET",), "/api/v1/account/role-capabilities"),
            (("PUT",), "/api/v1/account/role-capabilities"),
            (("GET",), "/api/v1/account/membership-invitations"),
            (("POST",), "/api/v1/account/membership-invitations"),
        ):
            assert expected in mounted, expected

    def test_no_tenant_id_in_request_bodies(self) -> None:
        """`AC-04`「不信客户端自报角色」：请求体不得含 tenant_id。"""
        for model in (
            workspace_routes.WorkspaceCreateRequest,
            membership_routes.MembershipPatchRequest,
            matrix_routes.MatrixUpdateRequest,
            invitations_routes.InvitationIssueRequest,
        ):
            assert "tenant_id" not in model.model_fields, model.__name__
