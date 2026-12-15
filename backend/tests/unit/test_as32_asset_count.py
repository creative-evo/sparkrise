"""`AS-32`/`AS-33` 的 ``asset_count``：节点**子树内**未删除素材条数（含自身）。

## 修的是什么

前端要显示「品牌下有多少素材」，后端此前没有任何聚合字段：
- 拉全库 ``/asset/assets?limit=200`` 再按 ``business_node_id`` **精确等值**分组；
- 而 AS-11 的 ``business_node_id`` 过滤是**含子树**展开（``_subtree_node_ids``）。

两套口径必然打架（父节点上 0 条、子树 300 条 → 前端显示 0；素材超 200 条还会偏小）。
现在由后端在节点列表/详情上直接给 ``asset_count``，口径与 AS-11 严格一致。

## 契约要求（`31:252` / `26` DBT-079）

- 子树内、``deleted_at IS NULL``、**含自身**；
- **查询期计算，不是表列**（禁止冗余计数列）；
- **AS-32 列表与 AS-33 详情必须同口径**。

## 这份文件怎么证明

真路由函数（``list_business_nodes`` / ``get_business_node`` / ``list_assets``）+
真仓储，SQL 真跑在 stdlib ``sqlite3`` 上（表结构从 ``db/ddl-DB-0*.sql`` 转出）。
树用闭包表行喂出来，与 ``ClosureRepository.add_node`` 写入的形状一致。

## 变异验证

| 变异 | 变红的用例 |
| --- | --- |
| ``_ASSET_COUNT_SQL`` 改成「只算自身、不算子树」 | ``test_brand_counts_subtree_and_self`` / ``test_root_counts_whole_library`` / ``test_matches_as11_subtree_list`` |
| 去掉 ``deleted_at IS NULL`` | ``test_soft_deleted_asset_not_counted`` |
| 去掉第一支（只靠闭包表自引用行） | ``test_own_assets_counted_without_self_closure_row`` |
| 只给 ``get`` 加列、``list_by_parent`` 不加 | ``test_list_and_detail_agree`` |
"""

from __future__ import annotations

import asyncio
import inspect
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.modules.asset.api.routes import assets as assets_route
from sparkrise.modules.asset.api.routes import hierarchy as hierarchy_route
from tests.unit._sqlite_session import SqliteDB, SqliteSession

TENANT = "tnt_ac"
WS = "ws_ac"
LIB = "lib_ac"

ROOT = "nod_ac_root"
BRAND = "nod_ac_brand"
PROJ_A = "nod_ac_proj_a"
PROJ_B = "nod_ac_proj_b"
EMPTY = "nod_ac_empty"

TABLES = (
    "asset_business_node",
    "asset_business_node_closure",
    "asset_business_hierarchy",
    "asset_asset",
    # `_PROFILE_KIND_SQL` 现算 profile_kind 会碰这两张表
    "asset_brand_profile",
    "asset_company_profile",
    "asset_product_profile",
)

#: 闭包表：``(ancestor, descendant, depth)``。含 ``(X,X,0)`` 自引用行，
#: 与 ``ClosureRepository.add_node`` 实际写入的形状一致。
TREE: tuple[tuple[str, str | None, str], ...] = (
    (ROOT, None, "library_root"),
    (BRAND, ROOT, "brand"),
    (PROJ_A, BRAND, "project"),
    (PROJ_B, BRAND, "project"),
    (EMPTY, BRAND, "project"),
)


class _Scope:
    tenant_id = TENANT
    workspace_id = WS
    library_id = LIB

    def require(self, _capability: Any) -> None:
        return None


def _request(headers: dict[str, str] | None = None) -> Any:
    return SimpleNamespace(headers=headers or {})


def _ancestors_of(node_id: str) -> list[tuple[str, int]]:
    """节点自身 + 全部祖先的 (ancestor, depth)，按表里的父子关系现推。"""
    parent = {nid: pid for nid, pid, _ in TREE}
    out: list[tuple[str, int]] = [(node_id, 0)]
    cur, depth = node_id, 0
    while parent.get(cur) is not None:
        cur = parent[cur]  # type: ignore[assignment]
        depth += 1
        out.append((cur, depth))
    return out


