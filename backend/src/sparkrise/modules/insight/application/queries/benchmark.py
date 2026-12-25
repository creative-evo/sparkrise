"""W4 行业对标编排（应用层纯函数：无 IO、不读 DB、不调模型、不外呼）。

职责边界（C1）：

- 把 **自有观测行** 规整成一份可比的自身值（``build_self_values``）：
  只认自然来源（``manual_csv`` / ``platform_api``），快照整窗取 ``metric_date``
  最大行（**不相加**），只有逐日行且每行窗口 ≤1 天才求和；父窗口与请求窗口
  不一致 → ``own_window_not_comparable``（指标 ``None``，绝不拿别的窗口冒充）。
- 把 **市场查询结果** ``MarketContent`` 转成 ``CohortWork``（``build_cohort_works``），
  并判定样本是否属于热门榜（``detect_sample_bias``）。
- 一次算完 ``BenchmarkStats`` + 固化快照（``evaluate_industry_benchmark``）；
  数值一律十进制字符串（与 ``MarketMetricItem.value`` 同风格，避免 float）。
- 复算：模型输出只能解释快照里的数字（``verify_report_explanation`` /
  ``verify_snapshot_numbers`` → ``verify_numbers``）。
- 0 点报价校验（``validate_points_quote``）：形状
  ``{quote_id|pricing_policy_id, cost_points|quoted_points=0}``，非 0 抛
  ``ValueError``（C2 映射为 422；不 import market 路由私有符号）。

**不读 DB、不写报告、不做行业分位/排名**：报告落库与路由接线在 C2。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sparkrise.modules.insight.contracts.market.content import MarketContent
from sparkrise.modules.insight.contracts.market.creator import MarketCreator
from sparkrise.modules.insight.domain.rules import benchmark as rules
from sparkrise.modules.insight.domain.rules.benchmark import (
    AGE_BANDS,
    HOT_SAMPLE_LABEL,
    METRICS,
    SNAPSHOT_KIND,
    SNAPSHOT_SCHEMA_VERSION,
    BenchmarkStats,
    CohortWork,
    age_band,
    decimal_str,
    snapshot_from_stats,
)

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

#: 规范指标 → 观察 ``counts`` 里可能出现的键（**按优先级**取第一个可转 Decimal 的键）。
#: 与 `frontend/src/features/insight/metrics.ts:34-41` 的别名表同源。
SELF_METRIC_ALIASES: dict[str, tuple[str, ...]] = {
    "likes": ("likes", "like_count", "digg_count", "praise"),
    "comments": ("comments", "comment_count"),
    "shares": ("shares", "share_count", "forwards", "reposts"),
    "views": ("views", "plays", "play_count", "impressions", "video_views"),
}

#: 自然流量来源（B2 "自然与付费"：其它来源不参与对标）
NATURAL_DATA_SOURCES: frozenset[str] = frozenset({"manual_csv", "platform_api"})

#: 热门样本标记（`MarketContent.limitations` 或能力名 ``get_ranking``）
HOT_SAMPLE_MARKER = "热门样本参考"

#: 自身观测行级剔除原因（固定键，含 0 也输出）
SELF_EXCLUSION_KEYS: tuple[str, ...] = (
    "other_content",
    "non_natural_source",
    "not_comparable_caliber",
    "own_window_not_comparable",
    "window_shape_mixed",
    "non_arithmetic",
)

QUOTE_ID_KEYS: tuple[str, ...] = ("quote_id", "pricing_policy_id")
QUOTE_POINT_KEYS: tuple[str, ...] = ("quoted_points", "cost_points")


# ---------------------------------------------------------------------------
# 自身观测 → 自身值
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SelfBundle:
    """一个自有作品在请求窗口内的可比自身值。"""

    content_id: str
    #: likes/comments/shares/views → Decimal | None（None=未提供，不是 0）
    values: dict[str, Decimal | None]
    #: 写进快照 targets 的十进制字符串（likes/comments/shares）
    target_values: dict[str, str | None]
    #: 行级剔除计数（other_content/non_natural_source/...）
    exclusions: dict[str, int]
    window_start: date | None = None
    window_end: date | None = None


def _to_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None


def _to_utc_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            parsed_date = _to_date(text)
            if parsed_date is None:
                return None
            return datetime(parsed_date.year, parsed_date.month, parsed_date.day, tzinfo=UTC)
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    return None


def _tzinfo(name: str | None) -> tzinfo:
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            return UTC
    return UTC


def _normalize_tz_name(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    return text or None


def _count_decimal(value: Any) -> Decimal | None:
    """counts 里的计数 → Decimal（容忍千分位逗号；bool/NaN/非法串 → None）。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        try:
            dec = Decimal(str(value))
        except InvalidOperation:
            return None
        return dec if dec.is_finite() else None
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if not text:
            return None
        try:
            dec = Decimal(text)
        except InvalidOperation:
            return None
        return dec if dec.is_finite() else None
    return None


