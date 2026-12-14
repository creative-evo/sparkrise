"""asset 处理分组契约测试（解析/分块/索引版本/工作流运行）。

真实 MySQL 的 20 场景 52 项验证已在 WL-138 完成。
"""

from __future__ import annotations

import inspect
from pathlib import Path

from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.asset.infrastructure.persistence.processing_repository import (
    CHUNK_SOURCE_TYPES,
    INDEX_STATUS,
    INDEX_VERSION_STATUS,
    PARSE_STAGES,
    PARSE_STATUS,
    ChunkRepository,
    IndexVersionRepository,
    ParseTaskRepository,
    chunk_fingerprint,
)

PRS_FILE = (
    Path(__file__).resolve().parents[2]
    / "src" / "sparkrise" / "modules" / "asset"
    / "infrastructure" / "persistence" / "processing_repository.py"
)


class TestParseTask:
    def test_status_and_stage_separated(self) -> None:
        """``status``（用户看）与 ``stage``（运维看）必须分开。

        只有一个字段会导致「失败时不知道失败在解析还是索引」。
        """
        src = inspect.getsource(ParseTaskRepository.advance)
        assert "stage = :stage" in src
        assert "status = :status" in src

    def test_stage_pipeline_order(self) -> None:
        assert PARSE_STAGES == ("queued", "transcribing", "chunking", "indexing", "done")

    def test_stage_whitelist_enforced(self) -> None:
        src = inspect.getsource(ParseTaskRepository.advance)
        assert "PARSE_STAGES" in src

    def test_status_whitelist(self) -> None:
        assert PARSE_STATUS == {"parsing", "ready", "failed"}

    def test_progress_range(self) -> None:
        src = inspect.getsource(ParseTaskRepository.advance)
        assert "0 <= progress <= 100" in src

    def test_stale_run_version_rejected(self) -> None:
        """**关键**：``last_run_version`` 校验防陈旧 worker 回写。

        任务重试后，第 1 次运行的 worker 可能才回来。
        不校验会导致旧结果覆盖新结果——分布式任务最常见 bug。
        """
        src = inspect.getsource(ParseTaskRepository.advance)
        assert "last_run_version = :rv" in src
        assert "陈旧" in src

    def test_bump_run_version_is_key_mechanism(self) -> None:
        """递增 ``last_run_version`` 是防陈旧写入的核心动作。"""
        src = inspect.getsource(ParseTaskRepository.bump_run_version)
        assert "last_run_version = last_run_version + 1" in src
        # 只有 retryable 才能重试
        assert "retryable = 1" in src

    def test_fail_records_retryable(self) -> None:
        src = inspect.getsource(ParseTaskRepository.fail)
        assert "retryable = :rt" in src
        assert "degrade" in src


class TestChunk:
    def test_point_id_unique_within_version(self) -> None:
        """**唯一键含 ``index_version_id``**：点位只在版本内唯一。

        蓝绿切换时新旧版本共存，同一点位 id 两边都可能存在。
        """
        src = inspect.getsource(ChunkRepository.bulk_create)
        assert "index_version_id" in src
        assert "point_id" in src

    def test_fingerprint_includes_point_id(self) -> None:
        """指纹含 ``point_id`` 与正文——点位变也视为内容变。"""
        h1 = chunk_fingerprint("abc", "p1")
        h2 = chunk_fingerprint("abc", "p2")
        assert h1 != h2

    def test_fingerprint_includes_text(self) -> None:
        assert chunk_fingerprint("abc", "p1") != chunk_fingerprint("abd", "p1")

    def test_fingerprint_deterministic(self) -> None:
        assert chunk_fingerprint("abc", "p1") == chunk_fingerprint("abc", "p1")

    def test_fingerprint_32_bytes(self) -> None:
        assert len(chunk_fingerprint("abc", "p1")) == 32

    def test_source_type_whitelist(self) -> None:
        assert CHUNK_SOURCE_TYPES == {"asset", "knowledge", "artifact"}
        src = inspect.getsource(ChunkRepository.bulk_create)
        assert "CHUNK_SOURCE_TYPES" in src

    def test_requires_point_id_and_text(self) -> None:
        src = inspect.getsource(ChunkRepository.bulk_create)
        assert "point_id" in src and "text" in src
        assert "每块必须含" in src

    def test_verify_integrity_recomputes(self) -> None:
        """完整性校验**重算**指纹，不是只读存储值。"""
        src = inspect.getsource(ChunkRepository.verify_integrity)
        assert "chunk_fingerprint" in src
        assert "mismatched" in src


