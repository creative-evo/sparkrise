"""邀请仓储与时区工具测试。

真实环境 25 项验证已在 WL-130 完成；本文件固化关键断言。
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

import pytest

from sparkrise.common.db import ensure_utc, to_db_naive
from sparkrise.modules.account.infrastructure.persistence.invitation_repository import (
    DEFAULT_TTL,
    TOKEN_BYTES,
    InvitationRow,
    InvitationStatus,
    _hash_token_bytes,
    accept_invitation,
    recheck_inviter_authorization,
)


class TestUtcHelpers:
    """**回归测试**：MySQL DATETIME 无时区，必须显式补。

    WL-130 实测发现：``row.expires_at <= datetime.now(UTC)`` 在真实库上抛
    ``TypeError: can't compare offset-naive and offset-aware datetimes``。
    单测用内存对象（aware）时发现不了。
    """

    def test_naive_gets_utc(self) -> None:
        naive = datetime(2026, 12, 11, 10, 0, 0)
        out = ensure_utc(naive)
        assert out is not None
        assert out.tzinfo is not None
        assert out.utcoffset() == timedelta(0)

    def test_aware_unchanged(self) -> None:
        aware = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
        assert ensure_utc(aware) == aware

    def test_none_passthrough(self) -> None:
        assert ensure_utc(None) is None

    def test_to_db_naive_strips_tz(self) -> None:
        aware = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
        out = to_db_naive(aware)
        assert out.tzinfo is None
        assert out == datetime(2026, 12, 11, 10, 0, 0)

    def test_roundtrip(self) -> None:
        """写 naive → 读补 UTC，语义一致。"""
        original = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
        assert ensure_utc(to_db_naive(original)) == original

    def test_comparison_works_after_ensure(self) -> None:
        """补时区后可与 aware now 比较（原 bug 的复现）。"""
        naive_from_db = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1)
        # 不补时区会抛 TypeError
        with pytest.raises(TypeError):
            _ = naive_from_db <= datetime.now(UTC)  # type: ignore[operator]
        # 补了就能比
        assert ensure_utc(naive_from_db) <= datetime.now(UTC)


class TestTokenHashing:
    def test_hash_is_32_bytes(self) -> None:
        """`26` DBT-086：``token_hash BINARY(32)``。"""
        assert len(_hash_token_bytes("any-token")) == 32

    def test_hash_is_sha256(self) -> None:
        t = "test-token"
        assert _hash_token_bytes(t) == hashlib.sha256(t.encode()).digest()

    def test_deterministic(self) -> None:
        assert _hash_token_bytes("x") == _hash_token_bytes("x")

    def test_different_tokens_differ(self) -> None:
        assert _hash_token_bytes("a") != _hash_token_bytes("b")

    def test_token_entropy(self) -> None:
        """``secrets.token_urlsafe(32)`` 至少 40 字符。"""
        assert TOKEN_BYTES == 32


class TestDefaults:
    def test_ttl_72_hours(self) -> None:
        """`27` §5：默认 72 小时。"""
        assert DEFAULT_TTL == timedelta(hours=72)

    def test_four_statuses(self) -> None:
        assert {s.value for s in InvitationStatus} == {
            "pending", "accepted", "revoked", "expired"
        }


class TestAcceptanceRules:
    """用假 session/repo 验证 accept_invitation 的分支逻辑。"""

    def _row(self, **kw) -> InvitationRow:
        base = dict(
            invitation_id="inv_1",
            tenant_id="tnt_1",
            invitee_account_id=None,
            invitee_login_name="newuser",
            role_code="admin",
            scope_grants={},
            status="pending",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            accepted_account_id=None,
            accepted_membership_id=None,
            revision=1,
        )
        base.update(kw)
        return InvitationRow(**base)

    class _Account:
        def __init__(self, aid: str, name: str) -> None:
            self.account_id = aid
            self.account_name = name

    class _Repo:
        def __init__(self, row: InvitationRow | None) -> None:
            self.row = row
            self.created: list[tuple] = []

        async def get_by_token(self, session, token):  # noqa: ANN001
            return self.row

        async def create_membership(self, session, *, tenant_id, account_id, role_code):  # noqa: ANN001
            self.created.append((tenant_id, account_id, role_code))
            return "mem_new"

        async def consume(self, session, **kw):  # noqa: ANN001
            return True

    class _Session:
        async def execute(self, *a, **kw):  # noqa: ANN002, ANN003
            class R:
                rowcount = 1
                def scalar(self): return "active"
                def mappings(self): return self
                def first(self): return None
            return R()

    async def test_mismatched_account_rejected(self) -> None:
        """**不能凭链接把别人账号绑进团队**（`27` §5）。"""
        repo = self._Repo(self._row(invitee_login_name="target"))
        with pytest.raises(Exception, match="不属于当前账号"):
            await accept_invitation(
                self._Session(),
                token="t",
                authenticated_account=self._Account("a1", "other"),
                repo=repo,  # type: ignore[arg-type]
                recheck_inviter_allowed=_always_true,
            )

    async def test_case_insensitive_name_match(self) -> None:
        repo = self._Repo(self._row(invitee_login_name="newuser"))
        outcome, mid = await accept_invitation(
            self._Session(),
            token="t",
            authenticated_account=self._Account("a1", "NewUser"),
            repo=repo,  # type: ignore[arg-type]
            recheck_inviter_allowed=_always_true,
        )
        assert outcome.value == "accepted"
        assert mid == "mem_new"

    async def test_expired_rejected(self) -> None:
        repo = self._Repo(
            self._row(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        with pytest.raises(Exception, match="过期"):
            await accept_invitation(
                self._Session(), token="t",
                authenticated_account=self._Account("a1", "newuser"),
                repo=repo,  # type: ignore[arg-type]
                recheck_inviter_allowed=_always_true,
            )

    async def test_revoked_rejected(self) -> None:
        repo = self._Repo(self._row(status="revoked"))
        with pytest.raises(Exception, match="撤销"):
            await accept_invitation(
                self._Session(), token="t",
                authenticated_account=self._Account("a1", "newuser"),
                repo=repo,  # type: ignore[arg-type]
                recheck_inviter_allowed=_always_true,
            )

    async def test_already_accepted_same_account_idempotent(self) -> None:
        repo = self._Repo(
            self._row(status="accepted", accepted_account_id="a1",
                      accepted_membership_id="mem_old")
        )
        outcome, mid = await accept_invitation(
            self._Session(), token="t",
            authenticated_account=self._Account("a1", "newuser"),
            repo=repo,  # type: ignore[arg-type]
            recheck_inviter_allowed=_always_true,
        )
        assert outcome.value == "already_accepted"
        assert mid == "mem_old"

    async def test_already_accepted_other_account_conflict(self) -> None:
        repo = self._Repo(
            self._row(status="accepted", accepted_account_id="other_acc")
        )
        with pytest.raises(Exception, match="其他人"):
            await accept_invitation(
                self._Session(), token="t",
                authenticated_account=self._Account("a1", "newuser"),
                repo=repo,  # type: ignore[arg-type]
                recheck_inviter_allowed=_always_true,
            )

    async def test_inviter_lost_auth_rejected(self) -> None:
        repo = self._Repo(self._row())

        async def _deny(session, row):  # noqa: ANN001
            return False

        with pytest.raises(Exception, match="邀请人已无授权"):
            await accept_invitation(
                self._Session(), token="t",
                authenticated_account=self._Account("a1", "newuser"),
                repo=repo,  # type: ignore[arg-type]
                recheck_inviter_allowed=_deny,
            )

    async def test_missing_token_404(self) -> None:
        repo = self._Repo(None)
        with pytest.raises(Exception):
            await accept_invitation(
                self._Session(), token="nope",
                authenticated_account=self._Account("a1", "newuser"),
                repo=repo,  # type: ignore[arg-type]
                recheck_inviter_allowed=_always_true,
            )


class TestRecheckIsReal:
    """`recheck_inviter_authorization` **不能是 return True 的假实现**。"""

    def test_not_trivial_stub(self) -> None:
        import inspect

        src = inspect.getsource(recheck_inviter_authorization)
        # 必须真的查租户状态
        assert "account_tenant" in src
        assert "status" in src
        # 必须查邀请人成员关系
        assert "account_membership" in src
        # 必须查能力
        assert "account_role_capability" in src
        assert "account_manage" in src
        # 不能只 return True
        body_lines = [
            ln.strip() for ln in src.splitlines()
            if ln.strip() and not ln.strip().startswith(("#", '"', "'"))
        ]
        assert body_lines != ["return True"]

    def test_checks_tenant_active(self) -> None:
        import inspect

        src = inspect.getsource(recheck_inviter_authorization)
        assert '"active"' in src or "'active'" in src


async def _always_true(session, row):  # noqa: ANN001
    return True


class TestClaimGrantSeeding:
    """邀请领取补种库级授权（批次 2 D1/D2/D3）。"""

    async def test_seeds_only_enabled_libraries(self, monkeypatch) -> None:  # noqa: ANN001
        from sparkrise.modules.account.api.routes import invitations
        from sparkrise.modules.account.application.ports.library_provisioning import (
            LibraryScopeView,
        )
        from sparkrise.modules.account.infrastructure.adapters.asset_library_provisioner import (
            AssetLibraryProvisioner,
        )

        from ._sqlite_session import SqliteDB

        db = SqliteDB(("account_membership", "account_membership_scope"))
        try:
            db.seed(
                "account_membership",
                membership_id="mem_1",
                tenant_id="ten_x",
                account_id="acc_1",
                role_code="admin",
                status="active",
                permission_version=1,
                revision=1,
                created_at="2026-12-12T00:00:00",
                updated_at="2026-12-12T00:00:00",
            )

            async def fake_list(self, *, tenant_id):  # noqa: ANN001
                assert tenant_id == "ten_x"
                return [
                    LibraryScopeView("lib_1", "wsp_1", "enabled", 1),
                    LibraryScopeView("lib_2", "wsp_1", "disabled", 1),
                ]

            monkeypatch.setattr(
                AssetLibraryProvisioner, "list_tenant_libraries", fake_list
            )

            class _State:
                engine = object()

            async with db.session_factory()() as s:
                await invitations._seed_library_grants_for_claim(
                    s, state=_State(), tenant_id="ten_x", membership_id="mem_1"
                )
                await s.commit()
            assert db.count("account_membership_scope", resource_id="lib_1") == 1
            assert db.count("account_membership_scope", resource_id="lib_2") == 0
            import json

            row = db.fetch("account_membership_scope", resource_id="lib_1")
            assert row is not None
            assert set(json.loads(row["actions"])) == {"read", "write"}
        finally:
            db.close()

    async def test_auto_library_grant_coexists_with_explicit_node_grant(self) -> None:
        """显式 business_node grant 与自动库级 grant 并存（D2）。"""
        from sparkrise.modules.account.api.routes import invitations

        from ._sqlite_session import SqliteDB

        db = SqliteDB(("account_membership_scope",))
        try:
            async with db.session_factory()() as s:
                await invitations._apply_scope_grants(
                    s,
                    tenant_id="ten_x",
                    membership_id="mem_1",
                    scope_grants={
                        "grants": [
                            {
                                "resource_type": "business_node",
                                "resource_id": "node_1",
                                "actions": ["write"],
                            }
                        ]
                    },
                )
                await s.commit()
            assert db.count("account_membership_scope", resource_type="business_node") == 1
        finally:
            db.close()

    def test_existing_account_branch_applies_declared_grants(self) -> None:
        """既有账号领取分支也必须落邀请声明的 grants（此前漏调）。"""
        import inspect

        from sparkrise.modules.account.api.routes import invitations

        src = inspect.getsource(invitations.claim_invitation)
        # 既有账号分支：accept_invitation 之后紧跟 _apply_scope_grants
        idx = src.index("accept_invitation(")
        tail = src[idx:]
        assert "_apply_scope_grants(" in tail.split("新账号")[0]
