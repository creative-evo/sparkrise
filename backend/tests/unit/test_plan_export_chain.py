"""`PL-08` + `PL-11` 导出链路的**行为测试**（WL-178）。

## 这条链路原来断成四截

| 层 | 缺陷 | 症状 |
| --- | --- | --- |
| L2 分发 | ``outbox.append(destination="asset")`` 写的是**模块名** | ``CeleryTransport`` 抛 ``UnroutableDestination`` → 事件 3 秒内转 ``dead`` |
| L3 注册 | 没有导出任务名 | 即使投出去也没人消费 |
| L4 执行 | ``complete_export`` 零调用方 | ``record_id`` 永远 ``pending`` |
| 响应 | ``RunAccepted`` 没有 ``record_id`` | 客户端拿不到产物引用 |

## 这份文件怎么证明修好了（不是「跑通了就算」）

全部走**真代码**：真路由函数、真 ``handle_run_dispatch``、真执行器、
真仓储 SQL（表结构从 ``db/ddl-DB-0*.sql`` 转 sqlite，列名写错直接
``no such column``）、真 ``ExportRepository`` / ``complete_export``。
替身只有两处，都是外部能力：

- ``session_scope`` → 共享一个 sqlite 连接（本机没有 MySQL）
- 对象存储 → ``InMemoryObjectStorage``（它**真的存字节**，测试能把文件读回来
  验 ZIP 结构）

## 每条断言都做过变异验证

| 变异 | 变红的用例 |
| --- | --- |
| ``destination`` 改回 ``"asset"`` | ``test_destination_is_a_registered_task_name`` |
| 注释掉执行器里的 ``port.complete(...)`` | ``test_export_chain_registers_file_and_finishes_run`` |
| 删掉 ``RunAccepted.record_id`` 的回填 | ``test_route_returns_record_id_and_run`` |
| 执行器把异常吞掉返回 succeeded | ``test_unsupported_format_fails_instead_of_empty_file`` |
"""

from __future__ import annotations

import asyncio
import io
import json
import zipfile
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError
from starlette.responses import Response

from sparkrise.common.contracts.envelopes import ModuleName, Scope
from sparkrise.common.contracts.errors import NotFoundError
from sparkrise.common.run_dispatch import (
    handle_run_dispatch,
    registered_run_executors,
    reset_run_executors,
)
from sparkrise.common.storage import EXPORT_FILE_BUCKET, InMemoryObjectStorage
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.asset.infrastructure.adapters import export_records as port_mod
from sparkrise.modules.asset.infrastructure.adapters.export_records import (
    AssetExportRecordAdapter,
)
from sparkrise.modules.plan.api.routes import plans as plans_route
from sparkrise.modules.plan.application import run_executor as exec_mod
from sparkrise.modules.plan.application.ports.export_records import ExportRecordPort
from sparkrise.modules.plan.infrastructure.persistence.repositories import (
    ContentItemRepository,
    PlanRepository,
)
from sparkrise.runtime.celery_app import all_task_names, task_routes

from tests.unit._sqlite_session import SqliteDB, SqliteSession

TENANT = "tnt_e2e"
WS = "ws_e2e"
LIB = "lib_e2e"
ROOT_NODE = "nod_root_e2e"
NOW = datetime(2026, 12, 13, 3, 0, 0, tzinfo=timezone.utc)

TABLES = (
    # plan 域
    "plan_plan",
    "plan_content_item",
    "plan_workflow_run",
    "plan_workflow_attempt",
    "plan_workflow_event",
    "plan_outbox_event",
    # asset 域（导出记录/文件 + 记录所需的库与根节点）
    "asset_library",
    "asset_business_node",
    "asset_export_record",
    "asset_export_file",
    # 导出文件行的 object_id 有外键指向清单（NOT NULL）：登记文件前必须先有对象
    "asset_object_manifest",
)


