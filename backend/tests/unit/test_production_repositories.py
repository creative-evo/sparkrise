"""production 模块仓储契约测试。

真实 MySQL 的 21 场景 58 项验证已在 WL-142 完成。
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path
from types import SimpleNamespace

from sparkrise.modules.production.infrastructure.persistence.repositories import (
    AUDIT_STATUS,
    EDIT_STATUS,
    GENERATE_MODES,
    MATERIAL_PREFERENCES,
    RATIOS,
    REGEN_STATUS,
    TASK_STATUS,
    EditVersionRepository,
    GenerateTaskRepository,
    RegenShotRepository,
    input_fingerprint,
    timeline_fingerprint,
)

PRD_FILE = (
    Path(__file__).resolve().parents[2]
    / "src" / "sparkrise" / "modules" / "production"
    / "infrastructure" / "persistence" / "repositories.py"
)


class TestPointsThreePhase:
    """**点数三段式**：预扣 → 结算 / 退回。"""

    def test_reserve_records_credentials(self) -> None:
        src = inspect.getsource(GenerateTaskRepository.reserve_points)
        assert "points_reservation_id" in src
        assert "cost_points" in src

    def test_settle_uses_actual_points(self) -> None:
        """结算时 ``cost_points`` 改为**实际值**，不是预扣上限。"""
        src = inspect.getsource(GenerateTaskRepository.settle)
        assert '"cost_points": actual_points' in src
        assert "billing_command_id" in src

    def test_settle_only_from_generating(self) -> None:
        """只有 ``generating`` 可结算——防重复结算。"""
        src = inspect.getsource(GenerateTaskRepository.settle)
        assert "status = 'generating'" in src

    def test_fail_releases_points(self) -> None:
        """失败时退回点数：``cost_points=0`` 且清预扣凭据。"""
        src = inspect.getsource(GenerateTaskRepository.fail)
        assert "release_points" in src
        assert '"cost_points"] = 0' in src
        assert '"points_reservation_id"] = None' in src

    def test_fail_keeps_billing_command(self) -> None:
        """**不清理 ``billing_command_id``**——若已结算需保留凭据对账。

        只检查 ``assignments`` 部分（docstring 里会提到该字段名）。
        """
        src = inspect.getsource(GenerateTaskRepository.fail)
        # 所有 spec.assignments[...] = 的赋值都不应碰 billing_command_id
        assigns = [
            ln for ln in src.splitlines()
            if "assignments[" in ln or ("\"status\":" in ln)
        ]
        joined = "\n".join(assigns)
        assert "billing_command_id" not in joined

    def test_negative_points_rejected(self) -> None:
        for fn in (
            GenerateTaskRepository.reserve_points,
            GenerateTaskRepository.settle,
        ):
            src = inspect.getsource(fn)
            assert "不能为负" in src


class TestFailSettlementSql:
    """``fail()`` 实际执行 SQL 的回归（用记录型假 session 抓取 ``CasSpec.build`` 结果）。

    回归：旧实现在 ``fail()`` 顶部构造了一份从未接入 ``CasSpec`` 的局部
    ``assignments`` 死字典（含 ``retry_count: 0``），容易误读为它生效。
    """

    class _RecordingSession:
        def __init__(self) -> None:
            self.sql = ""
            self.params: dict[str, object] = {}

        async def execute(self, stmt, params):  # type: ignore[no-untyped-def]
            self.sql = str(stmt)
            self.params = dict(params)
            return SimpleNamespace(rowcount=1)

    async def test_fail_sql_keeps_retry_finished_stale_guard(self) -> None:
        session = self._RecordingSession()
        await GenerateTaskRepository().fail(
            session,
            tenant_id="t1",
            task_id="task1",
            expected_revision=3,
            expected_run_version=2,
            error_code="WORKER_CRASH",
        )
        sql = session.sql
        assert "retry_count = retry_count + 1" in sql
        assert "finished_at = :__now" in sql
        assert "last_run_version = :__rv" in sql
        assert "status = 'generating'" in sql
        # 赋值走 CasSpec 绑定参数，值在 params 里而非 SQL 字面量
        assert "status = :" in sql
        assert "failed" in session.params.values()
        assert "error_code = :" in sql
        assert "cost_points = :" in sql
        assert "points_reservation_id = :" in sql
        assert "revision = :__rev" in sql
        assert "billing_command_id" not in sql
        assert session.params["__rv"] == 2
        assert session.params["__rev"] == 3
        assert "WORKER_CRASH" in session.params.values()

    async def test_fail_without_release_omits_points_columns(self) -> None:
        session = self._RecordingSession()
        await GenerateTaskRepository().fail(
            session,
            tenant_id="t1",
            task_id="task1",
            expected_revision=1,
            expected_run_version=1,
            error_code="E",
            release_points=False,
        )
        assert "cost_points" not in session.sql
        assert "points_reservation_id" not in session.sql
        assert "billing_command_id" not in session.sql

    def test_fail_has_no_unused_assignments_dict(self) -> None:
        src = inspect.getsource(GenerateTaskRepository.fail)
        assert "assignments: dict[str, Any] = {" not in src


class TestIdempotencyKeyNoUniqueIndex:
    """**重要发现**：DDL 里 ``idempotency_key`` 无唯一索引。"""

    def test_uses_atomic_insert(self) -> None:
        """因为无唯一索引，用 ``INSERT ... WHERE NOT EXISTS`` 保证原子。"""
        src = inspect.getsource(GenerateTaskRepository.create)
        assert "WHERE NOT EXISTS" in src
        assert "idempotency_key = :ikey" in src

    def test_returns_existing_on_conflict(self) -> None:
        src = inspect.getsource(GenerateTaskRepository.create)
        assert "idempotent" in src
        assert "幂等命中" in src

    def test_key_length_limited_to_1024(self) -> None:
        """1024 字符 × utf8mb4 = 4096 字节，超 InnoDB 索引上限 3072。

        这解释了为什么 DDL 没给唯一索引。
        """
        src = inspect.getsource(GenerateTaskRepository.create)
        assert "1024" in src


class TestGenerateTask:
    def test_mode_whitelist(self) -> None:
        assert GENERATE_MODES == {
            "script_to_video", "image_to_video", "avatar_talk", "mixed"
        }

    def test_ratio_whitelist(self) -> None:
        assert "9:16" in RATIOS and "16:9" in RATIOS

    def test_duration_positive(self) -> None:
        src = inspect.getsource(GenerateTaskRepository.create)
        assert "target_duration <= 0" in src

    def test_stale_run_version_rejected(self) -> None:
        """与 asset/plan 同构——本项目第 4 处使用该模式。"""
        src = inspect.getsource(GenerateTaskRepository.advance_progress)
        assert "stale_guard" in src
        assert 'params["__rv"]' in src

    def test_bump_run_version(self) -> None:
        src = inspect.getsource(GenerateTaskRepository.bump_run_version)
        assert "last_run_version = last_run_version + 1" in src

    def test_status_values(self) -> None:
        assert "generating" in TASK_STATUS
        assert "ready" in TASK_STATUS
        assert "expired" in TASK_STATUS

    def test_audit_status_values(self) -> None:
        assert AUDIT_STATUS == {"pending", "approved", "rejected", "skipped"}

    def test_material_preferences(self) -> None:
        assert MATERIAL_PREFERENCES == {
            "real_first", "ai_first", "real_only", "ai_only"
        }


class TestTimelineFingerprint:
    def test_includes_tracks(self) -> None:
        a = timeline_fingerprint([{"c": 1}], {}, [])
        b = timeline_fingerprint([{"c": 2}], {}, [])
        assert a != b

    def test_includes_style(self) -> None:
        a = timeline_fingerprint([], {"font": "a"}, [])
        b = timeline_fingerprint([], {"font": "b"}, [])
        assert a != b

    def test_includes_subtitles(self) -> None:
        """**关键**：只算 tracks 的话，改字幕不触发重渲染——用户看到旧字幕。"""
        a = timeline_fingerprint([], {}, [{"text": "a"}])
        b = timeline_fingerprint([], {}, [{"text": "b"}])
        assert a != b

    def test_deterministic(self) -> None:
        a = timeline_fingerprint([{"x": 1}], {"y": 2}, [{"z": 3}])
        b = timeline_fingerprint([{"x": 1}], {"y": 2}, [{"z": 3}])
        assert a == b

    def test_32_bytes(self) -> None:
        assert len(timeline_fingerprint([], {}, [])) == 32


class TestEditVersion:
    def test_version_no_auto_increments(self) -> None:
        src = inspect.getsource(EditVersionRepository.create)
        assert "MAX(version_no)" in src

    def test_parent_chain(self) -> None:
        """``parent_edit_id`` 自引用——形成编辑历史链。"""
        src = inspect.getsource(EditVersionRepository.create)
        assert "parent_edit_id" in src

    def test_draft_flag(self) -> None:
        """草稿版本可被后续替换；确认后 ``is_draft=0``。"""
        src = PRD_FILE.read_text(encoding="utf-8")
        assert "is_draft" in src

    def test_mark_ready_clears_draft(self) -> None:
        src = inspect.getsource(EditVersionRepository.mark_ready)
        assert '"is_draft": 0' in src

    def test_update_timeline_recomputes_hash(self) -> None:
        src = inspect.getsource(EditVersionRepository.update_timeline)
        assert "timeline_hash" in src
        assert "timeline_fingerprint" in src

    def test_update_only_in_editing(self) -> None:
        src = inspect.getsource(EditVersionRepository.update_timeline)
        assert "status = 'editing'" in src

    def test_status_values(self) -> None:
        assert EDIT_STATUS == {"editing", "rendering", "ready", "failed"}


class TestRegenShot:
    def test_binds_parent_edit_revision(self) -> None:
        """必须记录「基于编辑的哪个修订」——否则结果回来不知编辑是否已变。"""
        src = inspect.getsource(RegenShotRepository.create)
        assert "parent_edit_revision" in src

    def test_positive_revision(self) -> None:
        src = inspect.getsource(RegenShotRepository.create)
        assert "parent_edit_revision < 1" in src

    def test_result_revision_set(self) -> None:
        src = inspect.getsource(RegenShotRepository.complete)
        assert "result_revision" in src

    def test_complete_only_from_running(self) -> None:
        src = inspect.getsource(RegenShotRepository.complete)
        assert "status = 'running'" in src

    def test_status_values(self) -> None:
        assert REGEN_STATUS == {"running", "ready", "failed"}


class TestFingerprints:
    def test_input_fingerprint_key_order_free(self) -> None:
        assert input_fingerprint({"a": 1, "b": 2}) == input_fingerprint({"b": 2, "a": 1})

    def test_input_fingerprint_32_bytes(self) -> None:
        assert len(input_fingerprint({})) == 32


class TestBoundaries:
    def test_only_production_tables(self) -> None:
        src = PRD_FILE.read_text(encoding="utf-8")
        tables = {
            t.lower()
            for t in re.findall(
                r"(?:FROM|JOIN|UPDATE|INTO)\s+(production_[a-z_]+)", src
            )
        }
        allowed = {
            "production_generate_task",
            "production_edit_version",
            "production_regen_shot",
            # UE-port-25：分镜落库落在「已提交阶段的结果引用」上
            # （``production_workflow_step.result_ref``）。仍是本模块表，
            # 不跨模块（不含任何其它模块前缀）。
            "production_workflow_step",
        }
        unknown = tables - allowed
        assert not unknown, f"意外引用 {unknown}"

    def test_uses_db_cas_base(self) -> None:
        """新模块应统一用 CAS 基类（WL-141）。"""
        src = PRD_FILE.read_text(encoding="utf-8")
        assert "from sparkrise.common.db_cas import" in src
        assert "CasSpec" in src
        assert "stale_guard" in src

    def test_uses_timezone_helpers(self) -> None:
        src = PRD_FILE.read_text(encoding="utf-8")
        assert "ensure_utc" in src
        assert "to_db_naive" in src
