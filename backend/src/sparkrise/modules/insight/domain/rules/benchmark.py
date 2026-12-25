"""W4 确定性对标引擎（纯函数、确定性、无 IO；`62` §4 W4.2~W4.4 / §5 B1/B2）。

## 为什么统计全部在这一层算完

模型的职责只是"解释已经给出的数字"：中位数、四分位、相对差、有效样本量与
逐指标剔除明细都在这里用 ``Decimal`` 算好、写进 ``data_snapshot``，再由快照
派生白名单（``allowed_numbers``）反过来审模型输出（``verify_numbers``）。
这样"模型捏造数字"可以被确定性判为 ``invalid``，同一份快照在任意时刻复算
逐位一致。本模块不读数据库、不调模型、不写任何表。

## 关键口径（与任务卡 C1 / `62` §5 一一对应）

- **未提供（``None``）≠ 真实 0**：缺失计入 ``missing_value``，不补 0；
  ``"0"`` 照常参与统计。
- **非算术**（区间/指数/非十进制，``comparable_value`` 为 ``None``）→ ``non_arithmetic``。
- **估算**（``estimated=True``）与实测不混用 → ``estimated``（先于非算术判断，
  避免把"估算区间"归成"无效值"）。
- **不可比**：口径 → ``not_comparable_caliber``；供应商 → ``not_comparable_provider``；
  mode（snapshot/increment 不混用）或统计窗口与请求不一致 → ``not_comparable_window``；
  时区缺失/不一致 → ``cross_timezone``。
- **作者权重**：单作者最多保留 ``MAX_WORKS_PER_AUTHOR`` 条（取该指标数值最高；
  并列取 ``content_id`` 字典序最小）→ ``author_cap``，``n_works_raw`` 记截断前数量。
- **门槛** ``MIN_WORKS=30`` 且 ``MIN_AUTHORS=10``：不达标或自身值缺失时**不下发**
  median/q1/q3/abs_diff/rel_change（不允许"用 4 条样本算中位数"）。
- **热门样本**（``sample_bias=True``，R4）：封顶 ``partial``，``source_label`` 固定
  "热门样本参考（非行业全量）"，``limitations`` 追加"热门样本不可推断行业分位/排名"。
  本模块**结构上不存在** percentile/rank/排名/百分位 字段。
- **R5**：``observation_age`` 只是按"发布时间 × 数据截至时间"推导的展示/限制标签，
  **不参与剔除、不控制取数窗口**。

## 逐指标剔除顺序（同一作品只计入其首个命中的原因）

1. 候选去重：按 ``(platform, provider, content_id, window_start, window_end,
   caliber_version)`` 保留 ``observed_at`` 最新一条 → ``duplicate_snapshot``；
2. 自身样本（``content_id ∈ self_content_ids``）→ ``self_sample``；
3. 作品级可比性（先于指标值判断，保证同一作品在不同指标下"不可比"归类一致）：
   caliber → provider → timezone → mode/窗口 → 作者缺失；
4. 指标值：缺失 → 估算 → 非算术；
5. 作者权重截断 → ``author_cap``；
6. 门槛 / 自身值缺失 → ``insufficient``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sparkrise.modules.insight.domain.rules.market_metrics import (
    comparable_value,
)

# ---------------------------------------------------------------------------
# 常量（与 C0 前端 / C3 分组共用同一组编码）
# ---------------------------------------------------------------------------

ALGORITHM_VERSION = "benchmark-median-iqr-v1"
MIN_WORKS = 30
MIN_AUTHORS = 10
MAX_WORKS_PER_AUTHOR = 1

#: 本引擎只做点赞/评论/分享三项绝对值；播放量仅用于可选互动率派生字段
METRICS: tuple[str, ...] = ("likes", "comments", "shares")
OPTIONAL_METRICS: tuple[str, ...] = ("views",)

#: 粉丝档（与 C0 前端 `FOLLOWER_BANDS`、C3 分组同一组编码）
FOLLOWER_BANDS: tuple[str, ...] = ("lt1k", "1k-5k", "5k-1w", "1w-5w", "5w-10w", "gt10w")
#: 发布后观察时长分档（R5：展示/限制标签，不控制取数窗口）
AGE_BANDS: tuple[str, ...] = ("le3d", "4-7d", "8-14d", "15-30d", "gt30d")

HOT_SAMPLE_LABEL = "热门样本参考（非行业全量）"
DEFAULT_SOURCE_LABEL = "样本参考（非行业全量）"
SAMPLE_BIAS_LIMITATION = "热门样本不可推断行业分位/排名"
OBSERVATION_AGE_LIMITATION = "按发布时间与数据截至时间推导分档，不控制取数窗口"
COMMENTS_MISSING_LIMITATION = "评论数未提供，互动率未计算"
VIEWS_MISSING_LIMITATION = "播放量未提供，互动率未计算"
INTERACTION_RATE_INSUFFICIENT_LIMITATION = "互动率可比样本不足（<30 条或 <10 位作者），互动率未计算"
SELF_INTERACTION_INCOMPLETE = "本人指标不完整（缺播放量/点赞/评论/分享），互动率未计算"
INTERACTION_FORMULA = "(likes+comments+shares)/views"

#: 逐指标剔除原因（`MetricStats.exclusions` 固定输出全部键，含 0）
PER_METRIC_EXCLUSION_KEYS: tuple[str, ...] = (
    "duplicate_snapshot",
    "self_sample",
    "not_comparable_caliber",
    "not_comparable_provider",
    "not_comparable_window",
    "cross_timezone",
    "missing_author",
    "missing_value",
    "estimated",
    "non_arithmetic",
    "author_cap",
)

#: 候选级剔除原因（`BenchmarkStats.exclusions`）
CANDIDATE_EXCLUSION_KEYS: tuple[str, ...] = (
    "duplicate_snapshot",
    "self_sample",
    "not_comparable_caliber",
    "not_comparable_provider",
    "not_comparable_window",
    "cross_timezone",
    "missing_author",
)

SNAPSHOT_SCHEMA_VERSION = 32
SNAPSHOT_KIND = "industry_benchmark"

#: 数值复算容差与百分数/比例量化精度
NUMBER_TOLERANCE = Decimal("0.05")
_CENT = Decimal("0.01")
_REL_QUANT = Decimal("0.0001")
_RATE_QUANT = Decimal("0.000001")


# ---------------------------------------------------------------------------
# 数据载体
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CohortWork:
    """一条进入对标样本的作品（由 C2 从 ``MarketContent`` 转换）。"""

    content_id: str
    author_key: str | None
    published_at: datetime | None
    followers: int | None
    values: dict[str, str | None]
    estimated: dict[str, bool]
    caliber_version: str
    provider: str
    mode: str  # snapshot | increment | mixed（多指标 mode 不一致时）
    window_start: datetime
    window_end: datetime
    observed_at: datetime | None
    limitations: tuple[str, ...] = ()
    platform: str = ""
    timezone: str | None = None


@dataclass(frozen=True)
class MetricStats:
    """单个指标的对标统计（不够门槛时统计量一律 ``None``）。"""

    metric: str
    self_value: Decimal | None
    n_candidates: int
    n_works: int
    n_authors: int
    median: Decimal | None
    q1: Decimal | None
    q3: Decimal | None
    abs_diff: Decimal | None
    rel_change: Decimal | None
    status: str  # sufficient | partial | insufficient
    exclusions: dict[str, int] = field(default_factory=dict)
    status_reason: str | None = None  # self_missing / below_min_works / ...


@dataclass(frozen=True)
class InteractionRate:
    """可选派生字段：``(likes+comments+shares)/views``（仅同口径且播放量>0）。"""

    formula: str
    available: bool
    reason: str | None
    self_rate: Decimal | None
    sample_median_rate: Decimal | None
    sample_q1: Decimal | None
    sample_q3: Decimal | None
    n_works: int
    n_authors: int
    status: str  # sufficient | partial | insufficient


@dataclass(frozen=True)
class SampleSummary:
    """样本摘要（`31:266` sample_summary；**无任何分位/排名/百分位字段**）。"""

    n_works: int
    n_authors: int
    n_works_raw: int
    window_start: date | None
    window_end: date | None
    timezone: str | None
    source_label: str
    sample_bias: bool
    algorithm_version: str
    limitations: tuple[str, ...]
    observation_age: str = "all"
    status: str = "insufficient"

    @property
    def window(self) -> dict[str, str | None]:
        return {
            "start": self.window_start.isoformat() if self.window_start else None,
            "end": self.window_end.isoformat() if self.window_end else None,
            "timezone": self.timezone,
        }

    def as_dict(self) -> dict[str, Any]:
        return {
            "n_works": self.n_works,
            "n_authors": self.n_authors,
            "n_works_raw": self.n_works_raw,
            "window": self.window,
            "source_label": self.source_label,
            "sample_bias": self.sample_bias,
            "algorithm_version": self.algorithm_version,
            "limitations": list(self.limitations),
            "observation_age": self.observation_age,
            "status": self.status,
        }


@dataclass(frozen=True)
class BenchmarkStats:
    """对标统计总结果（可固化进 ``data_snapshot``，可复算、可审计）。"""

    algorithm_version: str
    status: str  # sufficient | partial | insufficient | invalid（invalid 由 C2 覆盖）
    metrics: list[MetricStats]
    sample: SampleSummary
    exclusions: dict[str, int]
    cohort_ref: str
    caliber_version: str
    age_bands: dict[str, int] = field(default_factory=dict)
    interaction_rate: InteractionRate | None = None
    #: 全部 target 的自身值行（与 snapshot targets 同形）；多 target 时
    #: ``allowed_numbers`` 必须包含每个 target 的值，才能与快照往返一致。
    targets: tuple[dict[str, Any], ...] = ()


# ---------------------------------------------------------------------------
# 数值工具
# ---------------------------------------------------------------------------


def _to_decimal(value: Any) -> Decimal | None:
    """宽松转 Decimal（int/float/str/Decimal）；bool/NaN/Inf/非法串 → None。"""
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
        text = value.strip()
        if not text:
            return None
        try:
            dec = Decimal(text)
        except InvalidOperation:
            return None
        return dec if dec.is_finite() else None
    return None


def decimal_str(value: Decimal | None) -> str | None:
    """Decimal → 规范十进制字符串（无科学计数法、去尾零）；None → None。"""
    dec = _to_decimal(value)
    if dec is None:
        return None
    if dec == 0:
        return "0"
    text = format(dec, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _as_aware_utc(value: datetime | date | str | None) -> datetime | None:
    """统一成带时区的 UTC ``datetime``；朴素时间按 UTC 解释。"""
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
            try:
                parsed_date = date.fromisoformat(text[:10])
            except ValueError:
                return None
            return datetime(parsed_date.year, parsed_date.month, parsed_date.day, tzinfo=UTC)
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    return None


def _as_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def _resolve_tz(name: str | None) -> tzinfo:
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            return UTC
    return UTC


# ---------------------------------------------------------------------------
# 基础统计
# ---------------------------------------------------------------------------


def median(values: Sequence[Any]) -> Decimal | None:
    """中位数：排序后取中位；偶数取中间两数均值（``[2,4,6,8] → 5``）；空 → None。"""
    nums = sorted(v for v in (_to_decimal(x) for x in values) if v is not None)
    return _median_sorted(nums)


def _median_sorted(nums: list[Decimal]) -> Decimal | None:
    count = len(nums)
    if count == 0:
        return None
    mid = count // 2
    if count % 2 == 1:
        return nums[mid]
    return (nums[mid - 1] + nums[mid]) / Decimal(2)


def quartiles(values: Sequence[Any]) -> tuple[Decimal | None, Decimal | None]:
    """Tukey hinges 四分位：下半（奇数含中位）/上半各取中位（``[2,4,6,8] → (3,7)``）。"""
    nums = sorted(v for v in (_to_decimal(x) for x in values) if v is not None)
    count = len(nums)
    if count == 0:
        return None, None
    if count == 1:
        return nums[0], nums[0]
    lower = nums[: (count + 1) // 2]
    upper = nums[count // 2 :]
    return _median_sorted(lower), _median_sorted(upper)


def relative_change(self_value: Any, median: Any) -> Decimal | None:  # noqa: A002 - 与任务卡签名一致
    """相对差 ``(self − median)/median``，量化 4 位 ``ROUND_HALF_UP``。

    ``median`` 为 ``None`` 或 ``0`` → ``None``（**零分母只展示绝对差**，
    不产出 Infinity/NaN）。``10, 5 → 1``（展示 ``+100.0%``）。
    """
    self_dec = _to_decimal(self_value)
    med = _to_decimal(median)
    if self_dec is None or med is None or med == 0:
        return None
    return ((self_dec - med) / med).quantize(_REL_QUANT, rounding=ROUND_HALF_UP)


def summarize_status(metric_statuses: Iterable[str], *, sample_bias: bool = False) -> str:
    """状态归纳：全部达标且无偏 → sufficient；部分达标或偏样本但至少一项达标 → partial；全不达标 → insufficient。"""
    statuses = list(metric_statuses)
    if not statuses:
        return "insufficient"
    passing = [s for s in statuses if s in ("sufficient", "partial")]
    if not passing:
        return "insufficient"
    if sample_bias:
        return "partial"
    if all(s == "sufficient" for s in statuses):
        return "sufficient"
    return "partial"


# ---------------------------------------------------------------------------
# 年龄 / 粉丝分档（R5：标签，不参与剔除）
# ---------------------------------------------------------------------------


def age_band(published_at: datetime | date | None, as_of: datetime | date | None) -> str | None:
    """发布后观察时长分档：``le3d/4-7d/8-14d/15-30d/gt30d``；缺发布时间 → None。"""
    published = _as_aware_utc(published_at)
    reference = _as_aware_utc(as_of)
    if published is None or reference is None:
        return None
    age = reference - published
    if age <= timedelta(days=3):
        return "le3d"
    if age <= timedelta(days=7):
        return "4-7d"
    if age <= timedelta(days=14):
        return "8-14d"
    if age <= timedelta(days=30):
        return "15-30d"
    return "gt30d"


def follower_band(followers: int | None) -> str | None:
    """粉丝档编码（左闭右开；``gt10w`` 为 > 10w，正好 10w 归 ``5w-10w``）。"""
    if followers is None or isinstance(followers, bool) or followers < 0:
        return None
    if followers < 1_000:
        return "lt1k"
    if followers < 5_000:
        return "1k-5k"
    if followers < 10_000:
        return "5k-1w"
    if followers < 50_000:
        return "1w-5w"
    if followers <= 100_000:
        return "5w-10w"
    return "gt10w"


# ---------------------------------------------------------------------------
# 剔除与计算
# ---------------------------------------------------------------------------


def _normalize_request_window(
    request_window: Any,
) -> tuple[date | datetime, date | datetime] | None:
    """请求窗口：``(start, end)`` 或 ``{"start","end"}``；元素为 date/datetime/ISO 串。"""
    if request_window is None:
        return None
    raw_start: Any
    raw_end: Any
    if isinstance(request_window, Mapping):
        raw_start, raw_end = request_window.get("start"), request_window.get("end")
    elif isinstance(request_window, (tuple, list)) and len(request_window) == 2:
        raw_start, raw_end = request_window[0], request_window[1]
    else:
        raise ValueError("request_window 必须是 (start, end) 或 {start, end}")
    return _parse_bound(raw_start), _parse_bound(raw_end)


def _parse_bound(value: Any) -> date | datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if len(text) > 10 or "T" in text or " " in text:
            parsed = _as_aware_utc(text)
            return parsed
        return _as_date(text)
    return None


def _bound_matches(
    actual: datetime | None,
    bound: date | datetime | None,
    *,
    is_end: bool,
    tz: tzinfo,
) -> bool:
    if actual is None or bound is None:
        return actual is None and bound is None
    actual_utc = _as_aware_utc(actual)
    if actual_utc is None:
        return False
    if isinstance(bound, datetime):
        return actual_utc == _as_aware_utc(bound)
    local = actual_utc.astimezone(tz)
    day = local.date()
    # 兼容"右开区间"：窗口末为次日 00:00 时归到前一天
    if is_end and local.time() == time(0, 0) and day > bound:
        day = day - timedelta(days=1)
    return day == bound


def _work_level_exclusion(
    work: CohortWork,
    *,
    caliber_version: str,
    request_provider: str | None,
    request_mode: str | None,
    request_window: Any,
    request_timezone: str | None,
) -> str | None:
    """作品级可比性判断；返回首个命中的剔除原因，可比返回 None。"""
    if work.caliber_version != caliber_version:
        return "not_comparable_caliber"
    if request_provider is not None and work.provider != request_provider:
        return "not_comparable_provider"
    if request_timezone is not None:
        # 时区缺失或与请求不一致 → 跨时区不可比
        if not work.timezone or work.timezone != request_timezone:
            return "cross_timezone"
    if work.mode == "mixed" or (request_mode is not None and work.mode != request_mode):
        return "not_comparable_window"
    bounds = _normalize_request_window(request_window)
    if bounds is not None:
        tz = _resolve_tz(request_timezone)
        start_ok = _bound_matches(work.window_start, bounds[0], is_end=False, tz=tz)
        end_ok = _bound_matches(work.window_end, bounds[1], is_end=True, tz=tz)
        if not (start_ok and end_ok):
            return "not_comparable_window"
    if not work.author_key:
        return "missing_author"
    return None


def _work_metric_decimal(work: CohortWork, metric: str) -> Decimal | None:
    """取作品某指标的可比 Decimal（缺失/估算/非算术 → None）。"""
    raw = work.values.get(metric)
    if raw is None:
        return None
    if work.estimated.get(metric, False):
        return None
    text = raw if isinstance(raw, str) else str(raw)
    return comparable_value(text, estimated=False)


def _sample_window_dates(
    request_window: Any,
    request_timezone: str | None,
    works: Sequence[CohortWork],
) -> tuple[date | None, date | None]:
    bounds = _normalize_request_window(request_window)
    if bounds is not None:
        start = bounds[0].date() if isinstance(bounds[0], datetime) else bounds[0]
        end_raw = bounds[1]
        if isinstance(end_raw, datetime):
            end_utc = _as_aware_utc(end_raw)
            end = end_utc.date() if end_utc is not None else None
            if end is not None and end_utc is not None and end_utc.time() == time(0, 0) and end > start:
                end = end - timedelta(days=1)
        else:
            end = end_raw
        return start, end
    tz = _resolve_tz(request_timezone)
    starts = [d for d in (_as_aware_utc(w.window_start) for w in works) if d is not None]
    ends = [d for d in (_as_aware_utc(w.window_end) for w in works) if d is not None]
    if not starts or not ends:
        return None, None
    return min(starts).astimezone(tz).date(), max(ends).astimezone(tz).date()


def _dedupe_candidates(cohort: Sequence[CohortWork]) -> tuple[list[CohortWork], int]:
    """按 (platform, provider, content_id, window_start, window_end, caliber) 去重留最新 observed_at。"""
    deduped: list[CohortWork] = []
    seen: dict[tuple[Any, ...], int] = {}
    duplicates = 0
    for work in cohort:
        key = (
            work.platform,
            work.provider,
            work.content_id,
            _as_aware_utc(work.window_start),
            _as_aware_utc(work.window_end),
            work.caliber_version,
        )
        index = seen.get(key)
        if index is None:
            seen[key] = len(deduped)
            deduped.append(work)
            continue
        duplicates += 1
        existing = deduped[index]
        new_at = _as_aware_utc(work.observed_at)
        old_at = _as_aware_utc(existing.observed_at)
        if new_at is not None and (old_at is None or new_at > old_at):
            deduped[index] = work
    return deduped, duplicates


def compute_stats(
    cohort: Sequence[CohortWork],
    *,
    self_values: Mapping[str, Any],
    self_content_ids: Iterable[str],
    cohort_ref: str,
    caliber_version: str,
    source_label: str | None,
    sample_bias: bool,
    request_window: Any = None,
    request_timezone: str | None = None,
    request_mode: str | None = None,
    request_provider: str | None = None,
    age_bands: Mapping[str, int] | None = None,
    observation_age: str | None = None,
) -> BenchmarkStats:
    """对标主计算（逐指标独立剔除、门槛、偏样本封顶；确定性、无 IO）。

    ``self_values`` 可额外携带 ``views`` 键（仅用于可选互动率，不参与三项绝对值）。
    """
    works = list(cohort)
    n_candidates = len(works)
    self_ids = {str(cid) for cid in (self_content_ids or ()) if cid is not None}
    self_map: dict[str, Any] = dict(self_values or {})
    bias = bool(sample_bias)

    # 1) 候选去重（duplicate_snapshot）
    deduped, duplicate_count = _dedupe_candidates(works)

    # 2) 自身样本 + 作品级可比性
    candidate_exclusions: dict[str, int] = {key: 0 for key in CANDIDATE_EXCLUSION_KEYS}
    candidate_exclusions["duplicate_snapshot"] = duplicate_count
    candidates: list[CohortWork] = []
    for work in deduped:
        if work.content_id in self_ids:
            candidate_exclusions["self_sample"] += 1
            continue
        reason = _work_level_exclusion(
            work,
            caliber_version=caliber_version,
            request_provider=request_provider,
            request_mode=request_mode,
            request_window=request_window,
            request_timezone=request_timezone,
        )
        if reason is not None:
            candidate_exclusions[reason] += 1
            continue
        candidates.append(work)

    # 逐指标独立剔除（作品级原因各指标相同；指标级原因逐指标累加）
    metric_results: list[MetricStats] = []
    pre_cap_counts: dict[str, int] = {}
    for metric in METRICS:
        exclusions: dict[str, int] = {key: 0 for key in PER_METRIC_EXCLUSION_KEYS}
        for key in (
            "duplicate_snapshot",
            "self_sample",
            "not_comparable_caliber",
            "not_comparable_provider",
            "not_comparable_window",
            "cross_timezone",
            "missing_author",
        ):
            exclusions[key] = candidate_exclusions[key]

        by_author: dict[str, list[tuple[Decimal, CohortWork]]] = {}
        pre_cap = 0
        for work in candidates:
            raw = work.values.get(metric)
            if raw is None or (isinstance(raw, str) and not raw.strip()):
                exclusions["missing_value"] += 1
                continue
            if work.estimated.get(metric, False):
                exclusions["estimated"] += 1
                continue
            value = comparable_value(
                raw if isinstance(raw, str) else str(raw), estimated=False
            )
            if value is None:
                exclusions["non_arithmetic"] += 1
                continue
            pre_cap += 1
            by_author.setdefault(work.author_key or "", []).append((value, work))
        pre_cap_counts[metric] = pre_cap

        kept: list[tuple[Decimal, CohortWork]] = []
        for group in by_author.values():
            if len(group) > MAX_WORKS_PER_AUTHOR:
                exclusions["author_cap"] += len(group) - MAX_WORKS_PER_AUTHOR
                ordered = sorted(group, key=lambda pair: (-pair[0], pair[1].content_id))
                kept.extend(ordered[:MAX_WORKS_PER_AUTHOR])
            else:
                kept.extend(group)

        values = [value for value, _ in kept]
        n_works = len(values)
        n_authors = len({work.author_key for _, work in kept if work.author_key})
        self_value = _to_decimal(self_map.get(metric))

        status_reason: str | None = None
        if self_value is None:
            status = "insufficient"
            status_reason = "self_missing"
        elif n_works < MIN_WORKS or n_authors < MIN_AUTHORS:
            status = "insufficient"
            if n_works < MIN_WORKS and n_authors < MIN_AUTHORS:
                status_reason = "below_min_works_and_authors"
            elif n_works < MIN_WORKS:
                status_reason = "below_min_works"
            else:
                status_reason = "below_min_authors"
        elif bias:
            status = "partial"
        else:
            status = "sufficient"

        if status == "insufficient":
            med = q1 = q3 = abs_diff = rel = None
        else:
            med = median(values)
            q1, q3 = quartiles(values)
            abs_diff = (self_value - med) if (self_value is not None and med is not None) else None
            rel = relative_change(self_value, med)
        metric_results.append(
            MetricStats(
                metric=metric,
                self_value=self_value,
                n_candidates=n_candidates,
                n_works=n_works,
                n_authors=n_authors,
                median=med,
                q1=q1,
                q3=q3,
                abs_diff=abs_diff,
                rel_change=rel,
                status=status,
                exclusions=exclusions,
                status_reason=status_reason,
            )
        )

    overall_status = summarize_status([ms.status for ms in metric_results], sample_bias=bias)

    # 代表指标（有效样本最多的那个，并列取 METRICS 顺序靠前）用于 sample 摘要
    rep = metric_results[0]
    for ms in metric_results[1:]:
        if ms.n_works > rep.n_works:
            rep = ms
    n_works_raw = pre_cap_counts.get(rep.metric, 0)

    limitations: list[str] = []

    def _add_limitation(text: str) -> None:
        if text and text not in limitations:
            limitations.append(text)

    if bias:
        _add_limitation(SAMPLE_BIAS_LIMITATION)

    # R5：observation_age 只是展示/限制标签，不控制取数窗口、不参与剔除
    obs_age = observation_age.strip() if isinstance(observation_age, str) and observation_age.strip() else "all"
    band_distribution = {band: int((age_bands or {}).get(band, 0) or 0) for band in AGE_BANDS}
    has_age_distribution = any(band_distribution.values())
    if obs_age != "all":
        _add_limitation(f"观察时长分档 {obs_age}：{OBSERVATION_AGE_LIMITATION}")
    elif has_age_distribution:
        parts = ", ".join(f"{band}={band_distribution[band]}" for band in AGE_BANDS)
        _add_limitation(f"样本观察时长分档（{OBSERVATION_AGE_LIMITATION}）：{parts}")
    elif observation_age is not None:
        _add_limitation(OBSERVATION_AGE_LIMITATION)

    interaction_rate, rate_limitations = _compute_interaction_rate(
        candidates, self_values=self_map, sample_bias=bias
    )
    for text in rate_limitations:
        _add_limitation(text)

    window_start_date, window_end_date = _sample_window_dates(
        request_window, request_timezone, deduped
    )
    sample = SampleSummary(
        n_works=rep.n_works,
        n_authors=rep.n_authors,
        n_works_raw=n_works_raw,
        window_start=window_start_date,
        window_end=window_end_date,
        timezone=request_timezone,
        source_label=HOT_SAMPLE_LABEL if bias else (source_label or DEFAULT_SOURCE_LABEL),
        sample_bias=bias,
        algorithm_version=ALGORITHM_VERSION,
        limitations=tuple(limitations),
        observation_age=obs_age,
        status=overall_status,
    )

    return BenchmarkStats(
        algorithm_version=ALGORITHM_VERSION,
        status=overall_status,
        metrics=metric_results,
        sample=sample,
        exclusions=candidate_exclusions,
        cohort_ref=cohort_ref,
        caliber_version=caliber_version,
        age_bands=band_distribution if age_bands is not None else {},
        interaction_rate=interaction_rate,
    )


# ---------------------------------------------------------------------------
# 可选：互动率（(likes+comments+shares)/views；缺失不补 0）
# ---------------------------------------------------------------------------


def _has_raw(work: CohortWork, key: str) -> bool:
    raw = work.values.get(key)
    if raw is None:
        return False
    if isinstance(raw, str) and not raw.strip():
        return False
    return True


def _rate(numerator: Decimal, denominator: Decimal) -> Decimal:
    return (numerator / denominator).quantize(_RATE_QUANT, rounding=ROUND_HALF_UP)


def _compute_interaction_rate(
    candidates: Sequence[CohortWork],
    *,
    self_values: Mapping[str, Any],
    sample_bias: bool,
) -> tuple[InteractionRate, list[str]]:
    """仅当自身与样本的 views 均存在且 >0、三项互动齐全时计算；缺失不补 0。"""

    def _unavailable(
        reason: str,
        *,
        self_rate: Decimal | None = None,
        sample_median: Decimal | None = None,
        q1: Decimal | None = None,
        q3: Decimal | None = None,
        n_works: int = 0,
        n_authors: int = 0,
    ) -> InteractionRate:
        return InteractionRate(
            formula=INTERACTION_FORMULA,
            available=False,
            reason=reason,
            self_rate=self_rate,
            sample_median_rate=sample_median,
            sample_q1=q1,
            sample_q3=q3,
            n_works=n_works,
            n_authors=n_authors,
            status="insufficient",
        )

    if not any(_has_raw(work, "views") for work in candidates):
        return _unavailable(VIEWS_MISSING_LIMITATION), [VIEWS_MISSING_LIMITATION]
    if not any(_has_raw(work, "comments") for work in candidates):
        return _unavailable(COMMENTS_MISSING_LIMITATION), [COMMENTS_MISSING_LIMITATION]

    self_rate: Decimal | None = None
    self_views = _to_decimal(self_values.get("views"))
    self_parts = [_to_decimal(self_values.get(m)) for m in METRICS]
    if self_views is not None and self_views > 0 and all(part is not None for part in self_parts):
        self_rate = _rate(sum((p for p in self_parts if p is not None), Decimal(0)), self_views)

    by_author: dict[str, list[tuple[Decimal, CohortWork]]] = {}
    for work in candidates:
        views = _work_metric_decimal(work, "views")
        if views is None or views <= 0:
            continue
        parts = [_work_metric_decimal(work, m) for m in METRICS]
        if any(part is None for part in parts):
            continue
        rate = _rate(sum((p for p in parts if p is not None), Decimal(0)), views)
        by_author.setdefault(work.author_key or "", []).append((rate, work))

    kept: list[tuple[Decimal, CohortWork]] = []
    for group in by_author.values():
        if len(group) > MAX_WORKS_PER_AUTHOR:
            ordered = sorted(group, key=lambda pair: (-pair[0], pair[1].content_id))
            kept.extend(ordered[:MAX_WORKS_PER_AUTHOR])
        else:
            kept.extend(group)
    rates = [rate for rate, _ in kept]
    n_works = len(rates)
    n_authors = len({work.author_key for _, work in kept if work.author_key})

    sample_median: Decimal | None = None
    q1: Decimal | None = None
    q3: Decimal | None = None
    if n_works >= MIN_WORKS and n_authors >= MIN_AUTHORS:
        sample_median = median(rates)
        q1, q3 = quartiles(rates)
    if sample_median is None:
        return (
            _unavailable(
                INTERACTION_RATE_INSUFFICIENT_LIMITATION,
                self_rate=self_rate,
                n_works=n_works,
                n_authors=n_authors,
            ),
            [INTERACTION_RATE_INSUFFICIENT_LIMITATION],
        )
    if self_rate is None:
        return (
            _unavailable(
                SELF_INTERACTION_INCOMPLETE,
                sample_median=sample_median,
                q1=q1,
                q3=q3,
                n_works=n_works,
                n_authors=n_authors,
            ),
            [SELF_INTERACTION_INCOMPLETE],
        )
    return (
        InteractionRate(
            formula=INTERACTION_FORMULA,
            available=True,
            reason=None,
            self_rate=self_rate,
            sample_median_rate=sample_median,
            sample_q1=q1,
            sample_q3=q3,
            n_works=n_works,
            n_authors=n_authors,
            status="partial" if sample_bias else "sufficient",
        ),
        [],
    )


# ---------------------------------------------------------------------------
# 快照 / 数字白名单 / 复算校验
# ---------------------------------------------------------------------------


def _window_iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _target_value(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return decimal_str(value)
    return str(value)


def _metric_snapshot(ms: MetricStats) -> dict[str, Any]:
    return {
        "metric": ms.metric,
        "self_value": decimal_str(ms.self_value),
        "median": decimal_str(ms.median),
        "q1": decimal_str(ms.q1),
        "q3": decimal_str(ms.q3),
        "abs_diff": decimal_str(ms.abs_diff),
        "rel_change": decimal_str(ms.rel_change),
        "n_works": ms.n_works,
        "n_authors": ms.n_authors,
        "n_candidates": ms.n_candidates,
        "status": ms.status,
        "status_reason": ms.status_reason,
        "exclusions": {key: int(value) for key, value in ms.exclusions.items()},
    }


def _interaction_snapshot(rate: InteractionRate | None) -> dict[str, Any] | None:
    if rate is None:
        return None
    return {
        "formula": rate.formula,
        "available": rate.available,
        "reason": rate.reason,
        "self_rate": decimal_str(rate.self_rate),
        "sample_median_rate": decimal_str(rate.sample_median_rate),
        "sample_q1": decimal_str(rate.sample_q1),
        "sample_q3": decimal_str(rate.sample_q3),
        "n_works": rate.n_works,
        "n_authors": rate.n_authors,
        "status": rate.status,
    }


def snapshot_from_stats(
    stats: BenchmarkStats,
    *,
    targets: Sequence[Mapping[str, Any]] = (),
    window: Mapping[str, Any] | None = None,
    evidence_ids: Sequence[str] = (),
) -> dict[str, Any]:
    """``BenchmarkStats`` → 固化进 ``insight_report.data_snapshot`` 的确定性 JSON。

    数值一律十进制字符串或 ``null``（避免 float 漂移）；固定键集，便于复算。
    """
    sample = stats.sample
    if window is None:
        window_dict: dict[str, Any] = sample.window
    else:
        window_dict = {
            "start": _window_iso(window.get("start")),
            "end": _window_iso(window.get("end")),
            "timezone": window.get("timezone", sample.timezone),
        }
    target_rows: list[dict[str, Any]] = []
    for target in (targets or stats.targets or ()):
        values = target.get("values") if isinstance(target, Mapping) else None
        value_map = values if isinstance(values, Mapping) else {}
        target_rows.append(
            {
                "content_id": str(target.get("content_id")) if target.get("content_id") is not None else None,
                "values": {metric: _target_value(value_map.get(metric)) for metric in METRICS},
            }
        )
    return {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "kind": SNAPSHOT_KIND,
        "algorithm_version": stats.algorithm_version,
        "cohort_ref": stats.cohort_ref,
        "caliber_version": stats.caliber_version,
        "status": stats.status,
        "window": window_dict,
        "targets": target_rows,
        "sample": {
            "n_works": sample.n_works,
            "n_authors": sample.n_authors,
            "n_works_raw": sample.n_works_raw,
            "source_label": sample.source_label,
            "sample_bias": sample.sample_bias,
            "limitations": list(sample.limitations),
            "observation_age": sample.observation_age,
        },
        "age_bands": {band: int(stats.age_bands.get(band, 0)) for band in AGE_BANDS}
        if stats.age_bands
        else {},
        "metrics": [_metric_snapshot(ms) for ms in stats.metrics],
        "interaction_rate": _interaction_snapshot(stats.interaction_rate),
        "exclusions": {key: int(value) for key, value in stats.exclusions.items()},
        "evidence_ids": [str(eid) for eid in (evidence_ids or ())],
    }


def _add_number(target: set[Decimal], value: Any) -> None:
    dec = _to_decimal(value)
    if dec is not None:
        target.add(dec)


def _add_date_numbers(target: set[Decimal], value: Any) -> None:
    parsed = _as_date(value)
    if parsed is None:
        return
    target.add(Decimal(parsed.year))
    target.add(Decimal(parsed.month))
    target.add(Decimal(parsed.day))


def allowed_numbers(stats: BenchmarkStats) -> set[Decimal]:
    """由 ``BenchmarkStats`` 派生数字白名单（模型输出只允许出现这些数字）。"""
    allowed: set[Decimal] = {Decimal(MIN_WORKS), Decimal(MIN_AUTHORS)}
    for ms in stats.metrics or ():
        for value in (ms.self_value, ms.median, ms.q1, ms.q3, ms.abs_diff, ms.rel_change):
            _add_number(allowed, value)
        if ms.rel_change is not None:
            _add_number(allowed, ms.rel_change * 100)
        for count in (ms.n_candidates, ms.n_works, ms.n_authors):
            _add_number(allowed, count)
        for value in (ms.exclusions or {}).values():
            _add_number(allowed, value)
    for value in (stats.exclusions or {}).values():
        _add_number(allowed, value)
    sample = stats.sample
    for count in (sample.n_works, sample.n_authors, sample.n_works_raw):
        _add_number(allowed, count)
    for value in (stats.age_bands or {}).values():
        _add_number(allowed, value)
    rate = stats.interaction_rate
    if rate is not None:
        for value in (rate.self_rate, rate.sample_median_rate, rate.sample_q1, rate.sample_q3):
            _add_number(allowed, value)
            if value is not None:
                _add_number(allowed, value * 100)
        _add_number(allowed, rate.n_works)
        _add_number(allowed, rate.n_authors)
    # 多 target：与 allowed_numbers_from_snapshot 的 targets 循环保持一致
    for target in stats.targets or ():
        values = target.get("values") if isinstance(target, Mapping) else None
        if isinstance(values, Mapping):
            for value in values.values():
                _add_number(allowed, value)
    _add_date_numbers(allowed, sample.window_start)
    _add_date_numbers(allowed, sample.window_end)
    return allowed


def allowed_numbers_from_snapshot(snapshot: Mapping[str, Any]) -> set[Decimal]:
    """从已固化的 snapshot dict 重建同一份白名单（纯函数，供 C2 worker 复算用）。"""
    allowed: set[Decimal] = {Decimal(MIN_WORKS), Decimal(MIN_AUTHORS)}
    if not isinstance(snapshot, Mapping):
        return allowed
    for entry in snapshot.get("metrics") or ():
        if not isinstance(entry, Mapping):
            continue
        for key in ("self_value", "median", "q1", "q3", "abs_diff", "rel_change"):
            _add_number(allowed, entry.get(key))
        rel = _to_decimal(entry.get("rel_change"))
        if rel is not None:
            _add_number(allowed, rel * 100)
        for key in ("n_candidates", "n_works", "n_authors"):
            _add_number(allowed, entry.get(key))
        exclusions = entry.get("exclusions")
        if isinstance(exclusions, Mapping):
            for value in exclusions.values():
                _add_number(allowed, value)
    top_exclusions = snapshot.get("exclusions")
    if isinstance(top_exclusions, Mapping):
        for value in top_exclusions.values():
            _add_number(allowed, value)
    sample = snapshot.get("sample")
    if isinstance(sample, Mapping):
        for key in ("n_works", "n_authors", "n_works_raw"):
            _add_number(allowed, sample.get(key))
    age_bands = snapshot.get("age_bands")
    if isinstance(age_bands, Mapping):
        for value in age_bands.values():
            _add_number(allowed, value)
    for target in snapshot.get("targets") or ():
        if not isinstance(target, Mapping):
            continue
        values = target.get("values")
        if isinstance(values, Mapping):
            for value in values.values():
                _add_number(allowed, value)
    window = snapshot.get("window")
    if isinstance(window, Mapping):
        _add_date_numbers(allowed, window.get("start"))
        _add_date_numbers(allowed, window.get("end"))
    rate = snapshot.get("interaction_rate")
    if isinstance(rate, Mapping):
        for key in ("self_rate", "sample_median_rate", "sample_q1", "sample_q3"):
            dec = _to_decimal(rate.get(key))
            if dec is not None:
                _add_number(allowed, dec)
                _add_number(allowed, dec * 100)
        for key in ("n_works", "n_authors"):
            _add_number(allowed, rate.get(key))
    return allowed


_ISO_DATE_RE = re.compile(
    r"(?<!\d)\d{4}-\d{2}-\d{2}"
    r"(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?"
    r"(?!\d)"
)
#: 独立时间（``12:30`` / ``23:59:59``）不参与数字复算（P2：避免抽出 12/30 误报）
_TIME_RE = re.compile(r"(?<!\d)\d{1,2}:\d{2}(?::\d{2})?(?!\d)")
_VERSION_RE = re.compile(r"(?<![A-Za-z0-9])[vV]\d+(?:\.\d+)*(?![A-Za-z0-9])")
_REF_RE = re.compile(r"(?<![A-Za-z0-9_])(?:mkt|obs|mev|mcall|rep|run|acc|accs|wsp|lib)_[A-Za-z0-9]+")
_THOUSANDS_RE = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
_NUMBER_RE = re.compile(r"(?<![\d.])[-+]?\d+(?:\.\d+)?%?")


def _strip_noise(text: str) -> str:
    """剥掉不应参与复算的数字来源：ISO 日期/时间、独立时刻、版本串、内部 ID、千分位。"""
    cleaned = _ISO_DATE_RE.sub(" ", text)
    cleaned = _TIME_RE.sub(" ", cleaned)
    cleaned = _VERSION_RE.sub(" ", cleaned)
    cleaned = _REF_RE.sub(" ", cleaned)
    previous = None
    while previous != cleaned:
        previous = cleaned
        cleaned = _THOUSANDS_RE.sub("", cleaned)
    return cleaned


def _number_allowed(value: Decimal, allowed: set[Decimal]) -> bool:
    if not allowed:
        return False
    try:
        rounded = value.quantize(_CENT, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        rounded = None
    for candidate in allowed:
        if abs(value - candidate) <= NUMBER_TOLERANCE:
            return True
        if rounded is not None:
            try:
                if candidate.quantize(_CENT, rounding=ROUND_HALF_UP) == rounded:
                    return True
            except InvalidOperation:
                continue
    return False


def verify_numbers(texts: Sequence[str], allowed: Iterable[Any]) -> list[str]:
    """复算校验：抽取文本里的数字 token，任一不在白名单（容差 0.05 或两位小数相等）→ 返回违规 token。

    先剥 ISO 日期/时间、独立时刻（``12:30``）、版本串（``v\\d+``）、内部引用 ID
    与千分位；``%`` 后缀按数值比较（白名单里 ``rel_change×100`` / 比率 ``×100``）。
    负数项同时按绝对值放行（如 ``rel_change=-0.5`` 允许模型写"下降 50%"，
    也允许带符号 ``-50%``/``+50%``）；数量级仍需在白名单内，捏造的 999 仍判违规。
    已知限制：中文量词（如"约 1.2 万"）不做换算，只抽到 ``1.2``——模型应引用
    快照里的原始十进制数值；确需量词时由上游把换算后的数字放进白名单。
    返回按出现顺序去重的违规 token。
    """
    allowed_set = {dec for dec in (_to_decimal(a) for a in (allowed or ())) if dec is not None}
    # 符号对称：正负号不改变数值是否来自快照（避免"下降 50%"被负向 rel_change 误杀）
    allowed_set |= {abs(dec) for dec in list(allowed_set)}
    allowed_set |= {-abs(dec) for dec in list(allowed_set)}
    violations: list[str] = []
    seen: set[str] = set()
    for text in texts or ():
        if text is None:
            continue
        cleaned = _strip_noise(str(text))
        for match in _NUMBER_RE.finditer(cleaned):
            token = match.group(0)
            number_text = token[:-1] if token.endswith("%") else token
            try:
                value = Decimal(number_text)
            except InvalidOperation:
                continue
            if not value.is_finite():
                continue
            if not _number_allowed(value, allowed_set):
                if token not in seen:
                    seen.add(token)
                    violations.append(token)
    return violations


__all__ = [
    "AGE_BANDS",
    "ALGORITHM_VERSION",
    "BenchmarkStats",
    "CANDIDATE_EXCLUSION_KEYS",
    "COMMENTS_MISSING_LIMITATION",
    "CohortWork",
    "DEFAULT_SOURCE_LABEL",
    "FOLLOWER_BANDS",
    "HOT_SAMPLE_LABEL",
    "INTERACTION_FORMULA",
    "InteractionRate",
    "MAX_WORKS_PER_AUTHOR",
    "METRICS",
    "MIN_AUTHORS",
    "MIN_WORKS",
    "MetricStats",
    "NUMBER_TOLERANCE",
    "OBSERVATION_AGE_LIMITATION",
    "OPTIONAL_METRICS",
    "PER_METRIC_EXCLUSION_KEYS",
    "SAMPLE_BIAS_LIMITATION",
    "SNAPSHOT_KIND",
    "SNAPSHOT_SCHEMA_VERSION",
    "SampleSummary",
    "VIEWS_MISSING_LIMITATION",
    "age_band",
    "allowed_numbers",
    "allowed_numbers_from_snapshot",
    "compute_stats",
    "decimal_str",
    "follower_band",
    "median",
    "quartiles",
    "relative_change",
    "snapshot_from_stats",
    "summarize_status",
    "verify_numbers",
]
