"""清空回收站（``POST /api/v1/asset/recycle-bin/clear-requests``）的行为测试。

## 这条接口要证明的不是「返回 200」，而是三件真发生的事

| 主张 | 怎么证明 |
| --- | --- |
| 复用 `AS-13` purge 语义 | 断言 ``asset_object_manifest.status`` 真变成 ``deleting`` |
| 活跃引用只跳过、不整体 409 | 有引用的那条记进 ``skipped`` 且对象仍是 ``active``、仍在回收站；其余照常清空 |
| 清空后 `AS-14` 列表真的变空 | 走 `list_recycle_bin` **路由函数**断言列表为空（行仍在库里）|
| 不静默截断 | 翻页要真的走完（把页大小压到 1 条，断言 3 条全清） |

## 走真代码

真路由函数、真 ``AssetRepository`` / ``AssetVersionRepository`` /
``ObjectManifestRepository`` / ``AssetReferenceRepository``，SQL 真跑在 stdlib
``sqlite3`` 上（表结构从 ``db/ddl-DB-0*.sql`` 转出，列名写错直接 ``no such column``）。
替身只有外部边界：``session_scope`` / ``current_scope`` / ``idempotency_key``
（与本接口无关的框架件），与 ``test_asset_purge_restore.py`` 同一套路。

## 每条断言都做过变异验证

| 变异 | 变红的用例 |
| --- | --- |
| 删掉 ``if not body.confirm`` 的校验 | ``test_confirm_false_is_rejected`` |
| 删掉 ``mark_objects_for_cleanup`` 的调用 | ``test_objects_become_deleting`` 等 6 条 |
| 把 ``has_active_references`` 命中改成 ``raise ConflictError`` | ``test_referenced_asset_is_skipped_not_fatal`` |
| 去掉翻页（只取第一页） | ``test_walks_every_page`` |
| 去掉 ``for/else`` 的页数上限报错 | ``test_page_cap_raises_instead_of_truncating`` |
| `AS-14` 路由不传 ``exclude_cleaning`` | ``test_recycle_bin_list_becomes_empty`` |
| 清空翻页不传 ``exclude_cleaning`` | ``test_second_clear_is_noop`` |
| ``mark_objects_for_cleanup`` 不把主档置 ``deleting`` | ``test_recycle_bin_list_becomes_empty`` 等 7 条 |
| 仓储不拼 ``status <> 'deleting'`` 条件 | ``test_recycle_bin_list_becomes_empty`` 等 4 条 |
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.common.contracts.errors import ValidationError
from sparkrise.modules.asset.api.routes import assets as assets_route
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    AssetRepository,
    AssetVersionRepository,
    ObjectManifestRepository,
)
from tests.unit._sqlite_session import SqliteDB, SqliteSession

TENANT = "tnt_rc"
WS = "ws_rc"
LIB = "lib_rc"
NODE = "nod_rc"
BUCKET = "sparkrise-asset"

TABLES = (
    "asset_asset",
    "asset_object_manifest",
    "asset_asset_version",
    "asset_asset_reference",
)


# ---------------------------------------------------------------------------
# 夹具：真表结构 + 共享 sqlite 连接
# ---------------------------------------------------------------------------


class _Scope:
    tenant_id = TENANT
    library_id = LIB

    def require(self, _capability: Any) -> None:  # noqa: D401 - 桩
        return None


class _Env(SimpleNamespace):
    db: SqliteDB


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


@pytest.fixture()
def env(monkeypatch: pytest.MonkeyPatch) -> Any:
    db = SqliteDB(TABLES)

    @asynccontextmanager
    async def _cm():  # type: ignore[no-untyped-def]
        session = SqliteSession(db.conn)
        try:
            yield session
        except Exception:
            await session.rollback()
            raise

    monkeypatch.setattr(assets_route, "session_scope", lambda _engine: _cm(), raising=True)
    monkeypatch.setattr(assets_route, "engine_of", lambda _request: None, raising=True)
    monkeypatch.setattr(assets_route, "current_scope", lambda _request: _Scope(), raising=True)
    monkeypatch.setattr(assets_route, "idempotency_key", lambda _req, _cid: None, raising=True)

    yield _Env(db=db)
    db.close()


# ---------------------------------------------------------------------------
# 造数据（全部走真仓储，避免手抄 INSERT 漂移）
# ---------------------------------------------------------------------------


async def _seed_deleted_asset(db: SqliteDB, *, sha256: bytes) -> dict[str, Any]:
    """建一个**已在回收站里**的素材（1 个版本 + 1 个 active 对象）。"""
    objects = ObjectManifestRepository()
    assets = AssetRepository()
    versions = AssetVersionRepository()
    session = SqliteSession(db.conn)

    object_key = f"asset/{LIB}/{sha256.hex()}.png"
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
        uploader="acc_rc",
        business_node_id=NODE,
        size_bytes=2048,
    )
    await versions.create(
        session,
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        asset_id=asset.asset_id,
        file_key=asset.file_key,
        sha256=sha256,
        operator="acc_rc",
        object_id=object_id,
        mime="image/png",
        business_node_id=NODE,
        size_bytes=2048,
    )
    # 软删：回收站（AS-14）只列 deleted_at IS NOT NULL 的行
    await assets.soft_delete(
        session, tenant_id=TENANT, asset_id=asset.asset_id, expected_revision=1
    )
    await session.commit()
    return {"asset_id": asset.asset_id, "object_id": object_id}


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
        resource_revision=2,
        consumer_service="plan",
        consumer_type="plan",
        consumer_id="pln_rc",
        consumer_revision=1,
        purpose="publish",
        status="active",
        resource_snapshot_hash=bytes(range(32)),
        created_at=datetime(2026, 12, 13, tzinfo=UTC),
        updated_at=datetime(2026, 12, 13, tzinfo=UTC),
        revision=1,
    )
    db.conn.commit()


def _list_recycle_bin() -> Any:
    """真调 `AS-14` 路由：断的是「路由有没有把 exclude_cleaning 传下去」。"""
    return _run(
        assets_route.list_recycle_bin(
            request=None,  # type: ignore[arg-type]
            cursor=None,
            library_id=LIB,
            asset_type=None,
            limit=50,
        )
    )


def _object_status(db: SqliteDB, object_id: str) -> str:
    row = db.fetch("asset_object_manifest", tenant_id=TENANT, object_id=object_id)
    assert row is not None
    return str(row["status"])


def _recycle_asset_ids(db: SqliteDB) -> list[str]:
    """回收站当前内容（与 `AS-14` 路由同一组参数：``deleted_only`` + ``exclude_cleaning``）。"""
    items, _next = _run(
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


def _clear(*, confirm: bool = True, library_id: str | None = LIB) -> Any:
    """直接调路由函数（缺陷在函数体里，绕过 HTTP 层）。"""
    body = assets_route.RecycleClearRequest(confirm=confirm, command_id="cmd_rc")
    return _run(
        assets_route.clear_recycle_bin(
            body=body, request=None, library_id=library_id  # type: ignore[arg-type]
        )
    )


# ---------------------------------------------------------------------------
# 1. 正常清空：对象标 deleting、计数如实、回收站变空
# ---------------------------------------------------------------------------


class TestClearsRecycleBin:
    def test_objects_become_deleting(self, env: _Env) -> None:
        first = _run(_seed_deleted_asset(env.db, sha256=b"\x01" * 32))
        second = _run(_seed_deleted_asset(env.db, sha256=b"\x02" * 32))
        assert len(_recycle_asset_ids(env.db)) == 2

        view = _clear()

        # 每条素材的对象清单都被标成待清理（= AS-13 purge 的落地方式）
        assert _object_status(env.db, first["object_id"]) == "deleting"
        assert _object_status(env.db, second["object_id"]) == "deleting"
        assert view.status == "cleared"
        assert view.processed == 2
        assert view.cleanup_objects == 2
        assert view.skipped == []
        # 人话要说清「做了什么、还剩什么」，不能承诺没有代码兑现的异步删除
        assert "2 条" in view.note and "2 个对象" in view.note
        assert "异步" not in view.note

    def test_recycle_bin_list_becomes_empty(self, env: _Env) -> None:
        """清空后回收站**列表**真的变空（行仍在库里，只是不再列出来）。

        走 `AS-14` 的**路由函数**断言，不是只查仓储：路由漏传
        ``exclude_cleaning=True`` 时这条会红。用户点「清空回收站」→ 刷新 →
        看不到它们了；物理删除仍归运维 GC。
        """
        seeded = _run(_seed_deleted_asset(env.db, sha256=b"\x1a" * 32))
        assert [a.asset_id for a in _list_recycle_bin().items] == [seeded["asset_id"]]

        _clear()

        assert _list_recycle_bin().items == []
        # 行没被物理删：deleted_at 仍在，status 变成清理意图态
        row = env.db.fetch("asset_asset", tenant_id=TENANT, asset_id=seeded["asset_id"])
        assert row is not None
        assert row["deleted_at"] is not None
        assert row["status"] == "deleting"

    def test_second_clear_is_noop(self, env: _Env) -> None:
        """再点一次清空：回收站已空 → processed=0，不重复标对象。"""
        _run(_seed_deleted_asset(env.db, sha256=b"\x1b" * 32))
        _clear()

        again = _clear()

        assert again.processed == 0
        assert again.cleanup_objects == 0
        assert again.skipped == []

    def test_does_not_touch_deleted_at(self, env: _Env) -> None:
        """回收站里的行已经软删过：不再软删一次（deleted_at 必须原样）。

        但「标清理意图」是一次真写库：``status`` 变 ``deleting``、revision +1。
        """
        seeded = _run(_seed_deleted_asset(env.db, sha256=b"\x03" * 32))
        before = env.db.fetch("asset_asset", tenant_id=TENANT, asset_id=seeded["asset_id"])

        _clear()

        after = env.db.fetch("asset_asset", tenant_id=TENANT, asset_id=seeded["asset_id"])
        assert after is not None and before is not None
        assert after["deleted_at"] == before["deleted_at"] is not None
        assert int(after["revision"]) == int(before["revision"]) + 1
        assert after["status"] == "deleting"


# ---------------------------------------------------------------------------
# 2. 活跃引用：跳过 + 如实上报，不整体 409
# ---------------------------------------------------------------------------


class TestReferencedAsset:
    def test_referenced_asset_is_skipped_not_fatal(self, env: _Env) -> None:
        referenced = _run(_seed_deleted_asset(env.db, sha256=b"\x04" * 32))
        clean = _run(_seed_deleted_asset(env.db, sha256=b"\x05" * 32))
        _add_active_reference(env.db, referenced["asset_id"], reference_id="ref_rc")

        view = _clear()  # 不抛 409：一条被引用不能拖垮整次清空

        assert view.processed == 1
        assert view.cleanup_objects == 1
        assert [(s.asset_id, s.reason) for s in view.skipped] == [
            (referenced["asset_id"], "active_reference")
        ]
        # 被跳过的：对象还活着（它还是被引用的活对象）
        assert _object_status(env.db, referenced["object_id"]) == "active"
        # 被跳过的仍留在回收站；已清空的不再列出来（status='deleting'）
        assert _recycle_asset_ids(env.db) == [referenced["asset_id"]]
        # 其余的照常清空
        assert _object_status(env.db, clean["object_id"]) == "deleting"
        assert "1 条因仍被活跃引用被跳过" in view.note

    def test_all_referenced_processes_nothing(self, env: _Env) -> None:
        only = _run(_seed_deleted_asset(env.db, sha256=b"\x06" * 32))
        _add_active_reference(env.db, only["asset_id"], reference_id="ref_rc2")

        view = _clear()

        assert view.processed == 0
        assert view.cleanup_objects == 0
        assert len(view.skipped) == 1
        assert _object_status(env.db, only["object_id"]) == "active"


# ---------------------------------------------------------------------------
# 3. confirm=false：不读不写
# ---------------------------------------------------------------------------


class TestConfirmGate:
    def test_confirm_false_is_rejected(self, env: _Env) -> None:
        seeded = _run(_seed_deleted_asset(env.db, sha256=b"\x07" * 32))

        with pytest.raises(ValidationError) as excinfo:
            _clear(confirm=False)

        assert "confirm=true" in str(excinfo.value.message)
        # 拒绝后不能留下半成品：对象仍 active、素材仍在回收站
        assert _object_status(env.db, seeded["object_id"]) == "active"
        assert _recycle_asset_ids(env.db) == [seeded["asset_id"]]

    def test_confirm_defaults_to_false(self) -> None:
        assert assets_route.RecycleClearRequest().confirm is False


# ---------------------------------------------------------------------------
# 4. 空回收站：0/0，不报错
# ---------------------------------------------------------------------------


class TestEmptyRecycleBin:
    def test_returns_zeros(self, env: _Env) -> None:
        view = _clear()

        assert view.status == "cleared"
        assert view.processed == 0
        assert view.cleanup_objects == 0
        assert view.skipped == []


# ---------------------------------------------------------------------------
# 5. 翻页与上限（不静默截断）
# ---------------------------------------------------------------------------


class TestPagination:
    def test_walks_every_page(self, env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
        """页大小压到 1 条：3 条素材必须一次清完，不能只清第一页。"""
        monkeypatch.setattr(assets_route, "_CLEAR_PAGE_SIZE", 1, raising=True)
        seeded = [_run(_seed_deleted_asset(env.db, sha256=bytes([i]) * 32)) for i in (8, 9, 10)]

        view = _clear()

        assert view.processed == 3
        assert view.cleanup_objects == 3
        # 三页都要走到：三份对象清单都得是 deleting（只清第一页就会剩两个 active）
        assert all(_object_status(env.db, s["object_id"]) == "deleting" for s in seeded)

    def test_page_cap_raises_instead_of_truncating(
        self, env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """跑满上限仍没到底 → 报错，不返回「清空了」的假成功。

        sqlite 替身 ``isolation_level=None``（自动提交），测不到真库的
        rollback；这里只断言**会报错**。生产是同一 ``session_scope`` 事务，
        抛错即整批回滚。
        """
        monkeypatch.setattr(assets_route, "_CLEAR_PAGE_SIZE", 1, raising=True)
        monkeypatch.setattr(assets_route, "_CLEAR_MAX_PAGES", 1, raising=True)
        _run(_seed_deleted_asset(env.db, sha256=b"\x0b" * 32))
        _run(_seed_deleted_asset(env.db, sha256=b"\x0c" * 32))

        with pytest.raises(ValidationError) as excinfo:
            _clear()

        assert "上限" in str(excinfo.value.message)
