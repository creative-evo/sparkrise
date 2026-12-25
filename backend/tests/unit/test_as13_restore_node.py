"""`AS-13` 恢复必须**指定归属项目**（`mode=restore` + `business_node_id`）。

## 修的是什么

`restore()` 的 UPDATE 原来只写 ``deleted_at/status/updated_at/revision``，
**不动** ``business_node_id``。而软删并不冻结原归属，于是恢复是「放回原位」：
挂在库根上的软删素材一恢复就回到库根——素材明明在库里，任何项目节点下都
看不到它，「项目里的素材数」于是长期对不上（库里就残留过这样一条）。

裁决：恢复时**强制重新指定**归属项目，从根上避免「恢复后数量又不对」。

## 这份文件怎么证明

走**真路由函数** ``request_asset_deletion`` → 真 ``AssetRepository`` →
真 ``BusinessNodeRepository``，SQL 真跑在 stdlib ``sqlite3`` 上
（表结构从 ``db/ddl-DB-0*.sql`` 转出，列名写错直接 ``no such column``）。
替身只有本机没有的框架件：``session_scope`` / ``engine_of`` /
``current_scope`` / ``idempotency_key``。

## 变异验证

| 变异 | 变红的用例 |
| --- | --- |
| 删掉 UPDATE 里的 ``business_node_id = :node`` | ``test_restores_to_the_chosen_project``（归属仍是库根） |
| 删掉「restore 必须带 business_node_id」的校验 | ``test_missing_business_node_id_is_400`` |
| 删掉 ``node_type_code == 'project'`` 校验 | ``test_brand_node_is_rejected`` |
| 把查重从目标节点改回 ``asset.business_node_id`` | ``test_target_already_has_same_content_is_409`` |
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from sparkrise.modules.asset.api.routes import assets as assets_route
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    AssetRepository,
    AssetVersionRepository,
    ObjectManifestRepository,
)
from tests.unit._sqlite_session import SqliteDB, SqliteSession

TENANT = "tnt_rn"
WS = "ws_rn"
LIB = "lib_rn"
ROOT = "nod_rn_root"  # 库根：软删素材原本就挂在这里（真实残留的形态）
PROJECT = "nod_rn_project"
BRAND = "nod_rn_brand"
SHA = bytes(range(32))

TABLES = (
    "asset_asset",
    # soft/purge 分支会查活跃引用（AS-13 的 409 前置），purge 还要标清理意图
    "asset_asset_reference",
    "asset_object_manifest",
    "asset_asset_version",
    # 归属节点校验用 BusinessNodeRepository.get，它依赖节点表 + 三张档案表
    # （``profile_kind`` 由三个 EXISTS 现算）
    "asset_business_node",
    "asset_brand_profile",
    "asset_company_profile",
    "asset_product_profile",
    # C1：删除/恢复共用库根锁（asset_library）
    "asset_library",
    # 66 §17.3：purge 标记 deleting 后同事务写「对象 GC」Outbox 事件
    "asset_outbox_event",
)


class _Scope:
    tenant_id = TENANT
    workspace_id = WS
    library_id = LIB

    def require(self, _capability: Any) -> None:
        return None


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


@pytest.fixture()
def db(monkeypatch: pytest.MonkeyPatch) -> Any:
    database = SqliteDB(TABLES)
    # C1：库根锁要求本库在 asset_library 里存在一行
    database.seed(
        "asset_library",
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        library_name="库 rn",
        status="enabled",
        created_at="2026-01-01T00:00:00",
        updated_at="2026-01-01T00:00:00",
        revision=1,
        deleted_at=None,
        active_name=None,
    )
    database.conn.commit()

    @asynccontextmanager
    async def _cm():  # type: ignore[no-untyped-def]
        session = SqliteSession(database.conn)
        try:
            yield session
        except Exception:
            await session.rollback()
            raise

    monkeypatch.setattr(
        assets_route, "session_scope", lambda _engine: _cm(), raising=True
    )
    monkeypatch.setattr(assets_route, "engine_of", lambda _request: None, raising=True)
    monkeypatch.setattr(
        assets_route, "current_scope", lambda _request: _Scope(), raising=True
    )
    monkeypatch.setattr(
        assets_route, "idempotency_key", lambda _req, _cid: None, raising=True
    )
    yield database
    database.close()


def _seed_node(database: SqliteDB, node_id: str, node_type: str) -> None:
    database.seed(
        "asset_business_node",
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        node_id=node_id,
        node_type_code=node_type,
        attributes="{}",
        status="active",
        sort_order=0,
        created_at="2026-01-01T00:00:00",
        updated_at="2026-01-01T00:00:00",
        revision=1,
    )
    database.conn.commit()


async def _seed_trashed(database: SqliteDB, *, node_id: str = ROOT) -> str:
    """建一条**已软删**的素材（挂在库根，模拟真实的残留形态）。"""
    session = SqliteSession(database.conn)
    created = await AssetRepository().create(
        session,
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        asset_type="image",
        file_key=f"asset/{LIB}/{SHA.hex()}.png",
        sha256=SHA,
        uploader="acc_rn",
        business_node_id=node_id,
        size_bytes=2048,
    )
    await AssetRepository().soft_delete(
        session, tenant_id=TENANT, asset_id=created.asset_id, expected_revision=1
    )
    await session.commit()
    return created.asset_id


def _object_status(database: SqliteDB, object_id: str) -> str:
    row = database.fetch("asset_object_manifest", tenant_id=TENANT, object_id=object_id)
    assert row is not None, "对象清单行不见了"
    return str(row["status"])


async def _seed_asset_with_object(
    database: SqliteDB, *, node_id: str = PROJECT, tag: str = "a"
) -> dict[str, Any]:
    """建一条**未删**素材 + 1 个版本 + 1 个 active 对象。

    为什么 soft/purge 的用例需要对象：`purge` 的落地动作是
    `mark_objects_for_cleanup` 把 ``asset_object_manifest.status`` 改成
    ``deleting``。**没有对象行时，purge 和 soft 的行为完全一样**——用例就
    退化成「没崩」，任何分支写错都测不出来。
    """
    session = SqliteSession(database.conn)
    objects = ObjectManifestRepository()
    object_id = await objects.register(
        session,
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        bucket_alias="sparkrise-asset",
        object_key=f"asset/{LIB}/{tag}-{SHA.hex()}.png",
        purpose="asset",
        owner_service="asset",
        size_bytes=2048,
        mime="image/png",
        sha256=SHA,
    )
    created = await AssetRepository().create(
        session,
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        asset_type="image",
        file_key=f"asset/{LIB}/{tag}-{SHA.hex()}.png",
        sha256=SHA,
        uploader="acc_rn",
        business_node_id=node_id,
        size_bytes=2048,
    )
    await AssetVersionRepository().create(
        session,
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        asset_id=created.asset_id,
        file_key=created.file_key,
        sha256=SHA,
        operator="acc_rn",
        object_id=object_id,
        mime="image/png",
        business_node_id=node_id,
        size_bytes=2048,
    )
    await session.commit()
    return {"asset_id": created.asset_id, "object_id": object_id, "revision": 1}


def _restore(asset_id: str, *, business_node_id: str | None, expected_revision: int = 2) -> Any:
    body = assets_route.AssetDeletionRequest(
        mode="restore",
        expected_revision=expected_revision,
        command_id="cmd_rn",
        business_node_id=business_node_id,
    )
    return _run(
        assets_route.request_asset_deletion(
            asset_id=asset_id, body=body, request=None  # type: ignore[arg-type]
        )
    )


def _row(database: SqliteDB, asset_id: str) -> dict[str, Any]:
    row = database.fetch("asset_asset", tenant_id=TENANT, asset_id=asset_id)
    assert row is not None, "素材行不见了"
    return row


class TestRestoreRequiresProject:
    def test_missing_business_node_id_is_400(self, db: SqliteDB) -> None:
        """不指定归属项目 → 400，素材**留在回收站**（不许静默回库根）。"""
        asset_id = _run(_seed_trashed(db))

        with pytest.raises(ValidationError) as exc:
            _restore(asset_id, business_node_id=None)

        assert exc.value.http_status == 400
        assert "归属项目" in exc.value.message
        row = _row(db, asset_id)
        assert row["deleted_at"] is not None, "被拒的恢复不该动 deleted_at"
        assert row["business_node_id"] == ROOT

    def test_brand_node_is_rejected(self, db: SqliteDB) -> None:
        """恢复目标是 brand 节点 → 400（只有 project 能装素材）。"""
        _seed_node(db, BRAND, "brand")
        asset_id = _run(_seed_trashed(db))

        with pytest.raises(ValidationError) as exc:
            _restore(asset_id, business_node_id=BRAND)

        assert exc.value.http_status == 400
        assert "project" in exc.value.message
        assert _row(db, asset_id)["deleted_at"] is not None

    def test_unknown_node_is_404(self, db: SqliteDB) -> None:
        asset_id = _run(_seed_trashed(db))

        with pytest.raises(NotFoundError) as exc:
            _restore(asset_id, business_node_id="nod_rn_ghost")

        assert exc.value.http_status == 404

    def test_other_library_node_is_404(self, db: SqliteDB) -> None:
        """别的库的 project 也不能当目标：``get`` 按 (tenant, library) 定位。

        返回 404 而不是 400/403 —— 跨库节点对本次请求就是「不存在」，
        与上传（AS-10）同一口径；也避免用 403 泄露「那个 id 确实存在」。
        """
        db.seed(
            "asset_business_node",
            tenant_id=TENANT,
            workspace_id=WS,
            library_id="lib_rn_other",
            node_id="nod_rn_foreign",
            node_type_code="project",
            attributes="{}",
            status="active",
            sort_order=0,
            created_at="2026-01-01T00:00:00",
            updated_at="2026-01-01T00:00:00",
            revision=1,
        )
        db.conn.commit()
        asset_id = _run(_seed_trashed(db))

        with pytest.raises(NotFoundError) as exc:
            _restore(asset_id, business_node_id="nod_rn_foreign")

        assert exc.value.http_status == 404
        assert _row(db, asset_id)["deleted_at"] is not None

    def test_deleted_node_is_404(self, db: SqliteDB) -> None:
        """节点的 ``deleted_at`` 非空也算「不在这个库里」——与上传（AS-10）同口径。"""
        _seed_node(db, PROJECT, "project")
        db.conn.execute(
            "UPDATE asset_business_node SET deleted_at = '2026-01-02T00:00:00' "
            "WHERE node_id = ?",
            (PROJECT,),
        )
        db.conn.commit()
        asset_id = _run(_seed_trashed(db))

        with pytest.raises(NotFoundError) as exc:
            _restore(asset_id, business_node_id=PROJECT)

        assert exc.value.http_status == 404


class TestRestoreMovesAsset:
    def test_restores_to_the_chosen_project(self, db: SqliteDB) -> None:
        """合法 project → 200，``business_node_id`` **变成该节点**、``deleted_at`` 变 NULL。

        ## 判别「改归属」的**唯一**一列是 ``business_node_id``

        旧实现（只改状态不改归属）同样会 200、同样把 ``revision`` 加一、同样刷新
        ``updated_at``（``datetime(6)`` 粒度下两版的 ``updated_at`` 甚至可能相同）。
        所以：
        - ``business_node_id == PROJECT`` 是**判据**，删掉 UPDATE 里那句它必红；
        - ``revision`` / ``status`` / ``deleted_at`` 只能作「UPDATE 确实执行了」的
          **辅证**——拿它们当通过条件，旧实现会被 100% 判成已修复。
        """
        _seed_node(db, PROJECT, "project")
        asset_id = _run(_seed_trashed(db))
        assert _row(db, asset_id)["business_node_id"] == ROOT

        view = _restore(asset_id, business_node_id=PROJECT)

        row = _row(db, asset_id)
        assert row["business_node_id"] == PROJECT, "恢复没有改归属，等于回库根"
        # 辅证：仅区分「有/无写入」，**不区分「哪个分支写入」**——
        # 归属正确性由上一条断言负责。写清作用域，才知道能不能拿它当某件事的证据。
        assert row["deleted_at"] is None
        assert row["status"] == "ready"
        assert int(row["revision"]) == 3
        assert view.status == "restored"

    def test_target_already_has_same_content_is_409(self, db: SqliteDB) -> None:
        """目标节点已有同 sha256 的未删素材 → 409，且**仍在回收站**（唯一键 ``uk_asset_03613d0``）。"""
        _seed_node(db, PROJECT, "project")
        asset_id = _run(_seed_trashed(db))

        session = SqliteSession(db.conn)
        _run(
            AssetRepository().create(
                session,
                tenant_id=TENANT,
                workspace_id=WS,
                library_id=LIB,
                asset_type="image",
                file_key=f"asset/{LIB}/other-{SHA.hex()}.png",
                sha256=SHA,
                uploader="acc_rn",
                business_node_id=PROJECT,
                size_bytes=2048,
            )
        )
        db.conn.commit()

        with pytest.raises(ConflictError) as exc:
            _restore(asset_id, business_node_id=PROJECT)

        assert exc.value.http_status == 409
        assert "重复" in exc.value.message
        row = _row(db, asset_id)
        assert row["deleted_at"] is not None
        assert row["business_node_id"] == ROOT, "冲突时不该先搬再报错"


class TestOtherModesUnchanged:
    """回归：``soft`` / ``purge`` 不需要 ``business_node_id``，且**分支各自走对**。

    ## 为什么不能只断言「没崩」

    夹具把三个 mode 依赖的表都声明齐了之后，三个分支在任何 mode 下都能跑通
    ——于是「purge 用例通过」只证明它没崩，不证明它走了 purge。要排除串门，
    每条用例必须断言**该分支独有的副作用**：

    | mode | 独有副作用 |
    | --- | --- |
    | ``soft`` | 素材在回收站 **且对象仍 `active`**（没被标成待清理） |
    | ``purge`` | 素材在回收站 **且对象变 `deleting`** |

    否则 soft 误走 purge 的标记逻辑、或 purge 只做了 soft，两边用例会互相兜底。
    """

    def test_soft_does_not_mark_objects_for_cleanup(self, db: SqliteDB) -> None:
        """soft：素材进回收站，**对象必须还 active**（排除它误走 purge 分支）。"""
        seeded = _run(_seed_asset_with_object(db))

        body = assets_route.AssetDeletionRequest(
            mode="soft", expected_revision=1, command_id="cmd_rn"
        )
        view = _run(
            assets_route.request_asset_deletion(
                asset_id=seeded["asset_id"], body=body, request=None  # type: ignore[arg-type]
            )
        )

        assert view.status == "deleted"
        row = _row(db, seeded["asset_id"])
        assert row["deleted_at"] is not None
        assert row["business_node_id"] == PROJECT, "soft 不该改归属"
        assert _object_status(db, seeded["object_id"]) == "active", (
            "soft 把对象标成待清理了——它走了 purge 才该走的那条路"
        )

    def test_soft_does_not_need_business_node_id(self, db: SqliteDB) -> None:
        """soft 不需要 ``business_node_id``：不传也能跑（只有 restore 需要）。"""
        seeded = _run(_seed_asset_with_object(db, tag="b"))

        body = assets_route.AssetDeletionRequest(
            mode="soft", expected_revision=1, command_id="cmd_rn"
        )
        view = _run(
            assets_route.request_asset_deletion(
                asset_id=seeded["asset_id"], body=body, request=None  # type: ignore[arg-type]
            )
        )

        assert view.status == "deleted"
        assert _row(db, seeded["asset_id"])["deleted_at"] is not None

    def test_purge_marks_objects_and_does_not_move_node(self, db: SqliteDB) -> None:
        """purge：素材在回收站、**对象变 deleting**、归属**不被搬动**。"""
        seeded = _run(_seed_asset_with_object(db, tag="c"))
        # purge 作用在回收站里的行：先软删
        session = SqliteSession(db.conn)
        _run(
            AssetRepository().soft_delete(
                session,
                tenant_id=TENANT,
                asset_id=seeded["asset_id"],
                expected_revision=1,
            )
        )
        db.conn.commit()
        assert _object_status(db, seeded["object_id"]) == "active", "软删阶段不该动对象"

        body = assets_route.AssetDeletionRequest(
            mode="purge", confirm=True, expected_revision=2, command_id="cmd_rn"
        )
        view = _run(
            assets_route.request_asset_deletion(
                asset_id=seeded["asset_id"], body=body, request=None  # type: ignore[arg-type]
            )
        )

        assert view.accepted is True
        row = _row(db, seeded["asset_id"])
        assert row["deleted_at"] is not None
        assert row["business_node_id"] == PROJECT, "purge 是清理意图，不该改归属"
        assert _object_status(db, seeded["object_id"]) == "deleting", (
            "purge 没把对象标成待清理——它只做了 soft"
        )
