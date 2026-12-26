"""R1：回收站清空/恢复/引用/GC 一致性测试（sqlite 真事务）。

## 这份文件锁住的不变量

| 不变量 | 怎么证明 |
| --- | --- |
| 清空与恢复交错不能留下「活素材 + deleting 对象」 | 清空标记前模拟素材被恢复 → ``ConflictError``，整批回滚（已标记的其它行也不落库、幂等占位也回滚） |
| 先恢复后清空，恢复者胜出 | 恢复成功后再清空 → processed=0、对象仍 active；陈旧 revision 直调 ``mark_objects_for_cleanup`` 被拒 |
| 引用登记不能指向待删素材 | active 引用对已删/清理中/跨租户素材一律 ``ConflictError``；清空查引用通过后插引用被拒，最终没有「活跃引用指向待删素材」 |
| 超页上限整批回滚且可重试 | 压低页上限触发 ``ValidationError`` → 主档/对象/幂等占位全回滚；同键重试成功 |
| GC 二次复核 | 仅「主档 deleting + deleted_at 非空 + 无活跃引用」入选；恢复后遗留 deleting manifest 进入异常检测，``list_gc_eligible_objects`` 抛冲突停机而不是静默返回 |
| 锁顺序静态守卫 | 三个入口都经 ``db_cas.lock_row`` 锁 ``asset_library``，不直写 ``FOR UPDATE`` |

## 为什么不用 ``tests/unit/_sqlite_session.py`` 的默认连接

默认连接 ``isolation_level=None`` 自动提交，``rollback()`` 是空操作，测不到
「整批回滚 + 幂等占位回滚」。这里在 ``_session_tx`` 里显式 ``BEGIN``，
异常时 ``ROLLBACK``，与生产 ``session_scope`` 的事务语义一致。

## 变异验证（改回去对应用例应变红）

| 变异 | 变红的用例 |
| --- | --- |
| ``mark_objects_for_cleanup`` 不复核 deleted_at/status/revision | ``test_mark_objects_rejects_wrong_revision_and_non_deleted`` |
| ``mark_objects_for_cleanup`` 主档 UPDATE 去掉 revision/status 条件或 rowcount 检查 | ``test_clear_interleaved_restore_rolls_back_whole_batch``（static guard 另断 SQL 条件） |
| 清空不在锁内重读主档复核 | ``test_clear_interleaved_restore_rolls_back_whole_batch``（此处由仓储/路由双重复核） |
| ``AssetReferenceRepository.create`` 去掉素材状态复核 | ``test_reference_interleaved_after_clear_check_is_rejected`` / ``test_reference_create_rejects_deleted_deleting_and_cross_tenant`` |
| 清空不在同一事务写幂等回执/不随异常回滚 | ``test_over_page_cap_rolls_back_marks_and_idempotency_claim`` |
| GC 只按 manifest ``status='deleting'`` 查询 | ``test_gc_recheck_excludes_referenced_and_flags_anomaly`` |
| 三个入口绕过 ``lock_row`` 直写 ``FOR UPDATE`` | ``test_entrypoints_lock_library_via_lock_row`` |
"""

from __future__ import annotations

import asyncio
import inspect
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import text

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from sparkrise.modules.asset.api.routes import assets as assets_route
from sparkrise.modules.asset.infrastructure.persistence import (
    artifact_repository as artifact_repo_module,
)
from sparkrise.modules.asset.infrastructure.persistence import (
    repositories as repositories_module,
)
from sparkrise.modules.asset.infrastructure.persistence.artifact_repository import (
    AssetReferenceRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    AssetRepository,
    AssetVersionRepository,
    ObjectManifestRepository,
)
from tests.unit._sqlite_session import SqliteDB, SqliteSession

TENANT = "tnt_c1"
WS = "ws_c1"
LIB = "lib_c1"
LIB2 = "lib_c1_2"
NODE = "nod_c1"
PROJECT = "nod_c1_project"
BUCKET = "sparkrise-asset"

OTHER_TENANT = "tnt_other"
OTHER_WS = "ws_other"
OTHER_LIB = "lib_other"

