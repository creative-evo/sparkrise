"""run 执行器的守门测试：注册表不许漏、链路必须真跑。

## 守的是什么缺陷

``common/run_dispatch.handle_run_dispatch`` 领到 run 之后查 ``(module, run_type)``
的执行器；查不到就**保持 running + 打开的 attempt + WARNING**
（``run.dispatch.no_executor``）——这个行为是对的（不假装成功），
但如果没有执行器，业务永远跑不完：202 给了、run 领了、就是没人干活。

本文件三条断言，每条都做过变异验证（见各用例 docstring）：

| 断言 | 变异方式 | 结果 |
| --- | --- | --- |
| 仓里**每个** ``run_type`` 字面量都必须「已登记执行器」或「显式声明延后」 | 从 ``RUN_EXECUTOR_MAP`` 删一条 | 红 |
| 登记的执行器真的能 import 且是协程函数（防 typo 导致永远无人消费） | 改函数名为不存在的 | 红 |
| ``asset.parse`` run 真的从 ``queued`` 跑到 ``succeeded`` | 不装配执行器 | 红 |

## 为什么用「扫描源码字面量」做清单

手写一份清单会和代码漂移（新增 run_type 忘了加进来）。这里直接从
``backend/src/sparkrise/modules/**`` 里抓 ``run_type="..."`` /
``XXX_RUN_TYPE = "..."``，所以**新加一个 run_type 就会让测试红**，
必须在那张表上做出「登记执行器」或「显式延后」的决定。

## 链路测试为什么是"真"的

表结构从 ``db/ddl-DB-0*.sql`` 转成 sqlite（``_sqlite_session``），
被测代码是**真的** ``handle_run_dispatch`` + **真的** ``handle_parse`` +
**真的**仓储 SQL，只把「ASR 端口」换成一个返回文本的替身
（那是外部能力，本来就不在本仓）。
"""

from __future__ import annotations

import importlib
import inspect
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from sparkrise.common import external_ports
from sparkrise.common.contracts.envelopes import ModuleName, Scope
from sparkrise.common.external_ports import CAP_ASSET_TRANSCRIBE
from sparkrise.common.run_dispatch import (
    handle_run_dispatch,
    register_run_executor,
    registered_run_executors,
    reset_run_executors,
)
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.runtime.task_handlers import (
    RUN_EXECUTOR_DEFERRED,
    RUN_EXECUTOR_MAP,
    install_handlers,
)

from tests.unit._sqlite_session import SqliteDB

TID = "t1"
WS = "w1"
LIB = "l1"

MODULES_DIR = Path(__file__).resolve().parents[2] / "src" / "sparkrise" / "modules"

#: 全仓 ``run_type`` 的**完整清单**（module, run_type）。
#:
#: 每一条都必须落在 :data:`RUN_EXECUTOR_MAP`（有处理器）或
#: :data:`RUN_EXECUTOR_DEFERRED`（动作归别的域 / 处理器未实现）里。
EXPECTED_RUN_TYPES: frozenset[tuple[str, str]] = frozenset(
    {
        ("plan", "plan.generate"),  # PL-02 生成
        ("plan", "plan.export"),  # PL-08 导出（执行器已在 plan 模块登记）
        ("insight", "metric_import"),  # IN-01 导入
        ("insight", "metric_sync"),  # IN-03 同步
        ("insight", "insight_report"),  # IN-05 报告
        ("insight", "insight.suggestion.apply"),  # IN-07 应用建议（C6 执行器已登记）
        ("asset", "asset.upload_verify"),
        ("asset", "asset.parse"),  # AS ingest（INGEST_RUN_TYPE）
        ("asset", "asset.compliance"),  # AI-06 异步合规（COMPLIANCE_RUN_TYPE）
        ("asset", "asset.export"),  # AS-28 导出素材包（W4 已登记执行器）
        ("distribution", "publish"),  # DS-03 发布
        ("distribution", "distribution.export"),  # DS-06 人工导出（W4 已登记执行器）
        ("production", "production.generate"),  # PR-01 生成
        ("production", "production.render_confirm"),  # PR-06 确认渲染
        ("production", "production.regen_shot"),  # PR-07 镜头重生成
        ("production", "production.audio_generate"),  # PR-08 音频重生成
        ("production", "production.viral_handoff"),  # VR-05 交接生产
        ("viral", "viral_analyze"),  # VR-01 导入后的结构拆解（202 受理建 run）
    }
)

