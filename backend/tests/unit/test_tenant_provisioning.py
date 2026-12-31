"""开通事务（`tenant.create` / CLI）的**落库级**测试。

## 为什么这组测试必须真的写进表

`WL` 里最贵的那个缺陷是「``account_role_capability`` 从来没被写过」：
权限判定读表（`app/middleware/auth.py:341`），表空 → ``capabilities`` 空
→ 所有业务接口 403。它在**任何只看源码的测试**里都是绿的——
代码里有 `list_capabilities`、有 `require()`、有矩阵常量，什么都对，
只有库里是空的。

所以这里的断言是「表里有多少行、值是什么」，用
``tests/unit/_sqlite_session.py`` 的替身（表结构直接从
``db/ddl-DB-0*.sql`` 转出，列写错会立刻 ``no such column``）。

**它不替代真库验证**：sqlite 没有 MySQL 的事务/约束语义，
本文件证明的是「服务发出的 SQL 与顺序能落成这些行」。
"""

from __future__ import annotations

import inspect
import re
import pytest

from sparkrise.common.auth.capabilities import DEFAULT_ROLE_CAPABILITIES, Capability, Role
from sparkrise.common.contracts.errors import ValidationError
from sparkrise.modules.account.application.operation_executors import (
    EXECUTORS,
    REGISTERED_ACTIONS,
    ExecutionRequest,
    executor_for,
    has_executor,
)
from sparkrise.modules.account.application.ports.library_provisioning import (
    LibraryProvisioned,
)
from sparkrise.modules.account.application.tenant_provisioning import (
    TenantProvisioner,
    TenantProvisionRequest,
    tenant_id_for,
    workspace_id_for,
)
from sparkrise.modules.account.infrastructure.persistence.repositories import (
    AccountRepository,
)

from ._sqlite_session import SqliteDB

#: 开通事务会碰到的表（顺序无关，FK 由 DDL 转换时已剥掉）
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


@pytest.fixture()
def db() -> SqliteDB:
    d = SqliteDB(TABLES)
    try:
        yield d
    finally:
        d.close()


def _request(**over: object) -> TenantProvisionRequest:
    base: dict[str, object] = {
        "tenant_name": "示例品牌",
        "workspace_name": "主工作空间",
        "admin_login_name": "owner@example.com",
        "invited_by_operator_id": "op_1",
    }
    base.update(over)
    return TenantProvisionRequest(**base)  # type: ignore[arg-type]


class _FakeLibraryPort:
    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []
        self.fail = False

    async def create_default_library(
        self,
        *,
        tenant_id: str,
        workspace_id: str,
        library_name: str,
        description: str | None = None,
    ) -> LibraryProvisioned:
        if self.fail:
            raise RuntimeError("asset 不可用")
        self.calls.append(
            {
                "tenant_id": tenant_id,
                "workspace_id": workspace_id,
                "library_name": library_name,
            }
        )
        return LibraryProvisioned(
            library_id="lib_1",
            library_name=library_name,
            status="enabled",
            revision=1,
            created=len(self.calls) == 1,
            root_node_id="nod_1",
        )


# ---------------------------------------------------------------------------
# 缺陷 1 的回归守卫：32 行必须真的落库
# ---------------------------------------------------------------------------


