"""insight 模块仓储契约测试。

真实 MySQL 的 22 场景 53 项验证已在 WL-145 完成。
"""

from __future__ import annotations

import inspect
from pathlib import Path

from sparkrise.modules.insight.infrastructure.persistence.repositories import (
    BATCH_TYPES,
    DATA_SOURCES,
    EVIDENCE_STATUS,
    REPORT_TYPES,
    SUGGESTION_STATUS,
    EventRepository,
    IterationSuggestionRepository,
    MetricObservationRepository,
    ReportRepository,
    data_fingerprint,
    row_fingerprint,
)

INS_FILE = (
    Path(__file__).resolve().parents[2]
    / "src" / "sparkrise" / "modules" / "insight"
    / "infrastructure" / "persistence" / "repositories.py"
)


class TestNineColumnKey:
    """**9 列唯一键**——口径版本化是本模块最核心的设计。"""

    def test_all_nine_parts_in_insert(self) -> None:
        """唯一键的 9 个组成必须全部写入。"""
        src = inspect.getsource(MetricObservationRepository.record)
        for part in (
            "platform", "platform_account_ref", "content_id", "metric_date",
            "window_start", "window_end", "data_source", "caliber_version",
        ):
            assert part in src, f"缺 {part}"

    def test_caliber_version_required(self) -> None:
        """口径必须版本化——否则新旧口径会互相覆盖。"""
        src = inspect.getsource(MetricObservationRepository.record)
        assert "caliber_version 不能为空" in src
        assert "口径必须版本化" in src

    def test_caliber_snapshot_stored(self) -> None:
        """只存版本号不够——定义原文丢失就无法解释历史数据。"""
        src = inspect.getsource(MetricObservationRepository.record)
        assert "caliber_definition" in src
        assert "caliber_snapshot" in src

    def test_window_validated(self) -> None:
        """``window_end > window_start``——窗口决定聚合粒度。"""
        src = inspect.getsource(MetricObservationRepository.record)
        assert "window_end <= window_start" in src

    def test_find_existing_by_full_key(self) -> None:
        """导入前去重必须按**完整 9 列**查。"""
        src = inspect.getsource(MetricObservationRepository.find_existing)
        for part in (
            "platform = :p", "platform_account_ref = :pref",
            "content_id = :cid", "metric_date = :mdate",
            "window_start = :ws", "window_end = :we",
            "data_source = :dsrc", "caliber_version = :cver",
        ):
            assert part in src, f"缺 {part}"


class TestMoneyPairing:
    """**金额与币种的成对规则**（本轮修正过）。"""

    def test_any_amount_requires_currency(self) -> None:
        src = inspect.getsource(MetricObservationRepository.record)
        assert "has_amount and not has_currency" in src

    def test_currency_requires_amount(self) -> None:
        src = inspect.getsource(MetricObservationRepository.record)
        assert "has_currency and not has_amount" in src

    def test_not_individual_pairing(self) -> None:
        """**不是**「spend 与 currency 成对」的独立校验。

        那样会要求 spend 和 revenue 必须同时给，
        但「只有投放花费、暂无收入」是完全正常的业务场景。
        """
        src = inspect.getsource(MetricObservationRepository.record)
        # 不应有旧式的两个独立成对检查
        assert "(spend is None) != (currency is None)" not in src
        assert "(revenue is None) != (currency is None)" not in src

    def test_currency_uppercased(self) -> None:
        src = inspect.getsource(MetricObservationRepository.record)
        assert "currency.strip().upper()" in src


class TestCorrection:
    def test_correction_batch_type(self) -> None:
        """修正走 ``source_batch_type='correction'``，不静默覆盖。"""
        src = inspect.getsource(MetricObservationRepository.correct)
        assert '"correction"' in src

    def test_correction_is_cas(self) -> None:
        src = inspect.getsource(MetricObservationRepository.correct)
        assert "expected_revision" in src


class TestEvent:
    def test_source_event_idempotency(self) -> None:
        """埋点 SDK 会自动重试，同源事件必须去重。"""
        src = inspect.getsource(EventRepository.record)
        assert "source_event_id = :src" in src
        assert "WHERE NOT EXISTS" in src

    def test_session_hashed(self) -> None:
        """``session_hash`` 脱敏——能关联会话但不暴露原始 id。"""
        src = inspect.getsource(EventRepository.record)
        assert "session_hash" in src
        assert "sha256" in src

    def test_payload_hash_recorded(self) -> None:
        src = inspect.getsource(EventRepository.record)
        assert "payload_hash" in src

    def test_session_query_uses_hash(self) -> None:
        src = inspect.getsource(EventRepository.list_by_session)
        assert "session_hash = :sh" in src


