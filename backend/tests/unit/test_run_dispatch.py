"""run 进 ``queued`` 之后必须有人领：派发链的守门测试。

## 守的是什么缺陷

修之前的事实链（实测）：

1. ``WorkflowRunRepository.start`` / ``transition`` 把 run 推进到 ``queued`` 后**直接返回**
   ——没有 Outbox、没有 ``send_task``；
2. ``runtime/scan_ports._scan_due`` 的注释写着「保持 queued（**不做领取**）」；
3. ``acquire_lease`` 全仓**没有调用方**。

于是任何 202 异步受理都停在 ``queued``：worker 收不到任务、产物永不产生。

## 本文件的三条断言（每条都做过变异验证）

| 断言 | 变异方式 | 结果 |
| --- | --- | --- |
| ``start()`` 返回后 outbox 里有 pending 的 ``RunStateChanged`` | 注释掉 ``transition`` 里的 ``enqueue_dispatch`` | 红 |
| ``confirm_reservation`` 进 queued 时同样入队 | 同上 | 红 |
| ``handle_run_dispatch`` 真把 run 领成 ``running`` 并记 attempt | 注释掉 ``acquire_lease`` | 红 |

**表结构来自 ``db/ddl-*.sql`` 真转换**（``tests/unit/_sqlite_session.py``），
所以写错列名会当场 ``no such column``，不是替身自说自话。
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy.exc import SQLAlchemyError

from sparkrise.common.contracts.envelopes import ModuleName, Scope
from sparkrise.common.run_dispatch import (
    handle_run_dispatch,
    register_run_executor,
    registered_run_executors,
    reset_run_executors,
)
from sparkrise.common.workflow import (
    RUN_DISPATCH_TASKS,
    RUN_STATE_CHANGED_EVENT,
    WorkflowRunRepository,
)

from tests.unit._sqlite_session import SqliteDB

TID = "t1"
WS = "w1"
LIB = "l1"

#: run 派发要用到的表（真 DDL 转 sqlite）
_TABLES = (
    "production_workflow_run",
    "production_workflow_step",
    "production_workflow_attempt",
    "production_workflow_event",
    "production_outbox_event",
)


@pytest.fixture()
def db() -> Any:
    database = SqliteDB(_TABLES)
    yield database
    database.close()


@pytest.fixture(autouse=True)
def _isolate_executors() -> Any:
    reset_run_executors()
    yield
    reset_run_executors()


async def _start_run(db: SqliteDB, **kw: Any) -> dict:
    runs = WorkflowRunRepository("production")
    args = dict(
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
    args.update(kw)
    async with _session(db) as session:
        out = await runs.start(session, **args)
        await session.commit()
    return out


class _session:
    def __init__(self, db: SqliteDB) -> None:
        self._cm = db.session_factory()()

    async def __aenter__(self) -> Any:
        return await self._cm.__aenter__()

    async def __aexit__(self, *exc: Any) -> Any:
        return await self._cm.__aexit__(*exc)


def _pending_events(db: SqliteDB) -> list[dict]:
    rows = db.conn.execute(
        'SELECT event_id, event_type, destination, status, payload'
        '  FROM "production_outbox_event" WHERE status = \'pending\''
    ).fetchall()
    names = [d[0] for d in db.conn.execute(
        'SELECT event_id, event_type, destination, status, payload'
        '  FROM "production_outbox_event" WHERE status = \'pending\''
    ).description]
    return [dict(zip(names, r, strict=False)) for r in rows]


def _envelope(run_id: str, payload: dict | None = None) -> Any:
    from sparkrise.runtime.tasks import TaskEnvelopeV3

    return TaskEnvelopeV3(
        task_id="a" * 32,
        owner=ModuleName.PRODUCTION,
        role="run",
        lane="batch",
        scope=Scope(tenant_id=TID, workspace_id=WS, library_id=LIB),
        run_id=run_id,
        payload=payload
        or {
            "run_type": "production.generate",
            "run_status": "queued",
            "previous_status": "created",
            "aggregate_type": "content_item",
            "aggregate_id": "cnt_1",
            "aggregate_revision": 1,
        },
    )


class TestStartEnqueuesDispatch:
    """``start()`` 返回后：outbox 里必须有这条事件（同一事务）。"""

    async def test_start_writes_pending_run_state_changed(self, db: SqliteDB) -> None:
        out = await _start_run(db)

        assert out["status"] == "queued"
        events = _pending_events(db)
        assert len(events) == 1, f"期望 1 条待投递事件，实际 {events}"

        event = events[0]
        assert event["event_type"] == RUN_STATE_CHANGED_EVENT
        assert event["destination"] == "sr.run.dispatch.production"

        envelope = json.loads(event["payload"])
        # 信封必须能直接被 TaskEnvelopeV3 解包（extra=forbid）
        assert envelope["schema_version"] == "task.v3"
        assert envelope["owner"] == "production"
        assert envelope["role"] == "run"
        assert envelope["lane"] == "batch"
        assert envelope["run_id"] == out["run_id"]
        assert envelope["scope"] == {"tenant_id": TID, "workspace_id": WS, "library_id": LIB}
        assert envelope["payload"]["run_type"] == "production.generate"
        assert envelope["payload"]["run_status"] == "queued"
        assert envelope["payload"]["previous_status"] == "created"

    async def test_envelope_unpacks_into_task_envelope(self, db: SqliteDB) -> None:
        """投递出去的信封必须真的能被 worker 解包——否则任务会被整条拒绝。"""
        from sparkrise.runtime.tasks import TaskEnvelopeV3

        await _start_run(db)
        envelope = json.loads(_pending_events(db)[0]["payload"])
        parsed = TaskEnvelopeV3(**envelope)
        assert parsed.owner is ModuleName.PRODUCTION
        assert parsed.payload["run_type"] == "production.generate"

    async def test_confirm_reservation_enqueues_too(self, db: SqliteDB) -> None:
        """``awaiting_reservation → queued`` 也必须入队（收费类任务走这条）。"""
        out = await _start_run(db, requires_reservation=True)
        assert out["status"] == "awaiting_reservation"
        assert _pending_events(db) == [], "预约还没确认，不该派发"

        runs = WorkflowRunRepository("production")
        async with _session(db) as session:
            await runs.confirm_reservation(
                session, tenant_id=TID, run_id=str(out["run_id"])
            )
            await session.commit()

        events = _pending_events(db)
        assert len(events) == 1
        envelope = json.loads(events[0]["payload"])
        assert envelope["run_id"] == out["run_id"]
        assert envelope["payload"]["previous_status"] == "awaiting_reservation"

    async def test_account_module_has_no_dispatch_target(self, db: SqliteDB) -> None:
        """``account`` 没有 workflow 五件套也没有队列，不派发（不写死名字）。"""
        assert "account" not in RUN_DISPATCH_TASKS
        assert "ai" not in RUN_DISPATCH_TASKS


class TestDispatchRouteTable:
    """命名表必须与 Celery 注册表逐字一致（错一个字符 = 永远无人消费）。"""

    def test_every_target_is_registered_extra_task(self) -> None:
        """``RUN_DISPATCH_TASKS`` 的名字必须在 ``EXTRA_TASK_SPECS`` 里。

        注意两张表的列含义不同：``EXTRA_TASK_SPECS`` 的值是**宿主队列坐标**
        （如 ``asset.parse.media``），``RUN_DISPATCH_TASKS`` 的值是**信封字段**
        （``owner/role/lane`` = ``asset/run/media``）。能对齐的只有「宿主属于同一
        模块」这一条——任务名可路由的前提。
        """
        from sparkrise.runtime.celery_app import EXTRA_TASK_SPECS

        for module, (task_name, owner, role, lane) in RUN_DISPATCH_TASKS.items():
            assert task_name in EXTRA_TASK_SPECS, task_name
            host_owner, _host_role, host_lane = EXTRA_TASK_SPECS[task_name]
            assert host_owner == module, f"{task_name} 的宿主队列必须属于本模块"
            assert host_lane == lane, f"{task_name} 的信封 lane 必须与宿主 lane 一致"
            assert role == "run" and owner == module

    def test_host_queue_exists_in_registry(self) -> None:
        from sparkrise.runtime.celery_app import QUEUE_REGISTRY, host_spec_for

        for task_name in RUN_DISPATCH_TASKS.values():
            host = host_spec_for(task_name[0])
            assert host is not None
            assert host in QUEUE_REGISTRY

    def test_routed_task_names_are_unique(self) -> None:
        names = [v[0] for v in RUN_DISPATCH_TASKS.values()]
        assert len(names) == len(set(names))


class TestHandleRunDispatch:
    """worker 侧：领租约 → queued 变 running → 记 attempt → 交给执行器。"""

    async def test_claims_run_and_records_attempt(self, db: SqliteDB) -> None:
        out = await _start_run(db)
        run_id = str(out["run_id"])

        async with _session(db) as session:
            result = await handle_run_dispatch(session, _envelope(run_id))
            await session.commit()

        assert result["claimed"] is True
        assert result["executed"] is False  # 没注册执行器时明确返回 False
        assert result["reason"] == "no_executor"

        run = db.fetch("production_workflow_run", run_id=run_id)
        assert run is not None
        assert run["status"] == "running", "契约：queued 持租约后必须进 running"
        assert int(run["lease_epoch"]) == 1
        assert run["leased_by"], "必须记下是谁领的"

        attempt = db.fetch("production_workflow_attempt", run_id=run_id)
        assert attempt is not None
        assert int(attempt["attempt_no"]) == 1
        assert attempt["status"] == "running"

        event = db.conn.execute(
            'SELECT event_type, payload FROM "production_workflow_event"'
            ' WHERE run_id = ?',
            (run_id,),
        ).fetchone()
        assert event is not None
        assert event[0] == "RunStateChanged"
        assert json.loads(event[1] if isinstance(event[1], str) else "{}")["status"] == (
            "running"
        )

    async def test_second_delivery_is_not_an_error(self, db: SqliteDB) -> None:
        """Outbox 至少一次投递 → 重复到达必须平静跳过（不能报假失败）。"""
        out = await _start_run(db)
        run_id = str(out["run_id"])

        async with _session(db) as session:
            first = await handle_run_dispatch(session, _envelope(run_id))
            await session.commit()
        async with _session(db) as session:
            second = await handle_run_dispatch(session, _envelope(run_id))
            await session.commit()

        assert first["claimed"] is True
        assert second["claimed"] is False
        assert second["reason"] == "not_claimable"
        assert db.count("production_workflow_attempt", run_id=run_id) == 1
        run = db.fetch("production_workflow_run", run_id=run_id)
        assert int(run["lease_epoch"]) == 1, "重复投递不得重置租约"

    async def test_executor_is_called_and_marked_succeeded(self, db: SqliteDB) -> None:
        calls: list[str] = []

        async def _executor(session: Any, run: dict, envelope: Any, ctx: Any, *, lease: dict) -> dict:
            calls.append(str(run["run_id"]))
            assert int(lease["lease_epoch"]) == 1
            return {"ok": True}

        register_run_executor("production", "production.generate", _executor)
        assert registered_run_executors() == ["production:production.generate"]

        out = await _start_run(db)
        async with _session(db) as session:
            result = await handle_run_dispatch(session, _envelope(str(out["run_id"])))
            await session.commit()

        assert calls == [str(out["run_id"])]
        assert result["executed"] is True
        attempt = db.fetch("production_workflow_attempt", run_id=str(out["run_id"]))
        assert attempt["status"] == "succeeded"

    async def test_executor_failure_moves_run_to_retrying(self, db: SqliteDB) -> None:
        async def _boom(session: Any, run: dict, envelope: Any, ctx: Any, *, lease: dict) -> dict:
            raise SQLAlchemyError("端口未配置")

        register_run_executor("production", "production.generate", _boom)
        out = await _start_run(db)
        run_id = str(out["run_id"])

        with pytest.raises(SQLAlchemyError):
            async with _session(db) as session:
                await handle_run_dispatch(session, _envelope(run_id))
                await session.commit()

        run = db.fetch("production_workflow_run", run_id=run_id)
        assert run["status"] == "retrying", "失败应落 retrying（契约 retrying→queued）"
        attempt = db.fetch("production_workflow_attempt", run_id=run_id)
        assert attempt["status"] == "failed"

    async def test_failure_requeues_with_delay(self, db: SqliteDB) -> None:
        """``retrying`` 到期不会自己复活——失败时必须重投一条延后的派发事件。"""

        async def _boom(session: Any, run: dict, envelope: Any, ctx: Any, *, lease: dict) -> dict:
            raise SQLAlchemyError("boom")

        register_run_executor("production", "production.generate", _boom)
        out = await _start_run(db)
        run_id = str(out["run_id"])

        with pytest.raises(SQLAlchemyError):
            async with _session(db) as session:
                await handle_run_dispatch(session, _envelope(run_id))
                await session.commit()

        rows = db.conn.execute(
            'SELECT status, available_at, event_type FROM "production_outbox_event"'
            ' WHERE aggregate_id = ? ORDER BY aggregate_revision',
            (run_id,),
        ).fetchall()
        assert len(rows) == 2, rows
        assert rows[-1][0] == "pending"
        assert rows[-1][2] == RUN_STATE_CHANGED_EVENT
        # available_at 是「30 秒后」：不是立即重投（否则退避形同虚设）
        assert str(rows[-1][1]) > str(rows[0][1])

    async def test_missing_run_is_a_real_error(self, db: SqliteDB) -> None:
        from sparkrise.common.contracts.errors import NotFoundError

        with pytest.raises(NotFoundError):
            async with _session(db) as session:
                await handle_run_dispatch(session, _envelope("run_missing"))


class TestProductionRunExecutorFinishesRun:
    """业务任务到终态时，run 必须一起收尾（否则又是「领到了但不结束」）。"""

    async def test_failed_task_finishes_run_as_failed(self, db: SqliteDB) -> None:
        from sparkrise.modules.production.application.run_executor import (
            _finish_if_done,
        )

        out = await _start_run(db)
        run_id = str(out["run_id"])
        # 造一个「已进入 running、租约 epoch=1」的 run
        db.conn.execute(
            'UPDATE "production_workflow_run" SET status = \'running\','
            ' lease_epoch = 1, leased_by = \'w\', revision = 3 WHERE run_id = ?',
            (run_id,),
        )

        async with _session(db) as session:
            result = await _finish_if_done(
                session,
                tenant_id=TID,
                run_id=run_id,
                lease={"lease_epoch": 1},
                result={"status": "failed", "unchanged": True},
            )
            await session.commit()

        assert result["run_status"] == "failed"
        run = db.fetch("production_workflow_run", run_id=run_id)
        assert run["status"] == "failed"
        assert run["error_code"] == "E3001"

    async def test_in_progress_task_leaves_run_running(self, db: SqliteDB) -> None:
        from sparkrise.modules.production.application.run_executor import (
            _finish_if_done,
        )

        out = await _start_run(db)
        run_id = str(out["run_id"])
        db.conn.execute(
            'UPDATE "production_workflow_run" SET status = \'running\','
            ' lease_epoch = 1, leased_by = \'w\', revision = 3 WHERE run_id = ?',
            (run_id,),
        )

        async with _session(db) as session:
            await _finish_if_done(
                session,
                tenant_id=TID,
                run_id=run_id,
                lease={"lease_epoch": 1},
                result={"status": "generating", "progress": 40},
            )
            await session.commit()

        run = db.fetch("production_workflow_run", run_id=run_id)
        assert run["status"] == "running", "未完成的任务不能把 run 收尾"