class TestCapabilityMatrixPersisted:
    @pytest.mark.asyncio
    async def test_seeds_32_rows(self, db: SqliteDB) -> None:
        async with db.session_factory()() as s:
            result = await TenantProvisioner().provision_account(s, _request())
            await s.commit()

        assert db.count("account_role_capability") == 32
        assert result.capability_rows == 32

    @pytest.mark.asyncio
    async def test_matrix_is_4_roles_x_8_capabilities(self, db: SqliteDB) -> None:
        async with db.session_factory()() as s:
            await TenantProvisioner().provision_account(s, _request())
            await s.commit()

        rows = db.conn.execute(
            'SELECT role, capability, allowed FROM "account_role_capability"'
        ).fetchall()
        pairs = {(r[0], r[1]) for r in rows}
        assert len(pairs) == 32
        assert {r for r, _ in pairs} == {r.value for r in Role}
        assert {c for _, c in pairs} == {c.value for c in Capability}

        # 逐格与 `03` §17 的矩阵一致（allowed=0 也是**显式**存在的一格）
        allowed = {(r[0], r[1]) for r in rows if int(r[2]) == 1}
        expected = {
            (role.value, cap.value)
            for role, caps in DEFAULT_ROLE_CAPABILITIES.items()
            for cap in caps
        }
        assert allowed == expected

    @pytest.mark.asyncio
    async def test_middleware_reads_eight_caps_for_admin(self, db: SqliteDB) -> None:
        """真正决定 403 的那条读路径：``list_capabilities`` 必须读到 8 项。

        这一条是本轮的**根因断言**——表空时它返回 ``[]``，于是
        ``Scope.require("account_manage")`` 抛 403，所有业务接口全拒。
        """
        tenant_id = tenant_id_for("示例品牌")
        async with db.session_factory()() as s:
            await TenantProvisioner().provision_account(s, _request())
            await s.commit()

        async with db.session_factory()() as s:
            caps = await AccountRepository().list_capabilities(
                s, tenant_id, ("admin",)
            )
        allowed = {c.capability for c in caps if c.allowed}
        assert allowed == {c.value for c in DEFAULT_ROLE_CAPABILITIES[Role.ADMIN]}
        # 少了任何一个，「开通 → 进入工作」都会在某个接口上 403
        for needed in ("account_manage", "data_view_export", "conversation_use"):
            assert needed in allowed

    @pytest.mark.asyncio
    async def test_viewer_gets_only_data_view(self, db: SqliteDB) -> None:
        """显式拒绝行也要被中间件读到（``allowed=0`` 不等于缺行）。"""
        tenant_id = tenant_id_for("示例品牌")
        async with db.session_factory()() as s:
            await TenantProvisioner().provision_account(s, _request())
            await s.commit()

        async with db.session_factory()() as s:
            caps = await AccountRepository().list_capabilities(
                s, tenant_id, ("viewer",)
            )
        allowed = {c.capability for c in caps if c.allowed}
        denied = {c.capability for c in caps if not c.allowed}
        assert allowed == {"data_view_export"}
        assert "account_manage" in denied


# ---------------------------------------------------------------------------
# 其余四件事
# ---------------------------------------------------------------------------


class TestProvisionedRows:
    @pytest.mark.asyncio
    async def test_tenant_workspace_points_invitation(self, db: SqliteDB) -> None:
        async with db.session_factory()() as s:
            result = await TenantProvisioner().provision_account(s, _request())
            await s.commit()

        assert db.count("account_tenant") == 1
        assert db.count("account_workspace") == 1
        assert db.count("account_points_account") == 1
        assert db.count("account_customer_invitation") == 1

        tenant = db.fetch("account_tenant", tenant_id=result.tenant_id)
        assert tenant is not None and tenant["status"] == "active"
        assert tenant["settings_version"] == 1

        points = db.fetch("account_points_account", tenant_id=result.tenant_id)
        assert points is not None
        assert int(points["total_points"]) == 0
        assert int(points["reserved_points"]) == 0
        assert points["scope_kind"] == "tenant"

        # **原 token 不落库**：只存 hash（`26` DBT-086 ``token_hash BINARY(32)``）
        inv = db.fetch("account_customer_invitation", tenant_id=result.tenant_id)
        assert inv is not None
        assert inv["status"] == "pending"
        assert len(inv["token_hash"]) == 32

    @pytest.mark.asyncio
    async def test_no_invitation_without_login(self, db: SqliteDB) -> None:
        """没有真实登录名时**不编造**一个邀请对象。"""
        async with db.session_factory()() as s:
            result = await TenantProvisioner().provision_account(
                s, _request(admin_login_name=None)
            )
            await s.commit()
        assert result.invitation_id is None
        assert db.count("account_customer_invitation") == 0
        # 租户与权限仍然开好了
        assert db.count("account_role_capability") == 32

    @pytest.mark.asyncio
    async def test_invitation_requires_inviter(self, db: SqliteDB) -> None:
        with pytest.raises(ValidationError):
            _request(
                invited_by_operator_id=None,
                invited_by_account_id=None,
                created_by_service=None,
            ).validate()

    @pytest.mark.asyncio
    async def test_empty_names_rejected(self) -> None:
        for over in (
            {"tenant_name": "   "},
            {"workspace_name": ""},
            {"admin_login_name": " "},
        ):
            with pytest.raises(ValidationError):
                _request(**over).validate()


