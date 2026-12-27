"""``AuthorizationPort``（C0-3）：account 只读授权复核端口的真表测试。

## 守的是什么

1. **当前写权**（`31` §6）：不是会话快照里的 capabilities，而是此刻 DB 里的
   账号/租户启用态、成员状态 / 角色能力矩阵 / 作用域授权——停用账号、停租、
   撤权、换库必须立刻反映（P1-1：在途命令不能靠旧会话继续写）。
2. **跨模块只走安全 DTO**：只返回 ``AuthorizationDecision{allowed, reason}``，
   不返回成员行/角色/账号信息；异常不吞（由调用方映射 503，不静默放行）。
3. **只读**：只执行 SELECT，不写任何 account 表（``total_changes`` 不变）。
4. **缺省拒绝**：``workspace_id`` 必须是本租户 active 空间；``library_id`` 必须
   有未过期且含写动作的库级授权（`26` DBT-009 注：不把角色名当全机构万能权限）。

表结构来自 ``db/ddl-DB-0*.sql``（经 ``_sqlite_session.SqliteDB`` 转换），列名写错会
直接 ``no such column``。
"""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest

from sparkrise.modules.account.application.ports.authorization import (
    AUTHORIZATION_REASONS,
    REASON_ACCOUNT_DISABLED,
    REASON_CAPABILITY_MISSING,
    REASON_MEMBERSHIP_MISSING,
    REASON_OK,
    REASON_SCOPE_MISSING,
    REASON_TENANT_INACTIVE,
    AuthorizationDecision,
    AuthorizationPort,
)
from sparkrise.modules.account.infrastructure.adapters import authorization_port as ap_mod
from sparkrise.modules.account.infrastructure.adapters.authorization_port import (
    AccountAuthorizationAdapter,
)

from tests.unit._sqlite_session import SqliteDB, SqliteSession

TENANT = "t1"
OTHER_TENANT = "t2"
ACCOUNT = "acc_1"
WORKSPACE = "wsp_1"
LIBRARY = "lib_1"
NOW = "2026-12-12T00:00:00"

TABLES = (
    "account_account",
    "account_tenant",
    "account_membership",
    "account_role_capability",
    "account_workspace",
    "account_membership_scope",
)


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


def _db(*tables: str) -> SqliteDB:
    return SqliteDB(tables or TABLES)


def _patch(monkeypatch: pytest.MonkeyPatch, db: SqliteDB) -> None:
    """把适配器里的 ``session_scope`` 换成共享同一 sqlite 连接的只读会话。"""

    @asynccontextmanager
    async def _cm():
        session = SqliteSession(db.conn)
        db.sessions.append(session)
        yield session

    def _scope(_engine):
        return _cm()

    monkeypatch.setattr(ap_mod, "session_scope", _scope, raising=True)


def _adapter() -> AccountAuthorizationAdapter:
    return AccountAuthorizationAdapter(object())  # engine 被 monkeypatch 的 session_scope 忽略


def _run(coro):
    return asyncio.run(coro)


def _check(
    *,
    tenant_id: str = TENANT,
    account_id: str = ACCOUNT,
    workspace_id: str | None = WORKSPACE,
    library_id: str | None = LIBRARY,
    capability: str = "plan_manage",
) -> AuthorizationDecision:
    return _run(
        _adapter().assert_capability(
            tenant_id=tenant_id,
            account_id=account_id,
            workspace_id=workspace_id,
            library_id=library_id,
            capability=capability,
        )
    )


def _ts(value: datetime) -> str:
    return value.astimezone(UTC).replace(tzinfo=None).isoformat()


def _seed_identity(
    db: SqliteDB,
    *,
    tenant_id: str = TENANT,
    account_id: str = ACCOUNT,
    account_status: str = "enabled",
    tenant_status: str = "active",
) -> None:
    """账号 + 租户的父行（已存在则跳过；便于同一账号同时挂在两个租户下）。"""
    if db.count("account_tenant", tenant_id=tenant_id) == 0:
        db.seed(
            "account_tenant",
            tenant_id=tenant_id,
            name=f"租户 {tenant_id}",
            status=tenant_status,
            settings_version=1,
            revision=1,
            created_at=NOW,
            updated_at=NOW,
        )
    if db.count("account_account", account_id=account_id) == 0:
        db.seed(
            "account_account",
            account_id=account_id,
            account_name=f"{account_id}@example.com",
            password_hash="$argon2id$fake",
            status=account_status,
            credential_version=1,
            revision=1,
            created_at=NOW,
            updated_at=NOW,
        )