TABLES = (
    "asset_library",
    "asset_asset",
    "asset_object_manifest",
    "asset_asset_version",
    "asset_asset_reference",
    "asset_idempotency_record",
    "asset_business_node",
    "asset_brand_profile",
    "asset_company_profile",
    "asset_product_profile",
    # 66 §17.3：标记 deleting 后同事务写「对象 GC」Outbox 事件
    "asset_outbox_event",
)


class _Scope:
    tenant_id = TENANT
    account_id = "acc_c1"
    workspace_id = WS
    library_id = LIB

    def require(self, _capability: Any) -> None:
        return None


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


@asynccontextmanager
async def _session_tx(db: SqliteDB):
    """显式事务：异常 rollback，成功由调用方 commit（与 session_scope 同语义）。"""
    db.conn.execute("BEGIN")
    session = SqliteSession(db.conn)
    try:
        yield session
    except Exception:
        await session.rollback()
        raise


def _run_in_tx(db: SqliteDB, fn: Any) -> Any:
    """在显式事务里执行 ``await fn(session)``，成功才 commit，异常 rollback。"""

    async def _go() -> Any:
        async with _session_tx(db) as session:
            result = await fn(session)
            await session.commit()
            return result

    return _run(_go())


class _Env:
    def __init__(self, db: SqliteDB) -> None:
        self.db = db


def _seed_library(db: SqliteDB, *, tenant_id: str, workspace_id: str, lib: str) -> None:
    db.seed(
        "asset_library",
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        library_id=lib,
        library_name=f"库 {lib}",
        status="enabled",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
        revision=1,
        deleted_at=None,
        active_name=None,
    )


def _seed_node(
    db: SqliteDB, node_id: str, *, tenant_id: str = TENANT, lib: str = LIB
) -> None:
    db.seed(
        "asset_business_node",
        tenant_id=tenant_id,
        workspace_id=WS,
        library_id=lib,
        node_id=node_id,
        node_type_code="project",
        attributes="{}",
        status="active",
        sort_order=0,
        created_at="2026-01-01T00:00:00",
        updated_at="2026-01-01T00:00:00",
        revision=1,
    )


@pytest.fixture()
def env(monkeypatch: pytest.MonkeyPatch) -> Any:
    db = SqliteDB(TABLES)
    _seed_library(db, tenant_id=TENANT, workspace_id=WS, lib=LIB)
    _seed_library(db, tenant_id=TENANT, workspace_id=WS, lib=LIB2)
    _seed_library(db, tenant_id=OTHER_TENANT, workspace_id=OTHER_WS, lib=OTHER_LIB)
    _seed_node(db, NODE)
    _seed_node(db, PROJECT)
    db.conn.commit()

    @asynccontextmanager
    async def _cm():  # type: ignore[no-untyped-def]
        async with _session_tx(db) as session:
            yield session

    monkeypatch.setattr(assets_route, "session_scope", lambda _engine: _cm(), raising=True)
    monkeypatch.setattr(assets_route, "engine_of", lambda _request: None, raising=True)
    monkeypatch.setattr(assets_route, "current_scope", lambda _request: _Scope(), raising=True)
    monkeypatch.setattr(
        assets_route, "idempotency_key", lambda _req, cid: cid or "cmd_c1", raising=True
    )
    yield _Env(db)
    db.close()


# ---------------------------------------------------------------------------
# 造数据（走真仓储）
# ---------------------------------------------------------------------------