# ---------------------------------------------------------------------------
# 幂等
# ---------------------------------------------------------------------------


class TestIdempotency:
    @pytest.mark.asyncio
    async def test_second_run_creates_nothing_new(self, db: SqliteDB) -> None:
        """跑两次：各表仍是 1 行、能力仍是 32 行。"""
        provisioner = TenantProvisioner()
        async with db.session_factory()() as s:
            first = await provisioner.provision_account(s, _request())
            await s.commit()
        async with db.session_factory()() as s:
            second = await provisioner.provision_account(s, _request())
            await s.commit()

        assert db.count("account_tenant") == 1
        assert db.count("account_workspace") == 1
        assert db.count("account_points_account") == 1
        assert db.count("account_role_capability") == 32
        assert db.count("account_customer_invitation") == 1
        assert first.tenant_id == second.tenant_id
        assert second.tenant_replayed is True
        assert second.workspace_replayed is True
        assert second.invitation_replayed is True

    @pytest.mark.asyncio
    async def test_token_revealed_only_once(self, db: SqliteDB) -> None:
        """`AC-16`：原链接只在此次交付；重跑拿不回来。"""
        provisioner = TenantProvisioner()
        async with db.session_factory()() as s:
            first = await provisioner.provision_account(s, _request())
            await s.commit()
        async with db.session_factory()() as s:
            second = await provisioner.provision_account(s, _request())
            await s.commit()

        assert first.claim_token and len(first.claim_token) >= 16
        assert second.claim_token is None
        assert first.invitation_id == second.invitation_id
        # 摘要里**永远**没有 token（它会进 result_summary / 审计）
        assert "claim_token" not in first.to_summary()
        assert "claim_token" not in second.to_summary()

    @pytest.mark.asyncio
    async def test_seed_does_not_overwrite_admin_edits(self, db: SqliteDB) -> None:
        """重跑开通不得把管理员改过的矩阵改回默认值（`25` §20.1）。"""
        provisioner = TenantProvisioner()
        async with db.session_factory()() as s:
            result = await provisioner.provision_account(s, _request())
            await s.commit()

        db.conn.execute(
            'UPDATE "account_role_capability" SET allowed = 0'
            " WHERE tenant_id = ? AND role = 'editor' AND capability = 'publish'",
            (result.tenant_id,),
        )
        db.conn.commit()

        async with db.session_factory()() as s:
            await provisioner.provision_account(s, _request())
            await s.commit()

        row = db.conn.execute(
            'SELECT allowed FROM "account_role_capability"'
            " WHERE tenant_id = ? AND role = 'editor' AND capability = 'publish'",
            (result.tenant_id,),
        ).fetchone()
        assert int(row[0]) == 0

    @pytest.mark.asyncio
    async def test_deterministic_ids(self) -> None:
        assert tenant_id_for("示例品牌") == tenant_id_for("  示例品牌 ")
        assert tenant_id_for("示例品牌") != tenant_id_for("另一品牌")
        # ID 不带名称原文（日志/URL 里不会泄漏客户名）
        assert "示例" not in tenant_id_for("示例品牌")
        tid = tenant_id_for("示例品牌")
        assert workspace_id_for(tid, "主工作空间") == workspace_id_for(tid, "主工作空间")
        assert workspace_id_for(tid, "A") != workspace_id_for(tid, "B")


