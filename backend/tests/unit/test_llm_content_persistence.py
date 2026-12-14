"""UE-port-22 两处契约缺口：``ai.provider`` 载荷能装 prompt + plan 生成内容落库。

## 守什么

| 断言 | 守的是 |
| --- | --- |
| ``ProviderPayload`` 收 ``messages``/``prompt``，仍拒未知字段 | 载荷装得下，但拼错的键不会静默通过 |
| 空白 prompt / 空 messages 被拒 | "给了但等于没给"要在解析期暴露 |
| 处理器把**已校验**的 messages 传给端口 | 适配器真能拿到正文（不是只拿到 call_id） |
| ``PlanItem`` 严格校验（非法日期/空脚本/多余字段/非法类型） | 生成出来的行能直接写进 DDL |
| ``handle_plan`` 真建 content_item + script_revision + 回填指针 | 「生成成功却什么都没有」不再发生 |
| 重复投递不重复建（含同载荷重跑） | 幂等 |
| ``items`` 为空 → 只推进状态 + warning | 向后兼容，且不静默 |
| 「状态推进」的 UPDATE 在 INSERT 之后 | 失败方向选对：宁可状态没推进，也不 ready 却空日历 |
| production 的 ``shots`` 结构就位但**未落库**（有 warning） | 边界写清楚，不假装做了 |

真库验证（``sparkrise_e2e``）不在这里——见交付报告里的 SQL 记录。
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from typing import Any

import pytest
from pydantic import ValidationError as PydanticValidationError

from sparkrise.common.contracts.envelopes import ModuleName, Scope
from sparkrise.common.external_ports import reset_ports
from sparkrise.runtime import tasks as runtime_tasks
from sparkrise.runtime.celery_app import QUEUE_REGISTRY
from tests.unit._sqlite_session import SqliteDB

TID = "t1"
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)

PLAN_TABLES = ("plan_plan", "plan_content_item", "plan_script_revision")


@pytest.fixture(autouse=True)
def _isolate() -> Any:
    """把进程级的会话工厂与**对象存储解析缓存**一起归零。

    ``production.tasks._STORAGE`` / ``_STORAGE_RESOLVED``（tasks.py:97-99）是模块级
    全局：一旦某条用例触发过 ``_resolve_storage()``，同进程后面所有用例都继承那个
    实例 —— 于是「这条用例跑绿」可能只是因为它前面那条恰好解析成同一个值。
    不重置 → 结果取决于运行顺序；重置 → 每条用例都从「未解析」开始。
    """
    from sparkrise.modules.production.application import tasks as prod_tasks

    runtime_tasks.reset_session_factory()
    prod_tasks.reset_storage_factory()
    reset_ports()
    yield
    runtime_tasks.reset_session_factory()
    prod_tasks.reset_storage_factory()
    reset_ports()


# ---------------------------------------------------------------------------
# 任务投递工具（与 test_runtime_task_handlers.py 同构，保持本文件自包含）
# ---------------------------------------------------------------------------


def _envelope(task_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    spec = next(q for q in QUEUE_REGISTRY if q.task_name() == task_name)
    return {
        "task_id": "b" * 32,
        "owner": ModuleName(spec.owner),
        "role": spec.role,
        "lane": spec.lane.value,
        "scope": Scope(tenant_id=TID),
        "payload": payload,
        "run_id": "run_p22",
    }


def _run(task_name: str, payload: dict[str, Any], db: SqliteDB) -> dict[str, Any]:
    runtime_tasks.set_session_factory(db.session_factory())
    task = runtime_tasks.REGISTERED_TASKS[task_name]
    return task.apply(kwargs=_envelope(task_name, payload)).get()


def _direct(task_name: str, payload: dict[str, Any], db: SqliteDB) -> Any:
    """直接调处理器（不经 Celery）——用于断言精确异常类型。"""
    import asyncio
    import importlib

    from sparkrise.runtime.task_handlers import HANDLER_MAP
    from sparkrise.runtime.tasks import TaskEnvelopeV3

    module_path, attr = HANDLER_MAP[task_name]
    handler = getattr(importlib.import_module(module_path), attr)
    envelope = TaskEnvelopeV3(**_envelope(task_name, payload))

    async def _go() -> Any:
        async with db.session_factory()() as session:
            return await handler(session, envelope)

    return asyncio.run(_go())


# ---------------------------------------------------------------------------
# 1. ProviderPayload：载荷装得下 prompt（缺口 1）
# ---------------------------------------------------------------------------


class TestProviderPayload:
    def _payload(self, **over: Any) -> Any:
        from sparkrise.modules.ai.application.tasks import ProviderPayload

        base: dict[str, Any] = {"call_id": "call_1"}
        base.update(over)
        return ProviderPayload.model_validate(base)

    def test_accepts_openai_messages(self) -> None:
        payload = self._payload(
            messages=[
                {"role": "system", "content": "你是策划"},
                {"role": "user", "content": "写一句 slogan"},
            ]
        )
        assert payload.messages is not None and len(payload.messages) == 2
        assert payload.prompt is None

    def test_accepts_plain_prompt(self) -> None:
        assert self._payload(prompt="写一句 slogan").prompt == "写一句 slogan"

    def test_still_forbids_unknown_fields(self) -> None:
        """``extra="forbid"`` 不能放开：拼错的 promt 必须被拒。"""
        with pytest.raises(PydanticValidationError, match="promt"):
            self._payload(promt="拼错的字段名")

    def test_rejects_empty_messages(self) -> None:
        with pytest.raises(PydanticValidationError, match="空数组"):
            self._payload(messages=[])

    def test_rejects_blank_prompt(self) -> None:
        with pytest.raises(PydanticValidationError, match="空白"):
            self._payload(prompt="   ")

    def test_rejects_message_without_role(self) -> None:
        with pytest.raises(PydanticValidationError, match="role"):
            self._payload(messages=[{"content": "hi"}])

    def test_both_absent_is_still_allowed_here(self) -> None:
        """两者都缺时**载荷载荷层不报错**（行为不变）：由适配器抛。

        若在载荷层就拒，`PortNotConfiguredError` 会被"缺 prompt"抢先，
        「没配 key」这个更重要的排障信息就被盖掉了。
        """
        payload = self._payload()
        assert payload.messages is None and payload.prompt is None


class TestProviderHandlerPassesPrompt:
    """处理器把**已校验**的消息交给端口（否则配好 key 也发不出去）。"""

    def test_messages_reach_the_port(self) -> None:
        from sparkrise.common.external_ports import CAP_AI_PROVIDER, register_port

        seen: dict[str, Any] = {}

        async def _port(**kwargs: Any) -> dict[str, Any]:
            seen.update(kwargs)
            return {"status": "succeeded", "usage": {"total_tokens": 3}}

        register_port(CAP_AI_PROVIDER, _port)

        db = SqliteDB(("ai_provider_call",))
        db.seed(
            "ai_provider_call",
            call_id="call1",
            tenant_id=TID,
            caller_service="plan",
            parent_run_id="pr1",
            parent_step_key="step1",
            logical_call_key="lk1",
            model_version_id="mv1",
            prompt_version_id="pv1",
            request_hash=b"\x07" * 32,
            status="running",
            budget_reservation_id="br1",
            cost_status="estimated",
            currency="CNY",
            deadline_at=NOW,
            created_at=NOW,
            updated_at=NOW,
            revision=1,
            provider_account_ref="pa1",
            provider_code="openai",
            parent_lease_epoch=1,
            parent_input_hash=b"\x08" * 32,
            parent_token_limit=1000,
            parent_cost_limit=10,
            capability_expires_at=NOW,
            access_scope="private",
            active_parent_slot="pr1:step1",
        )

        step = self._run_batch(db, "写一句 slogan")

        assert seen["payload"] == {"call_id": "call1", "prompt": "写一句 slogan"}
        assert step["status"] == "succeeded"

    def _run_batch(self, db: SqliteDB, prompt: str) -> dict[str, Any]:
        import asyncio
        import importlib

        from sparkrise.runtime.task_handlers import HANDLER_MAP
        from sparkrise.runtime.tasks import TaskEnvelopeV3

        module_path, attr = HANDLER_MAP["sr.ai.provider.batch"]
        handler = getattr(importlib.import_module(module_path), attr)
        envelope = TaskEnvelopeV3(
            **_envelope("sr.ai.provider.batch", {"call_id": "call1", "prompt": prompt})
        )

        async def _go() -> dict[str, Any]:
            async with db.session_factory()() as session:
                out = await handler(session, envelope)
                await session.commit()
                return out  # type: ignore[no-any-return]

        return asyncio.run(_go())


# ---------------------------------------------------------------------------
# 2. PlanResult / PlanItem 严格校验
# ---------------------------------------------------------------------------


class TestPlanResultValidation:
    def _item(self, **over: Any) -> dict[str, Any]:
        base: dict[str, Any] = {
            "schedule_date": "2026-12-15",
            "content_type": "video",
            "title": "秋季通勤穿搭",
            "script": "开场：早八通勤 3 分钟搞定穿搭。",
            "storyboard": [{"shot": 1, "visual": "地铁口"}],
        }
        base.update(over)
        return base

    def _result(self, **over: Any) -> Any:
        from sparkrise.modules.plan.application.tasks import PlanResult

        base: dict[str, Any] = {"status": "ready", "items": [self._item()]}
        base.update(over)
        return PlanResult.model_validate(base)

    def test_accepts_well_formed_items(self) -> None:
        result = self._result()
        assert result.items is not None
        assert result.items[0].schedule_date == date(2026, 12, 15)

    def test_items_default_none_keeps_old_behaviour(self) -> None:
        from sparkrise.modules.plan.application.tasks import PlanResult

        result = PlanResult.model_validate({"status": "ready"})
        assert result.items is None

    @pytest.mark.parametrize(
        ("over", "reason"),
        [
            ({"schedule_date": "2026-13-45"}, "非法日期"),
            ({"schedule_date": "下周三"}, "非日期文本"),
            ({"script": ""}, "空 script"),
            ({"script": "   "}, "空白 script"),
            ({"title": ""}, "空 title"),
            ({"content_type": "gif"}, "非法 content_type"),
            ({"storyboard": ["镜头1"]}, "storyboard 元素不是对象"),
            ({"storyboard": {"shot": 1}}, "storyboard 不是数组"),
            ({"extra_field": 1}, "多余字段"),
        ],
    )
    def test_rejects_malformed_items(self, over: dict[str, Any], reason: str) -> None:
        with pytest.raises(PydanticValidationError):
            self._result(items=[self._item(**over)])

    def test_failed_result_must_not_carry_items(self) -> None:
        with pytest.raises(PydanticValidationError, match="不能携带内容项"):
            self._result(status="failed", error_code="E2001")

    def test_content_type_whitelist_matches_http_layer(self) -> None:
        """worker 写列与 HTTP 写列必须是同一个枚举，否则互相读不出来。"""
        from sparkrise.modules.plan.api.routes.contents import CONTENT_TYPES
        from sparkrise.modules.plan.infrastructure.persistence.repositories import (
            PLAN_CONTENT_TYPES,
        )

        assert PLAN_CONTENT_TYPES == CONTENT_TYPES


# ---------------------------------------------------------------------------
# 3. handle_plan：真落内容（缺口 3）
# ---------------------------------------------------------------------------


def _seed_plan(db: SqliteDB, *, plan_id: str = "pl1", status: str = "generating") -> None:
    db.seed(
        "plan_plan",
        tenant_id=TID,
        workspace_id="w1",
        plan_id=plan_id,
        library_id="lib1",
        product_stage="launch",
        audience="a",
        scenes="[]",
        selling_points="[]",
        content_style="[]",
        platforms="[]",
        plan_period="week",
        priority_products="[]",
        custom_fields="{}",
        knowledge_ids="[]",
        status=status,
        created_at=NOW,
        updated_at=NOW,
        revision=3,
        model_snapshot="{}",
        last_run_version=2,
        input_snapshot="{}",
        business_node_id="n1",
    )


def _query(
    db: SqliteDB, sql: str, params: dict[str, Any] | tuple[Any, ...] = ()
) -> list[dict[str, Any]]:
    """直接查 sqlite（需要跨行/跨表断言时用，`SqliteDB.fetch` 只取一行）。"""
    cursor = db.conn.execute(sql, params)
    names = [d[0] for d in cursor.description]
    return [dict(zip(names, row, strict=False)) for row in cursor.fetchall()]


def _items_payload(*titles: str) -> dict[str, Any]:
    return {
        "plan_id": "pl1",
        "result": {
            "status": "ready",
            "items": [
                {
                    "schedule_date": f"2026-12-{15 + i}",
                    "content_type": "video",
                    "title": title,
                    "script": f"{title} 的脚本正文",
                    "storyboard": [{"shot": 1, "visual": title}],
                }
                for i, title in enumerate(titles)
            ],
        },
    }


class TestHandlePlanPersistsContent:
    def test_items_become_content_items_and_revisions(self) -> None:
        db = SqliteDB(PLAN_TABLES)
        _seed_plan(db)

        out = _run("sr.plan.plan.batch", _items_payload("条目A", "条目B"), db)

        assert out["result"]["status"] == "ready"
        assert out["result"]["content_items"] == 2

        assert db.count("plan_content_item", plan_id="pl1") == 2
        first = _query(
            db,
            'SELECT * FROM "plan_content_item" ORDER BY "schedule_date" LIMIT 1',
        )[0]

        # 指针回填 + 未代用户确认
        assert first["current_script_revision_id"] is not None
        assert first["confirmed_script_revision_id"] is None
        assert int(first["requires_reconfirmation"]) == 0
        assert first["status"] == "draft"
        assert first["tenant_id"] == TID and first["library_id"] == "lib1"
        assert first["business_node_id"] == "n1"

        # 剧本版本真的落在被指向的那一版
        revs = _query(
            db,
            'SELECT "script_revision_id", "version_no", "title", "script", "storyboard"'
            '  FROM "plan_script_revision" WHERE "content_id" = :cid',
            {"cid": first["content_id"]},
        )
        assert len(revs) == 1
        assert revs[0]["script_revision_id"] == first["current_script_revision_id"]
        assert int(revs[0]["version_no"]) == 1
        assert revs[0]["title"] == "条目A"
        assert "脚本正文" in revs[0]["script"]
        assert json.loads(revs[0]["storyboard"]) == [{"shot": 1, "visual": "条目A"}]

        # 状态最后推进
        assert db.fetch("plan_plan", plan_id="pl1")["status"] == "ready"

    def test_repeat_delivery_is_idempotent(self) -> None:
        """同一载荷重复投递：状态终态短路，不重复建。"""
        db = SqliteDB(PLAN_TABLES)
        _seed_plan(db)
        payload = _items_payload("条目A", "条目B")

        _run("sr.plan.plan.batch", payload, db)
        out2 = _run("sr.plan.plan.batch", payload, db)

        assert out2["result"]["unchanged"] is True
        assert db.count("plan_content_item", plan_id="pl1") == 2
        assert db.count("plan_script_revision") == 2

    def test_rerun_of_same_items_skips_existing_rows(self) -> None:
        """状态被重置后重跑：确定性 ID 命中 → 跳过，不产出 v2/v3。"""
        db = SqliteDB(PLAN_TABLES)
        _seed_plan(db)
        payload = _items_payload("条目A", "条目B")
        _run("sr.plan.plan.batch", payload, db)

        # 模拟"状态没推进（或又被重置）但内容已提交"的上一轮
        db.conn.execute(
            'UPDATE "plan_plan" SET "status" = \'generating\', "revision" = 9'
            ' WHERE "plan_id" = \'pl1\''
        )
        out = _run("sr.plan.plan.batch", payload, db)

        assert out["result"]["content_items"] == 0
        assert out["result"]["skipped_existing"] == 2
        assert db.count("plan_content_item", plan_id="pl1") == 2
        assert db.count("plan_script_revision") == 2  # 没有多出 v2

    def test_status_update_happens_after_content_insert(self) -> None:
        """失败方向：内容先写、状态最后推。

        sqlite 替身是自动提交的，测不了回滚；所以直接断言**语句顺序**：
        ``UPDATE plan_plan`` 必须排在所有 ``INSERT INTO plan_content_item``
        之后——这样真库上一旦内容写失败，状态就不会先变成 ready。
        """
        db = SqliteDB(PLAN_TABLES)
        _seed_plan(db)
        _run("sr.plan.plan.batch", _items_payload("条目A"), db)

        sqls = [sql for sql, _ in db.sessions[0].executed]
        updates = [i for i, s in enumerate(sqls) if s.strip().startswith("UPDATE plan_plan")]
        inserts = [i for i, s in enumerate(sqls) if "INSERT INTO plan_content_item" in s]
        assert updates and inserts, "该用例必须真的写了内容也推了状态"
        assert max(inserts) < min(updates), "状态推进不能早于内容写入"

    def test_empty_items_falls_back_to_old_behaviour(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """items 为空 → 只推进状态（不卡状态机），但必须留 warning。"""
        db = SqliteDB(PLAN_TABLES)
        _seed_plan(db)

        with caplog.at_level("WARNING"):
            out = _run(
                "sr.plan.plan.batch",
                {"plan_id": "pl1", "result": {"status": "ready"}},
                db,
            )

        assert out["result"]["status"] == "ready"
        assert "content_items" not in out["result"]
        assert db.count("plan_content_item", plan_id="pl1") == 0
        assert db.fetch("plan_plan", plan_id="pl1")["status"] == "ready"
        assert any("未返回内容项" in r.message for r in caplog.records)

    def test_failed_result_without_items_does_not_warn(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """``failed`` 本来就没有内容：不该打"未返回内容项"的告警（避免噪声）。"""
        db = SqliteDB(PLAN_TABLES)
        _seed_plan(db)

        with caplog.at_level("WARNING"):
            out = _run(
                "sr.plan.plan.batch",
                {"plan_id": "pl1", "result": {"status": "failed", "error_code": "E2001"}},
                db,
            )

        assert out["result"]["status"] == "failed"
        assert not any("未返回内容项" in r.message for r in caplog.records)
        assert db.count("plan_content_item", plan_id="pl1") == 0
        row = db.fetch("plan_plan", plan_id="pl1")
        assert row["status"] == "failed" and row["error_code"] == "E2001"

    def test_content_item_id_is_deterministic(self) -> None:
        from sparkrise.modules.plan.application.tasks import content_item_id_for

        a = content_item_id_for(TID, "pl1", 0)
        assert a == content_item_id_for(TID, "pl1", 0)
        assert a != content_item_id_for(TID, "pl1", 1)
        assert a != content_item_id_for(TID, "pl2", 0)
        assert len(a) <= 150 and a.startswith("cnt_")


# ---------------------------------------------------------------------------
# 4. production：shots 结构就位、明确未落库
# ---------------------------------------------------------------------------


class TestProductionShots:
    def _seed(self, db: SqliteDB) -> None:
        db.seed(
            "production_generate_task",
            tenant_id=TID,
            workspace_id="w1",
            task_id="tk1",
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
            model_snapshot="{}",
            workflow_run_id="wf1",
            last_run_version=1,
            script_snapshot="{}",
            input_hash=b"\x01" * 32,
            source_snapshot="{}",
            business_node_id="n1",
        )

    def test_step_result_accepts_shots(self) -> None:
        from sparkrise.modules.production.application.tasks import StepResult

        step = StepResult.model_validate(
            {"progress": 100, "shots": [{"index": 1, "visual": "开场特写"}]}
        )
        assert step.shots == [{"index": 1, "visual": "开场特写"}]

    @pytest.mark.parametrize("shots", [[], ["镜头1"], [1]])
    def test_step_result_rejects_bad_shots(self, shots: list[Any]) -> None:
        from sparkrise.modules.production.application.tasks import StepResult

        with pytest.raises(PydanticValidationError):
            StepResult.model_validate({"progress": 100, "shots": shots})

    def test_adapter_returns_shots_not_just_progress(self) -> None:
        from sparkrise.modules.production.infrastructure.adapters.generation import (
            map_generation_output,
        )

        produced = map_generation_output(
            json.dumps({"shots": [{"index": 1, "visual": "开场"}], "total_duration_sec": 30})
        )
        assert produced["progress"] == 100
        assert produced["shots"] == [{"index": 1, "visual": "开场"}]

    def test_handler_logs_when_storage_missing(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """**没有可用的持久对象存储** → 分镜不落库，但必须可见（warning + 返回原因）。

        这条验的是 ``_resolve_storage()`` 返回 ``None`` 时 ``no_storage`` 分支被走到
        （``tasks.py:257``），且**不重跑模型调用**、任务状态照常推进。

        **注入的是「没有端口」（``lambda: None``），不是内存实现**：按
        ``tasks.py:128-130``，工厂返回值被原样采信，不经过 ``:145-150`` 那段
        「内存实现视作不可用」的判定——注入内存实现会真的去写对象再 ``commit_result``，
        那是另一条用例（``test_llm_dispatch_and_result.py`` 的
        ``TestProductionShotsPersisted``）的职责，不是这条。

        **前提必须显式注入**，不能靠「进程环境里没有 ``SPARKRISE_OBJECT_*``」来制造
        「没有存储」——那样同一条用例在配了真 S3 的机器上会走成 ``storage_failed``，
        断言与失败类型都变味。
        """
        from sparkrise.modules.production.application import tasks as prod_tasks

        prod_tasks.set_storage_factory(lambda: None)

        db = SqliteDB(("production_generate_task",))
        self._seed(db)

        with caplog.at_level("WARNING"):
            out = _run(
                "sr.production.generation.batch",
                {"task_id": "tk1", "progress": 100, "shots": [{"index": 1}]},
                db,
            )

        assert out["result"]["progress"] == 100
        assert out["result"]["shots_persisted"] is False
        assert out["result"]["shots_skip_reason"] == "no_storage"
        assert any("未落库" in r.message for r in caplog.records)
        # 任务本身照常推进（分镜缺失不阻塞状态机，与 plan 的取舍一致）
        assert int(db.fetch("production_generate_task", task_id="tk1")["progress"]) == 100