#: 抓 ``run_type="literal"`` / ``RUN_TYPE = "literal"`` / ``INGEST_RUN_TYPE = "..."``
#: （**大小写不敏感**：本仓有 ``RUN_TYPE`` 与 ``INGEST_RUN_TYPE`` 两种常量名）
_RUN_TYPE_RE = re.compile(
    r"""(?i)run_type\s*=\s*["']([a-z][a-z0-9_.]*)["']"""
)


def _discovered_run_types() -> set[tuple[str, str]]:
    """扫源码里所有 run_type 字面量（模块名取自 ``modules/<name>/``）。"""
    found: set[tuple[str, str]] = set()
    for path in MODULES_DIR.rglob("*.py"):
        if path.name == "run_observation.py":
            continue  # DTO read projections do not create executable runs.
        relative = path.relative_to(MODULES_DIR).parts
        if not relative:
            continue
        module = relative[0]
        text = path.read_text(encoding="utf-8", errors="replace")
        for literal in _RUN_TYPE_RE.findall(text):
            found.add((module, literal))
    return found


@pytest.fixture(autouse=True)
def _isolate_executors() -> Any:
    """执行器是**进程内**注册表，用例之间必须互不污染。"""
    reset_run_executors()
    yield
    reset_run_executors()


def _envelope(
    run_id: str,
    *,
    owner: ModuleName = ModuleName.ASSET,
    run_type: str = "asset.parse",
    lane: str = "media",
    aggregate_type: str = "asset",
    aggregate_id: str = "ast1",
) -> Any:
    from sparkrise.runtime.tasks import TaskEnvelopeV3

    return TaskEnvelopeV3(
        task_id="a" * 32,
        owner=owner,
        role="run",
        lane=lane,
        scope=Scope(tenant_id=TID, workspace_id=WS, library_id=LIB),
        run_id=run_id,
        payload={
            "run_type": run_type,
            "run_status": "queued",
            "previous_status": "created",
            "aggregate_type": aggregate_type,
            "aggregate_id": aggregate_id,
            "aggregate_revision": 1,
        },
    )


class _session:
    """``SqliteDB.session_factory()`` 的同步包装（与 ``test_run_dispatch`` 一致）。"""

    def __init__(self, db: SqliteDB) -> None:
        self._cm = db.session_factory()()

    async def __aenter__(self) -> Any:
        return await self._cm.__aenter__()

    async def __aexit__(self, *exc: Any) -> Any:
        return await self._cm.__aexit__(*exc)


# ---------------------------------------------------------------------------
# 1. 注册表：能 import、可调用、是协程
# ---------------------------------------------------------------------------


class TestRegisteredExecutorsAreReal:
    def test_every_registered_executor_imports_and_is_callable(self) -> None:
        """逐条 import 真模块真属性——typo 会让 run 永远停在 running。"""
        assert RUN_EXECUTOR_MAP, "执行器注册表不能为空"
        for (module, run_type), (module_path, attr) in RUN_EXECUTOR_MAP.items():
            mod = importlib.import_module(module_path)
            executor = getattr(mod, attr)
            assert callable(executor), f"{module}/{run_type} 的执行器不可调用"
            assert inspect.iscoroutinefunction(executor), (
                f"{module}/{run_type} 的执行器必须是 async（dispatch 会 await）"
            )
            # 签名必须是 (session, run, envelope, ctx, *, lease)
            params = inspect.signature(executor).parameters
            for name in ("session", "run", "envelope", "ctx", "lease"):
                assert name in params, f"{module}/{run_type} 缺参数 {name}"

    def test_install_handlers_registers_exactly_the_map(self) -> None:
        """``install_handlers`` 装出来的必须与 ``RUN_EXECUTOR_MAP`` 逐条一致。"""
        install_handlers()
        expected = sorted(f"{m}:{r}" for m, r in RUN_EXECUTOR_MAP)
        assert registered_run_executors() == expected

    def test_register_rejects_non_callable(self) -> None:
        with pytest.raises(TypeError):
            register_run_executor("plan", "plan.generate", "not-a-function")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 2. 覆盖：源码里出现的每个 run_type 都有交代