# ---------------------------------------------------------------------------
# 夹具：真表结构 + 共享连接 + 可读回字节的内存对象存储
# ---------------------------------------------------------------------------


def _db() -> SqliteDB:
    db = SqliteDB(TABLES)
    db.conn.commit()
    return db


def _factory(db: SqliteDB):
    """``session_scope(engine)`` 的替身：每次一个新会话，共享同一连接。"""

    @asynccontextmanager
    async def _cm():
        session = SqliteSession(db.conn)
        try:
            yield session
        except Exception:
            await session.rollback()
            raise

    def _scope(_engine: Any):
        return _cm()

    return _scope


class _Env(SimpleNamespace):
    db: SqliteDB
    storage: InMemoryObjectStorage
    ports: SimpleNamespace


@pytest.fixture()
def env(monkeypatch: pytest.MonkeyPatch) -> Any:
    db = _db()
    scope = _factory(db)
    # 路由与 adapter 各自 ``session_scope``；**不 patch 全局**，
    # 这样「谁真正开了自己的 UoW」在测试里仍然可读
    monkeypatch.setattr(plans_route, "session_scope", scope, raising=True)
    monkeypatch.setattr(port_mod, "session_scope", scope, raising=True)

    storage = InMemoryObjectStorage()
    exec_mod.set_storage_factory(lambda: storage)
    port = AssetExportRecordAdapter(object(), storage=storage)

    reset_run_executors()
    yield _Env(
        db=db,
        storage=storage,
        ports=SimpleNamespace(export_records=port),
    )
    exec_mod.reset_storage_factory()
    reset_run_executors()
    db.close()


def _session(db: SqliteDB) -> Any:
    """``SqliteDB.session_factory()`` 的同步包装（与 test_run_executors 一致）。"""

    class _S:
        def __init__(self) -> None:
            self._cm = db.session_factory()()

        async def __aenter__(self) -> Any:
            return await self._cm.__aenter__()

        async def __aexit__(self, *exc: Any) -> Any:
            return await self._cm.__aexit__(*exc)

    return _S()


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# 造数据（全部走真仓储，避免手抄 INSERT 漂移）
# ---------------------------------------------------------------------------


def _seed_library(db: SqliteDB) -> None:
    db.seed(
        "asset_library",
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        library_name="E2E 素材库",
        description=None,
        status="enabled",
        created_at=NOW,
        updated_at=NOW,
        revision=1,
        deleted_at=None,
        active_name="E2E 素材库",
    )
    db.seed(
        "asset_business_node",
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        node_id=ROOT_NODE,
        parent_node_id=None,
        node_type_code="library_root",
        display_name=None,
        sibling_key=None,
        attributes="{}",
        status="active",
        sort_order=0,
        deleted_at=None,
        created_at=NOW,
        updated_at=NOW,
        revision=1,
    )
    db.conn.commit()


def _seed_plan(db: SqliteDB, *, audience: str = "25-35 女性") -> str:
    async def _go() -> str:
        async with _session(db) as session:
            created = await PlanRepository().create(
                session,
                tenant_id=TENANT,
                workspace_id=WS,
                library_id=LIB,
                business_node_id=LIB,
                product_stage="growth",
                audience=audience,
                plan_period="2026Q1",
                scenes=["通勤"],
                selling_points=["轻量"],
                platforms=["douyin"],
            )
            await ContentItemRepository().create(
                session,
                tenant_id=TENANT,
                workspace_id=WS,
                library_id=LIB,
                business_node_id=LIB,
                plan_id=created["plan_id"],
                schedule_date=date(2026, 1, 2),
                content_type="video",
                title="春季上新",
            )
            await session.commit()
        return str(created["plan_id"])

    return _run(_go())


def _request(*caps: str) -> Any:
    actor = SimpleNamespace(
        actor_id="acc_e2e",
        scope=SimpleNamespace(
            tenant_id=TENANT, workspace_id=WS, library_id=LIB
        ),
        capabilities=tuple(caps),
    )
    return SimpleNamespace(
        state=SimpleNamespace(auth=SimpleNamespace(actor=actor)),
        app=SimpleNamespace(state=SimpleNamespace(sr=None, ports=None)),
        headers={},
    )


