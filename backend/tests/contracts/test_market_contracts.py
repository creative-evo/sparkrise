"""W3/W4（C6）市场查询 / 行业对标的最小公开契约证据。

各卡单测验「实现写对了」；本文件只钉 **wire 上不能漂的字段集/枚举/路由库存**
与「前后端同一组编码」，不重复业务分支（分支在 `test_market_cursor.py` /
`test_benchmark*.py` 覆盖）。

| 契约（31 / 26） | 断言 |
| --- | --- |
| `31:150` IN-09 `filters` 有界 schema | `extra="forbid"`，未知键 / `publish_time` → ValidationError |
| `31:152` IN-09 202 回执 | 键集固定，无 `run_id` / `events_url` |
| `31:266` IN-10 查询视图 | 15 键固定，`coverage` 为 dict，`extra="forbid"` |
| `31:150/152` 不增方法/族 | market-* 3 条、`/report-requests` 1 条 POST 202、`/reports/{id}` 1 条 GET |
| `31:148` IN-05 两套字段互斥 | `industry_benchmark` 必填集 vs 旧类型必填集，混传均 ValidationError（FastAPI 422） |
| `31:266` ReportView | 含可选 `cohort_ref/evidence_refs/sample_summary` |
| `26:2832/2847` 枚举 | `REPORT_TYPES` 含 `industry_benchmark`；`EVIDENCE_STATUS` 恰 4 值 |
| `03:229` reason | `ReasonCode.REPORT_EVIDENCE_MISSING` 已登记（R3） |
| R5 观察时长 | `observation_age` 缺省 `all`，白名单 = `all` + 5 个年龄档 |
| C0 前后端对齐 | `types.ts` / `marketRules.ts` 的筛选键、报告类型、分档编码与后端一致 |
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import get_args

import pytest
from pydantic import ValidationError

from sparkrise.common.contracts.errors import ReasonCode
from sparkrise.modules.insight.api.routes import market, reports
from sparkrise.modules.insight.application.market import query_rules
from sparkrise.modules.insight.contracts.market.queries import (
    DurationBand,
    MarketContentSearchFilters,
    MarketQueryAccepted,
    MarketQueryRequest,
    MarketQueryView,
    WarningCode,
)
from sparkrise.modules.insight.domain.rules import benchmark as benchmark_rules
from sparkrise.modules.insight.infrastructure.persistence.repositories import (
    EVIDENCE_STATUS,
    REPORT_TYPES,
)

pytestmark = pytest.mark.contracts

REPO = Path(__file__).resolve().parents[3]
TYPES_TS = REPO / "frontend" / "src" / "shared" / "api" / "types.ts"
RULES_TS = REPO / "frontend" / "src" / "features" / "market" / "marketRules.ts"

MARKET_ROUTE_PATHS = {
    "/api/v1/insight/market-capabilities",
    "/api/v1/insight/market-queries",
    "/api/v1/insight/market-queries/{query_id}",
}
BENCHMARK_REQUIRED = ("target_ids", "window_start", "window_end", "caliber_version", "quote", "cohort_ref")
OLD_REQUIRED = ("target_id", "date_from", "date_to")


def _query_body(**kw: object) -> MarketQueryRequest:
    base: dict[str, object] = {
        "platform": "douyin",
        "purpose": "discovery",
        "kind": "content_search",
        "keyword": "护肤",
        "quote": {"cost_points": 0},
        "confirmed": True,
    }
    base.update(kw)
    return MarketQueryRequest(**base)


def _benchmark_body(**kw: object) -> dict[str, object]:
    base: dict[str, object] = {
        "report_type": "industry_benchmark",
        "target_ids": ["own_1"],
        "window_start": "2026-12-01",
        "window_end": "2026-12-07",
        "caliber_version": "chanmama-video-interaction-v1",
        "quote": {"quote_id": "insight.industry_benchmark", "cost_points": 0},
        "cohort_ref": "mkt_0123456789abcdef01234567",
    }
    base.update(kw)
    return base


def _old_body(**kw: object) -> dict[str, object]:
    base: dict[str, object] = {
        "report_type": "content_performance",
        "target_id": "own_1",
        "date_from": "2026-12-01",
        "date_to": "2026-12-07",
    }
    base.update(kw)
    return base


def _interface_body(source: str, name: str) -> str:
    match = re.search(rf"export interface {name} \{{(.*?)\n\}}", source, re.S)
    assert match, f"types.ts 缺 interface {name}"
    return match.group(1)


def _ts_fields(body: str) -> set[str]:
    return set(re.findall(r"^\s{2}([a-z_][a-z0-9_]*)\??:", body, re.M))


def _ts_str_array(source: str, name: str) -> list[str]:
    match = re.search(rf"export const {name}[^=]*= \[(.*?)\]", source)
    assert match, f"marketRules.ts 缺 {name}"
    return re.findall(r"'([^']+)'", match.group(1))


class TestMarketQueryContracts:
    def test_filters_is_bounded_model_extra_forbid(self) -> None:
        assert MarketContentSearchFilters.model_config.get("extra") == "forbid"
        assert set(MarketContentSearchFilters.model_fields) == {"follower_count", "digg", "durations"}
        # 未知键 / publish_time（等于 window 的别名，刻意不放行）→ ValidationError（FastAPI 422 E0001）
        for filters in ({"unknown_key": "1"}, {"publish_time": "2026-12-01"}):
            with pytest.raises(ValidationError):
                _query_body(filters=filters)
        assert isinstance(_query_body().filters, MarketContentSearchFilters)

    def test_accepted_key_set_has_no_run_or_sse(self) -> None:
        assert set(MarketQueryAccepted.model_fields) == {
            "owner_service",
            "query_id",
            "status",
            "status_url",
            "estimated_cost",
            "expires_at",
        }
        assert "run_id" not in MarketQueryAccepted.model_fields
        assert "events_url" not in MarketQueryAccepted.model_fields

    def test_view_key_set_fixed_and_coverage_is_dict(self) -> None:
        fields = MarketQueryView.model_fields
        assert set(fields) == {
            "query_id",
            "platform",
            "provider",
            "capability",
            "status",
            "items",
            "next_cursor",
            "as_of",
            "coverage",
            "warnings",
            "session",
            "cost",
            "evidence_refs",
            "expires_at",
            "revision",
        }
        assert MarketQueryView.model_config.get("extra") == "forbid"
        assert "dict" in str(fields["coverage"].annotation)
        assert fields["next_cursor"].default is None

    def test_route_inventory_unchanged(self) -> None:
        market_routes = {(tuple(sorted(r.methods)), r.path) for r in market.router.routes}
        assert {path for _, path in market_routes} == MARKET_ROUTE_PATHS
        assert len(market.router.routes) == 3
        assert market_routes == {
            (("GET",), "/api/v1/insight/market-capabilities"),
            (("POST",), "/api/v1/insight/market-queries"),
            (("GET",), "/api/v1/insight/market-queries/{query_id}"),
        }
        report_req = [r for r in reports.router.routes if r.path == "/api/v1/insight/report-requests"]
        assert len(report_req) == 1
        assert tuple(report_req[0].methods) == ("POST",) and report_req[0].status_code == 202
        report_get = [r for r in reports.router.routes if r.path == "/api/v1/insight/reports/{report_id}"]
        assert len(report_get) == 1
        assert tuple(report_get[0].methods) == ("GET",)
        assert report_get[0].status_code in (None, 200)


class TestReportContracts:
    def test_report_enums_and_reason_code(self) -> None:
        assert REPORT_TYPES == {
            "content_performance",
            "account_diagnosis",
            "competitor_analysis",
            "trend_forecast",
            "attribution",
            "custom",
            "industry_benchmark",
        }
        assert EVIDENCE_STATUS == {"sufficient", "insufficient", "invalid", "partial"}
        assert ReasonCode.REPORT_EVIDENCE_MISSING.value == "REPORT_EVIDENCE_MISSING"
        assert "MARKET_SAMPLE_BIAS" in get_args(WarningCode)

    def test_benchmark_required_set_and_mixing_rejected(self) -> None:
        assert reports.ReportRequest(**_benchmark_body()).report_type == "industry_benchmark"
        for drop in BENCHMARK_REQUIRED:
            raw = _benchmark_body()
            raw.pop(drop)
            with pytest.raises(ValidationError):
                reports.ReportRequest(**raw)
        with pytest.raises(ValidationError):
            reports.ReportRequest(**_benchmark_body(target_id="own_1"))
        with pytest.raises(ValidationError):
            reports.ReportRequest(**_benchmark_body(date_from="2026-12-01"))

    def test_old_required_set_and_benchmark_fields_rejected(self) -> None:
        assert reports.ReportRequest(**_old_body()).target_id == "own_1"
        for drop in OLD_REQUIRED:
            raw = _old_body()
            raw.pop(drop)
            with pytest.raises(ValidationError):
                reports.ReportRequest(**raw)
        for extra in ({"cohort_ref": "mkt_x"}, {"target_ids": ["own_1"]}, {"observation_age": "le3d"}):
            with pytest.raises(ValidationError):
                reports.ReportRequest(**_old_body(**extra))

    def test_report_view_has_optional_benchmark_keys(self) -> None:
        fields = reports.ReportView.model_fields
        assert {"cohort_ref", "evidence_refs", "sample_summary"} <= set(fields)
        assert fields["cohort_ref"].default is None
        assert fields["evidence_refs"].default_factory() == []
        assert fields["sample_summary"].default is None
        assert reports.ReportView.model_config.get("extra") == "forbid"

    def test_observation_age_whitelist_and_defaults_r5(self) -> None:
        assert reports.OBSERVATION_AGES == {"all", *benchmark_rules.AGE_BANDS}
        body = reports.ReportRequest(**_benchmark_body())
        assert body.observation_age == "all" and body.timezone == "Asia/Shanghai"
        for age in sorted(reports.OBSERVATION_AGES):
            assert reports.ReportRequest(**_benchmark_body(observation_age=age)).observation_age == age
        for bad in ({"observation_age": "le2d"}, {"timezone": "America/New_York"}):
            with pytest.raises(ValidationError):
                reports.ReportRequest(**_benchmark_body(**bad))


class TestFrontendBackendAlignment:
    def test_filters_and_report_types_align(self) -> None:
        types_src = TYPES_TS.read_text(encoding="utf-8")
        assert _ts_fields(_interface_body(types_src, "MarketContentSearchFilters")) == set(
            MarketContentSearchFilters.model_fields
        )
        assert "INDUSTRY_BENCHMARK: 'industry_benchmark'" in types_src
        req = _interface_body(types_src, "InsightReportRequest")
        for key in ("target_ids", "window_start", "window_end", "quote", "cohort_ref", "timezone", "observation_age"):
            assert re.search(rf"^\s{{2}}{key}\??:", req, re.M), key
        view = _interface_body(types_src, "InsightReportView")
        for key in ("cohort_ref", "evidence_refs", "sample_summary"):
            assert re.search(rf"^\s{{2}}{key}\??:", view, re.M), key
        summary = _interface_body(types_src, "BenchmarkSampleSummary")
        assert {"n_works", "n_authors", "window", "source_label", "sample_bias", "algorithm_version", "limitations"} <= _ts_fields(summary)
        assert "SAMPLE_BIAS: 'MARKET_SAMPLE_BIAS'" in types_src

    def test_band_codes_are_single_source_of_truth(self) -> None:
        rules_src = RULES_TS.read_text(encoding="utf-8")
        assert tuple(_ts_str_array(rules_src, "FOLLOWER_BANDS")) == query_rules.FOLLOWER_BANDS
        assert query_rules.FOLLOWER_BANDS == benchmark_rules.FOLLOWER_BANDS
        assert tuple(_ts_str_array(rules_src, "DURATION_BANDS")) == tuple(query_rules.DURATION_BANDS)
        assert set(get_args(DurationBand)) == set(query_rules.DURATION_BANDS)
        assert tuple(benchmark_rules.AGE_BANDS) == ("le3d", "4-7d", "8-14d", "15-30d", "gt30d")
        assert set(benchmark_rules.AGE_BANDS) == reports.OBSERVATION_AGES - {"all"}
