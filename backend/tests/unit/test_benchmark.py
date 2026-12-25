"""W4 确定性对标引擎单测（`62` §5 B1/B2；任务卡 C1）。

覆盖：
- B1：``[2,4,6,8]`` 中位数 5、四分位 (3,7)、自身 10 相对差 +100%；4 条样本门槛拦截；
- B2：零分母只给绝对差、缺失不补 0、真实 0 参与、跨时区/窗口不可比、重复快照留最新、
  估算剔除、偏样本封顶 partial 且无分位/排名字段、数字复算（捏造 999 报违规）、
  author_cap 单作者只留 1 条且 n_works_raw 记录截断前；
- 非偏样本 30 条/30 作者 → sufficient；快照 ↔ 白名单往返一致；
- 自身观测（快照不相加 / 逐日求和 / 父窗口不可比 / 非自然来源）、
  MarketContent → CohortWork、R5 observation_age 标签、0 点报价校验。
"""

from __future__ import annotations

from dataclasses import fields as dataclass_fields
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
import json

import pytest

from sparkrise.modules.insight.application.queries import benchmark as app_bm
from sparkrise.modules.insight.contracts.market.content import MarketContent
from sparkrise.modules.insight.contracts.market.creator import MarketCreator
from sparkrise.modules.insight.contracts.market.metrics import MarketMetricItem, MarketMetrics
from sparkrise.modules.insight.domain.rules import benchmark as bm

CALIBER = "chanmama-video-interaction-v1"
WIN_DS = date(2026, 12, 1)
WIN_DE = date(2026, 12, 7)
TZ = "Asia/Shanghai"
WS = datetime(2026, 11, 30, 16, 0, tzinfo=UTC)  # 2026-12-01 00:00:00 +08
WE = datetime(2026, 12, 7, 15, 59, 59, tzinfo=UTC)  # 2026-12-07 23:59:59 +08
OBS = datetime(2026, 12, 8, 1, 0, tzinfo=UTC)
# 自有观测的窗口按 UTC 日期比较（仓储读出的 window_start/window_end 为 UTC）
OBS_WS = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
OBS_WE = datetime(2026, 12, 7, 23, 59, 59, tzinfo=UTC)
COHORT_REF = "mkt_0123456789abcdef01234567"


def _dec(value):
    return None if value is None else Decimal(str(value))


def make_work(index: int, *, likes="5", comments="1", shares="1", views=None, author=None, **overrides):
    values = {"likes": likes, "comments": comments, "shares": shares}
    if views is not None:
        values["views"] = views
    data = dict(
        content_id=f"c{index:03d}",
        author_key=author if author is not None else f"author-{index}",
        published_at=datetime(2026, 12, 5, 0, 0, tzinfo=UTC),
        followers=1000 + index,
        values=values,
        estimated={},
        caliber_version=CALIBER,
        provider="chanmama",
        mode="snapshot",
        window_start=WS,
        window_end=WE,
        observed_at=OBS,
        limitations=(),
        platform="douyin",
        timezone=TZ,
    )
    data.update(overrides)
    return bm.CohortWork(**data)


def make_cohort(count=30, **kwargs):
    return [make_work(i, **kwargs) for i in range(count)]


def run_stats(cohort, *, self_values=None, **overrides):
    params = dict(
        self_values=(
            self_values
            if self_values is not None
            else {"likes": Decimal(10), "comments": Decimal(2), "shares": Decimal(2)}
        ),
        self_content_ids=(),
        cohort_ref=COHORT_REF,
        caliber_version=CALIBER,
        source_label="样本参考",
        sample_bias=False,
        request_window=(WIN_DS, WIN_DE),
        request_timezone=TZ,
        request_mode="snapshot",
        request_provider="chanmama",
    )
    params.update(overrides)
    return bm.compute_stats(cohort, **params)


def metric_stats(stats, name):
    return next(ms for ms in stats.metrics if ms.metric == name)


def metric_item(raw, *, mode="snapshot", caliber=CALIBER):
    if raw is None:
        return None
    return MarketMetricItem(
        value=raw,
        unit="count",
        definition="",
        window="",
        mode=mode,
        estimated=False,
        caliber_version=caliber,
    )


