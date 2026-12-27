"""BrandRulePort：品牌禁用词/规则检查的跨模块端口（只读，命中抛 E2002）。

53 §11.1 规则一：品牌禁用词必须后端统一校验，返回 ``code=E2002 + hit_word + field``。
本端口只回答「这段文本是否命中当前品牌的禁用词」，命中抛
:class:`~sparkrise.common.contracts.errors.BrandRuleViolationError`。
"""

from __future__ import annotations

from typing import Protocol


class BrandRulePort(Protocol):
    """按品牌检查文本禁用词。"""

    async def check_banned_words(
        self,
        *,
        tenant_id: str,
        library_id: str,
        business_node_id: str,
        text: str,
        field: str,
    ) -> None:
        """检查 ``text`` 是否命中 ``business_node_id`` 所属品牌的禁用词。

        - 命中 → 抛 ``BrandRuleViolationError``（422 ``E2002``）
        - 未命中 / 无品牌 / 品牌档案缺失 / 无禁词 → 静默通过（不阻断）
        """
        ...


__all__ = ["BrandRulePort"]