class TestIndexVersion:
    def test_alias_vs_physical_separated(self) -> None:
        """**蓝绿关键**：别名（应用认）与物理集合（可换）分离。"""
        src = inspect.getsource(IndexVersionRepository.create)
        assert "collection_alias" in src
        assert "physical_collection" in src

    def test_activate_retires_old_first(self) -> None:
        """**顺序不能错**：先退役旧 active，否则撞唯一键。

        ``uk (tenant, scope_key, index_kind, active_alias)``
        """
        src = inspect.getsource(IndexVersionRepository.activate)
        idx_retire = src.find("status = 'retired'")
        idx_activate = src.find("status = 'active'")
        assert idx_retire > 0 and idx_activate > 0
        assert idx_retire < idx_activate, "必须先退役再激活"

    def test_activate_uses_cas(self) -> None:
        src = inspect.getsource(IndexVersionRepository.activate)
        assert "revision = :rev" in src

    def test_activate_sets_activated_at(self) -> None:
        src = inspect.getsource(IndexVersionRepository.activate)
        assert "activated_at = :now" in src

    def test_get_active_returns_single(self) -> None:
        """一个作用域+类型只有一个 active（由唯一键保证）。"""
        src = inspect.getsource(IndexVersionRepository.get_active)
        assert "status = 'active'" in src
        assert "LIMIT 1" in src

    def test_dimensions_positive(self) -> None:
        src = inspect.getsource(IndexVersionRepository.create)
        assert "dimensions <= 0" in src

    def test_distance_metric_whitelist(self) -> None:
        src = inspect.getsource(IndexVersionRepository.create)
        assert "cosine" in src and "dot" in src and "euclid" in src

    def test_status_values(self) -> None:
        assert INDEX_VERSION_STATUS == {"building", "active", "retired", "failed"}
        assert INDEX_STATUS == {"pending", "indexing", "ready", "failed", "stale"}


class TestWorkflowRun:
    def test_lease_not_lock(self) -> None:
        """用**租约**而非锁：worker 崩溃时租约自动到期，不会永久占住。"""
        src = inspect.getsource(WorkflowRunRepository.acquire_lease)
        assert "lease_until" in src
        assert "lease_until IS NULL OR lease_until < :now" in src

    def test_lease_epoch_increments(self) -> None:
        """``lease_epoch + 1`` 让旧 token 立即失效（防复活 worker）。"""
        src = inspect.getsource(WorkflowRunRepository.acquire_lease)
        assert "lease_epoch = lease_epoch + 1" in src

    def test_lease_token_is_unguessable(self) -> None:
        """租约凭据必须不可猜（``secrets`` 生成，不是自增/时间戳）。

        asset 侧曾有自己的一份 run 仓储用 ``uuid.uuid4()``；那份实现绕过了
        状态机与 Outbox 事件，已删除，现统一用 ``common.workflow``。
        """
        src = inspect.getsource(WorkflowRunRepository.acquire_lease)
        assert "_new_id(\"lease\")" in src or "token_hex" in src

    def test_input_hash_computed(self) -> None:
        """``input_hash`` 是输入快照的 sha256（可判断"同输入"）。

        common 的实现把 hash 收敛到 ``_hash32``（规范化 JSON 后 sha256），
        所以这里断言「start 调 _hash32」+「_hash32 真用 sha256」两段。
        """
        from sparkrise.common import workflow as workflow_mod

        src = inspect.getsource(WorkflowRunRepository.start)
        assert "input_hash" in src
        assert "_hash32(" in src
        assert "sha256" in inspect.getsource(workflow_mod._hash32)

    def test_budget_fields(self) -> None:
        """预算三元组：``max_steps`` / ``max_tokens`` / ``max_cost``。"""
        src = inspect.getsource(WorkflowRunRepository.start)
        assert "max_steps" in src
        assert "max_tokens" in src
        assert "max_cost" in src

    def test_negative_cost_rejected(self) -> None:
        src = inspect.getsource(WorkflowRunRepository.start)
        assert "max_cost < 0" in src

    def test_access_scope_whitelist(self) -> None:
        src = inspect.getsource(WorkflowRunRepository.start)
        assert "tenant" in src and "workspace" in src and "private" in src


class TestBoundaries:
    def test_only_asset_tables(self) -> None:
        import re

        src = PRS_FILE.read_text(encoding="utf-8")
        tables = {
            t.lower()
            for t in re.findall(r"(?:FROM|JOIN|UPDATE|INTO)\s+(asset_[a-z_]+)", src)
        }
        allowed = {
            "asset_parse_task",
            "asset_chunk",
            "asset_index_version",
            "asset_workflow_run",
            # AI-06 合规结果（asset 域自己的审核记录，卡4 resolver 点查）
            "asset_audit_record",
        }
        unknown = tables - allowed
        assert not unknown, f"意外引用 {unknown}"

    def test_uses_timezone_helpers(self) -> None:
        src = PRS_FILE.read_text(encoding="utf-8")
        assert "ensure_utc" in src
        assert "to_db_naive" in src