def _extract_metric(counts: Any, aliases: tuple[str, ...]) -> tuple[Decimal | None, str]:
    """按别名优先级取第一个可转 Decimal 的键；返回 ``(value, ok|missing|invalid)``。"""
    if not isinstance(counts, Mapping):
        return None, "missing"
    saw_invalid = False
    for key in aliases:
        if key not in counts:
            continue
        raw = counts.get(key)
        if raw is None:
            continue
        if isinstance(raw, str) and not raw.strip():
            continue
        parsed = _count_decimal(raw)
        if parsed is not None:
            return parsed, "ok"
        saw_invalid = True
    return (None, "invalid") if saw_invalid else (None, "missing")


def _inclusive_end_day(start: datetime, end: datetime) -> date:
    """窗口末日（兼容右开区间：末为次日 00:00 时归到前一天）。"""
    end_day = end.date()
    if end_day > start.date() and end.time() == time(0, 0):
        return end_day - timedelta(days=1)
    return end_day


def _classify_self_window(
    start: datetime, end: datetime, metric_date: date, date_from: date, date_to: date
) -> str:
    """观测行窗口相对请求窗口的形状：snapshot（整窗）/ daily（≤1 天）/ other（不可比）。"""
    if end <= start:
        return "other"
    if start.date() == date_from and _inclusive_end_day(start, end) == date_to:
        return "snapshot"
    if (end - start) <= timedelta(days=1) and date_from <= metric_date <= date_to:
        return "daily"
    return "other"


def _snapshot_key(obs: Mapping[str, Any]) -> tuple[date, datetime, datetime]:
    return (
        _to_date(obs.get("metric_date")) or date.min,
        _to_utc_dt(obs.get("window_start")) or datetime.min.replace(tzinfo=UTC),
        _to_utc_dt(obs.get("window_end")) or datetime.min.replace(tzinfo=UTC),
    )