def make_content(index: int, *, likes="5", comments="1", shares="1", views=None, limitations=None, creator_id=None):
    metrics = MarketMetrics(
        likes=metric_item(likes),
        comments=metric_item(comments),
        shares=metric_item(shares),
        views=metric_item(views),
    )
    return MarketContent(
        platform="douyin",
        provider="chanmama",
        provider_version="chanmama-skill-v1.3",
        content_id=f"700000000000000{index:04d}",
        title=f"视频 {index}",
        creator=MarketCreator(
            creator_id=creator_id if creator_id is not None else f"creator_{index}",
            display_name=f"作者{index}",
            follower_count=1000 + index,
        ),
        published_at=datetime(2026, 12, 5, 0, 0, tzinfo=UTC),
        observed_at=None,
        metrics=metrics,
        limitations=list(limitations) if limitations is not None else [],
    )


def make_bundle(content_id="own-1", *, likes=10, comments=2, shares=2, views=None):
    values = {
        "likes": _dec(likes),
        "comments": _dec(comments),
        "shares": _dec(shares),
        "views": _dec(views),
    }
    return app_bm.SelfBundle(
        content_id=content_id,
        values=values,
        target_values={m: bm.decimal_str(values[m]) for m in bm.METRICS},
        exclusions={},
        window_start=WIN_DS,
        window_end=WIN_DE,
    )


def run_evaluate(items, bundles, **overrides):
    params = dict(
        cohort_ref=COHORT_REF,
        cohort_items=items,
        self_bundles=bundles,
        window_start=WIN_DS,
        window_end=WIN_DE,
        caliber_version=CALIBER,
        timezone=TZ,
        provider="chanmama",
        mode="snapshot",
        evidence_ids=["mev_test_1"],
    )
    params.update(overrides)
    return app_bm.evaluate_industry_benchmark(**params)


# ---------------------------------------------------------------------------
# B1：算术与门槛
# ---------------------------------------------------------------------------


class TestB1Arithmetic:
    def test_constants_and_bands_match_contract(self):
        assert bm.ALGORITHM_VERSION == "benchmark-median-iqr-v1"
        assert (bm.MIN_WORKS, bm.MIN_AUTHORS, bm.MAX_WORKS_PER_AUTHOR) == (30, 10, 1)
        assert bm.METRICS == ("likes", "comments", "shares")
        assert bm.FOLLOWER_BANDS == ("lt1k", "1k-5k", "5k-1w", "1w-5w", "5w-10w", "gt10w")
        assert bm.AGE_BANDS == ("le3d", "4-7d", "8-14d", "15-30d", "gt30d")
        assert bm.follower_band(None) is None
        assert bm.follower_band(999) == "lt1k"
        assert bm.follower_band(1000) == "1k-5k"
        assert bm.follower_band(4999) == "1k-5k"
        assert bm.follower_band(5000) == "5k-1w"
        assert bm.follower_band(10000) == "1w-5w"
        assert bm.follower_band(50000) == "5w-10w"
        assert bm.follower_band(100000) == "5w-10w"
        assert bm.follower_band(100001) == "gt10w"

    def test_median_even_odd_and_empty(self):
        assert bm.median([2, 4, 6, 8]) == 5
        assert bm.median([2, 4, 6]) == 4
        assert bm.median([]) is None
        assert bm.median([None, None]) is None

    def test_quartiles_tukey_hinges(self):
        assert bm.quartiles([2, 4, 6, 8]) == (3, 7)
        assert bm.quartiles([1, 2, 3, 4, 5]) == (2, 4)
        assert bm.quartiles([]) == (None, None)
        assert bm.quartiles([7]) == (7, 7)

    def test_relative_change_quantized(self):
        assert bm.relative_change(10, 5) == 1
        assert bm.relative_change(10, 5) * 100 == Decimal("100")
        assert bm.relative_change(Decimal("7"), Decimal("3")) == Decimal("1.3333")
        assert bm.relative_change(10, 0) is None
        assert bm.relative_change(10, None) is None
        assert bm.relative_change(None, 5) is None

    def test_four_works_hit_threshold_guard(self):
        stats = run_stats(make_cohort(4))
        assert stats.status == "insufficient"
        assert stats.sample.n_works == 4
        for ms in stats.metrics:
            assert ms.status == "insufficient"
            assert ms.status_reason == "below_min_works_and_authors"
            assert ms.median is None and ms.q1 is None and ms.q3 is None
            assert ms.abs_diff is None and ms.rel_change is None
        assert set(metric_stats(stats, "likes").exclusions) == set(bm.PER_METRIC_EXCLUSION_KEYS)


