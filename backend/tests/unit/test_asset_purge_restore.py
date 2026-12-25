"""`AS-13` 删除三态（soft / purge / restore）的**行为测试**（`UE-asset-04`）。

## 这条接口原来坏在两处

| 缺陷 | 症状 |
| --- | --- |
| ``request_asset_deletion`` 一进来就 ``asset.deleted_at is not None → 404`` | 回收站（`AS-14`）列出的**全是**软删行，所以「回收站 → 彻底删除」100% 404——这是它唯一合理的使用路径 |
| ``mode=purge`` 只换 response 文案，实际只执行 ``soft_delete`` | 用户看到「彻底删除」，库里什么都没标；note 还承诺「保留期结束后异步执行」，但全仓没有任何代码消费这件事 |

## 这份文件怎么证明修好了（不是「返回 200 就算」）

走**真代码**：真路由函数、真 ``AssetRepository`` / ``AssetVersionRepository`` /
``ObjectManifestRepository`` / ``AssetReferenceRepository``，SQL 真跑在
stdlib ``sqlite3`` 上（表结构从 ``db/ddl-DB-0*.sql`` 转出，列名写错直接
``no such column``）。替身只有两处外部边界：``session_scope``（本机没有
MySQL）与 ``current_scope`` / ``idempotency_key``（与本缺陷无关的框架件）。

## 每条断言都做过变异验证

| 变异 | 变红的用例 |
| --- | --- |
| ``:667`` 改回 ``asset is None or asset.deleted_at is not None`` | ``test_purge_on_soft_deleted_asset_is_not_404`` |
| ``restore`` 的 SQL 换回 ``soft_delete`` 那条 | ``test_restore_clears_deleted_at_and_bumps_revision`` |
| 删掉 ``mark_objects_for_cleanup`` 的调用 | ``test_purge_on_soft_deleted_asset_is_not_404`` |
| 删掉 ``count_live_duplicates_on_restore`` 的 409 | ``test_restore_refuses_when_same_content_exists`` |
| 删掉 ``restore`` 里 ``status='deleting'`` 的 409 | ``test_purged_asset_cannot_be_restored`` |
| ``mark_objects_for_cleanup`` 不把主档置 ``deleting`` | ``test_marks_cleanup_and_soft_deletes_first`` 等 |
| 去掉 route 的 ``expected_revision`` 比对 | ``test_live_asset_purge_wrong_revision_marks_nothing`` / ``test_soft_deleted_asset_purge_wrong_revision_marks_nothing`` |
| restore SQL 去掉 ``status <> 'deleting'`` | ``test_restore_sql_refuses_deleting_even_without_route_check`` |
| ``mark_objects_for_cleanup`` 不核主档 ``status='deleted'`` | ``test_purge_again_on_deleting_asset_conflicts_without_rewrite`` |
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    RevisionMismatchError,
)
from sparkrise.modules.asset.api.routes import assets as assets_route
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    AssetRepository,
    AssetVersionRepository,
    ObjectManifestRepository,
)
from tests.unit._sqlite_session import SqliteDB, SqliteSession

TENANT = "tnt_u4"
WS = "ws_u4"
LIB = "lib_u4"
NODE = "nod_u4"
BUCKET = "sparkrise-asset"
SHA = bytes(range(32))
SHA_HEX = SHA.hex()

TABLES = (
    "asset_asset",
    "asset_object_manifest",
    "asset_asset_version",
    "asset_asset_reference",
    # AS-13 恢复要校验归属节点（必须是 project），所以夹具得有节点表；
    # 三张档案表是 ``BusinessNodeRepository.get`` 的依赖（profile_kind 用
    # 三个 EXISTS 现算），缺了会 ``no such table``。
    "asset_business_node",
    "asset_brand_profile",
    "asset_company_profile",
    "asset_product_profile",
    # 删除/恢复/彻底删除共用库根锁（asset_library）
    "asset_library",
    # 66 §17.3：purge 标记 deleting 后同事务写「对象 GC」Outbox 事件
    "asset_outbox_event",
)


# ---------------------------------------------------------------------------
# 夹具：真表结构 + 共享 sqlite 连接
# ---------------------------------------------------------------------------


class _Scope:
    tenant_id = TENANT
    account_id = "acc_u4"
    workspace_id = WS
    library_id = LIB

    def require(self, _capability: Any) -> None:  # noqa: D401 - 桩
        return None


class _Env(SimpleNamespace):
    db: SqliteDB


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


PROJECT = "nod_u4_project"


@pytest.fixture()
def env(monkeypatch: pytest.MonkeyPatch) -> Any:
    db = SqliteDB(TABLES)
    db.seed(
        "asset_library",
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        library_name="库 u4",
        status="enabled",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
        revision=1,
        deleted_at=None,
        active_name=None,
    )
    # 恢复必须指定归属项目；这里给一条 project 节点，soft/purge 用不到它
    db.seed(
        "asset_business_node",
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        node_id=PROJECT,
        node_type_code="project",
        attributes="{}",
        status="active",
        sort_order=0,
        created_at="2026-01-01T00:00:00",
        updated_at="2026-01-01T00:00:00",
        revision=1,
    )
    db.conn.commit()

    @asynccontextmanager
    async def _cm():  # type: ignore[no-untyped-def]
        db.conn.execute("BEGIN")
        session = SqliteSession(db.conn)
        try:
            yield session
        except Exception:
            await session.rollback()
            raise

    # 只替换「本机没有的东西」：MySQL 会话、请求上下文、幂等键校验
    monkeypatch.setattr(assets_route, "session_scope", lambda _engine: _cm(), raising=True)
    monkeypatch.setattr(assets_route, "engine_of", lambda _request: None, raising=True)
    monkeypatch.setattr(assets_route, "current_scope", lambda _request: _Scope(), raising=True)
    monkeypatch.setattr(assets_route, "idempotency_key", lambda _req, _cid: None, raising=True)

    yield _Env(db=db)
    db.close()


# ---------------------------------------------------------------------------
# 造数据（全部走真仓储，避免手抄 INSERT 漂移）
# ---------------------------------------------------------------------------


async def _seed_asset(
    db: SqliteDB, *, with_object: bool = True, sha256: bytes = SHA, node_id: str = NODE
) -> dict[str, Any]:
    """建一个**未删**素材（可选带 1 个版本 + 1 个 active 对象）。"""
    objects = ObjectManifestRepository()
    assets = AssetRepository()
    versions = AssetVersionRepository()
    session = SqliteSession(db.conn)

    object_id: str | None = None
    if with_object:
        object_id = await objects.register(
            session,
            tenant_id=TENANT,
            workspace_id=WS,
            library_id=LIB,
            bucket_alias=BUCKET,
            object_key=f"asset/{LIB}/{SHA_HEX}.png",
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
        file_key=f"asset/{LIB}/{SHA_HEX}.png",
        sha256=sha256,
        uploader="acc_u4",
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
            operator="acc_u4",
            object_id=object_id,
            mime="image/png",
            business_node_id=NODE,
            size_bytes=2048,
        )
    await session.commit()
    return {"asset_id": asset.asset_id, "object_id": object_id, "revision": 1}


def _row(db: SqliteDB, asset_id: str) -> dict[str, Any]:
    row = db.fetch("asset_asset", tenant_id=TENANT, asset_id=asset_id)
    assert row is not None, "素材行不见了"
    return row


def _object_status(db: SqliteDB, object_id: str) -> str:
    row = db.fetch("asset_object_manifest", tenant_id=TENANT, object_id=object_id)
    assert row is not None
    return str(row["status"])


async def _current_revision(db: SqliteDB, asset_id: str) -> int:
    session = SqliteSession(db.conn)
    asset = await AssetRepository().get(session, tenant_id=TENANT, asset_id=asset_id)
    assert asset is not None
    return asset.revision


def _delete(
    asset_id: str,
    *,
    mode: str,
    expected_revision: int,
    confirm: bool | None = None,
    business_node_id: str | None = PROJECT,
) -> Any:
    """直接调路由函数（绕过 HTTP 层，缺陷在函数体里）。

    ``business_node_id`` 只在 ``restore`` 模式有意义（其余模式后端忽略），
    默认给夹具里的 project 节点。
    """

    body = assets_route.AssetDeletionRequest(
        mode=mode,
        confirm=True if confirm is None and mode == "purge" else bool(confirm),
        expected_revision=expected_revision,
        command_id="cmd_u4",
        business_node_id=business_node_id,
    )
    return _run(
        assets_route.request_asset_deletion(
            asset_id=asset_id, body=body, request=None  # type: ignore[arg-type]
        )
    )


# ---------------------------------------------------------------------------
# 1. purge 作用在「未软删」素材：不 404，先软删，再标清理
# ---------------------------------------------------------------------------


class TestPurgeOnLiveAsset:
    def test_marks_cleanup_and_soft_deletes_first(self, env: _Env) -> None:
        seeded = _run(_seed_asset(env.db))
        view = _delete(seeded["asset_id"], mode="purge", expected_revision=1)

        row = _row(env.db, seeded["asset_id"])
        # 先软删：deleted_at 必须有值（没有它，GC 前的行会变成幽灵行）
        assert row["deleted_at"] is not None
        # 主档被标成清理意图态（= 回收站视图据此隐藏它、恢复被挡）
        assert row["status"] == "deleting"
        # 软删 +1、标清理意图 +1（两次真写库，各推一格 revision）
        assert int(row["revision"]) == 3
        # 且真的产生了可观察的清理标记
        assert _object_status(env.db, seeded["object_id"]) == "deleting"
        assert view.status == "cleanup_requested"
        assert view.accepted is True
        # 不再承诺「保留期结束后异步物理删除」这种没有代码兑现的话
        assert "异步" not in view.note
        assert "1 个对象" in view.note

    def test_without_confirm_is_rejected(self, env: _Env) -> None:
        seeded = _run(_seed_asset(env.db))
        body = assets_route.AssetDeletionRequest(
            mode="purge", confirm=False, expected_revision=1, command_id="cmd_u4"
        )
        from sparkrise.common.contracts.errors import ValidationError

        with pytest.raises(ValidationError):
            _run(
                assets_route.request_asset_deletion(
                    asset_id=seeded["asset_id"], body=body, request=None  # type: ignore[arg-type]
                )
            )
        # 拒绝时不能留下半成品：素材还在用
        assert _row(env.db, seeded["asset_id"])["deleted_at"] is None


# ---------------------------------------------------------------------------
# 2. purge 作用在「已软删」素材：**不 404**（本次核心修复）
# ---------------------------------------------------------------------------


class TestPurgeOnSoftDeletedAsset:
    def test_is_not_404_and_marks_cleanup(self, env: _Env) -> None:
        seeded = _run(_seed_asset(env.db))
        # 先正常软删（走真仓储）
        session = SqliteSession(env.db.conn)
        _run(
            AssetRepository().soft_delete(
                session, tenant_id=TENANT, asset_id=seeded["asset_id"], expected_revision=1
            )
        )
        env.db.conn.commit()
        revision = _run(_current_revision(env.db, seeded["asset_id"]))
        assert revision == 2

        # 回收站里的这一行，点「彻底删除」
        view = _delete(seeded["asset_id"], mode="purge", expected_revision=revision)

        row = _row(env.db, seeded["asset_id"])
        assert row["deleted_at"] is not None  # 仍是软删状态
        # 已软删 → 不再走 soft_delete（deleted_at 不动），但「标清理意图」
        # 本身是一次真写库，会把 status 置成 deleting 并 +1 revision
        assert int(row["revision"]) == 3
        assert row["status"] == "deleting"
        # 清理意图真的落了：对象清单变成 deleting
        assert _object_status(env.db, seeded["object_id"]) == "deleting"
        assert view.status == "cleanup_requested"
        assert view.accepted is True

    def test_unknown_asset_is_still_404(self, env: _Env) -> None:
        """放宽条件不能把「真的不存在」也放过。"""
        with pytest.raises(NotFoundError):
            _delete("ast_missing", mode="purge", expected_revision=1)

    def test_active_reference_still_blocks_purge(self, env: _Env) -> None:
        """放着引用不管就清理，产物里那张图会变成裂图。"""
        seeded = _run(_seed_asset(env.db))
        session = SqliteSession(env.db.conn)
        _run(
            AssetRepository().soft_delete(
                session, tenant_id=TENANT, asset_id=seeded["asset_id"], expected_revision=1
            )
        )
        env.db.seed(
            "asset_asset_reference",
            reference_id="ref_u4",
            tenant_id=TENANT,
            workspace_id=WS,
            library_id=LIB,
            business_node_id=NODE,
            resource_type="asset",
            resource_id=seeded["asset_id"],
            resource_revision=1,
            consumer_service="plan",
            consumer_type="plan",
            consumer_id="pln_u4",
            consumer_revision=1,
            purpose="publish",
            status="active",
            resource_snapshot_hash=SHA,
            created_at=datetime(2026, 12, 13, tzinfo=UTC),
            updated_at=datetime(2026, 12, 13, tzinfo=UTC),
            revision=1,
        )
        env.db.conn.commit()
        revision = _run(_current_revision(env.db, seeded["asset_id"]))

        with pytest.raises(ConflictError):
            _delete(seeded["asset_id"], mode="purge", expected_revision=revision)
        # 被拒时对象不能被标成待清理
        assert _object_status(env.db, seeded["object_id"]) == "active"


class TestPurgeRevisionGuard:
    """purge / restore 传错 revision → 409，且对象清单一个都不标。

    变异：去掉 route 里的 expected_revision 比对、或 mark_objects_for_cleanup
    丢掉 revision 复核 → 下面用例会看到对象被标成 ``deleting`` 或主档被改。
    """

    def test_live_asset_purge_wrong_revision_marks_nothing(self, env: _Env) -> None:
        seeded = _run(_seed_asset(env.db))

        with pytest.raises(RevisionMismatchError) as excinfo:
            _delete(seeded["asset_id"], mode="purge", expected_revision=2)

        assert excinfo.value.code == "E0009"
        assert excinfo.value.http_status == 409
        row = _row(env.db, seeded["asset_id"])
        assert row["deleted_at"] is None
        assert row["status"] == "pending"
        assert int(row["revision"]) == 1
        assert _object_status(env.db, seeded["object_id"]) == "active"

    def test_soft_deleted_asset_purge_wrong_revision_marks_nothing(
        self, env: _Env
    ) -> None:
        seeded = _run(_seed_asset(env.db))
        session = SqliteSession(env.db.conn)
        _run(
            AssetRepository().soft_delete(
                session, tenant_id=TENANT, asset_id=seeded["asset_id"], expected_revision=1
            )
        )
        env.db.conn.commit()

        with pytest.raises(RevisionMismatchError):
            _delete(seeded["asset_id"], mode="purge", expected_revision=1)

        row = _row(env.db, seeded["asset_id"])
        # 仍停在「已软删、可恢复」，没有被推进成 deleting
        assert row["status"] == "deleted"
        assert row["deleted_at"] is not None
        assert int(row["revision"]) == 2
        assert _object_status(env.db, seeded["object_id"]) == "active"

    def test_purge_again_on_deleting_asset_conflicts_without_rewrite(
        self, env: _Env
    ) -> None:
        seeded = _run(_seed_asset(env.db))
        _delete(seeded["asset_id"], mode="purge", expected_revision=1)
        current = _run(_current_revision(env.db, seeded["asset_id"]))
        assert current == 3

        with pytest.raises(ConflictError) as excinfo:
            _delete(seeded["asset_id"], mode="purge", expected_revision=current)

        assert excinfo.value.code == "E0005"
        row = _row(env.db, seeded["asset_id"])
        assert row["status"] == "deleting"
        assert int(row["revision"]) == 3
        assert _object_status(env.db, seeded["object_id"]) == "deleting"

    def test_restore_sql_refuses_deleting_even_without_route_check(
        self, env: _Env
    ) -> None:
        """绕过路由直调仓储：restore SQL 自己带 ``status <> 'deleting'`` 守卫。"""
        seeded = _run(_seed_asset(env.db))
        _delete(seeded["asset_id"], mode="purge", expected_revision=1)
        current = _run(_current_revision(env.db, seeded["asset_id"]))

        session = SqliteSession(env.db.conn)
        with pytest.raises(ConflictError) as excinfo:
            _run(
                AssetRepository().restore(
                    session,
                    tenant_id=TENANT,
                    asset_id=seeded["asset_id"],
                    expected_revision=current,
                    business_node_id=PROJECT,
                )
            )

        assert excinfo.value.code == "E0005"
        assert excinfo.value.data.reason == "REVISION_CONFLICT"
        row = _row(env.db, seeded["asset_id"])
        assert row["deleted_at"] is not None
        assert row["status"] == "deleting"
        assert int(row["revision"]) == 3


# ---------------------------------------------------------------------------
# 3. soft 只软删，不碰清理标记
# ---------------------------------------------------------------------------


class TestSoftDeleteOnly:
    def test_does_not_touch_cleanup_mark(self, env: _Env) -> None:
        seeded = _run(_seed_asset(env.db))
        view = _delete(seeded["asset_id"], mode="soft", expected_revision=1)

        row = _row(env.db, seeded["asset_id"])
        assert row["deleted_at"] is not None
        assert row["status"] == "deleted"
        # 软删是**可恢复**的动作：对象必须还活着
        assert _object_status(env.db, seeded["object_id"]) == "active"
        assert view.status == "deleted"
        assert view.accepted is False

    def test_soft_twice_conflicts_instead_of_silent_success(self, env: _Env) -> None:
        seeded = _run(_seed_asset(env.db))
        _delete(seeded["asset_id"], mode="soft", expected_revision=1)
        revision = _run(_current_revision(env.db, seeded["asset_id"]))
        with pytest.raises(ConflictError):
            _delete(seeded["asset_id"], mode="soft", expected_revision=revision)


# ---------------------------------------------------------------------------
# 4. restore：deleted_at 清空、status 还原、revision +1
# ---------------------------------------------------------------------------


class TestRestore:
    def test_clears_deleted_at_and_bumps_revision(self, env: _Env) -> None:
        seeded = _run(_seed_asset(env.db))
        session = SqliteSession(env.db.conn)
        _run(
            AssetRepository().soft_delete(
                session, tenant_id=TENANT, asset_id=seeded["asset_id"], expected_revision=1
            )
        )
        env.db.conn.commit()

        view = _delete(seeded["asset_id"], mode="restore", expected_revision=2)

        row = _row(env.db, seeded["asset_id"])
        assert row["deleted_at"] is None
        # 软删前的 status 没有被保存：按设计还原为 ready（仓储 docstring 已写明精度损失）
        assert row["status"] == "ready"
        assert int(row["revision"]) == 3
        assert view.status == "restored"
        # 恢复不动对象：素材回到在用列表，它的文件必须在
        assert _object_status(env.db, seeded["object_id"]) == "active"

    def test_restore_returns_asset_to_list_query(self, env: _Env) -> None:
        """恢复后 ``list_by_library``（``deleted_at IS NULL``）必须能查到它。"""
        seeded = _run(_seed_asset(env.db))
        session = SqliteSession(env.db.conn)
        _run(
            AssetRepository().soft_delete(
                session, tenant_id=TENANT, asset_id=seeded["asset_id"], expected_revision=1
            )
        )
        env.db.conn.commit()
        assert _run(
            AssetRepository().list_by_library(session, tenant_id=TENANT, library_id=LIB)
        ) == []

        _delete(seeded["asset_id"], mode="restore", expected_revision=2)

        listed = _run(
            AssetRepository().list_by_library(session, tenant_id=TENANT, library_id=LIB)
        )
        assert [a.asset_id for a in listed] == [seeded["asset_id"]]

    def test_restore_refuses_when_same_content_exists(self, env: _Env) -> None:
        """同节点已有同内容素材时给 409 + 人话，不能「恢复到一半」或抛 500。"""
        first = _run(_seed_asset(env.db))
        session = SqliteSession(env.db.conn)
        _run(
            AssetRepository().soft_delete(
                session, tenant_id=TENANT, asset_id=first["asset_id"], expected_revision=1
            )
        )
        env.db.conn.commit()
        # 软删之后又上传了同一份内容（不同 asset_id、同 sha256、同**目标**节点）：
        # 查重按「恢复后要去的那颗节点」算，不是按软删前的位置
        _run(_seed_asset(env.db, with_object=False, sha256=SHA, node_id=PROJECT))

        with pytest.raises(ConflictError) as excinfo:
            _delete(first["asset_id"], mode="restore", expected_revision=2)

        assert "重复" in str(excinfo.value.message)
        # 冲突时行必须原样不动（仍是软删）
        assert _row(env.db, first["asset_id"])["deleted_at"] is not None


# ---------------------------------------------------------------------------
# 5. restore 作用在「未软删」素材：409，不是静默成功
# ---------------------------------------------------------------------------


class TestRestoreOnLiveAsset:
    def test_conflicts_instead_of_silent_success(self, env: _Env) -> None:
        seeded = _run(_seed_asset(env.db))
        with pytest.raises(ConflictError):
            _delete(seeded["asset_id"], mode="restore", expected_revision=1)

        row = _row(env.db, seeded["asset_id"])
        # 静默成功会把在用素材的 status 从 pending 改成 ready、revision 推一格
        assert row["status"] == "pending"
        assert int(row["revision"]) == 1


# ---------------------------------------------------------------------------
# 5.5 已标记清理的素材不可恢复
# ---------------------------------------------------------------------------


class TestRestoreAfterPurge:
    def test_purged_asset_cannot_be_restored(self, env: _Env) -> None:
        """``status='deleting'`` 的行恢复要 409。

        ``restore`` 的 SQL 只判 ``deleted_at IS NOT NULL``（`deleting` 的行
        仍满足），所以不挡就会把一条**对象清单已进 GC 队列**的素材恢复成
        ``ready``——用户拿到的是一张指向空对象的裂图。
        """
        seeded = _run(_seed_asset(env.db))
        _delete(seeded["asset_id"], mode="purge", expected_revision=1)
        revision = _run(_current_revision(env.db, seeded["asset_id"]))

        with pytest.raises(ConflictError) as excinfo:
            _delete(seeded["asset_id"], mode="restore", expected_revision=revision)

        assert "无法恢复" in str(excinfo.value.message)
        row = _row(env.db, seeded["asset_id"])
        assert row["deleted_at"] is not None
        assert row["status"] == "deleting"
        # 被拒时对象也不能被「撤回」成 active（清理意图已发出）
        assert _object_status(env.db, seeded["object_id"]) == "deleting"


# ---------------------------------------------------------------------------
# 契约：mode 允许值
# ---------------------------------------------------------------------------


class TestDeletionModeContract:
    def test_mode_accepts_three_values(self) -> None:
        for mode in ("soft", "purge", "restore"):
            assert assets_route.AssetDeletionRequest(mode=mode).mode == mode

    def test_mode_rejects_unknown(self) -> None:
        with pytest.raises(Exception):
            assets_route.AssetDeletionRequest(mode="hard")

    def test_purge_note_has_no_unbacked_promise(self) -> None:
        """note 里不许出现「异步」——全仓没有 asset 清理任务，写了就是假承诺。"""
        import inspect

        src = inspect.getsource(assets_route.request_asset_deletion)
        assert "物理清理在保留期结束后异步执行" not in src