def build_self_values(
    observations: Sequence[Mapping[str, Any]],
    *,
    content_id: str,
    date_from: date,
    date_to: date,
    caliber_version: str | None = None,
) -> SelfBundle:
    """自有观测行（``MetricObservationRepository.query_range`` 形状）→ 可比自身值。

    行真实字段（防御式 ``get``）：``content_id / data_source / metric_date /
    window_start / window_end / caliber_version / counts``。

    - 只接受 ``data_source ∈ {"manual_csv", "platform_api"}``，其余记
      ``non_natural_source`` 剔除；
    - 与请求 ``caliber_version`` 不一致的行记 ``not_comparable_caliber`` 剔除
      （未传 ``caliber_version`` 时不做该项过滤——C2 应传请求口径）；
    - 整窗快照行（窗口起止日期 == 请求 ``[date_from, date_to]``）：同一整窗内
      取 ``metric_date`` 最大的一行（**快照不相加**）；
    - 逐日行（每行窗口 ≤1 天且 ``metric_date`` 在请求区间内）：按日求和（增量）；
      同时存在整窗行与逐日行时以整窗为准，逐日记 ``window_shape_mixed``；
    - 其它窗口（父窗口/跨窗）记 ``own_window_not_comparable`` → 对应指标 ``None``。
    """
    if not isinstance(content_id, str) or not content_id.strip():
        raise ValueError("content_id 不能为空")
    start_day = _to_date(date_from)
    end_day = _to_date(date_to)
    if start_day is None or end_day is None:
        raise ValueError("date_from/date_to 需为日期（YYYY-MM-DD）")
    if end_day < start_day:
        raise ValueError("date_to 不能早于 date_from")
    date_from, date_to = start_day, end_day

    exclusions = {key: 0 for key in SELF_EXCLUSION_KEYS}
    snapshot_rows: list[Mapping[str, Any]] = []
    daily_rows: list[Mapping[str, Any]] = []

    for obs in observations or ():
        if not isinstance(obs, Mapping):
            continue
        row_cid = obs.get("content_id")
        if row_cid is not None and str(row_cid) != content_id:
            exclusions["other_content"] += 1
            continue
        source = str(obs.get("data_source") or "").strip()
        if source not in NATURAL_DATA_SOURCES:
            exclusions["non_natural_source"] += 1
            continue
        if caliber_version is not None and str(obs.get("caliber_version") or "") != caliber_version:
            exclusions["not_comparable_caliber"] += 1
            continue
        start = _to_utc_dt(obs.get("window_start"))
        end = _to_utc_dt(obs.get("window_end"))
        metric_date = _to_date(obs.get("metric_date"))
        if start is None or end is None or metric_date is None:
            exclusions["own_window_not_comparable"] += 1
            continue
        kind = _classify_self_window(start, end, metric_date, date_from, date_to)
        if kind == "snapshot":
            snapshot_rows.append(obs)
        elif kind == "daily":
            daily_rows.append(obs)
        else:
            exclusions["own_window_not_comparable"] += 1

    values: dict[str, Decimal | None] = {}
    if snapshot_rows:
        if daily_rows:
            exclusions["window_shape_mixed"] += len(daily_rows)
        chosen = max(snapshot_rows, key=_snapshot_key)
        for metric, aliases in SELF_METRIC_ALIASES.items():
            value, state = _extract_metric(chosen.get("counts"), aliases)
            if state == "invalid":
                exclusions["non_arithmetic"] += 1
            values[metric] = value if state == "ok" else None
    elif daily_rows:
        for metric, aliases in SELF_METRIC_ALIASES.items():
            total: Decimal | None = None
            for obs in daily_rows:
                value, state = _extract_metric(obs.get("counts"), aliases)
                if state == "invalid":
                    exclusions["non_arithmetic"] += 1
                elif state == "ok" and value is not None:
                    total = value if total is None else total + value
            values[metric] = total
    else:
        for metric in SELF_METRIC_ALIASES:
            values[metric] = None

    target_values = {metric: decimal_str(values.get(metric)) for metric in METRICS}
    return SelfBundle(
        content_id=content_id,
        values=values,
        target_values=target_values,
        exclusions=exclusions,
        window_start=date_from,
        window_end=date_to,
    )


# ---------------------------------------------------------------------------
# MarketContent → CohortWork
# ---------------------------------------------------------------------------


def _window_dates(request_window: Any) -> tuple[date, date]:
    if isinstance(request_window, Mapping):
        raw_start, raw_end = request_window.get("start"), request_window.get("end")
    elif isinstance(request_window, (tuple, list)) and len(request_window) == 2:
        raw_start, raw_end = request_window[0], request_window[1]
    else:
        raise ValueError("request_window 必须是 (start, end) 或 {start, end}")
    start = _to_date(raw_start)
    end = _to_date(raw_end)
    if start is None or end is None:
        raise ValueError("request_window 的 start/end 需为日期（YYYY-MM-DD）")
    if end < start:
        raise ValueError("request_window.end 不能早于 start")
    return start, end


def _start_of_day_utc(day: date, tz: tzinfo) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=tz).astimezone(UTC)


def _end_of_day_utc(day: date, tz: tzinfo) -> datetime:
    return datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=tz).astimezone(UTC)


def _author_key(creator: MarketCreator | None) -> str | None:
    """作者归一键：``creator_id`` 优先，否则归一化名称（空白折叠 + casefold）。"""
    if creator is None:
        return None
    creator_id = (creator.creator_id or "").strip()
    if creator_id:
        return creator_id
    name = " ".join((creator.display_name or "").split()).casefold()
    return name or None


