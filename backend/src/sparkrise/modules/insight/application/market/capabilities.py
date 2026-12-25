"""市场能力矩阵与路由（`62` §3.2 / `31` §3 IN-11）。

## 三件事

1. **能力表**：注册键 ``(platform, provider, capability)``，选择键
   ``(platform, capability, purpose)``；每个组合最多一个生效策略（歧义拒绝启用）。
2. **裁剪**：受总开关 → 试点租户/用途白名单 → 角色能力（``data_view_export`` +
   ``plan_manage``）→ ``market_data`` 功能 → 许可/有效期裁剪；**无权限不暴露
   受限平台或数据**。
3. **不外呼**：能力查询只读配置与授权，**不调用供应商**。

## 开关（settings 字段，默认全关）

| 字段 | 作用 |
| --- | --- |
| ``market_data_enabled`` | 总开关（默认 False：能力为空、受理 503 E0011 ``MARKET_DISABLED``） |
| ``market_chanmama_enabled`` | 供应商/适配器装配（默认 False） |
| ``market_chanmama_real_calls_enabled`` | 真实外呼闸（默认 False；**本轮不开放**） |
| ``market_pilot_tenant_ids`` | 试点租户白名单（逗号分隔，空=不限制需总开关）；非白名单租户看不到能力 |
| ``market_pilot_purposes`` | 试点用途白名单（discovery,benchmark,assistant） |
| ``market_pilot_total_credits`` / ``market_pilot_tenant_daily_credits`` / ``market_pilot_query_max_credits`` | 硬预算（十进制字符串/整数，默认 0=硬拒绝） |
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from sparkrise.modules.insight.application.ports.market_data import (
    CAP_GET_CONTENT,
    CAP_GET_RANKING,
    CAP_RESOLVE_CONTENT,
    CAP_SEARCH_CONTENT,
)
from sparkrise.modules.insight.contracts.market.queries import (
    MarketCapabilitiesView,
    MarketCapabilityPlatform,
)

#: 能力矩阵版本
CAPABILITY_VERSION = "market-v1"

#: 所有登记的 platform/provider
REGISTERED_PROVIDERS: dict[tuple[str, str], frozenset[str]] = {
    ("douyin", "chanmama"): frozenset(
        {CAP_SEARCH_CONTENT, CAP_GET_CONTENT, CAP_GET_RANKING, CAP_RESOLVE_CONTENT}
    ),
}

#: 每个能力可用的筛选键 / 排序 / 指标
#: （`publish_time` 已删除：发布时间窗就是请求顶层 `window`，不重复表达）
CAPABILITY_FILTERS: dict[str, tuple[str, ...]] = {
    CAP_SEARCH_CONTENT: ("keyword", "category_id", "window", "follower_count", "digg", "durations"),
    CAP_GET_RANKING: ("category_id", "window"),
    CAP_GET_CONTENT: ("content_id",),
    CAP_RESOLVE_CONTENT: ("url",),
}
#: 筛选键的值域说明（只读登记表；校验与 IN-11 能力投影共用，前端文案与后端同源）
CAPABILITY_FILTER_VALUES: dict[str, object] = {
    "follower_count": "min-max(十进制)",
    "digg": "min-max(十进制)",
    "durations": ("0-15", "15-30", "30-60", "60-"),
}
#: 每种查询类型允许的筛选键（含查询级字段；`benchmark_cohort` 的 `follower_band` 是分组键）
CAPABILITY_FILTERS_BY_KIND: dict[str, tuple[str, ...]] = {
    "content_search": ("keyword", "category_id", "window", "follower_count", "digg", "durations"),
    "content_detail": ("content_id",),
    "benchmark_cohort": ("category_id", "window", "follower_band"),
}
CAPABILITY_SORTS: dict[str, tuple[str, ...]] = {
    CAP_SEARCH_CONTENT: ("digg_count", "comment_count", "share_count"),
    CAP_GET_RANKING: (),
    CAP_GET_CONTENT: (),
    CAP_RESOLVE_CONTENT: (),
}
CAPABILITY_METRICS: dict[str, tuple[str, ...]] = {
    CAP_SEARCH_CONTENT: ("likes", "comments", "favorites", "shares"),
    CAP_GET_RANKING: ("likes", "comments", "shares"),
    CAP_GET_CONTENT: ("likes", "comments", "favorites", "shares"),
    CAP_RESOLVE_CONTENT: (),
}

#: 各用途允许的能力子集（`monitor` 属 W6，不在此）
PURPOSE_CAPABILITIES: dict[str, frozenset[str]] = {
    "discovery": frozenset({CAP_SEARCH_CONTENT, CAP_GET_CONTENT, CAP_GET_RANKING}),
    "benchmark": frozenset({CAP_SEARCH_CONTENT, CAP_GET_RANKING}),
    "assistant": frozenset({CAP_SEARCH_CONTENT, CAP_GET_CONTENT, CAP_GET_RANKING}),
}

#: 选择键 → 唯一供应商（歧义 >1 条直接拒绝启用）
ROUTING_POLICY: dict[tuple[str, str, str], str] = {
    ("douyin", CAP_SEARCH_CONTENT, "discovery"): "chanmama",
    ("douyin", CAP_GET_CONTENT, "discovery"): "chanmama",
    ("douyin", CAP_GET_RANKING, "discovery"): "chanmama",
    ("douyin", CAP_SEARCH_CONTENT, "benchmark"): "chanmama",
    ("douyin", CAP_GET_RANKING, "benchmark"): "chanmama",
    ("douyin", CAP_SEARCH_CONTENT, "assistant"): "chanmama",
    ("douyin", CAP_GET_CONTENT, "assistant"): "chanmama",
    ("douyin", CAP_GET_RANKING, "assistant"): "chanmama",
}

#: 首期限制说明（能力矩阵附带；UI 展示）
PURPOSE_LIMITATIONS: dict[str, list[str]] = {
    "discovery": ["热门样本参考（非行业全量）", "数据为 T+1（截至昨日），非实时"],
    "benchmark": ["热门样本参考（非行业全量）", "仅展示样本参考，不出行业分位"],
    "assistant": ["回答仅引用已取得的市场证据，不自动翻页/重试"],
}


class MarketRoutingError(Exception):
    """路由缺失/歧义/未启用。"""


@dataclass(frozen=True)
class MarketPolicy:
    """从 Settings 抽出的市场开关与预算（不依赖 Settings 类型，方便测试注入）。"""

    data_enabled: bool = False
    chanmama_enabled: bool = False
    real_calls_enabled: bool = False
    pilot_tenant_ids: frozenset[str] = field(default_factory=frozenset)
    pilot_purposes: frozenset[str] = field(default_factory=lambda: frozenset({"discovery", "benchmark", "assistant"}))
    total_credits: str = "0"
    tenant_daily_credits: str = "0"
    query_max_credits: str = "0"
    max_execute_per_query: int = 1
    max_polls: int = 10

    @classmethod
    def from_settings(cls, settings: object) -> "MarketPolicy":
        def _s(name: str, default: str = "") -> str:
            return str(getattr(settings, name, default) or "")

        def _b(name: str, default: bool = False) -> bool:
            value = getattr(settings, name, default)
            return bool(value) if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes")

        purposes = frozenset(p.strip() for p in _s("market_pilot_purposes").split(",") if p.strip())
        return cls(
            data_enabled=_b("market_data_enabled"),
            chanmama_enabled=_b("market_chanmama_enabled"),
            real_calls_enabled=_b("market_chanmama_real_calls_enabled"),
            pilot_tenant_ids=frozenset(p.strip() for p in _s("market_pilot_tenant_ids").split(",") if p.strip()),
            # 空 = 未配置（不放宽成三用途全开）；试点期由配置显式给出
            pilot_purposes=purposes,
            total_credits=_s("market_pilot_total_credits", "0") or "0",
            tenant_daily_credits=_s("market_pilot_tenant_daily_credits", "0") or "0",
            query_max_credits=_s("market_pilot_query_max_credits", "0") or "0",
            max_execute_per_query=int(getattr(settings, "market_max_execute_per_query", 1) or 1),
            max_polls=int(getattr(settings, "market_max_polls", 10) or 10),
        )


def resolve_policy(policy: MarketPolicy, *, tenant_id: str, purpose: str, capabilities: frozenset[str]) -> str | None:
    """返回被裁剪的原因；``None`` 表示该 (tenant,purpose,caps) 可用。"""
    if not policy.data_enabled or not policy.chanmama_enabled:
        return "market_disabled"
    # 试点白名单必须显式配置：空集合=未开通（不放宽成"不限租户/用途"）
    if not policy.pilot_tenant_ids or tenant_id not in policy.pilot_tenant_ids:
        return "tenant_not_pilot"
    if not policy.pilot_purposes or purpose not in policy.pilot_purposes:
        return "purpose_not_pilot"
    if capability_denied(capabilities):
        return "capability_missing"
    return None


def budget_limit(policy: MarketPolicy) -> "Decimal | None":
    """硬预算上限（= min(total, daily, query_max)）；任一未配置(<=0) 返回 None → 硬拒绝。"""
    from decimal import Decimal, InvalidOperation

    try:
        vals = [Decimal(str(getattr(policy, n))) for n in ("total_credits", "tenant_daily_credits", "query_max_credits")]
    except InvalidOperation:
        return None
    if any(v <= 0 for v in vals):
        return None
    return min(vals)


def capability_denied(capabilities: frozenset[str] | set[str]) -> bool:
    """IN-09/IN-11 要求的角色能力：``data_view_export`` + ``plan_manage``。"""
    caps = set(capabilities)
    return not ({"data_view_export", "plan_manage"} <= caps)


def _projected_filters(effective: list[str]) -> set[str]:
    """把生效能力投影成可用筛选键（能力登记表 ∪ 启用查询类型的筛选表）。

    为什么并上 ``CAPABILITY_FILTERS_BY_KIND``：``follower_band`` 这类查询级字段
    不挂在某个供应商能力上，而挂在 ``benchmark_cohort`` 这个 kind 上；只按能力
    聚合会让前端永远收不到它。
    """
    filters: set[str] = set()
    caps = set(effective)
    for cap in effective:
        filters.update(CAPABILITY_FILTERS.get(cap, ()))
    kinds: list[str] = []
    if CAP_SEARCH_CONTENT in caps or CAP_GET_RANKING in caps:
        kinds.append("content_search")
    if CAP_GET_CONTENT in caps:
        kinds.append("content_detail")
    if CAP_GET_RANKING in caps:
        kinds.append("benchmark_cohort")
    for kind in kinds:
        filters.update(CAPABILITY_FILTERS_BY_KIND.get(kind, ()))
    return filters


class MarketCapabilitiesService:
    """构造 ``MarketCapabilitiesView``（纯函数，不访问 DB/网络）。"""

    def __init__(self, policy: MarketPolicy) -> None:
        self._policy = policy

    def view(self, *, tenant_id: str, purpose: str, capabilities: frozenset[str]) -> MarketCapabilitiesView:
        reason = resolve_policy(self._policy, tenant_id=tenant_id, purpose=purpose, capabilities=capabilities)
        if reason is not None:
            return MarketCapabilitiesView(purpose=purpose, version=CAPABILITY_VERSION, as_of=datetime.now(UTC), platforms=[])
        allowed_caps = PURPOSE_CAPABILITIES.get(purpose, frozenset())
        platforms: list[MarketCapabilityPlatform] = []
        for (platform, _provider), provider_caps in REGISTERED_PROVIDERS.items():
            effective = sorted(provider_caps & allowed_caps)
            if not effective:
                continue
            filters = _projected_filters(effective)
            sorts: set[str] = set()
            metrics: set[str] = set()
            for cap in effective:
                sorts.update(CAPABILITY_SORTS.get(cap, ()))
                metrics.update(CAPABILITY_METRICS.get(cap, ()))
            platforms.append(
                MarketCapabilityPlatform(
                    platform=platform,
                    content_types=["video"],
                    capabilities=effective,
                    filters=sorted(filters),
                    sorts=sorted(sorts),
                    metrics=sorted(metrics),
                    requires_confirmation=True,
                    limitations=list(PURPOSE_LIMITATIONS.get(purpose, [])),
                )
            )
        return MarketCapabilitiesView(
            purpose=purpose,
            version=CAPABILITY_VERSION,
            as_of=datetime.now(UTC),
            platforms=platforms,
        )


def route_provider(*, platform: str, capability: str, purpose: str) -> str:
    """按 ``(platform, capability, purpose)`` 选唯一供应商；缺失/歧义拒绝。"""
    key = (platform, capability, purpose)
    matches = [provider for (p, c, pr), provider in ROUTING_POLICY.items() if (p, c, pr) == key]
    # 同一键可能登记多个供应商 → 歧义拒绝（当前每键唯一）
    if len(matches) > 1:
        raise MarketRoutingError(f"路由歧义：{key}")
    if not matches:
        raise MarketRoutingError(f"无可用路由：{key}")
    provider = matches[0]
    if capability not in REGISTERED_PROVIDERS.get((platform, provider), frozenset()):
        raise MarketRoutingError(f"供应商 {provider} 不支持能力 {capability}")
    return provider


__all__ = [
    "CAPABILITY_FILTERS",
    "CAPABILITY_FILTERS_BY_KIND",
    "CAPABILITY_FILTER_VALUES",
    "CAPABILITY_METRICS",
    "CAPABILITY_SORTS",
    "CAPABILITY_VERSION",
    "MarketCapabilitiesService",
    "MarketPolicy",
    "MarketRoutingError",
    "PURPOSE_CAPABILITIES",
    "PURPOSE_LIMITATIONS",
    "REGISTERED_PROVIDERS",
    "ROUTING_POLICY",
    "budget_limit",
    "capability_denied",
    "resolve_policy",
    "route_provider",
]
