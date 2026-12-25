"""C3：plan 侧 ``SuggestionApplyPort``（`IN-07` 应用建议）的真表测试。

## 守的是什么

| 缺陷 | 症状 | 守它的用例 |
| --- | --- | --- |
| 用户看到「已应用」但计划没变 | 只回 202，没有真实写入 | ``TestApplyPositive`` |
| 重投把 revision 加两次 | 至少一次投递变成多次生效 | ``TestIdempotency`` |
| 同 command_id 异 payload 覆盖原回执 | 用旧回执回新请求 | ``TestIdempotency.test_same_command_id_different_payload`` |
| 持锁等 account / 撤权后仍写入 | 死锁 + 越权写 | ``TestRejections`` / ``TestBoundary`` |
| 写非法模块名 destination | 事件必转 dead | ``TestApplyPositive.test_no_outbox_event_is_written`` |
| 跨模块 SQL / 共享 Session | 架构越界 | ``TestBoundary`` |
| 同 command_id 换个库/空间二次生效（P1-2） | 一个命令改两份计划 | ``TestIdempotency.test_same_command_id_in_other_library`` / ``..._other_workspace`` |
| 并发同 event 撞唯一键 500（P1-2） | 重投直接 5xx | ``TestIdempotency.test_unique_race_*`` |
| 停用账号/停租后仍能写（P1-1） | 在途命令越权写 | ``TestRejections.test_disabled_account_after_precheck_is_forbidden`` |

表结构来自 ``db/ddl-DB-0*.sql``（经 ``_sqlite_session.SqliteDB`` 转换）。
``session_scope`` 被替换为共享同一 sqlite 连接的**显式事务**工厂（与
``test_cross_module_ports.py`` 同做法），回滚断言才成立。

变异验证（把修复改回去用例应变红，2026-12-21 实测）：
- 去掉 ``apply_suggestion`` 的写权闸门（``if False:``）→
  ``test_revoked_after_precheck_is_still_forbidden`` 红
- 去掉 ``_check_target`` 的 status 复核 → ``test_non_applicable_status_is_rejected`` 红
- 去掉 Inbox ``payload_hash`` 比对 → ``test_same_command_id_different_payload`` 红
- Inbox 去重退回库级 scope（kwargs 补回 workspace_id/library_id）→
  ``test_same_command_id_in_other_library_is_conflict_not_second_apply`` 红
- ``_begin_or_existing`` 不捕唯一键冲突 → ``test_unique_race_with_processed_receipt_becomes_replayed`` 红
- 只去掉 ``_check_target`` 的 revision 复核**不会**变红：写入 SQL 自带
  ``AND revision = :rev`` + rowcount 校验（双保险），前置复核只是更早、更精确地回
  ``plan_revision_conflict``；两条路径共用同一 outcome，故用行为断言守。
"""

from __future__ import annotations

import asyncio
import ast
import dataclasses
import inspect
import json
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest

from sparkrise.modules.account.application.ports.authorization import (
    REASON_CAPABILITY_MISSING,
    REASON_OK,
    REASON_SCOPE_MISSING,
    AuthorizationDecision,
    AuthorizationPort,
)
from sparkrise.modules.account.infrastructure.adapters import authorization_port as authz_mod
from sparkrise.modules.account.infrastructure.adapters.authorization_port import (
    AccountAuthorizationAdapter,
)
from sparkrise.modules.plan.application.ports.suggestion_apply import (
    CONSUMER_NAME,
    SOURCE_SERVICE,
    SUCCESS_OUTCOMES,
    SUGGESTION_APPLY_OUTCOMES,
    SuggestionApplyCommand,
    SuggestionApplyPort,
    SuggestionApplyReceipt,
    canonical_payload,
    stable_event_id,
)
from sparkrise.modules.plan.infrastructure.adapters import suggestion_apply as sa_mod
from sparkrise.modules.plan.infrastructure.adapters.suggestion_apply import (
    PlanSuggestionApplyAdapter,
)
from sparkrise.modules.plan.infrastructure.persistence import repositories as plan_repo_mod
from sparkrise.common.outbox import payload_hash

from tests.unit._sqlite_session import SqliteDB, SqliteSession

TENANT = "t1"
WORKSPACE = "wsp_1"
LIBRARY = "lib_1"
NODE = "node_1"
ACCOUNT = "acc_1"
PLAN = "pln_1"
OTHER_PLAN = "pln_2"
NOW = "2026-12-12T00:00:00"

ACCOUNT_TABLES = (
    "account_account",
    "account_tenant",
    "account_membership",
    "account_role_capability",
    "account_workspace",
    "account_membership_scope",
)
PLAN_TABLES = ("plan_plan", "plan_inbox_receipt", "plan_outbox_event")
TABLES = PLAN_TABLES + ACCOUNT_TABLES


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


def _db(*tables: str) -> SqliteDB:
    """建库。**显式事务模式**，否则「回滚后不落库」的断言不成立。"""
    db = SqliteDB(tables or TABLES)
    db.conn.isolation_level = ""
    db.conn.create_function("GREATEST", -1, lambda *xs: max(xs))
    db.conn.commit()
    return db


def _factory(db: SqliteDB):
    """``session_scope(engine)`` 替身：共享同一连接；异常时回滚（同生产语义）。"""

    @asynccontextmanager
    async def _cm():
        session = SqliteSession(db.conn)
        db.sessions.append(session)
        try:
            yield session
        except Exception:
            await session.rollback()
            raise

    def _scope(_engine):
        return _cm()

    return _scope


def _patch(monkeypatch: pytest.MonkeyPatch, db: SqliteDB) -> None:
    factory = _factory(db)
    monkeypatch.setattr(sa_mod, "session_scope", factory, raising=True)
    monkeypatch.setattr(authz_mod, "session_scope", factory, raising=True)


def _run(coro):
    return asyncio.run(coro)


def _adapter(db: SqliteDB, *, authz: Any | None = None) -> PlanSuggestionApplyAdapter:
    real_authz = authz if authz is not None else AccountAuthorizationAdapter(object())
    return PlanSuggestionApplyAdapter(object(), authz=real_authz)


