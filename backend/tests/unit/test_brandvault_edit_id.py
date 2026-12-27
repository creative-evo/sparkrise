"""渲染侧 BV 外部编辑 ID 持久化：重投恢复时只查单、不重复 submit（66 §28 / GAP-05）。

## 守的缺陷

``BrandvaultRenderAdapter`` 旧实现把 ``submit_edit`` 返回的 BV ``edit_id`` 只放在进程内，
worker 崩溃重启后重投会重复 ``submit_edit``，违反「已知 ID 只 GET、未知提交冻结」。

## 断言

``EditVersionRepository.set_brandvault_edit_id`` 按 ``render_run_id`` 持久化后，
``get_brandvault_edit_id`` 能读回；无记录返回 ``None``。
"""

from __future__ import annotations

from typing import Any

import pytest

from sparkrise.modules.production.infrastructure.persistence.repositories import (
    EditVersionRepository,
)

from tests.unit._sqlite_session import SqliteDB

TID = "t1"

_TABLES = ("production_edit_version",)


def _seed(db: SqliteDB, render_run_id: str) -> None:
    db.seed(
        "production_edit_version",
        tenant_id=TID,
        workspace_id="w1",
        edit_id=f"edt_{render_run_id}",
        library_id="l1",
        task_id="task1",
        version_no=1,
        replaced_clips="[]",
        subtitles="[]",
        tracks="[]",
        style_params="{}",
        created_at="2026-01-01T00:00:00",
        updated_at="2026-01-01T00:00:00",
        timeline_schema_version="v1",
        timeline_hash=b"\x00" * 32,
        source_snapshot="{}",
        render_run_id=render_run_id,
        last_run_version=1,
        business_node_id="node1",
    )


@pytest.fixture()
def db() -> Any:
    database = SqliteDB(_TABLES)
    yield database
    database.close()


class _session:
    def __init__(self, db: SqliteDB) -> None:
        self._cm = db.session_factory()()

    async def __aenter__(self) -> Any:
        return await self._cm.__aenter__()

    async def __aexit__(self, *exc: Any) -> Any:
        return await self._cm.__aexit__(*exc)


class TestBrandvaultEditIdPersistence:
    async def test_set_then_get(self, db: SqliteDB) -> None:
        _seed(db, "run1")
        repo = EditVersionRepository()
        async with _session(db) as session:
            await repo.set_brandvault_edit_id(
                session, tenant_id=TID, render_run_id="run1", brandvault_edit_id="bve1"
            )
            await session.commit()
            got = await repo.get_brandvault_edit_id(
                session, tenant_id=TID, render_run_id="run1"
            )
        assert got == "bve1"

    async def test_missing_returns_none(self, db: SqliteDB) -> None:
        _seed(db, "run1")
        repo = EditVersionRepository()
        async with _session(db) as session:
            got = await repo.get_brandvault_edit_id(
                session, tenant_id=TID, render_run_id="run_missing"
            )
        assert got is None