# ---------------------------------------------------------------------------
# B2：逐条规则
# ---------------------------------------------------------------------------


class TestB2Rules:
    def test_zero_denominator_keeps_abs_diff_only(self):
        stats = run_stats(
            make_cohort(30, likes="0"),
            self_values={"likes": Decimal(7), "comments": Decimal(1), "shares": Decimal(1)},
        )
        assert stats.status == "sufficient"
        likes = metric_stats(stats, "likes")
        assert likes.median == 0
        assert likes.rel_change is None  # 零分母 → 只给绝对差
        assert likes.abs_diff == 7
        allowed = bm.allowed_numbers(stats)
        assert bm.verify_numbers(["中位数为 0，绝对差 +7"], allowed) == []

    def test_missing_value_is_not_zero_filled(self):
        cohort = [make_work(i, likes="4" if i < 20 else None) for i in range(30)]
        stats = run_stats(cohort, self_values={"likes": Decimal(4), "comments": Decimal(1), "shares": Decimal(1)})
        likes = metric_stats(stats, "likes")
        assert likes.exclusions["missing_value"] == 10
        assert likes.n_works == 20
        assert likes.status == "insufficient"
        assert likes.median is None
        # comments/shares 达标，likes 不达标 → 整体 partial（不是 sufficient）
        assert stats.status == "partial"

    def test_real_zero_participates(self):
        cohort = [make_work(i, likes="0" if i < 15 else "10") for i in range(30)]
        stats = run_stats(cohort, self_values={"likes": Decimal(10), "comments": Decimal(1), "shares": Decimal(1)})
        likes = metric_stats(stats, "likes")
        assert likes.exclusions["missing_value"] == 0
        assert likes.status == "sufficient"
        assert likes.median == 5
        assert likes.q1 == 0 and likes.q3 == 10
        assert likes.rel_change == 1

    def test_incomparable_works_excluded_with_reason(self):
        cohort = make_cohort(34)
        cohort[30] = make_work(30, timezone="UTC")
        cohort[31] = make_work(31, window_start=WS - timedelta(days=1))
        cohort[32] = make_work(32, provider="other_provider")
        cohort[33] = make_work(33, caliber_version="other-caliber")
        stats = run_stats(cohort)
        likes = metric_stats(stats, "likes")
        assert likes.exclusions["cross_timezone"] == 1
        assert likes.exclusions["not_comparable_window"] == 1
        assert likes.exclusions["not_comparable_provider"] == 1
        assert likes.exclusions["not_comparable_caliber"] == 1
        assert likes.n_works == 30
        assert likes.status == "sufficient"
        assert stats.exclusions["cross_timezone"] == 1
        assert stats.exclusions["not_comparable_window"] == 1

    def test_mode_mismatch_is_not_comparable_window(self):
        cohort = make_cohort(31)
        cohort[30] = make_work(30, mode="increment")
        stats = run_stats(cohort)
        likes = metric_stats(stats, "likes")
        assert likes.exclusions["not_comparable_window"] == 1
        assert likes.n_works == 30

    def test_duplicate_snapshot_keeps_latest_observed_at(self):
        older = make_work(
            999, content_id="dup", likes=None, observed_at=OBS - timedelta(hours=1)
        )
        newer = make_work(999, content_id="dup", likes="5", observed_at=OBS)
        for pair in ([older, newer], [newer, older]):
            cohort = make_cohort(29, likes="1") + pair
            stats = run_stats(cohort)
            likes = metric_stats(stats, "likes")
            assert likes.n_candidates == 31
            assert likes.exclusions["duplicate_snapshot"] == 1
            assert likes.exclusions["missing_value"] == 0
            assert likes.n_works == 30
            assert likes.status == "sufficient"

    def test_estimated_excluded(self):
        cohort = make_cohort(35)
        for i in range(30, 35):
            cohort[i] = make_work(i, estimated={"likes": True})
        stats = run_stats(cohort)
        likes = metric_stats(stats, "likes")
        assert likes.exclusions["estimated"] == 5
        assert likes.n_works == 30
        assert likes.status == "sufficient"

        small = make_cohort(30)
        for i in range(10):
            small[i] = make_work(i, estimated={"likes": True})
        small_stats = run_stats(small)
        assert metric_stats(small_stats, "likes").n_works == 20
        assert metric_stats(small_stats, "likes").status == "insufficient"

    def test_sample_bias_caps_partial_and_has_no_percentile_fields(self):
        stats = run_stats(make_cohort(30), sample_bias=True)
        assert stats.status == "partial"
        assert stats.sample.sample_bias is True
        assert stats.sample.source_label == bm.HOT_SAMPLE_LABEL == "热门样本参考（非行业全量）"
        assert bm.SAMPLE_BIAS_LIMITATION in stats.sample.limitations
        for ms in stats.metrics:
            assert ms.status == "partial"
            assert ms.median is not None  # 统计仍给，只是封顶 partial
        assert metric_stats(stats, "likes").median == 5
        # 结构上没有 percentile/rank/排名/百分位 字段
        for dc in (bm.SampleSummary, bm.MetricStats, bm.BenchmarkStats):
            for f in dataclass_fields(dc):
                assert not any(bad in f.name.lower() for bad in ("percentile", "rank", "pct"))
        snapshot = bm.snapshot_from_stats(stats)
        dumped = json.dumps(snapshot, ensure_ascii=False)
        for bad in ("percentile", "percentile", "ranking", "百分位", "行业排名"):
            assert bad not in dumped
        assert "rank" not in dumped.lower()

    def test_author_cap_keeps_highest_and_records_raw_count(self):
        single_author = [make_work(i, author="same", likes=str(i + 1)) for i in range(5)]
        stats = run_stats(single_author)
        likes = metric_stats(stats, "likes")
        assert likes.n_works == 1
        assert likes.n_authors == 1
        assert likes.exclusions["author_cap"] == 4
        assert likes.status == "insufficient"
        assert stats.sample.n_works_raw == 5

        # 30 条：14×"1"、14×"9"，两位作者各有 "2" 与 "8" → 只留 "8" → 中位数 8（若留低位则中位数 2）
        cohort = [make_work(i, likes="1") for i in range(14)]
        cohort += [make_work(14 + i, likes="9") for i in range(14)]
        cohort.append(make_work(28, author="cap-a", likes="2"))
        cohort.append(make_work(29, author="cap-a", likes="8"))
        cohort.append(make_work(30, author="cap-b", likes="2"))
        cohort.append(make_work(31, author="cap-b", likes="8"))
        capped = run_stats(cohort)
        capped_likes = metric_stats(capped, "likes")
        assert capped_likes.exclusions["author_cap"] == 2
        assert capped_likes.n_works == 30
        assert capped_likes.median == 8

    def test_thresholds_sufficient_for_unbiased_sample(self):
        stats = run_stats(make_cohort(30))
        assert stats.status == "sufficient"
        assert stats.sample.status == "sufficient"
        assert stats.sample.sample_bias is False
        assert stats.sample.source_label == "样本参考"
        assert bm.SAMPLE_BIAS_LIMITATION not in stats.sample.limitations
        for ms in stats.metrics:
            assert ms.status == "sufficient"
            assert ms.status_reason is None
            assert ms.n_works == 30 and ms.n_authors == 30
            assert ms.median is not None
        assert metric_stats(stats, "likes").median == 5
        assert metric_stats(stats, "comments").median == 1
        likes = metric_stats(stats, "likes")
        assert (likes.self_value, likes.median, likes.q1, likes.q3) == (10, 5, 5, 5)
        assert likes.abs_diff == 5
        assert likes.rel_change == 1  # 展示 +100.0%

    def test_self_missing_makes_only_that_metric_insufficient(self):
        stats = run_stats(
            make_cohort(30),
            self_values={"likes": Decimal(10), "comments": None, "shares": Decimal(2)},
        )
        comments = metric_stats(stats, "comments")
        assert comments.status == "insufficient"
        assert comments.status_reason == "self_missing"
        assert comments.median is None and comments.rel_change is None
        assert metric_stats(stats, "likes").status == "sufficient"
        assert stats.status == "partial"

    def test_self_sample_never_counted(self):
        cohort = make_cohort(30, likes="1")
        cohort[0] = make_work(0, content_id="own-1", likes="1")
        stats = run_stats(cohort, self_content_ids=("own-1",))
        likes = metric_stats(stats, "likes")
        assert likes.exclusions["self_sample"] == 1
        assert likes.n_works == 29
        assert likes.status == "insufficient"
        assert stats.exclusions["self_sample"] == 1

    def test_verify_numbers_rejects_fabricated_and_accepts_snapshot_numbers(self):
        stats = run_stats(make_cohort(30))
        allowed = bm.allowed_numbers(stats)
        assert bm.verify_numbers(["中位数 999"], allowed) == ["999"]
        assert bm.verify_numbers(["提升 999%"], allowed) == ["999%"]
        assert bm.verify_numbers(["中位数 5，相对差 +100%"], allowed) == []
        assert bm.verify_numbers(["有效作品 30 条，作者 30 位，相对差 +100.0%"], allowed) == []
        # ISO 日期 / 版本串 / 千分位 不误报
        assert bm.verify_numbers(["窗口 2026-12-01~2026-12-07，口径 v1"], allowed) == []
        assert bm.verify_numbers(["共 1,234 条"], allowed) == ["1234"]
        assert bm.verify_numbers(["共 1,234 条"], allowed | {Decimal(1234)}) == []

    def test_verify_numbers_accepts_negative_wording_and_strips_time(self):
        """P1-2：负向表述（"下降 50%"无负号）不被误杀；独立时刻不误抽。"""
        stats = run_stats(
            make_cohort(30),
            self_values={
                "likes": Decimal("2.5"),
                "comments": Decimal(2),
                "shares": Decimal(2),
            },
        )
        likes = metric_stats(stats, "likes")
        assert likes.rel_change == Decimal("-0.5")
        allowed = bm.allowed_numbers(stats)
        assert bm.verify_numbers(["较样本中位数下降 50%"], allowed) == []
        assert bm.verify_numbers(
            ["较样本中位数下降 50%"], {Decimal("-0.5"), Decimal("-50")}
        ) == []
        assert bm.verify_numbers(["中位数 999"], allowed) == ["999"]
        # P2：独立时刻（12:30 / 23:59:59）不当作数字 token
        assert bm.verify_numbers(["触发时间 12:30"], allowed) == []
        assert bm.verify_numbers(["23:59:59 触发"], allowed) == []


