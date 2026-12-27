"""production 生成中任务计数（workbench 四卡之一）。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from sparkrise.common.db import session_scope


class ProductionGeneratingTaskCounter:
    """数 ``production_generate_task`` 里 status='generating' 的任务。"""

    def __init__(self, engine: Any) -> None:
        self._engine = engine

    async def count(self, *, tenant_id: str, library_id: str) -> int:
        async with session_scope(self._engine) as db:
            row = await db.execute(
                text(
                    "SELECT COUNT(*) FROM production_generate_task"
                    " WHERE tenant_id = :t AND library_id = :l AND status = 'generating'"
                ),
                {"t": tenant_id, "l": library_id},
            )
            return int(row.scalar_one())


__all__ = ["ProductionGeneratingTaskCounter"]
