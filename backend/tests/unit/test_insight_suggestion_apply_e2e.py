"""C6：IN-07 入口合同 + 受控开关 + ``insight.suggestion.apply`` run 执行器端到端。

## 守的是什么

| 缺陷 | 症状 | 守它的用例 |
| --- | --- | --- |
| 开关默认开放 | 验收前客户入口可被直接打穿 | ``TestGate``（默认 False → 503 E0011，零写入） |
| 源域/报告不复核 | 跨库建议/陈旧报告也能建 run | ``TestSourceDomain`` |
| 预检失败仍建 run | 计划版本不符也占一个 run | ``TestSourceDomain`` / ``TestRealAdapterE2E`` |
| destination="plan" 毒事件 | 事件 3 秒转 dead | 路由/执行器测试均断言无该事件 |
| 未确认就报已应用 | 用户以为计划改了 | 执行器只有拿到 plan 成功回执才置 ``applied=1`` |
| 失败空转 | run 停在 running / 无限重试 | ``TestExecutor``（被拒 → run failed + 安全码） |
| 端口未装配假装成功 | 建议永远 applying | ``TestExecutor.test_port_missing_is_explicit_failure`` |
| 积压不可观测 | 无法发现 worker 跟不上 | ``TestBacklogHealth`` |

真实 MySQL/Redis/浏览器未验收：这里只以 sqlite 替身 + 真实 SQL/适配器联测。

变异验证（把修复改回去用例应变红，2026-12-21 实测）：
- 路由开关判断改成 ``if False`` → ``test_default_switch_off_is_503_without_writes`` 红
- 路由去掉源报告 revision 复核 → ``test_stale_or_missing_report_is_409_without_run`` 红
- 执行器失败分支把 ``status`` 写成 succeeded（或跳过 ``finish(failed)``）→
  ``test_rejected_receipt_fails_run_and_keeps_applied_zero`` 红
- 执行器在调用 port 之前置 applied → ``test_rejected_receipt_fails_run_and_keeps_applied_zero`` 红
- 路由幂等摘要比对改成 ``if False`` → ``TestIdempotencyKeyBinding`` 4 条红（同 key 换建议/换目标假受理）
- 路由允许状态改回仅 draft/ready → ``test_failed_suggestion_is_retryable_with_new_key`` 红
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.responses import Response

from sparkrise.common import db as common_db
from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.envelopes import ModuleName, Scope
from sparkrise.common.contracts.errors import (
    ConflictError,
    ForbiddenError,
    IdempotencyKeyReusedError,
    NotFoundError,
    PolicyNotConfiguredError,
    RevisionMismatchError,
    ValidationError,
)
from sparkrise.common.run_dispatch import (
    handle_run_dispatch,
    reset_run_executors,
)
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.account.infrastructure.adapters import (
    authorization_port as authz_mod,
)
from sparkrise.modules.account.infrastructure.adapters.authorization_port import (
    AccountAuthorizationAdapter,
)
from sparkrise.modules.insight.api.routes import reports as reports_route
from sparkrise.modules.insight.application import run_executor as insight_exec
from sparkrise.modules.insight.application.queries import suggestion_apply_health as health
from sparkrise.modules.insight.application.run_executor import (
    SuggestionApplyPortMissing,
    execute_suggestion_apply_run,
)
from sparkrise.modules.plan.application.ports.suggestion_apply import (
    SuggestionApplyCommand,
    SuggestionApplyReceipt,
)
from sparkrise.modules.plan.infrastructure.adapters import suggestion_apply as sa_mod
from sparkrise.modules.plan.infrastructure.adapters.suggestion_apply import (
    PlanSuggestionApplyAdapter,
)

from tests.unit._sqlite_session import SqliteDB, SqliteSession

TENANT = "t1"
WORKSPACE = "wsp_1"
LIBRARY = "lib_1"
ACCOUNT = "acc_1"
PLAN = "pln_1"
REPORT = "rep_1"
SUGGESTION = "sug_1"
NOW = "2026-12-12T00:00:00"

INSIGHT_TABLES = (
    "insight_iteration_suggestion",
    "insight_report",
    "insight_workflow_run",
    "insight_workflow_attempt",
    "insight_workflow_event",
    "insight_outbox_event",
)
ACCOUNT_TABLES = (
    "account_account",
    "account_tenant",
    "account_membership",
    "account_role_capability",
    "account_workspace",
    "account_membership_scope",
)
PLAN_TABLES = ("plan_plan", "plan_inbox_receipt", "plan_outbox_event")

ALL_TABLES = INSIGHT_TABLES + PLAN_TABLES + ACCOUNT_TABLES

_ERROR_CODE_BY_OUTCOME = {
    "forbidden": "E0003",
    "plan_not_found": "E0004",
    "plan_state_conflict": "E0005",
    "plan_revision_conflict": "E0009",
    "duplicate_conflict": "E0010",
}


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


def _db(*tables: str) -> SqliteDB:
    """显式事务模式 + GREATEST 替身（与 test_cross_module_ports 同做法）。"""
    db = SqliteDB(tables or ALL_TABLES)
    db.conn.isolation_level = ""
    db.conn.create_function("GREATEST", -1, lambda *xs: max(xs))
    db.conn.commit()
    return db


def _factory(db: SqliteDB):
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


def _patch(monkeypatch: pytest.MonkeyPatch, db: SqliteDB, *modules: Any) -> None:
    for mod in modules:
        monkeypatch.setattr(mod, "session_scope", _factory(db), raising=True)


def _run(coro):
    return asyncio.run(coro)


class _session:
    """``SqliteDB.session_factory()`` 的同步包装（同 test_run_executors）。"""

    def __init__(self, db: SqliteDB) -> None:
        self._cm = db.session_factory()()

    async def __aenter__(self) -> Any:
        return await self._cm.__aenter__()

    async def __aexit__(self, *exc: Any) -> Any:
        return await self._cm.__aexit__(*exc)


@pytest.fixture(autouse=True)
def _isolate_executors() -> Any:
    """进程内注册表隔离 + 装配真执行器（含 C6 的 insight.suggestion.apply）。"""
    from sparkrise.runtime.task_handlers import install_handlers

    reset_run_executors()
    install_handlers()
    yield
    reset_run_executors()


# ---------------------------------------------------------------------------
# 造数据
# ---------------------------------------------------------------------------


def _seed_report(
    db: SqliteDB,
    *,
    report_id: str = REPORT,
    revision: int = 1,
    workspace_id: str = WORKSPACE,
    library_id: str = LIBRARY,
    business_node_id: str = LIBRARY,
) -> None:
    db.seed(
        "insight_report",
        tenant_id=TENANT,
        workspace_id=workspace_id,
        report_id=report_id,
        library_id=library_id,
        report_type="content_performance",
        target_id="c1",
        conclusion="结论",
        evidence="[]",
        detail="{}",
        created_at=NOW,
        updated_at=NOW,
        revision=revision,
        model_version_id=None,
        model_snapshot="{}",
        data_snapshot="{}",
        data_hash=b"\x02" * 32,
        prompt_version_id=None,
        workflow_version_id=None,
        result_schema_version="v1",
        evidence_status="sufficient",
        workflow_run_id=None,
        last_run_version=1,
        business_node_id=business_node_id,
    )


def _seed_suggestion(
    db: SqliteDB,
    *,
    suggestion_id: str = SUGGESTION,
    status: str = "ready",
    applied: int = 0,
    report_id: str | None = REPORT,
    source_report_revision: int = 1,
    revision: int = 1,
    apply_command_id: str | None = None,
    target_plan_revision: int | None = None,
    applied_plan_id: str | None = None,
    applied_at: str | None = None,
    workspace_id: str = WORKSPACE,
    library_id: str = LIBRARY,
    business_node_id: str = LIBRARY,
    tenant_id: str = TENANT,
) -> None:
    db.seed(
        "insight_iteration_suggestion",
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        suggestion_id=suggestion_id,
        library_id=library_id,
        report_id=report_id,
        feature_json="{}",
        suggestion="把开场改成提问",
        applied=applied,
        applied_at=applied_at,
        applied_plan_id=applied_plan_id,
        created_at=NOW,
        updated_at=NOW,
        revision=revision,
        source_report_revision=source_report_revision,
        strategy_version="v1",
        apply_command_id=apply_command_id,
        status=status,
        target_plan_revision=target_plan_revision,
        business_node_id=business_node_id,
    )


def _seed_account(
    db: SqliteDB, *, capability_allowed: int = 1, grant: bool = True
) -> None:
    # 授权端口复核账号/租户启用态（account_account / account_tenant）
    db.seed(
        "account_tenant",
        tenant_id=TENANT,
        name="租户 t1",
        status="active",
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
        status="enabled",
        credential_version=1,
        revision=1,
        created_at=NOW,
        updated_at=NOW,
    )
    db.seed(
        "account_membership",
        membership_id="mem_1",
        tenant_id=TENANT,
        account_id=ACCOUNT,
        role_code="planner",
        status="active",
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
            actions='["read", "write"]',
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
    node_id: str = LIBRARY,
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
        suggestion_id=None,
        created_at=NOW,
        updated_at=NOW,
        revision=revision,
        model_snapshot="{}",
        last_run_version=1,
        input_snapshot="{}",
        deleted_at=None,
        business_node_id=node_id,
    )


def _request(*caps: str) -> SimpleNamespace:
    actor = SimpleNamespace(
        actor_id=ACCOUNT,
        scope=SimpleNamespace(
            tenant_id=TENANT, workspace_id=WORKSPACE, library_id=LIBRARY
        ),
        capabilities=tuple(caps),
    )
    return SimpleNamespace(
        state=SimpleNamespace(auth=SimpleNamespace(actor=actor)),
        app=SimpleNamespace(state=SimpleNamespace(sr=None)),
        headers={},
    )


def _wire(
    request: SimpleNamespace,
    *,
    port: Any,
    enabled: bool | None = True,
) -> None:
    """装配 web 端 ``sr``（engine 被 patch 的 session_scope 忽略）。"""
    settings: Any
    if enabled is None:
        settings = None
    else:
        settings = SimpleNamespace(in07_apply_enabled=enabled)
    request.app.state.sr = SimpleNamespace(
        engine=object(),
        settings=settings,
        ports=None if port is None else SimpleNamespace(suggestion_apply=port),
    )


def _body(**over: Any) -> Any:
    base: dict[str, Any] = dict(
        target_plan_id=PLAN, target_plan_revision=3, confirmed=True
    )
    base.update(over)
    return reports_route.ApplyRequest(**base)


class _StubPort:
    def __init__(self, *, precheck_outcome: str = "applied", apply_outcome: str = "applied") -> None:
        self.precheck_outcome = precheck_outcome
        self.apply_outcome = apply_outcome
        self.precheck_calls: list[SuggestionApplyCommand] = []
        self.apply_calls: list[SuggestionApplyCommand] = []

    async def precheck_apply(self, command: SuggestionApplyCommand) -> SuggestionApplyReceipt:
        self.precheck_calls.append(command)
        outcome = self.precheck_outcome
        if outcome == "applied":
            return SuggestionApplyReceipt(
                outcome="applied",
                plan_id=command.target_plan_id,
                plan_revision_after=None,
                applied_plan_id=None,
                detail="预检通过（只读）",
            )
        return SuggestionApplyReceipt(
            outcome=outcome, error_code=_ERROR_CODE_BY_OUTCOME.get(outcome), detail="stub"
        )

    async def apply_suggestion(self, command: SuggestionApplyCommand) -> SuggestionApplyReceipt:
        self.apply_calls.append(command)
        outcome = self.apply_outcome
        if outcome in {"applied", "replayed"}:
            return SuggestionApplyReceipt(
                outcome=outcome,
                plan_id=command.target_plan_id,
                plan_revision_after=command.target_plan_revision + 1,
                applied_plan_id=command.target_plan_id,
                detail="stub ok",
            )
        return SuggestionApplyReceipt(
            outcome=outcome, error_code=_ERROR_CODE_BY_OUTCOME.get(outcome), detail="stub"
        )


def _envelope(run_id: str) -> Any:
    from sparkrise.runtime.tasks import TaskEnvelopeV3

    return TaskEnvelopeV3(
        task_id="b" * 32,
        owner=ModuleName.INSIGHT,
        role="run",
        lane="batch",
        scope=Scope(tenant_id=TENANT, workspace_id=WORKSPACE, library_id=LIBRARY),
        run_id=run_id,
        payload={
            "run_type": "insight.suggestion.apply",
            "run_status": "queued",
            "previous_status": "created",
            "aggregate_type": "insight_suggestion",
            "aggregate_id": SUGGESTION,
            "aggregate_revision": 1,
        },
    )


# ---------------------------------------------------------------------------
# 1. 受审开关（默认关闭）
# ---------------------------------------------------------------------------


class TestGate:
    def test_settings_default_is_off(self) -> None:
        """新增字段默认 False（不是靠调用方记得传）。"""
        field = Settings.model_fields["in07_apply_enabled"]
        assert field.default is False

    @pytest.mark.parametrize("enabled", [None, False])
    def test_default_switch_off_is_503_without_writes(
        self, monkeypatch: pytest.MonkeyPatch, enabled: bool | None
    ) -> None:
        db = _db(*ALL_TABLES)
        _patch(monkeypatch, db, common_db)
        _seed_report(db)
        _seed_suggestion(db)
        db.conn.commit()
        stub = _StubPort()
        request = _request("data_view_export", "plan_manage")
        _wire(request, port=stub, enabled=enabled)

        with pytest.raises(PolicyNotConfiguredError) as err:
            _run(
                reports_route.request_suggestion_application(
                    SUGGESTION, _body(), request, Response(),
                    idempotency_key="cmd-1", if_match=None,
                )
            )

        assert err.value.code.value == "E0011"
        assert err.value.http_status == 503
        # 不建 run、不写 outbox、不改 suggestion、不调端口
        assert db.count("insight_workflow_run") == 0
        assert db.count("insight_outbox_event") == 0
        assert db.fetch("insight_iteration_suggestion", suggestion_id=SUGGESTION)["revision"] == 1
        assert stub.precheck_calls == []

    def test_missing_capability_is_403_e0003(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db(*ALL_TABLES)
        _patch(monkeypatch, db, common_db)
        _seed_report(db)
        _seed_suggestion(db)
        db.conn.commit()
        stub = _StubPort()
        for caps in (("plan_manage",), ("data_view_export",), ()):
            request = _request(*caps)
            _wire(request, port=stub, enabled=True)
            with pytest.raises(ForbiddenError) as err:
                _run(
                    reports_route.request_suggestion_application(
                        SUGGESTION, _body(), request, Response(),
                        idempotency_key="cmd-1", if_match=None,
                    )
                )
            assert err.value.code.value == "E0003"
            assert err.value.http_status == 403
        assert db.count("insight_workflow_run") == 0
        assert stub.precheck_calls == []


# ---------------------------------------------------------------------------
# 2. 源域 / 源报告复核
# ---------------------------------------------------------------------------


class TestSourceDomain:
    def test_cross_scope_or_missing_suggestion_is_404(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cases = [
            {"tenant_id": "t_other"},
            {"workspace_id": "wsp_other"},
            {"library_id": "lib_other"},
            {"business_node_id": "node_other"},
        ]
        for over in cases:
            db = _db(*ALL_TABLES)
            _patch(monkeypatch, db, common_db)
            _seed_report(db)
            _seed_suggestion(db, **over)
            db.conn.commit()
            stub = _StubPort()
            request = _request("data_view_export", "plan_manage")
            _wire(request, port=stub, enabled=True)
            with pytest.raises(NotFoundError) as err:
                _run(
                    reports_route.request_suggestion_application(
                        SUGGESTION, _body(), request, Response(),
                        idempotency_key="cmd-1", if_match=None,
                    )
                )
            assert err.value.code.value == "E0004", over
            assert db.count("insight_workflow_run") == 0
            assert stub.precheck_calls == []

        # 完全不存在
        db = _db(*ALL_TABLES)
        _patch(monkeypatch, db, common_db)
        stub = _StubPort()
        request = _request("data_view_export", "plan_manage")
        _wire(request, port=stub, enabled=True)
        with pytest.raises(NotFoundError):
            _run(
                reports_route.request_suggestion_application(
                    "sug_missing", _body(), request, Response(),
                    idempotency_key="cmd-1", if_match=None,
                )
            )
        assert db.count("insight_workflow_run") == 0

    @pytest.mark.parametrize(
        "scenario",
        [
            "missing_report",
            "stale_report",
            "report_other_library",
            "report_other_workspace",
            "report_other_node",
            "no_report_id",
        ],
    )
    def test_stale_or_missing_report_is_409_without_run(
        self, monkeypatch: pytest.MonkeyPatch, scenario: str
    ) -> None:
        db = _db(*ALL_TABLES)
        _patch(monkeypatch, db, common_db)
        sug_over: dict[str, Any] = {}
        if scenario == "missing_report":
            _seed_report(db, report_id="rep_other")
        elif scenario == "stale_report":
            _seed_report(db, revision=1)
            sug_over["source_report_revision"] = 2
        elif scenario == "report_other_library":
            _seed_report(db, library_id="lib_other")
        elif scenario == "report_other_workspace":
            _seed_report(db, workspace_id="wsp_other")
        elif scenario == "report_other_node":
            _seed_report(db, business_node_id="node_other")
        elif scenario == "no_report_id":
            _seed_report(db)
            sug_over["report_id"] = None
        _seed_suggestion(db, **sug_over)
        db.conn.commit()
        stub = _StubPort()
        request = _request("data_view_export", "plan_manage")
        _wire(request, port=stub, enabled=True)

        with pytest.raises(ConflictError) as err:
            _run(
                reports_route.request_suggestion_application(
                    SUGGESTION, _body(), request, Response(),
                    idempotency_key="cmd-1", if_match=None,
                )
            )

        assert err.value.code.value == "E0005"
        assert err.value.http_status == 409
        assert db.count("insight_workflow_run") == 0
        assert db.count("insight_outbox_event") == 0
        sug = db.fetch("insight_iteration_suggestion", tenant_id=TENANT, suggestion_id=SUGGESTION)
        assert sug["status"] == "ready" and sug["applied"] == 0 and sug["revision"] == 1
        assert stub.precheck_calls == []

    def test_if_match_mismatch_is_409_e0009(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """If-Match 仅在提供时按 suggestion revision 校验；不符 409 E0009。"""
        db = _db(*ALL_TABLES)
        _patch(monkeypatch, db, common_db)
        _seed_report(db)
        _seed_suggestion(db, revision=2)
        db.conn.commit()
        stub = _StubPort()
        request = _request("data_view_export", "plan_manage")
        _wire(request, port=stub, enabled=True)

        with pytest.raises(RevisionMismatchError) as err:
            _run(
                reports_route.request_suggestion_application(
                    SUGGESTION, _body(), request, Response(),
                    idempotency_key="cmd-1", if_match="1",
                )
            )

        assert err.value.code.value == "E0009"
        assert err.value.http_status == 409
        assert db.count("insight_workflow_run") == 0
        assert stub.precheck_calls == []
        sug = db.fetch("insight_iteration_suggestion", suggestion_id=SUGGESTION)
        assert sug["status"] == "ready" and sug["revision"] == 2

    def test_newer_report_revision_is_accepted(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``report.revision >= source_report_revision`` 即可（不是必须相等）。"""
        db = _db(*ALL_TABLES)
        _patch(monkeypatch, db, common_db)
        _seed_report(db, revision=5)
        _seed_suggestion(db, source_report_revision=2)
        db.conn.commit()
        stub = _StubPort()
        request = _request("data_view_export", "plan_manage")
        _wire(request, port=stub, enabled=True)

        view = _run(
            reports_route.request_suggestion_application(
                SUGGESTION, _body(), request, Response(),
                idempotency_key="cmd-1", if_match=None,
            )
        )

        assert view.status == "applying"
        assert stub.precheck_calls[0].report_revision == 5
        run = db.fetch("insight_workflow_run", tenant_id=TENANT, run_id=view.run_id)
        assert json.loads(run["input_ref"])["report_revision"] == 5


