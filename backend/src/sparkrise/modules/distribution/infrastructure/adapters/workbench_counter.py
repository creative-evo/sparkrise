"""distribution 待发布内容计数（workbench 四卡之一）。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from sparkrise.common.db import session_scope


class DistributionPendingPublishCounter:
    """数 ``distribution_publish_task`` 里未终态（queued/publishing/pending_review）的任务。"""

    def __init__(self, engine: Any) -> None:
        self._engine = engine

    async def count(self, *, tenant_id: str, library_id: str) -> int:
        async with session_scope(self._engine) as db:
            row = await db.execute(
                text(
                    "SELECT COUNT(*) FROM distribution_publish_task"
                    " WHERE tenant_id = :t AND library_id = :l"
                    " AND status IN ('queued', 'publishing', 'pending_review')"
                ),
                {"t": tenant_id, "l": library_id},
            )
            return int(row.scalar_one())


__all__ = ["DistributionPendingPublishCounter"]