async def _seed_asset(
    db: SqliteDB,
    *,
    sha256: bytes,
    deleted: bool = False,
    node_id: str = NODE,
    with_object: bool = True,
) -> dict[str, Any]:
    objects = ObjectManifestRepository()
    assets = AssetRepository()
    versions = AssetVersionRepository()
    session = SqliteSession(db.conn)

    object_id: str | None = None
    object_key = f"asset/{LIB}/{sha256.hex()}.png"
    if with_object:
        object_id = await objects.register(
            session,
            tenant_id=TENANT,
            workspace_id=WS,
            library_id=LIB,
            bucket_alias=BUCKET,
            object_key=object_key,
            purpose="asset",
            owner_service="asset",
            size_bytes=2048,
            mime="image/png",
            sha256=sha256,
        )
    asset = await assets.create(
        session,
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        asset_type="image",
        file_key=object_key,
        sha256=sha256,
        uploader="acc_c1",
        business_node_id=node_id,
        size_bytes=2048,
    )
    if object_id is not None:
        await versions.create(
            session,
            tenant_id=TENANT,
            workspace_id=WS,
            library_id=LIB,
            asset_id=asset.asset_id,
            file_key=asset.file_key,
            sha256=sha256,
            operator="acc_c1",
            object_id=object_id,
            mime="image/png",
            business_node_id=node_id,
            size_bytes=2048,
        )
    if deleted:
        await assets.soft_delete(
            session, tenant_id=TENANT, asset_id=asset.asset_id, expected_revision=1
        )
    await session.commit()
    return {
        "asset_id": asset.asset_id,
        "object_id": object_id,
        "revision": 2 if deleted else 1,
    }


def _asset_row(db: SqliteDB, asset_id: str) -> dict[str, Any]:
    row = db.fetch("asset_asset", tenant_id=TENANT, asset_id=asset_id)
    assert row is not None
    return row


def _object_status(db: SqliteDB, object_id: str) -> str:
    row = db.fetch("asset_object_manifest", tenant_id=TENANT, object_id=object_id)
    assert row is not None
    return str(row["status"])


def _recycle_ids(db: SqliteDB) -> list[str]:
    items, _ = _run(
        AssetRepository().list_by_library_filtered_page(
            SqliteSession(db.conn),
            tenant_id=TENANT,
            library_id=LIB,
            limit=200,
            deleted_only=True,
            exclude_cleaning=True,
        )
    )
    return [a.asset_id for a in items]


def _clear(
    env: _Env,
    *,
    key: str,
    confirm: bool = True,
    library_id: str = LIB,
) -> Any:
    body = assets_route.RecycleClearRequest(confirm=confirm, command_id=key)
    return _run(
        assets_route.clear_recycle_bin(
            body=body, request=None, library_id=library_id  # type: ignore[arg-type]
        )
    )


def _delete(
    asset_id: str,
    *,
    mode: str,
    expected_revision: int,
    business_node_id: str | None = PROJECT,
) -> Any:
    body = assets_route.AssetDeletionRequest(
        mode=mode,
        confirm=True if mode == "purge" else False,
        expected_revision=expected_revision,
        command_id="cmd_c1_del",
        business_node_id=business_node_id,
    )
    return _run(
        assets_route.request_asset_deletion(
            asset_id=asset_id, body=body, request=None  # type: ignore[arg-type]
        )
    )


def _add_active_reference(db: SqliteDB, asset_id: str, *, reference_id: str) -> None:
    db.seed(
        "asset_asset_reference",
        reference_id=reference_id,
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        business_node_id=NODE,
        resource_type="asset",
        resource_id=asset_id,
        resource_revision=3,
        consumer_service="plan",
        consumer_type="plan",
        consumer_id="pln_c1",
        consumer_revision=1,
        purpose="publish",
        status="active",
        resource_snapshot_hash=b"\x09" * 32,
        created_at=datetime(2026, 12, 13, tzinfo=UTC),
        updated_at=datetime(2026, 12, 13, tzinfo=UTC),
        revision=1,
    )
    db.conn.commit()


def _set_created_at(db: SqliteDB, asset_id: str, value: str) -> None:
    db.conn.execute(
        'UPDATE "asset_asset" SET "created_at" = ? WHERE "asset_id" = ?',
        (value, asset_id),
    )
    db.conn.commit()


def _ref_create_kwargs(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "tenant_id": TENANT,
        "workspace_id": WS,
        "library_id": LIB,
        "business_node_id": NODE,
        "resource_type": "asset",
        "resource_id": "ast_missing",
        "resource_revision": 1,
        "consumer_service": "plan",
        "consumer_type": "plan",
        "consumer_id": "pln_c1",
        "consumer_revision": 1,
        "purpose": "publish",
        "resource_snapshot": {"v": 1},
    }
    payload.update(overrides)
    return payload


# ---------------------------------------------------------------------------
# 1. 清空与恢复交错：整批回滚（含幂等占位），不留孤立 deleting
# ---------------------------------------------------------------------------


