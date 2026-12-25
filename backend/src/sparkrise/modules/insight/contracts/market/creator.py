"""创作者公开最小摘要（`62` §3.2 可脱敏清单）。

只保留 ``creator_id``/``name``/``follower_count`` 三个安全字段：
抖音号、画像（性别/年龄/城市）、带货明细一律不进 DTO——那些属可识别
个人信息或商业成交数据，超出"作品互动分析"的必要范围。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class MarketCreator(BaseModel):
    """``MarketCreator``：仅公开最小字段。"""

    model_config = ConfigDict(extra="forbid")

    creator_id: str | None = Field(default=None, max_length=150)
    display_name: str | None = Field(default=None, max_length=200)
    follower_count: int | None = Field(default=None, ge=0)


__all__ = ["MarketCreator"]
