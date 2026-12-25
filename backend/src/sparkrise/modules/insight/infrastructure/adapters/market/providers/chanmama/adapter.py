"""蝉妈妈 → 市场能力端口（``ContentSearchPort`` / ``ContentDetailPort`` /
``RankingPort`` / ``ContentResolvePort``）。

## 能力与端点映射

| 能力 | kind / 条件 | 端点 |
| --- | --- | --- |
| ``search_content`` | ``content_search`` 且带 ``keyword`` | #76 ``video_library_custom_search_video`` |
| ``get_ranking`` | ``content_search``/``benchmark_cohort`` 无关键词 | #83 ``video_rank_period`` |
| ``get_content`` | ``content_detail`` | #80 ``video_detail_info`` |
| ``resolve_content`` | ``content_detail`` 无 ``content_id`` 只有链接 | #7 ``video_search`` |

## 关键语义

- **关键词与榜单分流**：#76 支持关键词；#83 不支持关键词（`62` §0.1）。
  两者都有选择偏差，默认标"热门样本参考"。84 只作开场参考、不映射作品。
- **窗口**：#76 ``create_start_time/create_end_time`` 必填（YYYY-MM-DD）；
  #83 ``day_type``+``day`` 按日/周/月格式。
- **不串联 85/86/87**：缺 ``视频脚本文案`` 只返回 ``script_text_present=False``，
  由上层引导补文案；绝不自动调付费的 85/87。
- **错误分类**：统一经 ``error_classifier.classify_response``，未登记 50000
  一律 ``unknown``，不映射成空列表成功。
- **单次调用**：session 复用由应用层/仓储维护（``provider_session_ref``）；
  适配器不自行创建 session（``client.execute`` 可带已有 ``session_id``）。
"""

from __future__ import annotations

from typing import Any

from sparkrise.modules.insight.application.ports.market_data import (
    CapabilityUnsupportedError,
    MarketQueryInput,
    MarketQueryResult,
)
from sparkrise.modules.insight.infrastructure.adapters.market.providers.chanmama import mapper
from sparkrise.modules.insight.infrastructure.adapters.market.providers.chanmama.client import (
    ChanmamaClient,
)
from sparkrise.modules.insight.infrastructure.adapters.market.providers.chanmama.error_classifier import (
    classify_response,
)
from sparkrise.modules.insight.infrastructure.adapters.market.providers.chanmama.schemas import (
    MalformedEnvelopeError,
)

#: 热门样本参考（非行业全量）——榜单/检索类端点的选择偏差必标
_SAMPLE_BIAS_WARNING = "热门样本参考（非行业全量）"
#: #83 ``video_rank_period`` 每页固定返回 50 条（材料 §83；响应体无分页信息），
#: 因此只能按"是否满页"保守推断可能还有下一页。
_RANK_PERIOD_PAGE_SIZE = 50
#: 满页推断下一页时的显式提示（总量未知，不给虚假的 total）
_TOTAL_UNKNOWN_WARNING = "总量未知，下一页按页大小判断"
#: 只有这三类榜单/检索端点带样本偏差；#80 详情与 #7 解析不标
_SAMPLE_BIAS_APIS = frozenset(
    {
        "video_library_custom_search_video",
        "video_rank_period",
        "video_golden_three_second_rank",
    }
)