def _cmd(**over: Any) -> SuggestionApplyCommand:
    base: dict[str, Any] = dict(
        tenant_id=TENANT,
        workspace_id=WORKSPACE,
        library_id=LIBRARY,
        business_node_id=NODE,
        actor_account_id=ACCOUNT,
        suggestion_id="sug_1",
        suggestion_revision=2,
        report_id="rep_1",
        report_revision=5,
        source_report_hash="a" * 64,
        target_plan_id=PLAN,
        target_plan_revision=3,
        command_id="cmd-apply-1",
        run_id="run_1",
        trace_id="trace_1",
    )
    base.update(over)
    return SuggestionApplyCommand(**base)


def _seed_identity(
    db: SqliteDB,
    *,
    account_status: str = "enabled",
    tenant_status: str = "active",
) -> None:
    """账号 + 租户父行（P1-1：授权复核会看启用态）。"""
    db.seed(
        "account_tenant",
        tenant_id=TENANT,
        name="租户 t1",
        status=tenant_status,
        settings_version=1,
        revision=1,
        created_at=NOW,
        updated_at=NOW,
    )
    db.seed(
        "account_account",
        account_id=ACCOUNT,
        account_name="acc_1@example.com",
        password_hash="$argon2id$fake",
        status=account_status,
        credential_version=1,
        revision=1,
        created_at=NOW,
        updated_at=NOW,
    )


def _seed_account(
    db: SqliteDB,
    *,
    capability_allowed: int = 1,
    grant: bool = True,
    grant_actions: str = '["read", "write"]',
    member_status: str = "active",
    account_status: str = "enabled",
    tenant_status: str = "active",
) -> None:
    """启用账号 + 活跃租户 + 活跃成员 planner（含 plan_manage）+ 活跃空间 + 库写授权。"""
    _seed_identity(db, account_status=account_status, tenant_status=tenant_status)
    db.seed(
        "account_membership",
        membership_id="mem_1",
        tenant_id=TENANT,
        account_id=ACCOUNT,
        role_code="planner",
        status=member_status,
        permission_version=1,
        revision=1,
        created_at=NOW,
        updated_at=NOW,
    )
    db.seed(
        "account_role_capability",
        role_capability_id="rc_1",
        tenant_id=TENANT,
        role="planner",
        capability="plan_manage",
        allowed=capability_allowed,
        revision=1,
        created_at=NOW,
        updated_at=NOW,
    )
    db.seed(
        "account_workspace",
        workspace_id=WORKSPACE,
        tenant_id=TENANT,
        name="主工作空间",
        status="active",
        revision=1,
        created_at=NOW,
        updated_at=NOW,
    )
    if grant:
        db.seed(
            "account_membership_scope",
            grant_id="grant_1",
            tenant_id=TENANT,
            membership_id="mem_1",
            resource_type="library",
            resource_id=LIBRARY,
            actions=grant_actions,
            include_descendants=0,
            revision=1,
            created_at=NOW,
            updated_at=NOW,
        )


def _seed_plan(
    db: SqliteDB,
    *,
    plan_id: str = PLAN,
    revision: int = 3,
    status: str = "draft",
    tenant_id: str = TENANT,
    workspace_id: str = WORKSPACE,
    library_id: str = LIBRARY,
    node_id: str = NODE,
    deleted_at: str | None = None,
    suggestion_id: str | None = None,
) -> None:
    db.seed(
        "plan_plan",
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        plan_id=plan_id,
        library_id=library_id,
        product_stage="launch",
        audience="目标人群",
        scenes="[]",
        selling_points="[]",
        content_style="{}",
        platforms="[]",
        plan_period="2026Q1",
        status=status,
        priority_products="[]",
        custom_fields="{}",
        knowledge_ids="[]",
        suggestion_id=suggestion_id,
        created_at=NOW,
        updated_at=NOW,
        revision=revision,
        model_snapshot="{}",
        last_run_version=1,
        input_snapshot="{}",
        deleted_at=deleted_at,
        business_node_id=node_id,
    )


def _seed_all(db: SqliteDB, **plan_over: Any) -> None:
    _seed_account(db)
    _seed_plan(db, **plan_over)
    db.conn.commit()


def _plan(db: SqliteDB, plan_id: str = PLAN, *, tenant_id: str = TENANT) -> dict[str, Any]:
    row = db.fetch("plan_plan", tenant_id=tenant_id, plan_id=plan_id)
    assert row is not None
    return row


class _RecordingAuthz:
    """可控的授权桩：记录入参，返回预设 decision（用于证明调用顺序/异常上抛）。"""

    def __init__(self, decision: AuthorizationDecision | None = None, *, boom: Exception | None = None) -> None:
        self.decision = decision or AuthorizationDecision(allowed=True, reason=REASON_OK)
        self.boom = boom
        self.calls: list[dict[str, Any]] = []

    async def assert_capability(self, **kwargs: Any) -> AuthorizationDecision:
        self.calls.append(kwargs)
        if self.boom is not None:
            raise self.boom
        return self.decision


# ---------------------------------------------------------------------------
# 契约形状
# ---------------------------------------------------------------------------


