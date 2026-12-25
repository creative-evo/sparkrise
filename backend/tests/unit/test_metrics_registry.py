"""指标登记表 / registry / 渲染预算测试（`59` §3.6、`37` §13.3、`31` §17）。

这些用例钉住三件事：
1. **登记表是唯一来源**：未登记的指标名、多带/少带 label 都必须写不进去
2. 渲染是 Prometheus 文本格式且 ≤256KiB（超限先裁低优先组，不返回超限响应体）
3. label 集合不含 tenant/user/run/trace 之类无限基数键（`37` §13.3）
"""

from __future__ import annotations

import re

import pytest

from sparkrise.common.observability import metrics

#: 明确不许出现的 label（`37` §13.3 / `59` §3.5 禁止项）
FORBIDDEN_LABELS = {
    "tenant", "tenant_id", "account", "account_id", "user", "user_id",
    "run", "run_id", "command", "command_id", "trace", "trace_id", "span_id",
    "url", "path", "query", "prompt",
}


@pytest.fixture(autouse=True)
def _clean_registry():
    metrics.reset_registry()
    yield
    metrics.reset_registry()


class TestRegistryTable:
    def test_has_the_21_registered_metrics(self) -> None:
        names = [s.name for s in metrics.METRIC_SPECS]
        # 59 §3.6 M-01~M-21 + 用户批准新增的连接池 4 条（M-22~M-25）
        # + 66 §14.1 监控信号 6 条（2026-12-25 用户批准）
        assert len(names) == 31
        for probe in (
            "sr_http_requests_total",
            "sr_metrics_payload_bytes",
            "sr_log_dropped_total",
            "sr_workload_info",
            "sr_workload_sample_timestamp_seconds",
            "sr_workload_probe_status",
            "sr_worker_child_alive",
            "sr_worker_bootstrap_ready",
            "sr_textfile_write_failures_total",
        ):
            assert probe in names, probe
        # 用户批准新增的连接池 4 条（M-22~M-25）
        for probe in (
            "sr_db_pool_size",
            "sr_db_pool_checked_in",
            "sr_db_pool_checked_out",
            "sr_db_pool_overflow",
        ):
            assert probe in names, probe

    def test_all_names_have_sr_prefix(self) -> None:
        assert all(s.name.startswith("sr_") for s in metrics.METRIC_SPECS)

    def test_counters_use_total_suffix(self) -> None:
        """`37` §13.3：累计 counter 用 `_total`。"""
        for spec in metrics.METRIC_SPECS:
            if spec.kind is metrics.MetricType.COUNTER:
                assert spec.name.endswith("_total"), spec.name

    def test_no_unbounded_label_keys(self) -> None:
        """label 白名单里不得出现 tenant/user/run/trace 一类无限基数键。"""
        for spec in metrics.METRIC_SPECS:
            assert not (set(spec.labels) & FORBIDDEN_LABELS), spec.name

    def test_db_pool_metrics_registered_with_fixed_labels(self) -> None:
        """M-22~M-25（用户批准新增）：复用已有 db.pool_stats 快照，label 只有
        environment/workload；overflow 允许为负（未饱和），规格里要写明。"""
        for name in ("sr_db_pool_size", "sr_db_pool_checked_in",
                     "sr_db_pool_checked_out", "sr_db_pool_overflow"):
            spec = metrics.SPEC_BY_NAME[name]
            assert spec.kind is metrics.MetricType.GAUGE, name
            assert spec.labels == ("environment", "workload"), name
        assert "可负" in metrics.SPEC_BY_NAME["sr_db_pool_overflow"].value_range

    def test_spec_fields_all_present(self) -> None:
        """`37` §13.3：六列（name/type/unit/labels/range/敏感）齐全。"""
        for spec in metrics.METRIC_SPECS:
            assert spec.unit and spec.value_range and spec.source
            assert spec.sensitivity in {"A", "B"}


class TestWriteValidation:
    def test_unregistered_name_rejected(self) -> None:
        reg = metrics.Registry()
        with pytest.raises(KeyError):
            reg.set("sr_not_registered_total", 1, {"environment": "dev", "workload": "web"})

    def test_label_set_must_match_exactly(self) -> None:
        reg = metrics.Registry()
        # 多一个 label（哪怕看起来无害）也不行：会造出登记表外的序列
        with pytest.raises(ValueError):
            reg.set("sr_app_ready", 1, {"environment": "dev", "workload": "web", "extra": "x"})
        # 少一个也不行
        with pytest.raises(ValueError):
            reg.set("sr_app_ready", 1, {"environment": "dev"})

    def test_histogram_only_accepts_observe(self) -> None:
        reg = metrics.Registry()
        labels = {"environment": "dev", "workload": "web"}
        with pytest.raises(ValueError):
            reg.set("sr_metrics_render_duration_seconds", 0.1, labels)
        reg.observe("sr_metrics_render_duration_seconds", 0.1, labels)

    def test_gauge_rejects_inc(self) -> None:
        reg = metrics.Registry()
        with pytest.raises(ValueError):
            reg.inc("sr_app_ready", labels={"environment": "dev", "workload": "web"})


