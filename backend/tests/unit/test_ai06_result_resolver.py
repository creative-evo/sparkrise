"""AI-06 result resolver 单测（`31:527` / `31:537` / T-IF10~11）。

## 守的是什么

AI-03 的 ``task_id`` 对解析任务是 ``parse_id``，对合规任务是 ``run_id``。
合规结果存在 ``asset_audit_record.violations`` 的版本化信封里，resolver 必须：

- 只按 ``run_type == 'asset.compliance'`` 分流，其它 run 原样走 ``TaskView``；
- 未终结（``result_ref`` 为空）返回 run 状态，**不是 404**；
- 终结后把 ``envelope.view`` 还原成 ``SafetyReviewView``，``decision`` 由
  ``result`` 反推、``decision_hash`` 由 ``BINARY(32)`` 转 hex，任一不一致
  都按数据损坏抛错，不挑一边返回；
- tenant/workspace/library 任一不匹配都按 404 处理，不泄露存在性；
- 合规响应不出现 ``asset_uid``/``asset_version_id``（非素材不伪造素材）。

## 为什么用真 SQL

``SqliteDB`` 的表结构来自 ``db/ddl-DB-0*.sql``，走的是真实
``WorkflowRunRepository.get`` + 新增 ``AuditRecordRepository.get``，
列名/JSON 解码/哈希类型写错都会直接红。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.common.contracts.errors import InternalError, NotFoundError
from sparkrise.modules.asset.api.routes import ai_paths
from sparkrise.modules.asset.application.compliance import (
    ComplianceCheck,
    SafetyReviewView,
)
from tests.unit._sqlite_session import SqliteDB

pytestmark = pytest.mark.unit

TENANT, WORKSPACE, LIBRARY, NODE = "t1", "w1", "lib1", "nod1"
RUN_ID = "run_comp_1"
AUDIT_ID = "audit_" + "b" * 24
HASH = "a" * 64
TABLES = ("asset_workflow_run", "asset_audit_record", "asset_parse_task")


def _request(
    *, tenant: str = TENANT, workspace: str = WORKSPACE, library: str = LIBRARY
) -> SimpleNamespace:
    actor = SimpleNamespace(
        actor_id="acc_1",
        scope=SimpleNamespace(
            tenant_id=tenant, workspace_id=workspace, library_id=library
        ),
        capabilities=("asset_manage",),
    )
    return SimpleNamespace(
        state=SimpleNamespace(auth=SimpleNamespace(actor=actor, session=None)),
        app=SimpleNamespace(state=SimpleNamespace(sr=SimpleNamespace(engine=object()))),
    )


def _view(decision: str = "allow", *, digest: str = HASH) -> SafetyReviewView:
    return SafetyReviewView(
        source_ref=f"compliance_input:{RUN_ID}:1:{HASH}",
        context_hash=HASH,
        rule_refs=["banned_words.zh@v1", "banned_words.en@v1"],
        evaluated_at="2026-01-01T00:00:00+00:00",
        decision_hash=digest,
        decision=decision,
        checks=[
            ComplianceCheck(rule_id="banned_words.zh", status="pass", reason="未命中"),
            ComplianceCheck(rule_id="banned_words.en", status="pass", reason="未命中"),
        ],
        violations=[],
    )


def _seed_run(
    db: SqliteDB,
    *,
    status: str = "succeeded",
    run_type: str = "asset.compliance",
    result_ref: str | None = AUDIT_ID,
    tenant: str = TENANT,
    workspace: str = WORKSPACE,
    library: str = LIBRARY,
) -> None:
    now = datetime.now(UTC)
    db.seed(
        "asset_workflow_run",
        run_id=RUN_ID,
        tenant_id=tenant,
        workspace_id=workspace,
        library_id=library,
        run_type=run_type,
        aggregate_type="workflow_run",
        aggregate_id="idem-1",
        aggregate_revision=1,
        command_id="cmd-1",
        input_hash=bytes.fromhex(HASH),
        status=status,
        next_attempt_at=now,
        deadline_at=now,
        max_attempts=3,
        lease_epoch=1,
        created_at=now,
        updated_at=now,
        max_steps=10,
        max_tokens=1000,
        max_cost=0,
        budget_currency="CNY",
        business_node_id=NODE,
        scope_snapshot=json.dumps({"business_node_id": NODE}),
        access_scope="workspace",
        error_code="E3003" if status == "failed" else None,
        result_ref=result_ref,
    )


def _seed_audit(
    db: SqliteDB,
    *,
    view: SafetyReviewView | None = None,
    result: str | None = None,
    digest: bytes | None = None,
    workflow_run_ref: str = RUN_ID,
    envelope: str = "safety-review-view.v1",
    payload: Any = None,
    tenant: str = TENANT,
) -> None:
    view = view or _view()
    now = datetime.now(UTC)
    db.seed(
        "asset_audit_record",
        tenant_id=tenant,
        workspace_id=WORKSPACE,
        audit_id=AUDIT_ID,
        library_id=LIBRARY,
        target_type="compliance_input",
        target_id=RUN_ID,
        modality="text",
        result=result or {"allow": "pass", "reject": "reject"}.get(
            view.decision, "unknown"
        ),
        violations=json.dumps(
            payload
            if payload is not None
            else {"envelope": envelope, "view": view.model_dump(mode="json")},
            ensure_ascii=False,
        ),
        compliance_score=None,
        created_at=now,
        updated_at=now,
        target_revision=1,
        workflow_run_ref=workflow_run_ref,
        rule_version="banned_words@v1",
        decision_hash=digest if digest is not None else bytes.fromhex(view.decision_hash),
        trace_id="a" * 32,
        business_node_id=NODE,
    )


@pytest.fixture()
def db() -> Any:
    d = SqliteDB(TABLES)
    try:
        yield d
    finally:
        d.close()


@pytest.fixture()
def patched(monkeypatch: pytest.MonkeyPatch, db: SqliteDB) -> SqliteDB:
    monkeypatch.setattr(ai_paths, "session_scope", lambda _e: db.session_factory()())
    return db


class TestComplianceResultProjection:
    """T-IF10：result_url 指向的 task_id 能解析出受权 SafetyReviewView。"""

    async def test_done_run_projects_safety_review_view(self, patched: SqliteDB) -> None:
        _seed_run(patched)
        _seed_audit(patched)

        view = await ai_paths.get_ai_task(RUN_ID, _request())

        assert isinstance(view, ai_paths.ComplianceTaskView)
        assert view.task_id == RUN_ID
        assert view.status == "done"
        assert view.stage == "compliance"
        assert view.progress == 100
        assert view.run_status == "succeeded"
        assert view.result_ref == AUDIT_ID
        assert view.result is not None
        assert view.result.decision == "allow"
        assert view.result.decision_hash == HASH
        assert view.result.schema_version == "safety-review.v1"
        dumped = view.model_dump()
        assert "asset_uid" not in dumped
        assert "asset_version_id" not in dumped

    async def test_failed_but_result_readable(self, patched: SqliteDB) -> None:
        rejected = _view("reject")
        _seed_run(patched, status="failed")
        _seed_audit(patched, view=rejected, result="reject")

        view = await ai_paths.get_ai_task(RUN_ID, _request())

        assert view.status == "failed"
        assert view.error_code == "E3003"
        assert view.result is not None and view.result.decision == "reject"

    async def test_unfinished_run_returns_status_not_404(
        self, patched: SqliteDB
    ) -> None:
        _seed_run(patched, status="running", result_ref=None)

        view = await ai_paths.get_ai_task(RUN_ID, _request())

        assert isinstance(view, ai_paths.ComplianceTaskView)
        assert view.status == "compliance"
        assert view.run_status == "running"
        assert view.result_ref is None
        assert view.result is None

    async def test_queued_run_has_no_stage(self, patched: SqliteDB) -> None:
        _seed_run(patched, status="queued", result_ref=None)

        view = await ai_paths.get_ai_task(RUN_ID, _request())

        assert view.status == "queued"
        assert view.stage is None
        assert view.progress == 0


class TestComplianceAuthorization:
    """T-IF11：跨租户/跨库/跨工作区一律 404，不泄露存在性。"""

    async def test_cross_tenant_404(self, patched: SqliteDB) -> None:
        _seed_run(patched, tenant="t2")
        _seed_audit(patched, tenant="t2")
        with pytest.raises(NotFoundError):
            await ai_paths.get_ai_task(RUN_ID, _request(tenant=TENANT))

    async def test_cross_library_404(self, patched: SqliteDB) -> None:
        _seed_run(patched, library="lib2")
        with pytest.raises(NotFoundError):
            await ai_paths.get_ai_task(RUN_ID, _request(library=LIBRARY))

    async def test_cross_workspace_404(self, patched: SqliteDB) -> None:
        _seed_run(patched, workspace="w2")
        with pytest.raises(NotFoundError):
            await ai_paths.get_ai_task(RUN_ID, _request(workspace=WORKSPACE))


class TestComplianceConsistency:
    """T-IF11：decision / decision_hash / 归属不一致按数据损坏处理。"""

    async def test_decision_conflict_is_internal_error(self, patched: SqliteDB) -> None:
        _seed_run(patched)
        # 列说 pass(allow)，视图却说 reject → 不能挑一边返回
        _seed_audit(patched, view=_view("reject"), result="pass")
        with pytest.raises(InternalError):
            await ai_paths.get_ai_task(RUN_ID, _request())

    async def test_decision_hash_conflict_is_internal_error(
        self, patched: SqliteDB
    ) -> None:
        _seed_run(patched)
        _seed_audit(patched, digest=bytes.fromhex("c" * 64))
        with pytest.raises(InternalError):
            await ai_paths.get_ai_task(RUN_ID, _request())

    async def test_wrong_workflow_run_ref_is_internal_error(
        self, patched: SqliteDB
    ) -> None:
        _seed_run(patched)
        _seed_audit(patched, workflow_run_ref="run_other")
        with pytest.raises(InternalError):
            await ai_paths.get_ai_task(RUN_ID, _request())

    async def test_unknown_envelope_is_internal_error(
        self, patched: SqliteDB
    ) -> None:
        _seed_run(patched)
        _seed_audit(patched, envelope="safety-review-view.v2")
        with pytest.raises(InternalError):
            await ai_paths.get_ai_task(RUN_ID, _request())


class TestParseRunUnchanged:
    """回归：asset.parse run 仍走原 TaskView，不被新分支改写。"""

    async def test_parse_task_returns_original_task_view(
        self, patched: SqliteDB
    ) -> None:
        now = datetime.now(UTC)
        _seed_run(patched, run_type="asset.parse", result_ref=None)
        patched.seed(
            "asset_parse_task",
            tenant_id=TENANT,
            workspace_id=WORKSPACE,
            parse_id="par_1",
            library_id=LIBRARY,
            asset_id="ast_1",
            status="parsing",
            stage="transcribing",
            progress=40,
            retry_count=0,
            error_code=None,
            retryable=1,
            degrade=json.dumps({"degraded": False, "details": []}),
            created_at=now,
            updated_at=now,
            workflow_run_id=RUN_ID,
            last_run_version=1,
            index_status="pending",
            asset_version_id="ver_1",
            business_node_id=NODE,
        )

        view = await ai_paths.get_ai_task("par_1", _request())

        assert isinstance(view, ai_paths.TaskView)
        assert view.task_id == "par_1"
        assert view.status == "parsing"
        assert view.stage == "transcribing"
        assert view.progress == 40
        assert view.run_status == "succeeded"
