"""蝉妈妈映射器与信封解析（T-MKT03）：fixture 全部合成/占位，无真实 ID。

重点：
- #76 大写 ``视频ID`` 与 #80 小写 ``视频id`` 分别显式映射；
- #76 ``视频文案`` 与 #80 ``视频脚本文案`` 分列，且脚本不进入 MarketContent；
- #83 ``data.data`` 直接是数组；
- 缺 ID → 拒绝写入（MapperError）；
- 评论/画像/带货/销售额/播放地址/抖音号一律不进 DTO；
- 缺值 None ≠ 0；区间/指数字符串保持不可算术。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from sparkrise.modules.insight.application.ports.market_data import MarketQueryInput
from sparkrise.modules.insight.domain.rules import market_metrics
from sparkrise.modules.insight.infrastructure.adapters.market.providers.chanmama import mapper
from sparkrise.modules.insight.infrastructure.adapters.market.providers.chanmama.adapter import (
    ChanmamaAdapter,
)
from sparkrise.modules.insight.infrastructure.adapters.market.providers.chanmama.schemas import (
    MalformedEnvelopeError,
    parse_envelope,
)


def _search_business() -> dict:
    return {
        "list": [
            {
                "带货商品信息": {"商品ID": "p-1", "商品标题": "合成商品"},
                "视频信息": {
                    "视频ID": "AWEME_FAKE_001",
                    "视频标题": "合成标题A",
                    "视频文案": "合成视频文案（非脚本）",
                    "视频分类": "合成类目",
                    "视频发布时间": "2026-01-01 10:00:00",
                    "视频时长": 42,
                    "点赞数": 0,
                    "收藏数": 790,
                    "分享数": 46,
                    "视频销售额": "99999",
                    "视频销售额指数": "8.5",
                    "抖音播放地址": "https://example.invalid/play",
                },
                "达人信息": {"达人ID": "CREATOR_FAKE_1", "达人名称": "合成达人", "粉丝数": 1200},
            }
        ],
        "分页信息": {"page": 1, "size": 50, "totalCount": 51, "totalPage": 2},
    }


class TestSearchVideoMapper:
    def test_uppercase_video_id_and_page_meta(self) -> None:
        items, meta = mapper.map_search_video(_search_business())
        assert len(items) == 1
        item = items[0]
        assert item.content_id == "AWEME_FAKE_001"
        assert item.platform == "douyin" and item.provider == "chanmama"
        assert item.provider_version == mapper.PROVIDER_VERSION
        assert item.title == "合成标题A"
        assert item.description == "合成视频文案（非脚本）"
        assert item.creator.creator_id == "CREATOR_FAKE_1"
        assert item.creator.display_name == "合成达人"
        assert item.creator.follower_count == 1200
        assert meta == {"page": 1, "size": 50, "totalCount": 51, "totalPage": 2}

    def test_zero_kept_but_missing_is_none(self) -> None:
        items, _ = mapper.map_search_video(_search_business())
        metrics = items[0].metrics
        assert metrics.likes is not None and metrics.likes.value == "0"
        assert metrics.comments is None  # 缺值不补 0
        assert market_metrics.display_value(metrics.likes.value) == "0"
        assert market_metrics.display_value(None) == "—"

    def test_private_fields_dropped(self) -> None:
        items, _ = mapper.map_search_video(_search_business())
        dumped = items[0].model_dump(mode="json")
        text = str(dumped)
        for forbidden in ("带货", "销售额", "播放地址", "example.invalid", "抖音号"):
            assert forbidden not in text

    def test_estimated_flag_on_index_like_values(self) -> None:
        biz = _search_business()
        biz["list"][0]["视频信息"]["点赞数"] = "1w-5w"
        items, _ = mapper.map_search_video(biz)
        likes = items[0].metrics.likes
        assert likes is not None and likes.estimated is True
        assert market_metrics.is_arithmetic_safe(likes.value) is False

    def test_missing_video_id_rejected(self) -> None:
        biz = _search_business()
        biz["list"][0]["视频信息"].pop("视频ID")
        with pytest.raises(mapper.MapperError):
            mapper.map_search_video(biz)

    def test_wrong_business_shape_rejected(self) -> None:
        with pytest.raises(mapper.MapperError):
            mapper.map_search_video({"list": "not-a-list"})
        with pytest.raises(mapper.MapperError):
            mapper.map_search_video([])


def _detail_business() -> dict:
    return {
        "视频信息": {
            "视频id": "AWEME_FAKE_002",
            "视频标题": "合成详情标题",
            "发布时间": "2026-01-02 09:00:00",
            "点赞数": 11681850,
            "收藏数": 2810888,
            "评论数": 61313,
            "转发数": 1833635,
            "视频时长（毫秒）": 260800,
            "视频销售额": "1234",
            "抖音播放地址": "https://example.invalid/v",
            "评论热词 TOP10": [{"评论热词": "合成热词", "热词出现次数": 3}],
        },
        "视频脚本文案": "合成脚本文案文本",
        "视频评论": [{"评论内容": "合成评论", "点赞数": 1}],
        "观众分析": {"观众画像": {"性别": "合成画像"}},
        "达人信息": {"达人id": "CREATOR_FAKE_2", "达人名称": "合成达人2", "达人粉丝数": 5000, "抖音号": "fake_dy"},
    }


class TestVideoDetailMapper:
    def test_lowercase_video_id_and_script_separated(self) -> None:
        mapped = mapper.map_video_detail(_detail_business())
        assert mapped.content.content_id == "AWEME_FAKE_002"
        assert mapped.script_text == "合成脚本文案文本"
        assert mapped.script_text_present is True
        # 脚本文案不进 MarketContent.description
        assert mapped.content.description is None

    def test_comment_and_portrait_dropped(self) -> None:
        mapped = mapper.map_video_detail(_detail_business())
        text = str(mapped.content.model_dump(mode="json"))
        for forbidden in ("合成评论", "合成热词", "合成画像", "抖音号", "fake_dy", "1234", "example.invalid"):
            assert forbidden not in text

    def test_missing_script_is_none_and_present_false(self) -> None:
        biz = _detail_business()
        biz.pop("视频脚本文案")
        mapped = mapper.map_video_detail(biz)
        assert mapped.script_text is None
        assert mapped.script_text_present is False

    def test_empty_script_not_treated_as_present(self) -> None:
        biz = _detail_business()
        biz["视频脚本文案"] = "   "
        mapped = mapper.map_video_detail(biz)
        assert mapped.script_text is None and mapped.script_text_present is False

    def test_missing_video_id_rejected(self) -> None:
        biz = _detail_business()
        biz["视频信息"].pop("视频id")
        with pytest.raises(mapper.MapperError):
            mapper.map_video_detail(biz)


class TestRankPeriodMapper:
    def test_array_business_body(self) -> None:
        business = [
            {
                "排名": 1,
                "视频id": "AWEME_FAKE_003",
                "视频标题": "合成榜单标题",
                "视频发布时间": "2026-01-03 08:00:00",
                "点赞数": 7004226,
                "评论数": 61313,
                "转发数": 1833635,
                "粉丝数": 7778979,
                "达人id": "CREATOR_FAKE_3",
                "达人名称": "合成榜单达人",
                "视频标签": "合成标签",
                "抖音号": "fake_dy_3",
                "抖音播放地址": "https://example.invalid/r",
            }
        ]
        items = mapper.map_rank_period(business)
        assert len(items) == 1
        assert items[0].content_id == "AWEME_FAKE_003"
        assert items[0].creator.display_name == "合成榜单达人"
        assert items[0].metrics.likes.value == "7004226"
        text = str(items[0].model_dump(mode="json"))
        assert "fake_dy_3" not in text and "example.invalid" not in text

    def test_non_list_rejected(self) -> None:
        with pytest.raises(mapper.MapperError):
            mapper.map_rank_period({"list": []})


def _rank_rows(count: int) -> list[dict]:
    return [
        {
            "排名": i + 1,
            "视频id": f"AWEME_RANK_{i:04d}",
            "视频标题": f"榜单标题{i}",
            "视频发布时间": "2026-01-03 08:00:00",
            "点赞数": 100 + i,
            "评论数": 1,
            "转发数": 2,
            "粉丝数": 1000,
            "达人id": f"CREATOR_RANK_{i:04d}",
            "达人名称": f"榜单达人{i}",
        }
        for i in range(count)
    ]


class _RankStubClient:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.queries: list[tuple[str, dict]] = []

    async def execute(self, *, api: str, query=None, session_id=None):
        self.queries.append((api, dict(query or {})))
        return SimpleNamespace(
            api=api,
            classification="ok",
            envelope_code=0,
            msg="ok",
            business_shape="list",
            http_status=200,
            session={
                "status": "available",
                "call_count": 1,
                "remind_at": 50,
                "notify": False,
            },
            business=self.rows,
        )


class TestRankPeriodPagination:
    """P1-4：#83 响应无分页信息，满页时保守给出下一页游标。"""

    def _get(self, rows: list[dict], *, page: int = 1):
        client = _RankStubClient(rows)
        adapter = ChanmamaAdapter(client)  # type: ignore[arg-type]
        query = MarketQueryInput(
            platform="douyin",
            capability="get_ranking",
            kind="benchmark_cohort",
            window_start="2026-12-01",
            window_end="2026-12-07",
            page=page,
        )
        result = asyncio.run(adapter.get_ranking(query))
        return result, client

    def test_full_page_yields_next_cursor_and_unknown_total_warning(self) -> None:
        result, client = self._get(_rank_rows(50), page=1)
        assert len(result.items) == 50
        assert result.items[0].content_id == "AWEME_RANK_0000"
        assert result.next_cursor == "2"
        assert any("总量未知，下一页按页大小判断" in w for w in result.warnings)
        assert client.queries[-1][0] == "video_rank_period"

    def test_partial_page_yields_no_next_cursor(self) -> None:
        result, _ = self._get(_rank_rows(49), page=1)
        assert len(result.items) == 49
        assert result.next_cursor is None
        assert result.warnings == ["热门样本参考（非行业全量）"]

    def test_full_second_page_advances_to_next_page_number(self) -> None:
        result, client = self._get(_rank_rows(50), page=2)
        assert result.next_cursor == "3"
        assert client.queries[-1][1]["page"] == 2