# ---------------------------------------------------------------------------


class TestCoverageOfEveryRunType:
    def test_inventory_matches_source(self) -> None:
        """硬编码清单必须与源码字面量一致（新增 run_type 立刻红）。

        变异验证：把 ``EXPECTED_RUN_TYPES`` 里删掉一条 → 红；
        或在路由里新增 ``run_type="plan.foo"`` → 红。
        """
        discovered = _discovered_run_types()
        missing = EXPECTED_RUN_TYPES - discovered
        extra = discovered - EXPECTED_RUN_TYPES
        assert not missing, f"清单里有、源码里没有（清单过期）：{sorted(missing)}"
        assert not extra, (
            f"源码里新增了 run_type 但清单没更新：{sorted(extra)}；"
            "请在 EXPECTED_RUN_TYPES 里登记，并决定是登记执行器还是显式延后"
        )

    def test_every_run_type_is_registered_or_explicitly_deferred(self) -> None:
        """每个 run_type 必须有交代：要么登记执行器，要么写清为什么不登记。

        变异验证：从 ``RUN_EXECUTOR_MAP`` 删掉 ``("asset","asset.parse")`` →
        红（既不在 map 也不在 deferred）。
        """
        registered = set(RUN_EXECUTOR_MAP)
        deferred = set(RUN_EXECUTOR_DEFERRED)
        unaccounted = EXPECTED_RUN_TYPES - registered - deferred
        assert not unaccounted, (
            f"这些 run_type 既没有执行器也没有延后说明（会被领了但没人干）：{sorted(unaccounted)}"
        )

    def test_deferred_run_types_are_not_registered(self) -> None:
        """延后名单与登记表必须互斥：延后的 run_type 不许偷偷装个空执行器。"""
        overlap = set(RUN_EXECUTOR_DEFERRED) & set(RUN_EXECUTOR_MAP)
        assert not overlap, f"既延后又登记：{sorted(overlap)}"

    def test_deferred_all_have_reason(self) -> None:
        for key, reason in RUN_EXECUTOR_DEFERRED.items():
            assert len(reason) >= 10, f"{key} 的延后理由太短，等于没写"

    def test_deferred_entries_are_real_run_types(self) -> None:
        assert set(RUN_EXECUTOR_DEFERRED) <= EXPECTED_RUN_TYPES

    def test_suggestion_apply_executor_is_registered_and_not_deferred(self) -> None:
        """C6：``insight.suggestion.apply`` 已登记执行器，且不在延后名单。

        变异验证：从 ``RUN_EXECUTOR_MAP`` 删掉该条并加回 deferred → 红；
        只加回 deferred 不加回 map 也会被 ``test_deferred_run_types_are_not_registered``
        与上一条覆盖断言拦住。
        """
        key = ("insight", "insight.suggestion.apply")
        assert key in RUN_EXECUTOR_MAP
        assert key not in RUN_EXECUTOR_DEFERRED
        assert RUN_EXECUTOR_MAP[key] == (
            "sparkrise.modules.insight.application.run_executor",
            "execute_suggestion_apply_run",
        )


# ---------------------------------------------------------------------------
# 3. 真链路：asset.parse 从 queued 跑到 succeeded
# ---------------------------------------------------------------------------

_ASSET_TABLES = (
    "asset_workflow_run",
    "asset_workflow_attempt",
    "asset_workflow_event",
    "asset_outbox_event",
    "asset_parse_task",
    "asset_asset",
)


@pytest.fixture()
def asset_db() -> Any:
    db = SqliteDB(_ASSET_TABLES)
    yield db
    db.close()


@pytest.fixture(autouse=True)
def _clean_ports() -> Any:
    external_ports.reset_ports()
    yield
    external_ports.reset_ports()