def build_cohort_works(
    items: Sequence[MarketContent],
    *,
    request_window: tuple[date | datetime, date | datetime] | Mapping[str, Any],
    request_tz: str | None = None,
    caliber_version: str | None = None,
) -> list[CohortWork]:
    """把 W1 ``MarketContent`` 列表转成对标样本 ``CohortWork``（无 IO、确定性）。

    - ``MarketContent`` 不带窗口/时区：统一按 **请求窗口 + 请求时区** 打戳
      （起始日 00:00:00 → 末日 23:59:59，换算 UTC），使窗口可比性检查有据可依；
    - ``values``/``estimated`` 取 ``metrics.{likes,comments,shares,views}`` 原始字符串
      与估算标记（缺项 ``None``/``False``，未提供 ≠ 0）；
    - ``caliber_version`` 取各指标项口径：一致取该值，冲突记 ``"mixed"``，全缺用入参；
    - ``mode`` 同理（冲突记 ``"mixed"``，无指标默认 ``"snapshot"``）；
    - ``observed_at`` 缺失时用窗口末（数据截至时间）兜底，保证去重确定性。
    """
    start_day, end_day = _window_dates(request_window)
    tz_name = _normalize_tz_name(request_tz)
    tz = _tzinfo(tz_name)
    window_start = _start_of_day_utc(start_day, tz)
    window_end = _end_of_day_utc(end_day, tz)
    default_caliber = caliber_version or ""

    works: list[CohortWork] = []
    for item in items or ():
        if not isinstance(item, MarketContent):
            raise TypeError("build_cohort_works 只接受 MarketContent")
        creator = item.creator
        values: dict[str, str | None] = {}
        estimated: dict[str, bool] = {}
        calibers: set[str] = set()
        modes: set[str] = set()
        metrics = item.metrics
        for key in ("likes", "comments", "shares", "views"):
            entry = getattr(metrics, key, None) if metrics is not None else None
            if entry is None:
                values[key] = None
                estimated[key] = False
                continue
            values[key] = entry.value
            estimated[key] = bool(entry.estimated)
            if entry.caliber_version:
                calibers.add(entry.caliber_version)
            if entry.mode:
                modes.add(entry.mode)
        if not calibers:
            work_caliber = default_caliber
        elif len(calibers) == 1:
            work_caliber = next(iter(calibers))
        else:
            work_caliber = "mixed"
        if not modes:
            work_mode = "snapshot"
        elif len(modes) == 1:
            work_mode = next(iter(modes))
        else:
            work_mode = "mixed"

        works.append(
            CohortWork(
                content_id=item.content_id,
                author_key=_author_key(creator),
                published_at=item.published_at,
                followers=creator.follower_count if creator is not None else None,
                values=values,
                estimated=estimated,
                caliber_version=work_caliber,
                provider=item.provider,
                mode=work_mode,
                window_start=window_start,
                window_end=window_end,
                observed_at=item.observed_at or window_end,
                limitations=tuple(item.limitations or ()),
                platform=item.platform,
                timezone=tz_name,
            )
        )
    return works


def detect_sample_bias(items: Sequence[Any], *, capability: str | None = None) -> bool:
    """样本是否来自热门榜单/检索（偏样本）：能力为 ``get_ranking`` 或条目 limitations 含热门样本参考。"""
    if capability == "get_ranking":
        return True
    for item in items or ():
        if isinstance(item, Mapping):
            limitations = item.get("limitations")
        else:
            limitations = getattr(item, "limitations", None)
        if limitations and any(HOT_SAMPLE_MARKER in str(text) for text in limitations):
            return True
    return False


def sample_source_label(sample_bias: bool, source_label: str | None = None) -> str:
    """样本来源标签：偏样本固定"热门样本参考（非行业全量）"（R4）。"""
    if sample_bias:
        return HOT_SAMPLE_LABEL
    return source_label or rules.DEFAULT_SOURCE_LABEL


# ---------------------------------------------------------------------------
# R5：观察时长分档（展示/限制标签，不控制取数窗口、不参与剔除）
# ---------------------------------------------------------------------------


def age_band_distribution(
    published_at_list: Iterable[datetime | None], as_of: datetime | date | None
) -> dict[str, int]:
    """发布时间相对 ``as_of`` 的分档分布（固定 5 档，含 0；缺发布时间不计入）。"""
    distribution = {band: 0 for band in AGE_BANDS}
    for published_at in published_at_list or ():
        band = age_band(published_at, as_of)
        if band is not None:
            distribution[band] += 1
    return distribution


def _window_as_of(window_end: date, timezone: str | None) -> datetime:
    tz = _tzinfo(timezone)
    return datetime(window_end.year, window_end.month, window_end.day, 23, 59, 59, tzinfo=tz)


# ---------------------------------------------------------------------------
# 对标总入口（returns stats + snapshot）
# ---------------------------------------------------------------------------


