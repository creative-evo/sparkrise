"""``MarketContent``：一条市场作品的标准投影（`62` §3.2 / W0 §3）。

## 为什么 ``content_id`` 与供应商内部 ID 分开

``content_id`` 是**平台稳定作品 ID**（抖音 ``aweme_id`` 一类，字符串）；
供应商内部序号/查询 ID 只放在 ``provider`` 一侧的受控引用里，不公开。
两者混用会把"换供应商"变成"数据串台"。

## 为什么不带封面/播放地址

封面图与播放地址来自不可信上游：前端不能直接加载（SSRF/隐私），
需要媒体时走既有受权代理或对象授权（`62` §3.3 第 3 条）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .creator import MarketCreator
from .metrics import MarketMetrics

ContentType = Literal["video"]


class MarketContent(BaseModel):
    """一条标准化的市场作品。"""

    model_config = ConfigDict(extra="forbid")

    platform: str = Field(min_length=1, max_length=32)
    provider: str = Field(min_length=1, max_length=32)
    provider_version: str = Field(min_length=1, max_length=64)
    content_id: str = Field(min_length=1, max_length=150)
    content_type: ContentType = "video"
    title: str | None = Field(default=None, max_length=1000)
    description: str | None = Field(default=None, max_length=4000)
    source_url: str | None = Field(default=None, max_length=1024)
    creator: MarketCreator | None = None
    published_at: datetime | None = None
    observed_at: datetime | None = None
    metrics: MarketMetrics | None = None
    limitations: list[str] = Field(default_factory=list, max_length=20)


__all__ = ["ContentType", "MarketContent"]
