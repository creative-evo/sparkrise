"""`VR-01` 导入受理（D1 修复）：202 严格 `RunAccepted` + 真实 run + 执行器。

依据：`31:155`（VR-01 行）、`31` §4/§27、用户 2026-12-21 对 D1 的裁决
（`archive/process-docs/doc-retire-20270101/workplans/market-data-w0/w0-decision-and-contract-delta.md` §4.3）。

被测的是**真的**路由函数 + **真的**仓储/工作流 SQL（用 `tests/unit/_sqlite_session`
从 `db/ddl-DB-*.sql` 转出的 sqlite 表结构），只把 `session_scope` 换成共享连接。

覆盖：
1. 202 形状 = 严格 `RunAccepted`（无 ``viral_id``），同 UoW 落 viral + workflow_run + Outbox；
2. 同 Idempotency-Key 重放回原 run（不建第二条、不建第二个 run）；
3. 同来源重复导入回原受理（不二次扣费/不二次建 run）；
4. 缺 Idempotency-Key → 422 E0001；缺 model_version_id/quote → 422；
5. 缺 rights_declaration → 400 保留；
6. 执行器：有文本 → 写结构 + 收尾 run；重复投递幂等；缺文本 → 显式失败不写假结构。
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError as PydanticValidationError

from sparkrise.common import external_ports
from sparkrise.common.contracts.envelopes import ModuleName, Scope
from sparkrise.common.contracts.errors import (
    ErrorCode,
    ForbiddenError,
    IdempotencyKeyReusedError,
    ValidationError,
)
from sparkrise.common.external_ports import CAP_VIRAL_ANALYZE, PortNotConfiguredError
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.viral.api.routes import viral as viral_route
from sparkrise.modules.viral.application.run_executor import (
    execute_viral_analyze_run,
)
from sparkrise.modules.viral.infrastructure.adapters.analyzer import _extract_text
from tests.unit._sqlite_session import SqliteDB, SqliteSession

TENANT = "t1"
WORKSPACE = "w1"
LIBRARY = "lib1"
NODE = "node_1"
MODEL_VERSION = "mv_viral_1"
QUOTE = {"quote_id": "viral-import", "action": "viral.import", "cost_points": 0}
RIGHTS = {"basis": "self_owned", "declared_via": "unit_test"}
TEXT = "开场三秒抛出反常识结论。\n中段用对比撑住可信度。"
FAKE_STRUCTURE = {"hook": "反常识开场", "rhythm": "快切"}
IDEM_KEY = "viral-import-key-00000001"

TABLES = (
    "viral_viral",
    "viral_workflow_run",
    "viral_workflow_event",
    "viral_workflow_attempt",
    "viral_outbox_event",
)


# ---------------------------------------------------------------------------
# 夹具：真表结构 + 显式事务 + 共享连接
# ---------------------------------------------------------------------------


def _db() -> SqliteDB:
    db = SqliteDB(TABLES)
    # 显式事务：异常时 rollback 才能验证「同键异体不落新素材」
    db.conn.isolation_level = ""
    db.conn.commit()
    return db


def _factory(db: SqliteDB):
    @asynccontextmanager
    async def _cm():
        session = SqliteSession(db.conn)
        try:
            yield session
        except Exception:
            await session.rollback()
            raise

    def _scope(_engine: Any):
        return _cm()

    return _scope


@pytest.fixture()
def db() -> Any:
    database = _db()
    try:
        yield database
    finally:
        database.close()


@pytest.fixture()
def patched(monkeypatch: pytest.MonkeyPatch, db: SqliteDB) -> SqliteDB:
    from sparkrise.common import db as common_db

    monkeypatch.setattr(common_db, "session_scope", _factory(db), raising=True)
    return db


@pytest.fixture(autouse=True)
def _clean_ports() -> Any:
    external_ports.reset_ports()
    yield
    external_ports.reset_ports()


def _request(*caps: str, idem_key: str | None = IDEM_KEY) -> SimpleNamespace:
    actor = SimpleNamespace(
        actor_id="acc_1",
        scope=SimpleNamespace(
            tenant_id=TENANT, workspace_id=WORKSPACE, library_id=LIBRARY
        ),
        capabilities=tuple(caps),
    )
    return SimpleNamespace(
        state=SimpleNamespace(auth=SimpleNamespace(actor=actor)),
        app=SimpleNamespace(state=SimpleNamespace(sr=SimpleNamespace(engine=object()))),
        headers={} if idem_key is None else {"idempotency-key": idem_key},
    )


def _body(**overrides: Any) -> viral_route.ImportItemRequest:
    payload: dict[str, Any] = {
        "import_type": "text",
        "business_node_id": NODE,
        "rights_declaration": dict(RIGHTS),
        "model_version_id": MODEL_VERSION,
        "quote": dict(QUOTE),
        "source_text": TEXT,
        "compliance_confirmed": True,
    }
    payload.update(overrides)
    return viral_route.ImportItemRequest(**payload)


def _accept(body: viral_route.ImportItemRequest, request: SimpleNamespace) -> Any:
    return asyncio.run(viral_route.import_viral_item(body, request))


def _request_for_run(run_id: str, *, idem_key: str = IDEM_KEY) -> SimpleNamespace:
    return _request("plan_manage", idem_key=idem_key)


# ---------------------------------------------------------------------------
# 1. 路由合同
# ---------------------------------------------------------------------------


class TestViralImportRoute:
    def test_route_is_202_strict_run_accepted(self) -> None:
        route = next(
            r
            for r in viral_route.router.routes
            if r.path == "/api/v1/viral/viral-items" and "POST" in r.methods
        )
        assert route.status_code == 202
        assert route.response_model is viral_route.RunAccepted
        assert set(viral_route.RunAccepted.model_fields) == {
            "owner_service",
            "run_id",
            "command_id",
            "status_url",
            "events_url",
            "status",
            "revision",
        }
        assert "viral_id" not in viral_route.RunAccepted.model_fields

    def test_accept_returns_run_receipt_without_viral_id(self, patched: SqliteDB) -> None:
        view = _accept(_body(), _request("plan_manage"))

        assert isinstance(view, viral_route.RunAccepted)
        dumped = view.model_dump()
        assert set(dumped) == {
            "owner_service",
            "run_id",
            "command_id",
            "status_url",
            "events_url",
            "status",
            "revision",
        }
        assert "viral_id" not in dumped
        assert view.owner_service == "viral"
        assert view.command_id == f"run:{IDEM_KEY}"
        assert view.status == "queued"
        assert view.status_url == f"/api/v1/viral/runs/{view.run_id}"
        assert view.events_url == f"/api/v1/viral/runs/{view.run_id}/events"

    def test_one_uow_writes_viral_run_and_outbox(
        self, patched: SqliteDB
    ) -> None:
        view = _accept(_body(), _request("plan_manage"))

        virus = patched.fetch("viral_viral", tenant_id=TENANT)
        assert virus is not None
        assert virus["status"] == "imported"
        assert virus["workflow_run_id"] == view.run_id
        assert virus["import_type"] == "text"
        structure = json.loads(virus["structure_json"])
        assert structure["status"] == "pending_analysis"

        run = patched.fetch("viral_workflow_run", tenant_id=TENANT)
        assert run is not None
        assert run["run_id"] == view.run_id
        assert run["run_type"] == "viral_analyze"
        assert run["aggregate_type"] == "viral"
        assert run["aggregate_id"] == virus["viral_id"]
        assert run["command_id"] == f"run:{IDEM_KEY}"
        assert run["status"] == "queued"

        events = patched.conn.execute(
            'SELECT event_type, destination, payload, aggregate_type, aggregate_id'
            "  FROM viral_outbox_event"
        ).fetchall()
        assert len(events) == 1
        event_type, destination, payload_raw, agg_type, agg_id = events[0]
        assert event_type == "RunStateChanged"
        assert destination == "sr.run.dispatch.viral"
        assert agg_type == "workflow_run"
        assert agg_id == view.run_id
        envelope = json.loads(payload_raw)
        assert envelope["run_id"] == view.run_id
        assert envelope["owner"] == "viral"
        assert envelope["payload"]["run_type"] == "viral_analyze"
        assert envelope["payload"]["aggregate_id"] == virus["viral_id"]
        # 用户原文不进队列/Outbox
        assert TEXT not in payload_raw

    def test_missing_idempotency_key_is_422(self, patched: SqliteDB) -> None:
        with pytest.raises(ValidationError) as exc:
            _accept(_body(), _request("plan_manage", idem_key=None))
        assert exc.value.code is ErrorCode.INVALID_ARGUMENT
        assert exc.value.http_status == 422
        assert patched.count("viral_viral") == 0
        assert patched.count("viral_workflow_run") == 0

    def test_requires_plan_manage(self, patched: SqliteDB) -> None:
        with pytest.raises(ForbiddenError):
            _accept(_body(), _request("content_edit"))
        assert patched.count("viral_viral") == 0
        assert patched.count("viral_workflow_run") == 0

    def test_request_requires_model_version_and_quote(self) -> None:
        with pytest.raises(PydanticValidationError):
            viral_route.ImportItemRequest(
                import_type="text",
                business_node_id=NODE,
                rights_declaration=dict(RIGHTS),
                quote=dict(QUOTE),
                source_text=TEXT,
            )
        with pytest.raises(PydanticValidationError):
            viral_route.ImportItemRequest(
                import_type="text",
                business_node_id=NODE,
                rights_declaration=dict(RIGHTS),
                model_version_id=MODEL_VERSION,
                source_text=TEXT,
            )
        # import_type 白名单只放行 url / file / text
        with pytest.raises(PydanticValidationError):
            _body(import_type="object")

    def test_missing_rights_declaration_keeps_400(self, patched: SqliteDB) -> None:
        with pytest.raises(ValidationError) as exc:
            _accept(_body(rights_declaration={}), _request("plan_manage"))
        assert exc.value.http_status == 400
        assert "rights_declaration" in exc.value.message
        assert patched.count("viral_viral") == 0
        assert patched.count("viral_workflow_run") == 0

    def test_import_type_requires_matching_source(self, patched: SqliteDB) -> None:
        cases = (
            {"import_type": "url", "source_text": None},
            {"import_type": "text", "source_text": None},
            {"import_type": "file", "source_text": None, "source_object_id": None},
        )
        for overrides in cases:
            with pytest.raises(ValidationError):
                _accept(_body(**overrides), _request("plan_manage"))
        assert patched.count("viral_viral") == 0

    def test_file_import_maps_to_internal_object(self, patched: SqliteDB) -> None:
        view = _accept(
            _body(
                import_type="file",
                source_text=None,
                source_object_id="obj_viral_1",
            ),
            _request("plan_manage"),
        )
        assert "viral_id" not in view.model_dump()
        row = patched.fetch("viral_viral", tenant_id=TENANT)
        assert row is not None
        # 合同 file → 内部仓储/表的 object 语义（source_object_id）
        assert row["import_type"] == "object"
        assert row["source_object_id"] == "obj_viral_1"

    def test_replay_same_key_returns_same_run(self, patched: SqliteDB) -> None:
        first = _accept(_body(), _request("plan_manage"))
        second = _accept(_body(), _request("plan_manage"))

        assert second.run_id == first.run_id
        assert second.command_id == first.command_id
        assert second.status == first.status
        assert patched.count("viral_viral") == 1
        assert patched.count("viral_workflow_run") == 1
        assert patched.count("viral_outbox_event") == 1

    def test_repeat_source_new_key_returns_original_run(self, patched: SqliteDB) -> None:
        """同一来源重复导入：回原受理，不建第二条素材、不二次建 run。"""
        first = _accept(
            _body(), _request("plan_manage", idem_key="viral-import-key-00000001")
        )
        second = _accept(
            _body(), _request("plan_manage", idem_key="viral-import-key-00000002")
        )

        assert second.run_id == first.run_id
        assert second.command_id == first.command_id
        assert patched.count("viral_viral") == 1
        assert patched.count("viral_workflow_run") == 1

    def test_same_key_different_source_conflicts_without_new_viral(
        self, patched: SqliteDB
    ) -> None:
        _accept(_body(source_text="第一份文案"), _request("plan_manage"))
        with pytest.raises(IdempotencyKeyReusedError) as exc:
            _accept(_body(source_text="另一份完全不同的文案"), _request("plan_manage"))
        assert exc.value.code is ErrorCode.IDEMPOTENCY_KEY_REUSED
        assert exc.value.http_status == 409
        # 新素材随 UoW 回滚，原素材与 run 都不变
        assert patched.count("viral_viral") == 1
        assert patched.count("viral_workflow_run") == 1
        row = patched.fetch("viral_viral", tenant_id=TENANT)
        assert row is not None and row["source_text"] == "第一份文案"

    def test_legacy_record_without_run_gets_stable_run(
        self, patched: SqliteDB
    ) -> None:
        """历史 201 老记录（无 run）：补建一次分析 run 并回 202，重复调用不再建。"""
        from datetime import UTC, datetime

        from sparkrise.modules.viral.infrastructure.persistence.repositories import (
            ViralRepository,
        )

        now = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)

        async def _seed_legacy() -> str:
            async with _factory(patched)(None) as session:
                repo = ViralRepository()
                created = await repo.import_source(
                    session,
                    tenant_id=TENANT,
                    workspace_id=WORKSPACE,
                    library_id=LIBRARY,
                    business_node_id=NODE,
                    import_type="text",
                    structure={"status": "pending_analysis", "schema_version": 1},
                    hooks=[],
                    rights_declaration=dict(RIGHTS),
                    source_text=TEXT,
                    compliance_confirmed=True,
                )
                await session.commit()
                return str(created["viral_id"])

        legacy_id = asyncio.run(_seed_legacy())
        assert patched.fetch("viral_viral", viral_id=legacy_id)["workflow_run_id"] is None

        first = _accept(_body(), _request("plan_manage", idem_key="viral-import-key-00000003"))
        second = _accept(_body(), _request("plan_manage", idem_key="viral-import-key-00000004"))

        assert first.run_id == second.run_id
        assert first.command_id == f"run:viral-import:{legacy_id}"
        row = patched.fetch("viral_viral", viral_id=legacy_id)
        assert row["workflow_run_id"] == first.run_id
        assert patched.count("viral_viral") == 1
        assert patched.count("viral_workflow_run") == 1
        assert patched.fetch("viral_workflow_run")["run_type"] == "viral_analyze"
        assert now.year == 2026  # 仅固定时钟基准，无业务断言


# ---------------------------------------------------------------------------
# 2. 执行器：("viral", "viral_analyze")
# ---------------------------------------------------------------------------


def _start_and_lease(db: SqliteDB, viral_id: str, *, command_id: str) -> tuple[dict, dict]:
    runs = WorkflowRunRepository("viral")

    async def _go() -> tuple[dict, dict]:
        async with _factory(db)(None) as session:
            started = await runs.start(
                session,
                tenant_id=TENANT,
                run_type="viral_analyze",
                aggregate_type="viral",
                aggregate_id=viral_id,
                aggregate_revision=1,
                command_id=command_id,
                input_payload={"viral_id": viral_id},
                max_steps=20,
                max_tokens=1,
                max_cost=0,
                workspace_id=WORKSPACE,
                library_id=LIBRARY,
                business_node_id=NODE,
            )
            await session.commit()
            lease = await runs.acquire_lease(
                session,
                tenant_id=TENANT,
                run_id=str(started["run_id"]),
                worker_id="w-test",
            )
            run = await runs.get(session, tenant_id=TENANT, run_id=str(started["run_id"]))
            await session.commit()
            assert run is not None
            return run, lease

    return asyncio.run(_go())


def _execute(db: SqliteDB, run: dict, lease: dict) -> tuple[dict | None, Exception | None]:
    envelope = SimpleNamespace(
        scope=SimpleNamespace(tenant_id=TENANT), payload={}, trace_id="tr-test"
    )

    async def _go() -> dict:
        async with _factory(db)(None) as session:
            try:
                result = await execute_viral_analyze_run(
                    session, run, envelope, None, lease=lease
                )
                await session.commit()
                return result
            except Exception as exc:  # noqa: BLE001 - 测试要区分「返回失败」与「抛错」
                await session.rollback()
                raise exc

    try:
        return asyncio.run(_go()), None
    except Exception as exc:  # noqa: BLE001
        return None, exc


class TestViralAnalyzeExecutor:
    def _import_text(self, db: SqliteDB) -> tuple[str, str]:
        view = _accept(_body(), _request("plan_manage"))
        virus = db.fetch("viral_viral", tenant_id=TENANT)
        assert virus is not None
        return str(virus["viral_id"]), view.run_id

    def test_text_run_writes_structure_and_converges(self, patched: SqliteDB) -> None:
        viral_id, run_id = self._import_text(patched)
        external_ports.register_port(
            CAP_VIRAL_ANALYZE,
            lambda **kwargs: {
                "structure": FAKE_STRUCTURE,
                "hooks": [{"type": "hook", "span": "0-3s"}],
                "degrades": None,
            },
        )
        run, lease = _start_and_lease(patched, viral_id, command_id="run:exec-1")
        # 该素材已绑定原 run；这里用新 run 驱动同一素材，验证执行器自身只看 aggregate_id
        assert run["run_id"] != run_id

        result, error = _execute(patched, run, lease)

        assert error is None, error
        assert result is not None
        assert result["run_status"] == "succeeded"
        virus = patched.fetch("viral_viral", viral_id=viral_id)
        assert virus["status"] == "structured"
        assert json.loads(virus["structure_json"]) == FAKE_STRUCTURE
        assert json.loads(virus["hooks"]) == [{"type": "hook", "span": "0-3s"}]
        run_row = patched.fetch("viral_workflow_run", run_id=run["run_id"])
        assert run_row["status"] == "succeeded"
        assert run_row["result_ref"] == viral_id

    def test_executor_is_idempotent_on_duplicate_delivery(
        self, patched: SqliteDB
    ) -> None:
        viral_id, _ = self._import_text(patched)
        external_ports.register_port(
            CAP_VIRAL_ANALYZE,
            lambda **kwargs: {"structure": FAKE_STRUCTURE, "hooks": [], "degrades": None},
        )
        run1, lease1 = _start_and_lease(patched, viral_id, command_id="run:exec-a")
        result1, error1 = _execute(patched, run1, lease1)
        assert error1 is None and result1["run_status"] == "succeeded"
        structured = patched.fetch("viral_viral", viral_id=viral_id)
        assert structured["status"] == "structured"

        # 第二次投递（新 run，同一素材已 structured）：收敛 succeeded，不覆盖结构
        run2, lease2 = _start_and_lease(patched, viral_id, command_id="run:exec-b")
        result2, error2 = _execute(patched, run2, lease2)

        assert error2 is None
        assert result2["run_status"] == "succeeded"
        assert result2.get("unchanged") is True
        run2_row = patched.fetch("viral_workflow_run", run_id=run2["run_id"])
        assert run2_row["status"] == "succeeded"
        after = patched.fetch("viral_viral", viral_id=viral_id)
        assert after["status"] == "structured"
        assert after["structure_json"] == structured["structure_json"]
        assert after["revision"] == structured["revision"]

    def test_missing_text_fails_explicitly_without_fake_structure(
        self, patched: SqliteDB
    ) -> None:
        """URL 导入没有可读文本：不抓取、不猜结构 → run failed，素材保持占位。"""
        view = _accept(
            _body(
                import_type="url",
                source_text=None,
                source_url="https://www.douyin.com/video/7300000000000000000",
            ),
            _request("plan_manage"),
        )
        virus = patched.fetch("viral_viral", tenant_id=TENANT)
        assert virus is not None
        viral_id = str(virus["viral_id"])
        # 端口实现与真实 adapter 同一判定：缺文本即 ValidationError
        external_ports.register_port(
            CAP_VIRAL_ANALYZE, lambda **kwargs: _extract_text(kwargs.get("payload"))
        )
        run, lease = _start_and_lease(patched, viral_id, command_id="run:exec-url")

        result, error = _execute(patched, run, lease)

        assert error is None
        assert result["run_status"] == "failed"
        assert result["error_code"] == "E7001"
        assert result["reason"] == "missing_text"
        run_row = patched.fetch("viral_workflow_run", run_id=run["run_id"])
        assert run_row["status"] == "failed"
        assert run_row["error_code"] == "E7001"
        after = patched.fetch("viral_viral", viral_id=viral_id)
        assert after["status"] == "imported"
        assert json.loads(after["structure_json"]) == {
            "status": "pending_analysis",
            "schema_version": 1,
        }
        assert json.loads(after["hooks"]) == []
        # 导入时建出的 run 也没被假成功
        initial_run = patched.fetch("viral_workflow_run", run_id=view.run_id)
        assert initial_run["status"] == "queued"

    def test_unconfigured_port_does_not_fake_success(self, patched: SqliteDB) -> None:
        viral_id, _ = self._import_text(patched)
        external_ports.reset_ports()
        run, lease = _start_and_lease(patched, viral_id, command_id="run:exec-noport")

        result, error = _execute(patched, run, lease)

        assert result is None
        assert isinstance(error, PortNotConfiguredError)
        # 结构仍是占位、run 没被打成 succeeded
        virus = patched.fetch("viral_viral", viral_id=viral_id)
        assert virus["status"] == "imported"
        assert json.loads(virus["structure_json"])["status"] == "pending_analysis"
        run_row = patched.fetch("viral_workflow_run", run_id=run["run_id"])
        assert run_row["status"] == "running"

    def test_missing_viral_fails_run(self, patched: SqliteDB) -> None:
        run, lease = _start_and_lease(patched, "viral_missing", command_id="run:exec-missing")

        result, error = _execute(patched, run, lease)

        assert error is None
        assert result["run_status"] == "failed"
        assert result["error_code"] == "E0004"
        run_row = patched.fetch("viral_workflow_run", run_id=run["run_id"])
        assert run_row["status"] == "failed"
        assert run_row["error_code"] == "E0004"

    def test_dispatch_chain_from_queued_to_succeeded(
        self, patched: SqliteDB
    ) -> None:
        """真链路：路由建 run → handle_run_dispatch 领租约 → 注册的 viral 执行器收尾。"""
        from sparkrise.common.run_dispatch import (
            handle_run_dispatch,
            reset_run_executors,
        )
        from sparkrise.runtime.task_handlers import install_handlers
        from sparkrise.runtime.tasks import TaskEnvelopeV3

        view = _accept(_body(), _request("plan_manage"))
        virus = patched.fetch("viral_viral", tenant_id=TENANT)
        assert virus is not None
        viral_id = str(virus["viral_id"])
        external_ports.register_port(
            CAP_VIRAL_ANALYZE,
            lambda **kwargs: {"structure": FAKE_STRUCTURE, "hooks": [], "degrades": None},
        )
        reset_run_executors()
        install_handlers()
        envelope = TaskEnvelopeV3(
            task_id="a" * 32,
            owner=ModuleName.VIRAL,
            role="run",
            lane="batch",
            scope=Scope(tenant_id=TENANT, workspace_id=WORKSPACE, library_id=LIBRARY),
            run_id=view.run_id,
            payload={
                "run_type": "viral_analyze",
                "run_status": "queued",
                "previous_status": "created",
                "aggregate_type": "viral",
                "aggregate_id": viral_id,
                "aggregate_revision": 1,
            },
        )

        async def _go() -> dict:
            async with _factory(patched)(None) as session:
                out = await handle_run_dispatch(session, envelope)
                await session.commit()
                return out

        out = asyncio.run(_go())
        reset_run_executors()

        assert out["claimed"] is True
        assert out["executed"] is True
        assert out["result"]["run_status"] == "succeeded"
        run_row = patched.fetch("viral_workflow_run", run_id=view.run_id)
        assert run_row["status"] == "succeeded"
        after = patched.fetch("viral_viral", viral_id=viral_id)
        assert after["status"] == "structured"
        assert json.loads(after["structure_json"]) == FAKE_STRUCTURE
        attempt = patched.fetch("viral_workflow_attempt", run_id=view.run_id)
        assert attempt["status"] == "succeeded"
        events = patched.conn.execute(
            'SELECT COUNT(*) FROM "viral_workflow_event" WHERE run_id = ?',
            (view.run_id,),
        ).fetchone()
        assert events[0] >= 1
