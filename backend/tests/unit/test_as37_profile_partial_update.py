"""`AS-37` PATCH 是**部分更新**：请求里没出现的列不能被清空（`OBS-1`）。

## 缺陷

`_upsert_profile` 原来用 `fields.get("product_code")` 取值 —— ``dict.get``
分不清「没传这个键」与「传了 null」，两者都返回 ``None``；而仓储的 UPDATE 是
全列覆盖。于是前端只改三个产品级字段，同一行的 ``product_code`` /
``description`` 就被写成 NULL（QA 真浏览器实测：`QA-PRICE-001` 与
`QA 连续保存第2次` 双双消失）。品牌档案同理：只改 ``slogan`` 时
``tone_tags`` / ``industry`` / ``font_spec`` 被清空。

## 修法

按**键是否出现**收集 ``updates``，仓储只把出现的列放进 ``SET``：

| 请求形态 | 期望 |
| --- | --- |
| 键不存在 | 保持原值（本卡核心） |
| 键存在、值为 ``null`` | **显式置空**（保留这个能力，否则清不掉字段） |
| 键存在、有值 | 写入该值 |

JSON 列在 DDL 上是 ``NOT NULL``，所以「显式置空」落成空容器（``[]``/``{}``）。

## 变异验证

| 变异 | 变红 |
| --- | --- |
| 路由改回 ``fields.get(...)``（不传 updates） | 产品/品牌/公司三条核心回归 |
| 仓储忽略 ``updates``（仍全列覆盖） | 同上 |
| 「键存在且为 null」当成忽略 | ``test_explicit_null_clears_field`` |
| 白名单去掉（允许任意列名进 SET） | ``test_unknown_column_rejected_by_repository`` |
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.common.contracts.errors import ValidationError
from sparkrise.modules.asset.api.routes import hierarchy as hierarchy_route
from sparkrise.modules.asset.infrastructure.persistence import (
    profile_repository as profile_repo,
)
from tests.unit._sqlite_session import SqliteDB, SqliteSession

TENANT = "tnt_pu"
WS = "ws_pu"
LIB = "lib_pu"
NODE = "nod_pu"

TABLES = (
    "asset_product_profile",
    "asset_brand_profile",
    "asset_company_profile",
    "asset_business_node",
)


class _Scope:
    tenant_id = TENANT
    workspace_id = WS
    library_id = LIB

    def require(self, _capability: Any) -> None:
        return None


def _request(if_match: str | None = "0") -> Any:
    headers = {} if if_match is None else {"if-match": if_match}
    return SimpleNamespace(headers=headers)


@pytest.fixture()
def db(monkeypatch: pytest.MonkeyPatch) -> Any:
    database = SqliteDB(TABLES)
    database.conn.commit()
    database.seed(
        "asset_business_node",
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        node_id=NODE,
        node_type_code="brand",  # 品牌档案的写前校验要求节点是 brand 类型
        attributes="{}",
        status="active",
        sort_order=0,
        created_at="2026-01-01T00:00:00",
        updated_at="2026-01-01T00:00:00",
        revision=1,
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
        hierarchy_route, "session_scope", lambda _engine: _cm(), raising=True
    )
    monkeypatch.setattr(hierarchy_route, "engine_of", lambda _request: None, raising=True)
    monkeypatch.setattr(
        hierarchy_route, "current_scope", lambda _request: _Scope(), raising=True
    )
    yield database
    database.close()


def _patch(fields: dict[str, Any], *, kind: str, if_match: str = "0") -> Any:
    return asyncio.run(
        hierarchy_route.patch_business_profile(
            NODE,
            hierarchy_route.ProfilePatchRequest(profile_kind=kind, fields=fields),
            _request(if_match),
            library_id=LIB,
        )
    )


def _row(database: SqliteDB, table: str) -> dict[str, Any]:
    """读回一行；JSON 列在 sqlite 里是文本，这里解回 Python 值再断言。"""
    key = "brand_id" if table == "asset_brand_profile" else "node_id"
    row = database.fetch(table, tenant_id=TENANT, **{key: NODE})
    assert row is not None, f"{table} 没有行"
    for col, val in row.items():
        if isinstance(val, str) and val[:1] in "[{":
            try:
                row[col] = json.loads(val)
            except ValueError:
                pass
    return row


class TestProductPartialUpdate:
    def test_untouched_columns_survive(self, db: SqliteDB) -> None:
        """核心回归：先写 product_code/description，再只改三字段 → 两者必须还在。"""
        _patch(
            {
                "product_code": "QA-PRICE-001",
                "description": "QA 连续保存第2次",
                "product_views": {"angle": ["早餐"]},
            },
            kind="product",
        )
        _patch(
            {
                "product_views": {"angle": ["晚餐"]},
                "price_amount": "29.9",
                "currency": "CNY",
                "scenes": ["办公室"],
            },
            kind="product",
            if_match="1",
        )

        row = _row(db, "asset_product_profile")
        assert row["product_code"] == "QA-PRICE-001", "没传 product_code 却被清空了"
        assert row["description"] == "QA 连续保存第2次", "没传 description 却被清空了"
        assert row["scenes"] == ["办公室"]
        assert row["product_views"] == {"angle": ["晚餐"]}
        assert int(row["revision"]) == 2

    def test_explicit_null_clears_field(self, db: SqliteDB) -> None:
        """键存在、值为 null → 显式置空（不是简单忽略 null）。"""
        _patch({"description": "会被清掉", "product_code": "KEEP"}, kind="product")
        _patch({"description": None}, kind="product", if_match="1")

        row = _row(db, "asset_product_profile")
        assert row["description"] is None
        assert row["product_code"] == "KEEP", "置空 description 不该碰 product_code"

    def test_price_not_touched_when_absent(self, db: SqliteDB) -> None:
        """没传价格 → 价格与币种都保持；成对语义不被破坏。"""
        _patch({"price_amount": "88", "currency": "cny"}, kind="product")
        _patch({"description": "只改描述"}, kind="product", if_match="1")

        row = _row(db, "asset_product_profile")
        assert str(row["price_amount"]) == "88" or str(row["price_amount"]) == "88.0"
        assert row["currency"] == "CNY"

    def test_half_pair_still_400(self, db: SqliteDB) -> None:
        """既有契约：只给金额或只给币种 → 400（部分更新不放松这条）。"""
        _patch({"price_amount": "1", "currency": "CNY"}, kind="product")

        with pytest.raises(ValidationError) as exc:
            _patch({"price_amount": "2"}, kind="product", if_match="1")
        assert exc.value.http_status == 400

        with pytest.raises(ValidationError) as exc2:
            _patch({"currency": "USD"}, kind="product", if_match="1")
        assert exc2.value.http_status == 400


class TestBrandPartialUpdate:
    def test_untouched_columns_survive(self, db: SqliteDB) -> None:
        """核心回归：只改 slogan → tone_tags/industry/font_spec 必须还在。"""
        _patch(
            {
                "slogan": "第一版",
                "tone_tags": ["温暖"],
                "industry": "食品",
                "font_spec": "思源黑体",
                "banned_words": {"zh": ["最好"], "en": []},
            },
            kind="brand",
        )
        _patch({"slogan": "第二版"}, kind="brand", if_match="1")

        row = _row(db, "asset_brand_profile")
        assert row["slogan"] == "第二版"
        assert row["tone_tags"] == ["温暖"], "没传 tone_tags 却被清空了"
        assert row["industry"] == "食品", "没传 industry 却被清空了"
        assert row["font_spec"] == "思源黑体", "没传 font_spec 却被清空了"
        assert row["banned_words"] == {"zh": ["最好"], "en": []}

    def test_json_column_null_becomes_empty_container(self, db: SqliteDB) -> None:
        """JSON 列是 NOT NULL：显式 null 落成 ``[]``（不能写 SQL NULL）。"""
        _patch({"slogan": "S", "tone_tags": ["a"]}, kind="brand")
        _patch({"tone_tags": None}, kind="brand", if_match="1")

        row = _row(db, "asset_brand_profile")
        assert row["tone_tags"] == []
        assert row["slogan"] == "S"


class TestCompanyPartialUpdate:
    def test_untouched_columns_survive(self, db: SqliteDB) -> None:
        _patch(
            {
                "legal_name": "ACME",
                "description": "公司说明",
                "industry": "零售",
                "website": "https://a.example",
            },
            kind="company",
        )
        _patch({"website": "https://b.example"}, kind="company", if_match="1")

        row = _row(db, "asset_company_profile")
        assert row["website"] == "https://b.example"
        assert row["legal_name"] == "ACME", "没传 legal_name 却被清空了"
        assert row["description"] == "公司说明", "没传 description 却被清空了"
        assert row["industry"] == "零售"


class TestInsertPathUnchanged:
    def test_first_write_fills_only_given_columns(self, db: SqliteDB) -> None:
        """首次创建仍按「给了什么就写什么」，缺的列走默认（不是部分更新语义）。"""
        _patch({"product_code": "ONLY-CODE"}, kind="product")

        row = _row(db, "asset_product_profile")
        assert row["product_code"] == "ONLY-CODE"
        assert row["description"] is None
        assert row["selling_points"] == []  # JSON NOT NULL 列的默认


class TestRepositoryGuards:
    def test_unknown_column_rejected_by_repository(self, db: SqliteDB) -> None:
        """列名是拼进 SQL 的，必须白名单——否则一次调用就能写任意列。"""
        session = SqliteSession(db.conn)
        with pytest.raises(ValidationError) as exc:
            asyncio.run(
                profile_repo.ProductProfileRepository().upsert(
                    session,
                    tenant_id=TENANT,
                    workspace_id=WS,
                    library_id=LIB,
                    node_id=NODE,
                    updates={"product_code": "X", "evil_column": 1},
                )
            )
        assert exc.value.http_status == 400

    def test_full_overwrite_callers_unaffected(self, db: SqliteDB) -> None:
        """不传 ``updates`` 时仍是完整覆盖（`AS-02` 等旧调用方语义不变）。"""
        session = SqliteSession(db.conn)
        repo = profile_repo.CompanyProfileRepository()
        asyncio.run(
            repo.upsert(
                session,
                tenant_id=TENANT,
                workspace_id=WS,
                library_id=LIB,
                node_id=NODE,
                legal_name="L1",
                industry="I1",
            )
        )
        # 第二次只给 legal_name：完整覆盖语义 → industry 被写成 None
        asyncio.run(
            repo.upsert(
                session,
                tenant_id=TENANT,
                workspace_id=WS,
                library_id=LIB,
                node_id=NODE,
                legal_name="L2",
            )
        )
        row = _row(db, "asset_company_profile")
        assert row["legal_name"] == "L2"
        assert row["industry"] is None, "updates=None 时应保持旧的完整覆盖语义"

    def test_empty_updates_is_noop(self, db: SqliteDB) -> None:
        """一个列都没要改 → 不发空 SET，也不推进 revision。"""
        session = SqliteSession(db.conn)
        repo = profile_repo.CompanyProfileRepository()
        asyncio.run(
            repo.upsert(
                session,
                tenant_id=TENANT,
                workspace_id=WS,
                library_id=LIB,
                node_id=NODE,
                legal_name="L1",
            )
        )
        result = asyncio.run(
            repo.upsert(
                session,
                tenant_id=TENANT,
                workspace_id=WS,
                library_id=LIB,
                node_id=NODE,
                updates={},
            )
        )
        assert result["revision"] == 1, "空更新不该推进 revision"
        assert _row(db, "asset_company_profile")["legal_name"] == "L1"
