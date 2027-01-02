"""``PricingPort`` 的本地适配器（account 侧唯一实现）。

读 account 的已激活 ``points_quote``（CFG-032）business_policy，
按 ``action_key`` 返回 ``actions.<action_key>.cost_points``。
只读、不冻结不结算；未配置 / 策略体非法 / 非正整数一律返回 ``None``，
由调用方（asset 的 AI-06/AS-16）据此 503，绝不猜 0。
"""

from __future__ import annotations

from typing import Any

from sparkrise.common.db import session_scope
from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
    BusinessPolicyRepository,
)

#: 与 ``api/routes/points_quotes.py`` 的 ``QUOTE_POLICY_KEY`` 一致（CFG-032）。
_QUOTE_POLICY_KEY = "points_quote"


class AccountPricingPort:
    """用 account 自己的仓储实现 ``PricingPort``。"""

    def __init__(self, engine: Any) -> None:
        self._engine = engine

    async def resolve_action_price(
        self, *, tenant_id: str, action_key: str
    ) -> int | None:
        from sparkrise.modules.account.infrastructure.adapters.points_port import (
            points_enabled,
        )

        if not points_enabled():
            # 点数功能关闭：不再解析「服务端定价」——调用方按未收费放行，
            # 不对任何 action 要求定价（也不返回 0 去伪装成有价）。
            return None
        repo = BusinessPolicyRepository()
        async with session_scope(self._engine) as db:
            active = await repo.get_active(
                db, policy_key=_QUOTE_POLICY_KEY, tenant_id=tenant_id
            )
        if active is None:
            return None
        body = active.get("policy_body") or {}
        entry = (body.get("actions") or {}).get(action_key)
        if not isinstance(entry, dict):
            return None
        cost = entry.get("cost_points")
        if not isinstance(cost, int) or isinstance(cost, bool) or cost < 0:
            return None
        return int(cost)


__all__ = ["AccountPricingPort"]
