"""``RenderMediaPort`` 的 asset 侧实现：自带 engine、自开 UoW，只读 asset 自己的表。"""

from __future__ import annotations

import datetime
from typing import Any

from sparkrise.common.db import session_scope
from sparkrise.modules.asset.application.brandvault_sync import (
    resolve_render_media,
    unusable_timeline_assets,
)


class AssetRenderMediaAdapter:
    def __init__(self, engine: Any) -> None:
        self._engine = engine

    async def resolve(
        self,
        *,
        tenant_id: str,
        library_id: str | None,
        business_node_id: str | None,
        asset_ids: list[str],
    ) -> dict[str, Any]:
        async with session_scope(self._engine) as session:
            return await resolve_render_media(
                session,
                tenant_id=tenant_id,
                library_id=library_id,
                business_node_id=business_node_id,
                asset_ids=asset_ids,
            )

    async def unusable(self, *, tenant_id: str, asset_uids: list[str]) -> list[str]:
        today = datetime.datetime.now(datetime.UTC).date().isoformat()
        async with session_scope(self._engine) as session:
            return await unusable_timeline_assets(
                session, tenant_id=tenant_id, asset_uids=asset_uids, today=today
            )


__all__ = ["AssetRenderMediaAdapter"]
