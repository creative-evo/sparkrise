"""PricingPort：按 ``action_key`` 读服务端定价（只读，不冻结不结算）。

与 :class:`~sparkrise.modules.account.application.ports.points.PointsPort` 分工：
本端口只回答「这个动作值多少点」，冻结/结算/释放走 ``PointsPort``。
数据源是 account 的已激活 ``points_quote``（CFG-032）business_policy。
"""

from __future__ import annotations

from typing import Protocol


class PricingPort(Protocol):
    """按 ``action_key`` 读服务端定价的跨模块端口。"""

    async def resolve_action_price(
        self, *, tenant_id: str, action_key: str
    ) -> int | None:
        """读已激活策略的 ``actions.<action_key>.cost_points``。

        - 未配置 / 策略体非法 / 非正整数 → 返回 ``None``（调用方据此 503，不猜 0）
        - 只按 ``action_key`` 读，不展开 ``mode`` 子价
        """
        ...


__all__ = ["PricingPort"]
