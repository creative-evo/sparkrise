"""跨模块 typed port 的**真调用**测试（点数冻结 / IN-07 / VR-05）。

## 这份文件守的是三个资损/假受理缺陷

| 缺陷 | 症状 | 守它的测试 |
| --- | --- | --- |
| 点数预约空转 | 生成任务不冻结点数就能跑，余额不足永远不拒 | ``TestPointsPort`` / ``TestGenerationRouteFreezes`` |
| IN-07 假受理/毒事件 | 预检失败仍建 run，或写 ``destination="plan"`` 的不可路由 outbox | ``TestSuggestionApplyRoute`` |
| VR-05 死链 | ``task_id`` 恒 ``None``，``status_url`` 指向不存在的 run | ``TestViralHandoffCreatesTask`` |

## 怎么在没 MySQL 的环境里真调

沿用 `test_mg12_execution_behaviour.py` 的做法：表结构从
``db/ddl-DB-0*.sql`` 转出来喂给 stdlib ``sqlite3``（列名写错直接
``no such column``），然后把**被测代码原样 import 进来真调**——
路由传假的 ``Request``（只含路由真正读的属性），仓储/适配器打真 SQL。

唯一的替身是 ``session_scope``：本测试把它换成「共享一个 sqlite 连接」
的会话工厂。连接设成**显式事务**模式（``isolation_level=""``），
否则「事务回滚后任务行不落库」这条断言在自动提交下无从验证。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.responses import Response

from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ErrorCode,
    InsufficientBudgetError,
    PointsInsufficientError,
    ReasonCode,
    ValidationError,
)
from sparkrise.modules.account.application.ports.points import PointsPort
from sparkrise.modules.account.infrastructure.adapters import points_port as pp_mod
from sparkrise.modules.account.infrastructure.adapters.points_port import (
    AccountPointsPort,
)
from sparkrise.modules.insight.api.routes import reports as reports_route
from sparkrise.modules.production.api.routes import tasks as tasks_route
from sparkrise.modules.production.application.ports.viral_handoff import (
    HandoffQuote,
    ViralHandoffPort,
    parse_handoff_quote,
)
from sparkrise.modules.production.infrastructure.adapters import viral_handoff as vh_mod
from sparkrise.modules.production.infrastructure.adapters.viral_handoff import (
    ProductionViralHandoffAdapter,
)
from sparkrise.modules.viral.api.routes import viral as viral_route

from tests.unit._sqlite_session import SqliteDB, SqliteSession

TENANT = "t1"
WORKSPACE = "w1"
LIBRARY = "lib1"
NOW = "2026-12-12T00:00:00"


# ---------------------------------------------------------------------------
# 夹具：真表结构 + 显式事务 + 把 session_scope 换成共享连接
# ---------------------------------------------------------------------------


def _db(*tables: str) -> SqliteDB:
    """建库。**显式事务模式**，否则回滚断言不成立。"""
    db = SqliteDB(tuple(tables))
    db.conn.isolation_level = ""
    # ``production_generate_task.create`` / ``outbox.append`` 用
    # ``... FROM DUAL``（MySQL 惯用）。``SqliteDB`` 已统一提供**恰好一行**的
    # DUAL 替身（见 ``_sqlite_session.py``）——这里**不能再插一行**：
    # 两行会让 ``INSERT ... SELECT ... FROM DUAL WHERE NOT EXISTS(...)``
    # 的幂等插入变成插 2 条（踩过）。
    # MySQL 的 ``GREATEST(...)``（防负数）在 sqlite 里没有对应内置函数。
    # 注册一个等价实现，被测 SQL 才会原样执行，而不是被测试替身改写。
    db.conn.create_function("GREATEST", -1, lambda *xs: max(xs))
    db.conn.commit()
    return db


def _factory(db: SqliteDB):
    """``session_scope(engine)`` 的替身：每次一个新会话，共享同一连接。

    **异常时回滚**——与 ``common/db.session_scope`` 同语义。
    ``_sqlite_session.SqliteDB.session_factory`` 不带这一步（它的调用方
    自己管事务），而这里要用「回滚后任务行不落库」当断言。
    """

    @asynccontextmanager
    async def _cm():
        session = SqliteSession(db.conn)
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


def _points(db: SqliteDB) -> AccountPointsPort:
    return AccountPointsPort(object())  # engine 被 monkeypatch 的 session_scope 忽略


def _seed_account(
    db: SqliteDB, *, total: int = 0, reserved: int = 0, revision: int = 1
) -> None:
    db.seed(
        "account_points_account",
        tenant_id=TENANT,
        workspace_id=None,
        updated_at=NOW,
        created_at=NOW,
        revision=revision,
        points_account_id="pacc_1",
        scope_kind="tenant",
        scope_key=TENANT,
        total_points=total,
        reserved_points=reserved,
    )
    db.conn.commit()


def _account(db: SqliteDB) -> dict:
    row = db.fetch("account_points_account", tenant_id=TENANT)
    assert row is not None
    return row


ACCOUNT_TABLES = ("account_points_account", "account_points_reservation")
PRODUCTION_TABLES = (
    "production_workflow_run",
    "production_generate_task",
    # run 进 queued 的同一事务会写一条 RunStateChanged 派发事件
    # （common/workflow.enqueue_dispatch），所以这张表必须在场。
    "production_outbox_event",
    *ACCOUNT_TABLES,
)


class TestWiring:
    """装配点只有一个（``app/ports.py``），路由不自己 ``new`` 适配器。"""

    def test_build_ports_returns_typed_ports(self) -> None:
        from sparkrise.app.ports import Ports, build_ports

        ports = build_ports(object())

        assert isinstance(ports, Ports)
        assert isinstance(ports.points, PointsPort)
        assert isinstance(ports.viral_handoff, ViralHandoffPort)

    def test_routes_do_not_construct_adapters(self) -> None:
        import inspect

        assert "AccountPointsPort(" not in inspect.getsource(tasks_route)
        assert "ProductionViralHandoffAdapter(" not in inspect.getsource(viral_route)

    def test_no_fake_reservation_id_nor_dead_outbox(self) -> None:
        """回归守卫：旧实现那两个特征（假 ID / 无人消费的 outbox）不许回来。"""
        import ast
        import inspect
        from textwrap import dedent

        # 去掉 docstring：说明文字里提到旧实现的假 ID 不算「代码里还在用」
        tree = ast.parse(dedent(inspect.getsource(tasks_route.create_generation_task)))
        node = tree.body[0]
        body = node.body[1:] if (node.body and isinstance(node.body[0], ast.Expr)) else node.body
        src = "\n".join(ast.unparse(n) for n in body)
        assert "resv_" not in src
        assert "outbox.append" not in src
        # 冻结必须走 port
        assert "points.reserve_points(" in src


# ---------------------------------------------------------------------------
# 一、PointsPort：冻结 / 结算 / 释放（真 SQL）
# ---------------------------------------------------------------------------


class TestPointsPort:
    """``AccountPointsPort`` 必须真的改 account 的两层余额。

    本类守的是**点数功能开启时**的收费行为；用 autouse fixture 把开关视为 True。
    """

    @pytest.fixture(autouse=True)
    def _points_on(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(pp_mod, "points_enabled", lambda: True)

    def test_port_protocol_is_satisfied(self) -> None:
        """实现类必须**结构上**满足 Protocol（否则装配时才发现）。"""
        assert isinstance(AccountPointsPort(object()), PointsPort)

    def test_reserve_freezes_account(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db(*ACCOUNT_TABLES)
        _patch(monkeypatch, db, pp_mod)
        _seed_account(db, total=100)

        view = _run(
            _points(db).reserve_points(
                tenant_id=TENANT,
                reserved_points=30,
                source_kind="production",
                source_ref="run_1",
                command_id="cmd_1",
            )
        )

        assert view.reserved_points == 30
        assert view.status == "reserved"
        row = db.fetch("account_points_reservation", tenant_id=TENANT, owner_run_id="run_1")
        assert row is not None and row["reservation_id"] == view.reservation_id
        acct = _account(db)
        # **两层余额**：reserved 增加，total 不动（冻结不是扣费）
        assert acct["reserved_points"] == 30
        assert acct["total_points"] == 100

    def test_reserve_rejects_insufficient_points(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """余额不足必须是 **E3002 / 409**，且不留下任何冻结行。

        契约 `03` §5：「E3002 | 409 点数 | 可用点数不足本次冻结报价」。
        不能用 E0005（那是 AI 供应商现金预算），否则前端会把「去充值」
        提示成「稍后重试」——两个完全不同的用户动作。
        """
        db = _db(*ACCOUNT_TABLES)
        _patch(monkeypatch, db, pp_mod)
        _seed_account(db, total=10)

        with pytest.raises(PointsInsufficientError) as err:
            _run(
                _points(db).reserve_points(
                    tenant_id=TENANT,
                    reserved_points=30,
                    source_kind="production",
                    source_ref="run_1",
                    command_id="cmd_1",
                )
            )

        # E3002（点数不足），不是 E0005（AI 供应商预算）——见契约 03 §5
        assert err.value.code == ErrorCode.POINTS_INSUFFICIENT
        assert err.value.code.value == "E3002"
        assert err.value.http_status == 409
        assert err.value.data.reason == ReasonCode.BUDGET_EXCEEDED
        assert db.count("account_points_reservation") == 0
        assert _account(db)["reserved_points"] == 0

    def test_reserve_is_idempotent_per_run(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """同一个 run 重复冻结**只冻一次**（否则重试扣双份）。"""
        db = _db(*ACCOUNT_TABLES)
        _patch(monkeypatch, db, pp_mod)
        _seed_account(db, total=100)

        first = _run(
            _points(db).reserve_points(
                tenant_id=TENANT,
                reserved_points=30,
                source_kind="production",
                source_ref="run_1",
                command_id="cmd_1",
            )
        )
        second = _run(
            _points(db).reserve_points(
                tenant_id=TENANT,
                reserved_points=30,
                source_kind="production",
                source_ref="run_1",
                command_id="cmd_1",
            )
        )

        assert second.reservation_id == first.reservation_id
        assert second.reused is True
        assert db.count("account_points_reservation") == 1
        assert _account(db)["reserved_points"] == 30

    def test_settle_charges_actual_points(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db(*ACCOUNT_TABLES)
        _patch(monkeypatch, db, pp_mod)
        _seed_account(db, total=100)
        view = _run(
            _points(db).reserve_points(
                tenant_id=TENANT,
                reserved_points=30,
                source_kind="production",
                source_ref="run_1",
                command_id="cmd_1",
            )
        )

        _run(
            _points(db).settle_points(
                tenant_id=TENANT, reservation_id=view.reservation_id, actual_points=20
            )
        )

        acct = _account(db)
        assert acct["reserved_points"] == 0
        assert acct["total_points"] == 80  # 只扣实际消耗
        row = db.fetch(
            "account_points_reservation",
            tenant_id=TENANT,
            reservation_id=view.reservation_id,
        )
        assert row is not None
        assert row["status"] == "settled"
        assert row["settled_points"] == 20

    def test_release_returns_points_and_is_repeatable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db(*ACCOUNT_TABLES)
        _patch(monkeypatch, db, pp_mod)
        _seed_account(db, total=100)
        view = _run(
            _points(db).reserve_points(
                tenant_id=TENANT,
                reserved_points=30,
                source_kind="production",
                source_ref="run_1",
                command_id="cmd_1",
            )
        )

        _run(
            _points(db).release_points(
                tenant_id=TENANT, reservation_id=view.reservation_id, reason="failed"
            )
        )
        _run(
            _points(db).release_points(
                tenant_id=TENANT, reservation_id=view.reservation_id, reason="failed"
            )
        )

        acct = _account(db)
        assert acct["reserved_points"] == 0
        assert acct["total_points"] == 100  # 释放不扣点
        row = db.fetch(
            "account_points_reservation",
            tenant_id=TENANT,
            reservation_id=view.reservation_id,
        )
        assert row is not None and row["status"] == "released"


# ---------------------------------------------------------------------------
# 二、PR-01：路由必须同步冻结（缺陷 B 的回归守卫）
# ---------------------------------------------------------------------------


def _request(*caps: str) -> SimpleNamespace:
    actor = SimpleNamespace(
        actor_id="acc_1",
        scope=SimpleNamespace(
            tenant_id=TENANT, workspace_id=WORKSPACE, library_id=LIBRARY
        ),
        capabilities=tuple(caps),
    )
    return SimpleNamespace(
        state=SimpleNamespace(auth=SimpleNamespace(actor=actor)),
        app=SimpleNamespace(state=SimpleNamespace(sr=None, ports=None)),
        headers={},
    )


def _generation_body(points: int = 40) -> tasks_route.CreateGenerationTaskRequest:
    return tasks_route.CreateGenerationTaskRequest(
        content_id="c1",
        script_revision_id="srev1",
        mode="script_to_video",
        quote=tasks_route.Quote(
            pricing_policy_id="pol_1", quoted_points=points
        ),
        command_id="cmd-gen-1",
    )


class TestGenerationRouteFreezes:
    """余额不足 → 拒且**任务不落库**；余额够 → 真的留下冻结行。

    守的是点数功能开启时的收费行为；用 autouse fixture 把开关视为 True。
    """

    @pytest.fixture(autouse=True)
    def _points_on(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(pp_mod, "points_enabled", lambda: True)

    def test_insufficient_points_blocks_task(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db(*PRODUCTION_TABLES)
        _patch(monkeypatch, db, pp_mod, tasks_route)
        _seed_account(db, total=5)
        request = _request("content_edit")
        request.app.state.sr = SimpleNamespace(
            engine=object(), ports=SimpleNamespace(points=_points(db))
        )

        # 路由级也必须是 E3002（同一条契约），且错误要能穿到 HTTP 层
        with pytest.raises(PointsInsufficientError) as err:
            _run(
                tasks_route.create_generation_task(
                    _generation_body(points=40), request, Response()
                )
            )
        assert err.value.code.value == "E3002"
        assert err.value.http_status == 409

        # 资损守卫：**一行都不许留**（任务、run、冻结）
        assert db.count("production_generate_task") == 0
        assert db.count("production_workflow_run") == 0
        assert db.count("account_points_reservation") == 0
        assert _account(db)["reserved_points"] == 0

    def test_success_writes_real_reservation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db(*PRODUCTION_TABLES)
        _patch(monkeypatch, db, pp_mod, tasks_route)
        _seed_account(db, total=100)
        request = _request("content_edit")
        request.app.state.sr = SimpleNamespace(
            engine=object(), ports=SimpleNamespace(points=_points(db))
        )

        view = _run(
            tasks_route.create_generation_task(
                _generation_body(points=40), request, Response()
            )
        )

        # 不再是 ``resv_<task_id>`` 这种假 ID：account 侧真有一行
        assert view.points_reservation_id is not None
        assert view.points_reservation_id.startswith("prsv_")
        reservation = db.fetch(
            "account_points_reservation",
            tenant_id=TENANT,
            reservation_id=view.points_reservation_id,
        )
        assert reservation is not None
        assert reservation["status"] == "reserved"
        assert reservation["owner_service"] == "production"
        # 任务行里记的就是这条真凭据
        task = db.fetch("production_generate_task", tenant_id=TENANT)
        assert task is not None
        assert task["points_reservation_id"] == view.points_reservation_id
        assert _account(db)["reserved_points"] == 40

    def test_missing_ports_is_explicit_503(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """端口没装配 → 503，**绝不**退化成「跳过冻结」。"""
        db = _db(*PRODUCTION_TABLES)
        _patch(monkeypatch, db, pp_mod, tasks_route)
        request = _request("content_edit")
        request.app.state.sr = SimpleNamespace(engine=object(), ports=None)

        with pytest.raises(DependencyUnavailableError) as err:
            _run(
                tasks_route.create_generation_task(
                    _generation_body(), request, Response()
                )
            )

        assert err.value.code == ErrorCode.DEPENDENCY_UNAVAILABLE
        assert db.count("production_generate_task") == 0


# ---------------------------------------------------------------------------
# 三、IN-07：预检通过才建 run + 置 applying（不再写 destination="plan" 的 outbox）
# ---------------------------------------------------------------------------

_APPLY_TABLES = (
    "insight_iteration_suggestion",
    "insight_report",
    "insight_workflow_run",
    "insight_outbox_event",
)

_OUTCOME_CODES = {
    "forbidden": "E0003",
    "plan_not_found": "E0004",
    "plan_state_conflict": "E0005",
    "plan_revision_conflict": "E0009",
    "duplicate_conflict": "E0010",
}


class _StubSuggestionApplyPort:
    """可控的 C3 端口替身：记录收到的命令并返回预设 outcome。"""

    def __init__(
        self, *, precheck_outcome: str = "applied", apply_outcome: str = "applied"
    ) -> None:
        self.precheck_outcome = precheck_outcome
        self.apply_outcome = apply_outcome
        self.precheck_calls: list[Any] = []
        self.apply_calls: list[Any] = []

    async def precheck_apply(self, command: Any) -> Any:
        from sparkrise.modules.plan.application.ports.suggestion_apply import (
            SuggestionApplyReceipt,
        )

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
            outcome=outcome, error_code=_OUTCOME_CODES.get(outcome), detail="stub"
        )

    async def apply_suggestion(self, command: Any) -> Any:
        from sparkrise.modules.plan.application.ports.suggestion_apply import (
            SuggestionApplyReceipt,
        )

        self.apply_calls.append(command)
        outcome = self.apply_outcome
        if outcome in {"applied", "replayed"}:
            return SuggestionApplyReceipt(
                outcome=outcome,
                plan_id=command.target_plan_id,
                plan_revision_after=command.target_plan_revision + 1,
                applied_plan_id=command.target_plan_id,
            )
        return SuggestionApplyReceipt(
            outcome=outcome, error_code=_OUTCOME_CODES.get(outcome), detail="stub"
        )


def _seed_report(
    db: SqliteDB,
    *,
    report_id: str = "rep_1",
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
        data_hash=b"\x01" * 32,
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
    status: str = "ready",
    applied: int = 0,
    report_id: str | None = "rep_1",
    source_report_revision: int = 1,
    revision: int = 1,
    apply_command_id: str | None = None,
    target_plan_revision: int | None = None,
) -> None:
    db.seed(
        "insight_iteration_suggestion",
        tenant_id=TENANT,
        workspace_id=WORKSPACE,
        suggestion_id="sug_1",
        library_id=LIBRARY,
        report_id=report_id,
        feature_json="{}",
        suggestion="把开场改成提问",
        applied=applied,
        applied_at=None,
        applied_plan_id=None,
        created_at=NOW,
        updated_at=NOW,
        revision=revision,
        source_report_revision=source_report_revision,
        strategy_version="v1",
        apply_command_id=apply_command_id,
        status=status,
        target_plan_revision=target_plan_revision,
        business_node_id=LIBRARY,
    )
    db.conn.commit()


def _apply_request(stub: _StubSuggestionApplyPort, *caps: str) -> SimpleNamespace:
    request = _request(*caps)
    request.app.state.sr = SimpleNamespace(
        engine=object(),
        settings=SimpleNamespace(in07_apply_enabled=True),
        ports=SimpleNamespace(suggestion_apply=stub),
    )
    return request


def _apply_body(**over: Any) -> Any:
    base: dict[str, Any] = dict(
        target_plan_id="pln_1", target_plan_revision=3, confirmed=True
    )
    base.update(over)
    return reports_route.ApplyRequest(**base)


class TestSuggestionApplyRoute:
    """IN-07：不能只回一句「已受理」；预检通过才建 run + applying。"""

    def test_precheck_then_run_and_applying_with_no_plan_outbox(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sparkrise.common import db as common_db

        db = _db(*_APPLY_TABLES)
        _patch(monkeypatch, db, common_db)
        _seed_report(db)
        _seed_suggestion(db)
        stub = _StubSuggestionApplyPort()
        request = _apply_request(stub, "data_view_export", "plan_manage")
        response = Response()

        view = _run(
            reports_route.request_suggestion_application(
                "sug_1",
                _apply_body(),
                request,
                response,
                idempotency_key="cmd-apply-1",
                if_match="1",
            )
        )

        # 1) 预检真的调了 C3 端口，且命令带的是建议行的真实 business_node_id
        assert len(stub.precheck_calls) == 1
        cmd = stub.precheck_calls[0]
        assert cmd.business_node_id == LIBRARY
        assert cmd.workspace_id == WORKSPACE
        assert cmd.target_plan_id == "pln_1"
        assert cmd.target_plan_revision == 3
        assert cmd.command_id == "cmd-apply-1"
        assert cmd.report_id == "rep_1"
        assert cmd.report_revision == 1
        assert stub.apply_calls == [], "路由只预检，写入归 worker 执行器"

        # 2) 真实存在、可轮询的 run；冻结载荷在 input_ref（无 input_payload 列）
        assert view.applied is False
        assert view.status == "applying"
        assert response.status_code == 202
        assert view.run_id is not None
        run = db.fetch("insight_workflow_run", tenant_id=TENANT, run_id=view.run_id)
        assert run is not None
        assert run["run_type"] == "insight.suggestion.apply"
        assert run["status"] == "queued"
        assert run["business_node_id"] == LIBRARY, "不得用 scope.library_id 顶替节点"
        assert view.status_url == f"/api/v1/insight/runs/{view.run_id}"
        import json as _json

        frozen = _json.loads(run["input_ref"])
        assert frozen["business_node_id"] == LIBRARY
        assert frozen["report_id"] == "rep_1"
        assert frozen["report_revision"] == 1
        assert frozen["command_id"] == "cmd-apply-1"
        assert frozen["target_plan_id"] == "pln_1"
        assert frozen["target_plan_revision"] == 3
        assert frozen["suggestion_revision"] == 1

        # 3) suggestion 被 CAS 置 applying（applied 仍为 0）
        sug = db.fetch("insight_iteration_suggestion", tenant_id=TENANT, suggestion_id="sug_1")
        assert sug is not None
        assert sug["status"] == "applying"
        assert sug["applied"] == 0
        assert sug["apply_command_id"] == "cmd-apply-1"
        assert sug["target_plan_revision"] == 3
        assert sug["revision"] == 2

        # 4) 不再写 destination="plan" 的毒事件；只有 run 派发事件
        assert (
            db.count("insight_outbox_event", event_type="insight.suggestion.apply.requested")
            == 0
        )
        assert db.count("insight_outbox_event", destination="plan") == 0
        dispatch = db.fetch(
            "insight_outbox_event", tenant_id=TENANT, event_type="RunStateChanged"
        )
        assert dispatch is not None
        assert dispatch["destination"] == "sr.run.dispatch.insight"
        assert db.count("insight_outbox_event") == 1

    def test_replay_same_idempotency_key_returns_same_run(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sparkrise.common import db as common_db

        db = _db(*_APPLY_TABLES)
        _patch(monkeypatch, db, common_db)
        _seed_report(db)
        _seed_suggestion(db)
        stub = _StubSuggestionApplyPort()
        request = _apply_request(stub, "data_view_export", "plan_manage")

        first = _run(
            reports_route.request_suggestion_application(
                "sug_1", _apply_body(), request, Response(),
                idempotency_key="cmd-apply-1", if_match="1",
            )
        )
        response = Response()
        second = _run(
            reports_route.request_suggestion_application(
                "sug_1", _apply_body(), request, response,
                idempotency_key="cmd-apply-1", if_match=None,
            )
        )

        assert second.run_id == first.run_id
        assert response.status_code == 200
        assert second.applied is False
        assert db.count("insight_workflow_run") == 1
        assert db.count("insight_outbox_event") == 1
        # 重放不再调预检、不再改 suggestion 的 revision
        assert len(stub.precheck_calls) == 1
        sug = db.fetch("insight_iteration_suggestion", tenant_id=TENANT, suggestion_id="sug_1")
        assert sug is not None and sug["revision"] == 2

    def test_applied_suggestion_replays_200_without_new_run(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sparkrise.common import db as common_db

        db = _db(*_APPLY_TABLES)
        _patch(monkeypatch, db, common_db)
        _seed_report(db)
        _seed_suggestion(db, status="applied", applied=1)
        stub = _StubSuggestionApplyPort()
        request = _apply_request(stub, "data_view_export", "plan_manage")
        response = Response()

        view = _run(
            reports_route.request_suggestion_application(
                "sug_1", _apply_body(), request, response,
                idempotency_key="cmd-apply-1", if_match=None,
            )
        )

        assert response.status_code == 200
        assert view.applied is True
        assert view.accepted is False
        assert view.run_id is None
        assert stub.precheck_calls == []
        assert db.count("insight_workflow_run") == 0

    @pytest.mark.parametrize(
        ("outcome", "error_cls", "code", "status"),
        [
            ("forbidden", "ForbiddenError", "E0003", 403),
            ("plan_not_found", "NotFoundError", "E0004", 404),
            ("plan_revision_conflict", "RevisionMismatchError", "E0009", 409),
            ("plan_state_conflict", "ConflictError", "E0005", 409),
        ],
    )
    def test_precheck_failure_writes_nothing(
        self,
        monkeypatch: pytest.MonkeyPatch,
        outcome: str,
        error_cls: str,
        code: str,
        status: int,
    ) -> None:
        from sparkrise.common import db as common_db
        from sparkrise.common.contracts import errors as err_mod

        db = _db(*_APPLY_TABLES)
        _patch(monkeypatch, db, common_db)
        _seed_report(db)
        _seed_suggestion(db)
        stub = _StubSuggestionApplyPort(precheck_outcome=outcome)
        request = _apply_request(stub, "data_view_export", "plan_manage")

        with pytest.raises(getattr(err_mod, error_cls)) as err:
            _run(
                reports_route.request_suggestion_application(
                    "sug_1", _apply_body(), request, Response(),
                    idempotency_key="cmd-apply-1", if_match=None,
                )
            )

        assert err.value.code.value == code
        assert err.value.http_status == status
        # 预检失败：无 run、无 outbox、suggestion 原样（仍 ready / revision=1）
        assert db.count("insight_workflow_run") == 0
        assert db.count("insight_outbox_event") == 0
        sug = db.fetch("insight_iteration_suggestion", tenant_id=TENANT, suggestion_id="sug_1")
        assert sug is not None
        assert sug["status"] == "ready"
        assert sug["applied"] == 0
        assert sug["apply_command_id"] is None
        assert sug["revision"] == 1


# ---------------------------------------------------------------------------
# 四、VR-05：交接必须建真任务（缺陷 D 的回归守卫）
# ---------------------------------------------------------------------------


def _handoff_kwargs(**over: Any) -> dict[str, Any]:
    base = dict(
        tenant_id=TENANT,
        workspace_id=WORKSPACE,
        library_id=LIBRARY,
        business_node_id=LIBRARY,
        viral_id="vir_1",
        version_id="vver_1",
        version_hash="a" * 64,
        source_revision=1,
        quote=HandoffQuote(pricing_policy_id="pol_1", quoted_points=25),
        command_id="viral-handoff:vver_1",
        confirmed=True,
    )
    base.update(over)
    return base


class TestViralHandoffCreatesTask:
    @pytest.fixture(autouse=True)
    def _points_on(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(pp_mod, "points_enabled", lambda: True)

    def test_adapter_is_protocol_shaped(self) -> None:
        adapter = ProductionViralHandoffAdapter(object(), points=_points(_db()))
        assert isinstance(adapter, ViralHandoffPort)

    def test_adapter_creates_run_task_and_reservation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db(*PRODUCTION_TABLES)
        _patch(monkeypatch, db, pp_mod, vh_mod)
        _seed_account(db, total=100)
        adapter = ProductionViralHandoffAdapter(object(), points=_points(db))

        view = _run(adapter.accept_viral_handoff(**_handoff_kwargs()))

        assert view.created is True
        task = db.fetch("production_generate_task", tenant_id=TENANT)
        assert task is not None
        assert task["task_id"] == view.task_id
        run = db.fetch("production_workflow_run", tenant_id=TENANT, run_id=view.run_id)
        assert run is not None
        assert run["run_type"] == "production.viral_handoff"
        assert task["workflow_run_id"] == view.run_id
        assert view.points_reservation_id is not None
        assert db.count("account_points_reservation") == 1
        assert _account(db)["reserved_points"] == 25

    def test_adapter_requires_points_port(self) -> None:
        """没装配点数端口就不许建任务（否则又是一条免费生成的后门）。"""
        adapter = ProductionViralHandoffAdapter(object(), points=None)

        with pytest.raises(DependencyUnavailableError):
            _run(adapter.accept_viral_handoff(**_handoff_kwargs()))

    def test_quote_must_be_priced(self) -> None:
        for bad in ({}, {"pricing_policy_id": "p", "quoted_points": 0}):
            with pytest.raises(ValidationError):
                parse_handoff_quote(bad)

    def test_route_returns_real_task_and_run(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sparkrise.common import db as common_db

        db = _db(
            "viral_viral",
            "viral_viral_version",
            "viral_viral_video",
            *PRODUCTION_TABLES,
        )
        _patch(monkeypatch, db, common_db, pp_mod, vh_mod)
        _seed_account(db, total=100)
        db.seed(
            "viral_viral",
            tenant_id=TENANT,
            workspace_id=WORKSPACE,
            viral_id="vir_1",
            library_id=LIBRARY,
            source_url="",
            import_type="text",
            source_key="",
            source_text="原文",
            structure_json="{}",
            hooks="[]",
            adapted_script="仿写",
            status="ready",
            degrades="[]",
            compliance_confirmed=1,
            infringement_risk=0,
            error_code="",
            created_at=NOW,
            updated_at=NOW,
            revision=1,
            source_revision=3,
            source_hash=b"0" * 32,
            rights_declaration="{}",
            workflow_run_id=None,
            last_run_version=0,
            source_object_id=None,
            current_version_id="vver_1",
            deleted_at=None,
            business_node_id=LIBRARY,
        )
        db.seed(
            "viral_viral_version",
            tenant_id=TENANT,
            workspace_id=WORKSPACE,
            version_id="vver_1",
            viral_id="vir_1",
            library_id=LIBRARY,
            version_no=1,
            adapted_script="仿写",
            write_style="real_life",
            target_platform="douyin",
            knowledge_ids="[]",
            producible=1,
            created_at=NOW,
            updated_at=NOW,
            revision=1,
            model_version_id=None,
            model_snapshot="{}",
            prompt_version_id=None,
            workflow_version_id=None,
            input_hash=b"0" * 32,
            source_snapshot="{}",
            confirmed_by="acc_1",
            confirmed_at=NOW,
            status="confirmed",
            business_node_id=LIBRARY,
        )
        db.conn.commit()

        adapter = ProductionViralHandoffAdapter(object(), points=_points(db))
        request = _request("content_edit")
        request.headers = {"idempotency-key": "idem-handoff-0001"}
        request.app.state.sr = SimpleNamespace(
            engine=object(),
            ports=SimpleNamespace(points=_points(db), viral_handoff=adapter),
        )

        view = _run(
            viral_route.handoff_to_production(
                "vver_1",
                viral_route.HandoffRequest(
                    quote={
                        "pricing_policy_id": "pol_1",
                        "quoted_points": 25,
                        "quote_id": "quo_1",
                    },
                    confirmed=True,
                ),
                request,
            )
        )

        # 缺陷 D 的三条断言
        assert view.task_id is not None
        assert db.fetch("production_generate_task", tenant_id=TENANT) is not None
        assert view.status_url == f"/api/v1/production/runs/{view.run_id}"
        assert (
            db.fetch("production_workflow_run", tenant_id=TENANT, run_id=view.run_id)
            is not None
        )
        vv = db.fetch("viral_viral_video", tenant_id=TENANT)
        assert vv is not None
        assert vv["task_id"] == view.task_id
        assert vv["production_run_ref"] == view.run_id