# ---------------------------------------------------------------------------
# 素材库是独立的 asset 事务（`25` §20.2 I6）
# ---------------------------------------------------------------------------


class TestLibraryStage:
    @pytest.mark.asyncio
    async def test_library_created_once(self, db: SqliteDB) -> None:
        port = _FakeLibraryPort()
        provisioner = TenantProvisioner(library_port=port)
        async with db.session_factory()() as s:
            result = await provisioner.provision_account(s, _request())
            await s.commit()
        result = await provisioner.provision_library(
            result, library_name="主工作空间", engine=object()  # type: ignore[arg-type]
        )
        assert result.library is not None
        assert result.library.created is True
        assert port.calls[0]["workspace_id"] == result.workspace_id

    @pytest.mark.asyncio
    async def test_library_failure_is_reported_not_hidden(self, db: SqliteDB) -> None:
        """asset 失败不回滚 account，但**必须在 notes 里说出来**。"""
        port = _FakeLibraryPort()
        port.fail = True
        provisioner = TenantProvisioner(library_port=port)
        async with db.session_factory()() as s:
            result = await provisioner.provision_account(s, _request())
            await s.commit()
        result = await provisioner.provision_library(
            result, library_name="主工作空间", engine=object()  # type: ignore[arg-type]
        )
        assert result.library is None
        assert any("素材库" in n for n in result.notes)
        # 租户本身是好的
        assert db.count("account_tenant") == 1

    @pytest.mark.asyncio
    async def test_no_port_says_so(self, db: SqliteDB) -> None:
        provisioner = TenantProvisioner()
        async with db.session_factory()() as s:
            result = await provisioner.provision_account(s, _request())
            await s.commit()
        result = await provisioner.provision_library(
            result, library_name="主工作空间", engine=object()  # type: ignore[arg-type]
        )
        assert result.library is None
        assert any("/assets" in n for n in result.notes)


# ---------------------------------------------------------------------------
# 执行器注册表（MG-12）
# ---------------------------------------------------------------------------


class TestExecutorRegistry:
    def test_only_wired_actions_in_registry(self) -> None:
        """**只有真做了的那个**动作进注册表；其余一律 503。

        ``policy.activate`` 于 WL-206/206 批次接入（打通管理端
        ``create_draft → activate`` 的 B 路，退旧激活已在真库验证）。
        它进来之后**仍要守住下半段**：清单里未实现的动作必须继续 503。
        """
        assert set(EXECUTORS) == {"tenant.create", "policy.activate"}
        assert REGISTERED_ACTIONS == frozenset({"tenant.create", "policy.activate"})
        assert has_executor("tenant.create")
        assert has_executor("policy.activate")
        for other in (
            "tenant.suspend",
            "tenant.resume",
            "points.grant",
            "points.adjustment",
            "operator.bind",
            "operator.set_roles",
            "operator.suspend",
            "model_visibility.request_change",
            "config.create_draft",
            "config.edit_draft",
            "config.seal_draft",
            "config.publish",
            "config.revert",
            "safety.pause_new_actions",
            "payment.confirm_receipt",
            "payment.authorize_refund",
            "payment.reconcile_refund",
            "policy.create_draft",
            "policy.edit_draft",
        ):
            assert not has_executor(other), other
            assert executor_for(other) is None

    def test_registry_covers_catalog_actions(self) -> None:
        """注册表的键必须都是**已注册的目录动作**（不能自造 key）。"""
        from sparkrise.modules.account.api.admin_catalog import ACTIONS

        assert set(EXECUTORS).issubset(set(ACTIONS))

    def test_tenant_create_summary_has_no_token(self) -> None:
        src = inspect.getsource(EXECUTORS["tenant.create"])
        assert "to_summary()" in src
        assert "claim_token" not in src

    @pytest.mark.asyncio
    async def test_tenant_create_executes_from_stored_body(self, db: SqliteDB) -> None:
        """执行器按**库里的** ``request_body`` 执行（不是本次 HTTP 请求）。"""
        port = _FakeLibraryPort()

        class _Engine:
            """把 sqlite 会话工厂伪装成 engine（``session_scope`` 由测试注入）。"""

        request = ExecutionRequest(
            action_key="tenant.create",
            body={
                "action_key": "tenant.create",
                "target": {"resource_type": "tenant"},
                "parameters": {
                    "name": "示例品牌",
                    "initial_workspace_name": "主工作空间",
                    "reason_code": "bootstrap.first_tenant",
                },
            },
            engine=_Engine(),
            operator_id="op_1",
            library_port_factory=lambda _engine: port,
        )
        # 用 sqlite 会话替换 ``session_scope``，避免真连库
        import sparkrise.common.db as db_mod

        original = db_mod.session_scope
        db_mod.session_scope = lambda _engine: db.session_factory()()  # type: ignore[assignment]
        try:
            outcome = await EXECUTORS["tenant.create"](request)
        finally:
            db_mod.session_scope = original  # type: ignore[assignment]

        summary = outcome.summary
        assert summary["capability_rows"] == 32
        assert summary["tenant_id"] == tenant_id_for("示例品牌")
        assert db.count("account_tenant") == 1
        assert db.count("account_role_capability") == 32
        # 邀请不在这条路径上：`31:691`「首admin邀请走25受审可信交付」
        assert summary["invitation_id"] is None
        assert any("受审可信渠道" in n for n in summary["notes"])
        # 素材库经独立 UoW 建（这里由替身记录）
        assert summary["library_id"] == "lib_1"
        assert len(port.calls) == 1


