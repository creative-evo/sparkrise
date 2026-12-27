"""``BrandRulePort`` 的本地适配器（asset 侧唯一实现）。

按 ``business_node_id`` 换算品牌 → 读品牌档案 ``banned_words`` →
``compliance.evaluate`` 做确定性禁用词检查，命中抛 ``BrandRuleViolationError``。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sparkrise.common.contracts.errors import BrandRuleViolationError
from sparkrise.common.db import session_scope
from sparkrise.modules.asset.application.brandvault_sync import brand_for_node
from sparkrise.modules.asset.application.compliance import (
    BannedWords,
    ReviewInput,
    evaluate,
)
from sparkrise.modules.asset.infrastructure.persistence.profile_repository import (
    BrandProfileRepository,
)


class AssetBrandRulePort:
    """用 asset 自己的仓储与合规引擎实现 ``BrandRulePort``。"""

    def __init__(self, engine: Any) -> None:
        self._engine = engine

    async def check_banned_words(
        self,
        *,
        tenant_id: str,
        library_id: str,
        business_node_id: str,
        text: str,
        field: str,
    ) -> None:
        if not text or not business_node_id:
            return
        async with session_scope(self._engine) as db:
            brand = await brand_for_node(
                db, tenant_id=tenant_id, library_id=library_id, node_id=business_node_id
            )
            if brand is None:
                return
            profile = await BrandProfileRepository().get(
                db, tenant_id=tenant_id, brand_id=brand
            )
        if profile is None or profile.get("deleted_at") is not None:
            # 品牌档案缺失/已删：规则不可用。这里不阻断（完整合规走 AI-06），
            # 只做文本禁用词这一确定性规则。
            return
        banned = profile.get("banned_words") or {}
        zh = list(banned.get("zh") or [])
        en = list(banned.get("en") or [])
        if not zh and not en:
            return  # 已注册但无禁词，不是规则缺失
        review = ReviewInput(
            source_ref=f"{field}:{business_node_id}"[:512],
            text=text[:8000],
            purpose="publish",
            brand_id=brand,
            banned_words=BannedWords(zh=zh, en=en),
            evaluated_at=datetime.now(UTC).isoformat(),
        )
        result = evaluate(review)
        if result.decision != "reject":
            return
        hit_word = ""
        if result.violations:
            msg = result.violations[0].safe_message
            hit_word = msg.rsplit("：", 1)[-1] if "：" in msg else ""
        raise BrandRuleViolationError(
            message=(
                f"内容命中品牌禁用词「{hit_word}」（字段：{field}）"
                if hit_word
                else f"内容命中品牌禁用词（字段：{field}）"
            )
        )


__all__ = ["AssetBrandRulePort"]
