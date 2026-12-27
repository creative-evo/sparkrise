"""过期租约回收必须补写派发事件：回收后 run 能被重新领取。

## 守的缺陷

``_scan_due`` / ``reap_expired_leases`` 旧实现把 ``running`` 且租约过期的
run 转回 ``queued``，但**不写 ``RunStateChanged`` 事件**——``acquire_lease``
的唯一调用方 ``handle_run_dispatch`` 只被 Outbox 事件触发，于是被回收的
run 停在 ``queued`` 永久卡住，产物永不产生。

## 断言（做过变异验证）

``reap_expired_leases`` 回收后：run 状态回到 ``queued``，且 outbox 里新增
一条 ``RunStateChanged``（``previous_status="running"``）；只回收租约过期的，
不动仍活跃的。
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest

from sparkrise.common.workflow import (
    RUN_STATE_CHANGED_EVENT,
    WorkflowRunRepository,
)

from tests.unit._sqlite_session import SqliteDB

TID = "t1"
WS = "w1"
LIB = "l1"

_TABLES = (
    "production_workflow_run",
    "production_workflow_step",
    "production_workflow_attempt",
    "production_workflow_event",
    "production_outbox_event",
)

#: 恒早于 now 的过期租约时刻（ISO 字符串比较即时间比较）。
_PAST = "2000-01-01T00:00:00"
#: 恒晚于 now 的活跃租约时刻。
_FUTURE = "2999-01-01T00:00:00"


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


async def _start_run(db: SqliteDB) -> dict:
    runs = WorkflowRunRepository("production")
    async with _session(db) as session:
        out = await runs.start(
            session,
            tenant_id=TID,
            run_type="production.generate",
            aggregate_type="content_item",
            aggregate_id="cnt_1",
            aggregate_revision=1,
            command_id="cmd-1",
            input_payload={"content_id": "cnt_1"},
            max_steps=8,
            max_tokens=1000,
            max_cost=Decimal("0"),
            workspace_id=WS,
            library_id=LIB,
            business_node_id=LIB,
        )
        await session.commit()
    return out


def _set_lease(db: SqliteDB, run_id: str, lease_until: str) -> None:
    """把 run 置成 ``running`` 并给定 ``lease_until``（模拟 worker 领走后的租约）。"""
    db.conn.execute(
        'UPDATE "production_workflow_run"'
        " SET status = ?, lease_until = ?, lease_token = ?, leased_by = ?"
        " WHERE run_id = ?",
        ("running", lease_until, "tok", "worker", run_id),
    )


def _pending_run_state_changed(db: SqliteDB) -> list[dict]:
    rows = db.conn.execute(
        "SELECT event_type, destination, payload"
        ' FROM "production_outbox_event" WHERE status = \'pending\''
    ).fetchall()
    names = [d[0] for d in db.conn.execute(
        "SELECT event_type, destination, payload"
        ' FROM "production_outbox_event" WHERE status = \'pending\''
    ).description]
    return [dict(zip(names, r, strict=False)) for r in rows]


class TestReapWritesDispatch:
    async def test_reap_writes_pending_run_state_changed(self, db: SqliteDB) -> None:
        out = await _start_run(db)
        assert out["status"] == "queued"
        # start 已写 1 条 queued 事件
        assert len(_pending_run_state_changed(db)) == 1

        # 模拟 worker 崩溃后租约过期
        _set_lease(db, out["run_id"], _PAST)

        runs = WorkflowRunRepository("production")
        async with _session(db) as session:
            n = await runs.reap_expired_leases(session, limit=50)
            await session.commit()

        assert n == 1

        # run 回到 queued
        row = db.conn.execute(
            'SELECT status FROM "production_workflow_run" WHERE run_id = ?',
            (out["run_id"],),
        ).fetchone()
        assert row[0] == "queued"

        # 新增一条 RunStateChanged 事件，previous_status=running
        after = _pending_run_state_changed(db)
        assert len(after) == 2
        payloads = [json.loads(e["payload"]) for e in after]
        running_events = [
            p for p in payloads if p["payload"]["previous_status"] == "running"
        ]
        assert len(running_events) == 1
        assert running_events[0]["payload"]["run_status"] == "queued"

    async def test_reap_only_expired(self, db: SqliteDB) -> None:
        """只回收租约过期的，不动仍活跃的。"""
        out = await _start_run(db)
        _set_lease(db, out["run_id"], _FUTURE)

        runs = WorkflowRunRepository("production")
        async with _session(db) as session:
            n = await runs.reap_expired_leases(session, limit=50)
            await session.commit()

        assert n == 0
        row = db.conn.execute(
            'SELECT status FROM "production_workflow_run" WHERE run_id = ?',
            (out["run_id"],),
        ).fetchone()
        assert row[0] == "running"
