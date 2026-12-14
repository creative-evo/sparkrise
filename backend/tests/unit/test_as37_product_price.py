"""`AS-37` 产品资料的**价格/币种**能真正落到 ``asset_product_profile``。

## 修的是什么

``26:4409``（DBT-083）把「产品价格 / 优惠信息」设计在产品级档案上
（``price_amount DECIMAL(18,6)`` + ``currency CHAR(3)``，成对非空）。
``ProductProfileRepository.upsert`` 一直是支持这两个参数的，但路由层
``_upsert_profile`` 的 product 分支**没把它们传下去**——于是价格从 `AS-37`
永远写不进库，前端加字段也存不住。前端配合时才发现，属于静默丢数据。

## 这份文件怎么证明（不是「返回 200 就算」）

走**真代码**：真路由函数 ``patch_business_profile`` → 真 ``_upsert_profile``
→ 真 ``ProductProfileRepository``，SQL 真跑在 stdlib ``sqlite3`` 上
（表结构从 ``db/ddl-DB-0*.sql`` 转出，列名写错直接 ``no such column``）。
替身只有本机没有的三处框架件：``session_scope`` / ``engine_of`` /
``current_scope``。``workspace_of`` / ``resolve_library`` 用真实现。

## 每条断言都做过变异验证

| 变异 | 变红的用例 |
| --- | --- |
| 删掉 product 分支的 ``price_amount=price_amount`` | ``test_price_and_currency_land_in_db``、``test_price_can_be_updated`` |
| 删掉 ``currency=fields.get("currency")`` | 同上 |
| 去掉 ``Decimal(...)`` 转换，直接传字符串 | ``test_price_and_currency_land_in_db``（仓储拿 str 与 0 比较会 TypeError → 500） |
| 去掉 ``except InvalidOperation`` | ``test_non_numeric_price_is_400_not_500`` |

## 顺带守住 AS-37 另外两个 profile_kind

``_upsert_profile`` 是三个 kind 共用的分派点，改 product 分支时最容易误伤
邻居。``TestExistingFieldsUnchanged`` 因此也覆盖 brand 分支的三种状态：
节点是 ``brand`` → 正常 upsert；节点是别的类型 → 400；节点不存在 → 404
（后两条来自 ``BrandProfileRepository.upsert`` 的写前校验，三条互为差分）。

**不要**给 ``_load_profile`` 加节点类型过滤：它同时服务 `AS-37` GET 与
``patch_business_profile`` 的写后回读，加了会一次改掉两个返回口径。
"""

from __future__ import annotations

import asyncio
import inspect
from contextlib import asynccontextmanager
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.common.contracts.errors import (
    ErrorCode,
    NotFoundError,
    RevisionMismatchError,
    ValidationError,
)
from sparkrise.modules.asset.api.routes import hierarchy as hierarchy_route
from sparkrise.modules.asset.infrastructure.persistence.profile_repository import (
    ProductProfileRepository,
)
from tests.unit._sqlite_session import SqliteDB, SqliteSession

TENANT = "tnt_pp"
WS = "ws_pp"
LIB = "lib_pp"
NODE = "nod_pp"

TABLES = ("asset_product_profile", "asset_brand_profile", "asset_business_node")


class _Scope:
    """``current_scope`` 的桩：只提供 ``resolve_library``/``workspace_of`` 要的字段。"""

    tenant_id = TENANT
    workspace_id = WS
    library_id = LIB

    def require(self, _capability: Any) -> None:
        return None


def _request(if_match: str | None = "0") -> Any:
    """构造带 ``If-Match`` 的请求。

    默认 ``"0"`` = 「我确认这是新建」：首次写入时行还不存在，只有 0 能过
    乐观锁比对（见 ``_assert_profile_revision`` 的说明）。改已有资料时要传
    它的当前 revision。
    """
    headers = {} if if_match is None else {"if-match": if_match}
    return SimpleNamespace(headers=headers)


@pytest.fixture()
def db(monkeypatch: pytest.MonkeyPatch) -> Any:
    database = SqliteDB(TABLES)
    database.conn.commit()

    @asynccontextmanager
    async def _cm():  # type: ignore[no-untyped-def]
        session = SqliteSession(database.conn)
        database.sessions.append(session)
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


