"""市场查询参数规则（**纯函数**，无 IO、无 DB import）。

把 `filters` / `sort` / `follower_band` 从「自由字典」收成「按能力注册的有界规则」，
由 `application/market/router.py`（C3）在受理前调用：

- 未知筛选键 / 值域非法 → 422 `E0001`（`reason` ∈ `MARKET_CAPABILITY_UNSUPPORTED` /
  `VALIDATION_FAILED`，不新增 reason）；
- `normalize_filters` 返回**按 key 排序**的 dict，保证「同条件不同键序」幂等 hash 一致；
- 无关键词走热门榜单（`get_ranking`）时不接受 `filters` 与 `sort`：榜单参数不会被静默吞掉。

为什么不把这些放进 `contracts/market/queries.py`：Pydantic 只能表达字段形态，
「哪个能力支持哪些键/排序」「min<=max」这类跨字段/跨能力约束在这里统一，纯函数可单测。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from sparkrise.modules.insight.application.market.capabilities import CAPABILITY_SORTS
from sparkrise.modules.insight.application.ports.market_data import (
    CAP_GET_CONTENT,
    CAP_GET_RANKING,
    CAP_SEARCH_CONTENT,
)
from sparkrise.modules.insight.contracts.market.queries import MarketContentSearchFilters

#: 与 `common/contracts/errors.py: ReasonCode` 取值逐字一致（不新增 reason）
REASON_CAPABILITY_UNSUPPORTED = "MARKET_CAPABILITY_UNSUPPORTED"
REASON_VALIDATION_FAILED = "VALIDATION_FAILED"

#: 视频时长分档（与 `queries.DurationBand` / 前端 `DURATION_BANDS` 同源）
DURATION_BANDS: tuple[str, ...] = ("0-15", "15-30", "30-60", "60-")

#: 粉丝档编码（唯一事实源之一：前端 `FOLLOWER_BANDS`、C1 `domain/rules/benchmark.py` 镜像）
FOLLOWER_BANDS: tuple[str, ...] = ("lt1k", "1k-5k", "5k-1w", "1w-5w", "5w-10w", "gt10w")

_FILTER_KEYS: tuple[str, ...] = ("follower_count", "digg", "durations")
_RANGE_KEYS: tuple[str, ...] = ("follower_count", "digg")
_RANGE_RE = re.compile(r"^(\d{1,9})-(\d{1,9})$")


class MarketQueryRuleError(ValueError):
    """市场查询参数不合规（调用方按 ``reason`` 映射到 422 E0001）。"""

    def __init__(self, message: str, reason: str = REASON_CAPABILITY_UNSUPPORTED) -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason


def effective_capability(kind: str, keyword: str | None, category_id: str | None) -> str:
    """查询类型 → 实际能力码（`content_search` 无关键词时走热门榜单）。

    `content_search` 必须有关键词或类目之一（与 `31:150` / 后端受理规则一致），
    都没有直接 `VALIDATION_FAILED`，不猜默认值。
    """
    kw = (keyword or "").strip()
    cid = (category_id or "").strip()
    if kind == "content_search":
        if not kw and not cid:
            raise MarketQueryRuleError(
                "content_search 需要 keyword 或 category_id 之一", REASON_VALIDATION_FAILED
            )
        return CAP_SEARCH_CONTENT if kw else CAP_GET_RANKING
    if kind == "content_detail":
        return CAP_GET_CONTENT
    if kind == "benchmark_cohort":
        return CAP_GET_RANKING
    raise MarketQueryRuleError("不支持的查询类型", REASON_VALIDATION_FAILED)


def _as_mapping(filters: MarketContentSearchFilters | Mapping[str, Any] | None) -> dict[str, Any]:
    if filters is None:
        return {}
    if isinstance(filters, MarketContentSearchFilters):
        return dict(filters.model_dump())
    if isinstance(filters, Mapping):
        return dict(filters)
    raise MarketQueryRuleError("筛选条件格式不合法", REASON_VALIDATION_FAILED)


def _validate_range(name: str, value: str) -> str:
    match = _RANGE_RE.fullmatch(value)
    if not match:
        raise MarketQueryRuleError("区间格式应为 min-max（十进制，各 1~9 位）", REASON_VALIDATION_FAILED)
    low, high = int(match.group(1)), int(match.group(2))
    if low > high:
        raise MarketQueryRuleError("区间最小值不能大于最大值", REASON_VALIDATION_FAILED)
    # 规范化去掉可能的前导零（"0100-5000" → "100-5000"），保证幂等 hash 稳定
    return f"{low}-{high}"


def normalize_filters(
    capability: str,
    kind: str,
    filters: MarketContentSearchFilters | Mapping[str, Any] | None,
) -> dict[str, str]:
    """校验并规范化 `filters`，返回按 key 排序的 dict（空 → ``{}``）。

    1. 有任一项非空且不是 `content_search` / `search_content` → 能力不支持（筛选被拒，
       而不是被适配器静默忽略）；
    2. `follower_count` / `digg` 解析 `min-max`：min<=max、各 ≤9 位；否则 `VALIDATION_FAILED`；
    3. `durations` 只接受 4 档枚举；
    4. 返回键序固定的 dict（进 `params["filters"]` 与幂等 hash）。
    """
    raw = _as_mapping(filters)
    unknown = [key for key in raw if key not in _FILTER_KEYS]
    if unknown:
        # 不回显任意用户输入，只说明「有未声明的筛选键」
        raise MarketQueryRuleError("包含未声明的筛选条件", REASON_CAPABILITY_UNSUPPORTED)

    items: dict[str, str] = {}
    for key in _FILTER_KEYS:
        value = raw.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            raise MarketQueryRuleError("筛选条件取值必须是字符串", REASON_VALIDATION_FAILED)
        text = value.strip()
        if text:
            items[key] = text

    if items and (capability != CAP_SEARCH_CONTENT or kind != "content_search"):
        raise MarketQueryRuleError("该查询不支持筛选条件", REASON_CAPABILITY_UNSUPPORTED)

    normalized: dict[str, str] = {}
    for key in _RANGE_KEYS:
        if key in items:
            normalized[key] = _validate_range(key, items[key])
    if "durations" in items:
        if items["durations"] not in DURATION_BANDS:
            raise MarketQueryRuleError("视频时长取值不合法", REASON_VALIDATION_FAILED)
        normalized["durations"] = items["durations"]
    return dict(sorted(normalized.items()))


def validate_sort(capability: str, sort: str | None) -> str | None:
    """校验排序：非空且不在该能力已登记的排序里 → 抛错（榜单不支持的排序不被吞掉）。"""
    value = (sort or "").strip()
    if not value:
        return None
    known = {item for values in CAPABILITY_SORTS.values() for item in values}
    if value not in known:
        raise MarketQueryRuleError("排序取值不合法", REASON_VALIDATION_FAILED)
    if value not in CAPABILITY_SORTS.get(capability, ()):
        raise MarketQueryRuleError(
            "该查询不支持排序（未填关键词时走热门榜单）", REASON_CAPABILITY_UNSUPPORTED
        )
    return value


def validate_follower_band(kind: str, follower_band: str | None) -> str | None:
    """粉丝档：仅 `benchmark_cohort` 接受（分组键，不下发供应商）；值域为 `FOLLOWER_BANDS`。"""
    value = (follower_band or "").strip()
    if not value:
        return None
    if kind != "benchmark_cohort":
        raise MarketQueryRuleError("仅行业对标样本支持粉丝档", REASON_VALIDATION_FAILED)
    if value not in FOLLOWER_BANDS:
        raise MarketQueryRuleError("粉丝档取值不合法", REASON_VALIDATION_FAILED)
    return value


__all__ = [
    "DURATION_BANDS",
    "FOLLOWER_BANDS",
    "MarketQueryRuleError",
    "REASON_CAPABILITY_UNSUPPORTED",
    "REASON_VALIDATION_FAILED",
    "effective_capability",
    "normalize_filters",
    "validate_follower_band",
    "validate_sort",
]