# ---------------------------------------------------------------------------
# 首管理员邀请必须真的能被领取（否则「第一个管理员」这条路是断的）
# ---------------------------------------------------------------------------


class TestBootstrapInvitationClaimable:
    @pytest.mark.asyncio
    async def test_service_issued_invitation_passes_recheck(self, db: SqliteDB) -> None:
        """受控离线初始化服务签发的邀请，领取时的重验必须通过。

        `26` DBT-086 允许 ``created_by_service``（「仅受控离线首租户初始化
        服务」）。但领取前的复核原先只认「平台 operator」与「租户内邀请人」——
        于是服务签发的那张邀请**永远领不了**：租户里还没有成员可以当邀请人，
        也没有 platform operator。全新部署的第一个管理员就卡死在这里。
        """
        from sparkrise.modules.account.infrastructure.persistence.invitation_repository import (
            InvitationRepository,
            recheck_inviter_authorization,
        )

        async with db.session_factory()() as s:
            result = await TenantProvisioner().provision_account(
                s,
                TenantProvisionRequest(
                    tenant_name="示例品牌",
                    workspace_name="主工作空间",
                    admin_login_name="owner@example.com",
                    created_by_service="bootstrap.offline.v1",
                ),
            )
            await s.commit()

        assert result.claim_token

        repo = InvitationRepository()
        async with db.session_factory()() as s:
            row = await repo.get_by_token(s, result.claim_token)
            assert row is not None
            assert await recheck_inviter_authorization(s, row) is True

    @pytest.mark.asyncio
    async def test_inactive_tenant_still_blocks_claim(self, db: SqliteDB) -> None:
        """服务身份不豁免租户状态：租户一停，邀请立刻失效。"""
        from sparkrise.modules.account.infrastructure.persistence.invitation_repository import (
            InvitationRepository,
            recheck_inviter_authorization,
        )

        async with db.session_factory()() as s:
            result = await TenantProvisioner().provision_account(
                s,
                TenantProvisionRequest(
                    tenant_name="示例品牌",
                    workspace_name="主工作空间",
                    admin_login_name="owner@example.com",
                    created_by_service="bootstrap.offline.v1",
                ),
            )
            await s.commit()

        db.conn.execute(
            'UPDATE "account_tenant" SET status = ? WHERE tenant_id = ?',
            ("suspended", result.tenant_id),
        )
        db.conn.commit()

        repo = InvitationRepository()
        async with db.session_factory()() as s:
            row = await repo.get_by_token(s, result.claim_token or "")
            assert row is not None
            assert await recheck_inviter_authorization(s, row) is False


