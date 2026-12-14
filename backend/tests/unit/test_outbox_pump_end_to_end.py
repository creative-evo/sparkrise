"""Outbox 投递的**端到端**验证：control 一轮 → 事件真的到 transport → 状态变 sent。

## 为什么另起一个文件

`test_llm_dispatch_and_result.py` 证明的是「**泵被调用了**」；
本文件证明的是「**事件真的出去了**」——用真表结构 + 真 `OutboxRepository`
SQL + 真 `OutboxDispatcher`，只把最终的网络层换成 ``InMemoryTransport``。

`final-audit` 曾指出 `MultiModuleDispatcher` / `CeleryTransport` 全仓零实例化，
`scan_ports._scan_outbox` 又把投递责任推给"worker"（而 worker 没有这段），
于是所有模块的 outbox 事件永远停在 ``pending``。这条链路只要有任一环没接，
现象都是「事件不流动」，所以必须从 control 的 `run_once` 一路测到 transport。

## 表加了一个状态说明

DDL / 代码里 outbox 的终态是 **``sent``**（``OUTBOX_STATUS`` =
pending/sending/sent/failed/dead），**没有 ``dispatched``**。
任务里说"变成 dispatched"，实际落库值是 ``sent`` + ``sent_at`` 非空。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

import sparkrise.runtime.outbox_pump as pump_mod
from sparkrise.common.contracts.envelopes import ModuleName
from sparkrise.modules.ai.application.dispatch import build_provider_task_envelope
from sparkrise.runtime.control import ControlLoop
from sparkrise.runtime.outbox_dispatch import InMemoryTransport
from sparkrise.runtime.outbox_pump import OutboxPump
from sparkrise.runtime.tasks import TaskEnvelopeV3
from tests.unit._sqlite_session import SqliteDB, SqliteSession

TID = "t1"
NOW = datetime.now(UTC)


def _settings() -> Any:
    from sparkrise.common.config.settings import Settings

    return Settings(
        release_id="t1",
        db_user="sr",
        db_password="pwd",
        redis_cache_password="pwd",
        redis_work_password="pwd",
        workload="control",
        db_pool_size=2,
    )


def _seed_event(
    db: SqliteDB,
    *,
    event_id: str = "evt_1",
    status: str = "pending",
    available_at: datetime | None = None,
    destination: str = "sr.ai.provider.batch",
) -> dict[str, Any]:
    envelope = build_provider_task_envelope(
        tenant_id=TID,
        call_id="cal_1",
        lane="batch",
        request_payload={"prompt": "写一句 slogan"},
        run_id="run1",
    )
    db.seed(
        "ai_outbox_event",
        event_id=event_id,
        tenant_id=TID,
        workspace_id=None,
        library_id=None,
        aggregate_type="ai_provider_call",
        aggregate_id="cal_1",
        aggregate_revision=1,
        event_type="ai.call.requested",
        schema_version=1,
        destination=destination,
        payload=json.dumps(envelope),
        status=status,
        available_at=available_at or (NOW - timedelta(seconds=1)),
        attempts=0,
        delivery_lease_token=None,
        lease_until=None,
        sent_at=None,
        last_error=None,
        created_at=NOW,
        updated_at=NOW,
        revision=1,
        scope_kind="tenant",
        scope_key=TID,
        business_node_id=None,
    )
    return envelope


def _swap_transport(pump: OutboxPump, transport: Any) -> Any:
    """换掉 transport —— **两处都要换**。

    ``OutboxPump.transport`` 只是属性；``MultiModuleDispatcher`` 在构造时
    把 transport 存成字段，`dispatch_all` 每轮拿它 new ``OutboxDispatcher``。
    只改 pump 上的那个，测试会以为"投递失败了但没记录"。
    """
    pump.transport = transport
    pump.dispatcher.transport = transport
    return transport


@pytest.fixture
def patched_pump(monkeypatch: pytest.MonkeyPatch) -> OutboxPump:
    """把 pump 的会话工厂换成 sqlite 替身（transport 用内存实现记录消息）。"""
    db = SqliteDB(("ai_outbox_event",))
    pump = OutboxPump(object(), InMemoryTransport(), modules=(ModuleName.AI,))  # type: ignore[arg-type]

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _scope(engine: Any) -> Any:
        session = SqliteSession(db.conn)
        yield session

    monkeypatch.setattr(pump_mod, "session_scope", _scope)
    pump.db = db  # type: ignore[attr-defined]
    return pump


class TestControlRoundDeliversToTransport:
    def test_pending_event_reaches_transport_and_is_marked_sent(
        self, patched_pump: OutboxPump
    ) -> None:
        import asyncio

        db: SqliteDB = patched_pump.db  # type: ignore[attr-defined]
        envelope = _seed_event(db)

        loop = ControlLoop(settings=_settings(), outbox=patched_pump)
        asyncio.run(loop.run_once())

        transport: InMemoryTransport = patched_pump.transport  # type: ignore[assignment]
        assert len(transport.sent) == 1
        msg = transport.sent[0]
        # destination 必须是**已注册的任务名**
        assert msg["destination"] == "sr.ai.provider.batch"
        # payload 必须是 worker 能解包的信封
        assert TaskEnvelopeV3(**msg["payload"]).payload == envelope["payload"]
        assert TaskEnvelopeV3(**msg["payload"]).scope.tenant_id == TID

        row = db.fetch("ai_outbox_event", event_id="evt_1")
        assert row["status"] == "sent"
        assert row["sent_at"] is not None
        assert row["delivery_lease_token"] is None
        assert row["lease_until"] is None
        assert int(row["attempts"]) == 1   # claim_batch 领取时 +1
        assert loop.stats["outbox_sent"] == 1

    def test_sent_event_is_not_delivered_again(
        self, patched_pump: OutboxPump
    ) -> None:
        import asyncio

        db: SqliteDB = patched_pump.db  # type: ignore[attr-defined]
        _seed_event(db)

        loop = ControlLoop(settings=_settings(), outbox=patched_pump)
        asyncio.run(loop.run_once())
        asyncio.run(loop.run_once())

        transport: InMemoryTransport = patched_pump.transport  # type: ignore[assignment]
        assert len(transport.sent) == 1, "已 sent 的事件不能被再投一次"

    def test_lease_held_event_is_not_stolen(self, patched_pump: OutboxPump) -> None:
        """别人持有租约（``lease_until`` 未到）→ 本轮不碰它。"""
        import asyncio

        db: SqliteDB = patched_pump.db  # type: ignore[attr-defined]
        _seed_event(db, status="sending")
        db.conn.execute(
            'UPDATE "ai_outbox_event" SET "delivery_lease_token" = ?,'
            ' "lease_until" = ? WHERE "event_id" = ?',
            ("tok_other", (NOW + timedelta(minutes=5)).isoformat(), "evt_1"),
        )

        asyncio.run(ControlLoop(settings=_settings(), outbox=patched_pump).run_once())

        transport: InMemoryTransport = patched_pump.transport  # type: ignore[assignment]
        assert transport.sent == []
        assert db.fetch("ai_outbox_event", event_id="evt_1")["status"] == "sending"

    def test_failed_event_is_retried(self, patched_pump: OutboxPump) -> None:
        """``failed`` 且 ``available_at`` 已到 → 会被重新领取（重试路径）。"""
        import asyncio

        db: SqliteDB = patched_pump.db  # type: ignore[attr-defined]
        _seed_event(db, status="failed")

        asyncio.run(ControlLoop(settings=_settings(), outbox=patched_pump).run_once())

        transport: InMemoryTransport = patched_pump.transport  # type: ignore[assignment]
        assert len(transport.sent) == 1
        row = db.fetch("ai_outbox_event", event_id="evt_1")
        assert row["status"] == "sent"
        assert int(row["attempts"]) == 1

    def test_sending_with_expired_lease_is_left_to_the_scan_port(
        self, patched_pump: OutboxPump
    ) -> None:
        """``sending`` + 租约过期：**投递器不碰**，回收是 ``_scan_outbox`` 的职责。

        ``claim_batch`` 只认 ``pending``/``failed``。卡在 ``sending`` 的事件
        必须先被 control 的扫描端口放回 ``pending``（``scan_ports.py``
        ``_scan_outbox``），下一轮才可能被投——这就是「发送成功但标记前崩溃
        → 重投」的**重复投递来源**。
        """
        import asyncio

        db: SqliteDB = patched_pump.db  # type: ignore[attr-defined]
        _seed_event(db, status="sending")
        db.conn.execute(
            'UPDATE "ai_outbox_event" SET "delivery_lease_token" = ?,'
            ' "lease_until" = ? WHERE "event_id" = ?',
            ("tok_dead", (NOW - timedelta(minutes=5)).isoformat(), "evt_1"),
        )

        asyncio.run(ControlLoop(settings=_settings(), outbox=patched_pump).run_once())

        transport: InMemoryTransport = patched_pump.transport  # type: ignore[assignment]
        assert transport.sent == [], "投递器不该抢 sending 状态的事件"
        assert db.fetch("ai_outbox_event", event_id="evt_1")["status"] == "sending"

    def test_transport_failure_marks_failed_not_sent(
        self, patched_pump: OutboxPump
    ) -> None:
        import asyncio

        db: SqliteDB = patched_pump.db  # type: ignore[attr-defined]
        _seed_event(db)
        _swap_transport(patched_pump, InMemoryTransport(fail_times=1))

        asyncio.run(ControlLoop(settings=_settings(), outbox=patched_pump).run_once())

        row = db.fetch("ai_outbox_event", event_id="evt_1")
        assert row["status"] == "failed"
        assert "投递失败" in (row["last_error"] or "")
        assert row["sent_at"] is None

    def test_one_bad_event_does_not_block_the_batch(
        self, patched_pump: OutboxPump
    ) -> None:
        """毒消息只影响自己（失败 → failed），后面的照常 sent。"""
        import asyncio

        db: SqliteDB = patched_pump.db  # type: ignore[attr-defined]
        _seed_event(db, event_id="evt_bad")
        _seed_event(db, event_id="evt_ok")
        db.conn.execute(
            'UPDATE "ai_outbox_event" SET "available_at" = ? WHERE "event_id" = ?',
            ((NOW - timedelta(minutes=2)).isoformat(), "evt_bad"),
        )
        _swap_transport(
            patched_pump,
            InMemoryTransport(fail_times=1, fail_destination="sr.ai.provider.batch"),
        )

        asyncio.run(ControlLoop(settings=_settings(), outbox=patched_pump).run_once())

        statuses = {
            r["event_id"]: r["status"]
            for r in db.conn.execute(
                'SELECT "event_id", "status" FROM "ai_outbox_event"'
            ).fetchall()
            for r in [{"event_id": r[0], "status": r[1]}]
        }
        assert statuses["evt_bad"] == "failed"
        assert statuses["evt_ok"] == "sent"


class _FakeCeleryApp:
    """记录 ``send_task``（Celery 的同步入口）。"""

    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []

    def send_task(self, name: str, kwargs: dict[str, Any]) -> None:
        self.sent.append((name, kwargs))


class TestUnroutableDestination:
    """名字不存在的 destination 必须**显式失败**，不能"投出去就当送达"。"""

    async def test_celery_transport_rejects_unknown_name(self) -> None:
        from sparkrise.runtime.outbox_dispatch import (
            CeleryTransport,
            UnroutableDestination,
        )

        app = _FakeCeleryApp()
        transport = CeleryTransport(app)  # 默认取 QUEUE_REGISTRY
        with pytest.raises(UnroutableDestination, match="sr.nope.nope.batch"):
            await transport.send(destination="sr.nope.nope.batch", payload={})
        assert app.sent == [], "未知名字不该真的 send_task"

    async def test_registered_name_still_sends(self) -> None:
        from sparkrise.runtime.outbox_dispatch import CeleryTransport

        app = _FakeCeleryApp()
        await CeleryTransport(app).send(
            destination="sr.ai.provider.batch", payload={"a": 1}
        )
        assert app.sent == [("sr.ai.provider.batch", {"a": 1})]

    def test_unroutable_event_goes_dead_in_one_attempt(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """走完 control 一轮：status 直接 dead，`last_error` 说明原因。"""
        import asyncio

        from sparkrise.runtime.outbox_dispatch import CeleryTransport

        db = SqliteDB(("ai_outbox_event",))
        _seed_event(db, destination="sr.nope.nope.batch")

        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _scope(engine: Any) -> Any:
            yield SqliteSession(db.conn)

        monkeypatch.setattr(pump_mod, "session_scope", _scope)

        app = _FakeCeleryApp()
        pump = OutboxPump(
            object(),  # type: ignore[arg-type]
            CeleryTransport(app),
            modules=(ModuleName.AI,),
        )
        asyncio.run(ControlLoop(settings=_settings(), outbox=pump).run_once())

        row = db.fetch("ai_outbox_event", event_id="evt_1")
        assert row["status"] == "dead"
        assert "UnroutableDestination" in (row["last_error"] or "")
        assert "已注册" in (row["last_error"] or "")
        assert app.sent == []