def _patch(
    fields: dict[str, Any], *, kind: str = "product", if_match: str | None = "0"
) -> Any:
    """走真路由函数执行 ``PATCH``（异常原样抛出，由用例断言状态）。

    ``library_id`` 必须显式传：直调函数时形参默认值是 FastAPI 的
    ``Query(...)`` 对象，不是 ``None``，不传就会带着它进 SQL 参数。
    """
    return asyncio.run(
        hierarchy_route.patch_business_profile(
            NODE,
            hierarchy_route.ProfilePatchRequest(profile_kind=kind, fields=fields),
            _request(if_match),
            library_id=LIB,
        )
    )


def _seed_node(database: SqliteDB, *, node_type: str) -> None:
    """建一个业务节点（品牌档案的写前校验要求节点类型正确、且节点真实存在）。"""
    database.seed(
        "asset_business_node",
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        node_id=NODE,
        node_type_code=node_type,
        attributes="{}",
        status="active",
        sort_order=0,
        created_at="2026-01-01T00:00:00",
        updated_at="2026-01-01T00:00:00",
        revision=1,
    )


def _row(database: SqliteDB) -> dict[str, Any]:
    """读回库里的产品档案行（走真仓储的 ``get``）。"""

    async def _get() -> Any:
        return await ProductProfileRepository().get(
            SqliteSession(database.conn), tenant_id=TENANT, node_id=NODE
        )

    row = asyncio.run(_get())
    assert row is not None, "产品档案没写进库"
    return row


def _amount_in_db(row: dict[str, Any]) -> str:
    """按 ``DECIMAL(18,6)`` 的标度读回金额（sqlite 的 NUMERIC 不保留尾零）。"""
    return str(Decimal(str(row["price_amount"])).quantize(Decimal("0.000001")))


def _amount_bound_to_sql(database: SqliteDB) -> str:
    """取**实际绑定进 SQL 参数**的金额文本。

    为什么不能读回：sqlite 的 ``NUMERIC`` 落到 ``REAL``（double），只有约
    16 位有效数字，``999999999999.999999`` 存进去再读出来会变成 ``1e12`` 的
    近似值。而 MySQL 的 ``DECIMAL(18,6)`` 是定点、精确存 18 位。所以幅值上限
    这类用例断言在「绑定给驱动的值」这一层，与真库收到的字节一致。
    """
    for session in reversed(database.sessions):
        for _sql, params in reversed(session.executed):
            if "price" in params:
                return str(params["price"])
    raise AssertionError("没有发出带 price 的 SQL")


class TestPriceWrite:
    def test_price_and_currency_land_in_db(self, db: SqliteDB) -> None:
        """``'29.9'`` + ``'cny'`` → 库里 ``29.900000`` / ``'CNY'``（大写规范化）。"""
        view = _patch({"price_amount": "29.9", "currency": "cny"})

        row = _row(db)
        assert _amount_in_db(row) == "29.900000"
        assert row["currency"] == "CNY", "币种没按 ISO 4217 大写规范化"
        # 响应里也要带着（前端加完字段要能读回来）
        assert str(view.fields["price_amount"]) == "29.9"
        assert view.fields["currency"] == "CNY"

    def test_price_can_be_updated(self, db: SqliteDB) -> None:
        """已有档案改价走 UPDATE 分支——两条 SQL 都要带金额列。"""
        _patch({"price_amount": "29.9", "currency": "CNY"})
        # 改已有资料必须带它当前的 revision（第一次写成功后是 1）
        _patch({"price_amount": "88", "currency": "usd"}, if_match="1")

        row = _row(db)
        assert _amount_in_db(row) == "88.000000"
        assert row["currency"] == "USD"
        assert int(row["revision"]) == 2

    def test_numeric_input_accepted(self, db: SqliteDB) -> None:
        """JSON 里金额也可能是数字（``29.9`` 不是字符串），同样要能落库。"""
        _patch({"price_amount": 29.9, "currency": "CNY"})

        assert _amount_in_db(_row(db)) == "29.900000"

    def test_no_price_keeps_columns_null(self, db: SqliteDB) -> None:
        """不给价格时不写币种——``(price_amount IS NULL) = (currency IS NULL)``。"""
        _patch({"description": "无价格产品"})

        row = _row(db)
        assert row["price_amount"] is None
        assert row["currency"] is None