class TestContract:
    def test_command_and_receipt_are_frozen(self) -> None:
        command = _cmd()
        with pytest.raises(dataclasses.FrozenInstanceError):
            command.target_plan_id = "x"  # type: ignore[misc]
        receipt = SuggestionApplyReceipt(outcome="applied")
        with pytest.raises(dataclasses.FrozenInstanceError):
            receipt.outcome = "replayed"  # type: ignore[misc]

    def test_outcome_vocabulary_is_frozen(self) -> None:
        assert SUGGESTION_APPLY_OUTCOMES == {
            "applied",
            "replayed",
            "plan_not_found",
            "plan_revision_conflict",
            "plan_state_conflict",
            "forbidden",
            "duplicate_conflict",
        }
        assert SUCCESS_OUTCOMES == {"applied", "replayed"}

    def test_adapter_satisfies_protocol_and_takes_no_session(self) -> None:
        adapter = PlanSuggestionApplyAdapter(object(), authz=_RecordingAuthz())
        assert isinstance(adapter, SuggestionApplyPort)
        assert set(inspect.signature(PlanSuggestionApplyAdapter.__init__).parameters) == {
            "self",
            "engine",
            "authz",
        }
        for name in ("precheck_apply", "apply_suggestion"):
            params = set(inspect.signature(getattr(PlanSuggestionApplyAdapter, name)).parameters)
            assert params == {"self", "command"}, f"{name} 不得接收外部 Session"

    def test_stable_event_id_is_deterministic_and_bounded(self) -> None:
        assert stable_event_id("cmd-1") == stable_event_id("cmd-1")
        assert stable_event_id("cmd-1") != stable_event_id("cmd-2")
        long_id = "c" * 400
        event_id = stable_event_id(long_id)
        assert len(event_id) <= 150
        assert event_id == stable_event_id(long_id)
        assert event_id != stable_event_id("c" * 399 + "d")

    def test_canonical_payload_ignores_trace_id(self) -> None:
        """``trace_id`` 每次投递都可能不同，不得进 payload_hash（否则重投被判异 hash）。"""
        a = canonical_payload(_cmd(trace_id="trace-a"))
        b = canonical_payload(_cmd(trace_id="trace-b"))
        assert a == b
        assert "trace_id" not in a
        assert payload_hash(a) == payload_hash(b)
        # 其他命令身份字段变了，hash 必须变
        assert payload_hash(a) != payload_hash(canonical_payload(_cmd(target_plan_revision=4)))


# ---------------------------------------------------------------------------
# 只读预检
# ---------------------------------------------------------------------------