# ---------------------------------------------------------------------------
# 2.1 幂等键绑定请求摘要（P0-1：同 key 换建议/换目标不得假受理）
# ---------------------------------------------------------------------------


class TestIdempotencyKeyBinding:
    """``Idempotency-Key`` 绑定 (scope/actor/suggestion/target)；异摘要 409 E0010。"""

    def _setup(self, monkeypatch: pytest.MonkeyPatch):
        db = _db(*INSIGHT_TABLES)
        _patch(monkeypatch, db, common_db)
        _seed_report(db)
        _seed_suggestion(db, suggestion_id="sug_1")
        _seed_suggestion(db, suggestion_id="sug_2")
        db.conn.commit()
        stub = _StubPort()
        request = _request("data_view_export", "plan_manage")
        _wire(request, port=stub, enabled=True)
        return db, stub, request

    def _call(
        self,
        suggestion_id: str,
        body: Any,
        request: Any,
        *,
        key: str,
        response: Any | None = None,
    ) -> Any:
        return _run(
            reports_route.request_suggestion_application(
                suggestion_id,
                body,
                request,
                response if response is not None else Response(),
                idempotency_key=key,
                if_match=None,
            )
        )

    def test_same_key_different_suggestion_is_409_e0010(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db, stub, request = self._setup(monkeypatch)
        first = self._call("sug_1", _body(), request, key="key-1")
        assert first.status == "applying"

        with pytest.raises(IdempotencyKeyReusedError) as err:
            self._call("sug_2", _body(), request, key="key-1")

        assert err.value.code.value == "E0010"
        assert err.value.http_status == 409
        # 不建第二个 run、不预检第二条建议、不改任何建议行
        assert db.count("insight_workflow_run") == 1
        assert len(stub.precheck_calls) == 1
        sug2 = db.fetch("insight_iteration_suggestion", suggestion_id="sug_2")
        assert sug2["status"] == "ready"
        assert sug2["applied"] == 0
        assert sug2["apply_command_id"] is None
        assert sug2["revision"] == 1
        assert sug2["target_plan_revision"] is None

    def test_same_key_different_target_plan_is_409_e0010(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db, stub, request = self._setup(monkeypatch)
        first = self._call("sug_1", _body(), request, key="key-1")

        with pytest.raises(IdempotencyKeyReusedError) as err:
            self._call(
                "sug_1", _body(target_plan_id="pln_other"), request, key="key-1"
            )

        assert err.value.code.value == "E0010"
        assert db.count("insight_workflow_run") == 1
        assert len(stub.precheck_calls) == 1
        sug = db.fetch("insight_iteration_suggestion", suggestion_id="sug_1")
        assert sug["status"] == "applying"
        assert sug["apply_command_id"] == "key-1"
        assert sug["target_plan_revision"] == 3
        assert sug["revision"] == 2
        assert first.run_id is not None

    def test_same_key_different_target_revision_is_409_e0010(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db, stub, request = self._setup(monkeypatch)
        self._call("sug_1", _body(), request, key="key-1")

        with pytest.raises(IdempotencyKeyReusedError) as err:
            self._call(
                "sug_1", _body(target_plan_revision=4), request, key="key-1"
            )

        assert err.value.code.value == "E0010"
        assert db.count("insight_workflow_run") == 1
        assert len(stub.precheck_calls) == 1
        sug = db.fetch("insight_iteration_suggestion", suggestion_id="sug_1")
        assert sug["target_plan_revision"] == 3
        assert sug["status"] == "applying"
        assert sug["revision"] == 2

    def test_same_key_same_digest_replays_original_run(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db, stub, request = self._setup(monkeypatch)
        first = self._call("sug_1", _body(), request, key="key-1")
        response = Response()
        second = self._call(
            "sug_1", _body(), request, key="key-1", response=response
        )

        assert response.status_code == 200
        assert second.run_id == first.run_id
        assert second.applied is False
        assert second.accepted is False
        assert db.count("insight_workflow_run") == 1
        assert len(stub.precheck_calls) == 1
        sug = db.fetch("insight_iteration_suggestion", suggestion_id="sug_1")
        assert sug["revision"] == 2

    def test_run_digest_binds_key_even_when_suggestion_lacks_command_id(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """建议行不含摘要（apply_command_id 为空）时用 run 冻结摘要判定。"""
        db, stub, request = self._setup(monkeypatch)
        first = self._call("sug_1", _body(), request, key="key-1")
        # 模拟建议行未携带命令键（仅 run 侧留有绑定摘要）
        db.conn.execute(
            "UPDATE insight_iteration_suggestion SET status='ready', applied=0,"
            " apply_command_id=NULL, target_plan_revision=NULL, revision=1"
            " WHERE suggestion_id='sug_1'"
        )
        db.conn.commit()

        response = Response()
        replay = self._call(
            "sug_1", _body(), request, key="key-1", response=response
        )
        assert response.status_code == 200
        assert replay.run_id == first.run_id
        assert db.count("insight_workflow_run") == 1
        assert len(stub.precheck_calls) == 1

        with pytest.raises(IdempotencyKeyReusedError):
            self._call(
                "sug_1", _body(target_plan_id="pln_other"), request, key="key-1"
            )
        assert db.count("insight_workflow_run") == 1
        assert len(stub.precheck_calls) == 1


# ---------------------------------------------------------------------------
# 3. 执行器（stub 端口 + 真 run 派发 + 真 sqlite 仓储）
# ---------------------------------------------------------------------------


async def _queued_apply_run(db: SqliteDB, *, run_id_payload: dict[str, Any], run_id: str | None = None) -> dict[str, Any]:
    """建一条 queued 的应用 run（输入载荷冻结进 input_ref）。"""
    runs = WorkflowRunRepository("insight")
    async with _session(db) as session:
        out = await runs.start(
            session,
            tenant_id=TENANT,
            run_type="insight.suggestion.apply",
            aggregate_type="insight_suggestion",
            aggregate_id=SUGGESTION,
            aggregate_revision=1,
            command_id=f"run:{run_id_payload['command_id']}"[:150],
            input_payload=run_id_payload,
            input_ref=json.dumps(run_id_payload, ensure_ascii=False, sort_keys=True),
            max_steps=8,
            max_tokens=1,
            max_cost=Decimal("0"),
            workspace_id=WORKSPACE,
            library_id=LIBRARY,
            business_node_id=LIBRARY,
        )
        await session.commit()
    return out


def _payload(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "tenant_id": TENANT,
        "workspace_id": WORKSPACE,
        "library_id": LIBRARY,
        "business_node_id": LIBRARY,
        "suggestion_id": SUGGESTION,
        "report_id": REPORT,
        "report_revision": 2,
        "source_report_hash": "a" * 64,
        "suggestion_revision": 1,
        "target_plan_id": PLAN,
        "target_plan_revision": 3,
        "command_id": "cmd-exec-1",
        "actor_account_id": ACCOUNT,
    }
    base.update(over)
    return base


def _ctx(port: Any) -> Any:
    return SimpleNamespace(ports=None if port is None else SimpleNamespace(suggestion_apply=port))


@pytest.mark.parametrize(
    "sug_over, expected_outcome",
    [
        ({}, "applied"),
        ({"applied": 1, "status": "applied", "applied_plan_id": PLAN,
          "target_plan_revision": 3, "apply_command_id": "cmd-exec-1",
          "applied_at": NOW, "revision": 3}, "replayed"),
    ],
)
def test_success_receipt_marks_applied_and_finishes_succeeded(
    monkeypatch: pytest.MonkeyPatch,
    sug_over: dict[str, Any],
    expected_outcome: str,
) -> None:
    db = _db(*INSIGHT_TABLES)
    _seed_report(db)
    sug_kwargs: dict[str, Any] = {
        "status": "applying",
        "applied": 0,
        "revision": 2,
        "apply_command_id": "cmd-exec-1",
        "target_plan_revision": 3,
    }
    sug_kwargs.update(sug_over)
    _seed_suggestion(db, **sug_kwargs)
    db.conn.commit()
    stub = _StubPort(apply_outcome=expected_outcome)
    out = _run(_queued_apply_run(db, run_id_payload=_payload()))
    run_id = str(out["run_id"])

    async def _dispatch():
        async with _session(db) as session:
            result = await handle_run_dispatch(
                session, _envelope(run_id), ctx=_ctx(stub)
            )
            await session.commit()
            return result

    result = _run(_dispatch())

    assert result["claimed"] is True
    assert result["executed"] is True
    assert result["result"]["run_status"] == "succeeded"

    # 执行器调 port 用的命令来自冻结载荷（run_id 为真实 run）
    assert len(stub.apply_calls) == 1
    cmd = stub.apply_calls[0]
    assert cmd.run_id == run_id
    assert cmd.command_id == "cmd-exec-1"
    assert cmd.business_node_id == LIBRARY
    assert cmd.report_id == REPORT
    assert cmd.report_revision == 2
    assert cmd.source_report_hash == "a" * 64
    assert cmd.actor_account_id == ACCOUNT
    assert cmd.target_plan_id == PLAN
    assert cmd.target_plan_revision == 3
    assert stub.precheck_calls == [], "执行器不预检，直接写"

    sug = db.fetch("insight_iteration_suggestion", tenant_id=TENANT, suggestion_id=SUGGESTION)
    assert sug["applied"] == 1
    assert sug["status"] == "applied"
    assert sug["applied_plan_id"] == PLAN
    assert sug["target_plan_revision"] == 3
    assert sug["apply_command_id"] == "cmd-exec-1"
    assert sug["applied_at"] is not None
    if expected_outcome == "applied":
        assert sug["revision"] == 3, "收到 plan 回执后才 CAS +1"
    else:
        # 重放：已 applied，幂等不改（revision/status 保持）
        assert sug["revision"] == 3

    run = db.fetch("insight_workflow_run", run_id=run_id)
    assert run["status"] == "succeeded"
    assert db.count("insight_outbox_event", destination="plan") == 0


@pytest.mark.parametrize(
    ("outcome", "code"),
    [
        ("plan_revision_conflict", "E0009"),
        ("forbidden", "E0003"),
        ("plan_not_found", "E0004"),
        ("plan_state_conflict", "E0005"),
    ],
)
def test_rejected_receipt_fails_run_and_keeps_applied_zero(
    monkeypatch: pytest.MonkeyPatch, outcome: str, code: str
) -> None:
    db = _db(*INSIGHT_TABLES)
    _seed_report(db)
    _seed_suggestion(
        db, status="applying", applied=0, revision=2,
        apply_command_id="cmd-exec-1", target_plan_revision=3,
    )
    db.conn.commit()
    stub = _StubPort(apply_outcome=outcome)
    out = _run(_queued_apply_run(db, run_id_payload=_payload()))
    run_id = str(out["run_id"])

    async def _dispatch():
        async with _session(db) as session:
            result = await handle_run_dispatch(
                session, _envelope(run_id), ctx=_ctx(stub)
            )
            await session.commit()
            return result

    result = _run(_dispatch())

    assert result["executed"] is True
    assert result["result"]["status"] == "failed"
    assert result["result"]["error_code"] == code

    sug = db.fetch("insight_iteration_suggestion", tenant_id=TENANT, suggestion_id=SUGGESTION)
    assert sug["applied"] == 0, "被拒不得置 applied"
    assert sug["status"] == "failed"
    assert sug["applied_plan_id"] is None
    assert sug["revision"] == 3

    run = db.fetch("insight_workflow_run", run_id=run_id)
    assert run["status"] == "failed", "不空转/不无限重试：直接 failed"
    assert run["error_code"] == code
    attempt = db.fetch("insight_workflow_attempt", run_id=run_id)
    assert attempt["status"] == "succeeded", "执行器本身已完成（业务被拒）"
    # 没有重试派发事件
    assert db.count("insight_outbox_event", event_type="RunStateChanged") == 1


def test_port_missing_is_explicit_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """端口未装配 → 抛 503 语义异常并走 retry/dead，**绝不 succeeded**。"""
    db = _db(*INSIGHT_TABLES)
    _seed_report(db)
    _seed_suggestion(
        db, status="applying", applied=0, revision=2,
        apply_command_id="cmd-exec-1", target_plan_revision=3,
    )
    db.conn.commit()
    out = _run(_queued_apply_run(db, run_id_payload=_payload()))
    run_id = str(out["run_id"])

    async def _dispatch():
        async with _session(db) as session:
            return await handle_run_dispatch(session, _envelope(run_id), ctx=None)

    with pytest.raises(SuggestionApplyPortMissing):
        _run(_dispatch())

    run = db.fetch("insight_workflow_run", run_id=run_id)
    assert run["status"] in {"retrying", "dead"}, "显式失败，不得假装 succeeded"
    assert run["status"] != "succeeded"
    assert run["error_code"] == "SuggestionApplyPortMissing"
    sug = db.fetch("insight_iteration_suggestion", suggestion_id=SUGGESTION)
    assert sug["applied"] == 0


def test_corrupt_or_missing_payload_is_rejected() -> None:
    """冻结载荷缺失/损坏/多键 → ValidationError（不猜、不调 port）。"""
    base = _payload()
    good_run = {"run_id": "run_x", "input_ref": json.dumps(base)}
    assert insight_exec._parse_apply_payload(good_run).target_plan_id == PLAN

    for bad in (
        {"run_id": "run_x"},
        {"run_id": "run_x", "input_ref": ""},
        {"run_id": "run_x", "input_ref": "{not-json"},
        {"run_id": "run_x", "input_ref": "[]"},
        {"run_id": "run_x", "input_ref": json.dumps({**base, "extra": 1})},
        {"run_id": "run_x", "input_ref": json.dumps({**base, "target_plan_revision": 0})},
        {"run_id": "run_x", "input_ref": json.dumps({k: v for k, v in base.items() if k != "command_id"})},
    ):
        with pytest.raises(ValidationError):
            insight_exec._parse_apply_payload(bad)


def test_executor_rejects_corrupt_run_without_touching_port() -> None:
    """payload 损坏时执行器在调 port 前就失败（run 不 succeeded）。"""
    stub = _StubPort()
    run = {"tenant_id": TENANT, "run_id": "run_bad", "input_ref": "{broken"}
    with pytest.raises(ValidationError):
        _run(
            execute_suggestion_apply_run(
                object(), run, _envelope("run_bad"), _ctx(stub), lease={"lease_epoch": 1}
            )
        )
    assert stub.apply_calls == []


# ---------------------------------------------------------------------------
# 3.1 失败语义（P1-3）：failed = 未生效可换新键重试；同旧键只重放原 failed run
# ---------------------------------------------------------------------------


class TestFailedSemantics:
    def test_failed_suggestion_is_retryable_with_new_key(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db(*INSIGHT_TABLES)
        _patch(monkeypatch, db, common_db)
        _seed_report(db, revision=2)
        _seed_suggestion(
            db, status="failed", applied=0, revision=3,
            apply_command_id="cmd-fail-1", target_plan_revision=3,
        )
        db.conn.commit()
        old_run = _run(
            _queued_apply_run(
                db,
                run_id_payload=_payload(
                    command_id="cmd-fail-1", suggestion_revision=1,
                    target_plan_revision=3, report_revision=2,
                ),
            )
        )
        old_run_id = str(old_run["run_id"])
        db.conn.execute(
            "UPDATE insight_workflow_run SET status='failed', error_code='E0009'"
            " WHERE run_id=?",
            (old_run_id,),
        )
        db.conn.commit()
        stub = _StubPort()
        request = _request("data_view_export", "plan_manage")
        _wire(request, port=stub, enabled=True)

        # 同旧 key：只重放原 failed run，不预检、不建第二个 run
        old_response = Response()
        replay = _run(
            reports_route.request_suggestion_application(
                SUGGESTION, _body(), request, old_response,
                idempotency_key="cmd-fail-1", if_match=None,
            )
        )
        assert old_response.status_code == 200
        assert replay.run_id == old_run_id
        assert replay.applied is False
        assert stub.precheck_calls == []
        assert db.count("insight_workflow_run") == 1

        # 新 key：failed 允许重新发起（applied 仍是 0，未生效）
        response = Response()
        retried = _run(
            reports_route.request_suggestion_application(
                SUGGESTION, _body(target_plan_revision=4), request, response,
                idempotency_key="cmd-retry-2", if_match=None,
            )
        )
        assert response.status_code == 202
        assert retried.status == "applying"
        assert retried.applied is False
        assert retried.run_id is not None and retried.run_id != old_run_id
        assert len(stub.precheck_calls) == 1
        sug = db.fetch(
            "insight_iteration_suggestion", tenant_id=TENANT, suggestion_id=SUGGESTION
        )
        assert sug["status"] == "applying"
        assert sug["applied"] == 0
        assert sug["apply_command_id"] == "cmd-retry-2"
        assert sug["target_plan_revision"] == 4
        assert sug["revision"] == 4
        assert db.count("insight_workflow_run") == 2


# ---------------------------------------------------------------------------
# 4. 与真实 C3 适配器联测（202 → run → 执行器 → plan rev+1）
# ---------------------------------------------------------------------------


class TestRealAdapterE2E:
    def _setup(self, monkeypatch: pytest.MonkeyPatch):
        db = _db(*ALL_TABLES)
        _patch(monkeypatch, db, common_db, sa_mod, authz_mod)
        _seed_account(db)
        _seed_plan(db)
        _seed_report(db)
        _seed_suggestion(db)
        db.conn.commit()
        adapter = PlanSuggestionApplyAdapter(
            object(), authz=AccountAuthorizationAdapter(object())
        )
        request = _request("data_view_export", "plan_manage")
        _wire(request, port=adapter, enabled=True)
        return db, adapter, request

    def test_route_run_executor_converges_plan_and_suggestion(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db, adapter, request = self._setup(monkeypatch)
        response = Response()

        view = _run(
            reports_route.request_suggestion_application(
                SUGGESTION, _body(), request, response,
                idempotency_key="cmd-e2e-1", if_match="1",
            )
        )
        assert response.status_code == 202
        assert view.applied is False
        assert view.status == "applying"
        run_id = str(view.run_id)

        # 路由阶段：计划未动、建议 applying、只有派发事件（无 destination=plan）
        assert db.fetch("plan_plan", plan_id=PLAN)["revision"] == 3
        assert db.fetch("plan_plan", plan_id=PLAN)["suggestion_id"] is None
        sug = db.fetch("insight_iteration_suggestion", suggestion_id=SUGGESTION)
        assert sug["applied"] == 0 and sug["status"] == "applying" and sug["revision"] == 2
        assert db.count("insight_outbox_event", destination="plan") == 0
        assert db.count("plan_outbox_event") == 0

        async def _dispatch():
            async with _session(db) as session:
                result = await handle_run_dispatch(
                    session,
                    _envelope(run_id),
                    ctx=SimpleNamespace(ports=SimpleNamespace(suggestion_apply=adapter)),
                )
                await session.commit()
                return result

        result = _run(_dispatch())

        assert result["executed"] is True
        assert result["result"]["run_status"] == "succeeded"
        assert result["result"]["outcome"] == "applied"
        assert result["result"]["plan_revision_after"] == 4

        # plan 真的改了：rev 3 → 4 且挂上建议
        plan = db.fetch("plan_plan", plan_id=PLAN)
        assert plan["revision"] == 4
        assert plan["suggestion_id"] == SUGGESTION
        receipt = db.fetch("plan_inbox_receipt", event_id="suggestion-apply:cmd-e2e-1")
        assert receipt is not None and receipt["status"] == "processed"

        # 只有收到 plan 回执后 suggestion 才置 applied=1
        sug = db.fetch("insight_iteration_suggestion", suggestion_id=SUGGESTION)
        assert sug["applied"] == 1
        assert sug["status"] == "applied"
        assert sug["applied_at"] is not None
        assert sug["applied_plan_id"] == PLAN
        assert sug["target_plan_revision"] == 3
        assert sug["apply_command_id"] == "cmd-e2e-1"
        assert sug["revision"] == 3
        run = db.fetch("insight_workflow_run", run_id=run_id)
        assert run["status"] == "succeeded"
        assert db.count("insight_outbox_event", destination="plan") == 0
        assert db.count("plan_outbox_event") == 0

        # 重复投递：第二次派发拿不到租约（终态），不二次改 plan
        async def _redispatch():
            async with _session(db) as session:
                out = await handle_run_dispatch(
                    session, _envelope(run_id), ctx=None
                )
                await session.commit()
                return out

        again = _run(_redispatch())
        assert again["claimed"] is False
        assert again["reason"] == "not_claimable"
        assert db.fetch("plan_plan", plan_id=PLAN)["revision"] == 4
        assert db.fetch("insight_iteration_suggestion", suggestion_id=SUGGESTION)["revision"] == 3

        # 同一命令重投给 plan：Inbox 返回 replayed，plan 不再 +1
        async def _replay_port():
            frozen = json.loads(run["input_ref"])
            return await adapter.apply_suggestion(
                SuggestionApplyCommand(**{**frozen, "run_id": run_id, "trace_id": None})
            )

        replayed = _run(_replay_port())
        assert replayed.outcome == "replayed"
        assert replayed.plan_revision_after == 4
        assert db.fetch("plan_plan", plan_id=PLAN)["revision"] == 4
        assert db.count("plan_inbox_receipt") == 1

    def test_distinct_business_node_flows_through_command_run_and_plan(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """真实节点 ≠ 库根：建议/报告/计划挂在 ``node_brand_1``（library=lib_1）。

        生产 Scope 目前没有独立节点上下文字段（``node_id`` 退化为库根），
        这里只替换节点解析属性，路由/CAS/端口/执行器全部走真实实现。
        """
        from sparkrise.modules.insight.api.routes import deps as insight_deps

        node_id = "node_brand_1"
        db = _db(*ALL_TABLES)
        _patch(monkeypatch, db, common_db, sa_mod, authz_mod)
        _seed_account(db)
        _seed_plan(db, node_id=node_id)
        _seed_report(db, business_node_id=node_id)
        _seed_suggestion(db, suggestion_id=SUGGESTION, business_node_id=node_id)
        _seed_suggestion(db, suggestion_id="sug_other_node", business_node_id="node_other")
        db.conn.commit()
        monkeypatch.setattr(
            insight_deps.Scope, "node_id", property(lambda self: node_id)
        )
        adapter = PlanSuggestionApplyAdapter(
            object(), authz=AccountAuthorizationAdapter(object())
        )
        request = _request("data_view_export", "plan_manage")
        _wire(request, port=adapter, enabled=True)

        # 跨节点建议：scope 节点 node_brand_1，建议挂 node_other → 404
        with pytest.raises(NotFoundError):
            _run(
                reports_route.request_suggestion_application(
                    "sug_other_node", _body(), request, Response(),
                    idempotency_key="cmd-node-other", if_match=None,
                )
            )
        assert db.count("insight_workflow_run") == 0

        response = Response()
        view = _run(
            reports_route.request_suggestion_application(
                SUGGESTION, _body(), request, response,
                idempotency_key="cmd-node-1", if_match="1",
            )
        )
        assert response.status_code == 202
        assert view.run_id is not None
        run = db.fetch("insight_workflow_run", run_id=view.run_id)
        assert run["business_node_id"] == node_id
        assert run["business_node_id"] != LIBRARY
        assert run["library_id"] == LIBRARY
        frozen = json.loads(run["input_ref"])
        assert frozen["business_node_id"] == node_id
        assert frozen["library_id"] == LIBRARY
        assert frozen["workspace_id"] == WORKSPACE

        async def _dispatch():
            async with _session(db) as session:
                result = await handle_run_dispatch(
                    session,
                    _envelope(str(view.run_id)),
                    ctx=SimpleNamespace(
                        ports=SimpleNamespace(suggestion_apply=adapter)
                    ),
                )
                await session.commit()
                return result

        result = _run(_dispatch())
        assert result["executed"] is True
        assert result["result"]["run_status"] == "succeeded"
        assert result["result"]["outcome"] == "applied"
        plan = db.fetch("plan_plan", plan_id=PLAN)
        assert plan["revision"] == 4
        assert plan["suggestion_id"] == SUGGESTION
        assert plan["business_node_id"] == node_id
        sug = db.fetch(
            "insight_iteration_suggestion", tenant_id=TENANT, suggestion_id=SUGGESTION
        )
        assert sug["applied"] == 1
        assert sug["applied_plan_id"] == PLAN
        assert sug["business_node_id"] == node_id

    @pytest.mark.parametrize(
        ("seed_over", "expected_exc", "code", "status"),
        [
            ({"plan_revision": 4}, RevisionMismatchError, "E0009", 409),
            ({"plan_status": "confirmed"}, ConflictError, "E0005", 409),
            ({"capability_allowed": 0}, ForbiddenError, "E0003", 403),
            ({"grant": False}, ForbiddenError, "E0003", 403),
        ],
    )
    def test_real_precheck_failure_leaves_no_run_or_writes(
        self,
        monkeypatch: pytest.MonkeyPatch,
        seed_over: dict[str, Any],
        expected_exc: type[Exception],
        code: str,
        status: int,
    ) -> None:
        db = _db(*ALL_TABLES)
        _patch(monkeypatch, db, common_db, sa_mod, authz_mod)
        _seed_account(
            db, capability_allowed=seed_over.get("capability_allowed", 1),
            grant=seed_over.get("grant", True),
        )
        _seed_plan(
            db, revision=seed_over.get("plan_revision", 3),
            status=seed_over.get("plan_status", "draft"),
        )
        _seed_report(db)
        _seed_suggestion(db)
        db.conn.commit()
        adapter = PlanSuggestionApplyAdapter(
            object(), authz=AccountAuthorizationAdapter(object())
        )
        request = _request("data_view_export", "plan_manage")
        _wire(request, port=adapter, enabled=True)

        with pytest.raises(expected_exc) as err:
            _run(
                reports_route.request_suggestion_application(
                    SUGGESTION, _body(), request, Response(),
                    idempotency_key="cmd-e2e-fail", if_match=None,
                )
            )

        assert err.value.code.value == code
        assert err.value.http_status == status
        # 预检失败：不建 run、不写 outbox、不改 suggestion、不动 plan
        assert db.count("insight_workflow_run") == 0
        assert db.count("insight_outbox_event") == 0
        sug = db.fetch("insight_iteration_suggestion", suggestion_id=SUGGESTION)
        assert sug["status"] == "ready" and sug["applied"] == 0 and sug["revision"] == 1
        plan = db.fetch("plan_plan", plan_id=PLAN)
        assert plan["revision"] == seed_over.get("plan_revision", 3)
        assert plan["suggestion_id"] is None
        assert db.count("plan_inbox_receipt") == 0


# ---------------------------------------------------------------------------
# 5. 积压年龄观测（只读、同模块表）
# ---------------------------------------------------------------------------


class TestBacklogHealth:
    def test_backlog_count_and_oldest_age(self) -> None:
        import inspect

        src = inspect.getsource(health)
        assert "insight_workflow_run" in src
        # 不得跨模块 SQL：只引本模块表
        for other in ("plan_", "account_", "asset_", "production_"):
            assert f"FROM {other}" not in src

        db = _db("insight_workflow_run", "insight_outbox_event")
        runs = WorkflowRunRepository("insight")

        async def _seed():
            ids = {}
            for idx, (cmd, rt) in enumerate(
                [
                    ("cmd-old", "insight.suggestion.apply"),
                    ("cmd-mid", "insight.suggestion.apply"),
                    ("cmd-new", "insight.suggestion.apply"),
                    ("cmd-done", "insight.suggestion.apply"),
                    ("cmd-other", "insight_report"),
                ]
            ):
                async with _session(db) as session:
                    out = await runs.start(
                        session,
                        tenant_id=TENANT,
                        run_type=rt,
                        aggregate_type="insight_suggestion",
                        aggregate_id=f"sg{idx}",
                        aggregate_revision=1,
                        command_id=cmd,
                        input_payload={"idx": idx},
                        max_steps=4,
                        max_tokens=1,
                        max_cost=Decimal("0"),
                        workspace_id=WORKSPACE,
                        library_id=LIBRARY,
                        business_node_id=LIBRARY,
                    )
                    await session.commit()
                ids[cmd] = str(out["run_id"])
            return ids

        ids = _run(_seed())
        # 状态与创建时间（直接 UPDATE，避免额外派发事件/时钟依赖）
        db.conn.execute(
            "UPDATE insight_workflow_run SET status='queued', created_at=? WHERE run_id=?",
            ("2026-12-12T10:00:00.000000", ids["cmd-old"]),
        )
        db.conn.execute(
            "UPDATE insight_workflow_run SET status='running', created_at=? WHERE run_id=?",
            ("2026-12-12T10:30:00.000000", ids["cmd-mid"]),
        )
        db.conn.execute(
            "UPDATE insight_workflow_run SET status='retrying', created_at=? WHERE run_id=?",
            ("2026-12-12T11:00:00.000000", ids["cmd-new"]),
        )
        db.conn.execute(
            "UPDATE insight_workflow_run SET status='succeeded', created_at=? WHERE run_id=?",
            ("2026-12-12T01:00:00.000000", ids["cmd-done"]),
        )
        db.conn.execute(
            "UPDATE insight_workflow_run SET status='queued', created_at=? WHERE run_id=?",
            ("2026-12-12T00:00:00.000000", ids["cmd-other"]),
        )
        db.conn.commit()

        now = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)

        async def _observe():
            async with _session(db) as session:
                return await health.observe_suggestion_apply_backlog(session, now=now)

        snap = _run(_observe())
        assert snap.backlog_count == 3
        assert snap.oldest_run_id == ids["cmd-old"]
        assert snap.oldest_age_seconds == pytest.approx(2 * 3600.0)
        # 其它 run_type（insight_report）不计入
        assert ids["cmd-other"] != snap.oldest_run_id
        # 安全日志可调用（字段白名单内，不抛）
        health.log_suggestion_apply_backlog(snap)
        health.log_suggestion_apply_backlog(snap, operation_id=snap.oldest_run_id)

        async def _observe_other_tenant():
            async with _session(db) as session:
                return await health.observe_suggestion_apply_backlog(
                    session, tenant_id="t_other", now=now
                )

        empty = _run(_observe_other_tenant())
        assert empty.backlog_count == 0
        assert empty.oldest_age_seconds is None
        assert empty.oldest_run_id is None