# ---------------------------------------------------------------------------
# asset 侧：默认素材库 + 层级容器 + 唯一根节点（`25` §20.2 I6）
# ---------------------------------------------------------------------------


class TestAssetLibraryStagePersisted:
    """/assets 与 /brands 没有 ``library_id`` 直接 400，所以库必须真的建出来。"""

    TABLES = (
        "asset_library",
        "asset_business_hierarchy",
        "asset_business_node",
        "asset_business_node_closure",
    )

    @pytest.fixture()
    def asset_db(self, monkeypatch):
        from sparkrise.modules.asset.application import provisioning as mod

        d = SqliteDB(self.TABLES)
        monkeypatch.setattr(
            mod, "session_scope", lambda _engine: d.session_factory()()
        )
        try:
            yield d
        finally:
            d.close()

    @pytest.mark.asyncio
    async def test_creates_library_hierarchy_root(self, asset_db) -> None:
        from sparkrise.modules.asset.application.provisioning import (
            create_library_with_root,
        )

        result = await create_library_with_root(
            object(),  # engine 已被替身接管
            tenant_id="ten_1",
            workspace_id="wsp_1",
            library_name="主工作空间",
        )
        assert result.created is True
        assert asset_db.count("asset_library") == 1
        assert asset_db.count("asset_business_hierarchy") == 1
        assert asset_db.count("asset_business_node") == 1
        # 根的自引用闭包行（`ClosureRepository.add_node` 的第 1 步）
        assert asset_db.count("asset_business_node_closure") == 1
        assert result.root_node_id is not None

        lib = asset_db.fetch("asset_library", library_id=result.library_id)
        assert lib is not None and lib["status"] == "enabled"

    @pytest.mark.asyncio
    async def test_second_call_reuses_library(self, asset_db) -> None:
        from sparkrise.modules.asset.application.provisioning import (
            create_library_with_root,
        )

        first = await create_library_with_root(
            object(), tenant_id="ten_1", workspace_id="wsp_1", library_name="主工作空间"
        )
        second = await create_library_with_root(
            object(), tenant_id="ten_1", workspace_id="wsp_1", library_name="主工作空间"
        )
        assert first.library_id == second.library_id
        assert second.created is False
        assert asset_db.count("asset_library") == 1
        assert asset_db.count("asset_business_node") == 1


# ---------------------------------------------------------------------------
# 静态护栏
# ---------------------------------------------------------------------------


class TestNoHardcodedRoles:
    def test_provisioning_does_not_branch_on_role_name(self) -> None:
        """`AGENTS.md`：禁止 ``if role == "admin"`` 这类硬编码角色判断。"""
        from sparkrise.modules.account.application import tenant_provisioning as mod

        src = inspect.getsource(mod)
        # 只允许「默认角色」这一个常量，不允许拿角色名做条件分支
        assert not re.search(r'if\s+role\w*\s*==\s*[\'"]admin', src)
        assert not re.search(r'[\'"]admin[\'"]\s*==\s*role', src)
        assert "DEFAULT_ADMIN_ROLE" in src


# ---------------------------------------------------------------------------
# 建库后补种库级写授权（47 §415 / DATA-023）：注册即用
# ---------------------------------------------------------------------------