def _seed_member(
    db: SqliteDB,
    *,
    tenant_id: str = TENANT,
    account_id: str = ACCOUNT,
    membership_id: str = "mem_1",
    role_code: str = "planner",
    status: str = "active",
) -> None:
    # 成员关系的外键父行（账号/租户）必须在场；默认都是启用态
    _seed_identity(db, tenant_id=tenant_id, account_id=account_id)
    db.seed(
        "account_membership",
        membership_id=membership_id,
        tenant_id=tenant_id,
        account_id=account_id,
        role_code=role_code,
        status=status,
        permission_version=1,
        revision=1,
        created_at=NOW,
        updated_at=NOW,
    )


def _seed_capability(
    db: SqliteDB,
    *,
    tenant_id: str = TENANT,
    role: str = "planner",
    capability: str = "plan_manage",
    allowed: int = 1,
) -> None:
    db.seed(
        "account_role_capability",
        role_capability_id=f"rc_{role}_{capability}_{allowed}",
        tenant_id=tenant_id,
        role=role,
        capability=capability,
        allowed=allowed,
        revision=1,
        created_at=NOW,
        updated_at=NOW,
    )


def _seed_workspace(
    db: SqliteDB,
    *,
    tenant_id: str = TENANT,
    workspace_id: str = WORKSPACE,
    status: str = "active",
) -> None:
    db.seed(
        "account_workspace",
        workspace_id=workspace_id,
        tenant_id=tenant_id,
        name="主工作空间",
        status=status,
        revision=1,
        created_at=NOW,
        updated_at=NOW,
    )


def _seed_grant(
    db: SqliteDB,
    *,
    tenant_id: str = TENANT,
    membership_id: str = "mem_1",
    resource_type: str = "library",
    resource_id: str = LIBRARY,
    actions: str = '["read", "write"]',
    expires_at: datetime | None = None,
    grant_id: str = "grant_1",
) -> None:
    db.seed(
        "account_membership_scope",
        grant_id=grant_id,
        tenant_id=tenant_id,
        membership_id=membership_id,
        resource_type=resource_type,
        resource_id=resource_id,
        actions=actions,
        include_descendants=0,
        expires_at=_ts(expires_at) if expires_at is not None else None,
        revision=1,
        created_at=NOW,
        updated_at=NOW,
    )


def _seed_full(db: SqliteDB) -> None:
    """一份**有授权**的基线：启用账号 + 活跃租户 + 活跃成员 + planner 含 plan_manage + 活跃空间 + 库写授权。"""
    _seed_member(db)
    _seed_capability(db)
    _seed_workspace(db)
    _seed_grant(db)
    db.conn.commit()


# ---------------------------------------------------------------------------
# 协议形状 / 边界
# ---------------------------------------------------------------------------


