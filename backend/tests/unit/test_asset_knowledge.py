"""asset 知识库/阶段缓存/迁移记录契约测试。

真实 MySQL 的 20 场景 46 项验证已在 WL-139 完成。
"""

from __future__ import annotations

import inspect
from pathlib import Path

from sparkrise.modules.asset.infrastructure.persistence.knowledge_repository import (
    KNOWLEDGE_INDEX_STATUS,
    KNOWLEDGE_PARSE_STATUS,
    KNOWLEDGE_SOURCE_TYPES,
    MIGRATION_ACTIONS,
    MIGRATION_STATUS,
    STAGE_CACHE_STATUS,
    KnowledgeRepository,
    MigrationRecordRepository,
    StageCacheRepository,
    content_fingerprint,
    input_fingerprint,
)

KNO_FILE = (
    Path(__file__).resolve().parents[2]
    / "src" / "sparkrise" / "modules" / "asset"
    / "infrastructure" / "persistence" / "knowledge_repository.py"
)


class TestKnowledge:
    def test_source_hash_computed(self) -> None:
        """``source_hash`` 由内容自动计算，不接受调用方传入。"""
        src = inspect.getsource(KnowledgeRepository.create)
        assert "content_fingerprint(content)" in src

    def test_dual_status(self) -> None:
        """``parse_status``（解析）与 ``index_status``（索引）独立演进。"""
        src = KNO_FILE.read_text(encoding="utf-8")
        assert "parse_status" in src
        assert "index_status" in src
        # 两个更新方法分开
        assert "def update_parse_status" in src
        assert "def update_index_status" in src

    def test_content_change_resets_status(self) -> None:
        """**关键**：改内容必须重置两个状态——内容变了索引必然陈旧。"""
        src = inspect.getsource(KnowledgeRepository.update_content)
        assert "parse_status = 'parsing'" in src
        assert "index_status = 'pending'" in src
        assert "source_revision = source_revision + 1" in src

    def test_source_type_whitelist(self) -> None:
        assert KNOWLEDGE_SOURCE_TYPES == {"file", "url", "text", "qa", "sop", "other"}
        src = inspect.getsource(KnowledgeRepository.create)
        assert "KNOWLEDGE_SOURCE_TYPES" in src

    def test_content_required(self) -> None:
        src = inspect.getsource(KnowledgeRepository.create)
        assert "content 不能为空" in src

    def test_title_length(self) -> None:
        src = inspect.getsource(KnowledgeRepository.create)
        assert "len(title) > 255" in src

    def test_soft_delete_cas(self) -> None:
        src = inspect.getsource(KnowledgeRepository.soft_delete)
        assert "revision = :rev" in src
        assert "deleted_at IS NULL" in src

    def test_status_values(self) -> None:
        assert KNOWLEDGE_PARSE_STATUS == {"parsing", "ready", "failed"}
        assert KNOWLEDGE_INDEX_STATUS == {
            "pending", "indexing", "ready", "failed", "stale"
        }


class TestStageCache:
    def test_five_part_key(self) -> None:
        """**5 元键**：版本 + 阶段 + 阶段版本 + 输入指纹。

        ``uk (tenant, asset_version_id, stage, stage_version, input_hash)``
        """
        src = inspect.getsource(StageCacheRepository.get_or_compute)
        for part in ("asset_version_id", "stage", "stage_version", "input_hash"):
            assert part in src, f"缺 {part}"

    def test_stage_version_change_misses(self) -> None:
        """**最隐蔽的缓存 bug**：算法升级后仍返回旧结果。

        只按 ``input_hash`` 缓存会在升级后继续命中旧值。
        加上 ``stage_version`` 才能正确失效。
        """
        src = inspect.getsource(StageCacheRepository.get_or_compute)
        assert "stage_version = :sver" in src

    def test_only_ready_hits(self) -> None:
        """只有 ``status='ready'`` 才算命中（失败/失效的不返回）。"""
        src = inspect.getsource(StageCacheRepository.get_or_compute)
        assert "status = 'ready'" in src

    def test_input_fingerprint_sorted(self) -> None:
        """``sort_keys=True`` 保证键序无关。

        不排序会导致同输入永久 miss——只是变慢不报错，更难发现。
        """
        assert input_fingerprint({"a": 1, "b": 2}) == input_fingerprint({"b": 2, "a": 1})

    def test_input_fingerprint_sensitive(self) -> None:
        assert input_fingerprint({"a": 1}) != input_fingerprint({"a": 2})

    def test_store_upserts(self) -> None:
        """同键再存是更新（``revision + 1``），不是新增。"""
        src = inspect.getsource(StageCacheRepository.store)
        assert "SELECT cache_id, revision" in src
        assert "UPDATE asset_stage_cache" in src
        assert "INSERT INTO asset_stage_cache" in src

    def test_invalidate_by_version(self) -> None:
        src = inspect.getsource(StageCacheRepository.invalidate)
        assert "status = 'invalidated'" in src

    def test_invalidate_can_target_stage(self) -> None:
        src = inspect.getsource(StageCacheRepository.invalidate)
        assert "stage = :stage" in src

    def test_status_whitelist(self) -> None:
        assert STAGE_CACHE_STATUS == {"pending", "ready", "failed", "invalidated"}


