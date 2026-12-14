"""UE-port-22 缺口 2 / UE-port-24 / UE-port-25 的契约测试。

## 四个断言组

| 组 | 守的是 |
| --- | --- |
| 模型输出落对象存储 | ``put_object`` 真被调、key 合规、写失败**不**把任务判失败 |
| ``ai.call.requested`` 派发 | 信封能被 ``TaskEnvelopeV3`` 校验、destination 是已注册任务名、复用不重复投 |
| Outbox 泵接进 control | 每轮投一次、泵坏了不拖停扫描 |
| production 分镜落库 | 分镜进对象存储 + ``production_workflow_step.result_ref`` 指向它、幂等、坏存储不阻塞 |
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

import sparkrise.common.storage as storage_mod
from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.envelopes import ModuleName, Scope
from sparkrise.common.contracts.errors import ValidationError
from sparkrise.common.storage import (
    InMemoryObjectStorage,
    ObjectWriteFailed,
    assert_safe_id_segment,
    assert_safe_object_key,
)
from sparkrise.runtime import tasks as runtime_tasks
from sparkrise.runtime.celery_app import QUEUE_REGISTRY
from tests.unit._sqlite_session import SqliteDB

TID = "t1"
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _isolate_storage() -> Any:
    from sparkrise.modules.production.application import tasks as prod_tasks

    runtime_tasks.reset_session_factory()
    prod_tasks.reset_storage_factory()
    yield
    runtime_tasks.reset_session_factory()
    prod_tasks.reset_storage_factory()


@pytest.fixture
def settings() -> Settings:
    return Settings(
        release_id="t1",
        db_user="sr",
        db_password="pwd",
        redis_cache_password="pwd",
        redis_work_password="pwd",
        llm_base_url="https://llm.example.com/v1",
        llm_api_key="sk-test-DO-NOT-LEAK",
        llm_model_default="m1",
        object_endpoint="https://s3.example.com",
        object_access_key="AK",
        object_secret_key="SK-DO-NOT-LEAK",
        object_bucket_artifact="artifacts-bkt",
    )


def _envelope(task_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    spec = next(q for q in QUEUE_REGISTRY if q.task_name() == task_name)
    return {
        "task_id": "d" * 32,
        "owner": ModuleName(spec.owner),
        "role": spec.role,
        "lane": spec.lane.value,
        "scope": Scope(tenant_id=TID),
        "payload": payload,
        "run_id": "run_p24",
    }


def _run(task_name: str, payload: dict[str, Any], db: SqliteDB) -> dict[str, Any]:
    runtime_tasks.set_session_factory(db.session_factory())
    return runtime_tasks.REGISTERED_TASKS[task_name].apply(
        kwargs=_envelope(task_name, payload)
    ).get()


def _mock_transport(content: str = "ok") -> httpx.MockTransport:
    def _handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-1",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    return httpx.MockTransport(_handle)


# ---------------------------------------------------------------------------
# 1. 缺口 2：对象存储支持服务端写
# ---------------------------------------------------------------------------


class TestStoragePutObject:
    async def test_memory_impl_really_stores_bytes(self) -> None:
        s = InMemoryObjectStorage()
        await s.put_object(
            bucket="artifact",
            object_key="artifacts/t1/ai/provider-calls/c1.json",
            body=b'{"a":1}',
            content_type="application/json",
        )
        assert (
            s.contents[("artifact", "artifacts/t1/ai/provider-calls/c1.json")]
            == b'{"a":1}'
        )
        assert s.server_puts[0]["size"] == 7
        assert (
            await s.head_object(
                bucket="artifact", object_key="artifacts/t1/ai/provider-calls/c1.json"
            )
            is not None
        )

    async def test_s3_puts_to_presigned_url(
        self, monkeypatch: pytest.MonkeyPatch, settings: Settings
    ) -> None:
        """S3 实现 = 签一个短时 PUT URL + 自己 PUT（签名逻辑只有一份、已测过）。"""
        from sparkrise.common.storage import S3ObjectStorage

        calls: list[dict[str, Any]] = []

        class _FakeClient:
            def __init__(self, *a: Any, **kw: Any) -> None: ...

            async def __aenter__(self) -> "_FakeClient":
                return self

            async def __aexit__(self, *a: Any) -> None: ...

            async def put(
                self, url: str, *, content: bytes, headers: dict[str, str]
            ) -> Any:
                calls.append({"url": url, "body": content, "headers": headers})
                return type("R", (), {"status_code": 200})()

        monkeypatch.setattr(storage_mod.httpx, "AsyncClient", _FakeClient)

        await S3ObjectStorage(settings).put_object(
            bucket="artifact",
            object_key="artifacts/t1/ai/x.json",
            body=b'{"ok":1}',
            content_type="application/json",
        )

        assert len(calls) == 1
        assert "X-Amz-Signature=" in calls[0]["url"]
        assert calls[0]["body"] == b'{"ok":1}'
        assert calls[0]["headers"]["Content-Type"] == "application/json"
        # 长度必须**等于**签进 URL 的那个长度：签名里含 content-length，
        # 发不一样的长度会被服务端判 SignatureDoesNotMatch
        assert calls[0]["headers"]["Content-Length"] == str(len(calls[0]["body"]))

    async def test_s3_non_2xx_raises(
        self, monkeypatch: pytest.MonkeyPatch, settings: Settings
    ) -> None:
        from sparkrise.common.storage import S3ObjectStorage

        class _FakeClient:
            def __init__(self, *a: Any, **kw: Any) -> None: ...

            async def __aenter__(self) -> "_FakeClient":
                return self

            async def __aexit__(self, *a: Any) -> None: ...

            async def put(
                self, url: str, *, content: bytes, headers: dict[str, str]
            ) -> Any:
                return type("R", (), {"status_code": 500})()

        monkeypatch.setattr(storage_mod.httpx, "AsyncClient", _FakeClient)

        with pytest.raises(ObjectWriteFailed):
            await S3ObjectStorage(settings).put_object(
                bucket="artifact",
                object_key="artifacts/t1/ai/x.json",
                body=b"x",
                content_type="application/json",
            )

    @pytest.mark.parametrize(
        "key", ["/abs/x.json", "a/../b.json", "a//b.json", "a\\b.json", ""]
    )
    async def test_traversal_keys_rejected(self, key: str) -> None:
        with pytest.raises(ValidationError):
            await InMemoryObjectStorage().put_object(
                bucket="artifact",
                object_key=key,
                body=b"x",
                content_type="application/json",
            )

    @pytest.mark.parametrize("bad", ["a/b", "..", ".", "x" * 80])
    def test_id_segment_rejects_path_chars(self, bad: str) -> None:
        with pytest.raises(ValidationError):
            assert_safe_id_segment(bad, field="tenant_id")

    def test_safe_key_accepts_normal_key(self) -> None:
        assert assert_safe_object_key("artifacts/t1/ai/x.json")


class TestAdapterPersistsResult:
    def _adapter(self, settings: Settings, storage: Any) -> Any:
        from sparkrise.modules.ai.infrastructure.adapters.provider_call import (
            AiProviderAdapter,
        )

        return AiProviderAdapter(
            settings, transport=_mock_transport(), storage=storage
        )

    async def test_writes_response_and_returns_key(self, settings: Settings) -> None:
        s = InMemoryObjectStorage()
        produced = await self._adapter(settings, s)(
            call_id="cal_1",
            tenant_id=TID,
            model_version_id="mv1",
            prompt_version_id=None,
            provider_code="openai",
            provider_account_ref="pa1",
            lane="batch",
            payload={"prompt": "hi"},
        )

        key = produced["result_ref"]
        assert key == "artifacts/t1/ai/provider-calls/cal_1.json"
        stored = json.loads(s.contents[("artifact", key)])
        assert stored["call_id"] == "cal_1"
        assert stored["response"]["choices"][0]["message"]["content"] == "ok"

    async def test_storage_failure_keeps_success_and_null_ref(
        self, settings: Settings, caplog: pytest.LogCaptureFixture
    ) -> None:
        """选 (b)：模型已经花了钱，不为存储抖动重跑（否则重复计费）。"""

        class _Boom(InMemoryObjectStorage):
            async def put_object(self, **kw: Any) -> None:
                raise ObjectWriteFailed(message="boom")

        with caplog.at_level("WARNING"):
            produced = await self._adapter(settings, _Boom())(
                call_id="cal_2",
                tenant_id=TID,
                model_version_id="mv1",
                prompt_version_id=None,
                provider_code="openai",
                provider_account_ref="pa1",
                lane="batch",
                payload={"prompt": "hi"},
            )

        assert produced["status"] == "succeeded"
        assert produced["result_ref"] is None
        assert any("写入对象存储失败" in r.message for r in caplog.records)

    async def test_path_traversal_id_leaves_ref_null(
        self, settings: Settings
    ) -> None:
        s = InMemoryObjectStorage()
        produced = await self._adapter(settings, s)(
            call_id="../../etc/passwd",
            tenant_id=TID,
            model_version_id="mv1",
            prompt_version_id=None,
            provider_code="openai",
            provider_account_ref="pa1",
            lane="batch",
            payload={"prompt": "hi"},
        )
        assert produced["result_ref"] is None
        assert s.server_puts == []

    async def test_built_in_memory_storage_is_not_used(self, settings: Settings) -> None:
        """未配对象存储 → 不写（内存实现跨进程不可见，写进 result_ref 是假引用）。"""
        from sparkrise.modules.ai.infrastructure.adapters.provider_call import (
            AiProviderAdapter,
        )

        # object_* 必须显式置空：不写的话 Settings 会读 SPARKRISE_OBJECT_*，
        # 本机导出 .env.e2e（真 MinIO 密钥）时适配器会真的走 S3 并写成功，
        # `result_ref is None` 就断言不到——同一条用例换了机器换结果。
        unconfigured = Settings(
            release_id="t1",
            db_user="sr",
            db_password="pwd",
            redis_cache_password="pwd",
            redis_work_password="pwd",
            llm_base_url="https://llm.example.com/v1",
            llm_api_key="sk-test",
            llm_model_default="m1",
            object_access_key="",
            object_secret_key="",
        )
        produced = await AiProviderAdapter(
            unconfigured, transport=_mock_transport()
        )(
            call_id="cal_3",
            tenant_id=TID,
            model_version_id="mv1",
            prompt_version_id=None,
            provider_code="openai",
            provider_account_ref="pa1",
            lane="batch",
            payload={"prompt": "hi"},
        )
        assert produced["result_ref"] is None


# ---------------------------------------------------------------------------
# 2. UE-port-24：ai.call.requested 派发
# ---------------------------------------------------------------------------


class TestDispatchEnvelope:
    def test_envelope_is_a_valid_task_envelope(self) -> None:
        """信封**必须**能被 worker 侧的 ``TaskEnvelopeV3`` 解析。

        ``OutboxDispatcher`` 把 outbox 的 payload 原样当 Celery kwargs，
        而 ``TaskEnvelopeV3`` 是 ``extra="forbid"``：多一个字段，任务一收到
        就被拒——所以这条断言比"字段看起来对"重要得多。
        """
        from sparkrise.modules.ai.application.dispatch import (
            build_provider_task_envelope,
        )
        from sparkrise.runtime.tasks import TaskEnvelopeV3

        env = build_provider_task_envelope(
            tenant_id=TID,
            call_id="cal_1",
            lane="interactive",
            request_payload={"messages": [{"role": "user", "content": "hi"}]},
            run_id="run1",
            step_id="step1",
        )
        parsed = TaskEnvelopeV3(**env)
        assert parsed.lane == "interactive"
        assert parsed.owner is ModuleName.AI
        assert parsed.payload == {
            "call_id": "cal_1",
            "messages": [{"role": "user", "content": "hi"}],
        }
        assert parsed.scope.tenant_id == TID

    def test_destination_matches_lane(self) -> None:
        from sparkrise.modules.ai.application.dispatch import destination_for_lane

        assert destination_for_lane("interactive") == "sr.ai.provider.interactive"
        assert destination_for_lane("batch") == "sr.ai.provider.batch"
        # destination 必须是**已注册**的队列任务名，否则 Celery 静默丢消息
        registered = {q.task_name() for q in QUEUE_REGISTRY}
        assert destination_for_lane("interactive") in registered
        assert destination_for_lane("batch") in registered

    def test_unknown_lane_rejected(self) -> None:
        from sparkrise.modules.ai.application.dispatch import destination_for_lane

        with pytest.raises(ValidationError, match="lane"):
            destination_for_lane("media")

    def test_prompt_string_becomes_payload(self) -> None:
        from sparkrise.modules.ai.application.dispatch import (
            build_provider_task_envelope,
        )

        env = build_provider_task_envelope(
            tenant_id=TID, call_id="c1", lane="batch", request_payload={"prompt": "写文案"}
        )
        assert env["payload"] == {"call_id": "c1", "prompt": "写文案"}

    def test_missing_prompt_rejected(self) -> None:
        from sparkrise.modules.ai.application.dispatch import extract_prompt

        with pytest.raises(ValidationError, match="messages 或 prompt"):
            extract_prompt({"foo": 1})

    def test_task_id_is_stable(self) -> None:
        from sparkrise.modules.ai.application.dispatch import derive_task_id

        assert derive_task_id("cal_1") == derive_task_id("cal_1")
        assert len(derive_task_id("cal_1")) == 32


class _EmptyResult:
    def mappings(self) -> "_EmptyResult":
        return self

    def first(self) -> None:
        return None


class _FakeSession:
    """只给 ``_find_by_logical_key`` / ``_assert_slot_free`` 用的空会话。"""

    async def execute(self, *a: Any, **kw: Any) -> _EmptyResult:
        return _EmptyResult()


class _FakeBudget:
    def __init__(self) -> None:
        self.reserved: list[Any] = []

    async def get_or_create(self, *a: Any, **kw: Any) -> dict[str, Any]:
        return {"budget_account_id": "ba1", "revision": 1}

    async def reserve_amount(self, *a: Any, **kw: Any) -> None:
        self.reserved.append(kw)


class _FakeCall:
    def new_call_id(self) -> str:
        return "cal_new"

    async def create(self, *a: Any, **kw: Any) -> dict[str, Any]:
        return {"revision": 1}


class _FakeReservation:
    def new_reservation_id(self) -> str:
        return "rsv_1"

    async def create(self, *a: Any, **kw: Any) -> dict[str, Any]:
        return {"budget_reservation_id": "rsv_1"}


class _FakeModelVersion:
    async def resolve(self, *a: Any, **kw: Any) -> dict[str, Any]:
        return {
            "model_version_id": "mv1",
            "status": "active",
            "pricing": {"input_per_1k": "0.01", "output_per_1k": "0.02"},
            "currency": "CNY",
        }


class _FakeProviderAccount:
    async def find(self, *a: Any, **kw: Any) -> dict[str, Any]:
        return {"provider_account_id": "pa1", "status": "active"}


class _FakeOutbox:
    def __init__(self) -> None:
        self.appends: list[dict[str, Any]] = []

    async def append(self, session: Any, **kw: Any) -> dict[str, Any]:
        self.appends.append(kw)
        return {"event_id": "evt_1", "appended": True}


class TestBeginCallDispatches:
    def _orch(self) -> tuple[Any, _FakeOutbox, _FakeBudget]:
        from sparkrise.modules.ai.application.orchestrator import AiCallOrchestrator

        outbox, budget = _FakeOutbox(), _FakeBudget()
        return (
            AiCallOrchestrator(
                budget=budget,
                reservation=_FakeReservation(),
                call=_FakeCall(),
                model_version=_FakeModelVersion(),
                provider_account=_FakeProviderAccount(),
                outbox=outbox,
            ),
            outbox,
            budget,
        )

    async def _begin(self, orch: Any, **over: Any) -> Any:
        from decimal import Decimal

        kwargs: dict[str, Any] = {
            "tenant_id": TID,
            "caller_service": "production",
            "parent_run_id": "run1",
            "parent_step_key": "step1",
            "logical_call_key": "key1",
            "request_payload": {"prompt": "写一句 slogan"},
            "provider_code": "openai",
            "model_code": "gpt",
            "version_tag": "v1",
            "estimated_input_tokens": 10,
            "estimated_output_tokens": 10,
            "budget_period_start": NOW,
            "budget_period_end": NOW,
            "budget_limit": Decimal("1"),
            "parent_lease_epoch": 1,
            "parent_input_hash": b"\x00" * 32,
            "parent_token_limit": 100,
            "parent_cost_limit": Decimal("1"),
            "lane": "batch",
        }
        kwargs.update(over)
        return await orch.begin_call(_FakeSession(), **kwargs)

    async def test_requested_event_appended_with_envelope(self) -> None:
        from sparkrise.runtime.tasks import TaskEnvelopeV3

        orch, outbox, _ = self._orch()
        await self._begin(orch)

        assert len(outbox.appends) == 1
        ev = outbox.appends[0]
        assert ev["event_type"] == "ai.call.requested"
        assert ev["destination"] == "sr.ai.provider.batch"
        assert ev["aggregate_id"] == "cal_new"
        assert ev["aggregate_revision"] == 1
        # 载荷就是 worker 的 kwargs
        parsed = TaskEnvelopeV3(**ev["payload"])
        assert parsed.payload == {"call_id": "cal_new", "prompt": "写一句 slogan"}
        assert ev["tenant_id"] == TID

    async def test_interactive_lane_goes_to_interactive_queue(self) -> None:
        orch, outbox, _ = self._orch()
        await self._begin(orch, lane="interactive")
        assert outbox.appends[0]["destination"] == "sr.ai.provider.interactive"

    async def test_missing_prompt_fails_before_freezing_money(self) -> None:
        """没有 prompt → **在冻结额度之前**就拒（一分钱不冻、一条消息不投）。"""
        orch, outbox, budget = self._orch()
        with pytest.raises(ValidationError, match="messages 或 prompt"):
            await self._begin(orch, request_payload={"foo": 1})
        assert outbox.appends == []
        assert budget.reserved == []

    async def test_unknown_lane_fails_before_freezing_money(self) -> None:
        orch, outbox, budget = self._orch()
        with pytest.raises(ValidationError, match="lane"):
            await self._begin(orch, lane="media")
        assert outbox.appends == []
        assert budget.reserved == []

    async def test_reuse_does_not_dispatch_twice(self) -> None:
        """同一 ``logical_call_key`` 的重试：复用句柄，**不再投一条**。"""
        from sparkrise.modules.ai.application.orchestrator import (
            AiCallOrchestrator,
            CallHandle,
        )

        outbox = _FakeOutbox()
        orch = AiCallOrchestrator(
            budget=_FakeBudget(),
            reservation=_FakeReservation(),
            call=_FakeCall(),
            model_version=_FakeModelVersion(),
            provider_account=_FakeProviderAccount(),
            outbox=outbox,
        )

        async def _existing(*a: Any, **kw: Any) -> CallHandle:
            from decimal import Decimal

            return CallHandle(
                call_id="cal_old",
                budget_reservation_id="rsv_old",
                budget_account_id="ba_old",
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
                revision=1,
                reused=True,
            )

        orch._find_by_logical_key = _existing  # type: ignore[assignment]
        handle = await self._begin(orch)
        assert handle.call_id == "cal_old"
        assert outbox.appends == []


# ---------------------------------------------------------------------------
# 3. Outbox 泵接进 control（否则事件永不投递）
# ---------------------------------------------------------------------------


class _FakePump:
    def __init__(self, *, sent: int = 0, fail: bool = False) -> None:
        self.sent = sent
        self.fail = fail
        self.calls = 0

    async def pump_once(self, *, batch: int | None = None) -> dict[str, int]:
        self.calls += 1
        if self.fail:
            raise RuntimeError("broker down")
        return {"claimed": self.sent, "sent": self.sent, "failed": 0, "dead": 0}


def _loop(**over: Any) -> Any:
    from sparkrise.common.config.settings import Settings
    from sparkrise.runtime.control import ControlLoop

    settings = Settings(
        release_id="t1",
        db_user="sr",
        db_password="pwd",
        redis_cache_password="pwd",
        redis_work_password="pwd",
        workload="control",
        db_pool_size=2,
    )
    return ControlLoop(settings=settings, **over)


class TestOutboxPumpWiring:
    def test_pump_runs_once_per_round(self) -> None:
        import asyncio

        pump = _FakePump(sent=3)
        loop = _loop(outbox=pump)
        asyncio.run(loop.run_once())
        assert pump.calls == 1
        assert loop.stats["outbox_sent"] == 3
        assert loop.stats["outbox_registered"] == 1

    def test_pump_failure_does_not_break_the_round(self) -> None:
        import asyncio

        pump = _FakePump(fail=True)
        loop = _loop(outbox=pump)
        asyncio.run(loop.run_once())  # 不抛
        assert loop.stats["outbox_failed"] == 1

    def test_no_pump_means_no_dispatch(self) -> None:
        import asyncio

        loop = _loop()
        asyncio.run(loop.run_once())
        assert loop.stats["outbox_registered"] == 0
        assert loop.stats["outbox_sent"] == 0

    def test_build_pump_uses_celery_transport(self) -> None:
        from sparkrise.runtime.outbox_dispatch import CeleryTransport
        from sparkrise.runtime.outbox_pump import OutboxPump, build_outbox_pump

        pump = build_outbox_pump(object())  # engine 只在 pump_once 时才用
        assert isinstance(pump, OutboxPump)
        assert isinstance(pump.transport, CeleryTransport)

    def test_pump_totals_across_modules(self) -> None:
        import asyncio

        from sparkrise.runtime.outbox_dispatch import DispatchResult
        from sparkrise.runtime.outbox_pump import OutboxPump

        pump = OutboxPump(object(), transport=object())  # type: ignore[arg-type]

        class _FakeDispatcher:
            async def dispatch_all(self, session: Any, *, batch: int = 50) -> Any:
                from sparkrise.common.contracts.envelopes import ModuleName as MN

                return {
                    MN.AI: DispatchResult(claimed=2, sent=2),
                    MN.PLAN: DispatchResult(claimed=1, sent=1, failed=1),
                }

        pump.dispatcher = _FakeDispatcher()  # type: ignore[assignment]

        class _Session:
            async def commit(self) -> None: ...

        class _CM:
            async def __aenter__(self) -> _Session:
                return _Session()

            async def __aexit__(self, *a: Any) -> None: ...

        import sparkrise.runtime.outbox_pump as pump_mod

        original = pump_mod.session_scope
        pump_mod.session_scope = lambda engine: _CM()  # type: ignore[assignment]
        try:
            totals = asyncio.run(pump.pump_once())
        finally:
            pump_mod.session_scope = original  # type: ignore[assignment]

        assert totals == {"claimed": 3, "sent": 3, "failed": 1, "dead": 0}


# ---------------------------------------------------------------------------
# 4. UE-port-25：production 分镜真落库
# ---------------------------------------------------------------------------

PROD_TABLES = ("production_generate_task", "production_workflow_step")


def _seed_prod(db: SqliteDB, *, task_id: str = "tk1") -> None:
    db.seed(
        "production_generate_task",
        tenant_id=TID,
        workspace_id="w1",
        task_id=task_id,
        library_id="lib1",
        content_id="c1",
        mode="video",
        status="generating",
        progress=0,
        cost_points=100,
        knowledge_ids="[]",
        asset_refs="[]",
        idempotency_key="idem1",
        created_at=NOW,
        updated_at=NOW,
        revision=1,
        model_version_id="mv1",
        model_snapshot="{}",
        workflow_run_id="wf1",
        last_run_version=1,
        script_snapshot="{}",
        input_hash=b"\x02" * 32,
        source_snapshot="{}",
        business_node_id="n1",
    )


SHOTS = [{"index": 1, "duration_sec": 3.0, "visual": "开场特写"}]


class TestProductionShotsPersisted:
    def _use_storage(self, storage: Any = None) -> Any:
        from sparkrise.modules.production.application import tasks as prod_tasks

        s = storage or InMemoryObjectStorage()
        prod_tasks.set_storage_factory(lambda: s)
        return s

    def test_shots_go_to_storage_and_workflow_step(self) -> None:
        db = SqliteDB(PROD_TABLES)
        _seed_prod(db)
        storage = self._use_storage()

        out = _run(
            "sr.production.generation.batch",
            {"task_id": "tk1", "progress": 100, "shots": SHOTS},
            db,
        )

        assert out["result"]["shots_persisted"] is True
        key = out["result"]["shots_ref"]
        assert key == "artifacts/t1/production/generation/tk1/shots.json"

        body = json.loads(storage.contents[("artifact", key)])
        assert body["shots"] == SHOTS
        assert body["task_id"] == "tk1"

        rows = db.conn.execute(
            'SELECT "step_id","run_id","step_key","step_version","status",'
            '"result_ref","input_hash" FROM "production_workflow_step"'
        ).fetchall()
        assert len(rows) == 1
        assert rows[0][1] == "wf1"
        assert rows[0][2] == "generation"
        assert rows[0][3] == "shots.v1"
        assert rows[0][4] == "succeeded"
        assert rows[0][5] == key
        assert bytes(rows[0][6]) == b"\x02" * 32

    def test_progress_still_advances(self) -> None:
        db = SqliteDB(PROD_TABLES)
        _seed_prod(db)
        self._use_storage()
        _run(
            "sr.production.generation.batch",
            {"task_id": "tk1", "progress": 100, "shots": SHOTS},
            db,
        )
        assert int(db.fetch("production_generate_task", task_id="tk1")["progress"]) == 100

    def test_same_input_reuses_step_row(self) -> None:
        """幂等：同 ``(run, step, version, input_hash)`` 只一行。"""
        db = SqliteDB(PROD_TABLES)
        _seed_prod(db)
        self._use_storage()
        payload = {"task_id": "tk1", "progress": 100, "shots": SHOTS}

        _run("sr.production.generation.batch", payload, db)
        db.conn.execute(
            'UPDATE "production_generate_task" SET "revision" = 5,'
            ' "last_run_version" = 1 WHERE "task_id" = \'tk1\''
        )
        _run("sr.production.generation.batch", payload, db)

        n = db.count("production_workflow_step")
        assert n == 1

    def test_storage_failure_keeps_task_moving(self) -> None:
        """写对象存储失败 → 不判任务失败（模型已经花过钱），但必须留痕。"""

        class _Boom(InMemoryObjectStorage):
            async def put_object(self, **kw: Any) -> None:
                raise ObjectWriteFailed(message="boom")

        db = SqliteDB(PROD_TABLES)
        _seed_prod(db)
        self._use_storage(_Boom())

        out = _run(
            "sr.production.generation.batch",
            {"task_id": "tk1", "progress": 100, "shots": SHOTS},
            db,
        )

        assert out["result"]["shots_persisted"] is False
        assert out["result"]["shots_skip_reason"] == "storage_failed"
        assert db.count("production_workflow_step") == 0
        assert int(db.fetch("production_generate_task", task_id="tk1")["progress"]) == 100

    def test_step_key_and_version_are_code_constants(self) -> None:
        from sparkrise.modules.production.application import tasks as prod_tasks

        assert prod_tasks.SHOTS_STEP_KEY == "generation"
        assert prod_tasks.SHOTS_STEP_VERSION == "shots.v1"
        assert prod_tasks.SHOTS_BUCKET == "artifact"