def _seed_tree(db: SqliteDB) -> None:
    now = datetime.now(UTC)
    # 层级容器是 `AS-04` 建库时同事务建的（providers.create_library / provisioning），
    # 这里补上同一行，否则读接口只会看到「还没有树」而返回空页。
    db.seed(
        "asset_business_hierarchy",
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        hierarchy_id="hir_ac",
        active_schema_id=None,
        tree_revision=1,
        authz_revision=1,
        status="active",
        max_depth=8,
        max_nodes=10000,
        created_at=now,
        updated_at=now,
        revision=1,
    )
    for node_id, parent, node_type in TREE:
        db.seed(
            "asset_business_node",
            tenant_id=TENANT,
            workspace_id=WS,
            library_id=LIB,
            node_id=node_id,
            parent_node_id=parent,
            node_type_code=node_type,
            display_name=node_id,
            sibling_key=None,
            attributes="{}",
            status="active",
            sort_order=0,
            deleted_at=None,
            created_at=now,
            updated_at=now,
            revision=1,
        )
        for ancestor, depth in _ancestors_of(node_id):
            db.seed(
                "asset_business_node_closure",
                tenant_id=TENANT,
                workspace_id=WS,
                library_id=LIB,
                ancestor_node_id=ancestor,
                descendant_node_id=node_id,
                depth=depth,
                created_at=now,
            )


def _node_of(node_id: str) -> str:
    return node_id


_seq = 0


def _seed_asset(db: SqliteDB, node_id: str, *, deleted: bool = False) -> str:
    global _seq
    _seq += 1
    asset_id = f"ast_ac_{_seq:03d}"
    now = datetime.now(UTC)
    db.seed(
        "asset_asset",
        tenant_id=TENANT,
        workspace_id=WS,
        asset_id=asset_id,
        library_id=LIB,
        business_node_id=node_id,
        category_id=None,
        asset_type="image",
        file_key=f"k/{asset_id}",
        sha256=b"\x00" * 32,
        size_bytes=1024,
        duration_sec=0,
        tags="[]",
        ai_tags="[]",
        status="ready",
        version=1,
        uploader="acc_ac",
        license=None,
        auth_expire=None,
        channels="[]",
        commercial=1,
        angles_3d="[]",
        project_tags="[]",
        degraded=0,
        error_code=None,
        rights_status="unknown",
        current_version_id=None,
        deleted_at=now if deleted else None,
        created_at=now,
        updated_at=now,
        revision=1,
    )
    return asset_id


@pytest.fixture()
def db(monkeypatch: pytest.MonkeyPatch) -> Any:
    """库根 → brand → {projA(3 条), projB(0 条), empty(0 条)}；brand 自己 1 条。

    另在 projA 上放 1 条**软删**素材（不该被计入）。
    """
    database = SqliteDB(TABLES)
    database.conn.commit()
    _seed_tree(database)
    _seed_asset(database, BRAND)
    for _ in range(3):
        _seed_asset(database, PROJ_A)
    _seed_asset(database, PROJ_A, deleted=True)

    @asynccontextmanager
    async def _cm(_engine: Any = None):  # type: ignore[no-untyped-def]
        session = SqliteSession(database.conn)
        try:
            yield session
        except Exception:
            await session.rollback()
            raise

    for module in (hierarchy_route, assets_route):
        monkeypatch.setattr(
            module, "session_scope", lambda _engine: _cm(_engine), raising=True
        )
        monkeypatch.setattr(module, "engine_of", lambda _r: None, raising=True)
        monkeypatch.setattr(module, "current_scope", lambda _r: _Scope(), raising=True)
    yield database
    database.close()


def _list_counts() -> dict[str, int]:
    page = asyncio.run(
        hierarchy_route.list_business_nodes(
            _request(), library_id=LIB, parent_node_id=None, cursor=None, limit=50
        )
    )
    return {item.node_id: item.asset_count for item in page.items}


def _detail_count(node_id: str) -> int:
    view = asyncio.run(
        hierarchy_route.get_business_node(node_id, _request(), library_id=LIB)
    )
    return view.asset_count


def _as11_count(node_id: str) -> int:
    """AS-11 的条数：走真路由，``business_node_id`` 过滤含子树。"""
    page = asyncio.run(
        assets_route.list_assets(
            _request(),
            # 直接调函数时不带 FastAPI 的默认值，可选参数要逐个显式给 None
            cursor=None,
            library_id=LIB,
            asset_type=None,
            status=None,
            tag=None,
            category_id=None,
            business_node_id=node_id,
            limit=50,
        )
    )
    return len(page.items)