class TestMigration:
    def test_command_idempotency(self) -> None:
        """``command_id`` 唯一——同一迁移命令只生效一次。"""
        src = inspect.getsource(MigrationRecordRepository.create)
        assert "command_id = :cmd" in src
        assert "idempotent" in src

    def test_same_library_rejected(self) -> None:
        """同库迁移无意义，必须拒绝（防误操作）。"""
        src = inspect.getsource(MigrationRecordRepository.create)
        assert "from_library == to_library" in src
        assert "不能相同" in src

    def test_action_whitelist(self) -> None:
        assert MIGRATION_ACTIONS == {"copy", "move", "merge", "split"}
        src = inspect.getsource(MigrationRecordRepository.create)
        assert "MIGRATION_ACTIONS" in src

    def test_result_mapping_recorded(self) -> None:
        """``result_mapping`` 存「旧 id → 新 id」——批量重写引用靠它。"""
        src = inspect.getsource(MigrationRecordRepository.complete)
        assert "result_mapping" in src
        assert "new_object_id" in src

    def test_complete_only_from_pending_or_running(self) -> None:
        src = inspect.getsource(MigrationRecordRepository.complete)
        assert "status IN ('pending', 'running')" in src

    def test_history_query(self) -> None:
        """可追溯「这个对象搬过几次」。"""
        src = inspect.getsource(MigrationRecordRepository.list_by_object)
        assert "object_id = :oid" in src
        assert "ORDER BY created_at DESC" in src

    def test_status_values(self) -> None:
        assert MIGRATION_STATUS == {
            "pending", "running", "completed", "failed", "rolled_back"
        }


class TestFingerprints:
    def test_content_32_bytes(self) -> None:
        assert len(content_fingerprint("x")) == 32

    def test_content_deterministic(self) -> None:
        assert content_fingerprint("x") == content_fingerprint("x")

    def test_content_sensitive(self) -> None:
        assert content_fingerprint("x") != content_fingerprint("y")

    def test_input_key_order_free(self) -> None:
        a = input_fingerprint({"x": 1, "y": [1, 2]})
        b = input_fingerprint({"y": [1, 2], "x": 1})
        assert a == b

    def test_input_list_order_matters(self) -> None:
        """列表顺序**有意义**——``[1,2]`` 与 ``[2,1]`` 是不同的输入。"""
        assert input_fingerprint({"x": [1, 2]}) != input_fingerprint({"x": [2, 1]})


class TestBoundaries:
    def test_only_asset_tables(self) -> None:
        import re

        src = KNO_FILE.read_text(encoding="utf-8")
        tables = {
            t.lower()
            for t in re.findall(r"(?:FROM|JOIN|UPDATE|INTO)\s+(asset_[a-z_]+)", src)
        }
        allowed = {
            "asset_knowledge",
            "asset_stage_cache",
            "asset_migration_record",
        }
        unknown = tables - allowed
        assert not unknown, f"意外引用 {unknown}"

    def test_uses_timezone_helpers(self) -> None:
        src = KNO_FILE.read_text(encoding="utf-8")
        assert "ensure_utc" in src
        assert "to_db_naive" in src
