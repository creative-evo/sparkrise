"""首个平台操作员 bootstrap 用例测试（`25` §20.2 I2 / §20.1 幂等）。

## 为什么用 sqlite 而不是 MySQL

`_sqlite_session.py` 把 ``db/ddl-DB-0*.sql`` 的列直接转成 sqlite 表结构，
所以这里跑的是**仓储里那份真实 SQL**：列名写错、``CAST(:x AS JSON)``
用法不对、漏了 NOT NULL 列，测试立刻红。真库联调另有一次性人工验证
（见交付报告），不在单测里跑。

## 替身的两个已知限制（不影响被测语义）

1. ``isolation_level=None``（自动提交）：``session.rollback()`` 撤不掉已执行
   的语句，所以「失败时同一 UoW 全量回滚」这条只能靠 MySQL 保证，
   这里测的是「失败要抛错且不写回执」。
2. 没有 FK 约束：跨表引用是否成立由真库校验。
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

import pytest

from sparkrise.common.contracts.errors import ConflictError, ValidationError
from sparkrise.modules.account.application.commands.bootstrap_operators import (
    ApprovalEvidence,
    BootstrapOperatorRequest,
    FirstOperatorBootstrapper,
    OperatorBinding,
)
from tests.unit._sqlite_session import SqliteDB

ISSUER = "https://idp.example.com/oidc"
TABLES = (
    "account_platform_operator",
    "account_security_audit",
    "account_idempotency_record",
    "account_configuration_version",
    "account_configuration_binding",
)


def _hash(label: str = "manifest-v1") -> str:
    return hashlib.sha256(label.encode()).hexdigest()


def _bindings() -> tuple[OperatorBinding, ...]:
    return (
        OperatorBinding(
            operator_id="op_alpha",
            oidc_issuer=ISSUER,
            oidc_subject="sub-alpha",
            display_name="Alpha",
            role_codes=("platform_admin",),
        ),
        OperatorBinding(
            operator_id="op_beta",
            oidc_issuer=ISSUER,
            oidc_subject="sub-beta",
            display_name="Beta",
            role_codes=("platform_admin",),
        ),
    )


def _request(
    *,
    digest: str | None = None,
    approvals: tuple[ApprovalEvidence, ...] | None = None,
    bindings: tuple[OperatorBinding, ...] | None = None,
    expires_in_minutes: int = 60,
) -> BootstrapOperatorRequest:
    signed = digest or _hash()
    if approvals is None:
        approvals = (
            ApprovalEvidence(
                approval_id="apr_alpha",
                approver_issuer=ISSUER,
                approver_subject="sub-alpha",
                digest=signed,
                identity_verified_by="apr_beta",
                verified_via="oidc_mfa",
            ),
            ApprovalEvidence(
                approval_id="apr_beta",
                approver_issuer=ISSUER,
                approver_subject="sub-beta",
                digest=signed,
                identity_verified_by="apr_alpha",
                verified_via="oidc_mfa",
            ),
        )
    return BootstrapOperatorRequest(
        environment="dev",
        seed_version="s0-test-1",
        release_id="rel-test-1",
        manifest_hash=signed,
        bindings=bindings or _bindings(),
        approvals=approvals,
        expires_at=datetime.now(UTC) + timedelta(minutes=expires_in_minutes),
    )


def _bootstrapper(db: SqliteDB) -> FirstOperatorBootstrapper:
    return FirstOperatorBootstrapper(db.session_factory())


def _db() -> SqliteDB:
    return SqliteDB(TABLES)


def _seed_guard(db: SqliteDB, *, pause_work: bool, pause_external: bool) -> None:
    db.seed(
        "account_configuration_version",
        config_version_id="cfgv_guard_1",
        owner_code="account",
        config_key="account.runtime_guard",
        scope_kind="platform",
        tenant_id=None,
        workspace_id=None,
        library_id=None,
        business_node_id=None,
        version_no=1,
        schema_version="runtime-guard.v1",
        document=(
            '{"pause_new_work": %s, "pause_new_external_effects": %s,'
            ' "blocked_actions": ["points.grant"]}'
            % ("true" if pause_work else "false",
               "true" if pause_external else "false")
        ),
        document_hash=b"\x00" * 32,
        status="sealed",
        created_by_actor_type="service",
        created_by_actor_id="ops-bootstrap",
        source_operation_id=None,
        sealed_at=datetime.now(UTC),
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
        revision=1,
    )
    db.seed(
        "account_configuration_binding",
        binding_id="cfgb_guard_1",
        owner_code="account",
        config_key="account.runtime_guard",
        scope_kind="platform",
        tenant_id=None,
        workspace_id=None,
        library_id=None,
        business_node_id=None,
        active_version_id="cfgv_guard_1",
        next_version_no=2,
        revision=1,
        activated_at=datetime.now(UTC),
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )


class TestPlan:
    async def test_empty_db_plans_two_creates(self) -> None:
        db = _db()
        planned = await _bootstrapper(db).plan(_request())
        assert planned["would_write"] == 2
        assert planned["existing_operator_count"] == 0
        assert planned["idempotency"] == "absent"
        assert [b["action"] for b in planned["bindings"]] == ["create", "create"]
        assert planned["conflicts"] == []

    async def test_plan_writes_nothing(self) -> None:
        db = _db()
        await _bootstrapper(db).plan(_request())
        assert db.count("account_platform_operator") == 0
        assert db.count("account_idempotency_record") == 0

    async def test_plan_flags_conflicting_identity(self) -> None:
        db = _db()
        db.seed(
            "account_platform_operator",
            operator_id="op_other",
            linked_account_id=None,
            oidc_issuer=ISSUER,
            oidc_subject="sub-alpha",
            display_name="Other",
            role_codes='["platform_admin"]',
            status="active",
            permission_version=1,
            last_login_at=None,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
            revision=1,
        )
        planned = await _bootstrapper(db).plan(_request())
        assert planned["conflicts"], "同身份已有另一个 operator_id 时必须报冲突"
        assert planned["bindings"][0]["action"] == "conflict"


class TestApply:
    async def test_apply_creates_two_operators_and_audit(self) -> None:
        db = _db()
        result = await _bootstrapper(db).apply(_request(), expected_hash=_hash())
        assert result["created_count"] == 2
        assert db.count("account_platform_operator") == 2
        row = db.fetch("account_platform_operator", operator_id="op_alpha")
        assert row["oidc_issuer"] == ISSUER
        assert row["oidc_subject"] == "sub-alpha"
        assert row["status"] == "active"
        assert int(row["permission_version"]) == 1
        # `last_login_at` 不能有值：这里没有登录，写值就是伪造 MFA 时间
        assert row["last_login_at"] is None
        audits = db.count("account_security_audit", target_type="platform_operator")
        assert audits == 2
        audit = db.fetch("account_security_audit", target_id="op_alpha")
        assert audit["actor_type"] == "service"
        assert audit["actor_id"] == "ops-bootstrap"
        assert audit["tenant_id"] is None

    async def test_apply_records_idempotency_receipt(self) -> None:
        db = _db()
        await _bootstrapper(db).apply(_request(), expected_hash=_hash())
        record = db.fetch("account_idempotency_record")
        assert record["status"] == "succeeded"
        assert record["scope_key"] == "platform"
        assert record["scope_kind"] == "platform"
        assert record["caller_service"] == "ops-bootstrap"
        assert record["operation"] == "bootstrap.operators.v1"
        assert b"op_alpha" in record["response_ref"].encode()

    async def test_same_key_same_hash_is_replay(self) -> None:
        db = _db()
        bootstrapper = _bootstrapper(db)
        await bootstrapper.apply(_request(), expected_hash=_hash())
        again = await bootstrapper.apply(_request(), expected_hash=_hash())
        assert again["result"] == "replayed"
        assert db.count("account_platform_operator") == 2
        assert db.count("account_security_audit") == 2, "回放不能再写审计"

    async def test_same_key_different_hash_is_conflict(self) -> None:
        db = _db()
        bootstrapper = _bootstrapper(db)
        first = _hash("v1")
        await bootstrapper.apply(_request(digest=first), expected_hash=first)
        other = _hash("v2")
        with pytest.raises(ConflictError) as excinfo:
            await bootstrapper.apply(_request(digest=other), expected_hash=other)
        assert "IDEMPOTENCY_KEY_HASH_MISMATCH" in str(excinfo.value.data.reason)
        assert db.count("account_platform_operator") == 2

    async def test_missing_approval_is_refused(self) -> None:
        """缺一份独立批准必须拒——不降级成单人批准。"""
        db = _db()
        request = _request()
        single = BootstrapOperatorRequest(
            environment=request.environment,
            seed_version=request.seed_version,
            release_id=request.release_id,
            manifest_hash=request.manifest_hash,
            bindings=request.bindings,
            approvals=request.approvals[:1],
            expires_at=request.expires_at,
        )
        with pytest.raises(ValidationError) as excinfo:
            await _bootstrapper(db).apply(single, expected_hash=_hash())
        assert "独立批准" in excinfo.value.message
        assert db.count("account_platform_operator") == 0

    async def test_approval_signed_other_hash_is_refused(self) -> None:
        db = _db()
        signed = _hash()
        request = _request(digest=signed)
        # 批准签的是旧 hash
        stale = tuple(
            ApprovalEvidence(
                approval_id=a.approval_id,
                approver_issuer=a.approver_issuer,
                approver_subject=a.approver_subject,
                digest=_hash("old"),
                identity_verified_by=a.identity_verified_by,
                verified_via=a.verified_via,
            )
            for a in request.approvals
        )
        with pytest.raises(ValidationError) as excinfo:
            await _bootstrapper(db).apply(
                BootstrapOperatorRequest(
                    environment=request.environment,
                    seed_version=request.seed_version,
                    release_id=request.release_id,
                    manifest_hash=request.manifest_hash,
                    bindings=request.bindings,
                    approvals=stale,
                    expires_at=request.expires_at,
                ),
                expected_hash=signed,
            )
        assert "签的 hash 不是本次 manifest" in excinfo.value.message

    async def test_pinned_hash_mismatch_is_refused(self) -> None:
        db = _db()
        with pytest.raises(ValidationError) as excinfo:
            await _bootstrapper(db).apply(_request(), expected_hash=_hash("pinned"))
        assert "不一致" in excinfo.value.message
        assert db.count("account_platform_operator") == 0

    async def test_empty_pinned_hash_is_refused(self) -> None:
        db = _db()
        with pytest.raises(ValidationError) as excinfo:
            await _bootstrapper(db).apply(_request(), expected_hash="")
        assert "--expect-hash" in excinfo.value.message

    async def test_expired_manifest_is_refused(self) -> None:
        db = _db()
        request = _request(expires_in_minutes=-5)
        with pytest.raises(ConflictError) as excinfo:
            await _bootstrapper(db).apply(request, expected_hash=_hash())
        assert "已过期" in excinfo.value.message
        assert db.count("account_platform_operator") == 0

    async def test_role_outside_platform_catalog_is_refused(self) -> None:
        db = _db()
        bad = (
            OperatorBinding(
                operator_id="op_alpha",
                oidc_issuer=ISSUER,
                oidc_subject="sub-alpha",
                display_name="Alpha",
                role_codes=("superuser",),
            ),
            _bindings()[1],
        )
        with pytest.raises(ValidationError) as excinfo:
            await _bootstrapper(db).apply(
                _request(bindings=bad), expected_hash=_hash()
            )
        assert "未注册平台岗位" in excinfo.value.message

    async def test_both_bindings_need_platform_admin(self) -> None:
        db = _db()
        bad = (
            OperatorBinding(
                operator_id="op_alpha",
                oidc_issuer=ISSUER,
                oidc_subject="sub-alpha",
                display_name="Alpha",
                role_codes=("platform_ops",),
            ),
            _bindings()[1],
        )
        with pytest.raises(ValidationError) as excinfo:
            await _bootstrapper(db).apply(
                _request(bindings=bad), expected_hash=_hash()
            )
        assert "platform_admin" in excinfo.value.message

    async def test_operator_id_taken_by_other_identity_is_conflict(self) -> None:
        """bootstrap 不覆盖既有身份（人员变更走 operator.* 双人审批）。"""
        db = _db()
        db.seed(
            "account_platform_operator",
            operator_id="op_alpha",
            linked_account_id=None,
            oidc_issuer=ISSUER,
            oidc_subject="sub-someone-else",
            display_name="Other",
            role_codes='["platform_admin"]',
            status="active",
            permission_version=1,
            last_login_at=None,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
            revision=1,
        )
        with pytest.raises(ConflictError) as excinfo:
            await _bootstrapper(db).apply(_request(), expected_hash=_hash())
        assert "已被另一身份占用" in excinfo.value.message

    async def test_identity_taken_by_other_operator_id_is_conflict(self) -> None:
        db = _db()
        db.seed(
            "account_platform_operator",
            operator_id="op_other",
            linked_account_id=None,
            oidc_issuer=ISSUER,
            oidc_subject="sub-alpha",
            display_name="Other",
            role_codes='["platform_admin"]',
            status="active",
            permission_version=1,
            last_login_at=None,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
            revision=1,
        )
        with pytest.raises(ConflictError) as excinfo:
            await _bootstrapper(db).apply(_request(), expected_hash=_hash())
        assert "同一身份不能有第二个 operator_id" in excinfo.value.message

    async def test_duplicate_identity_in_request_is_refused(self) -> None:
        db = _db()
        same = (
            _bindings()[0],
            OperatorBinding(
                operator_id="op_beta",
                oidc_issuer=ISSUER,
                oidc_subject="sub-alpha",
                display_name="Beta",
                role_codes=("platform_admin",),
            ),
        )
        with pytest.raises(ValidationError) as excinfo:
            await _bootstrapper(db).apply(
                _request(bindings=same), expected_hash=_hash()
            )
        assert "两个不同身份" in excinfo.value.message or "相同" in excinfo.value.message


class TestVerify:
    async def test_verify_passes_after_apply(self) -> None:
        db = _db()
        bootstrapper = _bootstrapper(db)
        await bootstrapper.apply(_request(), expected_hash=_hash())
        verified = await bootstrapper.verify(_request())
        assert verified["ok"] is True
        assert verified["failed"] == []
        # guard 未配置 → 按契约默认为关闭
        assert verified["guard"]["configured"] is False

    async def test_verify_fails_when_operator_missing(self) -> None:
        db = _db()
        verified = await _bootstrapper(db).verify(_request())
        assert verified["ok"] is False
        assert any("已落库" in c["check"] for c in verified["failed"])

    async def test_verify_fails_when_guard_released(self) -> None:
        db = _db()
        bootstrapper = _bootstrapper(db)
        await bootstrapper.apply(_request(), expected_hash=_hash())
        _seed_guard(db, pause_work=False, pause_external=True)
        verified = await bootstrapper.verify(_request())
        assert verified["ok"] is False
        assert any("guard" in c["check"] for c in verified["failed"])

    async def test_verify_passes_when_guard_sealed_paused(self) -> None:
        db = _db()
        bootstrapper = _bootstrapper(db)
        await bootstrapper.apply(_request(), expected_hash=_hash())
        _seed_guard(db, pause_work=True, pause_external=True)
        verified = await bootstrapper.verify(_request())
        assert verified["ok"] is True
        assert verified["guard"]["configured"] is True

    async def test_verify_writes_nothing(self) -> None:
        db = _db()
        bootstrapper = _bootstrapper(db)
        await bootstrapper.apply(_request(), expected_hash=_hash())
        before = db.count("account_security_audit")
        await bootstrapper.verify(_request())
        assert db.count("account_security_audit") == before

    async def test_verify_warns_that_console_steps_are_manual(self) -> None:
        """console 强认证/交叉批准必须人做，CLI 不能标 passed。"""
        db = _db()
        bootstrapper = _bootstrapper(db)
        await bootstrapper.apply(_request(), expected_hash=_hash())
        verified = await bootstrapper.verify(_request())
        joined = " ".join(verified["warnings"])
        assert "console" in joined
        assert "交叉批准" in joined