async def _start_asset_run(db: SqliteDB) -> str:
    runs = WorkflowRunRepository("asset")
    async with _session(db) as session:
        out = await runs.start(
            session,
            tenant_id=TID,
            run_type="asset.parse",
            aggregate_type="asset",
            aggregate_id="ast1",
            aggregate_revision=1,
            command_id="cmd-1",
            input_payload={"asset_id": "ast1"},
            max_steps=8,
            max_tokens=1,
            max_cost=Decimal("0"),
            workspace_id=WS,
            library_id=LIB,
            business_node_id=LIB,
        )
        await session.commit()
    return str(out["run_id"])


def _seed_parse_task(db: SqliteDB, run_id: str) -> None:
    from datetime import UTC, datetime

    now = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    db.seed(
        "asset_parse_task",
        tenant_id=TID,
        workspace_id=WS,
        parse_id="par1",
        library_id=LIB,
        asset_id="ast1",
        status="parsing",
        stage="queued",
        progress=0,
        retry_count=0,
        retryable=1,
        degrade="{}",
        created_at=now,
        updated_at=now,
        revision=1,
        workflow_run_id=run_id,
        last_run_version=1,
        index_status="pending",
        asset_version_id="av1",
        business_node_id=LIB,
    )
    db.seed(
        "asset_asset",
        tenant_id=TID, workspace_id=WS, asset_id="ast1", library_id=LIB,
        category_id=None, asset_type="video", file_key="k", sha256=b"\x00" * 32,
        size_bytes=1, duration_sec=0, tags="[]", ai_tags="[]", status="pending",
        version=1, uploader="a", license="{}", auth_expire=None, channels="[]",
        commercial=1, angles_3d="[]", project_tags="[]", degraded=0, error_code="",
        deleted_at=None, created_at=now, updated_at=now, revision=1,
        current_version_id="av1", rights_status="unknown", business_node_id=LIB,
    )
    db.conn.commit()


