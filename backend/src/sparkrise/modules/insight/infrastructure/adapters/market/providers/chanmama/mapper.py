"""蝉妈妈业务体（``data.data``）→ ``MarketContent`` 的**显式端点映射**。

## 为什么逐端点写死字段名（不做通用模糊匹配）

v1.3 材料里不同端点的真实返回键名不同（已实调坐实）：

- #76 ``video_library_custom_search_video``：``list[].视频信息.视频ID``
  （大写 ``ID``）、``视频文案``、``视频标题``/``视频分类``/``视频发布时间``/
  ``视频时长``、``分享数/收藏数/点赞数``；``达人信息.粉丝数/达人ID/达人名称``
  （注意是 ``达人ID`` 大写）；分页 ``分页信息{page,size,totalCount,totalPage}``。
- #80 ``video_detail_info``：``视频信息.视频id``（**小写** ``id``）、
  ``视频脚本文案``（与 #76 的 ``视频文案`` 是两回事）、``视频信息.视频标题``/
  ``发布时间``/``点赞数``/``收藏数``/``评论数``/``转发数``；
  ``达人信息.达人id/达人名称/达人粉丝数``（这里是小写 ``id``）。
- #83 ``video_rank_period``：**``data.data`` 直接是榜单数组**（非 ``list`` 包装），
  行里有 ``排名``/``视频id``（小写）/``视频标题``/``视频发布时间``/``视频时长``/
  ``点赞数``/``评论数``/``转发数``/``粉丝数``/``达人id``/``达人名称``/``视频标签``。
- #84 ``video_golden_three_second_rank``：``list[]`` 行里是聚合行
  （``排名``/``黄金 3 秒台词``/``总点赞数``/``总评论数``/``关联视频数``…），
  没有稳定作品 ID——**不能**当成 ``MarketContent`` 作品（没有内容 ID 的行放
  ``items`` 会被错绑），本期不映射为内容，返回空 items + 限制提示。
- #7 ``video_search``：历史返回空数组，字段结构未坐实；只按"可能是 ID 列表"
  有限映射：若 ``data.data`` 是字符串数组则每个视为一个 content_id 的占位
  （只有 ID，无标题/指标）。

## 丢弃规则（隐私/合规）

评论内容（``视频评论``/``评论热词 TOP10``）、观众画像（``观众分析``/
``看后搜``）、带货商品/销售额/销量/指数、抖音号、播放地址、封面——
**在映射时就不取**，不会进入任何 DTO、日志或存储。``视频脚本文案`` 是
唯一例外：它只在 ``get_content`` 的返回里被读出，但**不落**
``MarketContent.description``（那是公开投影）；它由适配器作为受控字段
交给调用方经许可校验后使用（见 ``chanmama/adapter.py`` 的 ``script_text``）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sparkrise.modules.insight.contracts.market.content import MarketContent
from sparkrise.modules.insight.contracts.market.creator import MarketCreator
from sparkrise.modules.insight.contracts.market.metrics import (
    MarketMetrics,
    MarketMetricItem,
)

#: 首期平台/供应商/口径标识
PLATFORM = "douyin"
PROVIDER = "chanmama"
PROVIDER_VERSION = "chanmama-skill-v1.3"
CALIBER_VERSION = "chanmama-video-interaction-v1"

#: T+1 说明（`62` §0.2：蝉妈妈数据 T+1，近 N 天截至昨日）
T_PLUS_ONE_LIMITATION = "数据为蝉妈妈 T+1 口径（截至昨日），非实时"


class MapperError(Exception):
    """业务体形状不合法（如 list 行缺 ID）——拒绝写入，不猜。"""


@dataclass(frozen=True)
class MappedDetail:
    """``get_content`` 的映射结果：公开内容 + 受控脚本文案（不公开）。"""

    content: MarketContent
    script_text: str | None  # 仅「视频脚本文案」；不进入 MarketContent
    script_text_present: bool


def _as_str(value: Any) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        return text if text else None
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return None


def _as_count(value: Any) -> str | None:
    """计数转规范十进制字符串；缺失 None，真实 0 保持 "0"。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, str):
        text = value.strip()
        if text and text.lstrip("-").isdigit():
            return str(int(text))
        # 区间/指数/"-" 这类非纯数字：原样保留为带估算标记的值
        return text or None
    return None