class TestPriceErrors:
    def test_amount_without_currency_is_400(self, db: SqliteDB) -> None:
        """只有金额没有币种 → 4xx 业务错误（仓储的成对校验），不是 500。"""
        with pytest.raises(ValidationError) as exc:
            _patch({"price_amount": "29.9"})

        assert exc.value.http_status == 400
        assert exc.value.code is ErrorCode.INVALID_ARGUMENT
        assert db.count("asset_product_profile", tenant_id=TENANT) == 0

    def test_currency_without_amount_is_400(self, db: SqliteDB) -> None:
        with pytest.raises(ValidationError) as exc:
            _patch({"currency": "CNY"})

        assert exc.value.http_status == 400
        assert db.count("asset_product_profile", tenant_id=TENANT) == 0

    def test_bad_currency_code_is_400(self, db: SqliteDB) -> None:
        """``currency`` 非 3 位 ISO 4217 → 4xx。"""
        with pytest.raises(ValidationError) as exc:
            _patch({"price_amount": "1", "currency": "RMB1"})

        assert exc.value.http_status == 400

    def test_non_numeric_price_is_400_not_500(self, db: SqliteDB) -> None:
        """``'abc'`` → 4xx。裸 ``InvalidOperation`` 会冒成 500，这里是业务错误。"""
        with pytest.raises(ValidationError) as exc:
            _patch({"price_amount": "abc", "currency": "CNY"})

        assert exc.value.http_status == 400
        assert "价格" in exc.value.message
        assert db.count("asset_product_profile", tenant_id=TENANT) == 0

    def test_nan_price_is_400_not_500(self, db: SqliteDB) -> None:
        """``'nan'`` 能被 ``Decimal`` 解析成功，但 DECIMAL 列存不了 → 必须提前挡。"""
        with pytest.raises(ValidationError) as exc:
            _patch({"price_amount": "nan", "currency": "CNY"})

        assert exc.value.http_status == 400
        assert db.count("asset_product_profile", tenant_id=TENANT) == 0

    def test_negative_price_is_400(self, db: SqliteDB) -> None:
        with pytest.raises(ValidationError) as exc:
            _patch({"price_amount": "-1", "currency": "CNY"})

        assert exc.value.http_status == 400


class TestPriceRange:
    """``DECIMAL(18,6)`` 的幅值上界（`BUG-001`）。

    ## 为什么单测必须显式守这条

    sqlite 的 ``NUMERIC`` 没有精度上限，``1e12`` 在本 harness 里能存进去，
    所以「超限 → 500」这个**真实**故障在单测里**复现不出来**。反过来，
    这些用例断言的是**应用层的守卫**：一旦守卫被删，它们会以「居然 200、
    档案写进去了」变红——而不是等真库回一个 500。

    真库实测（team-lead）：``999999999999.999999`` → 200 且精确落库；
    ``1e12`` / ``1e13`` / ``1e400`` → 原本 500 ``E0006``。

    **变异口径**：删掉 ``abs(price_amount) >= 1e12`` 那行，变红的是三条**正值**
    超限用例；``-1e13`` 仍会红不了——它被仓储的 ``price_amount < 0`` 兜住了。
    所以「负值也 400」不能当作幅值守卫的证据（对照组的失败来自另一个前提）。
    """

    @pytest.mark.parametrize("value", ["1000000000000", "1e13", "1e400", "-1e13"])
    def test_overflow_is_400_not_500(self, db: SqliteDB, value: str) -> None:
        """整数部分超过 12 位 → 400（**不是** 500），且一行都不写。"""
        with pytest.raises(ValidationError) as exc:
            _patch({"price_amount": value, "currency": "CNY"})

        assert exc.value.http_status == 400
        assert exc.value.code is ErrorCode.INVALID_ARGUMENT
        assert db.count("asset_product_profile", tenant_id=TENANT) == 0

    def test_exact_upper_bound_still_accepted(self, db: SqliteDB) -> None:
        """``999999999999.999999`` 是精确上限，**必须**仍然通过且原值送达 SQL。"""
        _patch({"price_amount": "999999999999.999999", "currency": "CNY"})

        assert _amount_bound_to_sql(db) == "999999999999.999999"
        assert db.count("asset_product_profile", tenant_id=TENANT) == 1