class TestAssetParseChain:
    """queued → running → 执行器 → 业务 ready → run succeeded（全真）。"""

    async def test_pending_does_not_die_on_third_poll(self, asset_db, monkeypatch):
        from unittest.mock import AsyncMock
        from sparkrise.modules.asset.application import tasks

        run_id = await _start_asset_run(asset_db)
        _seed_parse_task(asset_db, run_id)
        install_handlers()
        submit = AsyncMock(return_value={"brandvault": "accepted", "brandvault_task_id": "id"})
        poll = AsyncMock(return_value={"brandvault_status": "running", "brandvault_task_id": "id"})
        monkeypatch.setattr(tasks, "_sync_to_brandvault", submit)
        monkeypatch.setattr(tasks, "_query_brandvault_task", poll)
        for _ in range(4):
            asset_db.conn.execute("UPDATE asset_workflow_run SET next_attempt_at='2025-01-01 00:00:00'")
            asset_db.conn.commit()
            async with _session(asset_db) as session:
                result = await handle_run_dispatch(session, _envelope(run_id))
                await session.commit()
            assert result["result"]["run_status"] == "retrying"
        submit.assert_awaited_once()
        assert poll.await_count == 3
        assert asset_db.count("asset_outbox_event") == 5

    async def test_run_is_advanced_to_succeeded(self, asset_db: SqliteDB) -> None:
        # 外部能力（ASR）用替身：文本由"供应商"返回，其余全是被测代码
        external_ports.register_port(
            CAP_ASSET_TRANSCRIBE,
            lambda **_: {"text": "第一段内容\n第二段内容"},
        )
        run_id = await _start_asset_run(asset_db)
        _seed_parse_task(asset_db, run_id)
        assert asset_db.fetch("asset_workflow_run", run_id=run_id)["status"] == "queued"

        install_handlers()  # 装配**真**执行器

        async with _session(asset_db) as session:
            result = await handle_run_dispatch(session, _envelope(run_id))
            await session.commit()

        assert result["claimed"] is True
        assert result["executed"] is True, "执行器必须被真的调用"
        assert result["result"]["run_status"] == "succeeded"

        run = asset_db.fetch("asset_workflow_run", run_id=run_id)
        assert run["status"] == "succeeded", "run 必须被收尾，不能停在 running"
        task = asset_db.fetch("asset_parse_task", parse_id="par1")
        assert task["status"] == "ready"
        assert task["stage"] == "done"
        assert asset_db.fetch("asset_asset", asset_id="ast1")["status"] == "ready"
        attempt = asset_db.fetch("asset_workflow_attempt", run_id=run_id)
        assert attempt["status"] == "succeeded"

        # 状态变化真的进了事件流（前端进度从这里读）
        event = asset_db.conn.execute(
            'SELECT payload FROM "asset_workflow_event" WHERE run_id = ?', (run_id,)
        ).fetchone()
        assert event is not None
        assert "running" in str(event[0])

    async def test_no_executor_is_not_faked_as_success(
        self, asset_db: SqliteDB
    ) -> None:
        """**没有执行器时必须暴露**：run 保持 running、attempt 保持打开。

        变异验证：给 ``production.regen_shot`` 偷装一个返回 {} 的空执行器 → 红。
        ``production.regen_shot`` 仍是显式延后的 run_type（PR-07 没有处理器），
        这条用例同时守住「延后名单不许被偷偷变成空实现」。

        **``production.render_confirm`` 已不再是延后项**（W4 / 66 §13.1）：执行器
        ``execute_render_confirm_run`` 落地后它进了 ``RUN_EXECUTOR_MAP``（PR-06
        确认 → handle_render 唯一交接）。
        """
        runs = WorkflowRunRepository("production")
        db = SqliteDB(
            (
                "production_workflow_run",
                "production_workflow_attempt",
                "production_workflow_event",
                "production_outbox_event",
            )
        )
        try:
            async with _session(db) as session:
                out = await runs.start(
                    session,
                    tenant_id=TID,
                    run_type="production.regen_shot",
                    aggregate_type="production_edit_version",
                    aggregate_id="ev1",
                    aggregate_revision=1,
                    command_id="cmd-render-confirm",
                    input_payload={"edit_version_id": "ev1"},
                    max_steps=4,
                    max_tokens=1,
                    max_cost=Decimal("0"),
                    workspace_id=WS,
                    library_id=LIB,
                    business_node_id=LIB,
                )
                await session.commit()
            run_id = str(out["run_id"])
            install_handlers()

            async with _session(db) as session:
                result = await handle_run_dispatch(
                    session,
                    _envelope(
                        run_id,
                        owner=ModuleName.PRODUCTION,
                        run_type="production.regen_shot",
                        lane="batch",
                        aggregate_type="production_edit_version",
                        aggregate_id="ev1",
                    ),
                )
                await session.commit()

            assert result["claimed"] is True
            assert result["executed"] is False
            assert result["reason"] == "no_executor"
            run = db.fetch("production_workflow_run", run_id=run_id)
            assert run["status"] == "running", "不许假装成 succeeded"
            attempt = db.fetch("production_workflow_attempt", run_id=run_id)
            assert attempt["status"] == "running", "attempt 必须保持打开（缺口可见）"
        finally:
            db.close()


# ---------------------------------------------------------------------------
# 4. W4：production.render_confirm → 实际渲染（handle_render）的唯一交接
# ---------------------------------------------------------------------------

_RENDER_TABLES = (
    "production_workflow_run",
    "production_workflow_attempt",
    "production_workflow_event",
    "production_outbox_event",
    "production_generate_task",
    "production_edit_version",
)


