"""66 F01/F02/F06/F07. SQLite repositories and isolated provider doubles."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sparkrise.common.config.settings import Settings
from sparkrise.common.storage.oss import OSSObjectStorage
from sparkrise.modules.asset.application import tasks
from sparkrise.modules.asset.infrastructure.persistence.processing_repository import ChunkRepository
from sparkrise.modules.production.application import run_executor as prod
from sparkrise.modules.production.infrastructure.persistence.repositories import EditVersionRepository
from tests.integration import test_lf_chain_acceptance as lf
from tests.unit import test_asset_migration_m3 as migration
from tests.unit.test_runtime_task_handlers import SqliteDB, TID, _seed_parse_task


async def test_missing_version_never_reads_sibling_text():
    db = SqliteDB(("asset_chunk",))
    async with db.session_factory()() as session:
        repo = ChunkRepository()
        for vid in ("v1", "v2"):
            await repo.bulk_create(
                session, tenant_id=TID, workspace_id="w", library_id="lib",
                business_node_id=vid, index_version_id="idx", embedding_model_version_id="em",
                source_type="asset", asset_uid="a" + vid, asset_version_id=vid,
                chunks=[{"point_id": vid, "text": "private" + vid}],
            )
        for vid, expected in (("v1", ["v1"]), (None, [])):
            rows = await repo.list_by_version(
                session, tenant_id=TID, index_version_id="idx", asset_version_id=vid, limit=2
            )
            assert [row["asset_version_id"] for row in rows] == expected


@pytest.mark.parametrize("corrupt", [False, True])
def test_migration_verifies_target_and_keeps_logical_bucket(corrupt):
    db = SqliteDB(migration.TABLES)
    migration._seed(db, object_id="o", key="k", sha=migration.GOOD_SHA)
    target = migration._FakeTarget()
    if corrupt:
        target.objs["asset", "k"] = b"X" * len(migration.GOOD)
    result, _, _ = migration._run(db, data={"k": migration.GOOD}, target=target)
    assert result["migrated"] == int(not corrupt)
    assert result["conflict"] == int(corrupt)
    row = db.fetch("asset_object_manifest", tenant_id=migration.TENANT, object_id="o")
    assert OSSObjectStorage(Settings())._bucket_name(row["bucket_alias"])
    assert bool(row["active_location_id"]) == (not corrupt)


async def test_accepted_is_not_complete_and_redelivery_only_polls(monkeypatch):
    db = SqliteDB(("asset_parse_task", "asset_chunk"))
    _seed_parse_task(db)
    submit = AsyncMock(return_value={"brandvault": "accepted", "brandvault_task_id": "external"})
    poll = AsyncMock(return_value={"brandvault_status": "running", "brandvault_task_id": "external"})
    monkeypatch.setattr(tasks, "_sync_to_brandvault", submit)
    monkeypatch.setattr(tasks, "_query_brandvault_task", poll)
    env = SimpleNamespace(scope=SimpleNamespace(tenant_id=TID), payload={"parse_id": "par_1"})
    for _ in range(2):
        async with db.session_factory()() as session:
            result = await tasks.handle_parse(session, env)
            await session.commit()
            assert result["status"] == "parsing"
    submit.assert_awaited_once()
    poll.assert_awaited_once()
    assert poll.await_args.kwargs["task_id"] == "external"


async def test_adoption_write_failure_cannot_complete_run(monkeypatch):
    db = lf._db()
    finish = AsyncMock()
    monkeypatch.setattr(prod.WorkflowRunRepository, "finish", finish)
    adopt = AsyncMock(side_effect=RuntimeError("synthetic failure"))
    monkeypatch.setattr(EditVersionRepository, "mark_ready", adopt)
    with pytest.raises(RuntimeError, match="synthetic failure"):
        await lf._run_local_adoption(db, monkeypatch)
    adopt.assert_awaited_once()
    finish.assert_not_awaited()


async def test_completion_replays_one_run_no_implicit_parse(monkeypatch):
    from tests.unit import test_as16_ingest as fixture
    from sparkrise.modules.asset.api.routes import uploads
    from sparkrise.modules.asset.application import upload_verify
    from sparkrise.common.workflow import WorkflowRunRepository

    db = SqliteDB((*fixture.TABLES, "asset_object_location", "asset_object_transfer"))
    fixture._seed(db, manifest_status="pending")
    db.conn.execute("UPDATE asset_object_manifest SET bucket_alias='asset'")
    db.conn.commit()
    monkeypatch.setattr(uploads, "session_scope", lambda _: db.session_factory()())
    request = fixture._request(idempotency_key="verify-command")
    settings = Settings()
    async with db.session_factory()() as session:
        row = db.fetch("asset_object_manifest", object_id="obj_1")
        await upload_verify.ObjectManifestRepository().stage_location(
            session, tenant_id=fixture.TENANT, object_id="obj_1", driver="minio",
            region=settings.object_region, bucket=settings.object_bucket_asset,
            key=row["object_key"], digest=row["sha256"], size=row["size_bytes"],
        )
        await session.commit()
    body = uploads.UploadCompletionRequest(object_etag="original")
    one = await uploads.complete_upload("obj_1", body, request)
    two = await uploads.complete_upload("obj_1", body, request)
    assert one.run_id == two.run_id
    assert db.count("asset_parse_task") == 0
    assert db.count("asset_outbox_event") == 1
    row = db.fetch("asset_object_manifest", object_id="obj_1")
    assert row["status"] == "pending"
    storage = SimpleNamespace(head_object=AsyncMock(return_value={
        "size": 2048, "etag": "original", "content_type": "text/markdown",
    }))
    monkeypatch.setattr(upload_verify, "build_object_storage", lambda _: storage)
    # 默认 object_driver 已切 oss（d8b0b3a）：location.driver="minio" → mode "s3" ≠ oss，
    # select_storage 会另建 S3 实现（真实空实现），这里一并钉到同一替身。
    from sparkrise.modules.asset.application import object_location

    monkeypatch.setattr(object_location, "build_object_storage", lambda _: storage)
    monkeypatch.setattr(upload_verify, "_read_object_sha256", AsyncMock(return_value=(fixture.SHA_HEX, 2048)))
    finish = AsyncMock()
    monkeypatch.setattr(WorkflowRunRepository, "finish", finish)
    async with db.session_factory()() as session:
        run = await WorkflowRunRepository("asset").get(session, tenant_id=fixture.TENANT, run_id=one.run_id)
        assert run["aggregate_id"] == run["run_id"]
        env = SimpleNamespace(scope=SimpleNamespace(tenant_id=fixture.TENANT))
        await upload_verify.execute_upload_verify(session, run, env, lease={"lease_epoch": 1})
        await session.commit()
    assert db.fetch("asset_object_manifest", object_id="obj_1")["status"] == "active"
    assert finish.await_args.kwargs["status"] == "succeeded"
    location = db.fetch("asset_object_location", object_id="obj_1")
    assert db.fetch("asset_object_transfer", object_id="obj_1")["status"] == "verified"
    assert location["status"] == "verified"
    assert location["location_id"] == db.fetch("asset_object_manifest", object_id="obj_1")["active_location_id"]


async def test_lost_ingest_response_cannot_resubmit(monkeypatch):
    db = SqliteDB(("asset_parse_task", "asset_chunk"))
    _seed_parse_task(db)

    async def lose_response(*args, before_submit, **kwargs):
        await before_submit()
        raise TimeoutError

    submit = AsyncMock(side_effect=lose_response)
    monkeypatch.setattr(tasks, "_sync_to_brandvault", submit)
    env = SimpleNamespace(scope=SimpleNamespace(tenant_id=TID), payload={"parse_id": "par_1"})
    with pytest.raises(TimeoutError):
        async with db.session_factory()() as session:
            await tasks.handle_parse(session, env)
    async with db.session_factory()() as session:
        assert (await tasks.handle_parse(session, env))["status"] == "parsing"
    submit.assert_awaited_once()
    db.close()


async def test_changed_timeline_rejected_before_render(monkeypatch):
    db = lf._db()
    try:
        with pytest.raises(ValueError, match="确认任务与当前编辑版本不一致"):
            await lf._run_local_adoption(db, monkeypatch, stale=True)
        assert db.fetch("production_generate_task", task_id="tsk_l10")["status"] == "generating"
    finally:
        db.close()


async def test_resign_keeps_one_location_and_does_not_cache_signed_url(monkeypatch):
    from sparkrise.common.contracts.errors import IdempotencyKeyReusedError
    from sparkrise.common.storage import InMemoryObjectStorage
    from sparkrise.modules.asset.api.routes import uploads
    from tests.unit import test_as16_ingest as fixture

    db = SqliteDB((*fixture.TABLES, "asset_object_location"))
    request = fixture._request(idempotency_key="upload-command")
    request.app.state.sr.settings = Settings()
    storage = InMemoryObjectStorage()
    monkeypatch.setattr(uploads, "session_scope", lambda _: db.session_factory()())
    monkeypatch.setattr(uploads, "storage_of", lambda _: storage)
    body = uploads.UploadIntentRequest(purpose="asset", mime="image/png", size_bytes=16, sha256="a"*64)
    one = await uploads.create_upload_intent(body, request, None)
    two = await uploads.create_upload_intent(body, request, None)
    assert one.intent_id == two.intent_id and one.object_key == two.object_key
    assert db.count("asset_object_manifest") == db.count("asset_object_location") == 1
    assert one.upload_url not in str(db.fetch("asset_idempotency_record"))
    with pytest.raises(IdempotencyKeyReusedError):
        await uploads.create_upload_intent(body.model_copy(update={"size_bytes": 17}), request, None)
    db.close()
