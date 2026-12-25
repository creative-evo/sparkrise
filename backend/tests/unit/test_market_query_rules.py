"""市场查询参数规则（T-MKT02 扩展：有界 filters / sort / follower_band）。

覆盖：
- Pydantic 模型层：未知筛选键、非法区间/时长枚举 一律 ValidationError（FastAPI 422）；
  榜单请求不接受 filters；`publish_time` 不是合法筛选键；
- `normalize_filters`：键序无关、空 → {}、非 search_content 传筛选被拒、
  min>max / 超 9 位 / 非法时长 → VALIDATION_FAILED；
- `validate_sort`：无关键词走 get_ranking 时排序一律拒（MARKET_CAPABILITY_UNSUPPORTED）；
- `validate_follower_band`：仅 benchmark_cohort 接受且在白名单内；
- `effective_capability` 分支；
- 能力登记表与 IN-11 投影（含 durations/follower_band、不含 publish_time）。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from sparkrise.modules.insight.application.market import capabilities as caps
from sparkrise.modules.insight.application.market import query_rules as rules
from sparkrise.modules.insight.application.ports.market_data import (
    CAP_GET_CONTENT,
    CAP_GET_RANKING,
    CAP_SEARCH_CONTENT,
)
from sparkrise.modules.insight.contracts.market.queries import (
    MarketBenchmarkCohortRequest,
    MarketContentSearchFilters,
    MarketQueryRequest,
)


def _req(**kw) -> MarketQueryRequest:
    base = dict(
        platform="douyin",
        purpose="discovery",
        kind="content_search",
        keyword="护肤",
        quote={"cost_points": 0},
        confirmed=True,
    )
    base.update(kw)
    return MarketQueryRequest(**base)


class TestBoundedFiltersModel:
    @pytest.mark.parametrize(
        "filters",
        [
            {"unknown_key": "1"},
            {"publish_time": "2026-12-01"},
            {"follower_count": "abc"},
            {"follower_count": "1234567890-1"},  # 10 位超上限
            {"follower_count": "1-2-3"},
            {"digg": "abc"},
            {"digg": "1-1234567890"},
            {"durations": "99"},
            {"durations": "0-15,15-30"},
        ],
    )
    def test_invalid_filters_rejected_by_model(self, filters: dict) -> None:
        with pytest.raises(ValidationError):
            _req(filters=filters)

    def test_valid_filters_parse(self) -> None:
        req = _req(filters={"follower_count": "1000-50000", "digg": "0-999999999", "durations": "15-30"})
        assert isinstance(req.filters, MarketContentSearchFilters)
        assert req.filters.follower_count == "1000-50000"
        assert req.filters.digg == "0-999999999"
        assert req.filters.durations == "15-30"

    def test_min_max_order_is_checked_at_normalize_layer(self) -> None:
        # min>max 形态合法：模型层放行、由 normalize_filters 判 VALIDATION_FAILED
        req = _req(filters={"follower_count": "500-100"})
        assert req.filters.follower_count == "500-100"

    def test_default_filters_are_empty_model(self) -> None:
        req = _req()
        assert isinstance(req.filters, MarketContentSearchFilters)
        assert rules.normalize_filters(CAP_SEARCH_CONTENT, "content_search", req.filters) == {}

    def test_cohort_request_does_not_accept_filters(self) -> None:
        assert "filters" not in MarketBenchmarkCohortRequest.model_fields
        with pytest.raises(ValidationError):
            MarketBenchmarkCohortRequest(filters={"digg": "0-100"})  # type: ignore[call-arg]

    def test_model_forbids_extra(self) -> None:
        assert MarketContentSearchFilters.model_config.get("extra") == "forbid"


class TestNormalizeFilters:
    def test_key_order_independent_and_sorted(self) -> None:
        a = rules.normalize_filters(
            CAP_SEARCH_CONTENT,
            "content_search",
            {"durations": "30-60", "digg": "0-100", "follower_count": "1000-5000"},
        )
        b = rules.normalize_filters(
            CAP_SEARCH_CONTENT,
            "content_search",
            MarketContentSearchFilters(follower_count="1000-5000", digg="0-100", durations="30-60"),
        )
        assert a == b == {"digg": "0-100", "durations": "30-60", "follower_count": "1000-5000"}
        assert list(a) == ["digg", "durations", "follower_count"]

    @pytest.mark.parametrize("raw", [{}, None, {"digg": ""}, {"follower_count": None, "durations": "  "}])
    def test_empty_filters_become_empty_dict(self, raw) -> None:
        assert rules.normalize_filters(CAP_SEARCH_CONTENT, "content_search", raw) == {}

    @pytest.mark.parametrize(
        "capability,kind",
        [
            (CAP_GET_RANKING, "content_search"),
            (CAP_GET_RANKING, "benchmark_cohort"),
            (CAP_GET_CONTENT, "content_detail"),
        ],
    )
    def test_filters_rejected_when_capability_is_not_search(self, capability: str, kind: str) -> None:
        with pytest.raises(rules.MarketQueryRuleError) as exc:
            rules.normalize_filters(capability, kind, {"digg": "0-100"})
        assert exc.value.reason == rules.REASON_CAPABILITY_UNSUPPORTED

    @pytest.mark.parametrize(
        "filters",
        [
            {"follower_count": "500-100"},
            {"digg": "500-100"},
            {"follower_count": "abc"},
            {"follower_count": "1234567890-1"},
            {"durations": "99"},
            {"follower_count": 123},  # type: ignore[dict-item]
        ],
    )
    def test_value_errors_are_validation_failed(self, filters: dict) -> None:
        with pytest.raises(rules.MarketQueryRuleError) as exc:
            rules.normalize_filters(CAP_SEARCH_CONTENT, "content_search", filters)
        assert exc.value.reason == rules.REASON_VALIDATION_FAILED

    def test_unknown_key_in_dict_rejected(self) -> None:
        with pytest.raises(rules.MarketQueryRuleError) as exc:
            rules.normalize_filters(CAP_SEARCH_CONTENT, "content_search", {"magic": "1"})
        assert exc.value.reason == rules.REASON_CAPABILITY_UNSUPPORTED

    def test_min_equals_max_and_leading_zero_normalized(self) -> None:
        out = rules.normalize_filters(
            CAP_SEARCH_CONTENT, "content_search", {"follower_count": "0100-0100", "digg": "0-0"}
        )
        assert out == {"digg": "0-0", "follower_count": "100-100"}


class TestValidateSort:
    def test_sort_allowed_only_with_search_content(self) -> None:
        assert rules.validate_sort(CAP_SEARCH_CONTENT, "digg_count") == "digg_count"
        assert rules.validate_sort(CAP_SEARCH_CONTENT, None) is None
        assert rules.validate_sort(CAP_SEARCH_CONTENT, "  ") is None

    def test_ranking_rejects_any_sort(self) -> None:
        for sort in ("digg_count", "comment_count", "share_count"):
            with pytest.raises(rules.MarketQueryRuleError) as exc:
                rules.validate_sort(CAP_GET_RANKING, sort)
            assert exc.value.reason == rules.REASON_CAPABILITY_UNSUPPORTED

    def test_unknown_sort_value_is_validation_failed(self) -> None:
        with pytest.raises(rules.MarketQueryRuleError) as exc:
            rules.validate_sort(CAP_SEARCH_CONTENT, "views")
        assert exc.value.reason == rules.REASON_VALIDATION_FAILED


class TestValidateFollowerBand:
    @pytest.mark.parametrize("band", ["lt1k", "1k-5k", "5k-1w", "1w-5w", "5w-10w", "gt10w"])
    def test_benchmark_cohort_accepts_whitelist(self, band: str) -> None:
        assert rules.validate_follower_band("benchmark_cohort", band) == band

    def test_empty_band_is_none(self) -> None:
        assert rules.validate_follower_band("benchmark_cohort", None) is None
        assert rules.validate_follower_band("benchmark_cohort", "") is None

    @pytest.mark.parametrize("kind", ["content_search", "content_detail"])
    def test_other_kinds_reject_band(self, kind: str) -> None:
        with pytest.raises(rules.MarketQueryRuleError) as exc:
            rules.validate_follower_band(kind, "1w-5w")
        assert exc.value.reason == rules.REASON_VALIDATION_FAILED

    def test_unknown_band_rejected(self) -> None:
        with pytest.raises(rules.MarketQueryRuleError) as exc:
            rules.validate_follower_band("benchmark_cohort", "1w-999w")
        assert exc.value.reason == rules.REASON_VALIDATION_FAILED

    def test_frontend_mirror_codes(self) -> None:
        assert rules.FOLLOWER_BANDS == ("lt1k", "1k-5k", "5k-1w", "1w-5w", "5w-10w", "gt10w")
        assert rules.DURATION_BANDS == ("0-15", "15-30", "30-60", "60-")


class TestEffectiveCapability:
    def test_content_search_with_keyword_uses_search(self) -> None:
        assert rules.effective_capability("content_search", "咖啡", None) == CAP_SEARCH_CONTENT
        assert rules.effective_capability("content_search", "咖啡", "cat-1") == CAP_SEARCH_CONTENT

    def test_content_search_without_keyword_falls_back_to_ranking(self) -> None:
        assert rules.effective_capability("content_search", None, "cat-1") == CAP_GET_RANKING
        assert rules.effective_capability("content_search", "  ", "cat-1") == CAP_GET_RANKING

    def test_content_search_needs_keyword_or_category(self) -> None:
        with pytest.raises(rules.MarketQueryRuleError) as exc:
            rules.effective_capability("content_search", None, None)
        assert exc.value.reason == rules.REASON_VALIDATION_FAILED

    def test_other_kinds(self) -> None:
        assert rules.effective_capability("content_detail", None, None) == CAP_GET_CONTENT
        assert rules.effective_capability("benchmark_cohort", None, "cat-1") == CAP_GET_RANKING
        with pytest.raises(rules.MarketQueryRuleError) as exc:
            rules.effective_capability("unknown_kind", None, None)
        assert exc.value.reason == rules.REASON_VALIDATION_FAILED

    def test_error_default_reason(self) -> None:
        assert rules.MarketQueryRuleError("x").reason == "MARKET_CAPABILITY_UNSUPPORTED"
        assert issubclass(rules.MarketQueryRuleError, ValueError)


class TestCapabilityRegistries:
    def test_search_filters_drop_publish_time_and_add_durations(self) -> None:
        filters = caps.CAPABILITY_FILTERS[CAP_SEARCH_CONTENT]
        assert filters == ("keyword", "category_id", "window", "follower_count", "digg", "durations")
        assert "publish_time" not in filters

    def test_filter_tables(self) -> None:
        assert caps.CAPABILITY_FILTER_VALUES["follower_count"] == "min-max(十进制)"
        assert caps.CAPABILITY_FILTER_VALUES["digg"] == "min-max(十进制)"
        assert caps.CAPABILITY_FILTER_VALUES["durations"] == ("0-15", "15-30", "30-60", "60-")
        assert caps.CAPABILITY_FILTERS_BY_KIND == {
            "content_search": ("keyword", "category_id", "window", "follower_count", "digg", "durations"),
            "content_detail": ("content_id",),
            "benchmark_cohort": ("category_id", "window", "follower_band"),
        }
        assert caps.CAPABILITY_SORTS[CAP_SEARCH_CONTENT] == ("digg_count", "comment_count", "share_count")

    def test_in11_projection_declares_new_filters(self) -> None:
        policy = caps.MarketPolicy(
            data_enabled=True,
            chanmama_enabled=True,
            pilot_tenant_ids=frozenset({"t-pilot"}),
            pilot_purposes=frozenset({"discovery", "benchmark", "assistant"}),
            total_credits="500",
            tenant_daily_credits="100",
            query_max_credits="30",
        )
        view = caps.MarketCapabilitiesService(policy).view(
            tenant_id="t-pilot",
            purpose="benchmark",
            capabilities=frozenset({"data_view_export", "plan_manage"}),
        )
        platform = view.platforms[0]
        for key in ("keyword", "category_id", "window", "follower_count", "digg", "durations", "follower_band"):
            assert key in platform.filters
        assert "publish_time" not in platform.filters
        assert "content_id" not in platform.filters  # benchmark 用途无 get_content