def evaluate_industry_benchmark(
    *,
    cohort_ref: str,
    cohort_items: Sequence[MarketContent],
    self_bundles: Sequence[SelfBundle],
    window_start: date,
    window_end: date,
    caliber_version: str,
    timezone: str | None = "Asia/Shanghai",
    provider: str | None = None,
    mode: str | None = "snapshot",
    capability: str | None = None,
    sample_bias: bool | None = None,
    source_label: str | None = None,
    evidence_ids: Sequence[str] = (),
    observation_age: str | None = None,
    as_of: datetime | None = None,
    primary_content_id: str | None = None,
) -> tuple[BenchmarkStats, dict[str, Any]]:
    """一次算完对标统计与固化快照（纯函数；C2 负责读 cohort 证据与落库）。

    - ``self_bundles``：按 target 分组后的自身值（``build_self_values`` 结果）；
      ``metrics.self_value`` 取 ``primary_content_id`` 对应的 bundle（缺省取第一个），
      ``self_content_ids`` 为全部 target（自身样本永不计入样本，R6）；
    - ``sample_bias`` 未传时由 ``detect_sample_bias(cohort_items, capability=...)`` 判定；
    - ``observation_age``（R5）：只作为展示/限制标签写进 sample/limitations；
    - 返回 ``(BenchmarkStats, snapshot_dict)``；``snapshot_dict`` 形状见
      ``rules.snapshot_from_stats``（``schema_version=32``、``kind=industry_benchmark``）。
    """
    bundles = list(self_bundles or ())
    if not bundles:
        raise ValueError("至少需要一个自有作品观测（self_bundles 不能为空）")
    win_start = _to_date(window_start)
    win_end = _to_date(window_end)
    if win_start is None or win_end is None:
        raise ValueError("window_start/window_end 需为日期（YYYY-MM-DD）")
    if win_end < win_start:
        raise ValueError("window_end 不能早于 window_start")
    window_start, window_end = win_start, win_end
    tz_name = _normalize_tz_name(timezone)
    works = build_cohort_works(
        list(cohort_items or ()),
        request_window=(window_start, window_end),
        request_tz=tz_name,
        caliber_version=caliber_version,
    )
    bias = (
        bool(sample_bias)
        if sample_bias is not None
        else detect_sample_bias(cohort_items, capability=capability)
    )
    primary = bundles[0]
    if primary_content_id is not None:
        matched = [b for b in bundles if b.content_id == primary_content_id]
        if not matched:
            raise ValueError(f"primary_content_id={primary_content_id} 不在 self_bundles 中")
        primary = matched[0]

    reference_time = as_of if as_of is not None else _window_as_of(window_end, tz_name)
    distribution = age_band_distribution(
        [work.published_at for work in works], reference_time
    )
    stats = rules.compute_stats(
        works,
        self_values=primary.values,
        self_content_ids=[bundle.content_id for bundle in bundles],
        cohort_ref=cohort_ref,
        caliber_version=caliber_version,
        source_label=sample_source_label(bias, source_label),
        sample_bias=bias,
        request_window=(window_start, window_end),
        request_timezone=tz_name,
        request_mode=mode,
        request_provider=provider,
        age_bands=distribution,
        observation_age=observation_age,
    )
    targets = [
        {
            "content_id": bundle.content_id,
            "values": {metric: bundle.target_values.get(metric) for metric in METRICS},
        }
        for bundle in bundles
    ]
    # 把全部 target 挂到 stats 上：allowed_numbers(stats) 与
    # allowed_numbers_from_snapshot(snapshot) 对多 target 才能往返一致。
    stats = replace(stats, targets=tuple(targets))
    snapshot = snapshot_from_stats(
        stats,
        targets=targets,
        window={
            "start": window_start.isoformat(),
            "end": window_end.isoformat(),
            "timezone": tz_name,
        },
        evidence_ids=evidence_ids,
    )
    return stats, snapshot