class TestVideoSearchMapper:
    def test_empty_history_shape(self) -> None:
        assert mapper.map_video_search([]) == []
        assert mapper.map_video_search(None) == []

    def test_string_array_limited_shape(self) -> None:
        items = mapper.map_video_search(["AWEME_FAKE_9"])
        assert len(items) == 1
        assert items[0].content_id == "AWEME_FAKE_9"
        assert items[0].title is None
        assert items[0].metrics is None

    def test_unknown_shape_rejected(self) -> None:
        with pytest.raises(mapper.MapperError):
            mapper.map_video_search(42)


class TestEnvelopeParsing:
    def test_valid_envelope(self) -> None:
        env = parse_envelope(
            {
                "rid": "r-1",
                "code": 0,
                "msg": "success",
                "data": {
                    "data": {"list": []},
                    "remaining_ai_score": 100,
                    "remaining_ai_score_decimal": "99.50",
                    "call_session": {
                        "status": "available",
                        "session_id": "s" * 32,
                        "call_count": 2,
                        "remind_at": 50,
                        "notify": False,
                    },
                },
            }
        )
        assert env.code == 0
        assert env.remaining_ai_score_decimal == "99.50"
        assert env.session.call_count == 2 and env.session.count_known is True
        assert env.session.session_id == "s" * 32
        public = env.session.public()
        assert "session_id" not in public  # 不泄露原始 session

    def test_call_count_null_means_unknown_count(self) -> None:
        env = parse_envelope(
            {
                "code": 0,
                "msg": "success",
                "data": {"data": {}, "call_session": {"status": "invalid", "call_count": None}},
            }
        )
        assert env.session.call_count is None
        assert env.session.count_known is False

    def test_missing_code_or_data_malformed(self) -> None:
        for bad in ({}, {"code": 0}, {"code": 0, "msg": "x", "data": {}}, {"code": "0", "data": {"data": 1}}, []):
            with pytest.raises(MalformedEnvelopeError):
                parse_envelope(bad)