class TestPrecheck:
    def test_precheck_success_writes_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _seed_all(db)
        _patch(monkeypatch, db)
        before = db.conn.total_changes

        receipt = _run(_adapter(db).precheck_apply(_cmd()))

        assert receipt.outcome in SUCCESS_OUTCOMES
        assert receipt.outcome == "applied"
        assert receipt.plan_id == PLAN
        # 预检未写库：不得给出「新版本」或「已应用 ID」
        assert receipt.plan_revision_after is None
        assert receipt.applied_plan_id is None
        assert receipt.error_code is None
        assert db.conn.total_changes == before
        assert db.count("plan_inbox_receipt") == 0
        assert db.count("plan_outbox_event") == 0
        assert _plan(db)["revision"] == 3
        assert _plan(db)["suggestion_id"] is None

    def test_precheck_reports_safe_failures(self, monkeypatch: pytest.MonkeyPatch) -> None:
        cases = [
            ({"revision": 4}, "plan_revision_conflict", "E0009"),
            ({"status": "confirmed"}, "plan_state_conflict", "E0005"),
            ({"status": "archived"}, "plan_state_conflict", "E0005"),
            ({"deleted_at": NOW}, "plan_not_found", "E0004"),
            ({"library_id": "lib_other"}, "plan_not_found", "E0004"),
            ({"node_id": "node_other"}, "plan_not_found", "E0004"),
            ({"workspace_id": "wsp_other"}, "plan_not_found", "E0004"),
            ({"plan_id": "pln_missing"}, "plan_not_found", "E0004"),
        ]
        for plan_over, outcome, code in cases:
            db = _db()
            _seed_account(db)
            _seed_plan(db, **plan_over)
            db.conn.commit()
            _patch(monkeypatch, db)

            receipt = _run(_adapter(db).precheck_apply(_cmd()))

            assert receipt.outcome == outcome, plan_over
            assert receipt.error_code == code, plan_over
            assert db.count("plan_inbox_receipt") == 0
            assert db.count("plan_outbox_event") == 0

    def test_precheck_checks_current_capability(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _seed_account(db, capability_allowed=0)
        _seed_plan(db)
        db.conn.commit()
        _patch(monkeypatch, db)

        receipt = _run(_adapter(db).precheck_apply(_cmd()))

        assert receipt.outcome == "forbidden"
        assert receipt.error_code == "E0003"
        assert receipt.plan_id is None


# ---------------------------------------------------------------------------
# 正向写入
# ---------------------------------------------------------------------------


class TestApplyPositive:
    def test_apply_updates_plan_and_writes_inbox_once(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        _seed_all(db)
        _patch(monkeypatch, db)

        receipt = _run(_adapter(db).apply_suggestion(_cmd()))

        assert receipt.outcome == "applied"
        assert receipt.plan_id == PLAN
        assert receipt.plan_revision_after == 4
        assert receipt.applied_plan_id == PLAN
        assert receipt.error_code is None

        plan = _plan(db)
        assert plan["revision"] == 4
        assert plan["suggestion_id"] == "sug_1"
        # 只写这三列：状态/删除标记/其它字段不动
        assert plan["status"] == "draft"
        assert plan["deleted_at"] is None
        assert plan["last_run_version"] == 1

        assert db.count("plan_inbox_receipt") == 1
        rcp = db.fetch("plan_inbox_receipt", event_id=stable_event_id("cmd-apply-1"))
        assert rcp is not None
        assert rcp["status"] == "processed"
        assert rcp["source_service"] == SOURCE_SERVICE
        assert rcp["consumer_name"] == CONSUMER_NAME
        assert rcp["tenant_id"] == TENANT
        # 去重键是**租户级**（P1-2）：同租户换库/换空间仍命中同一收据
        assert rcp["scope_kind"] == "tenant"
        assert rcp["scope_key"] == TENANT
        stored = json.loads(rcp["result_ref"])
        assert stored["outcome"] == "applied"
        assert stored["plan_id"] == PLAN
        assert stored["plan_revision_after"] == 4
        # 回执里只有安全字段（不含 SQL/堆栈/报告正文）
        assert set(stored) == {
            "outcome",
            "plan_id",
            "plan_revision_after",
            "applied_plan_id",
            "error_code",
            "detail",
        }

    def test_ready_plan_is_also_applicable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _seed_all(db, status="ready")
        _patch(monkeypatch, db)
        receipt = _run(_adapter(db).apply_suggestion(_cmd()))
        assert receipt.outcome == "applied"
        assert _plan(db)["revision"] == 4
        assert _plan(db)["status"] == "ready"

    def test_no_outbox_event_is_written(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """本仓没有「建议已应用」的注册任务名：不得写模块名 destination 的毒事件。"""
        db = _db()
        _seed_all(db)
        _patch(monkeypatch, db)
        _run(_adapter(db).apply_suggestion(_cmd()))
        assert db.count("plan_outbox_event") == 0

    def test_other_plan_and_account_tables_untouched(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        _seed_all(db)
        _seed_plan(db, plan_id=OTHER_PLAN, revision=7)
        db.conn.commit()
        _patch(monkeypatch, db)
        account_before = {
            t: db.count(t) for t in ACCOUNT_TABLES
        }

        _run(_adapter(db).apply_suggestion(_cmd()))

        other = _plan(db, OTHER_PLAN)
        assert other["revision"] == 7 and other["suggestion_id"] is None
        # plan 只经 AuthorizationPort 读 account，不写 account 表
        assert {t: db.count(t) for t in ACCOUNT_TABLES} == account_before


# ---------------------------------------------------------------------------
# 幂等 / 重投 / 异 hash / failed 重试
# ---------------------------------------------------------------------------


class TestIdempotency:
    def test_retry_same_command_replays_without_second_write(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        _seed_all(db)
        _patch(monkeypatch, db)
        adapter = _adapter(db)

        first = _run(adapter.apply_suggestion(_cmd()))
        second = _run(adapter.apply_suggestion(_cmd()))
        third = _run(adapter.apply_suggestion(_cmd(trace_id="trace-retry-2")))

        assert first.outcome == "applied"
        assert second.outcome == "replayed"
        assert third.outcome == "replayed"
        for replayed in (second, third):
            assert replayed.plan_id == PLAN
            assert replayed.plan_revision_after == 4
            assert replayed.applied_plan_id == PLAN
            assert replayed.error_code is None
        # 只生效一次
        assert _plan(db)["revision"] == 4
        assert _plan(db)["suggestion_id"] == "sug_1"
        assert db.count("plan_inbox_receipt") == 1
        assert db.count("plan_outbox_event") == 0

    def test_same_command_id_different_payload_is_conflict_and_keeps_original(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        _seed_all(db)
        _patch(monkeypatch, db)
        adapter = _adapter(db)

        first = _run(adapter.apply_suggestion(_cmd()))
        assert first.outcome == "applied"
        before_plan = _plan(db)
        before_ref = db.fetch("plan_inbox_receipt", event_id=stable_event_id("cmd-apply-1"))["result_ref"]

        # 同 command_id、不同载荷（换建议 / 换目标版本）
        conflict = _run(adapter.apply_suggestion(_cmd(suggestion_id="sug_other")))
        conflict2 = _run(adapter.apply_suggestion(_cmd(target_plan_revision=4)))

        for receipt in (conflict, conflict2):
            assert receipt.outcome == "duplicate_conflict"
            assert receipt.error_code == "E0010"
            assert receipt.plan_id is None
            assert receipt.plan_revision_after is None

        # 不覆盖、不二次生效
        after_plan = _plan(db)
        assert after_plan["revision"] == before_plan["revision"] == 4
        assert after_plan["suggestion_id"] == "sug_1"
        assert db.count("plan_inbox_receipt") == 1
        assert (
            db.fetch("plan_inbox_receipt", event_id=stable_event_id("cmd-apply-1"))["result_ref"]
            == before_ref
        )

    def test_rejected_attempt_leaves_no_receipt_and_can_be_retried(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """被拒（版本冲突）不落收据：修正后的同 command 重投可以真的应用。"""
        db = _db()
        _seed_account(db)
        _seed_plan(db, revision=4)
        db.conn.commit()
        _patch(monkeypatch, db)
        adapter = _adapter(db)

        rejected = _run(adapter.apply_suggestion(_cmd(target_plan_revision=3)))
        assert rejected.outcome == "plan_revision_conflict"
        assert rejected.error_code == "E0009"
        assert db.count("plan_inbox_receipt") == 0
        assert _plan(db)["revision"] == 4
        assert _plan(db)["suggestion_id"] is None

        applied = _run(adapter.apply_suggestion(_cmd(target_plan_revision=4)))
        assert applied.outcome == "applied"
        assert applied.plan_revision_after == 5
        assert _plan(db)["revision"] == 5
        assert db.count("plan_inbox_receipt") == 1

    def _seed_receipt(
        self,
        db: SqliteDB,
        *,
        command: SuggestionApplyCommand,
        status: str,
        receipt_id: str = "rcp_seed",
        result_ref: str | None = None,
        hash_override: bytes | None = None,
    ) -> None:
        db.seed(
            "plan_inbox_receipt",
            receipt_id=receipt_id,
            tenant_id=TENANT,
            consumer_name=CONSUMER_NAME,
            event_id=stable_event_id(command.command_id),
            source_service=SOURCE_SERVICE,
            payload_hash=hash_override or payload_hash(canonical_payload(command)),
            status=status,
            result_ref=result_ref,
            processed_at=NOW if status in {"processed", "failed"} else None,
            created_at=NOW,
            updated_at=NOW,
            revision=1,
            scope_kind="tenant",
            scope_key=TENANT,
        )
        db.conn.commit()

    def test_failed_receipt_allows_retry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _seed_all(db)
        command = _cmd()
        self._seed_receipt(db, command=command, status="failed", receipt_id="rcp_failed")
        _patch(monkeypatch, db)

        receipt = _run(_adapter(db).apply_suggestion(command))

        assert receipt.outcome == "applied"
        assert receipt.plan_revision_after == 4
        assert _plan(db)["revision"] == 4
        assert db.count("plan_inbox_receipt") == 1
        row = db.fetch("plan_inbox_receipt", event_id=stable_event_id(command.command_id))
        assert row is not None and row["status"] == "processed"

    def test_failed_receipt_with_different_hash_is_not_retried(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        _seed_all(db)
        command = _cmd()
        self._seed_receipt(
            db,
            command=command,
            status="failed",
            receipt_id="rcp_failed",
            hash_override=b"\x00" * 32,
        )
        _patch(monkeypatch, db)

        receipt = _run(_adapter(db).apply_suggestion(command))

        assert receipt.outcome == "duplicate_conflict"
        assert _plan(db)["revision"] == 3
        assert _plan(db)["suggestion_id"] is None

    def test_inflight_received_receipt_is_not_reapplied(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        _seed_all(db)
        command = _cmd()
        self._seed_receipt(db, command=command, status="received", receipt_id="rcp_inflight")
        _patch(monkeypatch, db)

        receipt = _run(_adapter(db).apply_suggestion(command))

        assert receipt.outcome == "duplicate_conflict"
        assert _plan(db)["revision"] == 3
        assert _plan(db)["suggestion_id"] is None

    # ---- P1-2：同 command_id 换库 / 换工作空间也必须命中原收据（不二次生效） ----

    def _add_grant(self, db: SqliteDB, *, library_id: str, grant_id: str) -> None:
        db.seed(
            "account_membership_scope",
            grant_id=grant_id,
            tenant_id=TENANT,
            membership_id="mem_1",
            resource_type="library",
            resource_id=library_id,
            actions='["read", "write"]',
            include_descendants=0,
            revision=1,
            created_at=NOW,
            updated_at=NOW,
        )

    def test_same_command_id_in_other_library_is_conflict_not_second_apply(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """收据不再按 library 分 scope：换库同 command_id 命中租户级原收据。"""
        db = _db()
        _seed_account(db)
        self._add_grant(db, library_id="lib_2", grant_id="grant_2")
        _seed_plan(db)
        _seed_plan(db, plan_id=OTHER_PLAN, library_id="lib_2")
        db.conn.commit()
        _patch(monkeypatch, db)
        adapter = _adapter(db)

        first = _run(adapter.apply_suggestion(_cmd()))
        assert first.outcome == "applied"
        ref_before = db.fetch("plan_inbox_receipt", event_id=stable_event_id("cmd-apply-1"))["result_ref"]

        # 同 command_id，换库 + 换目标计划（授权本身是够的：lib_2 有写授权）
        second = _run(
            adapter.apply_suggestion(_cmd(library_id="lib_2", target_plan_id=OTHER_PLAN))
        )

        assert second.outcome == "duplicate_conflict"
        assert second.error_code == "E0010"
        assert second.plan_id is None
        # 第二份计划没被改、没有第二条收据、原回执没被覆盖
        other = _plan(db, OTHER_PLAN)
        assert other["revision"] == 3
        assert other["suggestion_id"] is None
        assert db.count("plan_inbox_receipt") == 1
        assert (
            db.fetch("plan_inbox_receipt", event_id=stable_event_id("cmd-apply-1"))["result_ref"]
            == ref_before
        )

    def test_same_command_id_in_other_workspace_is_conflict_not_second_apply(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """换工作空间同理：同 command_id 不得在另一空间的目标计划上二次生效。"""
        db = _db()
        _seed_account(db)
        # 第二个 active 工作空间 + 该空间下的另一份计划
        db.seed(
            "account_workspace",
            workspace_id="wsp_2",
            tenant_id=TENANT,
            name="第二工作空间",
            status="active",
            revision=1,
            created_at=NOW,
            updated_at=NOW,
        )
        _seed_plan(db)
        _seed_plan(db, plan_id=OTHER_PLAN, workspace_id="wsp_2")
        db.conn.commit()
        _patch(monkeypatch, db)
        adapter = _adapter(db)

        first = _run(adapter.apply_suggestion(_cmd()))
        assert first.outcome == "applied"

        second = _run(
            adapter.apply_suggestion(_cmd(workspace_id="wsp_2", target_plan_id=OTHER_PLAN))
        )

        assert second.outcome == "duplicate_conflict"
        other = _plan(db, OTHER_PLAN)
        assert other["revision"] == 3
        assert other["suggestion_id"] is None
        assert db.count("plan_inbox_receipt") == 1

    def test_dedup_key_keeps_tenant_dimension(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """去重键含 tenant 维度：另一租户的同 command_id 是独立收据（各自只动自己的计划）。"""
        db = _db()
        _seed_all(db)
        db.seed(
            "account_tenant", tenant_id="t2", name="租户 t2", status="active",
            settings_version=1, revision=1, created_at=NOW, updated_at=NOW,
        )
        db.seed(
            "account_account", account_id="acc_2", account_name="acc_2@example.com",
            password_hash="$argon2id$fake", status="enabled", credential_version=1,
            revision=1, created_at=NOW, updated_at=NOW,
        )
        db.seed(
            "account_membership", membership_id="mem_2", tenant_id="t2", account_id="acc_2",
            role_code="planner", status="active", permission_version=1, revision=1,
            created_at=NOW, updated_at=NOW,
        )
        db.seed(
            "account_role_capability", role_capability_id="rc_2", tenant_id="t2",
            role="planner", capability="plan_manage", allowed=1, revision=1,
            created_at=NOW, updated_at=NOW,
        )
        db.seed(
            "account_workspace", workspace_id=WORKSPACE, tenant_id="t2", name="空间",
            status="active", revision=1, created_at=NOW, updated_at=NOW,
        )
        db.seed(
            "account_membership_scope", grant_id="grant_t2", tenant_id="t2",
            membership_id="mem_2", resource_type="library", resource_id=LIBRARY,
            actions='["read", "write"]', include_descendants=0, revision=1,
            created_at=NOW, updated_at=NOW,
        )
        _seed_plan(db, plan_id=OTHER_PLAN, tenant_id="t2")
        db.conn.commit()
        _patch(monkeypatch, db)
        adapter = _adapter(db)

        t1 = _run(adapter.apply_suggestion(_cmd()))
        t2 = _run(
            adapter.apply_suggestion(
                _cmd(tenant_id="t2", actor_account_id="acc_2", target_plan_id=OTHER_PLAN)
            )
        )

        assert t1.outcome == "applied"
        assert t2.outcome == "applied"
        assert _plan(db)["revision"] == 4
        assert _plan(db, OTHER_PLAN, tenant_id="t2")["revision"] == 4
        assert _plan(db, OTHER_PLAN, tenant_id="t2")["suggestion_id"] == "sug_1"
        rows = db.conn.execute(
            "SELECT scope_kind, scope_key FROM plan_inbox_receipt ORDER BY scope_key"
        ).fetchall()
        assert [tuple(r) for r in rows] == [("tenant", "t1"), ("tenant", "t2")]

    # ---- P1-2：并发同 event 撞唯一键不得变成 500 ----

    def _race_begin_once(self, monkeypatch: pytest.MonkeyPatch, exc: Exception):
        """让 ``InboxRepository.begin`` 第一次调用抛唯一键冲突（模拟并发占位），之后走真实现。"""
        from sparkrise.common.outbox import InboxRepository

        real = InboxRepository.begin
        state = {"calls": 0}

        async def flaky(self_, db, **kw):
            state["calls"] += 1
            if state["calls"] == 1:
                raise exc
            return await real(self_, db, **kw)

        monkeypatch.setattr(InboxRepository, "begin", flaky)
        return state

    def _processed_ref(self) -> str:
        return json.dumps(
            {
                "outcome": "applied",
                "plan_id": PLAN,
                "plan_revision_after": 4,
                "applied_plan_id": PLAN,
                "error_code": None,
                "detail": "建议已应用到目标计划",
            },
            ensure_ascii=False,
            sort_keys=True,
        )

    def test_unique_race_with_processed_receipt_becomes_replayed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """并发同 event：后到者撞唯一键 → 回滚重读收据 → 同 hash 已完成回 ``replayed``。"""
        import sqlite3

        db = _db()
        _seed_all(db)
        command = _cmd()
        self._seed_receipt(
            db,
            command=command,
            status="processed",
            receipt_id="rcp_done",
            result_ref=self._processed_ref(),
        )
        _patch(monkeypatch, db)
        state = self._race_begin_once(
            monkeypatch, sqlite3.IntegrityError("UNIQUE constraint failed: plan_inbox_receipt")
        )

        receipt = _run(_adapter(db).apply_suggestion(command))

        assert state["calls"] == 1  # 只尝试了一次占位，没有再写
        assert receipt.outcome == "replayed"
        assert receipt.plan_revision_after == 4
        assert receipt.applied_plan_id == PLAN
        # 没有二次生效
        assert _plan(db)["revision"] == 3
        assert _plan(db)["suggestion_id"] is None
        assert db.count("plan_inbox_receipt") == 1

    def test_unique_race_with_other_payload_becomes_conflict(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """并发同 event 但载荷不同 → 重读后异 hash → ``duplicate_conflict``（SQLAlchemy 包装的异常也认）。"""
        from sqlalchemy.exc import IntegrityError as SAIntegrityError

        db = _db()
        _seed_all(db)
        command = _cmd()
        self._seed_receipt(
            db,
            command=command,
            status="processed",
            receipt_id="rcp_done",
            result_ref=self._processed_ref(),
            hash_override=b"\x00" * 32,
        )
        _patch(monkeypatch, db)
        self._race_begin_once(
            monkeypatch, SAIntegrityError("INSERT ...", {}, Exception("duplicate key"))
        )

        receipt = _run(_adapter(db).apply_suggestion(command))

        assert receipt.outcome == "duplicate_conflict"
        assert receipt.error_code == "E0010"
        assert _plan(db)["revision"] == 3
        assert _plan(db)["suggestion_id"] is None

    def test_unique_race_with_no_visible_receipt_is_not_500(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """并发者又回滚了（重读不到收据）：保守 ``duplicate_conflict``，不写业务、不抛 500。"""
        import sqlite3

        db = _db()
        _seed_all(db)
        _patch(monkeypatch, db)
        self._race_begin_once(
            monkeypatch, sqlite3.IntegrityError("UNIQUE constraint failed: plan_inbox_receipt")
        )

        receipt = _run(_adapter(db).apply_suggestion(_cmd()))

        assert receipt.outcome == "duplicate_conflict"
        assert _plan(db)["revision"] == 3
        assert _plan(db)["suggestion_id"] is None
        assert db.count("plan_inbox_receipt") == 0


# ---------------------------------------------------------------------------
# 版本 / 状态 / 撤权 / 范围 拒绝
# ---------------------------------------------------------------------------


class TestRejections:
    def test_stale_revision_is_rejected_without_write(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        _seed_all(db, revision=4)
        _patch(monkeypatch, db)

        receipt = _run(_adapter(db).apply_suggestion(_cmd(target_plan_revision=3)))

        assert receipt.outcome == "plan_revision_conflict"
        assert receipt.error_code == "E0009"
        assert receipt.plan_id == PLAN
        assert receipt.plan_revision_after is None
        assert _plan(db)["revision"] == 4
        assert _plan(db)["suggestion_id"] is None
        # 被拒分支整 UoW 回滚：Inbox 占位不残留
        assert db.count("plan_inbox_receipt") == 0
        assert db.count("plan_outbox_event") == 0

    @pytest.mark.parametrize("status", ["confirmed", "archived", "generating", "failed"])
    def test_non_applicable_status_is_rejected(
        self, monkeypatch: pytest.MonkeyPatch, status: str
    ) -> None:
        db = _db()
        _seed_all(db, status=status)
        _patch(monkeypatch, db)

        receipt = _run(_adapter(db).apply_suggestion(_cmd()))

        assert receipt.outcome == "plan_state_conflict"
        assert receipt.error_code == "E0005"
        assert _plan(db)["revision"] == 3
        assert _plan(db)["suggestion_id"] is None
        assert db.count("plan_inbox_receipt") == 0

    def test_deleted_plan_is_not_found(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _seed_all(db, deleted_at=NOW)
        _patch(monkeypatch, db)

        receipt = _run(_adapter(db).apply_suggestion(_cmd()))

        assert receipt.outcome == "plan_not_found"
        assert receipt.error_code == "E0004"
        assert receipt.plan_id is None
        assert _plan(db)["revision"] == 3
        assert db.count("plan_inbox_receipt") == 0

    @pytest.mark.parametrize(
        "scope_over",
        [
            {"library_id": "lib_other"},
            {"node_id": "node_other"},
            {"workspace_id": "wsp_other"},
            {"tenant_id": "t_other"},
        ],
    )
    def test_cross_scope_plan_is_reported_as_not_found(
        self, monkeypatch: pytest.MonkeyPatch, scope_over: dict[str, Any]
    ) -> None:
        db = _db()
        _seed_account(db)
        _seed_plan(db, **scope_over)
        db.conn.commit()
        _patch(monkeypatch, db)

        receipt = _run(_adapter(db).apply_suggestion(_cmd()))

        assert receipt.outcome == "plan_not_found"
        assert receipt.error_code == "E0004"
        # 计划原样留在别的范围里（没有被本命令改动）
        assert _plan(db, tenant_id=str(scope_over.get("tenant_id", TENANT)))["revision"] == 3
        assert db.count("plan_inbox_receipt") == 0

    def test_forbidden_does_not_touch_plan_tables(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        _seed_all(db)
        _patch(monkeypatch, db)
        stub = _RecordingAuthz(AuthorizationDecision(allowed=False, reason=REASON_CAPABILITY_MISSING))

        receipt = _run(_adapter(db, authz=stub).apply_suggestion(_cmd()))

        assert receipt.outcome == "forbidden"
        assert receipt.error_code == "E0003"
        assert receipt.plan_id is None
        assert "CAPABILITY_MISSING" in receipt.detail
        # 授权在开 plan 事务之前：一条 plan SQL 都没执行
        assert db.sessions == []
        assert _plan(db)["revision"] == 3
        assert db.count("plan_inbox_receipt") == 0
        # 授权入参带可信范围 + plan_manage
        assert stub.calls == [
            {
                "tenant_id": TENANT,
                "account_id": ACCOUNT,
                "workspace_id": WORKSPACE,
                "library_id": LIBRARY,
                "capability": "plan_manage",
            }
        ]

    def test_revoked_after_precheck_is_still_forbidden(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """预检通过后撤权：写事务外重新复核当前写权，仍拒绝且不写入。"""
        db = _db()
        _seed_all(db)
        _patch(monkeypatch, db)
        adapter = _adapter(db)

        assert _run(adapter.precheck_apply(_cmd())).outcome == "applied"

        db.conn.execute(
            "UPDATE account_role_capability SET allowed = 0 WHERE capability = 'plan_manage'"
        )
        db.conn.commit()

        receipt = _run(adapter.apply_suggestion(_cmd()))
        assert receipt.outcome == "forbidden"
        assert "CAPABILITY_MISSING" in receipt.detail
        assert _plan(db)["revision"] == 3
        assert _plan(db)["suggestion_id"] is None
        assert db.count("plan_inbox_receipt") == 0

    def test_library_grant_revoked_is_forbidden(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _seed_all(db)
        _patch(monkeypatch, db)
        db.conn.execute("DELETE FROM account_membership_scope")
        db.conn.commit()

        receipt = _run(_adapter(db).apply_suggestion(_cmd()))

        assert receipt.outcome == "forbidden"
        assert REASON_SCOPE_MISSING in receipt.detail
        assert _plan(db)["revision"] == 3

    def test_disabled_member_is_forbidden(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _seed_account(db, member_status="suspended")
        _seed_plan(db)
        db.conn.commit()
        _patch(monkeypatch, db)

        receipt = _run(_adapter(db).apply_suggestion(_cmd()))

        assert receipt.outcome == "forbidden"
        assert "MEMBERSHIP_MISSING" in receipt.detail
        assert _plan(db)["revision"] == 3

    def test_disabled_account_after_precheck_is_forbidden(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """P1-1：账号停用/租户停用后，预检通过的在途命令也不能再写。"""
        db = _db()
        _seed_all(db)
        _patch(monkeypatch, db)
        adapter = _adapter(db)
        assert _run(adapter.precheck_apply(_cmd())).outcome == "applied"

        db.conn.execute("UPDATE account_account SET status = 'disabled'")
        db.conn.commit()
        disabled = _run(adapter.apply_suggestion(_cmd()))

        assert disabled.outcome == "forbidden"
        assert disabled.error_code == "E0003"
        assert "ACCOUNT_DISABLED" in disabled.detail
        assert _plan(db)["revision"] == 3
        assert _plan(db)["suggestion_id"] is None
        assert db.count("plan_inbox_receipt") == 0

        # 账号恢复但租户被停用 → 同样拒绝（TENANT_INACTIVE）
        db.conn.execute("UPDATE account_account SET status = 'enabled'")
        db.conn.execute("UPDATE account_tenant SET status = 'suspended'")
        db.conn.commit()
        suspended = _run(adapter.apply_suggestion(_cmd()))

        assert suspended.outcome == "forbidden"
        assert "TENANT_INACTIVE" in suspended.detail
        assert _plan(db)["revision"] == 3
        assert db.count("plan_inbox_receipt") == 0

    def test_authz_dependency_error_propagates(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """account 依赖异常不吞、不伪装成 forbidden：向上抛由调用方映射 503。"""
        db = _db()
        _seed_all(db)
        _patch(monkeypatch, db)
        stub = _RecordingAuthz(boom=RuntimeError("account db down"))

        with pytest.raises(RuntimeError):
            _run(_adapter(db, authz=stub).apply_suggestion(_cmd()))
        assert db.sessions == []
        assert _plan(db)["revision"] == 3


# ---------------------------------------------------------------------------
# 并发 / 锁
# ---------------------------------------------------------------------------


class TestConcurrency:
    def test_two_commands_same_revision_only_one_wins(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        _seed_all(db)
        _patch(monkeypatch, db)
        adapter = _adapter(db)

        first = _run(adapter.apply_suggestion(_cmd(command_id="cmd-a", suggestion_id="sug_a")))
        second = _run(adapter.apply_suggestion(_cmd(command_id="cmd-b", suggestion_id="sug_b")))

        assert first.outcome == "applied"
        assert second.outcome == "plan_revision_conflict"
        assert second.error_code == "E0009"
        plan = _plan(db)
        assert plan["revision"] == 4
        assert plan["suggestion_id"] == "sug_a"
        assert db.count("plan_inbox_receipt") == 1

    def test_different_plans_do_not_block_each_other(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        _seed_all(db)
        _seed_plan(db, plan_id=OTHER_PLAN, revision=3)
        db.conn.commit()
        _patch(monkeypatch, db)
        adapter = _adapter(db)

        async def _both():
            return await asyncio.gather(
                adapter.apply_suggestion(_cmd(command_id="cmd-a", target_plan_id=PLAN)),
                adapter.apply_suggestion(
                    _cmd(command_id="cmd-b", target_plan_id=OTHER_PLAN, suggestion_id="sug_2")
                ),
            )

        first, second = _run(_both())

        assert first.outcome == "applied"
        assert second.outcome == "applied"
        assert _plan(db, PLAN)["revision"] == 4
        assert _plan(db, PLAN)["suggestion_id"] == "sug_1"
        assert _plan(db, OTHER_PLAN)["revision"] == 4
        assert _plan(db, OTHER_PLAN)["suggestion_id"] == "sug_2"
        assert db.count("plan_inbox_receipt") == 2

    def test_lock_is_scoped_to_single_plan_row(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """锁粒度 = (tenant, plan) 单行，不是整库/租户。"""
        db = _db()
        _seed_all(db)
        _patch(monkeypatch, db)
        calls: list[dict[str, Any]] = []
        real_lock = plan_repo_mod.lock_row

        async def _spy(session, *, table, scope):
            calls.append({"table": table, "scope": dict(scope)})
            return await real_lock(session, table=table, scope=scope)

        monkeypatch.setattr(plan_repo_mod, "lock_row", _spy, raising=True)

        receipt = _run(_adapter(db).apply_suggestion(_cmd()))

        assert receipt.outcome == "applied"
        assert calls == [{"table": "plan_plan", "scope": {"tenant_id": TENANT, "plan_id": PLAN}}]


# ---------------------------------------------------------------------------
# 跨模块边界 / 源码守卫
# ---------------------------------------------------------------------------


def _sql_literals(src: str) -> list[str]:
    tree = ast.parse(src)
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and re.search(r"\b(SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM)\b", node.value, re.I)
    ]


from sparkrise.modules.plan.application.ports import suggestion_apply as port_mod  # noqa: E402

PLAN_SOURCES = (sa_mod,)
PLAN_PORT_SRC = port_mod


class TestBoundary:
    def test_plan_apply_code_has_no_cross_module_sql(self) -> None:
        """plan 侧不出现 ``insight_*`` / ``account_*`` 表 SQL，也不 JOIN。"""
        for module in (*PLAN_SOURCES, PLAN_PORT_SRC):
            src = inspect.getsource(module)
            for sql in _sql_literals(src):
                assert not re.search(
                    r"\b(?:FROM|JOIN|INTO|UPDATE)\s+`?(?:insight|account)_", sql, re.I
                ), sql
                assert not re.search(r"\bJOIN\b", sql, re.I), sql

    def test_plan_apply_code_does_not_import_insight_or_account_infrastructure(self) -> None:
        for module in (*PLAN_SOURCES, PLAN_PORT_SRC):
            src = inspect.getsource(module)
            assert "modules.insight" not in src
            assert "modules.account.infrastructure" not in src

    def test_plan_apply_does_not_accept_async_session(self) -> None:
        for name in ("precheck_apply", "apply_suggestion"):
            src = inspect.getsource(getattr(PlanSuggestionApplyAdapter, name))
            sig = inspect.signature(getattr(PlanSuggestionApplyAdapter, name))
            assert "session" not in sig.parameters
            assert "AsyncSession" not in sig.parameters
        assert "AsyncSession" not in inspect.signature(PlanSuggestionApplyAdapter.__init__).parameters

    def test_authorization_runs_before_plan_session_scope(self) -> None:
        """先授权、后开事务：``_authorize`` 不得出现在 ``session_scope`` 之后/之内。"""
        src = inspect.getsource(PlanSuggestionApplyAdapter.apply_suggestion)
        assert src.index("self._authorize(command)") < src.index("session_scope(self._engine)")
        auth_src = inspect.getsource(PlanSuggestionApplyAdapter._authorize)
        assert "session_scope" not in auth_src
        assert "assert_capability(" in auth_src

    def test_repository_lock_and_update_guards(self) -> None:
        lock_src = inspect.getsource(plan_repo_mod.PlanRepository.lock_for_suggestion_apply)
        assert "lock_row(" in lock_src
        assert 'table="plan_plan"' in lock_src
        assert '"tenant_id": tenant_id, "plan_id": plan_id' in lock_src

        upd_src = inspect.getsource(plan_repo_mod.PlanRepository.apply_suggestion_link)
        assert "suggestion_id = :sug" in upd_src
        assert "revision = revision + 1" in upd_src
        assert "AND revision = :rev AND deleted_at IS NULL" in upd_src
        assert "rowcount" in upd_src
        assert "ConflictError" in upd_src

    def test_apply_calls_lock_then_update_in_order(self) -> None:
        src = inspect.getsource(PlanSuggestionApplyAdapter.apply_suggestion)
        assert src.index("lock_for_suggestion_apply(") < src.index("apply_suggestion_link(")
        assert src.index("apply_suggestion_link(") < src.index("mark_processed(")
        assert src.index("mark_processed(") < src.index("db.commit()")

    def test_no_illegal_outbox_destination_literal(self) -> None:
        src = inspect.getsource(sa_mod)
        assert "OutboxRepository" not in src
        assert "destination=" not in src


# ---------------------------------------------------------------------------
# 装配
# ---------------------------------------------------------------------------


class TestWiring:
    def test_ports_expose_authorization_and_suggestion_apply(self) -> None:
        from sparkrise.app.ports import Ports, build_ports

        ports = build_ports(object())

        assert isinstance(ports, Ports)
        assert isinstance(ports.authorization, AuthorizationPort)
        assert isinstance(ports.authorization, AccountAuthorizationAdapter)
        assert isinstance(ports.suggestion_apply, SuggestionApplyPort)
        assert isinstance(ports.suggestion_apply, PlanSuggestionApplyAdapter)
        # 注入的是同一个 account 授权端口实例（不是各造一个）
        assert ports.suggestion_apply._authz is ports.authorization