# ---------------------------------------------------------------------------
# 快照 / 白名单往返 / 复算
# ---------------------------------------------------------------------------


class TestSnapshotAndAllowed:
    def test_allowed_numbers_roundtrip_through_snapshot(self):
        stats = run_stats(make_cohort(30))
        snapshot = bm.snapshot_from_stats(
            stats,
            targets=[{"content_id": "own-1", "values": {"likes": "10", "comments": "2", "shares": "2"}}],
            window={"start": WIN_DS, "end": WIN_DE, "timezone": TZ},
            evidence_ids=["mev_1"],
        )
        assert bm.allowed_numbers_from_snapshot(snapshot) == bm.allowed_numbers(stats)

    def test_allowed_numbers_multitarget_roundtrip(self):
        """多 target：stats 白名单与 snapshot 白名单必须相等，不误报其它 target 值。"""
        items = [make_content(i) for i in range(30)]
        bundles = [
            make_bundle("own-1"),
            make_bundle("own-2", likes=4242, comments=3, shares=4),
        ]
        stats, snapshot = run_evaluate(items, bundles)
        assert bm.allowed_numbers_from_snapshot(snapshot) == bm.allowed_numbers(stats)
        assert Decimal(4242) in bm.allowed_numbers(stats)
        assert app_bm.verify_snapshot_numbers(snapshot, ["目标二点赞 4242"]) == []
        assert app_bm.verify_report_explanation(
            stats=stats, conclusion="目标二点赞 4242", evidence=None
        ) == []
        assert bm.verify_numbers(["目标二点赞 9999"], bm.allowed_numbers(stats)) == ["9999"]

    def test_roundtrip_with_interaction_rate(self):
        cohort = make_cohort(
            30, likes="5", comments="1", shares="1", views="100"
        )
        stats = run_stats(
            cohort,
            self_values={
                "likes": Decimal(10),
                "comments": Decimal(2),
                "shares": Decimal(2),
                "views": Decimal(100),
            },
        )
        rate = stats.interaction_rate
        assert rate is not None and rate.available is True
        assert rate.self_rate == Decimal("0.140000")
        assert rate.sample_median_rate == Decimal("0.070000")
        snapshot = bm.snapshot_from_stats(
            stats,
            targets=[{"content_id": "own-1", "values": {"likes": "10", "comments": "2", "shares": "2"}}],
            window={"start": WIN_DS, "end": WIN_DE, "timezone": TZ},
        )
        assert bm.allowed_numbers_from_snapshot(snapshot) == bm.allowed_numbers(stats)

    def test_missing_comments_blocks_interaction_rate_without_zero_fill(self):
        cohort = make_cohort(30, likes="5", comments=None, shares="1", views="100")
        stats = run_stats(
            cohort,
            self_values={
                "likes": Decimal(10),
                "comments": None,
                "shares": Decimal(2),
                "views": Decimal(100),
            },
        )
        assert bm.COMMENTS_MISSING_LIMITATION in stats.sample.limitations
        assert stats.interaction_rate is not None
        assert stats.interaction_rate.available is False
        assert stats.interaction_rate.self_rate is None

    def test_missing_views_blocks_interaction_rate(self):
        stats = run_stats(make_cohort(30))
        assert bm.VIEWS_MISSING_LIMITATION in stats.sample.limitations
        assert stats.interaction_rate is not None and stats.interaction_rate.available is False