class TestMarketMetricsRules:
    def test_parse_decimal_rejects_ranges_and_indices(self) -> None:
        assert market_metrics.parse_decimal("42") == 42
        assert market_metrics.parse_decimal("1w-5w") is None
        assert market_metrics.parse_decimal("-") is None
        assert market_metrics.is_arithmetic_safe("0") is True
        assert market_metrics.is_arithmetic_safe("1w-5w") is False

    def test_merge_metrics_keeps_low_when_high_missing(self) -> None:
        from sparkrise.modules.insight.contracts.market.metrics import MarketMetricItem, MarketMetrics

        low = MarketMetrics(likes=MarketMetricItem(value="10", caliber_version="v1"))
        high = MarketMetrics(shares=MarketMetricItem(value="3", caliber_version="v1"))
        merged = market_metrics.merge_metrics(low, high)
        assert merged.likes is not None and merged.likes.value == "10"
        assert merged.shares is not None and merged.shares.value == "3"

    def test_total_interaction_none_on_estimated(self) -> None:
        from sparkrise.modules.insight.contracts.market.metrics import MarketMetricItem, MarketMetrics

        m = MarketMetrics(
            likes=MarketMetricItem(value="1w-5w", estimated=True, caliber_version="v1"),
            comments=MarketMetricItem(value="2", caliber_version="v1"),
        )
        assert market_metrics.total_interaction(m) is None