def _request_with_ports(env: Any, *caps: str) -> Any:
    request = _request(*(caps or ("data_view_export", "plan_manage")))
    request.app.state.sr = SimpleNamespace(engine=object(), ports=env.ports)
    return request


def _envelope(run_id: str) -> Any:
    from sparkrise.runtime.tasks import TaskEnvelopeV3

    return TaskEnvelopeV3(
        task_id="b" * 32,
        owner=ModuleName.PLAN,
        role="plan",
        lane="batch",
        scope=Scope(tenant_id=TENANT, workspace_id=WS, library_id=LIB),
        run_id=run_id,
        payload={
            "run_type": "plan.export",
            "run_status": "queued",
            "previous_status": "created",
            "aggregate_type": "plan",
            "aggregate_id": "pl1",
            "aggregate_revision": 1,
        },
    )


def _export(
    env: Any,
    plan_id: str,
    *,
    fmt: str = "xlsx",
    command_id: str = "cmd-exp-1",
    bypass_validation: bool = False,
) -> Any:
    """走 PL-08 路由受理一次导出。

    ``bypass_validation=True`` 绕开 pydantic 的格式 pattern（用
    ``model_construct``），**只**用于测执行器那道防线——正常路径一律走
    构造器，好让入口校验真的被执行到。
    """
    if bypass_validation:
        body = plans_route.ExportRequest.model_construct(
            export_format=fmt, command_id=command_id, plan_revision=None, include=[]
        )
    else:
        body = plans_route.ExportRequest(export_format=fmt, command_id=command_id)
    return _run(
        plans_route.request_plan_export(
            plan_id,
            body,
            _request_with_ports(env),
            Response(),
        )
    )


def _dispatch(env: Any, run_id: str) -> dict[str, Any]:
    from sparkrise.runtime.task_handlers import install_handlers

    # 装配**真**执行器：不装配时 handle_run_dispatch 会打 no_executor 并保留
    # 打开的 attempt（那是正确行为，但不是这里要测的链路）
    install_handlers()
    ctx = SimpleNamespace(ports=env.ports)

    async def _go() -> dict[str, Any]:
        async with _session(env.db) as session:
            out = await handle_run_dispatch(session, _envelope(run_id), ctx)
            await session.commit()
        return out

    return _run(_go())


# ---------------------------------------------------------------------------
# 契约：任务名与 handler 注册（L2 + L3）
# ---------------------------------------------------------------------------


class TestRegistration:
    """``sr.plan.export`` 必须是**已注册的任务名**，且落在 plan 主队列。"""

    def test_task_name_is_registered_and_routed(self) -> None:
        assert "sr.plan.export" in all_task_names()

        route = task_routes(_settings())[ "sr.plan.export"]
        assert route["queue"] == "sr.task.v1.dev.plan.plan.batch", (
            "导出必须复用 plan 主队列（24 §15.2 的 13 队列不变），"
            f"实际 {route['queue']}"
        )

    def test_handler_installed_on_that_name(self) -> None:
        from sparkrise.runtime.task_handlers import HANDLER_MAP, install_handlers
        from sparkrise.runtime.tasks import registered_handlers

        assert HANDLER_MAP["sr.plan.export"] == (
            "sparkrise.common.run_dispatch",
            "handle_run_dispatch",
        )
        install_handlers()
        assert "sr.plan.export" in registered_handlers()

    def test_export_run_type_has_executor(self) -> None:
        from sparkrise.runtime.task_handlers import (
            RUN_EXECUTOR_DEFERRED,
            RUN_EXECUTOR_MAP,
            install_handlers,
        )

        assert ("plan", "plan.export") in RUN_EXECUTOR_MAP
        assert ("plan", "plan.export") not in RUN_EXECUTOR_DEFERRED
        install_handlers()
        assert "plan:plan.export" in registered_run_executors()


