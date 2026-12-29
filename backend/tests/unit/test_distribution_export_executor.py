"""DS-06 落地执行器链路（W4）：``distribution.export`` 真产出素材包。

镜像 ``test_plan_export_chain.py``：真路由/真执行器/真仓储 SQL（表结构从
``db/ddl-DB-0*.sql`` 转 sqlite）、真 ``AssetExportRecordAdapter``。替身只有
两处外部能力：

- ``session_scope`` → 共享 sqlite 连接（本机无 MySQL）
- 对象存储 → ``InMemoryObjectStorage``（真存字节，测试能读回验 ZIP）
- 媒体读取 → 假 ``build_media_loader``（成品读取本身由 ``test_media_loader`` 守）

不测 DS-06 路由的 publish_task 落库（那需要 ``distribution_platform_account``
外键链，且路由的正确性由 ``test_distribution_routes`` 的静态断言守）；这里
直接建导出记录 + 起 ``distribution.export`` run，验执行器读媒体 → 渲染 →
落对象存储 → asset 登记完成。
"""

from __future__ import annotations

import asyncio
import io
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.common.contracts.envelopes import ModuleName, Scope
from sparkrise.common.contracts.errors import NotFoundError
from sparkrise.common.run_dispatch import (
    handle_run_dispatch,
    reset_run_executors,
)
from sparkrise.common.storage import EXPORT_FILE_BUCKET, InMemoryObjectStorage
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.asset.infrastructure.adapters import export_records as port_mod
from sparkrise.modules.asset.infrastructure.adapters.export_records import (
    AssetExportRecordAdapter,
)
from sparkrise.modules.distribution.application import run_executor as exec_mod

from tests.unit._sqlite_session import SqliteDB, SqliteSession

TENANT = "tnt_w4"
WS = "ws_w4"
LIB = "lib_w4"
ROOT_NODE = "nod_root_w4"
NOW = datetime(2026, 12, 13, 3, 0, 0, tzinfo=timezone.utc)

VIDEO = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 128
COVER = b"\xff\xd8\xff\xe0" + b"\x00" * 64
CAPTION = {"title": "双十一预热", "description": "冷萃咖啡", "tags": ["通勤"]}

TABLES = (
    # distribution 域（run 状态机）
    "distribution_workflow_run",
    "distribution_workflow_attempt",
    "distribution_workflow_event",
    "distribution_outbox_event",
    # asset 域（导出记录/文件 + 节点解析）
    "asset_library",
    "asset_business_node",
    "asset_export_record",
    "asset_export_file",
    "asset_object_manifest",
)


def _db() -> SqliteDB:
    db = SqliteDB(TABLES)
    db.conn.commit()
    return db


def _factory(db: SqliteDB):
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
    monkeypatch.setattr(port_mod, "session_scope", scope, raising=True)

    storage = InMemoryObjectStorage()
    exec_mod.set_storage_factory(lambda: storage)
    port = AssetExportRecordAdapter(object(), storage=storage)

    reset_run_executors()
    yield _Env(db=db, storage=storage, ports=SimpleNamespace(export_records=port))
    exec_mod.reset_storage_factory()
    reset_run_executors()
    db.close()


def _session(db: SqliteDB) -> Any:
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
# 造数据
# ---------------------------------------------------------------------------


