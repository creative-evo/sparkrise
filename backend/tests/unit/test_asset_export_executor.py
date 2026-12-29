"""AS-28 落地执行器链路（W4）：``asset.export`` 真产出素材包。

镜像 ``test_plan_export_chain.py``：真执行器、真 ``complete_export``、真仓储 SQL
（表结构从 ``db/ddl-DB-0*.sql`` 转 sqlite）。替身只有三处外部能力：

- ``session_scope`` → 共享 sqlite 连接
- 导出目标存储 → ``InMemoryObjectStorage``（真存字节，可读回验 ZIP）
- 成品读取 → monkeypatch ``ArtifactRepository.get`` + ``_read_artifact_object``
  （成品字节读取本身由 distribution ``media_loader`` / asset 上传链路守，
   这里只验执行器的「找记录 → 分流 → 渲染 → 落存储 → 登记完成」）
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
from sparkrise.common.contracts.errors import NotFoundError, ValidationError
from sparkrise.common.run_dispatch import handle_run_dispatch, reset_run_executors
from sparkrise.common.storage import EXPORT_FILE_BUCKET, InMemoryObjectStorage
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.asset.application import run_executor as exec_mod
from sparkrise.modules.asset.infrastructure.persistence.artifact_repository import (
    ArtifactRepository,
)

from tests.unit._sqlite_session import SqliteDB, SqliteSession

TENANT = "tnt_as28"
WS = "ws_as28"
LIB = "lib_as28"
NOW = datetime(2026, 12, 13, 3, 0, 0, tzinfo=timezone.utc)

VIDEO = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 128
COVER = b"\xff\xd8\xff\xe0" + b"\x00" * 64

TABLES = (
    "asset_export_record",
    "asset_export_file",
    "asset_object_manifest",
    "asset_workflow_run",
    "asset_workflow_attempt",
    "asset_workflow_event",
    "asset_outbox_event",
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


@pytest.fixture()
def env(monkeypatch: pytest.MonkeyPatch) -> Any:
    db = _db()
    storage = InMemoryObjectStorage()
    exec_mod.set_storage_factory(lambda: storage)
    reset_run_executors()
    yield _Env(db=db, storage=storage)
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


def _seed_record(
    db: SqliteDB,
    *,
    command_id: str,
    fmt: str = "zip",
    source_service: str = "distribution",
    artifact_id: str = "art_as28",
) -> None:
    db.seed(
        "asset_export_record",
        tenant_id=TENANT,
        workspace_id=WS,
        record_id=f"exr_{command_id}",
        library_id=LIB,
        content_id=None,
        artifact_id=artifact_id,
        formats=f'["{fmt}"]',
        ai_label=0,
        operator="acc_as28",
        created_at=NOW,
        updated_at=NOW,
        revision=1,
        command_id=command_id,
        export_file_id=None,
        source_snapshot=f'{{"source_service": "{source_service}", "source_revision": 1}}',
        authorization_snapshot="{}",
        status="pending",
        business_node_id=LIB,
    )
    db.conn.commit()


def _media_stub(monkeypatch: pytest.MonkeyPatch, *, fail: bool = False) -> None:
    async def _fake_get(
        self: Any, session: Any, *, tenant_id: str, artifact_id: str
    ) -> dict | None:
        if fail:
            return None
        return {
            "artifact_id": artifact_id,
            "status": "ready",
            "archived": False,
            "deleted_at": None,
            "revision": 3,
            "file_key": f"artifacts/{tenant_id}/video.mp4",
            "object_id": f"obj_video_{artifact_id}",
            "cover_key": f"artifacts/{tenant_id}/cover.jpg",
            "cover_object_id": f"obj_cover_{artifact_id}",
        }

    async def _fake_read(
        session: Any,
        settings: Any,
        *,
        tenant_id: str,
        object_id: Any,
        object_key: Any,
        label: str,
    ) -> dict[str, Any]:
        if label == "封面":
            return {"filename": "cover.jpg", "content": COVER}
        return {"filename": "video.mp4", "content": VIDEO}

    monkeypatch.setattr(ArtifactRepository, "get", _fake_get)
    monkeypatch.setattr(exec_mod, "_read_artifact_object", _fake_read)


def _start_run(env: Any, command_id: str) -> str:
    async def _go() -> str:
        async with _session(env.db) as session:
            out = await WorkflowRunRepository("asset").start(
                session,
                tenant_id=TENANT,
                run_type="asset.export",
                aggregate_type="asset_export_record",
                aggregate_id=f"exr_{command_id}",
                aggregate_revision=1,
                command_id=command_id,
                input_payload={
                    "record_id": f"exr_{command_id}",
                    "source_service": "distribution",
                },
                max_steps=5,
                max_tokens=1,
                max_cost=Decimal("0"),
                workspace_id=WS,
                library_id=LIB,
                business_node_id=LIB,
            )
            await session.commit()
        return str(out["run_id"])

    return _run(_go())


def _envelope(run_id: str) -> Any:
    from sparkrise.runtime.tasks import TaskEnvelopeV3

    return TaskEnvelopeV3(
        task_id="d" * 32,
        owner=ModuleName.ASSET,
        role="asset",
        lane="batch",
        scope=Scope(tenant_id=TENANT, workspace_id=WS, library_id=LIB),
        run_id=run_id,
        payload={
            "run_type": "asset.export",
            "run_status": "queued",
            "previous_status": "created",
            "aggregate_type": "asset_export_record",
            "aggregate_id": "exr_cmd",
            "aggregate_revision": 1,
        },
    )


def _dispatch(env: Any, run_id: str) -> dict[str, Any]:
    from sparkrise.runtime.task_handlers import install_handlers

    install_handlers()

    async def _go() -> dict[str, Any]:
        async with _session(env.db) as session:
            out = await handle_run_dispatch(session, _envelope(run_id), None)
            await session.commit()
        return out

    return _run(_go())


# ---------------------------------------------------------------------------
# 执行器
# ---------------------------------------------------------------------------


class TestAssetExportExecutor:
    def test_run_type_has_executor(self) -> None:
        from sparkrise.runtime.task_handlers import RUN_EXECUTOR_MAP, install_handlers

        assert ("asset", "asset.export") in RUN_EXECUTOR_MAP
        install_handlers()
        from sparkrise.common.run_dispatch import registered_run_executors

        assert "asset:asset.export" in registered_run_executors()

    def test_zip_chain_produces_file_and_completes_record(
        self, env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _media_stub(monkeypatch)
        _seed_record(env.db, command_id="cmd-as28-zip")
        run_id = _start_run(env, "cmd-as28-zip")

        result = _dispatch(env, run_id)

        assert result["claimed"] is True
        assert result["executed"] is True
        assert result["result"]["run_status"] == "succeeded"

        run = env.db.fetch("asset_workflow_run", run_id=run_id)
        assert run["status"] == "succeeded"
        object_key = str(run["result_ref"])
        assert object_key.startswith(f"artifacts/{TENANT}/"), object_key

        body = env.storage.contents[(EXPORT_FILE_BUCKET, object_key)]
        names = zipfile.ZipFile(io.BytesIO(body)).namelist()
        assert "video.mp4" in names
        assert "cover.jpg" in names
        # AS-28 不传 caption → zip 不含 caption.txt
        assert "caption.txt" not in names

        record = env.db.fetch("asset_export_record", command_id="cmd-as28-zip")
        assert record["status"] == "completed"
        assert record["export_file_id"]

    def test_mp4_chain_returns_raw_video_bytes(
        self, env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _media_stub(monkeypatch)
        _seed_record(env.db, command_id="cmd-as28-mp4", fmt="mp4")
        run_id = _start_run(env, "cmd-as28-mp4")

        _dispatch(env, run_id)

        run = env.db.fetch("asset_workflow_run", run_id=run_id)
        body = env.storage.contents[(EXPORT_FILE_BUCKET, str(run["result_ref"]))]
        assert body == VIDEO

    def test_non_distribution_source_fails(
        self, env: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _media_stub(monkeypatch)
        _seed_record(env.db, command_id="cmd-as28-other", source_service="products")
        run_id = _start_run(env, "cmd-as28-other")

        with pytest.raises(ValidationError):
            _dispatch(env, run_id)

        assert env.storage.contents == {}
        record = env.db.fetch("asset_export_record", command_id="cmd-as28-other")
        assert record["status"] == "pending", "没有渲染器就不许标 completed"

    def test_missing_record_fails(self, env: Any) -> None:
        run_id = _start_run(env, "cmd-as28-missing")

        with pytest.raises(NotFoundError):
            _dispatch(env, run_id)
        assert env.storage.contents == {}

    def test_missing_artifact_fails(self, env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        _media_stub(monkeypatch, fail=True)
        _seed_record(env.db, command_id="cmd-as28-no-art")
        run_id = _start_run(env, "cmd-as28-no-art")

        with pytest.raises(NotFoundError):
            _dispatch(env, run_id)
        assert env.storage.contents == {}
        assert env.db.fetch("asset_export_record", command_id="cmd-as28-no-art")[
            "status"
        ] == "pending"
