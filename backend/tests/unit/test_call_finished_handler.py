"""``ai.call.finished`` 下行通知：载荷契约 + 消费者 + 端到端到货。

## 为什么要这一组测试

`finish_call` 一直往 outbox 写 `ai.call.finished`，但：
1. 它不是 13 个队列任务名之一 → Celery 不认，消息被丢弃；
2. 载荷是**自由 dict**（`**(outbox_payload or {})`）→ 消费端无契约可依。

现在：任务名注册在 `EXTRA_TASK_SPECS`（宿主 `ai.provider.batch` 队列）、
载荷收紧成 `CallFinishedPayload`（`extra="forbid"`）、消费者写 inbox 回执。

## 本文件刻意区分两件事

| 断言 | 守的是 |
| --- | --- |
| 载荷形状（拒绝多余字段/非法状态/非法金额） | 产端与消费端共用一个模型，改字段两边一起可见 |
| 消费者写回执 + 重复投递不重复处理 | 至少一次投递 → 恰好一次处理 |
| **消息真能从 outbox 走到 handler** | 不是"注册了个名字"，而是"这条路能通" |
| handler 返回值带 `downstream="todo"` | **不假装做了业务**（下游 asset/production 还没接） |
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError as PydanticValidationError

import sparkrise.runtime.outbox_pump as pump_mod
from sparkrise.common.contracts.envelopes import ModuleName, Scope
from sparkrise.common.contracts.errors import ForbiddenError
from sparkrise.modules.ai.application.dispatch import (
    DESTINATION_CALL_FINISHED,
    build_call_finished_envelope,
)
from sparkrise.modules.ai.application.finished_handler import (
    CallFinishedPayload,
    handle_call_finished,
)
from sparkrise.runtime import tasks as runtime_tasks
from sparkrise.runtime.celery_app import EXTRA_TASK_SPECS, host_spec_for
from sparkrise.runtime.outbox_dispatch import InMemoryTransport
from sparkrise.runtime.outbox_pump import OutboxPump
from sparkrise.runtime.tasks import REGISTERED_TASKS, TaskEnvelopeV3
from tests.unit._sqlite_session import SqliteDB, SqliteSession

TID = "t1"
NOW = datetime.now(UTC)

_BUSINESS: dict[str, Any] = {
    "call_id": "cal_1",
    "tenant_id": TID,
    "caller_service": "production",
    "parent_run_id": "run1",
    "parent_step_key": "step1",
    "provider_code": "openai",
    "status": "succeeded",
    "actual_cost": "0.120000",
    "currency": "CNY",
    "result_ref": "artifacts/t1/ai/provider-calls/cal_1.json",
}


def _envelope(**over: Any) -> TaskEnvelopeV3:
    body = build_call_finished_envelope(
        tenant_id=TID,
        call_id="cal_1",
        payload=CallFinishedPayload(**_BUSINESS),
        run_id="run1",
        step_id="step1",
    )
    body.update(over)
    return TaskEnvelopeV3(**body)


# ---------------------------------------------------------------------------
# 1. 载荷契约
# ---------------------------------------------------------------------------


class TestCallFinishedPayload:
    def test_accepts_contract_shape(self) -> None:
        p = CallFinishedPayload(**_BUSINESS)
        assert p.status == "succeeded"
        assert p.result_ref.endswith("cal_1.json")

    def test_result_ref_optional(self) -> None:
        body = dict(_BUSINESS)
        body["result_ref"] = None
        assert CallFinishedPayload(**body).result_ref is None

    @pytest.mark.parametrize(
        ("over", "why"),
        [
            ({"extra_note": "自由 dict 时代留下的字段"}, "多余字段"),
            ({"status": "running"}, "非终态"),
            ({"actual_cost": 0.12}, "金额必须是字符串（float 会漂移）"),
            ({"actual_cost": "abc"}, "非数字金额"),
            ({"currency": "RMBX"}, "币种必须 3 位"),
            ({"call_id": ""}, "空 call_id"),
            ({"result_ref": "x" * 1025}, "result_ref 超列宽"),
        ],
    )
    def test_rejects_bad_payload(self, over: dict[str, Any], why: str) -> None:
        with pytest.raises(PydanticValidationError):
            CallFinishedPayload(**{**_BUSINESS, **over})

    def test_envelope_is_valid_task_envelope(self) -> None:
        env = _envelope()
        assert env.payload["call_id"] == "cal_1"
        assert env.owner is ModuleName.AI
        # task_id 由 call_id 稳定派生（重投不变），换 call_id 才变
        assert env.task_id == _envelope().task_id
        other = build_call_finished_envelope(
            tenant_id=TID,
            call_id="cal_2",
            payload=CallFinishedPayload(**{**_BUSINESS, "call_id": "cal_2"}),
        )
        assert other["task_id"] != env.task_id


# ---------------------------------------------------------------------------
# 2. 消费者：回执 + 幂等 + 不假装做业务
# ---------------------------------------------------------------------------


class TestHandler:
    def _db(self) -> SqliteDB:
        return SqliteDB(("ai_inbox_receipt",))

    def _call(self, db: SqliteDB, envelope: Any) -> dict[str, Any]:
        import asyncio

        async def _go() -> dict[str, Any]:
            async with db.session_factory()() as session:
                out = await handle_call_finished(session, envelope)
                await session.commit()
                return out  # type: ignore[no-any-return]

        return asyncio.run(_go())

    def test_writes_receipt_and_marks_processed(self) -> None:
        db = self._db()
        out = self._call(db, _envelope())

        assert out["call_id"] == "cal_1"
        assert out["duplicate"] is False
        assert out["downstream"] == "todo"  # **不假装做了业务**

        row = db.fetch("ai_inbox_receipt", event_id=_envelope().task_id)
        assert row is not None
        assert row["status"] == "processed"
        assert row["consumer_name"] == "ai.call.finished"
        assert row["source_service"] == "ai"
        assert row["processed_at"] is not None

    def test_repeat_delivery_is_skipped(self) -> None:
        """重复投递：**不重复处理**（收据唯一键挡住）。"""
        db = self._db()
        self._call(db, _envelope())
        out = self._call(db, _envelope())

        assert out["duplicate"] is True
        assert db.count("ai_inbox_receipt") == 1

    def test_tenant_mismatch_rejected(self) -> None:
        """信封 scope 与载荷 tenant 不一致 → 403（防串租户）。"""
        env = _envelope()
        forged = TaskEnvelopeV3(
            **{
                **env.model_dump(mode="json"),
                "scope": {"tenant_id": "t_other"},
            }
        )
        import asyncio

        async def _go() -> None:
            async with self._db().session_factory()() as session:
                await handle_call_finished(session, forged)

        with pytest.raises(ForbiddenError):
            asyncio.run(_go())

    def test_failed_status_also_handled(self) -> None:
        """终态集里除了 succeeded 也能消费（消费者不挑状态）。"""
        body = {**_BUSINESS, "status": "timeout", "result_ref": None}
        env = TaskEnvelopeV3(
            **build_call_finished_envelope(
                tenant_id=TID, call_id="cal_1", payload=CallFinishedPayload(**body)
            )
        )
        db = self._db()
        assert self._call(db, env)["status"] == "timeout"


# ---------------------------------------------------------------------------
# 3. 路由：任务名真注册、真路由到已存在的队列
# ---------------------------------------------------------------------------


class TestRouting:
    def test_task_name_is_registered_and_routable(self) -> None:
        from sparkrise.common.config.settings import Settings

        assert DESTINATION_CALL_FINISHED == "ai.call.finished"
        assert DESTINATION_CALL_FINISHED in EXTRA_TASK_SPECS
        assert DESTINATION_CALL_FINISHED in REGISTERED_TASKS
        assert DESTINATION_CALL_FINISHED in runtime_tasks.REGISTERED_TASKS

        host = host_spec_for(DESTINATION_CALL_FINISHED)
        assert host is not None
        # 必须有队列消费它：复用 ai.provider.batch（不新增队列）
        assert host.task_name() == "sr.ai.provider.batch"

        from sparkrise.runtime.celery_app import task_routes

        routes = task_routes(Settings())
        assert routes[DESTINATION_CALL_FINISHED]["queue"].endswith(
            "ai.provider.batch"
        )

    def test_every_extra_task_has_a_real_handler(self) -> None:
        """**每个 ``EXTRA_TASK_SPECS`` 名字都必须有真处理器**。

        这是本轮的教训：把名字塞进 EXTRA 就能让 `CeleryTransport` 放行、
        让事件从 `dead` 变成 `sent`——但如果没有 handler，消息进了 Redis
        就消失，"没人消费"被伪装成"投递成功"（比 dead 更糟）。

        所以这条守卫规定：**EXTRA 里的每个名字都必须出现在
        ``registered_handlers()`` 里，否则不许放行。**
        """
        from sparkrise.runtime.task_handlers import install_handlers

        installed = set(install_handlers())
        unhandled = set(EXTRA_TASK_SPECS) - installed
        assert not unhandled, (
            f"EXTRA_TASK_SPECS 里这些名字没有处理器，等于把 dead 伪装成 sent：{unhandled}"
        )

    def test_transport_accepts_it(self) -> None:
        """`CeleryTransport` 的 destination 校验必须认这个非队列任务名。"""
        from sparkrise.runtime.outbox_dispatch import CeleryTransport

        class _App:
            def __init__(self) -> None:
                self.sent: list[str] = []

            def send_task(self, name: str, kwargs: dict[str, Any]) -> None:
                self.sent.append(name)

        import asyncio

        app = _App()
        asyncio.run(
            CeleryTransport(app).send(
                destination=DESTINATION_CALL_FINISHED, payload={"a": 1}
            )
        )
        assert app.sent == [DESTINATION_CALL_FINISHED]


# ---------------------------------------------------------------------------
# 4. 端到端：outbox 事件 → 投递 → handler 真收到
# ---------------------------------------------------------------------------


class TestOutboxToHandler:
    def test_event_flows_from_outbox_into_handler(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """一条 pending 的 `ai.call.finished` 事件走完 control 一轮 → handler 落回执。

        这条用例回答的是「消息会不会静默丢失」——只测"dispatch_all 被调"
        证明不了这件事。
        """
        import asyncio

        db = SqliteDB(("ai_outbox_event", "ai_inbox_receipt"))
        envelope = _envelope().model_dump(mode="json")
        db.seed(
            "ai_outbox_event",
            event_id="evt_fin",
            tenant_id=TID,
            aggregate_type="ai_provider_call",
            aggregate_id="cal_1",
            aggregate_revision=2,
            event_type="ai.call.succeeded",
            schema_version=1,
            destination=DESTINATION_CALL_FINISHED,
            payload=json.dumps(envelope),
            status="pending",
            available_at=NOW - timedelta(seconds=1),
            attempts=0,
            created_at=NOW,
            updated_at=NOW,
            revision=1,
            scope_kind="tenant",
            scope_key=TID,
        )

        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _scope(engine: Any) -> Any:
            yield SqliteSession(db.conn)

        monkeypatch.setattr(pump_mod, "session_scope", _scope)

        from sparkrise.runtime.control import ControlLoop

        from sparkrise.common.config.settings import Settings

        transport = InMemoryTransport()
        pump = OutboxPump(object(), transport, modules=(ModuleName.AI,))  # type: ignore[arg-type]
        loop = ControlLoop(
            settings=Settings(
                release_id="t1",
                db_user="sr",
                db_password="pwd",
                redis_cache_password="pwd",
                redis_work_password="pwd",
                workload="control",
                db_pool_size=2,
            ),
            outbox=pump,
        )
        asyncio.run(loop.run_once())

        # ① 事件真的发出去了
        assert len(transport.sent) == 1
        msg = transport.sent[0]
        assert msg["destination"] == DESTINATION_CALL_FINISHED
        assert db.fetch("ai_outbox_event", event_id="evt_fin")["status"] == "sent"

        # ② 把 transport 收到的东西喂给真 handler（等价于 worker 解包执行）
        runtime_tasks.set_session_factory(db.session_factory())
        try:
            out = REGISTERED_TASKS[DESTINATION_CALL_FINISHED].apply(
                kwargs=msg["payload"]
            ).get()
        finally:
            runtime_tasks.reset_session_factory()

        assert out["result"]["call_id"] == "cal_1"
        assert out["result"]["downstream"] == "todo"
        assert db.count("ai_inbox_receipt") == 1


# ---------------------------------------------------------------------------
# 5. 产端：finish_call 写出的就是能校验通过的信封
# ---------------------------------------------------------------------------


class _EmptyResult:
    def mappings(self) -> "_EmptyResult":
        return self

    def first(self) -> None:
        return None

    def scalar(self) -> None:
        return None


class _Session:
    async def execute(self, *a: Any, **kw: Any) -> _EmptyResult:
        return _EmptyResult()


class _CallRepo:
    async def get(self, *a: Any, **kw: Any) -> dict[str, Any]:
        return {"revision": 3}

    async def complete(self, *a: Any, **kw: Any) -> None: ...


class _Budget:
    async def snapshot(self, *a: Any, **kw: Any) -> Any:
        return type(
            "S", (), {"spent_amount": Decimal("0"), "available": Decimal("10")}
        )()

    async def settle(self, *a: Any, **kw: Any) -> Any:
        return type(
            "S", (), {"spent_amount": Decimal("0"), "available": Decimal("10")}
        )()


class _Outbox:
    def __init__(self) -> None:
        self.appends: list[dict[str, Any]] = []

    async def append(self, session: Any, **kw: Any) -> dict[str, Any]:
        self.appends.append(kw)
        return {"event_id": "evt_1", "appended": True}


class TestFinishCallWritesContract:
    def test_payload_is_envelope_and_matches_model(self) -> None:
        """`finish_call` 写的**不是**裸业务 dict，而是能过两道校验的信封。"""
        import asyncio

        from sparkrise.modules.ai.application.orchestrator import (
            AiCallOrchestrator,
            CallHandle,
        )

        outbox = _Outbox()
        orch = AiCallOrchestrator(call=_CallRepo(), budget=_Budget(), outbox=outbox)  # type: ignore[arg-type]
        handle = CallHandle(
            call_id="cal_1",
            budget_reservation_id="rsv_1",
            budget_account_id="ba_1",
            tenant_id=TID,
            caller_service="production",
            parent_run_id="run1",
            parent_step_key="step1",
            logical_call_key="key1",
            provider_code="openai",
            provider_account_ref="pa1",
            model_version_id="mv1",
            currency="CNY",
            estimated_cost=Decimal("0"),
            reserved_amount=Decimal("0"),
            deadline_at=NOW,
            revision=3,
        )

        asyncio.run(
            orch.finish_call(
                _Session(),  # type: ignore[arg-type]
                handle=handle,
                status="succeeded",
                actual_cost=Decimal("0.12"),
                result_ref="artifacts/t1/ai/provider-calls/cal_1.json",
            )
        )

        assert len(outbox.appends) == 1
        ev = outbox.appends[0]
        assert ev["destination"] == DESTINATION_CALL_FINISHED
        # ① 信封能被 worker 解包
        envelope = TaskEnvelopeV3(**ev["payload"])
        # ② 业务载荷能被消费者模型校验（字段没漂）
        payload = CallFinishedPayload.model_validate(envelope.payload)
        assert payload.call_id == "cal_1"
        assert payload.status == "succeeded"
        assert payload.result_ref.endswith("cal_1.json")
        assert payload.actual_cost == "0.120000"


# ---------------------------------------------------------------------------
# 6. 真投递：路由到 worker 消费的队列 + 任务名执行到 handler
# ---------------------------------------------------------------------------


class TestCeleryRoundTrip:
    def test_route_points_to_a_consumed_queue(self) -> None:
        """按名字路由的结果必须落在**有 worker 消费的队列**上。

        `celery_app.amqp.router.route()` 是 Celery 自己的路由实现（不用我们
        复述一遍规则）：名字 → 队列 → `-Q` 列表里的那个队列。
        """
        from sparkrise.common.config.settings import Workload, get_settings
        from sparkrise.runtime.celery_app import celery_app, queues_for_workload

        route = celery_app.amqp.router.route({}, DESTINATION_CALL_FINISHED)
        assert route is not None, "没有路由 = 消息落不到任何队列"
        queue_name = route["queue"].name

        consumed = queues_for_workload(
            Workload.WORKER_BATCH_PROVIDER, get_settings().environment.value
        )
        assert queue_name in consumed, (
            f"{DESTINATION_CALL_FINISHED} 路由到 {queue_name}，"
            f"但 worker-batch-provider 消费的是 {consumed}"
        )

    def test_task_by_name_executes_handler(self) -> None:
        """按名字取出任务并执行 → 真的跑到 handler（写回执）。

        用 eager 模式（``task_always_eager``）把 broker 换成进程内执行：
        不需要起真 worker，也不污染 e2e 的 Redis；但走的是
        ``celery_app.tasks[<名字>]`` 这条**真实注册表**路径——名字没注册时
        这里会直接 ``KeyError``。
        """
        from sparkrise.runtime.celery_app import celery_app

        db = SqliteDB(("ai_inbox_receipt",))
        envelope = _envelope().model_dump(mode="json")

        assert DESTINATION_CALL_FINISHED in celery_app.tasks, "任务名没注册"

        old_eager = celery_app.conf.task_always_eager
        old_store = celery_app.conf.task_store_eager_result
        celery_app.conf.task_always_eager = True
        celery_app.conf.task_store_eager_result = True
        runtime_tasks.set_session_factory(db.session_factory())
        try:
            result = celery_app.tasks[DESTINATION_CALL_FINISHED].apply_async(
                kwargs=envelope
            )
            payload = result.get(timeout=10)
        finally:
            celery_app.conf.task_always_eager = old_eager
            celery_app.conf.task_store_eager_result = old_store
            runtime_tasks.reset_session_factory()

        assert payload["task"] == DESTINATION_CALL_FINISHED
        assert payload["outcome"] == "succeeded"
        assert payload["result"]["call_id"] == "cal_1"
        assert payload["result"]["downstream"] == "todo"
        assert db.count("ai_inbox_receipt") == 1
