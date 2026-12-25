"""市场能力矩阵与路由（T-MKT01/02，CHG-013 IN-11）。

覆盖：
- 全关（默认）→ 无平台；
- 仅抖音 / 部分能力 / 双平台模拟 → 能力裁剪；
- 角色能力缺失（缺 data_view_export 或 plan_manage）→ 空；
- 非试点租户 / 非试点用途 → 空；
- 路由缺失/歧义拒绝启用；
- 不返回密钥/供应商内部 ID。
"""

from __future__ import annotations

import pytest

from sparkrise.modules.insight.application.market import capabilities as caps
from sparkrise.modules.insight.application.ports.market_data import (
    CAP_GET_CONTENT,
    CAP_GET_RANKING,
    CAP_SEARCH_CONTENT,
)
from sparkrise.modules.insight.contracts.market.queries import (
    MarketCapabilitiesView,
    MarketCapabilityPlatform,
)

FULL_CAPS = frozenset({"data_view_export", "plan_manage", "content_edit"})


def _on_policy(**kw) -> caps.MarketPolicy:
    base = dict(
        data_enabled=True,
        chanmama_enabled=True,
        real_calls_enabled=False,
        pilot_tenant_ids=frozenset({"t-pilot"}),
        pilot_purposes=frozenset({"discovery", "benchmark", "assistant"}),
        total_credits="500",
        tenant_daily_credits="100",
        query_max_credits="30",
    )
    base.update(kw)
    return caps.MarketPolicy(**base)


def _view(policy: caps.MarketPolicy, *, tenant="t-pilot", purpose="discovery", capabilities=FULL_CAPS):
    svc = caps.MarketCapabilitiesService(policy)
    return svc.view(tenant_id=tenant, purpose=purpose, capabilities=capabilities)


class TestCapabilityMatrix:
    def test_all_off_returns_no_platforms(self) -> None:
        v = _view(caps.MarketPolicy())
        assert isinstance(v, MarketCapabilitiesView)
        assert v.platforms == []

    def test_provider_disabled_hides_all(self) -> None:
        v = _view(_on_policy(chanmama_enabled=False))
        assert v.platforms == []

    def test_only_douyin_when_enabled(self) -> None:
        v = _view(_on_policy())
        assert [p.platform for p in v.platforms] == ["douyin"]
        p = v.platforms[0]
        assert set(p.capabilities) == {CAP_SEARCH_CONTENT, CAP_GET_CONTENT, CAP_GET_RANKING}
        assert "video" in p.content_types
        assert p.requires_confirmation is True
        assert "keyword" in p.filters and "digg_count" in p.sorts
        assert "likes" in p.metrics

    def test_benchmark_purpose_has_no_detail_capability(self) -> None:
        v = _view(_on_policy(), purpose="benchmark")
        assert len(v.platforms) == 1
        caps_list = v.platforms[0].capabilities
        assert CAP_GET_CONTENT not in caps_list
        assert CAP_SEARCH_CONTENT in caps_list and CAP_GET_RANKING in caps_list

    def test_assistant_purpose(self) -> None:
        v = _view(_on_policy(), purpose="assistant")
        assert len(v.platforms) == 1

    def test_tenant_not_in_pilot_gets_empty(self) -> None:
        v = _view(_on_policy(), tenant="t-other")
        assert v.platforms == []

    def test_purpose_not_in_pilot_gets_empty(self) -> None:
        v = _view(_on_policy(pilot_purposes=frozenset({"discovery"})), purpose="benchmark")
        assert v.platforms == []

    def test_viewer_without_plan_manage_gets_empty(self) -> None:
        v = _view(_on_policy(), capabilities=frozenset({"data_view_export"}))
        assert v.platforms == []

    def test_missing_data_view_export_gets_empty(self) -> None:
        v = _view(_on_policy(), capabilities=frozenset({"plan_manage"}))
        assert v.platforms == []

    def test_view_has_no_secret_or_internal_id_fields(self) -> None:
        v = _view(_on_policy())
        payload = v.model_dump()
        text = str(payload).lower()
        for forbidden in ("api_key", "secret", "session_id", "provider_internal"):
            assert forbidden not in text

    def test_limitations_flag_sample_bias(self) -> None:
        v = _view(_on_policy())
        assert any("样本" in item for item in v.platforms[0].limitations)

    def test_model_fields_forbid_extra(self) -> None:
        assert MarketCapabilityPlatform.model_config.get("extra") == "forbid"


class TestRoutingPolicy:
    def test_route_resolves_unique_provider(self) -> None:
        assert caps.route_provider(platform="douyin", capability=CAP_SEARCH_CONTENT, purpose="discovery") == "chanmama"

    def test_unknown_capability_raises(self) -> None:
        with pytest.raises(caps.MarketRoutingError):
            caps.route_provider(platform="douyin", capability="get_transcript", purpose="discovery")

    def test_unknown_purpose_raises(self) -> None:
        with pytest.raises(caps.MarketRoutingError):
            caps.route_provider(platform="douyin", capability=CAP_SEARCH_CONTENT, purpose="monitor")

    def test_unknown_platform_raises(self) -> None:
        with pytest.raises(caps.MarketRoutingError):
            caps.route_provider(platform="xiaohongshu", capability=CAP_SEARCH_CONTENT, purpose="discovery")


class TestPolicyFromSettings:
    class _S:
        market_data_enabled = True
        market_chanmama_enabled = True
        market_chanmama_real_calls_enabled = False
        market_pilot_tenant_ids = "t-a,t-b"
        market_pilot_purposes = "discovery,assistant"
        market_pilot_total_credits = "500"
        market_pilot_tenant_daily_credits = "100"
        market_pilot_query_max_credits = "30"
        market_max_execute_per_query = 1
        market_max_polls = 10

    def test_reads_switches_and_limits(self) -> None:
        p = caps.MarketPolicy.from_settings(self._S())
        assert p.data_enabled and p.chanmama_enabled and not p.real_calls_enabled
        assert p.pilot_tenant_ids == frozenset({"t-a", "t-b"})
        assert p.pilot_purposes == frozenset({"discovery", "assistant"})
        assert p.query_max_credits == "30"

    def test_default_off(self) -> None:
        p = caps.MarketPolicy.from_settings(object())
        assert p.data_enabled is False and p.chanmama_enabled is False and p.real_calls_enabled is False
