"""市场数据能力端口（typed Protocol，`62` §3.2）。

## 为什么按能力拆成多个小 Protocol

一个供应商可能只有"搜索"没有"详情"，另一个只有"榜单"。写成一个大而全
的 ``MarketProvider`` 基类会让每个适配器被迫实现它根本没有的能力——
最常见的偷懒是返回空列表，那等于「查不到」和「不支持」混为一谈。
按能力拆开后：**没实现的能力就没有对应属性**，路由层显式判
``unsupported``，不会变成空成功。

## 能力清单（首期只装配已验证的蝉妈妈抖音能力）

| 能力 | 协议 | 首期供应商 |
| --- | --- | --- |
| ``search_content`` | ``ContentSearchPort`` | 蝉妈妈 #76（关键词）/#83、#84（榜单） |
| ``get_content`` | ``ContentDetailPort`` | 蝉妈妈 #80 |
| ``get_ranking`` | ``RankingPort`` | 蝉妈妈 #83 |
| ``resolve_content`` | ``ContentResolvePort`` | 蝉妈妈 #7（短链/缺 ID，有限） |

``get_transcript``/``get_creator``/``list_creator_contents``/``get_metric_history``
本期不实现（对应 85/86/87 阻塞或 W6 后置）；访问它们应得 ``unsupported``。

## 返回类型全部是 ``contracts/market`` 的安全 DTO

原始供应商响应、鉴权串、供应商内部序号一律不出现在返回值里。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from sparkrise.modules.insight.contracts.market.content import MarketContent

#: 能力名（跨模块/配置契约，勿随意改名）
CAP_SEARCH_CONTENT = "search_content"
CAP_GET_CONTENT = "get_content"
CAP_GET_RANKING = "get_ranking"
CAP_RESOLVE_CONTENT = "resolve_content"

#: 本期已登记的能力（能力矩阵据此裁剪；未列出的能力 api 一律 unsupported）
REGISTERED_CAPABILITIES: tuple[str, ...] = (
    CAP_SEARCH_CONTENT,
    CAP_GET_CONTENT,
    CAP_GET_RANKING,
    CAP_RESOLVE_CONTENT,
)


class CapabilityUnsupportedError(Exception):
    """请求的能力未注册/未实现——**绝不回退成空成功**。"""

    def __init__(self, capability: str) -> None:
        super().__init__(f"市场能力未实现：{capability}")
        self.capability = capability


@dataclass(frozen=True)
class MarketQueryInput:
    """一次市场查询的标准化入参（由应用层从请求构造，适配器只认它）。"""

    platform: str
    capability: str
    kind: str
    keyword: str | None = None
    category_id: str | None = None
    content_id: str | None = None
    window_start: str | None = None
    window_end: str | None = None
    timezone: str = "Asia/Shanghai"
    sort: str | None = None
    filters: dict[str, str] = field(default_factory=dict)
    page: int = 1
    follower_band: str | None = None


@dataclass(frozen=True)
class MarketQueryResult:
    """适配器返回：安全内容列表 + 透传的脱敏元数据（无原文/无密钥）。"""

    items: list[MarketContent]
    next_cursor: str | None = None
    warnings: list[str] = field(default_factory=list)
    #: 脱敏 session 摘要（status/call_count/remind_at/notify/reminder_text；不含 session_id）
    session: dict | None = None
    #: 本次调用的积分消耗（十进制字符串，可空）——配置侧预占，适配器如实记
    cost_credits: str | None = None
    #: 供应商本次调用的原始响应体积（用于成本/响应上限审计）
    response_bytes: int = 0


@runtime_checkable
class ContentSearchPort(Protocol):
    async def search_content(self, query: MarketQueryInput) -> MarketQueryResult: ...


@runtime_checkable
class ContentDetailPort(Protocol):
    async def get_content(self, query: MarketQueryInput) -> MarketQueryResult: ...


@runtime_checkable
class RankingPort(Protocol):
    async def get_ranking(self, query: MarketQueryInput) -> MarketQueryResult: ...


@runtime_checkable
class ContentResolvePort(Protocol):
    async def resolve_content(self, query: MarketQueryInput) -> MarketQueryResult: ...


__all__ = [
    "CAP_GET_CONTENT",
    "CAP_GET_RANKING",
    "CAP_RESOLVE_CONTENT",
    "CAP_SEARCH_CONTENT",
    "CapabilityUnsupportedError",
    "ContentDetailPort",
    "ContentResolvePort",
    "ContentSearchPort",
    "MarketQueryInput",
    "MarketQueryResult",
    "REGISTERED_CAPABILITIES",
    "RankingPort",
]