class TestSubtreeSemantics:
    def test_project_counts_own_assets(self, db: SqliteDB) -> None:
        counts = _list_counts()
        assert counts[PROJ_A] == 3, "projA 自己的 3 条（软删那条不计）"
        assert counts[PROJ_B] == 0

    def test_brand_counts_subtree_and_self(self, db: SqliteDB) -> None:
        """brand = 自身 1 条 + projA 3 条 + projB 0 条 = 4。"""
        assert _list_counts()[BRAND] == 4

    def test_root_counts_whole_library(self, db: SqliteDB) -> None:
        assert _list_counts()[ROOT] == 4

    def test_empty_node_is_zero(self, db: SqliteDB) -> None:
        """无素材、无子节点 → 0（不是 None、不是缺字段）。"""
        assert _list_counts()[EMPTY] == 0

    def test_soft_deleted_asset_not_counted(self, db: SqliteDB) -> None:
        """软删素材不进回收站之外的口径：先确认它确实在库里，再断言不计入。"""
        assert db.count("asset_asset", tenant_id=TENANT, business_node_id=PROJ_A) == 4
        assert _list_counts()[PROJ_A] == 3

    def test_own_assets_counted_without_self_closure_row(self, db: SqliteDB) -> None:
        """闭包表缺 ``(X,X,0)`` 自引用行时，**自身**那部分素材仍要算进来。

        闭包表是派生数据，历史节点可能没写自引用行。契约写明「含自身」，
        所以 `_ASSET_COUNT_SQL` 的第一支不能省——只靠闭包表会漏算。
        """
        db.conn.execute(
            'DELETE FROM "asset_business_node_closure" '
            "WHERE ancestor_node_id = ? AND descendant_node_id = ?",
            (PROJ_A, PROJ_A),
        )
        assert _list_counts()[PROJ_A] == 3
        assert _detail_count(PROJ_A) == 3


class TestMissingContainer:
    """库还没建树（或库已被删、会话仍带着旧 workspace）时列表不能 500。

    现象：``GET /api/v1/asset/business-nodes`` 在空库 + 旧 session 里
    ``IntegrityError``（`asset_business_hierarchy` → `asset_library` 外键）。
    修法：读接口只用只读 ``get``，容器缺失就是「这库还没有树」→ 空页。
    """

    def test_no_container_returns_empty_page(self, db: SqliteDB) -> None:
        db.conn.execute('DELETE FROM "asset_business_hierarchy"')
        page = asyncio.run(
            hierarchy_route.list_business_nodes(
                _request(), library_id=LIB, parent_node_id=None, cursor=None, limit=50
            )
        )
        assert page.items == []
        assert page.next_cursor is None

    def test_no_container_writes_nothing(self, db: SqliteDB) -> None:
        """读接口不得为了拿 ``tree_revision`` 偷偷建容器（那正是 500 的成因）。"""
        db.conn.execute('DELETE FROM "asset_business_hierarchy"')
        asyncio.run(
            hierarchy_route.list_business_nodes(
                _request(), library_id=LIB, parent_node_id=None, cursor=None, limit=50
            )
        )
        assert db.count("asset_business_hierarchy", tenant_id=TENANT, library_id=LIB) == 0

    def test_list_read_only_uses_get(self) -> None:
        """源码守卫：列表走 ``hierarchy.get``，不准再用 ``get_or_create``。"""
        src = inspect.getsource(hierarchy_route.list_business_nodes)
        assert "hierarchy.get(" in src
        assert "hierarchy.get_or_create(" not in src


class TestSameSourceOfTruth:
    def test_list_and_detail_agree(self, db: SqliteDB) -> None:
        """契约：AS-32 列表与 AS-33 详情必须同口径。"""
        listed = _list_counts()
        for node_id in listed:
            assert _detail_count(node_id) == listed[node_id], node_id

    def test_matches_as11_subtree_list(self, db: SqliteDB) -> None:
        """契约「与 AS-11 严格一致」的直接守卫：条数 == asset_count。"""
        for node_id, count in _list_counts().items():
            assert _as11_count(node_id) == count, node_id

    def test_created_node_reports_zero(self, db: SqliteDB, monkeypatch: Any) -> None:
        """新建节点返回 0：刚建的节点不可能有素材（外键约束）。"""
        view = asyncio.run(
            hierarchy_route.create_business_node(
                hierarchy_route.BusinessNodeCreateRequest(
                    node_type_code="project",
                    display_name="新项目",
                    parent_node_id=BRAND,
                    expected_tree_revision=1,
                ),
                _request({"idempotency-key": "cmd_ac"}),
                library_id=LIB,
            )
        )
        assert view.asset_count == 0
