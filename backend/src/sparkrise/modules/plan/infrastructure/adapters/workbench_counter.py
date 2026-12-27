"""plan 待确认规划计数（workbench 四卡之一）。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from sparkrise.common.db import session_scope


class PlanPendingConfirmationCounter:
    """数 ``plan_plan`` 里 status='draft' 且未删除的计划。"""

    def __init__(self, engine: Any) -> None:
        self._engine = engine

    async def count(self, *, tenant_id: str, library_id: str) -> int:
        async with session_scope(self._engine) as db:
            row = await db.execute(
                text(
                    "SELECT COUNT(*) FROM plan_plan"
                    " WHERE tenant_id = :t AND library_id = :l"
                    " AND status = 'draft' AND deleted_at IS NULL"
                ),
                {"t": tenant_id, "l": library_id},
            )
            return int(row.scalar_one())


__all__ = ["PlanPendingConfirmationCounter"]