# ---------------------------------------------------------------------------
# R5：observation_age 分档（标签，不参与剔除）
# ---------------------------------------------------------------------------


class TestObservationAge:
    def test_age_band_boundaries(self):
        as_of = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
        assert bm.age_band(datetime(2026, 12, 5, 0, 0, tzinfo=UTC), as_of) == "le3d"
        assert bm.age_band(datetime(2026, 11, 29, 0, 0, tzinfo=UTC), as_of) == "8-14d"
        assert bm.age_band(datetime(2026, 11, 15, 0, 0, tzinfo=UTC), as_of) == "15-30d"
        assert bm.age_band(datetime(2026, 10, 1, 0, 0, tzinfo=UTC), as_of) == "gt30d"
        assert bm.age_band(None, as_of) is None

    def test_distribution_and_label_only_limitation(self):
        as_of = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
        published = [
            None,
            datetime(2026, 12, 5, tzinfo=UTC),
            datetime(2026, 12, 3, tzinfo=UTC),
            datetime(2026, 11, 20, tzinfo=UTC),
        ]
        dist = app_bm.age_band_distribution(published, as_of)
        assert set(dist) == set(bm.AGE_BANDS)
        assert dist["le3d"] == 1 and dist["4-7d"] == 1 and dist["15-30d"] == 1 and dist["gt30d"] == 0

        baseline = run_stats(make_cohort(30))
        tagged = run_stats(
            make_cohort(30),
            age_bands=dist,
            observation_age="le3d",
        )
        assert bm.OBSERVATION_AGE_LIMITATION in " ".join(tagged.sample.limitations)
        assert tagged.sample.observation_age == "le3d"
        assert tagged.age_bands == dist
        # R5：不参与剔除、不影响统计
        assert tagged.status == baseline.status == "sufficient"
        assert metric_stats(tagged, "likes").median == metric_stats(baseline, "likes").median
        assert metric_stats(tagged, "likes").exclusions == metric_stats(baseline, "likes").exclusions

        all_tag = run_stats(make_cohort(30), age_bands=dist, observation_age="all")
        assert "样本观察时长分档" in " ".join(all_tag.sample.limitations)
        assert bm.OBSERVATION_AGE_LIMITATION in " ".join(all_tag.sample.limitations)