class TestRenderConfirmChain:
    """PR-06 确认渲染的 run 必须能被执行器推进到真实渲染（W4 / 66 §13.1）。"""

    async def test_render_confirm_executes_handle_render_and_finishes_run(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from datetime import UTC, datetime

        from sparkrise.common import external_ports
        from sparkrise.common.external_ports import CAP_PRODUCTION_RENDER

        db = SqliteDB(_RENDER_TABLES)
        try:
            runs = WorkflowRunRepository("production")
            now = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
            # 先建 run（aggregate_id=edit_id）→ 建 edit_version → 建 generate_task
            async with _session(db) as session:
                out = await runs.start(
                    session,
                    tenant_id=TID,
                    run_type="production.render_confirm",
                    aggregate_type="production_edit_version",
                    aggregate_id="ev1",
                    aggregate_revision=1,
                    command_id="cmd-rc",
                    scope_snapshot={"timeline_hash": "00" * 32, "task_id": "tsk1"},
                    input_payload={"edit_id": "ev1"},
                    max_steps=8,
                    max_tokens=1,
                    max_cost=Decimal("0"),
                    workspace_id=WS,
                    library_id=LIB,
                    business_node_id=LIB,
                )
                run_id = str(out["run_id"])
                await session.commit()

            db.seed(
                "production_generate_task",
                tenant_id=TID,
                workspace_id=WS,
                task_id="tsk1",
                library_id=LIB,
                content_id="c1",
                mode="video",
                ratio="9:16",
                voice="",
                bgm="",
                target_duration=15,
                material_preference="",
                avatar_id="",
                knowledge_ids="[]",
                asset_refs="[]",
                status="generating",
                progress=50,
                cost_points=10,
                output_key="",
                cover_key="",
                ai_label=0,
                audit_status="pending",
                error_code="",
                retry_count=0,
                idempotency_key="",
                created_at=now,
                finished_at=None,
                updated_at=now,
                revision=1,
                model_version_id="",
                model_snapshot="{}",
                workflow_run_id=run_id,
                last_run_version=1,
                script_revision_ref="",
                script_snapshot="{}",
                input_hash=b"\x00" * 32,
                source_snapshot="{}",
                points_reservation_id="",
                billing_command_id="",
                pricing_policy_id="",
                prompt_version_id="",
                workflow_version_id="",
                approval_ref="",
                artifact_id="",
                business_node_id=LIB,
            )
            db.seed(
                "production_edit_version",
                tenant_id=TID,
                workspace_id=WS,
                edit_id="ev1",
                library_id=LIB,
                task_id="tsk1",
                version_no=1,
                edited_script="",
                replaced_clips="[]",
                subtitles="[]",
                voice="",
                bgm="",
                tracks="[]",
                style_params="{}",
                status="rendering",
                is_draft=0,
                output_key="",
                created_at=now,
                updated_at=now,
                revision=1,
                parent_edit_id=None,
                timeline_schema_version="v1",
                timeline_hash=b"\x00" * 32,
                source_snapshot="{}",
                render_run_id=run_id,
                last_run_version=1,
                artifact_id="",
                business_node_id=LIB,
            )
            db.conn.commit()

            # 替身渲染端口：末段带 settle，走 handle_render → _advance → settle
            seen: list[dict] = []

            async def _port(**kw: Any) -> dict:
                seen.append(kw)
                return {
                    "progress": 100,
                    "settle": {
                        "actual_points": 10,
                        "billing_command_id": "render:tsk1",
                        "output_key": "artifacts/t1/video.mp4",
                    },
                }

            external_ports.register_port(CAP_PRODUCTION_RENDER, _port)
            install_handlers()

            async with _session(db) as session:
                result = await handle_run_dispatch(
                    session,
                    _envelope(
                        run_id,
                        owner=ModuleName.PRODUCTION,
                        run_type="production.render_confirm",
                        lane="batch",
                        aggregate_type="production_edit_version",
                        aggregate_id="ev1",
                    ),
                )
                await session.commit()

            assert result["claimed"] is True
            assert result["executed"] is True, "render_confirm 执行器必须被真的调用"
            assert seen and seen[0]["task_id"] == "tsk1"
            run = db.fetch("production_workflow_run", run_id=run_id)
            assert run["status"] == "succeeded"
            task = db.fetch("production_generate_task", task_id="tsk1")
            assert task["status"] == "ready"
            # W4 采纳：编辑版本被登记为 ready 且 output_key 落库
            edit = db.fetch("production_edit_version", tenant_id=TID, edit_id="ev1")
            assert edit["status"] == "ready", "渲染完成后编辑版本应被采纳（mark_ready）"
            assert edit["output_key"] == "artifacts/t1/video.mp4"
        finally:
            external_ports.reset_ports()
            db.close()
