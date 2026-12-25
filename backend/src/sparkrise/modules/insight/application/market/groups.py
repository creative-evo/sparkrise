"""低粉高互动分组（**纯函数**、无 IO、无 DB import；`62` §4 W3.4 / 任务卡 C3 改动 4）。

## 分组口径（与 C0 前端 `FOLLOWER_BANDS`、C1 `domain/rules/benchmark.py` 同一组编码）

- **粉丝档**（``follower_count``，整数，左闭右开）：
  - ``lt1k`` < 1000
  - ``1k-5k`` 1000 ≤ f < 5000
  - ``5k-1w`` 5000 ≤ f < 10000
  - ``1w-5w`` 10000 ≤ f < 50000
  - ``5w-10w`` 50000 ≤ f ≤ 100000（含 10w 整）
  - ``gt10w`` f > 100000
  - ``None`` / 非法值不进组，计入 ``excluded["unknown_followers"]``。
- **年龄档**（``published_at`` 相对 ``window_end`` 的发布后观察时长）：
  ``le3d`` ≤3 天、``4-7d``、``8-14d``、``15-30d``、``gt30d`` >30 天；
  ``published_at`` 为空不进组，计入 ``excluded["unknown_published"]``。
- 分档与统计直接复用 `domain.rules.benchmark` 的 ``follower_band`` / ``age_band`` /
  ``median`` / ``quartiles`` / ``decimal_str``，**不复制第二套中位数/分档实现**。

## 为什么互动率只在可比字段齐全时开放

``follower_count`` 缺失或 ≤0 的条目不参与互动率；``likes/comments/shares``
任一缺值/估算/非算术（`comparable_value` 为 None）→ 该条不计入互动率。
``n < 5`` 或 ``n_rateable < 5`` 时 ``interaction = {"available": False,
"reason": ...}``，不出中位数与高互动标记——避免用 1~4 条样本给出看似确定的
"高互动"结论。中位数只用可比值，未提供不补 0。

## 高互动定义（确定性、仅组内相对比较）

``rate = (likes + comments + shares) / follower_count``（``Decimal`` 量化 6 位）；
``high_threshold_rate = q3(rates)``（Tukey 上四分位）；``high_interaction_ids``
为 ``rate >= threshold`` 的 ``content_id``（保持输入顺序）。该阈值只表示组内
相对位置，不代表行业水平/分位。
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Sequence

from sparkrise.modules.insight.contracts.market.content import MarketContent
from sparkrise.modules.insight.domain.rules.benchmark import (
    AGE_BANDS,
    FOLLOWER_BANDS,
    age_band,
    decimal_str,
    follower_band,
    median,
    quartiles,
)
from sparkrise.modules.insight.domain.rules.market_metrics import comparable_value

INTERACTION_FORMULA = "(likes+comments+shares)/follower_count"
INTERACTION_COMPONENTS: tuple[str, ...] = ("likes", "comments", "shares")
MIN_INTERACTION_SAMPLE = 5
DEFAULT_MAX_GROUPS = 12
INSUFFICIENT_REASON = "样本不足（少于 5 条可比）"
HIGH_INTERACTION_NOTE = "组内互动率为该组上四分位及以上；仅为组内相对比较，不代表行业水平"

_RATE_QUANT = Decimal("0.000001")


def _followers(item: MarketContent) -> int | None:
    creator = item.creator
    if creator is None:
        return None
    value = creator.follower_count
    if value is None or isinstance(value, bool):
        return None
    return value


def _metric_value(item: MarketContent, key: str) -> Decimal | None:
    """可比指标值：缺值/估算/非算术 → None（未提供不补 0）。"""
    metrics = item.metrics
    if metrics is None:
        return None
    metric = getattr(metrics, key, None)
    if metric is None:
        return None
    return comparable_value(metric.value, estimated=metric.estimated)


def _author_key(item: MarketContent) -> str | None:
    creator = item.creator
    if creator is None:
        return None
    key = (creator.creator_id or creator.display_name or "").strip()
    return key or None


def _age_band(item: MarketContent, window_end: date) -> str | None:
    if item.published_at is None:
        return None
    return age_band(item.published_at, window_end)


def _summarize_group(follower: str, age: str, rows: Sequence[MarketContent]) -> dict[str, Any]:
    n = len(rows)
    authors = {key for key in (_author_key(row) for row in rows) if key}
    per_metric: dict[str, list[Decimal | None]] = {
        key: [_metric_value(row, key) for row in rows] for key in INTERACTION_COMPONENTS
    }
    medians = {key: decimal_str(median(per_metric[key])) for key in INTERACTION_COMPONENTS}
    missing_components = [
        key for key in INTERACTION_COMPONENTS if any(value is None for value in per_metric[key])
    ]

    rate_rows: list[tuple[str, Decimal]] = []
    for index, item in enumerate(rows):
        followers = _followers(item)
        if followers is None or followers <= 0:
            continue
        parts = [per_metric[key][index] for key in INTERACTION_COMPONENTS]
        if any(part is None for part in parts):
            continue
        total = sum((part for part in parts if part is not None), Decimal(0))
        rate = (total / Decimal(followers)).quantize(_RATE_QUANT, rounding=ROUND_HALF_UP)
        rate_rows.append((item.content_id, rate))

    rates = [rate for _, rate in rate_rows]
    n_rateable = len(rates)
    interaction: dict[str, Any] = {
        "formula": INTERACTION_FORMULA,
        "components": list(INTERACTION_COMPONENTS),
        "missing_components": missing_components,
        "n_rateable": n_rateable,
    }
    high_interaction_ids: list[str] = []
    if n < MIN_INTERACTION_SAMPLE or n_rateable < MIN_INTERACTION_SAMPLE:
        interaction["available"] = False
        interaction["reason"] = INSUFFICIENT_REASON
    else:
        _, threshold = quartiles(rates)
        median_rate = median(rates)
        if median_rate is not None:
            median_rate = median_rate.quantize(_RATE_QUANT, rounding=ROUND_HALF_UP)
        if threshold is not None:
            high_interaction_ids = [
                content_id for content_id, rate in rate_rows if rate >= threshold
            ]
        interaction["available"] = True
        interaction["median_rate"] = decimal_str(median_rate)
        interaction["high_threshold_rate"] = decimal_str(threshold)

    return {
        "follower_band": follower,
        "age_band": age,
        "n": n,
        "n_authors": len(authors),
        "median": medians,
        "interaction": interaction,
        "high_interaction_ids": high_interaction_ids,
        "notes": [HIGH_INTERACTION_NOTE],
    }


def summarize_groups(
    items: Sequence[MarketContent] | None,
    *,
    window_end: date,
    max_groups: int = DEFAULT_MAX_GROUPS,
) -> dict[str, Any]:
    """按（粉丝档 × 年龄档）分组汇总，返回 ``{"groups": [...], "excluded": {...}}``。

    - ``groups``：每组 ``follower_band/age_band/n/n_authors/median/interaction/
      high_interaction_ids/notes``；顺序固定（粉丝档序 → 年龄档序），最多
      ``max_groups`` 组。
    - ``excluded``：``{"unknown_followers": n, "unknown_published": n}``（缺键条数，
      不静默丢；不进任何组）。
    """
    rows = list(items or [])
    buckets: dict[tuple[str, str], list[MarketContent]] = {}
    unknown_followers = 0
    unknown_published = 0
    for item in rows:
        band_f = follower_band(_followers(item))
        band_a = _age_band(item, window_end)
        if band_f is None:
            unknown_followers += 1
        if band_a is None:
            unknown_published += 1
        if band_f is None or band_a is None:
            continue
        buckets.setdefault((band_f, band_a), []).append(item)

    groups = [_summarize_group(band_f, band_a, group_rows) for (band_f, band_a), group_rows in buckets.items()]
    groups.sort(
        key=lambda group: (
            FOLLOWER_BANDS.index(group["follower_band"]),
            AGE_BANDS.index(group["age_band"]),
        )
    )
    if max_groups is not None and max_groups >= 0:
        groups = groups[:max_groups]
    return {
        "groups": groups,
        "excluded": {
            "unknown_followers": unknown_followers,
            "unknown_published": unknown_published,
        },
    }


__all__ = [
    "DEFAULT_MAX_GROUPS",
    "HIGH_INTERACTION_NOTE",
    "INSUFFICIENT_REASON",
    "INTERACTION_COMPONENTS",
    "INTERACTION_FORMULA",
    "MIN_INTERACTION_SAMPLE",
    "summarize_groups",
]