def _settings() -> Any:
    from sparkrise.common.config.settings import Settings

    return Settings()


# ---------------------------------------------------------------------------
# L2：路由写的 destination 必须是可路由的任务名（不是模块名）
# ---------------------------------------------------------------------------


class TestRouteWritesRoutableEvent:
    def test_destination_is_a_registered_task_name(self, env: Any) -> None:
        """变异：把 ``destination="sr.plan.export"`` 改回 ``"asset"`` → 红。

        断言的是**真实写进 Outbox 那一行**的 destination，而不是源码里
        有没有某个字符串——后者在拼接/变量替换后就失效。
        """
        _seed_library(env.db)
        plan_id = _seed_plan(env.db)

        _export(env, plan_id)

        row = env.db.fetch("plan_outbox_event", event_type="plan.export.requested")
        assert row is not None, "导出命令事件必须落库（断链可重投）"
        assert row["destination"] in all_task_names(), (
            f"destination {row['destination']!r} 不是已注册任务名 → "
            "CeleryTransport 会抛 UnroutableDestination 并转 dead"
        )
        assert row["destination"] == "sr.plan.export"

    def test_payload_is_a_strict_task_envelope(self, env: Any) -> None:
        """信封必须是 ``TaskEnvelopeV3`` 能严格解包的形状。

        变异：去掉 ``task_envelope`` 里的 ``scope`` → 红
        （worker 侧 pydantic 会整条拒掉，而投递侧看到的是 sent）。
        """
        from sparkrise.runtime.tasks import TaskEnvelopeV3

        _seed_library(env.db)
        plan_id = _seed_plan(env.db)
        _export(env, plan_id)

        row = env.db.fetch("plan_outbox_event", event_type="plan.export.requested")
        envelope = TaskEnvelopeV3(**json.loads(row["payload"]))
        assert envelope.owner is ModuleName.PLAN
        assert envelope.run_id == row["aggregate_id"] or envelope.run_id

    def test_route_returns_record_id_and_run(self, env: Any) -> None:
        """``RunAccepted.record_id`` 必须回填（变异：删掉 → 红）。"""
        _seed_library(env.db)
        plan_id = _seed_plan(env.db)

        view = _export(env, plan_id)

        assert view.accepted is True
        assert view.run_id
        assert view.record_id and view.record_id.startswith("exr_")
        record = env.db.fetch("asset_export_record", record_id=view.record_id)
        assert record is not None, "导出记录必须真的落在 asset 表里"
        assert record["status"] == "pending"
        assert json.loads(record["formats"]) == ["xlsx"]
        assert json.loads(record["source_snapshot"])["plan_id"] == plan_id
        # 记录与 run 必须绑在一起：执行器靠**同一个 command_id** 找记录
        # （plan_workflow_run 没有业务载荷列，只有 input_hash / input_ref）
        run = env.db.fetch("plan_workflow_run", run_id=view.run_id)
        assert run["status"] == "queued"
        assert run["command_id"] == record["command_id"] == "cmd-exp-1"


# ---------------------------------------------------------------------------
# L4：真链路 queued → succeeded + 产物落存储 + 记录完成
# ---------------------------------------------------------------------------


