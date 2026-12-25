"""`BusinessNodeLookupPort` 的 asset 实现（自带 UoW，不共享调用方 Session）。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from sparkrise.common.db import session_scope


class AssetBusinessNodeLookupAdapter:
    """只读：`asset_business_node` 存在性复核。"""

    def __init__(self, engine: Any) -> None:
        self.engine = engine

    async def node_exists(
        self,
        *,
        tenant_id: str,
        library_id: str,
        node_id: str,
        workspace_id: str | None = None,
    ) -> bool:
        async with session_scope(self.engine) as db:
            row = (
                await db.execute(
                    text(
                        "SELECT 1 FROM asset_business_node"
                        " WHERE tenant_id = :t AND library_id = :lib"
                        "   AND node_id = :nid AND deleted_at IS NULL"
                        + (" AND workspace_id = :w" if workspace_id else "")
                    ),
                    {
                        "t": tenant_id,
                        "lib": library_id,
                        "nid": node_id,
                        **({"w": workspace_id} if workspace_id else {}),
                    },
                )
            ).first()
            return row is not None