def _metric(value: Any, *, estimated: bool = False) -> MarketMetricItem | None:
    raw = _as_count(value)
    if raw is None:
        return None
    # 区间/指数（"1w-5w"/"-"/"1.2万"）——不可算术，标记估算
    is_plain = raw.lstrip("-").isdigit()
    return MarketMetricItem(
        value=raw,
        unit="count",
        definition="蝉妈妈视频互动计数（口径 v1）",
        window="",
        mode="snapshot",
        estimated=estimated or not is_plain,
        caliber_version=CALIBER_VERSION,
    )


def _short(text: str | None, limit: int) -> str | None:
    if text is None:
        return None
    return text[:limit]


def _bad_id(content_id: str | None, endpoint: str) -> str:
    raise MapperError(f"{endpoint} 缺少稳定作品 ID（拒绝错绑）")


# ---------------------------------------------------------------------------
# #76 video_library_custom_search_video
# ---------------------------------------------------------------------------


def map_search_video(business: Any) -> tuple[list[MarketContent], dict[str, Any]]:
    """#76：``data.data.list[].视频信息``（大写 ``视频ID``）。"""
    if not isinstance(business, dict):
        raise MapperError("video_library_custom_search_video 业务体不是对象")
    rows = business.get("list")
    if not isinstance(rows, list):
        raise MapperError("video_library_custom_search_video 缺 list")
    items: list[MarketContent] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        video = row.get("视频信息")
        if not isinstance(video, dict):
            continue
        content_id = _as_str(video.get("视频ID"))
        if not content_id:
            _bad_id(content_id, "video_library_custom_search_video")
        info = row.get("达人信息") if isinstance(row.get("达人信息"), dict) else {}
        follower = info.get("粉丝数")
        creator = MarketCreator(
            creator_id=_as_str(info.get("达人ID")),
            display_name=_short(_as_str(info.get("达人名称")), 200),
            follower_count=follower if isinstance(follower, int) and not isinstance(follower, bool) else None,
        )
        metrics = MarketMetrics(
            likes=_metric(video.get("点赞数")),
            comments=_metric(video.get("评论数")),
            favorites=_metric(video.get("收藏数")),
            shares=_metric(video.get("分享数")),
        )
        items.append(
            MarketContent(
                platform=PLATFORM,
                provider=PROVIDER,
                content_id=content_id,
                content_type="video",
                provider_version=PROVIDER_VERSION,
                title=_short(_as_str(video.get("视频标题")), 1000),
                description=_short(_as_str(video.get("视频文案")), 4000),
                source_url=None,  # 不取播放地址
                creator=creator,
                published_at=None,  # 字符串时间未做时区解析前不猜
                observed_at=None,
                metrics=metrics,
                limitations=[T_PLUS_ONE_LIMITATION, "热门样本参考（非行业全量）"],
            )
        )
    return items, _pagination(business)


def _pagination(business: dict[str, Any]) -> dict[str, Any]:
    page = business.get("分页信息")
    if not isinstance(page, dict):
        return {}
    out: dict[str, Any] = {}
    for key in ("page", "size", "totalCount", "totalPage"):
        value = page.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            out[key] = value
    return out


# ---------------------------------------------------------------------------
# #80 video_detail_info
# ---------------------------------------------------------------------------


