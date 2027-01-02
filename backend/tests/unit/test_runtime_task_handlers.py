"""13 个 Celery 队列的业务处理器（真改库）测试。

## 测的是什么

不是"处理器被调用了"，而是 **投递后数据库状态真的变了**：

| 用例 | 投递前 | 投递后（断言） |
| --- | --- | --- |
| ``asset.parse`` | ``status=parsing``/``stage=queued`` | ``status=ready``/``stage=done`` + chunk 落库 |
| ``asset.index`` | 新版本 ``building``、旧版本 ``active`` | 新 ``active``、旧 ``retired`` |
| ``insight.import`` | 批次 ``parsing`` | 批次 ``succeeded`` + 1 条观测 + 1 条行错误 |
| ``conversation.turn`` | 轮次 ``running``（占活跃槽） | ``succeeded`` + 活跃槽 NULL + 消息落库 |
| … | | |

## 为什么用真 SQL 而不是 mock 仓储

mock 仓储只能证明"我调了某个方法"，不能证明"写进去的列是 DDL 里存在的列"。
本文件用 ``_sqlite_session`` 把 **db/ddl-*.sql 的真表结构** 建到内存 sqlite，
再让处理器跑**真的仓储 SQL**。列名写错、NOT NULL 漏填、CAS 条件错位
都会直接抛异常。

## 另一条同样重要的断言

**缺外部依赖时必须显式失败且不伪造数据**——见
:class:`TestNoFakeSuccess`。这条比"能跑通"更重要：
返回 ``{"ok": True}`` 的空实现会让下游永远等不到结果。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from sparkrise.common.external_ports import (
    PortNotConfiguredError,
    registered_capabilities,
    reset_ports,
)
from sparkrise.common.contracts.envelopes import ModuleName, Scope
from sparkrise.runtime import tasks as runtime_tasks
from sparkrise.runtime.celery_app import QUEUE_REGISTRY
from tests.unit._sqlite_session import SqliteDB

#: 造数据用的固定租户
TID = "t1"
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _isolate() -> Any:
    """每个用例前后清掉注入点，避免相互污染。"""
    runtime_tasks.reset_session_factory()
    reset_ports()
    yield
    runtime_tasks.reset_session_factory()
    reset_ports()


def _envelope(task_name: str, payload: dict[str, Any], tenant: str = TID) -> dict[str, Any]:
    spec = next(q for q in QUEUE_REGISTRY if q.task_name() == task_name)
    return {
        "task_id": "a" * 32,
        "owner": ModuleName(spec.owner),
        "role": spec.role,
        "lane": spec.lane.value,
        "scope": Scope(tenant_id=tenant),
        "payload": payload,
        "run_id": "run_1",
    }


def _run(task_name: str, payload: dict[str, Any], db: SqliteDB) -> dict[str, Any]:
    """像一个真实的 worker 那样投递并执行（Celery eager 模式）。"""
    runtime_tasks.set_session_factory(db.session_factory())
    task = runtime_tasks.REGISTERED_TASKS[task_name]
    return task.apply(kwargs=_envelope(task_name, payload)).get()


def _run_failure(task_name: str, payload: dict[str, Any], db: SqliteDB) -> str:
    """投递并断言**任务失败**，返回异常消息。

    ## 为什么这里不断言精确异常类型

    Celery 的 eager 模式要把异常 ``pickle`` 往返一次；``AppError`` 子类里
    ``PortNotConfiguredError.__init__`` 需要额外 kwarg，**无法重建**，
    于是 Celery 用基类兜底——精确类型在单测里拿不到。
    所以这里只断言「失败 + 消息」，**精确类型由 :func:`_direct` 覆盖**。
    """
    runtime_tasks.set_session_factory(db.session_factory())
    task = runtime_tasks.REGISTERED_TASKS[task_name]
    result = task.apply(kwargs=_envelope(task_name, payload))
    assert result.state == "FAILURE", f"任务应失败，实际 {result.state}"
    return str(result.result)


def _direct(task_name: str, payload: dict[str, Any], db: SqliteDB) -> Any:
    """直接调处理器（不经 Celery），用于断言**精确异常类型**。"""
    import asyncio
    import importlib

    from sparkrise.runtime.task_handlers import HANDLER_MAP
    from sparkrise.runtime.tasks import TaskEnvelopeV3

    module_path, attr = HANDLER_MAP[task_name]
    handler = getattr(importlib.import_module(module_path), attr)
    envelope = TaskEnvelopeV3(**_envelope(task_name, payload))

    async def _go() -> Any:
        async with db.session_factory()() as session:
            return await handler(session, envelope)

    return asyncio.run(_go())


def _seed_parse_task(db: SqliteDB, *, parse_id: str = "par_1", status: str = "parsing") -> None:
    db.seed(
        "asset_parse_task",
        tenant_id=TID,
        workspace_id="w1",
        parse_id=parse_id,
        library_id="lib1",
        asset_id="as1",
        status=status,
        stage="queued",
        progress=0,
        retry_count=0,
        error_code="",
        retryable=1,
        degrade="{}",
        created_at=NOW,
        updated_at=NOW,
        revision=1,
        workflow_run_id="wf1",
        last_run_version=1,
        index_status="pending",
        asset_version_id="asv1",
        business_node_id="n1",
    )


def _seed_asset(
    db: SqliteDB,
    *,
    asset_id: str = "as1",
    version_id: str = "asv1",
    status: str = "pending",
    error_code: str = "",
    revision: int = 1,
) -> None:
    """解析终态会回写素材主档，夹具里必须有对应的主档行（当前版本＝解析版本）。"""
    db.seed(
        "asset_asset",
        tenant_id=TID, workspace_id="w1", asset_id=asset_id, library_id="lib1",
        category_id=None, asset_type="video", file_key="k", sha256=b"\x00" * 32,
        size_bytes=1, duration_sec=0, tags="[]", ai_tags="[]", status=status,
        version=1, uploader="a", license="{}", auth_expire=None, channels="[]",
        commercial=1, angles_3d="[]", project_tags="[]", degraded=0, error_code=error_code,
        deleted_at=None, created_at=NOW, updated_at=NOW, revision=revision,
        current_version_id=version_id, rights_status="unknown", business_node_id="n1",
    )


class TestAssetParse:
    """``sr.asset.parse.media``。"""

    def test_payload_text_advances_to_ready_and_writes_chunks(self) -> None:
        db = SqliteDB(("asset_parse_task", "asset_chunk", "asset_asset"))
        _seed_parse_task(db)
        _seed_asset(db)

        out = _run(
            "sr.asset.parse.media",
            {
                "parse_id": "par_1",
                "text": "第一段" + "甲" * 30 + "\n第二段" + "乙" * 30,
                "index_version_id": "idx_1",
                "embedding_model_version_id": "emv_1",
                # 两段合起来超过 50 字 → 必须切成 2 块（验证分块按段落边界）
                "chunk_chars": 50,
            },
            db,
        )

        row = db.fetch("asset_parse_task", tenant_id=TID, parse_id="par_1")
        assert row is not None
        # **核心证据**：状态真的从 parsing 变成 ready
        assert row["status"] == "ready"
        assert row["stage"] == "done"
        assert int(row["progress"]) == 100
        assert row["index_status"] == "ready"
        assert int(row["revision"]) == 3  # chunking +1、done +1
        assert db.count("asset_chunk", index_version_id="idx_1") == 2
        assert out["result"]["chunks"] == 2
        asset = db.fetch("asset_asset", tenant_id=TID, asset_id="as1")
        assert asset["status"] == "ready"
        assert asset["error_code"] is None
        assert int(asset["revision"]) == 2

    def test_republish_ready_task_is_idempotent(self) -> None:
        db = SqliteDB(("asset_parse_task", "asset_asset"))
        _seed_parse_task(db, status="ready")
        _seed_asset(db)

        out = _run("sr.asset.parse.media", {"parse_id": "par_1", "text": "x"}, db)

        assert out["result"]["unchanged"] is True
        assert db.fetch("asset_parse_task", parse_id="par_1")["revision"] == 1
        # 重复投递顺带把「任务已 ready 但主档仍 pending」的历史行补成 ready
        assert db.fetch("asset_asset", asset_id="as1")["status"] == "ready"

    def test_missing_asr_records_failure_and_raises(self) -> None:
        """没有 ASR 端口：**标失败**且抛错，绝不写空 chunk 假装完成。"""
        db = SqliteDB(("asset_parse_task", "asset_chunk", "asset_asset"))
        _seed_parse_task(db)
        _seed_asset(db)

        with pytest.raises(PortNotConfiguredError, match="asset.transcribe"):
            _direct("sr.asset.parse.media", {"parse_id": "par_1"}, db)

        row = db.fetch("asset_parse_task", parse_id="par_1")
        assert row["status"] == "failed"
        assert row["error_code"] == "asr_not_configured"
        assert int(row["retryable"]) == 1
        assert db.count("asset_chunk") == 0
        assert "asr_not_configured" in str(row["degrade"])
        asset = db.fetch("asset_asset", asset_id="as1")
        assert asset["status"] == "failed"
        assert asset["error_code"] == "asr_not_configured"

    def test_delivered_failure_is_not_reported_as_success(self) -> None:
        """**投递视角**：任务状态是 FAILURE，不是 SUCCEEDED。

        这条防的是「worker 把异常吞掉、返回 ok」这类假成功——
        从 Celery 出去的结果必须是失败，control 的 unknown 核对才看得到。
        """
        db = SqliteDB(("asset_parse_task", "asset_chunk", "asset_asset"))
        _seed_parse_task(db)
        _seed_asset(db)

        message = _run_failure("sr.asset.parse.media", {"parse_id": "par_1"}, db)
        assert "asset.transcribe" in message
        assert db.fetch("asset_parse_task", parse_id="par_1")["status"] == "failed"

    def test_asr_port_is_used_when_registered(self) -> None:
        from sparkrise.common.external_ports import register_port

        calls: list[dict[str, Any]] = []

        async def fake_asr(**kwargs: Any) -> dict[str, Any]:
            calls.append(kwargs)
            return {"text": "端口转写出来的内容", "degrade": {"transcribing": "ok"}}

        register_port("asset.transcribe", fake_asr)
        db = SqliteDB(("asset_parse_task", "asset_asset"))
        _seed_parse_task(db)
        _seed_asset(db)

        _run("sr.asset.parse.media", {"parse_id": "par_1"}, db)

        assert calls and calls[0]["asset_id"] == "as1"
        assert db.fetch("asset_parse_task", parse_id="par_1")["status"] == "ready"
        assert db.fetch("asset_asset", asset_id="as1")["status"] == "ready"

    def test_split_text_keeps_paragraph_boundaries(self) -> None:
        from sparkrise.modules.asset.application.tasks import split_text

        chunks = split_text("a" * 80 + "\n" + "b" * 80, chunk_chars=100)
        assert [c["point_id"] for c in chunks] == ["pt_0001", "pt_0002"]
        assert all(len(c["text"]) <= 100 for c in chunks)
        assert split_text("   ") == []


class TestAssetIndex:
    """``sr.asset.index.batch``：蓝绿激活。"""

    def _seed_version(self, db: SqliteDB, *, ivid: str, status: str, alias: str | None) -> None:
        db.seed(
            "asset_index_version",
            index_version_id=ivid,
            tenant_id=TID,
            workspace_id="w1",
            library_id="lib1",
            index_kind="item",
            collection_alias="items_v1",
            physical_collection=f"items_v1_{ivid}",
            embedding_model_version_id="emv_1",
            dimensions=1024,
            distance_metric="cosine",
            status=status,
            active_alias=alias,
            created_at=NOW,
            updated_at=NOW,
            revision=1,
            scope_key="lib1:item",
            index_config="{}",
            business_node_id="n1",
            hierarchy_projection_revision=0,
        )

    def test_activate_retires_old_and_activates_new(self) -> None:
        db = SqliteDB(("asset_index_version",))
        self._seed_version(db, ivid="idx_old", status="active", alias="items_v1")
        self._seed_version(db, ivid="idx_new", status="building", alias=None)

        out = _run("sr.asset.index.batch", {"index_version_id": "idx_new"}, db)

        assert out["result"]["status"] == "active"
        new = db.fetch("asset_index_version", index_version_id="idx_new")
        old = db.fetch("asset_index_version", index_version_id="idx_old")
        assert new["status"] == "active"
        assert new["active_alias"] == "items_v1"
        assert new["activated_at"] is not None
        assert old["status"] == "retired"
        assert old["active_alias"] is None

    def test_unknown_version_is_404(self) -> None:
        from sparkrise.common.contracts.errors import NotFoundError

        db = SqliteDB(("asset_index_version",))
        with pytest.raises(NotFoundError):
            _run("sr.asset.index.batch", {"index_version_id": "nope"}, db)


class TestPlan:
    """``sr.plan.plan.batch``。"""

    def _seed(self, db: SqliteDB, status: str = "generating") -> None:
        db.seed(
            "plan_plan",
            tenant_id=TID,
            workspace_id="w1",
            plan_id="pl1",
            library_id="lib1",
            product_stage="launch",
            audience="a",
            scenes="[]",
            selling_points="[]",
            content_style="[]",
            platforms="[]",
            plan_period="week",
            priority_products="[]",
            custom_fields="{}",
            knowledge_ids="[]",
            status=status,
            created_at=NOW,
            updated_at=NOW,
            revision=3,
            model_snapshot="{}",
            last_run_version=2,
            input_snapshot="{}",
            business_node_id="n1",
        )

    def test_result_payload_advances_status(self) -> None:
        db = SqliteDB(("plan_plan",))
        self._seed(db)

        _run("sr.plan.plan.batch", {"plan_id": "pl1", "result": {"status": "ready"}}, db)

        row = db.fetch("plan_plan", plan_id="pl1")
        assert row["status"] == "ready"
        assert int(row["revision"]) == 4

    def test_stale_run_version_is_rejected(self) -> None:
        """``last_run_version`` 对不上（任务重试过）→ 旧 worker 回写被拒。

        处理器每次都会重读该值，所以这里直接打**仓储**：
        模拟"worker 拿着旧 run_version 回来写"的情形（重试后真实会发生）。
        """
        import asyncio

        from sparkrise.common.contracts.errors import ConflictError
        from sparkrise.modules.plan.infrastructure.persistence.repositories import (
            PlanRepository,
        )

        db = SqliteDB(("plan_plan",))
        self._seed(db)

        async def _stale_write() -> None:
            async with db.session_factory()() as session:
                await PlanRepository().advance_generation(
                    session,
                    tenant_id=TID,
                    plan_id="pl1",
                    expected_revision=3,
                    expected_run_version=1,  # 库里是 2 → 已过期
                    status="ready",
                )

        with pytest.raises(ConflictError):
            asyncio.run(_stale_write())
        assert db.fetch("plan_plan", plan_id="pl1")["status"] == "generating"

    def test_no_result_without_llm_port_fails(self) -> None:
        db = SqliteDB(("plan_plan",))
        self._seed(db)
        with pytest.raises(PortNotConfiguredError, match="plan.generate"):
            _direct("sr.plan.plan.batch", {"plan_id": "pl1"}, db)
        assert db.fetch("plan_plan", plan_id="pl1")["status"] == "generating"


class TestProduction:
    """``production.generation`` / ``production.render``。"""

    def _seed(self, db: SqliteDB) -> None:
        db.seed(
            "production_generate_task",
            tenant_id=TID,
            workspace_id="w1",
            task_id="tk1",
            library_id="lib1",
            content_id="c1",
            mode="video",
            status="generating",
            progress=0,
            cost_points=100,
            knowledge_ids="[]",
            asset_refs="[]",
            idempotency_key="idem1",
            created_at=NOW,
            updated_at=NOW,
            revision=1,
            model_snapshot="{}",
            workflow_run_id="wf1",
            last_run_version=1,
            script_snapshot="{}",
            input_hash=b"\x01" * 32,
            source_snapshot="{}",
            business_node_id="n1",
        )

    def test_generation_advances_progress(self) -> None:
        db = SqliteDB(("production_generate_task",))
        self._seed(db)

        _run("sr.production.generation.batch", {"task_id": "tk1", "progress": 45}, db)

        row = db.fetch("production_generate_task", task_id="tk1")
        assert int(row["progress"]) == 45
        assert row["status"] == "generating"

    def test_render_settles_and_marks_ready(self) -> None:
        db = SqliteDB(("production_generate_task",))
        self._seed(db)

        _run(
            "sr.production.render.media",
            {
                "task_id": "tk1",
                "progress": 100,
                "settle": {
                    "actual_points": 87,
                    "billing_command_id": "bill_1",
                    "artifact_id": "art_1",
                    "output_key": "s3://out/1.mp4",
                },
            },
            db,
        )

        row = db.fetch("production_generate_task", task_id="tk1")
        assert row["status"] == "ready"
        assert int(row["cost_points"]) == 87
        assert row["billing_command_id"] == "bill_1"
        assert row["artifact_id"] == "art_1"
        assert row["finished_at"] is not None

    def test_settle_requires_progress_100(self) -> None:
        from sparkrise.common.contracts.errors import ValidationError

        db = SqliteDB(("production_generate_task",))
        self._seed(db)
        with pytest.raises(ValidationError, match="progress=100"):
            _run(
                "sr.production.render.media",
                {
                    "task_id": "tk1",
                    "progress": 80,
                    "settle": {"actual_points": 10, "billing_command_id": "b"},
                },
                db,
            )
        assert int(db.fetch("production_generate_task", task_id="tk1")["progress"]) == 0


class TestDistributionPublish:
    """``sr.distribution.publish.integration``。"""

    def _seed(self, db: SqliteDB, status: str = "queued") -> None:
        db.seed(
            "distribution_publish_task",
            tenant_id=TID,
            workspace_id="w1",
            publish_id="pub1",
            library_id="lib1",
            content_id="c1",
            batch_id="b1",
            platform="douyin",
            external_account_id="ea1",
            tags="[]",
            status=status,
            created_at=NOW,
            updated_at=NOW,
            revision=1,
            platform_account_id="pa1",
            workflow_run_id="wf1",
            last_run_version=1,
            artifact_id="art1",
            artifact_revision=1,
            source_snapshot="{}",
            publish_command_id="cmd1",
            outcome_state="unknown",
            business_node_id="n1",
            scope_snapshot="{}",
        )

    def test_confirmed_outcome_marks_published(self) -> None:
        db = SqliteDB(("distribution_publish_task",))
        self._seed(db)

        _run(
            "sr.distribution.publish.integration",
            {
                "publish_id": "pub1",
                "outcome": {
                    "outcome_state": "confirmed",
                    "external_publish_id": "dy_123",
                    "published_url": "https://dy/123",
                },
            },
            db,
        )

        row = db.fetch("distribution_publish_task", publish_id="pub1")
        assert row["status"] == "published"
        assert row["outcome_state"] == "confirmed"
        assert row["external_publish_id"] == "dy_123"

    def test_unknown_outcome_is_failed_but_recorded_as_unknown(self) -> None:
        """超时/断网：本地 failed，但平台侧 unknown——这条不能重发。"""
        db = SqliteDB(("distribution_publish_task",))
        self._seed(db)

        _run(
            "sr.distribution.publish.integration",
            {"publish_id": "pub1", "outcome": {"outcome_state": "unknown"}},
            db,
        )

        row = db.fetch("distribution_publish_task", publish_id="pub1")
        assert row["status"] == "failed"
        assert row["outcome_state"] == "unknown"

    def test_missing_publisher_leaves_row_untouched(self) -> None:
        db = SqliteDB(("distribution_publish_task",))
        self._seed(db)
        with pytest.raises(PortNotConfiguredError, match="distribution.publish"):
            _direct("sr.distribution.publish.integration", {"publish_id": "pub1"}, db)
        row = db.fetch("distribution_publish_task", publish_id="pub1")
        assert row["status"] == "queued"  # 不可撤销动作：没执行就一行都不改
        assert int(row["revision"]) == 1


def _metric_row(**over: Any) -> dict[str, Any]:
    row = {
        "content_id": "ct1",
        "platform": "douyin",
        "platform_account_ref": "acc1",
        "metric_date": "2026-12-10",
        "window_start": "2026-12-10T00:00:00+00:00",
        "window_end": "2026-12-11T00:00:00+00:00",
        "counts": {"views": 100, "likes": 5},
    }
    row.update(over)
    return row


class TestInsightImport:
    """``sr.insight.import.media``：唯一完全不依赖外部服务就能跑完的队列。"""

    def _seed_import(self, db: SqliteDB, status: str = "parsing") -> None:
        db.seed(
            "insight_data_import",
            tenant_id=TID,
            workspace_id="w1",
            import_id="imp1",
            library_id="lib1",
            file_key="s3://in/a.csv",
            format="csv",
            status=status,
            created_at=NOW,
            updated_at=NOW,
            revision=1,
            object_id="obj1",
            import_hash=b"\x02" * 32,
            schema_version="v1",
            source_platform="douyin",
            caliber_version="cv1",
            command_id="cmd1",
            workflow_run_id="wf1",
            last_run_version=0,
            success_rows=0,
            error_rows=0,
            business_node_id="n1",
        )

    def test_rows_are_written_and_batch_succeeds(self) -> None:
        db = SqliteDB(
            ("insight_data_import", "insight_import_row_error", "insight_metric_observation")
        )
        self._seed_import(db)

        out = _run(
            "sr.insight.import.media",
            {"import_id": "imp1", "rows": [_metric_row()]},
            db,
        )

        batch = db.fetch("insight_data_import", import_id="imp1")
        assert batch["status"] == "succeeded"
        assert int(batch["row_count"]) == 1
        assert int(batch["success_rows"]) == 1
        assert int(batch["error_rows"]) == 0
        assert db.count("insight_metric_observation", content_id="ct1") == 1
        assert out["result"]["success_rows"] == 1

    def test_bad_row_is_recorded_without_raw_values(self) -> None:
        db = SqliteDB(
            ("insight_data_import", "insight_import_row_error", "insight_metric_observation")
        )
        self._seed_import(db)

        out = _run(
            "sr.insight.import.media",
            {
                "import_id": "imp1",
                "rows": [
                    _metric_row(),  # 合法
                    _metric_row(content_id="", platform="douyin"),  # 缺 content_id
                ],
            },
            db,
        )

        assert out["result"]["success_rows"] == 1
        assert out["result"]["error_rows"] == 1
        errors = db.conn.execute(
            "SELECT row_no, column_name, error_code, safe_detail FROM insight_import_row_error"
        ).fetchall()
        assert len(errors) == 1
        row_no, column, code, detail = errors[0]
        assert int(row_no) == 2
        assert column == "content_id"
        assert code == "missing_field"
        assert "douyin" not in detail  # **不回显原始数据值**

    def test_duplicate_row_is_skipped(self) -> None:
        db = SqliteDB(
            ("insight_data_import", "insight_import_row_error", "insight_metric_observation")
        )
        self._seed_import(db)

        _run("sr.insight.import.media", {"import_id": "imp1", "rows": [_metric_row()]}, db)

        # 第二次导入同一条（新批次、同口径同窗口）→ 去重，不重复插
        db.seed(
            "insight_data_import",
            tenant_id=TID,
            workspace_id="w1",
            import_id="imp2",
            library_id="lib1",
            file_key="s3://in/b.csv",
            format="csv",
            status="parsing",
            created_at=NOW,
            updated_at=NOW,
            revision=1,
            object_id="obj2",
            import_hash=b"\x03" * 32,
            schema_version="v1",
            source_platform="douyin",
            caliber_version="cv1",
            command_id="cmd2",
            workflow_run_id="wf2",
            last_run_version=0,
            success_rows=0,
            error_rows=0,
            business_node_id="n1",
        )
        out = _run("sr.insight.import.media", {"import_id": "imp2", "rows": [_metric_row()]}, db)

        assert out["result"]["skipped"] == 1
        assert db.count("insight_metric_observation", content_id="ct1") == 1

    def test_empty_rows_marks_batch_failed(self) -> None:
        from sparkrise.common.contracts.errors import ValidationError

        db = SqliteDB(("insight_data_import",))
        self._seed_import(db)

        with pytest.raises(ValidationError, match="没有任何数据行"):
            _run("sr.insight.import.media", {"import_id": "imp1", "rows": []}, db)

        assert db.fetch("insight_data_import", import_id="imp1")["status"] == "failed"

    def test_terminal_batch_is_not_reprocessed(self) -> None:
        db = SqliteDB(("insight_data_import",))
        self._seed_import(db, status="succeeded")
        out = _run("sr.insight.import.media", {"import_id": "imp1", "rows": []}, db)
        assert out["result"]["unchanged"] is True


class TestInsightSync:
    """``sr.insight.sync.integration``。"""

    def _seed(self, db: SqliteDB) -> None:
        db.seed(
            "insight_sync_task",
            tenant_id=TID,
            workspace_id="w1",
            sync_id="sy1",
            library_id="lib1",
            platform="douyin",
            sync_type="incremental",
            status="running",
            created_at=NOW,
            updated_at=NOW,
            revision=1,
            workflow_run_id="wf1",
            last_run_version=0,
            platform_account_ref="acc1",
            window_start=NOW,
            window_end=NOW,
            command_id="cmd1",
            business_node_id="n1",
        )

    def test_rows_are_recorded_and_cursor_saved(self) -> None:
        db = SqliteDB(("insight_sync_task", "insight_metric_observation"))
        self._seed(db)

        _run(
            "sr.insight.sync.integration",
            {"sync_id": "sy1", "rows": [_metric_row(content_id="ct9")]},
            db,
        )

        task = db.fetch("insight_sync_task", sync_id="sy1")
        assert task["status"] == "succeeded"
        # data_source 必须是 platform_api（同步来源）
        obs = db.fetch("insight_metric_observation", content_id="ct9")
        assert obs["data_source"] == "platform_api"
        assert obs["source_batch_id"] == "sy1"

    def test_missing_platform_api_fails_without_writing(self) -> None:
        db = SqliteDB(("insight_sync_task", "insight_metric_observation"))
        self._seed(db)
        with pytest.raises(PortNotConfiguredError, match="insight.sync"):
            _direct("sr.insight.sync.integration", {"sync_id": "sy1"}, db)
        assert db.fetch("insight_sync_task", sync_id="sy1")["status"] == "running"
        assert db.count("insight_metric_observation") == 0


class TestInsightReport:
    """``sr.insight.report.batch``。"""

    def _seed(self, db: SqliteDB) -> None:
        db.seed(
            "insight_report",
            tenant_id=TID,
            workspace_id="w1",
            report_id="rp1",
            library_id="lib1",
            report_type="content_performance",
            target_id="c1",
            evidence="[]",
            detail="{}",
            created_at=NOW,
            updated_at=NOW,
            revision=2,
            model_snapshot="{}",
            data_snapshot='{"views": 10}',
            data_hash=b"\x04" * 32,
            result_schema_version="v1",
            evidence_status="sufficient",
            last_run_version=1,
            business_node_id="n1",
        )

    def test_result_is_written_to_conclusion(self) -> None:
        db = SqliteDB(("insight_report",))
        self._seed(db)

        _run(
            "sr.insight.report.batch",
            {
                "report_id": "rp1",
                "result": {"conclusion": "本周播放上涨 30%", "evidence": [{"id": 1}]},
            },
            db,
        )

        row = db.fetch("insight_report", report_id="rp1")
        assert row["conclusion"] == "本周播放上涨 30%"
        assert int(row["revision"]) == 3
        assert "本周播放上涨" not in str(row["evidence"])  # 证据里只有引用

    def test_empty_conclusion_is_refused(self) -> None:
        from sparkrise.common.contracts.errors import ValidationError

        db = SqliteDB(("insight_report",))
        self._seed(db)
        with pytest.raises(ValidationError, match="conclusion"):
            _run(
                "sr.insight.report.batch",
                {"report_id": "rp1", "result": {"conclusion": ""}},
                db,
            )
        assert db.fetch("insight_report", report_id="rp1")["conclusion"] is None


class TestViral:
    """``sr.viral.viral.batch``。"""

    def _seed(self, db: SqliteDB, *, status: str = "imported") -> None:
        db.seed(
            "viral_viral",
            tenant_id=TID,
            workspace_id="w1",
            viral_id="vi1",
            library_id="lib1",
            import_type="url",
            structure_json="{}",
            hooks="[]",
            status=status,
            degrades="[]",
            created_at=NOW,
            updated_at=NOW,
            revision=1,
            source_revision=4,
            source_hash=b"\x09" * 32,
            rights_declaration="{}",
            last_run_version=1,
            business_node_id="n1",
        )

    def test_result_marks_structured(self) -> None:
        db = SqliteDB(("viral_viral",))
        self._seed(db)

        _run(
            "sr.viral.viral.batch",
            {
                "viral_id": "vi1",
                "result": {
                    "structure": {"acts": ["hook", "body", "cta"]},
                    "hooks": [{"at": 0, "text": "开头钩子"}],
                },
            },
            db,
        )

        row = db.fetch("viral_viral", viral_id="vi1")
        assert row["status"] == "structured"
        assert "acts" in str(row["structure_json"])

    def test_source_revision_guard_rejects_stale_worker(self) -> None:
        """素材被改过（``source_revision`` 递增）→ 旧结构拆解不能写入。

        处理器每次重读 ``source_revision``，所以这里直接打**仓储**，
        模拟"worker 拿着旧素材版本的拆解结果回来写"。
        """
        import asyncio

        from sparkrise.common.contracts.errors import ConflictError
        from sparkrise.modules.viral.infrastructure.persistence.repositories import (
            ViralRepository,
        )

        db = SqliteDB(("viral_viral",))
        self._seed(db)

        async def _stale_write() -> None:
            async with db.session_factory()() as session:
                await ViralRepository().mark_structured(
                    session,
                    tenant_id=TID,
                    viral_id="vi1",
                    expected_revision=1,
                    expected_source_revision=2,  # 库里是 4 → 素材已变
                    structure={"acts": ["hook"]},
                    hooks=[],
                )

        with pytest.raises(ConflictError):
            asyncio.run(_stale_write())
        assert db.fetch("viral_viral", viral_id="vi1")["status"] == "imported"

    def test_missing_analyzer_fails(self) -> None:
        db = SqliteDB(("viral_viral",))
        self._seed(db)
        with pytest.raises(PortNotConfiguredError, match="viral.analyze"):
            _direct("sr.viral.viral.batch", {"viral_id": "vi1"}, db)
        assert db.fetch("viral_viral", viral_id="vi1")["status"] == "imported"


class TestConversationTurn:
    """``sr.conversation.turn.interactive``。"""

    def _seed(self, db: SqliteDB) -> None:
        db.seed(
            "conversation_conversation",
            conversation_id="cv1",
            tenant_id=TID,
            workspace_id="w1",
            library_id="lib1",
            business_node_id="n1",
            owner_account_id="acc1",
            title="t",
            status="active",
            next_message_seq=1,
            next_turn_no=2,
            scope_snapshot="{}",
            created_at=NOW,
            updated_at=NOW,
            revision=1,
        )
        db.seed(
            "conversation_conversation_turn",
            turn_id="tn1",
            tenant_id=TID,
            workspace_id="w1",
            library_id="lib1",
            business_node_id="n1",
            owner_account_id="acc1",
            conversation_id="cv1",
            turn_no=1,
            run_id="run1",
            request_hash=b"\x05" * 32,
            status="running",
            active_conversation_id="cv1",
            context_message_ids="[]",
            context_hash=b"\x06" * 32,
            configuration_refs="{}",
            accepted_privacy_epoch=1,
            created_at=NOW,
            updated_at=NOW,
            revision=1,
        )

    def test_turn_finish_releases_active_slot_and_appends_message(self) -> None:
        db = SqliteDB(
            (
                "conversation_conversation",
                "conversation_conversation_turn",
                "conversation_conversation_message",
            )
        )
        self._seed(db)

        _run(
            "sr.conversation.turn.interactive",
            {
                "turn_id": "tn1",
                "status": "succeeded",
                "message": {"role": "assistant", "content_text": "这是回答"},
            },
            db,
        )

        turn = db.fetch("conversation_conversation_turn", turn_id="tn1")
        assert turn["status"] == "succeeded"
        # **关键**：活跃槽被释放，否则该用户永远发不出下一轮
        assert turn["active_conversation_id"] is None
        msg = db.fetch("conversation_conversation_message", turn_id="tn1")
        assert msg is not None
        assert msg["content_text"] == "这是回答"
        assert int(msg["seq"]) == 1
        assert int(
            db.fetch("conversation_conversation", conversation_id="cv1")["next_message_seq"]
        ) == 2

    def test_unavailable_governance_keeps_turn_for_reconciliation(self) -> None:
        db = SqliteDB(("conversation_conversation_turn", "conversation_conversation"))
        self._seed(db)
        from sparkrise.common.contracts.errors import PolicyNotConfiguredError

        with pytest.raises(PolicyNotConfiguredError):
            _direct("sr.conversation.turn.interactive", {"turn_id": "tn1"}, db)
        turn = db.fetch("conversation_conversation_turn", turn_id="tn1")
        assert turn["status"] == "running"
        assert turn["active_conversation_id"] == "cv1"


class TestAiProvider:
    """``sr.ai.provider.*``：终态落库 + **释放父槽位**。"""

    def _seed(self, db: SqliteDB) -> None:
        db.seed(
            "ai_provider_call",
            call_id="call1",
            tenant_id=TID,
            caller_service="asset",
            parent_run_id="pr1",
            parent_step_key="step1",
            logical_call_key="lk1",
            model_version_id="mv1",
            request_hash=b"\x07" * 32,
            status="running",
            budget_reservation_id="br1",
            cost_status="estimated",
            currency="CNY",
            deadline_at=NOW,
            created_at=NOW,
            updated_at=NOW,
            revision=1,
            provider_account_ref="pa1",
            provider_code="openai",
            parent_lease_epoch=1,
            parent_input_hash=b"\x08" * 32,
            parent_token_limit=1000,
            parent_cost_limit=10,
            capability_expires_at=NOW,
            access_scope="private",
            active_parent_slot="pr1:step1",
        )

    @pytest.mark.parametrize(
        "task_name",
        ["sr.ai.provider.interactive", "sr.ai.provider.batch"],
    )
    def test_outcome_completes_and_clears_slot(self, task_name: str) -> None:
        db = SqliteDB(("ai_provider_call",))
        self._seed(db)

        _run(
            task_name,
            {
                "call_id": "call1",
                "outcome": {
                    "status": "succeeded",
                    "usage": {"input_tokens": 10, "output_tokens": 20},
                    "actual_cost": "0.12",
                    "result_ref": "s3://res/1.json",
                },
            },
            db,
        )

        row = db.fetch("ai_provider_call", call_id="call1")
        assert row["status"] == "succeeded"
        # **关键**：槽位清空，父步骤才能重试
        assert row["active_parent_slot"] is None
        assert row["cost_status"] == "settled"

    def test_missing_provider_keeps_status(self) -> None:
        db = SqliteDB(("ai_provider_call",))
        self._seed(db)
        with pytest.raises(PortNotConfiguredError, match="ai.provider"):
            _direct("sr.ai.provider.batch", {"call_id": "call1"}, db)
        row = db.fetch("ai_provider_call", call_id="call1")
        assert row["status"] == "running"
        assert row["active_parent_slot"] == "pr1:step1"


class TestNoFakeSuccess:
    """`AGENTS.md`「不删需求或用 stub 冒验」。"""

    def test_every_queue_has_handler(self) -> None:
        assert set(runtime_tasks.registered_handlers()) == set(runtime_tasks.registered_task_names())

    def test_no_queue_is_left_unimplemented(self) -> None:
        """13 个队列全部有处理器（没有一个还靠抛异常占位）。

        处理器数 = 13 + 非队列任务（``ai.call.finished`` 的下行通知处理器）。
        """
        from sparkrise.runtime.celery_app import EXTRA_TASK_SPECS, QUEUE_REGISTRY

        assert len(runtime_tasks.registered_handlers()) == 13 + len(EXTRA_TASK_SPECS)
        queue_tasks = {q.task_name() for q in QUEUE_REGISTRY}
        assert queue_tasks <= set(runtime_tasks.registered_handlers())

    def test_port_errors_are_dependency_unavailable(self) -> None:
        """外部依赖缺失必须是 E0007（503），不是参数错误。"""
        from sparkrise.common.contracts.errors import ErrorCode

        exc = PortNotConfiguredError("ai.provider", task_name="sr.ai.provider.batch")
        assert exc.code is ErrorCode.DEPENDENCY_UNAVAILABLE
        assert "ai.provider" in exc.message
        assert "拒绝伪造结果" in exc.message
        assert registered_capabilities() == []  # 用例结束后不残留


# ---------------------------------------------------------------------------
# W3：BV 已知 ID 只查单不重提（66 §24.2 GAP-05）
# ---------------------------------------------------------------------------


class TestBrandvaultKnownTaskQuery:
    def test_known_task_id_queries_instead_of_reingest(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """degrade 里已有 ``brandvault_task_id`` → 只查单（B03），不重新 ingest。"""
        from sparkrise.modules.asset.application import tasks as asset_tasks

        db = SqliteDB(("asset_parse_task", "asset_chunk"))
        _seed_parse_task(db)
        db.conn.execute(
            "UPDATE asset_parse_task SET degrade = ? WHERE parse_id = 'par_1'",
            ('{"brandvault_task_id": "tsk_known", "brandvault": "accepted"}',),
        )
        db.conn.commit()

        sync_calls: list[Any] = []
        query_calls: list[dict] = []

        async def _fake_sync(*a: Any, **kw: Any) -> dict:
            sync_calls.append(kw)
            return {"brandvault": "accepted", "brandvault_task_id": "tsk_new"}

        async def _fake_query(*, task_id: str, asset_uid: Any, **_: Any) -> dict:
            query_calls.append({"task_id": task_id, "asset_uid": asset_uid})
            return {"brandvault_status": "done", "brandvault_task_id": task_id}

        monkeypatch.setattr(asset_tasks, "_sync_to_brandvault", _fake_sync)
        monkeypatch.setattr(asset_tasks, "_query_brandvault_task", _fake_query)

        out = _run(
            "sr.asset.parse.media",
            {
                "parse_id": "par_1",
                "text": "第一段内容" + "甲" * 30,
                "index_version_id": "idx_1",
                "embedding_model_version_id": "emv_1",
                "chunk_chars": 50,
            },
            db,
        )

        assert sync_calls == [], "已有 task_id 时不得重新提交 B02"
        assert query_calls == [{"task_id": "tsk_known", "asset_uid": None}]
        row = db.fetch("asset_parse_task", tenant_id=TID, parse_id="par_1")
        assert row is not None
        degrade = json.loads(row["degrade"]) if isinstance(row["degrade"], str) else row["degrade"]
        assert degrade.get("brandvault_status") == "done"
        assert degrade.get("brandvault_task_id") == "tsk_known"
        assert out["result"]["status"] == "parsing"  # done alone lacks B04 evidence


class TestBrandvaultPermissionRecheck:
    """W3 权限复查：采纳 BV done 前按本系统现状复核（未删 + 许可可用）。"""

    async def test_deleted_or_unlicensed_version_is_not_adopted(self) -> None:
        from sparkrise.modules.asset.application.tasks import _brandvault_permission_ok

        db = SqliteDB(("asset_asset", "asset_asset_version", "asset_asset_license"))
        now = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
        db.seed(
            "asset_asset",
            tenant_id=TID, workspace_id="w1", asset_id="as1", library_id="lib1",
            category_id=None, asset_type="video", file_key="k", sha256=b"\x00" * 32,
            size_bytes=1, duration_sec=0, tags="[]", ai_tags="[]", status="ready",
            version=1, uploader="a", license="{}", auth_expire=None, channels="[]",
            commercial=1, angles_3d="[]", project_tags="[]", degraded=0, error_code="",
            deleted_at=None, created_at=now, updated_at=now, revision=1,
            current_version_id="av1", rights_status="unknown", business_node_id="n1",
        )
        db.seed(
            "asset_asset_version",
            tenant_id=TID, workspace_id="w1", library_id="lib1", version_id="av1",
            asset_id="as1", version_no=1, file_key="k", sha256=b"\x00" * 32,
            size_bytes=1, note=None, operator="a", created_at=now, updated_at=now,
            revision=1, object_id="o1", mime="video/mp4", license_snapshot="{}",
            source_revision=1, business_node_id="n1",
        )
        db.conn.commit()

        async def _with_session(fn):
            async with db.session_factory()() as _s:
                return await fn(_s)

        # 无许可行 + 主档 unknown → 不可用
        assert await _with_session(
            lambda s: _brandvault_permission_ok(s, tenant_id=TID, asset_version_id="av1")
        ) is False
        # 素材被删除 → 不可用
        db.conn.execute("UPDATE asset_asset SET deleted_at = '2026-12-20T00:00:00'")
        assert await _with_session(
            lambda s: _brandvault_permission_ok(s, tenant_id=TID, asset_version_id="av1")
        ) is False
