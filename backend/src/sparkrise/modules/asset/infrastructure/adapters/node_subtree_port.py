"""``NodeSubtreePort`` 的本地适配器（用 asset 闭包表）。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from sparkrise.common.db import session_scope


class AssetNodeSubtreePort:
    """用 ``asset_business_node_closure`` 判断子树归属。"""

    def __init__(self, engine: Any) -> None:
        self._engine = engine

    async def is_in_subtree(
        self,
        *,
        tenant_id: str,
        library_id: str,
        node_id: str,
        ancestor_node_id: str,
    ) -> bool:
        async with session_scope(self._engine) as db:
            row = await db.execute(
                text(
                    "SELECT 1 FROM asset_business_node_closure"
                    " WHERE tenant_id = :t AND library_id = :l"
                    " AND descendant_node_id = :n AND ancestor_node_id = :a"
                    " LIMIT 1"
                ),
                {
                    "t": tenant_id,
                    "l": library_id,
                    "n": node_id,
                    "a": ancestor_node_id,
                },
            )
            return row.scalar_one_or_none() is not None


__all__ = ["AssetNodeSubtreePort"]