class TestProtocolShape:
    def test_protocol_is_runtime_checkable_and_adapter_satisfies(self) -> None:
        assert getattr(AuthorizationPort, "_is_runtime_protocol", False) is True
        assert isinstance(AccountAuthorizationAdapter(object()), AuthorizationPort)

    def test_decision_is_frozen_safe_dto(self) -> None:
        fields = {f.name for f in dataclasses.fields(AuthorizationDecision)}
        assert fields == {"allowed", "reason"}
        decision = AuthorizationDecision(allowed=True, reason=REASON_OK)
        with pytest.raises(dataclasses.FrozenInstanceError):
            decision.allowed = False  # type: ignore[misc]

    def test_decision_rejects_unknown_or_inconsistent_reason(self) -> None:
        # 不能拼自由文本；allowed 与 reason 必须一致（防「拼错 reason 却放行」）
        with pytest.raises(ValueError):
            AuthorizationDecision(allowed=False, reason="DB_DOWN")
        with pytest.raises(ValueError):
            AuthorizationDecision(allowed=True, reason=REASON_SCOPE_MISSING)
        with pytest.raises(ValueError):
            AuthorizationDecision(allowed=False, reason=REASON_OK)
        # 新增的账号/租户启用态原因码也受白名单约束：只能配 allowed=False
        for reason in (REASON_ACCOUNT_DISABLED, REASON_TENANT_INACTIVE):
            assert reason in AUTHORIZATION_REASONS
            assert AuthorizationDecision(allowed=False, reason=reason).allowed is False
            with pytest.raises(ValueError):
                AuthorizationDecision(allowed=True, reason=reason)
        assert REASON_OK in AUTHORIZATION_REASONS

    def test_adapter_does_not_take_external_session(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """端口**不接收**调用方的 Session（`AGENTS.md`：禁止跨模块共享 Session）。"""
        init_params = set(inspect.signature(AccountAuthorizationAdapter.__init__).parameters)
        assert init_params == {"self", "engine", "node_subtree"}
        call_params = set(inspect.signature(AccountAuthorizationAdapter.assert_capability).parameters)
        assert call_params == {
            "self",
            "tenant_id",
            "account_id",
            "workspace_id",
            "library_id",
            "capability",
            "business_node_id",
        }

    def test_adapter_does_not_import_plan_or_insight(self) -> None:
        """account 的适配器不得反向依赖 plan/insight（架构测试的同一约束，单独钉死）。"""
        src = inspect.getsource(ap_mod)
        assert "modules.plan" not in src
        assert "modules.insight" not in src

    def test_adapter_empty_inputs_are_denied(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _patch(monkeypatch, db)
        assert _check(tenant_id="", workspace_id=None, library_id=None).reason == REASON_TENANT_INACTIVE
        assert _check(account_id="", workspace_id=None, library_id=None).reason == REASON_ACCOUNT_DISABLED
        assert _check(capability="", workspace_id=None, library_id=None).reason == REASON_CAPABILITY_MISSING
        # 全被前置拒绝：一次 DB 都没碰
        assert db.sessions == []

    def test_dependency_error_propagates_not_allowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """DB 不可用**不得**静默放行，也不在这里伪装成 403——异常上抛由调用方映射 503。"""

        @asynccontextmanager
        async def _boom(_engine):
            raise RuntimeError("db down")
            yield  # pragma: no cover

        monkeypatch.setattr(ap_mod, "session_scope", _boom, raising=True)
        with pytest.raises(RuntimeError):
            _check()


# ---------------------------------------------------------------------------
# 允许路径
# ---------------------------------------------------------------------------


class TestAllowed:
    def test_member_capability_workspace_and_library_grant_allows(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        _seed_full(db)
        _patch(monkeypatch, db)

        decision = _check()

        assert decision.allowed is True
        assert decision.reason == REASON_OK
        assert decision.reason in AUTHORIZATION_REASONS

    def test_without_library_scope_only_checks_tenant_capability(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``library_id=None``：租户级能力 + 空间即可，不要求库授权。"""
        db = _db()
        _seed_member(db)
        _seed_capability(db)
        _seed_workspace(db)
        db.conn.commit()
        _patch(monkeypatch, db)
        assert _check(library_id=None).allowed is True

    def test_without_workspace_scope_needs_only_library_grant(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        _seed_member(db)
        _seed_capability(db)
        _seed_grant(db)
        db.conn.commit()
        _patch(monkeypatch, db)
        assert _check(workspace_id=None).allowed is True

    def test_capability_name_in_grant_actions_also_counts(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """授权动作既接受通用 ``write``，也接受直接写能力码（如 ``plan_manage``）。"""
        db = _db()
        _seed_member(db)
        _seed_capability(db)
        _seed_workspace(db)
        _seed_grant(db, actions='["plan_manage"]')
        db.conn.commit()
        _patch(monkeypatch, db)
        assert _check().allowed is True


# ---------------------------------------------------------------------------
# 拒绝路径
# ---------------------------------------------------------------------------


class TestDenied:
    def test_missing_capability_for_role(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _seed_full(db)
        # editor 只有 content_edit 等能力，没有 plan_manage
        db.conn.execute("UPDATE account_membership SET role_code = 'editor'")
        _seed_capability(db, role="editor", capability="content_edit", allowed=1)
        db.conn.commit()
        _patch(monkeypatch, db)

        decision = _check()
        assert decision.allowed is False
        assert decision.reason == REASON_CAPABILITY_MISSING

    def test_explicit_deny_overrides_allow(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """显式 ``allowed=0`` 优先于同能力的 ``allowed=1``（与中间件 ``allowed - denied`` 同口径）。"""
        db = _db()
        _seed_full(db)
        _seed_capability(db, capability="plan_manage", allowed=0)
        db.conn.commit()
        _patch(monkeypatch, db)
        assert _check().reason == REASON_CAPABILITY_MISSING

    def test_capability_revoked_after_initial_grant(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """撤权：矩阵改 ``allowed=0`` 后立刻拒绝。"""
        db = _db()
        _seed_full(db)
        _patch(monkeypatch, db)
        assert _check().allowed is True

        db.conn.execute("UPDATE account_role_capability SET allowed = 0 WHERE capability = 'plan_manage'")
        db.conn.commit()
        assert _check().reason == REASON_CAPABILITY_MISSING

    def test_membership_disabled_is_denied(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _seed_full(db)
        db.conn.execute("UPDATE account_membership SET status = 'suspended'")
        db.conn.commit()
        _patch(monkeypatch, db)
        assert _check() == AuthorizationDecision(allowed=False, reason=REASON_MEMBERSHIP_MISSING)

    def test_membership_missing_is_denied(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _seed_identity(db)  # 账号/租户都在且启用，只是没有成员关系
        _seed_capability(db)
        _seed_workspace(db)
        _seed_grant(db)
        db.conn.commit()
        _patch(monkeypatch, db)
        assert _check().reason == REASON_MEMBERSHIP_MISSING

    def test_cross_tenant_account_is_denied(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """同一 account 只在 t2 有成员关系，拿 t1 来查 → 拒绝（跨租户不泄露）。"""
        db = _db()
        _seed_full(db)
        _seed_identity(db, tenant_id=OTHER_TENANT)  # t2 存在且 active（账号行已存在则跳过）
        # 把这份成员关系搬到 t2 且换人：t1 下不再有 ACCOUNT 的成员关系
        db.conn.execute(
            "UPDATE account_membership SET tenant_id = :t2, account_id = 'acc_other'",
            {"t2": OTHER_TENANT},
        )
        db.conn.commit()
        _patch(monkeypatch, db)

        assert _check(tenant_id=TENANT, account_id=ACCOUNT).reason == REASON_MEMBERSHIP_MISSING
        # 拿 t2 的租户查同一账号同样没有（t2 的成员是 acc_other；账号与租户都是启用态）
        assert _check(tenant_id=OTHER_TENANT, account_id=ACCOUNT).reason == REASON_MEMBERSHIP_MISSING

    # ---- P1-1：账号 / 租户启用态复核（在途命令不能靠旧会话继续写） ----

    def test_disabled_account_is_denied(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """成员/能力/空间/库授权全在，但登录账号被停用 → 拒绝。"""
        db = _db()
        _seed_full(db)
        db.conn.execute("UPDATE account_account SET status = 'disabled'")
        db.conn.commit()
        _patch(monkeypatch, db)

        decision = _check()
        assert decision.allowed is False
        assert decision.reason == REASON_ACCOUNT_DISABLED

    def test_missing_account_row_is_denied(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _seed_full(db)
        db.conn.execute("DELETE FROM account_account")
        db.conn.commit()
        _patch(monkeypatch, db)
        assert _check().reason == REASON_ACCOUNT_DISABLED

    def test_suspended_tenant_is_denied(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """账号与成员都正常，但租户被停用 → 拒绝（observation_scope 同口径）。"""
        db = _db()
        _seed_full(db)
        db.conn.execute("UPDATE account_tenant SET status = 'suspended'")
        db.conn.commit()
        _patch(monkeypatch, db)

        decision = _check()
        assert decision.allowed is False
        assert decision.reason == REASON_TENANT_INACTIVE

    def test_missing_tenant_row_is_denied(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _seed_full(db)
        db.conn.execute("DELETE FROM account_tenant")
        db.conn.commit()
        _patch(monkeypatch, db)
        assert _check().reason == REASON_TENANT_INACTIVE

    def test_account_and_tenant_checked_before_membership(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """复核顺序：账号 → 租户 → 成员 → 能力。前置拒绝不靠成员行兜底。"""
        db = _db()
        _seed_identity(db, account_status="disabled")
        db.conn.commit()
        _patch(monkeypatch, db)
        # 账号停用 + 根本没有成员行 → 必须是 ACCOUNT_DISABLED（不是 MEMBERSHIP_MISSING）
        assert _check().reason == REASON_ACCOUNT_DISABLED

        db2 = _db()
        _seed_identity(db2, tenant_status="suspended")
        db2.conn.commit()
        _patch(monkeypatch, db2)
        # 账号 enabled、租户 suspended、没有成员行 → TENANT_INACTIVE
        assert _check().reason == REASON_TENANT_INACTIVE

    def test_disabling_account_after_initial_allow_takes_effect(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """先允许，随后停用账号 → 下一次复核立刻拒绝（不缓存判定）。"""
        db = _db()
        _seed_full(db)
        _patch(monkeypatch, db)
        assert _check().allowed is True

        db.conn.execute("UPDATE account_account SET status = 'disabled'")
        db.conn.commit()
        assert _check().reason == REASON_ACCOUNT_DISABLED

    def test_workspace_from_other_tenant_is_scope_missing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        _seed_member(db)
        _seed_capability(db)
        _seed_grant(db)
        _seed_workspace(db, tenant_id=OTHER_TENANT, workspace_id=WORKSPACE)
        db.conn.commit()
        _patch(monkeypatch, db)
        assert _check(workspace_id=WORKSPACE).reason == REASON_SCOPE_MISSING

    def test_archived_workspace_is_scope_missing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _seed_member(db)
        _seed_capability(db)
        _seed_grant(db)
        _seed_workspace(db, status="archived")
        db.conn.commit()
        _patch(monkeypatch, db)
        assert _check().reason == REASON_SCOPE_MISSING

    def test_unknown_workspace_is_scope_missing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _seed_member(db)
        _seed_capability(db)
        _seed_grant(db)
        db.conn.commit()
        _patch(monkeypatch, db)
        assert _check(workspace_id="wsp_missing").reason == REASON_SCOPE_MISSING

    def test_library_grant_missing_is_scope_missing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """有成员+能力+空间但**没有库授权** → 缺省拒绝（不把角色能力当万能权限）。"""
        db = _db()
        _seed_member(db)
        _seed_capability(db)
        _seed_workspace(db)
        db.conn.commit()
        _patch(monkeypatch, db)
        assert _check().reason == REASON_SCOPE_MISSING

    def test_library_grant_revoked_is_scope_missing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """撤库授权（删行）后立刻拒绝。"""
        db = _db()
        _seed_full(db)
        _patch(monkeypatch, db)
        assert _check().allowed is True

        db.conn.execute("DELETE FROM account_membership_scope")
        db.conn.commit()
        assert _check().reason == REASON_SCOPE_MISSING

    def test_expired_library_grant_is_scope_missing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _seed_member(db)
        _seed_capability(db)
        _seed_workspace(db)
        _seed_grant(db, expires_at=datetime.now(UTC) - timedelta(minutes=1))
        db.conn.commit()
        _patch(monkeypatch, db)
        assert _check().reason == REASON_SCOPE_MISSING

    def test_read_only_grant_is_not_enough_for_write_capability(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        _seed_member(db)
        _seed_capability(db)
        _seed_workspace(db)
        _seed_grant(db, actions='["read"]')
        db.conn.commit()
        _patch(monkeypatch, db)
        assert _check().reason == REASON_SCOPE_MISSING

    def test_grant_for_other_library_does_not_cover_target(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        _seed_member(db)
        _seed_capability(db)
        _seed_workspace(db)
        _seed_grant(db, resource_id="lib_other")
        db.conn.commit()
        _patch(monkeypatch, db)
        assert _check(library_id=LIBRARY).reason == REASON_SCOPE_MISSING

    def test_workspace_node_grant_does_not_imply_library_write(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``resource_type`` 不是 ``library`` 的授权（workspace/business_node）不隐含库写权。"""
        db = _db()
        _seed_member(db)
        _seed_capability(db)
        _seed_workspace(db)
        _seed_grant(db, resource_type="workspace", resource_id=WORKSPACE)
        db.conn.commit()
        _patch(monkeypatch, db)
        assert _check().reason == REASON_SCOPE_MISSING


# ---------------------------------------------------------------------------
# 只读保证
# ---------------------------------------------------------------------------


class TestReadOnly:
    def test_adapter_never_writes_any_table(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """除 SELECT 外无 INSERT/UPDATE/DELETE：``total_changes`` 不变，语句全是 SELECT。"""
        db = _db()
        _seed_full(db)
        _patch(monkeypatch, db)
        before = db.conn.total_changes

        # 覆盖有授权与多种拒绝分支（有些分支会多查一次表）
        _check()
        _check(account_id="acc_missing")
        _check(capability="publish")
        _check(library_id="lib_other")
        _check(workspace_id="wsp_missing")

        assert db.conn.total_changes == before
        executed = [sql for session in db.sessions for sql, _ in session.executed]
        assert executed, "应当真的查了库（不是空转）"
        for sql in executed:
            assert sql.lstrip().upper().startswith("SELECT"), sql

    def test_adapter_source_has_no_write_sql(self) -> None:
        import ast
        import re

        tree = ast.parse(inspect.getsource(ap_mod))
        literals = [
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
        for text in literals:
            assert not re.search(r"\b(INSERT\s+INTO|UPDATE|DELETE\s+FROM)\b", text, re.I), text
        # 只读适配器不应持有 commit/rollback 调用
        src = inspect.getsource(ap_mod)
        assert ".commit(" not in src
        assert ".rollback(" not in src