class TestReportReproducibility:
    """**四重可复现性**：data_snapshot + data_hash + model_snapshot + prompt_version。"""

    def test_four_fields_present(self) -> None:
        src = INS_FILE.read_text(encoding="utf-8")
        for f in ("data_snapshot", "data_hash", "model_snapshot", "prompt_version_id"):
            assert f in src, f"缺 {f}"

    def test_data_hash_computed(self) -> None:
        src = inspect.getsource(ReportRepository.create)
        assert "data_fingerprint(data_snapshot)" in src

    def test_verify_reproducible_recomputes(self) -> None:
        """**重算** hash 与库中比对——检测篡改。"""
        src = inspect.getsource(ReportRepository.verify_reproducible)
        assert "data_fingerprint(snapshot)" in src
        assert '"ok"' in src

    def test_evidence_status_whitelist(self) -> None:
        # `31:266` 四值：invalid 仅由复算失败 mark_invalid 写入
        assert EVIDENCE_STATUS == {"sufficient", "insufficient", "invalid", "partial"}

    def test_complete_rejects_stale(self) -> None:
        """AI 回填必须防陈旧 worker。"""
        src = inspect.getsource(ReportRepository.complete)
        assert "stale_guard" in src

    def test_complete_only_once(self) -> None:
        """``conclusion IS NULL`` —— 已回填的不能再回填。"""
        src = inspect.getsource(ReportRepository.complete)
        assert "conclusion IS NULL" in src

    def test_report_types(self) -> None:
        assert "content_performance" in REPORT_TYPES
        assert "trend_forecast" in REPORT_TYPES


class TestSuggestion:
    def test_apply_records_plan_revision(self) -> None:
        """**乐观并发凭据**：用户看建议时计划是第几版。

        应用时若实际 revision 不符，说明计划被人改过。
        """
        src = inspect.getsource(IterationSuggestionRepository.mark_applied)
        assert "target_plan_revision" in src
        assert "applied_plan_id" in src

    def test_apply_command_idempotency(self) -> None:
        """``apply_command_id`` 防双击应用两次。"""
        src = inspect.getsource(IterationSuggestionRepository.mark_applied)
        assert "apply_command_id" in src

    def test_apply_only_once(self) -> None:
        """``applied = 0`` —— 已应用的不再应用。"""
        src = inspect.getsource(IterationSuggestionRepository.mark_applied)
        assert "applied = 0" in src

    def test_dismiss_rejects_applied(self) -> None:
        """已应用的不能忽略。"""
        src = inspect.getsource(IterationSuggestionRepository.dismiss)
        assert "applied = 0" in src

    def test_feature_snapshot(self) -> None:
        """``feature_json`` 是生成建议时的输入特征（可复现）。"""
        src = inspect.getsource(IterationSuggestionRepository.create)
        assert "feature_json" in src

    def test_status_values(self) -> None:
        assert "draft" in SUGGESTION_STATUS
        assert "applied" in SUGGESTION_STATUS


class TestFingerprints:
    def test_row_fingerprint_32_bytes(self) -> None:
        assert len(row_fingerprint({"a": 1})) == 32

    def test_row_fingerprint_key_order_free(self) -> None:
        assert row_fingerprint({"a": 1, "b": 2}) == row_fingerprint({"b": 2, "a": 1})

    def test_row_fingerprint_sensitive(self) -> None:
        assert row_fingerprint({"a": 1}) != row_fingerprint({"a": 2})

    def test_data_fingerprint_32_bytes(self) -> None:
        assert len(data_fingerprint({})) == 32

    def test_data_fingerprint_list_order_matters(self) -> None:
        """列表顺序有意义——``[1,2]`` 与 ``[2,1]`` 是不同数据。"""
        assert data_fingerprint({"x": [1, 2]}) != data_fingerprint({"x": [2, 1]})


class TestEnums:
    def test_data_sources(self) -> None:
        assert DATA_SOURCES == {
            "platform_api", "manual_csv", "rpa_scrape", "webhook", "derived"
        }

    def test_batch_types(self) -> None:
        assert BATCH_TYPES == {"incremental", "full", "correction"}


class TestBoundaries:
    def test_only_insight_tables(self) -> None:
        import re

        src = INS_FILE.read_text(encoding="utf-8")
        tables = {
            t.lower()
            for t in re.findall(r"(?:FROM|JOIN|UPDATE|INTO)\s+(insight_[a-z_]+)", src)
        }
        allowed = {
            "insight_metric_observation",
            "insight_event",
            "insight_report",
            "insight_iteration_suggestion",
            # WL-152 新增
            "insight_data_import",
            "insight_import_row_error",
            "insight_sync_task",
            "insight_workflow_run",
        }
        unknown = tables - allowed
        assert not unknown, f"意外引用 {unknown}"

    def test_uses_db_cas_base(self) -> None:
        src = INS_FILE.read_text(encoding="utf-8")
        assert "from sparkrise.common.db_cas import" in src

    def test_no_float_for_money(self) -> None:
        src = INS_FILE.read_text(encoding="utf-8")
        assert "float(spend" not in src
        assert "float(revenue" not in src
