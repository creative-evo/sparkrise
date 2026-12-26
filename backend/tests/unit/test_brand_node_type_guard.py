"""品牌只能是品牌节点：列表 / 详情 / 写入三侧都必须看 ``node_type_code``。

## 修的是什么

``asset_brand_profile`` 自己不带节点类型，历史实现完全以档案表为准：

- ``list_by_library`` 只查档案表 → 库根 / 项目写过档案就变成「品牌」
- ``get_brand`` 只按 ``brand_id`` 查 → ``GET /brands/<库根>`` 返 200
- ``upsert`` 不校验节点 → 任何节点都能被写成品牌

真实数据里这个缺陷被「库根档案恰好被软删」掩盖着：实测把它的
``deleted_at`` 临时置 NULL，``GET /api/v1/asset/brands`` 立刻返回 2 条，
库根作为一个「假品牌」出现。

## 三个判断点，分工是刻意的

| 位置 | 行为 | 为什么不放在同一处 |
| --- | --- | --- |
| ``list_by_library`` | 子查询 ``asset_business_node``，只留 ``brand`` | 列表是唯一入口，过滤写进 SQL 才能进游标分页 |
| ``BrandProfileRepository.get`` | **不判类型** | `run_executor` 用它读禁用词，加过滤会让 12 个 AI-06 用例静默失配 |
| ``get_brand`` 路由 | 读节点比 ``node_type_code``，非 ``brand`` → 404 | 只有这一个调用方需要「不是品牌就 404」 |

## 这份文件怎么证明（不是「返回 200 就算」）

走**真路由函数 + 真仓储**，SQL 真跑在 stdlib ``sqlite3`` 上，表结构从
``db/ddl-DB-0*.sql`` 转出（见 ``_sqlite_session``）。替身只有本机没有的
框架件：``session_scope`` / ``engine_of`` / ``current_scope``。

**核心回归场景不依赖任何种子数据**：库根档案是**活跃**的
（``deleted_at IS NULL``），这正是线上掩盖缺陷的那一列被还原后的状态。

## 变异验证

| 变异 | 变红的用例 |
| --- | --- |
| 删掉 ``list_by_library`` 里的 ``EXISTS (… node_type_code = :brand_node_type)`` | ``test_library_root_profile_never_listed`` / ``test_project_profile_never_listed`` / ``test_list_ignores_non_brand_node`` |
| 删掉 ``upsert`` 的节点存在性 + 类型校验 | ``test_upsert_on_library_root_is_rejected`` / ``..._on_project_is_rejected`` / ``..._on_missing_node_is_404`` |
| 删掉 ``get_brand`` 的 ``node_type_code`` 比较 | ``test_brand_detail_of_library_root_is_404`` / ``..._of_project_is_404`` |
| 把类型过滤塞进 ``BrandProfileRepository.get`` | ``test_get_stays_type_agnostic`` |
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import Response

from sparkrise.common.contracts.errors import (
    ConflictError,
    ErrorCode,
    NotFoundError,
    ValidationError,
)
from sparkrise.modules.asset.api.routes import brands as brands_route
from sparkrise.modules.asset.infrastructure.persistence.profile_repository import (
    BrandProfileRepository,
)
from tests.unit._sqlite_session import SqliteDB, SqliteSession

TENANT = "tnt_bg"
WS = "ws_bg"
LIB = "lib_bg"

ROOT = "nod_bg_root"
BRAND = "nod_bg_brand"
PROJECT = "nod_bg_project"

TABLES = (
    "asset_business_node",
    "asset_brand_profile",
    "asset_business_hierarchy",
    # `AS-02` 走 ``BusinessNodeRepository.get`` 读节点类型，它的
    # ``profile_kind`` 是三个 EXISTS 现算出来的，会碰到这两张档案表
    "asset_company_profile",
    "asset_product_profile",
    # 66 §1.2（GAP-01）：品牌保存同事务写 brand.sync Outbox 事件
    "asset_outbox_event",
)


class _Scope:
    """``current_scope`` 的桩：只提供 ``resolve_library``/``workspace_of`` 要的字段。"""

    tenant_id = TENANT
    workspace_id = WS
    library_id = LIB

    def require(self, _capability: Any) -> None:
        return None


def _request() -> Any:
    # 幂等键是写接口前置条件；If-Match 不传 = 不做树版本 CAS
    return SimpleNamespace(headers={"idempotency-key": "cmd_bg"}, query_params={})


def _seed_node(
    db: SqliteDB, node_id: str, node_type: str, parent: str | None = None
) -> None:
    now = datetime.now(UTC)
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


def _seed_profile(
    db: SqliteDB, brand_id: str, *, deleted_at: datetime | None = None
) -> None:
    now = datetime.now(UTC)
    db.seed(
        "asset_brand_profile",
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        brand_id=brand_id,
        slogan="让每一杯都有光",
        tone_tags="[]",
        target_audience=None,
        banned_words='{"zh":[],"en":[]}',
        brand_colors="[]",
        font_spec=None,
        logo_rules="{}",
        auth_channels="[]",
        industry=None,
        created_at=now,
        updated_at=now,
        revision=1,
        deleted_at=deleted_at,
    )


@pytest.fixture()
def db(monkeypatch: pytest.MonkeyPatch) -> Any:
    database = SqliteDB(TABLES)
    database.conn.commit()

    @asynccontextmanager
    async def _cm(_engine: Any = None):  # type: ignore[no-untyped-def]
        session = SqliteSession(database.conn)
        try:
            yield session
        except Exception:
            await session.rollback()
            raise

    monkeypatch.setattr(
        brands_route, "session_scope", lambda _engine: _cm(_engine), raising=True
    )
    monkeypatch.setattr(brands_route, "engine_of", lambda _request: None, raising=True)
    monkeypatch.setattr(
        brands_route, "current_scope", lambda _request: _Scope(), raising=True
    )
    yield database
    database.close()


def _list_brand_ids() -> list[str]:
    page = asyncio.run(
        brands_route.list_brands(_request(), library_id=LIB, cursor=None, limit=50)
    )
    return [item.brand_id for item in page.items]


def _get_brand(brand_id: str) -> Any:
    return asyncio.run(brands_route.get_brand(brand_id, _request()))


def _upsert(brand_id: str) -> Any:
    return asyncio.run(
        brands_route.upsert_brand(
            brands_route.BrandUpsertRequest(brand_id=brand_id),
            _request(),
            Response(),
            library_id=LIB,
        )
    )


def _all_profiles(db: SqliteDB) -> int:
    """库里档案行总数——用来证明「不返回」不是因为行不存在。"""
    return db.count("asset_brand_profile", tenant_id=TENANT)


class TestReadSideExcludesNonBrandNodes:
    def test_library_root_profile_never_listed(self, db: SqliteDB) -> None:
        """**核心回归**：库根有活跃档案时，列表里只有品牌节点。

        线上这个缺陷被「库根档案恰好被软删」掩盖；这里把档案设为活跃，
        等价于还原``deleted_at`` 那一刻——过滤没做就会多出一个库根品牌。
        """
        _seed_node(db, ROOT, "library_root")
        _seed_node(db, BRAND, "brand", parent=ROOT)
        _seed_profile(db, ROOT)  # 活跃，不软删
        _seed_profile(db, BRAND)

        assert _all_profiles(db) == 2, "前置：库里确实有两份活跃档案"

        assert _list_brand_ids() == [BRAND]

    def test_project_profile_never_listed(self, db: SqliteDB) -> None:
        """项目节点同理：项目不是品牌。"""
        _seed_node(db, ROOT, "library_root")
        _seed_node(db, BRAND, "brand", parent=ROOT)
        _seed_node(db, PROJECT, "project", parent=BRAND)
        _seed_profile(db, BRAND)
        _seed_profile(db, PROJECT)

        assert _list_brand_ids() == [BRAND]

    def test_brand_node_without_profile_not_listed(self, db: SqliteDB) -> None:
        """反向守卫：只按节点类型过滤会列出「有节点没档案」的半成品。"""
        _seed_node(db, ROOT, "library_root")
        _seed_node(db, BRAND, "brand", parent=ROOT)
        _seed_node(db, "nod_bg_brand2", "brand", parent=ROOT)

        assert _list_brand_ids() == []

    def test_soft_deleted_brand_still_excluded(self, db: SqliteDB) -> None:
        """退役（档案软删）的品牌不返回：`AS-03` 的既有行为不能被改坏。"""
        _seed_node(db, ROOT, "library_root")
        _seed_node(db, BRAND, "brand", parent=ROOT)
        _seed_profile(db, BRAND, deleted_at=datetime.now(UTC))

        assert _list_brand_ids() == []

    def test_brand_detail_of_library_root_is_404(self, db: SqliteDB) -> None:
        """``GET /brands/<库根>`` → 404（修前返 200）。"""
        _seed_node(db, ROOT, "library_root")
        _seed_profile(db, ROOT)

        with pytest.raises(NotFoundError) as exc:
            _get_brand(ROOT)

        assert exc.value.http_status == 404
        assert exc.value.code is ErrorCode.NOT_FOUND

    def test_brand_detail_of_project_is_404(self, db: SqliteDB) -> None:
        _seed_node(db, ROOT, "library_root")
        _seed_node(db, PROJECT, "project", parent=ROOT)
        _seed_profile(db, PROJECT)

        with pytest.raises(NotFoundError):
            _get_brand(PROJECT)

    def test_brand_detail_of_real_brand_is_200(self, db: SqliteDB) -> None:
        """回归守卫：真品牌节点仍能读，不能把接口一并关死。"""
        _seed_node(db, ROOT, "library_root")
        _seed_node(db, BRAND, "brand", parent=ROOT)
        _seed_profile(db, BRAND)

        view = _get_brand(BRAND)

        assert view.brand_id == BRAND
        assert view.slogan == "让每一杯都有光"


class TestWriteSideRejectsNonBrandNodes:
    def test_upsert_on_library_root_is_rejected(self, db: SqliteDB) -> None:
        """库根不能写品牌档案：4xx「品牌档案只能挂在品牌节点上」。"""
        _seed_node(db, ROOT, "library_root")

        with pytest.raises(ValidationError) as exc:
            _upsert(ROOT)

        assert exc.value.http_status == 400
        assert exc.value.code is ErrorCode.INVALID_ARGUMENT
        assert "品牌节点" in exc.value.message
        assert _all_profiles(db) == 0, "被拒的写入不能留下档案行"

    def test_upsert_on_project_is_rejected(self, db: SqliteDB) -> None:
        _seed_node(db, ROOT, "library_root")
        _seed_node(db, PROJECT, "project", parent=ROOT)

        with pytest.raises(ValidationError) as exc:
            _upsert(PROJECT)

        assert exc.value.http_status == 400
        assert _all_profiles(db) == 0

    def test_upsert_on_missing_node_is_404(self, db: SqliteDB) -> None:
        """节点不存在 → 404（MySQL 上原本是外键 1452 → 500）。"""
        with pytest.raises(NotFoundError) as exc:
            _upsert("nod_bg_ghost")

        assert exc.value.http_status == 404
        assert _all_profiles(db) == 0

    def test_upsert_on_brand_node_succeeds(self, db: SqliteDB) -> None:
        """回归守卫：真品牌节点的写入路径完全不受影响（含 DB 原值）。"""
        _seed_node(db, ROOT, "library_root")
        _seed_node(db, BRAND, "brand", parent=ROOT)

        view = _upsert(BRAND)

        assert view.brand_id == BRAND
        assert _all_profiles(db) == 1
        row = db.fetch("asset_brand_profile", tenant_id=TENANT, brand_id=BRAND)
        assert row is not None and row["deleted_at"] is None


class TestErrorPrecedence:
    """类型守卫排在「档案是否已软删」查询**之前**，错误码口径因此变了。

    改前：非品牌节点上那份已软删的档案报 **409**「品牌档案已删除，请先恢复」——
    这句话在引导调用方去恢复一条本就不合法的档案（库根本不该有品牌档案）。
    先判节点类型、改报 **400**「品牌档案只能挂在品牌节点上」，才对得上真实原因。

    真品牌节点的 409 语义（`AS-03` 退役后必须先恢复再写）必须原样保留，
    所以两条都要钉住——**把守卫挪到 ``cur`` 查询之后会让第一条回退成误导文案**。
    """

    def test_non_brand_node_reports_type_error_not_deleted(self, db: SqliteDB) -> None:
        _seed_node(db, ROOT, "library_root")
        _seed_profile(db, ROOT, deleted_at=datetime.now(UTC))

        with pytest.raises(ValidationError) as exc:
            _upsert(ROOT)

        assert exc.value.http_status == 400
        assert exc.value.code is ErrorCode.INVALID_ARGUMENT
        assert "品牌节点" in exc.value.message
        assert "恢复" not in exc.value.message, "不该引导去恢复一条非法档案"

    def test_brand_node_with_retired_profile_still_conflicts(
        self, db: SqliteDB
    ) -> None:
        """`AS-03` 退役过的品牌，重新写档案仍是 409「请先恢复」。"""
        _seed_node(db, ROOT, "library_root")
        _seed_node(db, BRAND, "brand", parent=ROOT)
        _seed_profile(db, BRAND, deleted_at=datetime.now(UTC))

        with pytest.raises(ConflictError) as exc:
            _upsert(BRAND)

        assert exc.value.http_status == 409
        assert exc.value.code is ErrorCode.CONFLICT
        assert "恢复" in exc.value.message


class TestRepositoryGuard:
    """仓储层单测：不经路由也能看到这些约束。"""

    def test_get_stays_type_agnostic(self, db: SqliteDB) -> None:
        """``get`` 按 ``brand_id`` 原样读，**不判节点类型**。

        这是刻意的分工：`AS-02` 要 404，而 `run_executor` 取禁用词只关心
        档案本身。若把类型过滤塞进 ``get``，禁用词读取会跟着变成「查不到」
        （12 个 AI-06 用例会因此变红），是比本缺陷更大的回归。
        """
        _seed_node(db, ROOT, "library_root")
        _seed_profile(db, ROOT)

        async def _read() -> Any:
            return await BrandProfileRepository().get(
                SqliteSession(db.conn), tenant_id=TENANT, brand_id=ROOT
            )

        row = asyncio.run(_read())
        assert row is not None, "`get` 不该替调用方做类型判断"
        assert row["brand_id"] == ROOT

    def test_list_ignores_non_brand_node(self, db: SqliteDB) -> None:
        _seed_node(db, ROOT, "library_root")
        _seed_node(db, BRAND, "brand", parent=ROOT)
        _seed_profile(db, ROOT)
        _seed_profile(db, BRAND)

        async def _read() -> Any:
            return await BrandProfileRepository().list_by_library(
                SqliteSession(db.conn), tenant_id=TENANT, library_id=LIB
            )

        rows, next_cursor = asyncio.run(_read())
        assert [r["brand_id"] for r in rows] == [BRAND]
        assert next_cursor is None
