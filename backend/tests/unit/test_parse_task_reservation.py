"""付费解析的预约持久化：reservation_id/reserved 落 asset_parse_task（66 BUG-10）。

## 守的缺陷

AS-16 ingest 建 run 后不冻结点数、不持久化 reservation_id，runner 收尾时
无法 settle/release。本测试验证 ``ParseTaskRepository.create`` 能把预约写进
``asset_parse_task`` 并由 ``get_by_run_id`` 读回。
"""

from __future__ import annotations

from typing import Any

import pytest

from sparkrise.modules.asset.infrastructure.persistence.processing_repository import (
    ParseTaskRepository,
)

from tests.unit._sqlite_session import SqliteDB

TID = "t1"

_TABLES = ("asset_parse_task",)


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


async def _create(db: SqliteDB, *, reservation_id: str | None, reserved: int | None) -> None:
    repo = ParseTaskRepository()
    async with _session(db) as session:
        await repo.create(
            session,
            tenant_id=TID,
            workspace_id="w1",
            library_id="l1",
            business_node_id="node1",
            asset_id="a1",
            asset_version_id="v1",
            workflow_run_id="run1",
            last_run_version=1,
            points_reservation_id=reservation_id,
            points_reserved=reserved,
        )
        await session.commit()


class TestParseTaskReservation:
    async def test_create_with_reservation_roundtrip(self, db: SqliteDB) -> None:
        await _create(db, reservation_id="res1", reserved=12)
        repo = ParseTaskRepository()
        async with _session(db) as session:
            task = await repo.get_by_run_id(session, tenant_id=TID, run_id="run1")
        assert task is not None
        assert task["points_reservation_id"] == "res1"
        assert task["points_reserved"] == 12

    async def test_create_without_reservation_returns_none(self, db: SqliteDB) -> None:
        # 缺价期受理的历史 run 没有预约：两列都 NULL，runner 据此跳过结算
        await _create(db, reservation_id=None, reserved=None)
        repo = ParseTaskRepository()
        async with _session(db) as session:
            task = await repo.get_by_run_id(session, tenant_id=TID, run_id="run1")
        assert task is not None
        assert task["points_reservation_id"] is None
        assert task["points_reserved"] is None