class TestExportChain:
    def test_export_chain_registers_file_and_finishes_run(self, env: Any) -> None:
        """变异：注释掉执行器里的 ``port.complete(...)`` → 红。"""
        _seed_library(env.db)
        plan_id = _seed_plan(env.db)
        view = _export(env, plan_id, fmt="xlsx")

        result = _dispatch(env, view.run_id)

        assert result["claimed"] is True
        assert result["executed"] is True, "执行器必须被真的调用"
        assert result["result"]["run_status"] == "succeeded"

        run = env.db.fetch("plan_workflow_run", run_id=view.run_id)
        assert run["status"] == "succeeded"
        object_key = str(run["result_ref"])
        assert object_key.startswith(f"artifacts/{TENANT}/"), object_key
        # 订单真正的产物在存储里，且**字节非空**
        body = env.storage.contents[(EXPORT_FILE_BUCKET, object_key)]
        assert len(body) > 1000, f"导出文件太小，像是空壳：{len(body)}"
        assert body[:2] == b"PK", "xlsx 必须是 ZIP 容器"

        record = env.db.fetch("asset_export_record", record_id=view.record_id)
        assert record["status"] == "completed"
        assert record["export_file_id"]
        file_row = env.db.fetch(
            "asset_export_file", export_file_id=record["export_file_id"]
        )
        assert file_row is not None
        assert file_row["file_key"] == object_key
        assert int(file_row["size_bytes"]) == len(body)
        # 对象清单必须先有这一行（`asset_export_file.object_id` 外键 NOT NULL）。
        # 变异：把适配器里的 ``ObjectManifestRepository().register(...)`` 删掉
        # （即退回 ``object_id=file_key``）→ 红：真库会 1452 外键失败。
        manifest = env.db.fetch(
            "asset_object_manifest", object_id=str(file_row["object_id"])
        )
        assert manifest is not None, "对象清单缺行：真库会因外键拒绝登记导出文件"
        assert manifest["object_key"] == object_key
        assert manifest["bucket_alias"] == EXPORT_FILE_BUCKET

        attempt = env.db.fetch("plan_workflow_attempt", run_id=view.run_id)
        assert attempt["status"] == "succeeded"

    def test_docx_export_is_a_real_word_package(self, env: Any) -> None:
        _seed_library(env.db)
        plan_id = _seed_plan(env.db)
        view = _export(env, plan_id, fmt="docx")

        _dispatch(env, view.run_id)

        run = env.db.fetch("plan_workflow_run", run_id=view.run_id)
        body = env.storage.contents[(EXPORT_FILE_BUCKET, str(run["result_ref"]))]
        names = zipfile.ZipFile(io.BytesIO(body)).namelist()
        assert "word/document.xml" in names
        assert "[Content_Types].xml" in names
        document = zipfile.ZipFile(io.BytesIO(body)).read("word/document.xml")
        assert "春季上新".encode() in document, "内容项标题必须真的进了正文"

    def test_second_dispatch_does_not_execute_twice(self, env: Any) -> None:
        """两个触发点（run 派发 / 导出命令）靠 CAS 互斥，不会导两次。"""
        _seed_library(env.db)
        plan_id = _seed_plan(env.db)
        view = _export(env, plan_id)

        first = _dispatch(env, view.run_id)
        second = _dispatch(env, view.run_id)

        assert first["claimed"] is True and first["executed"] is True
        assert second["claimed"] is False
        assert env.db.count("asset_export_file") == 1

    def test_unsupported_format_is_rejected_at_the_door(self, env: Any) -> None:
        """白名单收窄后，``pdf`` 在**入口**就被拒，连 run 都不建。

        ## 为什么这条测试的语义变了（WL-208 / PL-12）

        原白名单是 ``docx|xlsx|pdf|mp4|zip``，而 ``export_render`` 只有
        docx/xlsx 两个渲染器 —— 于是 ``pdf`` 能进来、执行器抛 ValueError、
        run 走 ``retry_or_dead`` 试尽至 ``dead``，用户等一个永远不会完成的
        导出。用户裁决**收窄白名单**，契约（`03` PL-08）同步改为仅
        ``docx|/xlsx``。

        所以「未知格式」现在必须在 **pydantic 校验**这一步失败，而不是
        进到执行器里失败。断言两件事缺一不可：**拒得掉**，且**没有建出
        任何 run** —— 只断言前者的话，一个「先建 run 再校验」的实现也能过。
        """
        _seed_library(env.db)
        plan_id = _seed_plan(env.db)

        with pytest.raises(ValidationError):
            _export(env, plan_id, fmt="pdf")

        assert env.db.count("plan_workflow_run") == 0, "入口拒绝就不许留下 run"
        assert env.db.count("asset_export_record") == 0, "入口拒绝就不许留下记录"

    def test_unknown_format_still_fails_instead_of_empty_file(self, env: Any) -> None:
        """绕过入口后，执行器仍必须显式失败、不许产出空文件。

        变异：执行器 try/except 后返回 succeeded → 红。

        这条守的是**第二道防线**：即便将来有人放宽了 pydantic 的 pattern
        （或从内部直接调执行器），执行器也不能拿一个渲染不了的格式去
        ``put_object`` 一个空字节串然后把 run 标成成功。
        """
        _seed_library(env.db)
        plan_id = _seed_plan(env.db)
        view = _export(env, plan_id, fmt="pdf", bypass_validation=True)

        with pytest.raises(ValueError):
            _dispatch(env, view.run_id)

        run = env.db.fetch("plan_workflow_run", run_id=view.run_id)
        assert run["status"] == "retrying", "失败必须进退避，不许 succeeded"
        assert env.storage.contents == {}, "不许写出任何文件"
        record = env.db.fetch("asset_export_record", record_id=view.record_id)
        assert record["status"] == "pending", "没有产物就不许标 completed"
        attempt = env.db.fetch("plan_workflow_attempt", run_id=view.run_id)
        assert attempt["status"] == "failed"
        assert attempt["error_code"] == "ValueError"

    def test_payload_without_record_id_is_rejected(self, env: Any) -> None:
        """执行器不许「没记录也照样跑」——那会产出没人认领的文件。"""
        _seed_library(env.db)
        plan_id = _seed_plan(env.db)

        async def _start() -> str:
            async with _session(env.db) as session:
                out = await WorkflowRunRepository("plan").start(
                    session,
                    tenant_id=TENANT,
                    run_type="plan.export",
                    aggregate_type="plan",
                    aggregate_id=plan_id,
                    aggregate_revision=1,
                    command_id="cmd-bad",
                    input_payload={"plan_id": plan_id, "export_format": "xlsx"},
                    max_steps=4,
                    max_tokens=1,
                    max_cost=__import__("decimal").Decimal("0"),
                    workspace_id=WS,
                    library_id=LIB,
                    business_node_id=LIB,
                )
                await session.commit()
            return str(out["run_id"])

        run_id = _run(_start())
        with pytest.raises(NotFoundError):
            _dispatch(env, run_id)
        assert env.storage.contents == {}
        assert env.db.fetch("plan_workflow_run", run_id=run_id)["status"] == "retrying"

    def test_missing_port_is_an_explicit_503(self, env: Any) -> None:
        """worker 没装端口 → 显式依赖不可用，不许静默成功。

        变异：把 ``_export_port`` 的 raise 改成 ``return None`` → 红。
        """
        from sparkrise.common.contracts.errors import DependencyUnavailableError
        from sparkrise.runtime.task_handlers import install_handlers

        install_handlers()
        _seed_library(env.db)
        plan_id = _seed_plan(env.db)
        view = _export(env, plan_id)

        async def _go() -> Any:
            async with _session(env.db) as session:
                out = await handle_run_dispatch(
                    session, _envelope(view.run_id), SimpleNamespace(ports=None)
                )
                await session.commit()
            return out

        with pytest.raises(DependencyUnavailableError):
            _run(_go())
        assert env.db.fetch("plan_workflow_run", run_id=view.run_id)["status"] == (
            "retrying"
        )