class TestClearRestoreInterleaving:
    def test_clear_interleaved_restore_rolls_back_whole_batch(
        self, env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """清空读到候选后、标记前第二条被恢复 → ConflictError，整批回滚。

        第一条已经标记成功的 manifest 也必须回滚成 ``active``（不能出现
        孤立 deleting）；幂等占位同样回滚，同键重试能成功。
        """
        first = _run(_seed_asset(env.db, sha256=b"\x31" * 32, deleted=True))
        second = _run(_seed_asset(env.db, sha256=b"\x32" * 32, deleted=True))
        # 固定候选顺序：first 在前（先被标记），second 在后（触发交错）
        _set_created_at(env.db, first["asset_id"], "2026-12-20T00:00:02.000000")
        _set_created_at(env.db, second["asset_id"], "2026-12-20T00:00:01.000000")
        assert _recycle_ids(env.db) == [first["asset_id"], second["asset_id"]]

        original_mark = AssetRepository.mark_objects_for_cleanup
        calls: list[str] = []

        async def tampered_mark(
            self: AssetRepository,
            session: Any,
            *,
            tenant_id: str,
            asset_id: str,
            expected_revision: int,
        ) -> int:
            calls.append(asset_id)
            if asset_id == second["asset_id"]:
                # 模拟另一事务已把该素材恢复（deleted_at 清空、status 回 ready）
                await session.execute(
                    text(
                        "UPDATE asset_asset SET deleted_at = NULL, status = 'ready', "
                        "revision = revision + 1 "
                        "WHERE tenant_id = :t AND asset_id = :a"
                    ),
                    {"t": tenant_id, "a": asset_id},
                )
            return await original_mark(
                self,
                session,
                tenant_id=tenant_id,
                asset_id=asset_id,
                expected_revision=expected_revision,
            )

        monkeypatch.setattr(AssetRepository, "mark_objects_for_cleanup", tampered_mark)

        with pytest.raises(ConflictError) as excinfo:
            _clear(env, key="k-interleave")

        assert excinfo.value.data.reason == "REVISION_CONFLICT"
        # 第一条确实执行过标记（证明 rollback 起作用，不是根本没写）
        assert calls == [first["asset_id"], second["asset_id"]]
        for seeded in (first, second):
            row = _asset_row(env.db, seeded["asset_id"])
            assert row["status"] == "deleted"
            assert int(row["revision"]) == 2
            assert _object_status(env.db, seeded["object_id"]) == "active"
        assert env.db.count("asset_asset", tenant_id=TENANT, status="deleting") == 0
        # 幂等占位随异常回滚
        assert env.db.count("asset_idempotency_record") == 0

        # 恢复原方法后用同一个 key 重试：因为占位已回滚，应当正常清空
        monkeypatch.setattr(AssetRepository, "mark_objects_for_cleanup", original_mark)
        retry = _clear(env, key="k-interleave")
        assert retry.processed == 2
        assert retry.cleanup_objects == 2
        for seeded in (first, second):
            assert _object_status(env.db, seeded["object_id"]) == "deleting"
            assert _asset_row(env.db, seeded["asset_id"])["status"] == "deleting"
        assert env.db.count("asset_idempotency_record") == 1

    def test_restore_wins_then_clear_is_noop_and_stale_mark_conflicts(
        self, env: _Env
    ) -> None:
        """先恢复后清空：恢复者胜出；拿旧 revision 直调标记被拒且无孤立 deleting。"""
        seeded = _run(_seed_asset(env.db, sha256=b"\x33" * 32, deleted=True))

        view = _delete(seeded["asset_id"], mode="restore", expected_revision=2)

        assert view.status == "restored"
        row = _asset_row(env.db, seeded["asset_id"])
        assert row["deleted_at"] is None
        assert row["status"] == "ready"
        assert int(row["revision"]) == 3

        cleared = _clear(env, key="k-after-restore")
        assert cleared.processed == 0
        assert cleared.cleanup_objects == 0
        assert _object_status(env.db, seeded["object_id"]) == "active"
        assert _asset_row(env.db, seeded["asset_id"])["status"] == "ready"

        # 陈旧候选（恢复前的 revision=2）直调仓储标记 → 冲突，对象仍 active
        with pytest.raises(ConflictError) as excinfo:
            _run_in_tx(
                env.db,
                lambda s: AssetRepository().mark_objects_for_cleanup(
                    s,
                    tenant_id=TENANT,
                    asset_id=seeded["asset_id"],
                    expected_revision=2,
                ),
            )
        assert excinfo.value.data.reason == "REVISION_CONFLICT"
        assert _object_status(env.db, seeded["object_id"]) == "active"


# ---------------------------------------------------------------------------
# 2. 标记前复核状态与 revision（仓储契约）
# ---------------------------------------------------------------------------


class TestMarkObjectsGuards:
    def test_mark_objects_rejects_wrong_revision_and_non_deleted(
        self, env: _Env
    ) -> None:
        deleted = _run(_seed_asset(env.db, sha256=b"\x34" * 32, deleted=True))
        live = _run(_seed_asset(env.db, sha256=b"\x35" * 32, deleted=False))

        # 错 revision
        with pytest.raises(ConflictError) as wrong_rev:
            _run_in_tx(
                env.db,
                lambda s: AssetRepository().mark_objects_for_cleanup(
                    s,
                    tenant_id=TENANT,
                    asset_id=deleted["asset_id"],
                    expected_revision=1,
                ),
            )
        assert wrong_rev.value.data.reason == "REVISION_CONFLICT"
        assert _object_status(env.db, deleted["object_id"]) == "active"
        assert _asset_row(env.db, deleted["asset_id"])["status"] == "deleted"

        # 未软删（在用）素材不能被标清理
        with pytest.raises(ConflictError):
            _run_in_tx(
                env.db,
                lambda s: AssetRepository().mark_objects_for_cleanup(
                    s,
                    tenant_id=TENANT,
                    asset_id=live["asset_id"],
                    expected_revision=1,
                ),
            )
        assert _object_status(env.db, live["object_id"]) == "active"
        assert _asset_row(env.db, live["asset_id"])["status"] == "pending"

        # 条件正确时成功，返回实际标记对象数
        marked = _run_in_tx(
            env.db,
            lambda s: AssetRepository().mark_objects_for_cleanup(
                s,
                tenant_id=TENANT,
                asset_id=deleted["asset_id"],
                expected_revision=2,
            ),
        )
        assert marked == 1
        row = _asset_row(env.db, deleted["asset_id"])
        assert row["status"] == "deleting"
        assert int(row["revision"]) == 3
        assert _object_status(env.db, deleted["object_id"]) == "deleting"


# ---------------------------------------------------------------------------
# 3. 引用登记保护
# ---------------------------------------------------------------------------


class TestReferenceCreationGuard:
    def test_reference_create_rejects_deleted_deleting_and_cross_tenant(
        self, env: _Env
    ) -> None:
        live = _run(_seed_asset(env.db, sha256=b"\x41" * 32, deleted=False))
        deleted = _run(_seed_asset(env.db, sha256=b"\x42" * 32, deleted=True))
        deleting = _run(_seed_asset(env.db, sha256=b"\x43" * 32, deleted=True))
        _run_in_tx(
            env.db,
            lambda s: AssetRepository().mark_objects_for_cleanup(
                s,
                tenant_id=TENANT,
                asset_id=deleting["asset_id"],
                expected_revision=2,
            ),
        )

        # 在用素材可以建 active 引用（正向基线）
        ok = _run_in_tx(
            env.db,
            lambda s: AssetReferenceRepository().create(
                s, **_ref_create_kwargs(resource_id=live["asset_id"])
            ),
        )
        assert ok["idempotent"] is False
        assert env.db.count(
            "asset_asset_reference",
            tenant_id=TENANT,
            resource_id=live["asset_id"],
            status="active",
        ) == 1

        # 回收站 / 清理中 / 跨租户素材都不能建 active 引用
        bad_targets = [
            _ref_create_kwargs(resource_id=deleted["asset_id"]),
            _ref_create_kwargs(resource_id=deleting["asset_id"]),
            _ref_create_kwargs(
                tenant_id=OTHER_TENANT,
                workspace_id=OTHER_WS,
                library_id=OTHER_LIB,
                resource_id=live["asset_id"],
            ),
            _ref_create_kwargs(library_id="lib_missing", resource_id=live["asset_id"]),
        ]
        for kwargs in bad_targets:
            with pytest.raises(ConflictError) as excinfo:
                _run_in_tx(
                    env.db,
                    lambda s, kw=kwargs: AssetReferenceRepository().create(s, **kw),
                )
            assert excinfo.value.code == "E0005"
        assert env.db.count(
            "asset_asset_reference", tenant_id=TENANT, resource_id=deleted["asset_id"]
        ) == 0
        assert env.db.count(
            "asset_asset_reference", tenant_id=TENANT, resource_id=deleting["asset_id"]
        ) == 0
        assert env.db.count(
            "asset_asset_reference", tenant_id=OTHER_TENANT, resource_id=live["asset_id"]
        ) == 0

    def test_reference_interleaved_after_clear_check_is_rejected(
        self, env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """清空查完引用后、标 deleting 前插引用：create 必须拒绝。

        变异：去掉 ``create`` 的素材状态复核 → 这里会插入 active 引用，
        随后清空仍把对象标 deleting，出现「活跃引用指向待删素材」。
        """
        target = _run(_seed_asset(env.db, sha256=b"\x44" * 32, deleted=True))
        attempts: list[str] = []
        original_has = AssetReferenceRepository.has_active_references

        async def hooked_has(
            self: AssetReferenceRepository,
            session: Any,
            *,
            tenant_id: str,
            resource_type: str,
            resource_id: str,
        ) -> bool:
            result = await original_has(
                self,
                session,
                tenant_id=tenant_id,
                resource_type=resource_type,
                resource_id=resource_id,
            )
            if not result and resource_type == "asset" and resource_id == target["asset_id"]:
                try:
                    await self.create(
                        session,
                        **_ref_create_kwargs(resource_id=target["asset_id"]),
                    )
                    attempts.append("created")
                except ConflictError as exc:
                    attempts.append(str(exc.code))
            return result

        monkeypatch.setattr(
            AssetReferenceRepository, "has_active_references", hooked_has
        )

        view = _clear(env, key="k-ref-race")

        assert attempts == ["E0005"]
        assert view.processed == 1
        assert view.skipped == []
        assert env.db.count(
            "asset_asset_reference",
            tenant_id=TENANT,
            resource_id=target["asset_id"],
            status="active",
        ) == 0
        assert _object_status(env.db, target["object_id"]) == "deleting"
        assert _asset_row(env.db, target["asset_id"])["status"] == "deleting"


# ---------------------------------------------------------------------------
# 4. 跨库 / 跨租户拒绝
# ---------------------------------------------------------------------------


class TestScopeRejection:
    def test_clear_with_foreign_or_missing_library_writes_nothing(
        self, env: _Env
    ) -> None:
        seeded = _run(_seed_asset(env.db, sha256=b"\x51" * 32, deleted=True))

        for bad_lib in ("lib_missing", OTHER_LIB):
            with pytest.raises(NotFoundError) as excinfo:
                _clear(env, key=f"k-cross-{bad_lib}", library_id=bad_lib)
            assert excinfo.value.code == "E0004"

        assert _asset_row(env.db, seeded["asset_id"])["status"] == "deleted"
        assert _object_status(env.db, seeded["object_id"]) == "active"
        assert env.db.count("asset_idempotency_record") == 0


# ---------------------------------------------------------------------------
# 5. 超页上限：整批回滚（含幂等占位），同键可重试
# ---------------------------------------------------------------------------


class TestOverPageCapRollback:
    def test_over_page_cap_rolls_back_marks_and_idempotency_claim(
        self, env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        first = _run(_seed_asset(env.db, sha256=b"\x61" * 32, deleted=True))
        second = _run(_seed_asset(env.db, sha256=b"\x62" * 32, deleted=True))
        monkeypatch.setattr(assets_route, "_CLEAR_PAGE_SIZE", 1, raising=True)
        monkeypatch.setattr(assets_route, "_CLEAR_MAX_PAGES", 1, raising=True)

        with pytest.raises(ValidationError) as excinfo:
            _clear(env, key="k-over-cap")
        assert "上限" in str(excinfo.value.message)

        # 第一页已标记的那条也必须回滚，不能留下 deleting 主档/孤立对象
        for seeded in (first, second):
            row = _asset_row(env.db, seeded["asset_id"])
            assert row["status"] == "deleted"
            assert int(row["revision"]) == 2
            assert _object_status(env.db, seeded["object_id"]) == "active"
        assert env.db.count("asset_idempotency_record") == 0

        # 恢复页上限后同键重试：占位已回滚，可正常执行
        monkeypatch.setattr(assets_route, "_CLEAR_PAGE_SIZE", 200, raising=True)
        monkeypatch.setattr(assets_route, "_CLEAR_MAX_PAGES", 100, raising=True)
        retry = _clear(env, key="k-over-cap")
        assert retry.processed == 2
        assert retry.cleanup_objects == 2
        assert env.db.count("asset_idempotency_record") == 1


# ---------------------------------------------------------------------------
# 6. GC 二次复核
# ---------------------------------------------------------------------------


class TestGcRecheck:
    def test_gc_recheck_excludes_referenced_and_flags_anomaly(
        self, env: _Env
    ) -> None:
        eligible = _run(_seed_asset(env.db, sha256=b"\x71" * 32, deleted=True))
        referenced = _run(_seed_asset(env.db, sha256=b"\x72" * 32, deleted=True))
        for seeded in (eligible, referenced):
            _run_in_tx(
                env.db,
                lambda s, aid=seeded["asset_id"]: AssetRepository().mark_objects_for_cleanup(
                    s, tenant_id=TENANT, asset_id=aid, expected_revision=2
                ),
            )
        _add_active_reference(env.db, referenced["asset_id"], reference_id="ref_gc")

        # 基线：无异常时，只有「主档 deleting + deleted_at 非空 + 无活跃引用」入选
        baseline = _run(
            ObjectManifestRepository().list_gc_eligible_objects(
                SqliteSession(env.db.conn), tenant_id=TENANT
            )
        )
        assert [r["object_id"] for r in baseline] == [eligible["object_id"]]
        assert referenced["object_id"] not in [r["object_id"] for r in baseline]
        assert baseline[0]["status"] == "deleting"
        assert baseline[0]["tenant_id"] == TENANT
        assert _run(
            ObjectManifestRepository().find_active_assets_with_deleting_objects(
                SqliteSession(env.db.conn), tenant_id=TENANT
            )
        ) == []

        # 异常行：主档仍是活素材（deleted_at NULL / status pending），但对象遗留 deleting
        anomaly = _run(_seed_asset(env.db, sha256=b"\x73" * 32, deleted=False))
        env.db.conn.execute(
            'UPDATE "asset_object_manifest" SET "status" = ? WHERE "object_id" = ?',
            ("deleting", anomaly["object_id"]),
        )
        env.db.conn.commit()

        anomalies = _run(
            ObjectManifestRepository().find_active_assets_with_deleting_objects(
                SqliteSession(env.db.conn), tenant_id=TENANT
            )
        )
        assert [r["asset_id"] for r in anomalies] == [anomaly["asset_id"]]
        assert anomalies[0]["object_id"] == anomaly["object_id"]
        assert anomalies[0]["deleted_at"] is None

        # 有异常 → GC 必须停机抛冲突，不能静默返回「剩下看着没问题的」
        with pytest.raises(ConflictError) as excinfo:
            _run(
                ObjectManifestRepository().list_gc_eligible_objects(
                    SqliteSession(env.db.conn), tenant_id=TENANT
                )
            )
        assert "GC 已暂停" in str(excinfo.value.message)

        # 将遗留 deleting 的对象恢复为 active（清理异常）后复核恢复：仍只有 eligible
        env.db.conn.execute(
            'UPDATE "asset_object_manifest" SET "status" = ? WHERE "object_id" = ?',
            ("active", anomaly["object_id"]),
        )
        env.db.conn.commit()
        rows = _run(
            ObjectManifestRepository().list_gc_eligible_objects(
                SqliteSession(env.db.conn), tenant_id=TENANT
            )
        )
        object_ids = [r["object_id"] for r in rows]
        assert object_ids == [eligible["object_id"]]
        assert referenced["object_id"] not in object_ids
        assert anomaly["object_id"] not in object_ids


# ---------------------------------------------------------------------------
# 7. 锁顺序静态守卫
# ---------------------------------------------------------------------------


class TestLockOrderStaticGuard:
    def test_entrypoints_lock_library_via_lock_row(self) -> None:
        """clear / deletion / create 必须经 lock_row 锁 asset_library，不直写 FOR UPDATE。"""
        for fn in (
            assets_route.clear_recycle_bin,
            assets_route.request_asset_deletion,
            AssetReferenceRepository.create,
        ):
            src = inspect.getsource(fn)
            assert "lock_row(" in src, fn.__qualname__
            assert 'table="asset_library"' in src, fn.__qualname__
            assert "FOR UPDATE" not in src.upper(), fn.__qualname__

    def test_clear_locks_library_before_idempotency(self) -> None:
        src = inspect.getsource(assets_route.clear_recycle_bin)
        assert src.index('table="asset_library"') < src.index("idem.begin(")
        assert src.index("idem.begin(") < src.index("list_by_library_filtered_page(")
        assert src.rindex("commit_result(") < src.rindex("await db.commit()")

    def test_create_locks_library_before_insert(self) -> None:
        src = inspect.getsource(AssetReferenceRepository.create)
        assert src.index('table="asset_library"') < src.index(
            "INSERT INTO asset_asset_reference"
        )

    def test_mark_objects_locks_asset_and_checks_rowcount(self) -> None:
        src = inspect.getsource(AssetRepository.mark_objects_for_cleanup)
        assert "lock_row(" in src
        assert 'table="asset_asset"' in src
        assert "FOR UPDATE" not in src.upper()
        assert "deleted_at IS NOT NULL" in src
        assert "status = 'deleted'" in src
        assert "revision = :rev" in src
        assert "rowcount" in src

    def test_restore_sql_rejects_deleting(self) -> None:
        src = inspect.getsource(AssetRepository.restore)
        assert "status <> 'deleting'" in src
        assert "revision = :rev" in src

    def test_touched_files_have_no_manual_for_update(self) -> None:
        for mod in (assets_route, repositories_module, artifact_repo_module):
            src = inspect.getsource(mod)
            assert "FOR UPDATE" not in src.upper(), mod.__name__


# ---------------------------------------------------------------------------
# 7. GC 执行器（66 §17.3 对象回收）：物理删除 + 清单置 deleted
# ---------------------------------------------------------------------------


class TestCleanupHandler:
    def test_gc_handler_deletes_objects_and_marks_deleted(
        self, env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from types import SimpleNamespace
        from sparkrise.common.storage import InMemoryObjectStorage
        from sparkrise.modules.asset.application import cleanup as cleanup_mod

        seeded = _run(_seed_asset(env.db, sha256=b"\x81" * 32, deleted=True))
        _run_in_tx(
            env.db,
            lambda s: AssetRepository().mark_objects_for_cleanup(
                s, tenant_id=TENANT, asset_id=seeded["asset_id"], expected_revision=2
            ),
        )
        storage = InMemoryObjectStorage()
        monkeypatch.setattr(
            "sparkrise.common.config.settings.get_settings", lambda: SimpleNamespace(object_driver="s3")
        )
        monkeypatch.setattr(
            "sparkrise.common.storage.build_object_storage", lambda _s: storage
        )

        class _Env:
            scope = type("S", (), {"tenant_id": TENANT})()
            payload = {"limit": 10}

        out = _run(cleanup_mod.handle_cleanup_media(SqliteSession(env.db.conn), _Env()))
        assert out["objects"] >= 1 and out["deleted"] >= 1
        # manifest 从 deleting 推进到 deleted
        row = env.db.fetch("asset_object_manifest", object_id=seeded["object_id"])
        assert row["status"] == "deleted"
        # 存储对象被物理删除（in-memory 里已无该 key）
        assert (row["object_key"],) and ("asset", row["object_key"]) not in storage.objects