# ---------------------------------------------------------------------------
# 自身观测 / MarketContent 转换 / 总入口
# ---------------------------------------------------------------------------


def build_self(rows):
    return app_bm.build_self_values(
        rows, content_id="own-1", date_from=WIN_DS, date_to=WIN_DE, caliber_version=CALIBER
    )


def _obs(day: date, *, likes=10, comments=1, shares=1, window_start=None, window_end=None, **overrides):
    data = {
        "content_id": "own-1",
        "data_source": "manual_csv",
        "metric_date": day,
        "window_start": window_start or datetime(day.year, day.month, day.day, tzinfo=UTC),
        "window_end": window_end or datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=UTC),
        "caliber_version": CALIBER,
        "counts": {"likes": likes, "comments": comments, "shares": shares},
    }
    data.update(overrides)
    return data


class TestSelfValues:
    def test_snapshot_whole_window_takes_latest_not_summed(self):
        rows = [
            _obs(date(2026, 12, 1), likes=100, window_start=OBS_WS, window_end=OBS_WE),
            _obs(date(2026, 12, 2), likes=250, window_start=OBS_WS, window_end=OBS_WE),
        ]
        bundle = build_self(rows)
        assert bundle.values["likes"] == 250  # 快照不相加
        assert bundle.target_values["likes"] == "250"
        assert bundle.exclusions["window_shape_mixed"] == 0

    def test_daily_increment_rows_are_summed(self):
        rows = [_obs(date(2026, 12, d), likes=10 * d, comments=None) for d in (1, 2, 3)]
        bundle = build_self(rows)
        assert bundle.values["likes"] == Decimal(60)
        assert bundle.values["comments"] is None  # 未提供不补 0

    def test_filters_non_natural_wrong_caliber_and_parent_window(self):
        rows = [
            _obs(date(2026, 12, 2), data_source="rpa_scrape"),
            _obs(date(2026, 12, 2), caliber_version="other-caliber"),
            _obs(date(2026, 12, 2), content_id="other-content"),
            _obs(
                date(2026, 11, 20),
                window_start=datetime(2026, 11, 1, tzinfo=UTC),
                window_end=datetime(2026, 11, 30, 23, 59, 59, tzinfo=UTC),
            ),
            _obs(
                date(2026, 12, 2),
                counts={"likes": "1w-5w", "like_count": 12, "digg_count": 99},
                window_start=OBS_WS,
                window_end=OBS_WE,
            ),
        ]
        bundle = build_self(rows)
        assert bundle.exclusions["non_natural_source"] == 1
        assert bundle.exclusions["not_comparable_caliber"] == 1
        assert bundle.exclusions["other_content"] == 1
        assert bundle.exclusions["own_window_not_comparable"] == 1
        assert bundle.values["likes"] == Decimal(12)  # 别名按优先级取第一个可转 Decimal 的键
        assert bundle.target_values["likes"] == "12"

    def test_only_parent_window_rows_yields_none(self):
        rows = [
            _obs(
                date(2026, 11, 20),
                window_start=datetime(2026, 11, 1, tzinfo=UTC),
                window_end=datetime(2026, 11, 30, 23, 59, 59, tzinfo=UTC),
            )
        ]
        bundle = build_self(rows)
        assert bundle.exclusions["own_window_not_comparable"] == 1
        assert bundle.values["likes"] is None
        assert bundle.target_values["likes"] is None

    def test_real_zero_is_preserved(self):
        rows = [_obs(date(2026, 12, 2), likes=0, window_start=OBS_WS, window_end=OBS_WE)]
        bundle = build_self(rows)
        assert bundle.values["likes"] == Decimal(0)
        assert bundle.target_values["likes"] == "0"


