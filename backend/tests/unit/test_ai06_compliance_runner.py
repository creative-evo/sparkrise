"""AI-06 合规 runner 单测（`31:536` / `47` CHG-004 卡 3）。

## 为什么用真 SQL 而不是 mock 仓储

``SqliteDB`` 从 ``db/ddl-DB-0*.sql`` 反推表结构，被测代码跑的是**真实**的
``asset_audit_record`` INSERT 与 ``WorkflowRunRepository.finish`` CAS。
写错列名、漏写 result_ref、拿错状态映射都会直接红，而不是被替身吞掉。

## 覆盖

- text allow / reject / needs_review 三种裁决的落库 + run 终态 + result_ref
- violations 列的版本化信封 + SafetyReviewView 往返还原（含 BINARY32 decision_hash）
- 完全不建 ``asset_parse_task`` 表也能跑（强塞 parse_task 会直接报 no such table）
- 过期 lease_epoch 冲突时 run 保持 running、不写 audit（不误收尾）
- 注册处真的把 ``asset.compliance`` 指到本执行器
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

import pytest

from sparkrise.common.contracts.envelopes import ModuleName, Scope
from sparkrise.common.contracts.errors import ConflictError
from sparkrise.modules.asset.application import run_executor
from sparkrise.modules.asset.application.compliance import SafetyReviewView
from sparkrise.runtime.task_handlers import RUN_EXECUTOR_MAP
from sparkrise.runtime.tasks import TaskEnvelopeV3

from tests.unit._sqlite_session import SqliteDB

pytestmark = pytest.mark.unit

TID, WS, LIB, NODE = "t1", "w1", "l1", "n1"
TABLES = (
    "asset_workflow_run",
    "asset_workflow_step",
    "asset_audit_record",
    "asset_brand_profile",
)


def _env() -> TaskEnvelopeV3:
    return TaskEnvelopeV3(
        task_id="a" * 32,
        owner=ModuleName.ASSET,
        role="run",
        lane="media",
        scope=Scope(tenant_id=TID, workspace_id=WS, library_id=LIB),
        run_id="run1",
    )


def _make_db(
    *,
    text: str = "一篇正常文案",
    brand_id: str | None = "b1",
    banned_words: list[str] | None = None,
    lease_epoch: int = 3,
) -> tuple[SqliteDB, dict[str, Any]]:
    """建库 + 自根 run + compliance_input 快照；故意不建 parse_task 表。"""
    db = SqliteDB(TABLES)
    snapshot: dict[str, Any] = {
        "kind": "text",
        "text": text,
        "brand_id": brand_id,
        "channels": ["wechat"],
        "usage_at": "2026-01-01T00:00:00Z",
        "purpose": "publish",
    }
    digest = hashlib.sha256(
        json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).digest()
    snapshot["input_hash"] = digest.hex()
    snapshot["source_ref"] = f"compliance_input:run1:1:{digest.hex()}"

    now = datetime.now(UTC)
    run_id = "run1"
    db.seed(
        "asset_workflow_run",
        run_id=run_id,
        tenant_id=TID,
        workspace_id=WS,
        library_id=LIB,
        run_type="asset.compliance",
        aggregate_type="workflow_run",
        # 卡2 最终口径：run 行 aggregate_id 是幂等键，不是 run_id（事件聚合根才是 run_id）。
        aggregate_id="idem_key_1",
        aggregate_revision=1,
        command_id="cmd1",
        input_hash=digest,
        status="running",
        next_attempt_at=now,
        deadline_at=now,
        max_attempts=3,
        lease_epoch=lease_epoch,
        created_at=now,
        updated_at=now,
        max_steps=10,
        max_tokens=1000,
        max_cost=0,
        budget_currency="CNY",
        business_node_id=NODE,
        scope_snapshot=json.dumps({"business_node_id": NODE}),
        access_scope="workspace",
    )
    db.seed(
        "asset_workflow_step",
        step_id="step1",
        tenant_id=TID,
        workspace_id=WS,
        library_id=LIB,
        run_id=run_id,
        step_key="compliance_input",
        step_version="v1",
        input_hash=digest,
        input_snapshot=json.dumps(snapshot, ensure_ascii=False),
        status="pending",  # 卡2 受理事务写的就是 pending，runner 不改步骤状态
        created_at=now,
        updated_at=now,
        revision=1,
        business_node_id=NODE,
    )
    if banned_words is not None:
        db.seed(
            "asset_brand_profile",
            tenant_id=TID,
            workspace_id=WS,
            library_id=LIB,
            brand_id=str(brand_id),
            tone_tags=json.dumps([]),
            banned_words=json.dumps({"zh": banned_words, "en": []}),
            brand_colors=json.dumps([]),
            logo_rules=json.dumps({}),
            auth_channels=json.dumps([]),
            created_at=now,
            updated_at=now,
        )
    return db, snapshot


async def _run(
    db: SqliteDB,
    *,
    lease_epoch: int = 3,
    node: str | None = NODE,
    run_type: str = "asset.compliance",
) -> dict[str, Any]:
    run = {
        "tenant_id": TID,
        "run_id": "run1",
        "run_type": run_type,
        "library_id": LIB,
        "workspace_id": WS,
        "business_node_id": node,
        "input_hash": db.fetch("asset_workflow_run", run_id="run1")["input_hash"].hex(),
    }
    async with db.session_factory()() as session:
        return await run_executor.execute_asset_compliance_run(
            session, run, _env(), None, lease={"lease_epoch": lease_epoch}
        )


def _audit(db: SqliteDB) -> dict[str, Any]:
    row = db.fetch("asset_audit_record", workflow_run_ref="run1")
    assert row is not None, "审核记录必须落库"
    return row


class TestComplianceRunnerDecisions:
    """三种裁决的落库形状与 run 终态。"""

    async def test_allow_succeeded_with_result_ref(self) -> None:
        db, snapshot = _make_db(text="一篇正常文案", banned_words=["第一"])
        result = await _run(db)

        assert result["decision"] == "allow"
        assert result["run_status"] == "succeeded"
        assert result["error_code"] is None
        run = db.fetch("asset_workflow_run", run_id="run1")
        assert run["status"] == "succeeded"
        assert run["result_ref"] == result["result_ref"]

        audit = _audit(db)
        assert audit["audit_id"] == result["result_ref"]
        assert audit["target_type"] == "compliance_input"
        assert audit["target_id"] == "run1"
        assert audit["target_revision"] == 1
        assert audit["workflow_run_ref"] == "run1"
        assert audit["result"] == "pass"
        stored = json.loads(audit["violations"])
        assert stored["envelope"] == "safety-review-view.v1"
        view = stored["view"]
        assert view["decision"] == "allow"
        assert view["violations"] == []
        assert view["source_ref"] == snapshot["source_ref"]
        assert bytes(audit["decision_hash"]).hex() == result["review"]["decision_hash"]
        assert audit["compliance_score"] is None  # 不许 allow 自动 100

    async def test_reject_failed_e2002_with_violations(self) -> None:
        db, _ = _make_db(text="第一品牌文案", banned_words=["第一"])
        result = await _run(db)

        assert result["decision"] == "reject"
        assert result["run_status"] == "failed"
        assert result["error_code"] == "E2002"
        run = db.fetch("asset_workflow_run", run_id="run1")
        assert run["status"] == "failed"
        assert run["error_code"] == "E2002"
        assert run["result_ref"] == result["result_ref"]
        audit = _audit(db)
        assert audit["result"] == "reject"
        stored = json.loads(audit["violations"])
        assert stored["envelope"] == "safety-review-view.v1"
        view = stored["view"]
        assert view["decision"] == "reject"
        assert len(view["violations"]) == 1
        assert view["violations"][0]["locator"]["char_start"] == 0

    async def test_stored_envelope_round_trips_to_safety_review_view(self) -> None:
        """卡4 resolver 的读取契约：envelope.view → SafetyReviewView 逐字段还原。

        decision_hash 在库里是 BINARY(32)，在视图里是 hex 字符串；resolver
        必须做 ``bytes(...).hex()`` 逆转换，这里用同一条记录把两边锁死。
        """
        db, _ = _make_db(text="第一品牌文案", banned_words=["第一"])
        result = await _run(db)
        audit = _audit(db)
        stored = json.loads(audit["violations"])

        original = SafetyReviewView.model_validate(result["review"])
        restored = SafetyReviewView.model_validate(stored["view"])
        assert restored.model_dump(mode="json") == original.model_dump(mode="json")
        assert bytes(audit["decision_hash"]).hex() == restored.decision_hash
        assert restored.decision_hash == original.decision_hash
        assert len(bytes(audit["decision_hash"])) == 32
        assert restored.schema_version == "safety-review.v1"
        assert stored["envelope"] != restored.schema_version  # 存储版本≠业务视图版本

    async def test_needs_review_failed_e1002_when_rules_missing(self) -> None:
        db, _ = _make_db(text="任意文案", banned_words=None)  # 无品牌档案
        result = await _run(db)

        assert result["decision"] == "needs_review"
        assert result["run_status"] == "failed"
        assert result["error_code"] == "E1002"
        run = db.fetch("asset_workflow_run", run_id="run1")
        assert run["status"] == "failed"
        assert run["error_code"] == "E1002"
        audit = _audit(db)
        assert audit["result"] == "unknown"
        view = json.loads(audit["violations"])["view"]
        assert all(c["status"] == "unknown" for c in view["checks"])
        assert view["decision"] == "needs_review"


class TestComplianceRunnerGuards:
    """无 parse_task / 租约 CAS / 快照漂移。"""

    async def test_no_parse_task_needed(self) -> None:
        db, _ = _make_db(banned_words=[])
        names = {
            r[0]
            for r in db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "asset_parse_task" not in names
        assert (await _run(db))["decision"] == "allow"
        assert db.count("asset_audit_record") == 1

    async def test_stale_lease_does_not_finish_or_write_audit(self) -> None:
        db, _ = _make_db(lease_epoch=7, banned_words=["第一"])
        with pytest.raises(ConflictError):
            await _run(db, lease_epoch=6)

        run = db.fetch("asset_workflow_run", run_id="run1")
        assert run["status"] == "running"
        assert run["result_ref"] is None
        assert db.count("asset_audit_record") == 0

    async def test_snapshot_hash_drift_is_rejected(self) -> None:
        db, snapshot = _make_db(banned_words=[])
        db.conn.execute(
            "UPDATE asset_workflow_step SET input_hash = ? WHERE run_id = 'run1'",
            (hashlib.sha256(b"drift").digest(),),
        )
        with pytest.raises(Exception) as exc:
            await _run(db)
        assert "hash" in str(exc.value)
        assert db.fetch("asset_workflow_run", run_id="run1")["status"] == "running"
        assert db.count("asset_audit_record") == 0

    async def test_wrong_run_type_is_rejected(self) -> None:
        db, _ = _make_db(banned_words=[])
        with pytest.raises(Exception) as exc:
            await _run(db, run_type="asset.parse")
        assert "asset.compliance" in str(exc.value)
        assert db.count("asset_audit_record") == 0

    async def test_node_inherited_from_step_when_run_has_none(self) -> None:
        db, _ = _make_db(banned_words=[])
        result = await _run(db, node=None)
        assert result["decision"] == "allow"
        assert _audit(db)["business_node_id"] == NODE  # 从步骤继承，不伪造

    async def test_missing_node_is_rejected(self) -> None:
        db, _ = _make_db(banned_words=[])
        db.conn.execute(
            "UPDATE asset_workflow_step SET business_node_id = NULL WHERE run_id = 'run1'"
        )
        with pytest.raises(Exception) as exc:
            await _run(db, node=None)
        assert "business_node_id" in str(exc.value)
        assert db.count("asset_audit_record") == 0

    async def test_non_text_target_fails_explicitly(self) -> None:
        db, snapshot = _make_db(banned_words=[])
        snapshot["kind"] = "asset"
        snapshot["asset_uid"] = "ast_" + "0" * 32
        snapshot["asset_version_id"] = "ver1"
        db.conn.execute(
            "UPDATE asset_workflow_step SET input_snapshot = ? WHERE run_id = 'run1'",
            (json.dumps(snapshot, ensure_ascii=False),),
        )
        with pytest.raises(Exception) as exc:
            await _run(db)
        assert "可判定文本证据" in str(exc.value)
        assert db.fetch("asset_workflow_run", run_id="run1")["status"] == "running"
        assert db.count("asset_audit_record") == 0


def test_dispatch_registers_compliance_executor() -> None:
    key = ("asset", "asset.compliance")
    assert key in RUN_EXECUTOR_MAP
    module_path, attr = RUN_EXECUTOR_MAP[key]
    assert attr == "execute_asset_compliance_run"
    assert getattr(run_executor, attr).__name__ == attr