def map_video_detail(business: Any) -> MappedDetail:
    """#80：``data.data.视频信息``（小写 ``视频id``）+ ``视频脚本文案``。"""
    if not isinstance(business, dict):
        raise MapperError("video_detail_info 业务体不是对象")
    video = business.get("视频信息")
    if not isinstance(video, dict):
        raise MapperError("video_detail_info 缺 视频信息")
    content_id = _as_str(video.get("视频id"))
    if not content_id:
        _bad_id(content_id, "video_detail_info")
    info = business.get("达人信息") if isinstance(business.get("达人信息"), dict) else {}
    follower = info.get("达人粉丝数")
    creator = MarketCreator(
        creator_id=_as_str(info.get("达人id")),
        display_name=_short(_as_str(info.get("达人名称")), 200),
        follower_count=follower if isinstance(follower, int) and not isinstance(follower, bool) else None,
    )
    metrics = MarketMetrics(
        likes=_metric(video.get("点赞数")),
        comments=_metric(video.get("评论数")),
        favorites=_metric(video.get("收藏数")),
        shares=_metric(video.get("转发数")),
    )
    script_raw = business.get("视频脚本文案")
    script_text = script_raw.strip() if isinstance(script_raw, str) and script_raw.strip() else None
    content = MarketContent(
        platform=PLATFORM,
        provider=PROVIDER,
        content_id=content_id,
        content_type="video",
        provider_version=PROVIDER_VERSION,
        title=_short(_as_str(video.get("视频标题")), 1000),
        description=None,  # 公开投影不带脚本文案；它走受控 script_text
        source_url=None,
        creator=creator,
        published_at=None,
        observed_at=None,
        metrics=metrics,
        limitations=[T_PLUS_ONE_LIMITATION, "脚本文案不自动认定为逐字字幕"],
    )
    return MappedDetail(content=content, script_text=script_text, script_text_present=script_text is not None)


# ---------------------------------------------------------------------------
# #83 video_rank_period（data.data 直接是数组）
# ---------------------------------------------------------------------------


def map_rank_period(business: Any) -> list[MarketContent]:
    """#83：``data.data`` 直接为榜单数组；小写 ``视频id``。"""
    if not isinstance(business, list):
        raise MapperError("video_rank_period 业务体不是数组")
    items: list[MarketContent] = []
    for row in business:
        if not isinstance(row, dict):
            continue
        content_id = _as_str(row.get("视频id"))
        if not content_id:
            _bad_id(content_id, "video_rank_period")
        follower = row.get("粉丝数")
        creator = MarketCreator(
            creator_id=_as_str(row.get("达人id")),
            display_name=_short(_as_str(row.get("达人名称")), 200),
            follower_count=follower if isinstance(follower, int) and not isinstance(follower, bool) else None,
        )
        metrics = MarketMetrics(
            likes=_metric(row.get("点赞数")),
            comments=_metric(row.get("评论数")),
            shares=_metric(row.get("转发数")),
        )
        items.append(
            MarketContent(
                platform=PLATFORM,
                provider=PROVIDER,
                content_id=content_id,
                content_type="video",
                provider_version=PROVIDER_VERSION,
                title=_short(_as_str(row.get("视频标题")), 1000),
                description=None,
                source_url=None,
                creator=creator,
                published_at=None,
                observed_at=None,
                metrics=metrics,
                limitations=[T_PLUS_ONE_LIMITATION, "热门样本参考（非行业全量）"],
            )
        )
    return items


# ---------------------------------------------------------------------------
# #7 video_search（有限：历史空数组，字段结构未坐实）
# ---------------------------------------------------------------------------


def map_video_search(business: Any) -> list[MarketContent]:
    """#7：历史返回空数组；只接受「字符串数组」的有限形状。"""
    if business is None:
        return []
    if isinstance(business, list):
        out: list[MarketContent] = []
        for entry in business:
            content_id = _as_str(entry)
            if content_id:
                out.append(
                    MarketContent(
                        platform=PLATFORM,
                        provider=PROVIDER,
                        content_id=content_id,
                        content_type="video",
                        provider_version=PROVIDER_VERSION,
                        title=None,
                        description=None,
                        source_url=None,
                        creator=None,
                        metrics=None,
                        limitations=["短链解析结果仅含作品 ID；标题与指标需另取详情"],
                    )
                )
        return out
    if isinstance(business, dict):
        # 若供应商以后给出 list 形状，按 #76 风格有限读取
        if isinstance(business.get("list"), list):
            return map_search_video(business)[0]
        return []
    raise MapperError("video_search 业务体形状未知")


__all__ = [
    "CALIBER_VERSION",
    "MappedDetail",
    "MapperError",
    "PLATFORM",
    "PROVIDER",
    "PROVIDER_VERSION",
    "T_PLUS_ONE_LIMITATION",
    "map_rank_period",
    "map_search_video",
    "map_video_detail",
    "map_video_search",
]