class TestCohortAndEvaluate:
    def test_build_cohort_works_maps_market_content(self):
        item = make_content(1, likes="12", comments="3", shares="4", views="100", limitations=["热门样本参考（非行业全量）"])
        item_without_id = make_content(
            2,
            creator_id=None,
        )
        item_without_id.creator = MarketCreator(creator_id=None, display_name="  张  三 ", follower_count=88)
        works = app_bm.build_cohort_works(
            [item, item_without_id],
            request_window=(WIN_DS, WIN_DE),
            request_tz=TZ,
            caliber_version=CALIBER,
        )
        first, second = works
        assert first.content_id == item.content_id and first.platform == "douyin"
        assert first.window_start == WS and first.window_end == WE
        assert first.timezone == TZ and first.caliber_version == CALIBER
        assert first.mode == "snapshot"
        assert first.values["likes"] == "12" and first.values["views"] == "100"
        assert first.estimated["likes"] is False
        assert first.author_key == "creator_1" and first.followers == 1001
        assert first.observed_at == WE  # MarketContent 无 observed_at → 用窗口末兜底
        assert second.author_key == "张 三"

        assert app_bm.detect_sample_bias([item]) is True
        assert app_bm.detect_sample_bias([make_content(3)]) is False
        assert app_bm.detect_sample_bias([make_content(3)], capability="get_ranking") is True

    def test_evaluate_biased_hot_sample_flow(self):
        items = [make_content(i, limitations=["热门样本参考（非行业全量）"]) for i in range(30)]
        stats, snapshot = run_evaluate(
            items, [make_bundle()], capability="get_ranking", evidence_ids=["mev_a", "mev_b"]
        )
        assert stats.status == "partial"
        assert snapshot["schema_version"] == 32
        assert snapshot["kind"] == "industry_benchmark"
        assert snapshot["algorithm_version"] == bm.ALGORITHM_VERSION
        assert snapshot["status"] == "partial"
        assert snapshot["cohort_ref"] == COHORT_REF
        assert snapshot["window"] == {"start": "2026-12-01", "end": "2026-12-07", "timezone": TZ}
        assert snapshot["evidence_ids"] == ["mev_a", "mev_b"]
        assert snapshot["sample"]["source_label"] == bm.HOT_SAMPLE_LABEL
        assert snapshot["sample"]["sample_bias"] is True
        assert bm.SAMPLE_BIAS_LIMITATION in snapshot["sample"]["limitations"]
        likes = next(m for m in snapshot["metrics"] if m["metric"] == "likes")
        assert likes["self_value"] == "10"
        assert likes["median"] == "5"
        assert likes["q1"] == "5" and likes["q3"] == "5"
        assert likes["abs_diff"] == "5"
        assert likes["rel_change"] == "1"
        assert likes["n_works"] == 30 and likes["n_authors"] == 30
        assert likes["status"] == "partial"
        assert snapshot["targets"] == [
            {"content_id": "own-1", "values": {"likes": "10", "comments": "2", "shares": "2"}}
        ]
        assert "rank" not in json.dumps(snapshot, ensure_ascii=False).lower()

        detail = app_bm.build_detail(
            stats=stats, snapshot=snapshot, evidence_refs=[{"evidence_id": "mev_a"}]
        )
        assert detail["cohort_ref"] == COHORT_REF
        assert detail["sample_summary"]["sample_bias"] is True
        assert detail["evidence_refs"] == [{"evidence_id": "mev_a"}]
        assert set(detail["age_bands"]) == set(bm.AGE_BANDS)
        assert detail["age_bands"]["le3d"] == 30

    def test_evaluate_unbiased_sufficient_and_verification(self):
        items = [make_content(i) for i in range(30)]
        stats, snapshot = run_evaluate(items, [make_bundle()])
        assert stats.status == "sufficient"
        assert snapshot["status"] == "sufficient"
        assert bm.allowed_numbers_from_snapshot(snapshot) == bm.allowed_numbers(stats)
        assert app_bm.verify_report_explanation(
            stats=stats,
            conclusion="样本中位数 5，本人 10，相对差 +100%",
            evidence=[{"metric": "likes", "value": "5"}],
        ) == []
        violations = app_bm.verify_report_explanation(
            stats=stats,
            conclusion="样本中位数 5",
            evidence=[{"metric": "likes", "value": "999", "comparison": "提升 999%"}],
        )
        assert violations == ["999", "999%"]
        assert app_bm.verify_report_explanation(stats=stats, conclusion="提升 888%", evidence=None) == ["888%"]
        assert app_bm.verify_snapshot_numbers(snapshot, ["中位数 5，相对差 +100%"]) == []
        assert app_bm.verify_snapshot_numbers(snapshot, ["中位数 999"]) == ["999"]

    def test_evaluate_excludes_self_target_from_cohort(self):
        items = [make_content(i) for i in range(29)]
        items.append(make_content(99, creator_id="creator_0"))
        items[-1].content_id = "own-1"
        stats, _ = run_evaluate(items, [make_bundle("own-1")])
        assert stats.exclusions["self_sample"] == 1
        assert metric_stats(stats, "likes").n_works == 29
        assert stats.status == "insufficient"

    def test_evaluate_missing_views_records_limitation(self):
        items = [make_content(i) for i in range(30)]
        stats, snapshot = run_evaluate(items, [make_bundle()])
        assert bm.VIEWS_MISSING_LIMITATION in stats.sample.limitations
        assert snapshot["interaction_rate"]["available"] is False


class TestValidatePointsQuote:
    def test_zero_point_quotes_pass(self):
        app_bm.validate_points_quote(
            {"quote_id": "insight.industry_benchmark", "action": "insight.industry_benchmark", "cost_points": 0}
        )
        app_bm.validate_points_quote({"pricing_policy_id": "pp_1", "quoted_points": "0", "cost_points": 0.0})

    def test_non_zero_or_incomplete_quote_raises(self):
        with pytest.raises(ValueError):
            app_bm.validate_points_quote({"quote_id": "x", "cost_points": 100})
        with pytest.raises(ValueError):
            app_bm.validate_points_quote({"quote_id": "x", "quoted_points": "5"})
        with pytest.raises(ValueError):
            app_bm.validate_points_quote({"quote_id": "x"})
        with pytest.raises(ValueError):
            app_bm.validate_points_quote({"cost_points": 0})
        with pytest.raises(ValueError):
            app_bm.validate_points_quote("0")
