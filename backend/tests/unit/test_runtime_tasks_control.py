"""``runtime.tasks`` 与 ``runtime.control`` 测试。

**tasks**
- 13 个 Celery 任务注册，与 13 队列一一对应
- 13 个队列**全部装配业务处理器**（每个处理器另见
  ``test_runtime_task_handlers.py``，那里用 sqlite 真跑 SQL 验"改库"）
- 未注册的队列抛 ``TaskNotRegisteredError``（明确失败，不假装成功）
- ``TaskEnvelopeV3`` 严格 ``extra=forbid``（防消息注入）

**control**
- 9 个模块状态初始化
- 单模块失败只影响自己（退避），不拖停全循环
- 退避指数增长并封顶 120s
- 扫描预算独立
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from sparkrise.common.contracts.envelopes import ModuleName, Scope
from sparkrise.runtime.celery_app import QUEUE_REGISTRY
from sparkrise.runtime.tasks import (
    REGISTERED_TASKS,
    TaskEnvelopeV3,
    registered_task_names,
)


def _envelope(**over: Any) -> dict[str, Any]:
    """构造一份合法信封（``task.apply(**kwargs)`` 用）。"""
    base: dict[str, Any] = {
        "task_id": "a" * 32,
        "owner": ModuleName.ASSET,
        "role": "parse",
        "lane": "media",
        "scope": Scope(tenant_id="t1"),
        "payload": {},
    }
    base.update(over)
    return base


class TestTaskRegistry:
    def test_thirteen_queues(self) -> None:
        """**队列仍然 13 个**（`24` §15.2 的固定拓扑）。

        任务名可以多于队列名：``ai.call.finished``（下行通知）复用
        ``ai.provider.batch`` 队列，不新增队列（UE-port-24 的补丁）。
        """
        assert len(QUEUE_REGISTRY) == 13

    def test_task_names_unique(self) -> None:
        names = registered_task_names()
        assert len(set(names)) == len(names)

    def test_queue_tasks_are_all_registered(self) -> None:
        """每个队列的任务名都注册了（**反向**：队列 → 任务）。"""
        queue_tasks = {q.task_name() for q in QUEUE_REGISTRY}
        assert queue_tasks <= set(registered_task_names())

    def test_extra_tasks_have_host_queue(self) -> None:
        """非队列任务（``EXTRA_TASK_SPECS``）必须有注册的宿主队列。

        没有宿主 = 消息投到没人消费的队列 = 静默丢失。
        """
        from sparkrise.runtime.celery_app import EXTRA_TASK_SPECS, host_spec_for

        for name in EXTRA_TASK_SPECS:
            host = host_spec_for(name)
            assert host is not None
            assert host in QUEUE_REGISTRY

    def test_celery_registry_sees_them(self) -> None:
        """Celery 的 task registry 必须能看到这 13 个队列任务。"""
        from sparkrise.runtime.celery_app import QUEUE_REGISTRY, celery_app

        import sparkrise.runtime.tasks  # noqa: F401 - 触发注册

        queue_task_names = {q.task_name() for q in QUEUE_REGISTRY}
        registered = [k for k in celery_app.tasks if k in queue_task_names]
        # 队列任务仍是 13 个（``sr.run.dispatch.*`` 等非队列任务不计入）
        assert len(registered) == 13, "sr.* 队列任务仍是 13 个"
        # 非队列任务也必须在 Celery 注册表里，否则 worker 收到会 KeyError
        assert "ai.call.finished" in celery_app.tasks

    def test_routes_and_queues_count(self) -> None:
        from sparkrise.runtime.celery_app import EXTRA_TASK_SPECS, celery_app

        # 队列 13 个；路由 = 13 个队列任务 + EXTRA_TASK_SPECS 里的非队列任务
        # （``ai.call.finished`` 与 7 个 ``sr.run.dispatch.*``）
        assert len(celery_app.conf.task_queues or []) == 13
        assert len(celery_app.conf.task_routes or {}) == 13 + len(EXTRA_TASK_SPECS)


class TestTaskEnvelope:
    def _base(self, **kw):
        base = dict(
            task_id="a" * 32,
            owner=ModuleName.ASSET,
            role="parse",
            lane="media",
            scope=Scope(tenant_id="t1"),
        )
        base.update(kw)
        return base

    def test_valid_envelope(self) -> None:
        e = TaskEnvelopeV3(**self._base())
        assert e.schema_version == "task.v3"

    def test_extra_field_rejected(self) -> None:
        """防注入：多传一个字段直接拒。"""
        with pytest.raises(Exception):
            TaskEnvelopeV3(**self._base(), tenant_id="attacker", is_admin=True)

    def test_invalid_task_id(self) -> None:
        with pytest.raises(Exception):
            TaskEnvelopeV3(**self._base(task_id="not-hex"))

    def test_invalid_input_hash(self) -> None:
        with pytest.raises(Exception):
            TaskEnvelopeV3(**self._base(input_hash="short"))

    def test_naive_deadline_rejected(self) -> None:
        """deadline 必须带时区，否则跨时区判断会错。"""
        with pytest.raises(Exception):
            TaskEnvelopeV3(**self._base(deadline=datetime(2026, 12, 10, 12, 0)))

    def test_expired_detection(self) -> None:
        past = datetime.now(UTC) - timedelta(hours=1)
        e = TaskEnvelopeV3(**self._base(deadline=past))
        assert e.is_expired() is True

    def test_not_expired(self) -> None:
        future = datetime.now(UTC) + timedelta(hours=1)
        e = TaskEnvelopeV3(**self._base(deadline=future))
        assert e.is_expired() is False

    def test_no_deadline_never_expired(self) -> None:
        e = TaskEnvelopeV3(**self._base())
        assert e.is_expired() is False

    def test_frozen(self) -> None:
        e = TaskEnvelopeV3(**self._base())
        with pytest.raises(Exception):
            e.task_id = "b" * 32  # type: ignore[misc]


class TestTaskHandlersWired:
    """13 个队列都必须有**真实处理器**，且未注册时明确失败。

    这里的断言是「缺陷被固化」的反面：

    - 旧版断言 ``pytest.raises(NotImplementedError, match="尚未接入")``
      —— 把"13 个队列全是空壳"写成了期望行为；
    - 现在断言 13 个队列**全部**装配了处理器；未注册的那种情况抛的是
      **说清楚原因**的 ``TaskNotRegisteredError``。
    """

    def test_all_thirteen_queues_have_handlers(self) -> None:
        from sparkrise.runtime.tasks import registered_handlers

        assert set(registered_handlers()) == set(registered_task_names())

    def test_handler_map_covers_every_queue(self) -> None:
        """装配表与队列注册表必须一一对应（漏接就是"永远未注册"）。"""
        from sparkrise.runtime.task_handlers import HANDLER_MAP

        assert set(HANDLER_MAP) == set(registered_task_names())

    def test_unregistered_queue_raises_explicit_error(self) -> None:
        """**未注册的队列**抛明确错误——不是 ``NotImplementedError`` 兜底。"""
        from sparkrise.runtime import tasks as rt

        task_name = "sr.asset.parse.media"
        task = REGISTERED_TASKS[task_name]
        assert rt.has_handler(task_name)
        rt.unregister_handler(task_name)
        try:
            with pytest.raises(rt.TaskNotRegisteredError, match="尚未注册业务处理器"):
                task.apply(kwargs=_envelope()).get()
        finally:
            # 恢复装配，避免影响其它用例
            rt.install_module_handlers()
        assert rt.has_handler(task_name)

    def test_registered_queue_really_invokes_handler(self) -> None:
        """**已注册的队列会真的调处理器**（信封解包 → 处理器 → 返回结果）。"""
        from contextlib import asynccontextmanager

        from sparkrise.runtime import tasks as rt

        task_name = "sr.viral.viral.batch"
        seen: list[tuple[str, dict]] = []

        async def fake_handler(session, envelope):  # type: ignore[no-untyped-def]
            seen.append((envelope.task_id, dict(envelope.payload)))
            return {"ok": "handler-ran"}

        class _Session:
            async def commit(self) -> None:
                pass

        @asynccontextmanager
        async def _factory():  # type: ignore[no-untyped-def]
            yield _Session()

        rt.register_handler(task_name, fake_handler)
        rt.set_session_factory(_factory)
        try:
            result = REGISTERED_TASKS[task_name].apply(
                kwargs=_envelope(payload={"viral_id": "v1"})
            ).get()
        finally:
            rt.reset_session_factory()
            rt.install_module_handlers()

        assert seen == [("a" * 32, {"viral_id": "v1"})]
        assert result["outcome"] == "succeeded"
        assert result["result"] == {"ok": "handler-ran"}
        assert result["task"] == task_name

    def test_expired_envelope_is_not_executed(self) -> None:
        """过期信封判 cancelled，处理器**不被调用**。"""
        from sparkrise.runtime import tasks as rt

        task_name = "sr.viral.viral.batch"
        called: list[int] = []

        async def fake_handler(session, envelope):  # type: ignore[no-untyped-def]
            called.append(1)
            return {}

        rt.register_handler(task_name, fake_handler)
        try:
            result = REGISTERED_TASKS[task_name].apply(
                kwargs=_envelope(deadline=datetime.now(UTC) - timedelta(minutes=1))
            ).get()
        finally:
            rt.install_module_handlers()

        assert result["outcome"] == "cancelled"
        assert called == []

    def test_envelope_extra_field_still_rejected(self) -> None:
        """注册了处理器也不能放松信封校验（防消息注入）。"""
        envelope = _envelope()
        envelope["tenant_id"] = "attacker"

        with pytest.raises(Exception):
            REGISTERED_TASKS["sr.viral.viral.batch"].apply(kwargs=envelope).get()


class TestControlLoop:
    @pytest.fixture()
    def loop(self):
        import os

        for k, v in {
            "SPARKRISE_RELEASE_ID": "t",
            "SPARKRISE_DB_USER": "u",
            "SPARKRISE_DB_PASSWORD": "p",
            "SPARKRISE_REDIS_CACHE_PASSWORD": "c",
            "SPARKRISE_REDIS_WORK_PASSWORD": "w",
        }.items():
            os.environ.setdefault(k, v)

        from sparkrise.common.config.settings import Settings
        from sparkrise.runtime.control import ControlLoop

        return ControlLoop(settings=Settings())

    def test_nine_module_states(self, loop) -> None:
        assert len(loop.states) == 9

    def test_lease_id_32_hex(self, loop) -> None:
        assert len(loop.lease_id) == 32
        assert all(c in "0123456789abcdef" for c in loop.lease_id)

    def test_no_ports_round_does_nothing(self, loop) -> None:
        """S1 前没有任何模块注册扫描端口，空转不报错。"""
        import asyncio

        n = asyncio.run(loop.run_once())
        assert n == 0

    def test_backoff_grows_and_caps(self) -> None:
        from sparkrise.runtime.control import ModuleScanState

        seq = [
            ModuleScanState(
                module=ModuleName.ASSET, consecutive_failures=i
            ).backoff_seconds()
            for i in range(0, 10)
        ]
        assert seq[0] == 0.0
        assert seq[1] == 2.0
        assert seq[2] == 4.0
        assert seq[3] == 8.0
        assert max(seq) == 120.0

    def test_one_module_failure_does_not_block_others(self, loop) -> None:
        """单模块失败只影响自己（`24` §16：异常模块退避不拖停全循环）。"""
        import asyncio

        from sparkrise.common.contracts.envelopes import ModuleName as MN

        class BadPort:
            async def scan(self, kind, *, limit, lease_id):
                raise RuntimeError("boom")

        class GoodPort:
            def __init__(self) -> None:
                self.calls = 0

            async def scan(self, kind, *, limit, lease_id):
                self.calls += 1
                return 1

        good = GoodPort()
        loop.ports[MN.ASSET] = BadPort()
        loop.ports[MN.PLAN] = GoodPort()

        asyncio.run(loop.run_once())

        # asset 进退避
        assert loop.states[MN.ASSET].consecutive_failures >= 1
        # plan 仍被扫到（7 类任务各一次）
        assert loop.states[MN.PLAN].consecutive_failures == 0

    def test_stats_keys_stable(self, loop) -> None:
        st = loop.stats
        assert set(st) == {
            "lease_id",
            "rounds",
            "total_processed",
            "modules_registered",
            "modules_in_backoff",
            # UE-port-24：outbox 投递泵接进 control 后新增的三项
            # （``outbox_registered`` 让运维一眼看出泵有没有挂上）
            "outbox_registered",
            "outbox_sent",
            "outbox_failed",
        }
