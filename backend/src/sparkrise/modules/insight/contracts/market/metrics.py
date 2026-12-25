"""市场指标语义（`62` §3.2 / W0 §3 可脱敏清单）。

## 为什么指标值是字符串而不是数字

供应商返回的指标可能是整数、区间字符串（"1w-5w"）或指数（"-"）；
把区间/指数硬塞进数字会在下游被拿去做加减、平均、环比——那是错数据。
这里统一存**可展示的安全字符串或 None**：

- 未提供 → ``None``（前端显示 "—"，不是 0）；
- 真实 0 → ``"0"``；
- 区间/指数原文 → 原样保留并带 ``estimated`` 标记，领域层禁止对其做算术。

指标口径（``caliber_version``）必须显式给出——同一数字在不同口径下不是
同一个指标（`26` DBT-050 同理）。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

#: 支持的指标键（首期仅这些；未提供 = none，不补零）
METRIC_KEYS: tuple[str, ...] = (
    "views",
    "likes",
    "comments",
    "favorites",
    "shares",
)

MetricKey = Literal["views", "likes", "comments", "favorites", "shares"]


class MarketMetricItem(BaseModel):
    """单项指标（带口径与估算标记）。"""

    model_config = ConfigDict(extra="forbid")

    value: str | None = None
    unit: str = Field(default="count", max_length=32)
    definition: str = Field(default="", max_length=200)
    window: str = Field(default="", max_length=64)
    mode: Literal["snapshot", "increment"] = "snapshot"
    estimated: bool = False
    caliber_version: str = Field(min_length=1, max_length=64)


class MarketMetrics(BaseModel):
    """``MarketMetrics``：五个互动计数均可为空；未知键拒绝。"""

    model_config = ConfigDict(extra="forbid")

    views: MarketMetricItem | None = None
    likes: MarketMetricItem | None = None
    comments: MarketMetricItem | None = None
    favorites: MarketMetricItem | None = None
    shares: MarketMetricItem | None = None

    def present(self) -> dict[str, MarketMetricItem]:
        """非空指标（键 → 项），供展示层逐项渲染。

        不叫 ``items``：BaseModel 已有同名方法，覆盖会让 ``model.items()``
        这类调用静默改变含义。
        """
        out: dict[str, MarketMetricItem] = {}
        for key in METRIC_KEYS:
            item = getattr(self, key)
            if item is not None:
                out[key] = item
        return out


__all__ = ["METRIC_KEYS", "MarketMetricItem", "MarketMetrics", "MetricKey"]