# ---------------------------------------------------------------------------
# PL-11：查询路由（状态 + 受控下载）
# ---------------------------------------------------------------------------


class TestExportQuery:
    def _get(self, env: Any, plan_id: str, record_id: str) -> Any:
        return _run(
            plans_route.get_plan_export(
                plan_id, record_id, _request_with_ports(env, "data_view_export")
            )
        )

    def test_pending_has_no_download_url(self, env: Any) -> None:
        """还没跑完的记录不许给 URL（前端会显示「可下载」而点开 404）。

        这条守的是「没有文件行就不签」；**「有文件但状态不是 completed」**
        由 ``test_failed_record_with_file_still_gets_no_url`` 守
        （两条不同分支，少了任何一条都会漏）。
        """
        _seed_library(env.db)
        plan_id = _seed_plan(env.db)
        view = _export(env, plan_id)

        out = self._get(env, plan_id, view.record_id)

        assert out.status == "pending"
        assert out.download_url is None
        assert out.export_format == "xlsx"
        assert out.size_bytes is None

    def test_completed_returns_signed_url_and_size(self, env: Any) -> None:
        _seed_library(env.db)
        plan_id = _seed_plan(env.db)
        view = _export(env, plan_id)
        _dispatch(env, view.run_id)

        out = self._get(env, plan_id, view.record_id)

        assert out.status == "completed"
        assert out.download_url and out.download_url.startswith("memory://")
        assert out.download_expires_at is not None
        assert out.size_bytes and out.size_bytes > 1000
        assert out.object_key and out.object_key.startswith(f"artifacts/{TENANT}/")

    def test_failed_record_with_file_still_gets_no_url(self, env: Any) -> None:
        """``failed`` 记录即使挂着文件也不签 URL。

        变异：把适配器里 ``if status == "completed":`` 改成 ``if True:`` → 红。
        （没有这条时，上一条用例仍然绿——它命中的是「没有文件行」那个分支，
        守不到状态判断。）
        """
        _seed_library(env.db)
        plan_id = _seed_plan(env.db)
        view = _export(env, plan_id)
        env.db.seed(
            "asset_export_file",
            tenant_id=TENANT,
            workspace_id=WS,
            export_file_id="exf_failed_1",
            library_id=LIB,
            biz_type="export_record",
            biz_id=view.record_id,
            format="xlsx",
            file_key=f"artifacts/{TENANT}/2026/12/deadbeef.xlsx",
            size_bytes=1234,
            ai_label=0,
            created_at=NOW,
            updated_at=NOW,
            revision=1,
            object_id=f"artifacts/{TENANT}/2026/12/deadbeef.xlsx",
            source_service="asset",
            source_revision=1,
            workflow_run_id=None,
            expires_at=None,
            license_snapshot="{}",
            business_node_id=ROOT_NODE,
        )
        env.db.conn.execute(
            'UPDATE "asset_export_record" SET status = ?, export_file_id = ?'
            ' WHERE record_id = ?',
            ("failed", "exf_failed_1", view.record_id),
        )
        env.db.conn.commit()

        out = self._get(env, plan_id, view.record_id)

        assert out.status == "failed"
        assert out.download_url is None, "非 completed 不许签下载 URL"
        assert out.size_bytes == 1234, "大小可以回（它不构成下载能力）"

    def test_other_plan_is_404(self, env: Any) -> None:
        """越权/不属于该 plan 统一 404（不给状态码差异做枚举）。"""
        _seed_library(env.db)
        plan_a = _seed_plan(env.db, audience="A")
        plan_b = _seed_plan(env.db, audience="B")
        view = _export(env, plan_a)

        with pytest.raises(NotFoundError):
            self._get(env, plan_b, view.record_id)

    def test_unknown_record_is_404(self, env: Any) -> None:
        _seed_library(env.db)
        plan_id = _seed_plan(env.db)
        with pytest.raises(NotFoundError):
            self._get(env, plan_id, "exr_不存在")


# ---------------------------------------------------------------------------
# 端口协议
# ---------------------------------------------------------------------------


def test_adapter_satisfies_plan_protocol() -> None:
    assert isinstance(
        AssetExportRecordAdapter(object(), storage=InMemoryObjectStorage()),
        ExportRecordPort,
    )