class TestExistingFieldsUnchanged:
    def test_selling_points_views_scenes_still_written(self, db: SqliteDB) -> None:
        """回归守卫：加价格字段不能改坏原有字段。"""
        _patch(
            {
                "selling_points": ["低糖", "冷萃"],
                "product_views": {"angles": ["早餐"]},
                "scenes": ["早餐", "办公室"],
                "claims_evidence": [{"claim": "低糖", "status": "pending"}],
                "product_code": "SKU-1",
                "description": "冷萃咖啡",
                "price_amount": "29.9",
                "currency": "CNY",
            }
        )

        row = _row(db)
        assert row["selling_points"] == ["低糖", "冷萃"]
        assert row["product_views"] == {"angles": ["早餐"]}
        assert row["scenes"] == ["早餐", "办公室"]
        assert row["claims_evidence"] == [{"claim": "低糖", "status": "pending"}]
        assert row["product_code"] == "SKU-1"
        assert row["description"] == "冷萃咖啡"

    def test_unknown_keys_ignored(self, db: SqliteDB) -> None:
        """``fields`` 里多余的键仍按原约定静默忽略（不改成严格拒绝）。"""
        view = _patch({"price_amount": "29.9", "currency": "CNY", "nonsense": 1})

        assert "nonsense" not in view.fields

    def test_brand_branch_unaffected(self, db: SqliteDB) -> None:
        """品牌分支不受本次改动影响：仍能正常 upsert。"""
        # 品牌档案挂在 ``node_type_code='brand'`` 的节点上（DDL 原文），
        # 先建节点再写档案，才不依赖「写品牌不校验节点类型」这种巧合。
        _seed_node(db, node_type="brand")

        view = _patch({"slogan": "把复杂留给自己", "industry": "食品"}, kind="brand")

        assert view.profile_kind == "brand"
        assert view.fields["slogan"] == "把复杂留给自己"
        assert db.count("asset_brand_profile", tenant_id=TENANT) == 1

    def test_brand_branch_rejects_non_brand_node(self, db: SqliteDB) -> None:
        """节点类型不是 brand → 4xx（仓储的写前校验），不是 500。"""
        _seed_node(db, node_type="project")

        with pytest.raises(ValidationError) as exc:
            _patch({"slogan": "x"}, kind="brand")

        assert exc.value.http_status == 400
        assert db.count("asset_brand_profile", tenant_id=TENANT) == 0

    def test_brand_branch_missing_node_is_404(self, db: SqliteDB) -> None:
        """节点不存在 → 404。"""
        with pytest.raises(NotFoundError) as exc:
            _patch({"slogan": "x"}, kind="brand")

        assert exc.value.http_status == 404
        assert db.count("asset_brand_profile", tenant_id=TENANT) == 0


