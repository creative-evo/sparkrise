"""insight 数据报告计数（workbench 四卡之一）。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from sparkrise.common.db import session_scope


class InsightReportCounter:
    """数 ``insight_report`` 里 status='ready' 的报告。"""

    def __init__(self, engine: Any) -> None:
        self._engine = engine

    async def count(self, *, tenant_id: str, library_id: str) -> int:
        async with session_scope(self._engine) as db:
            row = await db.execute(
                text(
                    "SELECT COUNT(*) FROM insight_report"
                    " WHERE tenant_id = :t AND library_id = :l AND status = 'ready'"
                ),
                {"t": tenant_id, "l": library_id},
            )
            return int(row.scalar_one())


__all__ = ["InsightReportCounter"]