class ChanmamaAdapter:
    """蝉妈妈抖音能力适配器（首期唯一真实供应商实现；离线可注入假 transport）。"""

    PROVIDER = "chanmama"
    PLATFORM = "douyin"
    PROVIDER_VERSION = mapper.PROVIDER_VERSION

    def __init__(self, client: ChanmamaClient) -> None:
        self._client = client

    # ---- 能力查询 ----

    def supports(self, capability: str) -> bool:
        return capability in {
            "search_content",
            "get_content",
            "get_ranking",
            "resolve_content",
        }

    # ---- ContentSearchPort ----

    async def search_content(self, query: MarketQueryInput) -> MarketQueryResult:
        if not self.supports("search_content"):
            raise CapabilityUnsupportedError("search_content")
        if query.keyword:
            payload: dict[str, Any] = {
                "keyword": query.keyword,
                "create_start_time": query.window_start or "",
                "create_end_time": query.window_end or "",
            }
            if query.category_id:
                payload["star_category"] = query.category_id
            if query.sort:
                payload["sort"] = query.sort
            if query.filters.get("follower_count"):
                payload["follower_count"] = query.filters["follower_count"]
            if query.filters.get("digg"):
                payload["digg"] = query.filters["digg"]
            if query.filters.get("durations"):
                payload["durations"] = query.filters["durations"]
            if query.page and query.page > 1:
                payload["page"] = query.page
            return await self._call(
                api="video_library_custom_search_video",
                payload=payload,
                session_id=getattr(query, "session_id", None),
                mapper_fn=lambda business: mapper.map_search_video(business),
            )
        # 无关键词 → 榜单（#83）
        return await self.get_ranking(query)

    # ---- RankingPort ----

    async def get_ranking(self, query: MarketQueryInput) -> MarketQueryResult:
        if not self.supports("get_ranking"):
            raise CapabilityUnsupportedError("get_ranking")
        day_type, day = self._rank_window(query)
        payload: dict[str, Any] = {"day_type": day_type, "day": day}
        if query.category_id:
            payload["star_category"] = query.category_id
        page = query.page if query.page and query.page > 1 else 1
        if page > 1:
            payload["page"] = page
        return await self._call(
            api="video_rank_period",
            payload=payload,
            session_id=getattr(query, "session_id", None),
            # #83 的业务体直接是榜单数组，没有分页信息；把请求页码与端点页大小
            # 交给统一逻辑：满页才给 next_cursor（保守，不猜总量）。
            mapper_fn=lambda business: (
                mapper.map_rank_period(business),
                {"page": page, "page_size": _RANK_PERIOD_PAGE_SIZE},
            ),
        )

    # ---- ContentDetailPort ----

    async def get_content(self, query: MarketQueryInput) -> MarketQueryResult:
        if not self.supports("get_content"):
            raise CapabilityUnsupportedError("get_content")
        if not query.content_id:
            raise CapabilityUnsupportedError("get_content（缺 content_id）")
        record = await self._client.execute(
            api="video_detail_info",
            query={"aweme_id": query.content_id},
            session_id=getattr(query, "session_id", None),
        )
        classification = self._classify(record)
        if classification not in ("ok",):
            return self._failure_result(record, classification)
        try:
            mapped = mapper.map_video_detail(record.business)
        except mapper.MapperError:
            return self._failure_result(record, "malformed")
        items = [mapped.content]
        result = MarketQueryResult(
            items=items,
            next_cursor=None,
            warnings=list(mapped.content.limitations)
            + ([] if mapped.script_text_present else ["未取得视频脚本文案，请引导用户补充文案"]),
            session=record.session,
            cost_credits=self._ceiling(record.api),
            response_bytes=0,
        )
        # 脚本文案不落公开 DTO，由应用层经许可校验后作为证据引用处理
        object.__setattr__(result, "script_text", mapped.script_text)  # type: ignore[attr-defined]
        return result

    # ---- ContentResolvePort ----

    async def resolve_content(self, query: MarketQueryInput) -> MarketQueryResult:
        if not self.supports("resolve_content"):
            raise CapabilityUnsupportedError("resolve_content")
        if query.content_id:
            # 已有稳定 ID：直接走详情
            return await self.get_content(query)
        keyword = query.keyword or query.filters.get("url") or ""
        return await self._call(
            api="video_search",
            payload={"keyword": keyword},
            session_id=getattr(query, "session_id", None),
            mapper_fn=lambda business: (mapper.map_video_search(business), {}),
        )

    # ---- 内部 ----

    async def _call(
        self,
        *,
        api: str,
        payload: dict[str, Any],
        session_id: str | None,
        mapper_fn: Any,
    ) -> MarketQueryResult:
        record = await self._client.execute(api=api, query=payload, session_id=session_id)
        classification = self._classify(record)
        if classification != "ok":
            return self._failure_result(record, classification)
        try:
            items, meta = mapper_fn(record.business)
        except mapper.MapperError:
            return self._failure_result(record, "malformed")
        # 榜单/检索均为热门样本（选择偏差），由上层映射为 MARKET_SAMPLE_BIAS 警告；
        # 详情（#80）不走这里，不加该警告。
        warnings = [_SAMPLE_BIAS_WARNING] if api in _SAMPLE_BIAS_APIS else []
        page = int(meta.get("page") or 0)
        total_page = int(meta.get("totalPage") or 0)
        page_size = meta.get("page_size")
        next_cursor: str | None = None
        if total_page > page:
            next_cursor = str(page + 1)
        elif isinstance(page_size, int) and page_size > 0 and len(items) >= page_size:
            # 响应无总量信息（如 #83）：仅当本页满页时才保守给下一页游标
            next_cursor = str((page or 1) + 1)
            if _TOTAL_UNKNOWN_WARNING not in warnings:
                warnings.append(_TOTAL_UNKNOWN_WARNING)
        return MarketQueryResult(
            items=items,
            next_cursor=next_cursor,
            warnings=warnings,
            session=record.session,
            cost_credits=self._ceiling(api),
            response_bytes=0,
        )

    def _classify(self, record: Any) -> str:
        # 传输层已确定 malformed（坏 JSON/缺信封）时不进关键词分类
        if record.classification == "malformed" or record.envelope_code is None:
            return "malformed"
        return classify_response(
            api=record.api,
            envelope_code=record.envelope_code,
            msg=record.msg,
            business_shape=record.business_shape,
            http_status=record.http_status,
        )

    def _failure_result(self, record: Any, classification: str) -> MarketQueryResult:
        """非 ok：返回空 items + 明确 warning；调用方据 classification 决定状态/费用。"""
        if classification == "malformed":
            warning = "供应商响应格式异常"
        elif classification in ("unknown", "timeout"):
            warning = "供应商响应未知，已停止并待核对（不缓存为空）"
        elif classification == "no_result_confirmed":
            warning = "供应商确认本次无匹配结果"
        else:
            warning = "供应商拒绝了本次调用"
        result = MarketQueryResult(
            items=[],
            warnings=[warning],
            session=record.session,
            cost_credits=None,
        )
        object.__setattr__(result, "classification", classification)  # type: ignore[attr-defined]
        return result

    @staticmethod
    def _ceiling(api: str) -> str | None:
        from sparkrise.modules.insight.infrastructure.adapters.market.providers.chanmama.client import (
            ENDPOINT_CREDIT_CEILING,
        )

        value = ENDPOINT_CREDIT_CEILING.get(api)
        return str(value) if value is not None else None

    @staticmethod
    def _rank_window(query: MarketQueryInput) -> tuple[str, str]:
        """把窗口转成 #83 的 ``day_type`` + ``day`` 格式。"""
        start = query.window_start or ""
        end = query.window_end or ""
        if start and end and start != end:
            return "week", f"{start.replace('-', '')}-{end.replace('-', '')}"
        day = (end or start or "").replace("-", "")
        if len(day) == 8:
            return "day", day
        if len(day) == 6:
            return "month", day
        return "day", day


__all__ = ["ChanmamaAdapter"]