class TestIfMatch:
    """`AS-37` PATCH 的乐观锁（``31`` §15）。

    ## 修的是什么

    原来 ``patch_business_profile`` 调了 ``if_match_revision(request)`` 却
    **把返回值丢掉**：不带头会 428，带任意整数（如 ``If-Match: 999``）照样
    200 并写入。等于没有并发保护，两个人同时编辑会互相覆盖。

    ## 语义

    - 头缺失 → 428（既有行为，不变）
    - 值 = 当前 ``revision`` → 放行，``revision + 1``
    - 值 ≠ 当前 ``revision``（过旧或超前）→ 409 ``E0009``，**不写库**
    - 行不存在 + ``If-Match: 0`` → 视为新建
    - 行不存在 + 非 0 → 409（客户端以为在改一个不存在的版本）
    """

    def test_create_with_zero_is_allowed(self, db: SqliteDB) -> None:
        """首写：行不存在，``If-Match: 0`` → 新建成功。"""
        view = _patch({"description": "首写"}, if_match="0")

        assert view.revision == 1
        assert db.count("asset_product_profile", tenant_id=TENANT) == 1

    def test_create_with_non_zero_is_conflict(self, db: SqliteDB) -> None:
        """行不存在却传 ``If-Match: 5`` → 409，且**不**顺手建一条。"""
        with pytest.raises(RevisionMismatchError) as exc:
            _patch({"description": "我要改第 5 版"}, if_match="5")

        assert exc.value.http_status == 409
        assert db.count("asset_product_profile", tenant_id=TENANT) == 0

    def test_matching_revision_bumps_to_next(self, db: SqliteDB) -> None:
        """``If-Match`` = 当前 revision → 200，revision +1。"""
        _patch({"price_amount": "1", "currency": "CNY"})
        view = _patch({"price_amount": "2", "currency": "CNY"}, if_match="1")

        assert view.revision == 2
        assert int(_row(db)["revision"]) == 2

    @pytest.mark.parametrize("expected", ["0", "2", "99"])
    def test_mismatched_revision_is_409_and_writes_nothing(
        self, db: SqliteDB, expected: str
    ) -> None:
        """过旧（0/2）与超前（99）都 409，且库内数据**一字未改**。"""
        _patch({"price_amount": "29.9", "currency": "CNY"})

        with pytest.raises(RevisionMismatchError) as exc:
            _patch({"price_amount": "1", "currency": "usd"}, if_match=expected)
        assert exc.value.http_status == 409

        after = _row(db)
        assert _amount_in_db(after) == "29.900000"
        assert after["currency"] == "CNY"
        assert int(after["revision"]) == 1, "冲突请求不该推进 revision"

    def test_missing_header_is_428(self, db: SqliteDB) -> None:
        """不带 ``If-Match`` → 428（既有行为，本次改动不碰）。"""
        with pytest.raises(ValidationError) as exc:
            _patch({"description": "x"}, if_match=None)

        assert exc.value.http_status == 428
        assert db.count("asset_product_profile", tenant_id=TENANT) == 0

    def test_non_integer_header_is_400(self, db: SqliteDB) -> None:
        with pytest.raises(ValidationError) as exc:
            _patch({"description": "x"}, if_match="abc")

        assert exc.value.http_status == 400

    def test_etag_quoted_revision_accepted(self, db: SqliteDB) -> None:
        """标准 ETag 写法 ``If-Match: "1"`` 也要能用（``_parse_revision`` 已支持）。"""
        _patch({"price_amount": "1", "currency": "CNY"})
        view = _patch({"price_amount": "2", "currency": "CNY"}, if_match='"1"')

        assert view.revision == 2

    def test_get_does_not_require_if_match(self, db: SqliteDB) -> None:
        """回归：GET 只读，不该被卷进乐观锁。"""
        _patch({"price_amount": "29.9", "currency": "CNY"})

        view = asyncio.run(
            hierarchy_route.get_business_profile(NODE, _request(None), "product")
        )
        assert view.fields["currency"] == "CNY"

    def test_brand_kind_uses_brand_id_column(self, db: SqliteDB) -> None:
        """品牌档案的定位列是 ``brand_id`` 而不是 ``node_id``，别拼错表/列。"""
        _seed_node(db, node_type="brand")
        _patch({"slogan": "第一版"}, kind="brand")

        view = _patch({"slogan": "第二版"}, kind="brand", if_match="1")
        assert view.revision == 2
        assert view.fields["slogan"] == "第二版"

    def test_revision_check_holds_a_row_lock(self) -> None:
        """结构性守卫：比对必须在**锁行**之后。

        「读一下比对一下」在单连接的 sqlite 测试里行为完全一样，去掉锁任何
        功能用例都不会红——但线上就退化成无并发保护。所以这里把「用了
        ``lock_row``」本身钉住，删锁会红在这一条上（而不是悄悄上线）。
        """
        src = inspect.getsource(hierarchy_route._assert_profile_revision)
        assert "lock_row(" in src, "If-Match 比对退化成了无锁读"
        # 路由层不写裸 SQL：锁行统一走 db_cas（``text(`` 一出现就是自己拼了 SQL）
        assert "text(" not in src, "路由层不该自己拼 FOR UPDATE，用 db_cas.lock_row"