def build_detail(
    *,
    stats: BenchmarkStats,
    snapshot: Mapping[str, Any] | None = None,
    evidence_refs: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """构造写进 ``insight_report.detail`` 的演示层 JSON（不进 data_hash）。"""
    detail_age_bands: dict[str, int] = {}
    if isinstance(snapshot, Mapping):
        raw = snapshot.get("age_bands")
        if isinstance(raw, Mapping):
            detail_age_bands = {str(k): int(v) for k, v in raw.items() if isinstance(v, int)}
    if not detail_age_bands:
        detail_age_bands = {band: int(stats.age_bands.get(band, 0)) for band in AGE_BANDS} if stats.age_bands else {}
    return {
        "cohort_ref": stats.cohort_ref,
        "algorithm_version": stats.algorithm_version,
        "evidence_refs": [dict(ref) for ref in (evidence_refs or ()) if isinstance(ref, Mapping)],
        "sample_summary": stats.sample.as_dict(),
        "exclusions": dict(stats.exclusions),
        "age_bands": detail_age_bands,
        "status": stats.status,
    }


# ---------------------------------------------------------------------------
# 复算校验（只允许解释快照里的数字）
# ---------------------------------------------------------------------------


def _iter_strings(value: Any) -> list[str]:
    """递归取字符串值（Mapping 只取 value 不取 key，避免字段名里的数字误报）。"""
    if value is None or isinstance(value, bool):
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (int, float, Decimal)):
        return [str(value)]
    if isinstance(value, Mapping):
        out: list[str] = []
        for item in value.values():
            out.extend(_iter_strings(item))
        return out
    if isinstance(value, (list, tuple, set, frozenset)):
        out = []
        for item in value:
            out.extend(_iter_strings(item))
        return out
    return []


def verify_report_explanation(
    *,
    stats: BenchmarkStats,
    conclusion: str | None,
    evidence: Any = None,
) -> list[str]:
    """把 conclusion + evidence 的字符串/数值送 ``verify_numbers``（白名单来自 stats）。"""
    texts: list[str] = []
    if isinstance(conclusion, str) and conclusion.strip():
        texts.append(conclusion)
    texts.extend(_iter_strings(evidence))
    return rules.verify_numbers(texts, rules.allowed_numbers(stats))


def verify_snapshot_numbers(snapshot: Mapping[str, Any], texts: Iterable[str]) -> list[str]:
    """从已固化 snapshot 重建白名单并复算（C2 worker 用，不反序列化 dataclass）。"""
    allowed = rules.allowed_numbers_from_snapshot(snapshot)
    cleaned = [str(text) for text in (texts or ()) if text is not None]
    return rules.verify_numbers(cleaned, allowed)


# ---------------------------------------------------------------------------
# 0 点报价校验（试点 0 点；非 0 抛 ValueError，由 C2 映射 422）
# ---------------------------------------------------------------------------


def _is_zero_points(value: Any) -> bool:
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, (int, float, Decimal)):
        try:
            dec = Decimal(str(value))
        except InvalidOperation:
            return False
        return dec.is_finite() and dec == 0
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return False
        try:
            dec = Decimal(text)
        except InvalidOperation:
            return False
        return dec.is_finite() and dec == 0
    return False


def validate_points_quote(quote: Any) -> None:
    """校验对标报告报价是 0 点最小合法形状。

    形状：``{quote_id|pricing_policy_id, cost_points|quoted_points=0}``。
    非 0 点 / 缺点数 / 缺 id / 非对象 → ``ValueError``（不猜价、不套视频价）。
    """
    if not isinstance(quote, Mapping):
        raise ValueError("quote 必须是对象")
    point_keys = [key for key in QUOTE_POINT_KEYS if key in quote]
    if not point_keys:
        raise ValueError("quote 缺少 quoted_points/cost_points（试点期只允许 0 点报价）")
    for key in point_keys:
        if not _is_zero_points(quote.get(key)):
            raise ValueError("试点期对标报告只允许 0 点报价（不向客户扣点）")
    id_ok = any(
        key in quote and isinstance(quote.get(key), str) and quote.get(key, "").strip()
        for key in QUOTE_ID_KEYS
    )
    if not id_ok:
        raise ValueError("quote 缺少 quote_id/pricing_policy_id")


__all__ = [
    "AGE_BANDS",
    "HOT_SAMPLE_LABEL",
    "HOT_SAMPLE_MARKER",
    "METRICS",
    "NATURAL_DATA_SOURCES",
    "QUOTE_ID_KEYS",
    "QUOTE_POINT_KEYS",
    "SELF_EXCLUSION_KEYS",
    "SELF_METRIC_ALIASES",
    "SNAPSHOT_KIND",
    "SNAPSHOT_SCHEMA_VERSION",
    "SelfBundle",
    "age_band",
    "age_band_distribution",
    "build_cohort_works",
    "build_detail",
    "build_self_values",
    "detect_sample_bias",
    "evaluate_industry_benchmark",
    "sample_source_label",
    "validate_points_quote",
    "verify_report_explanation",
    "verify_snapshot_numbers",
]