def _seed_library(db: SqliteDB) -> None:
    db.seed(
        "asset_library",
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        library_name="W4 素材库",
        description=None,
        status="enabled",
        created_at=NOW,
        updated_at=NOW,
        revision=1,
        deleted_at=None,
        active_name="W4 素材库",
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


def _media_loader_stub(monkeypatch: pytest.MonkeyPatch, *, fail: bool = False) -> None:
    async def _loader(**kwargs: Any) -> dict[str, Any]:
        if fail:
            raise RuntimeError("成品读取失败")
        return {
            "video": {"filename": "v.mp4", "content": VIDEO},
            "cover": {"filename": "cover.jpg", "content": COVER},
        }

    monkeypatch.setattr(exec_mod, "build_media_loader", lambda settings: _loader)


def _create_record_and_run(env: Any, *, command_id: str, fmt: str = "zip") -> str:
    """建导出记录 + 起 ``distribution.export`` run，返回 run_id。"""

    async def _go() -> str:
        port = env.ports.export_records
        record_id = await port.create_record(
            tenant_id=TENANT,
            workspace_id=WS,
            library_id=LIB,
            command_id=command_id,
            operator="acc_w4",
            formats=[fmt],
            source_snapshot={
                "source_service": "distribution",
                "publish_id": "pb_w4",
                "artifact_id": "art_w4",
                "artifact_revision": 3,
                "export_format": fmt,
                "caption": CAPTION,
            },
            authorization_snapshot={"account_id": "acc_w4"},
            business_node_id=ROOT_NODE,
        )
        async with _session(env.db) as session:
            out = await WorkflowRunRepository("distribution").start(
                session,
                tenant_id=TENANT,
                run_type="distribution.export",
                aggregate_type="distribution_publish_task",
                aggregate_id="pb_w4",
                aggregate_revision=1,
                command_id=command_id,
                input_payload={
                    "publish_id": "pb_w4",
                    "record_id": record_id,
                    "export_format": fmt,
                },
                max_steps=5,
                max_tokens=1,
                max_cost=Decimal("0"),
                workspace_id=WS,
                library_id=LIB,
                business_node_id=ROOT_NODE,
            )
            await session.commit()
        return str(out["run_id"])

    return _run(_go())


def _envelope(run_id: str) -> Any:
    from sparkrise.runtime.tasks import TaskEnvelopeV3

    return TaskEnvelopeV3(
        task_id="c" * 32,
        owner=ModuleName.DISTRIBUTION,
        role="distribution",
        lane="batch",
        scope=Scope(tenant_id=TENANT, workspace_id=WS, library_id=LIB),
        run_id=run_id,
        payload={
            "run_type": "distribution.export",
            "run_status": "queued",
            "previous_status": "created",
            "aggregate_type": "distribution_publish_task",
            "aggregate_id": "pb_w4",
            "aggregate_revision": 1,
        },
    )


def _dispatch(env: Any, run_id: str) -> dict[str, Any]:
    from sparkrise.runtime.task_handlers import install_handlers

    install_handlers()
    ctx = SimpleNamespace(ports=env.ports)

    async def _go() -> dict[str, Any]:
        async with _session(env.db) as session:
            out = await handle_run_dispatch(session, _envelope(run_id), ctx)
            await session.commit()
        return out

    return _run(_go())


# ---------------------------------------------------------------------------
# 执行器：真产出素材包
# ---------------------------------------------------------------------------


class TestExportExecutor:
    def test_run_type_has_executor(self) -> None:
        from sparkrise.runtime.task_handlers import RUN_EXECUTOR_MAP, install_handlers

        assert ("distribution", "distribution.export") in RUN_EXECUTOR_MAP
        install_handlers()
        from sparkrise.common.run_dispatch import registered_run_executors

        assert "distribution:distribution.export" in registered_run_executors()

    def test_zip_chain_produces_file_and_completes_record(
        self, env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _media_loader_stub(monkeypatch)
        _seed_library(env.db)
        run_id = _create_record_and_run(env, command_id="cmd-w4-zip")

        result = _dispatch(env, run_id)

        assert result["claimed"] is True
        assert result["executed"] is True
        assert result["result"]["run_status"] == "succeeded"

        run = env.db.fetch("distribution_workflow_run", run_id=run_id)
        assert run["status"] == "succeeded"
        object_key = str(run["result_ref"])
        assert object_key.startswith(f"artifacts/{TENANT}/"), object_key

        body = env.storage.contents[(EXPORT_FILE_BUCKET, object_key)]
        assert len(body) > 0
        names = zipfile.ZipFile(io.BytesIO(body)).namelist()
        assert "video.mp4" in names
        assert "cover.jpg" in names
        assert "caption.txt" in names

        record = env.db.fetch("asset_export_record", command_id="cmd-w4-zip")
        assert record["status"] == "completed"
        assert record["export_file_id"]

    def test_mp4_chain_returns_raw_video_bytes(
        self, env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _media_loader_stub(monkeypatch)
        _seed_library(env.db)
        run_id = _create_record_and_run(env, command_id="cmd-w4-mp4", fmt="mp4")

        _dispatch(env, run_id)

        run = env.db.fetch("distribution_workflow_run", run_id=run_id)
        body = env.storage.contents[(EXPORT_FILE_BUCKET, str(run["result_ref"]))]
        assert body == VIDEO

    def test_missing_record_fails_without_file(
        self, env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _media_loader_stub(monkeypatch)
        _seed_library(env.db)
        run_id = _create_record_and_run(env, command_id="cmd-w4-good")

        # 换一个不存在的 command_id 起 run → 执行器找不到记录
        async def _start() -> str:
            async with _session(env.db) as session:
                out = await WorkflowRunRepository("distribution").start(
                    session,
                    tenant_id=TENANT,
                    run_type="distribution.export",
                    aggregate_type="distribution_publish_task",
                    aggregate_id="pb_w4",
                    aggregate_revision=1,
                    command_id="cmd-w4-missing",
                    input_payload={"publish_id": "pb_w4", "record_id": "nope", "export_format": "zip"},
                    max_steps=5,
                    max_tokens=1,
                    max_cost=Decimal("0"),
                    workspace_id=WS,
                    library_id=LIB,
                    business_node_id=ROOT_NODE,
                )
                await session.commit()
            return str(out["run_id"])

        orphan = _run(_start())
        with pytest.raises(NotFoundError):
            _dispatch(env, orphan)
        assert env.storage.contents == {}
        assert env.db.fetch("distribution_workflow_run", run_id=orphan)["status"] == "retrying"

    def test_media_loader_failure_fails_without_file(
        self, env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _media_loader_stub(monkeypatch, fail=True)
        _seed_library(env.db)
        run_id = _create_record_and_run(env, command_id="cmd-w4-fail")

        with pytest.raises(RuntimeError):
            _dispatch(env, run_id)

        assert env.storage.contents == {}, "媒体读不到就不许写出任何文件"
        record = env.db.fetch("asset_export_record", command_id="cmd-w4-fail")
        assert record["status"] == "pending", "没有产物就不许标 completed"

    def test_pdf_format_fails_instead_of_empty_file(
        self, env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """pdf（图文，后置）没有渲染器 → 显式失败，不产空文件。"""
        _media_loader_stub(monkeypatch)
        _seed_library(env.db)
        run_id = _create_record_and_run(env, command_id="cmd-w4-pdf", fmt="pdf")

        with pytest.raises(ValueError):
            _dispatch(env, run_id)

        assert env.storage.contents == {}
        assert env.db.fetch("asset_export_record", command_id="cmd-w4-pdf")["status"] == "pending"