class TestScopeGrantSeeding:
    @pytest.mark.asyncio
    async def test_provision_library_seeds_write_grants(self, db: SqliteDB) -> None:
        """建库成功后给所有 active 成员补库级 `["write"]` grant。"""
        import json

        import sparkrise.common.db as db_mod

        port = _FakeLibraryPort()
        provisioner = TenantProvisioner(library_port=port)
        async with db.session_factory()() as s:
            result = await provisioner.provision_account(s, _request())
            await s.commit()

        # 自助注册在 provision_library 之前已 create_membership（role=admin）
        db.seed(
            "account_membership",
            membership_id="mem_1",
            tenant_id=result.tenant_id,
            account_id="acc_1",
            role_code="admin",
            status="active",
            permission_version=1,
            revision=1,
            created_at="2026-12-12T00:00:00",
            updated_at="2026-12-12T00:00:00",
        )

        original = db_mod.session_scope
        db_mod.session_scope = lambda _engine: db.session_factory()()
        try:
            result = await provisioner.provision_library(
                result, library_name="主工作空间", engine=object()
            )
        finally:
            db_mod.session_scope = original

        assert result.library is not None
        rows = db.conn.execute(
            'SELECT resource_type, resource_id, actions, include_descendants'
            ' FROM "account_membership_scope"'
        ).fetchall()
        assert len(rows) == 1
        rt, rid, actions, inc = rows[0]
        assert rt == "library"
        assert rid == "lib_1"
        assert int(inc) == 0
        assert "write" in json.loads(actions)

    @pytest.mark.asyncio
    async def test_seed_merges_preserving_existing_actions_and_fields(
        self, db: SqliteDB
    ) -> None:
        """已有授权缺 write 时只合并 actions，不覆盖更宽动作、不清期限/下延。"""
        import json

        from sparkrise.modules.account.application.seed_scope_grants import (
            seed_library_write_grants_for_library,
        )

        db.seed(
            "account_membership",
            membership_id="mem_1",
            tenant_id="ten_s",
            account_id="acc_1",
            role_code="admin",
            status="active",
            permission_version=1,
            revision=1,
            created_at="2026-12-12T00:00:00",
            updated_at="2026-12-12T00:00:00",
        )
        db.seed(
            "account_membership_scope",
            grant_id="g_1",
            tenant_id="ten_s",
            membership_id="mem_1",
            resource_type="library",
            resource_id="lib_1",
            actions='["read", "asset_manage"]',
            expires_at="2099-01-01T00:00:00",
            created_at="2026-12-12T00:00:00",
            updated_at="2026-12-12T00:00:00",
            revision=1,
            include_descendants=1,
        )
        async with db.session_factory()() as s:
            result = await seed_library_write_grants_for_library(
                s, tenant_id="ten_s", library_id="lib_1"
            )
            await s.commit()
        assert result.updated == 1 and result.inserted == 0
        row = db.fetch("account_membership_scope", grant_id="g_1")
        assert row is not None
        actions = set(json.loads(row["actions"]))
        assert actions == {"read", "asset_manage", "write"}
        assert int(row["include_descendants"]) == 1
        assert row["expires_at"] is not None
        assert int(row["revision"]) == 2

    @pytest.mark.asyncio
    async def test_seed_is_noop_when_actions_already_present(
        self, db: SqliteDB
    ) -> None:
        import json

        from sparkrise.modules.account.application.seed_scope_grants import (
            seed_library_write_grants_for_library,
        )

        db.seed(
            "account_membership",
            membership_id="mem_1",
            tenant_id="ten_s",
            account_id="acc_1",
            role_code="admin",
            status="active",
            permission_version=1,
            revision=1,
            created_at="2026-12-12T00:00:00",
            updated_at="2026-12-12T00:00:00",
        )
        db.seed(
            "account_membership_scope",
            grant_id="g_1",
            tenant_id="ten_s",
            membership_id="mem_1",
            resource_type="library",
            resource_id="lib_1",
            actions=json.dumps(["read", "write"]),
            expires_at=None,
            created_at="2026-12-12T00:00:00",
            updated_at="2026-12-12T00:00:00",
            revision=1,
            include_descendants=0,
        )
        async with db.session_factory()() as s:
            result = await seed_library_write_grants_for_library(
                s, tenant_id="ten_s", library_id="lib_1"
            )
            await s.commit()
        assert result.skipped == 1 and result.touched == 0
        row = db.fetch("account_membership_scope", grant_id="g_1")
        assert row is not None and int(row["revision"]) == 1

    @pytest.mark.asyncio
    async def test_seed_skips_expired_grant(self, db: SqliteDB) -> None:
        import json

        from sparkrise.modules.account.application.seed_scope_grants import (
            seed_library_write_grants_for_library,
        )

        db.seed(
            "account_membership",
            membership_id="mem_1",
            tenant_id="ten_s",
            account_id="acc_1",
            role_code="admin",
            status="active",
            permission_version=1,
            revision=1,
            created_at="2026-12-12T00:00:00",
            updated_at="2026-12-12T00:00:00",
        )
        db.seed(
            "account_membership_scope",
            grant_id="g_1",
            tenant_id="ten_s",
            membership_id="mem_1",
            resource_type="library",
            resource_id="lib_1",
            actions=json.dumps(["read"]),
            expires_at="2020-01-01T00:00:00",
            created_at="2026-12-12T00:00:00",
            updated_at="2026-12-12T00:00:00",
            revision=1,
            include_descendants=0,
        )
        async with db.session_factory()() as s:
            result = await seed_library_write_grants_for_library(
                s, tenant_id="ten_s", library_id="lib_1"
            )
            await s.commit()
        assert result.expired == 1 and result.touched == 0
        row = db.fetch("account_membership_scope", grant_id="g_1")
        assert row is not None
        assert set(json.loads(row["actions"])) == {"read"}
        assert int(row["revision"]) == 1

    @pytest.mark.asyncio
    async def test_seed_insert_is_batched(self, db: SqliteDB) -> None:
        """多个空成员一次 executemany INSERT，而不是每人一条。"""
        from sparkrise.modules.account.application.seed_scope_grants import (
            seed_library_write_grants_for_library,
        )

        for i in range(3):
            db.seed(
                "account_membership",
                membership_id=f"mem_{i}",
                tenant_id="ten_s",
                account_id=f"acc_{i}",
                role_code="admin",
                status="active",
                permission_version=1,
                revision=1,
                created_at="2026-12-12T00:00:00",
                updated_at="2026-12-12T00:00:00",
            )
        async with db.session_factory()() as s:
            result = await seed_library_write_grants_for_library(
                s, tenant_id="ten_s", library_id="lib_1"
            )
            await s.commit()
            insert_stmts = [
                (sql, params) for sql, params in s.executed
                if sql.startswith("INSERT INTO account_membership_scope")
            ]
        assert result.inserted == 3
        assert len(insert_stmts) == 1
        assert isinstance(insert_stmts[0][1], list) and len(insert_stmts[0][1]) == 3
        assert db.count("account_membership_scope") == 3

    @pytest.mark.asyncio
    async def test_engine_is_required(self, db: SqliteDB) -> None:
        """engine 为必填：漏传直接 TypeError，不能静默跳过补种。"""
        port = _FakeLibraryPort()
        provisioner = TenantProvisioner(library_port=port)
        async with db.session_factory()() as s:
            result = await provisioner.provision_account(s, _request())
            await s.commit()

        with pytest.raises(TypeError):
            await provisioner.provision_library(
                result, library_name="主工作空间"  # type: ignore[call-arg]
            )

    @pytest.mark.asyncio
    async def test_seeding_failure_is_reported_in_notes(self, db: SqliteDB) -> None:
        """补种失败不回滚库，但必须在 notes 里说出来。"""
        port = _FakeLibraryPort()
        provisioner = TenantProvisioner(library_port=port)
        async with db.session_factory()() as s:
            result = await provisioner.provision_account(s, _request())
            await s.commit()

        result = await provisioner.provision_library(
            result, library_name="主工作空间", engine=object()  # type: ignore[arg-type]
        )
        assert result.library is not None
        assert result.library_status == "created"
        assert any("写授权补种失败" in n for n in result.notes)
