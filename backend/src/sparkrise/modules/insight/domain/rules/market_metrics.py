"""市场指标语义规则（纯函数，`62` §3.2 / W0 §3）。

## 为什么"未提供"与 0 必须区分

供应商返回的 ``视频信息`` 里没有某项指标，和该项"真的是 0"含义完全不同：
前者是"不知道"，后者是"确实没有"。把缺值补 0 会让下游算出错误的均值、
错误的互动率，而且看起来毫无破绽。所以规则层统一：

- ``None`` → 展示 "—"，不参与算术；
- ``"0"`` → 真实 0，可以参与算术。

## 为什么区间/指数禁止算术

榜单类字段可能是区间（"1w-5w"）或指数（"-"）。中位数、均值、环比这些
运算对它们没有定义；``is_arithmetic_safe`` 只认真实十进制数，区间/指数
一律返回 False。这条规则也是 W4 对标「零分母、估算混用、区间参与计算」
验收的拦截点。
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from sparkrise.modules.insight.contracts.market.metrics import MarketMetrics


def display_value(value: str | None) -> str:
    """展示用文本：缺值显示 "—"，真实 0 原样显示 ``"0"``。"""
    return "—" if value is None else value


def parse_decimal(value: str | None) -> Decimal | None:
    """把可算术的十进制字符串转 Decimal；区间/指数/空 → ``None``。"""
    if value is None:
        return None
    text = value.strip()
    if not text or "-" in text.lstrip("-") or "+" in text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def is_arithmetic_safe(value: str | None) -> bool:
    """只有真实十进制数可以参与算术（区间、指数、缺值一律 False）。"""
    return parse_decimal(value) is not None


def comparable_value(value: str | None, *, estimated: bool = False) -> Decimal | None:
    """可用于统计（分位数/中位数）的值：必须可算术且非估算。"""
    if estimated:
        return None
    return parse_decimal(value)


def merge_metrics(low: MarketMetrics | None, high: MarketMetrics | None) -> MarketMetrics:
    """字段级合并：``high`` 覆盖 ``low`` 中非空项，缺值不覆盖已有值。

    典型用途：列表接口只回点赞/收藏/分享，详情接口回更多字段；合并后
    不丢列表已有值，也不把详情缺失的项补 None 覆盖掉。
    """
    if low is None:
        return high or MarketMetrics()
    if high is None:
        return low
    out = low.model_dump()
    # ``MarketMetrics`` 继承 BaseModel，``items`` 会被 Pydantic 的同名方法覆盖；
    # 这里直接按字段名遍历，避免误调 ``dict.items``。
    for key in ("views", "likes", "comments", "favorites", "shares"):
        item = getattr(high, key)
        if item is not None:
            out[key] = item.model_dump()
    return MarketMetrics.model_validate(out)


def total_interaction(metrics: MarketMetrics | None) -> Decimal | None:
    """互动合计（点赞+评论+分享+收藏）——任一项不是可算术值则返回 None。"""
    if metrics is None:
        return None
    total = Decimal(0)
    for key in ("likes", "comments", "shares", "favorites"):
        item = getattr(metrics, key)
        if item is None:
            continue
        value = comparable_value(item.value, estimated=item.estimated)
        if value is None:
            return None
        total += value
    return total


__all__ = [
    "comparable_value",
    "display_value",
    "is_arithmetic_safe",
    "merge_metrics",
    "parse_decimal",
    "total_interaction",
]