class TestRendering:
    def test_renders_prometheus_text_format(self) -> None:
        reg = metrics.Registry()
        base = {"environment": "dev", "workload": "web"}
        reg.set("sr_app_ready", 1, base)
        reg.inc("sr_log_dropped_total", 3, {**base, "level": "all"})
        text = reg.render()

        assert "# TYPE sr_app_ready gauge" in text
        assert 'sr_app_ready{environment="dev",workload="web"} 1' in text
        assert "# TYPE sr_log_dropped_total counter" in text
        assert 'sr_log_dropped_total{environment="dev",workload="web",level="all"} 3' in text

    def test_histogram_renders_buckets_sum_count(self) -> None:
        reg = metrics.Registry()
        base = {"environment": "dev", "workload": "web"}
        reg.observe("sr_metrics_render_duration_seconds", 0.02, base)
        reg.observe("sr_metrics_render_duration_seconds", 0.2, base)
        text = reg.render()
        assert 'sr_metrics_render_duration_seconds_bucket' in text
        assert 'le="+Inf"' in text
        assert "sr_metrics_render_duration_seconds_count{environment=\"dev\",workload=\"web\"} 2" in text
        # 0.02 ≤ 0.025 的第一档应为 1（累计语义）
        assert 'le="0.025"}' in text and re.search(r'le="0\.025"\} 1', text)

    def test_label_value_escaping(self) -> None:
        reg = metrics.Registry()
        reg.set(
            "sr_workload_info",
            1,
            {"environment": "dev", "workload": "web", "owner": 'rt"x',
             "role": "web", "lane": "-", "release": "r1"},
        )
        assert 'owner="rt\\"x"' in reg.render()

    def test_output_is_stable_for_same_state(self) -> None:
        reg = metrics.Registry()
        base = {"environment": "dev", "workload": "web"}
        reg.set("sr_app_ready", 1, base)
        assert reg.render() == reg.render()

    def test_empty_registry_renders_prefixed_nothing(self) -> None:
        assert metrics.Registry().render() == ""


class TestBudget:
    def test_normal_payload_under_256kib(self) -> None:
        reg = metrics.Registry()
        base = {"environment": "dev", "workload": "web"}
        reg.set("sr_app_ready", 1, base)
        text = metrics.render_bounded(reg)
        assert len(text.encode("utf-8")) <= metrics.MAX_PAYLOAD_BYTES

    def test_over_budget_trims_low_priority_groups(self, monkeypatch) -> None:
        """超限时先裁低优先组并计数，返回体必须仍在预算内。"""
        reg = metrics.Registry()
        base = {"environment": "dev", "workload": "web"}
        # 用大量 role 值把 histogram（trim_rank=1）撑爆，而它正是可裁剪组
        for i in range(400):
            reg.observe(
                "sr_http_request_duration_seconds",
                0.01,
                {"environment": "dev", "workload": "web",
                 "role": f"role-{i:04d}", "operation": "GET /api/v1/x"},
            )
        reg.set("sr_app_ready", 1, base)

        assert len(reg.render().encode("utf-8")) > metrics.MAX_PAYLOAD_BYTES
        text = metrics.render_bounded(reg)
        assert len(text.encode("utf-8")) <= metrics.MAX_PAYLOAD_BYTES
        assert "sr_http_request_duration_seconds" not in text
        assert "sr_app_ready" in text  # 健康判定用的不裁
        assert metrics.trimmed_count() > 0

    def test_max_payload_bytes_is_256kib(self) -> None:
        assert metrics.MAX_PAYLOAD_BYTES == 262144
        assert metrics.MAX_RENDER_SECONDS == 1.0


class TestRoleLane:
    def test_eight_workloads_have_role_and_lane(self) -> None:
        from sparkrise.common.config.settings import Workload

        for w in Workload:
            role, lane = metrics.role_and_lane(w.value)
            assert role and lane

    def test_workers_use_frozen_lanes(self) -> None:
        assert metrics.role_and_lane("worker-media") == ("media", "media")
        assert metrics.role_and_lane("worker-batch-provider") == ("provider", "batch")
        assert metrics.role_and_lane("web")[1] == metrics.NO_LANE
