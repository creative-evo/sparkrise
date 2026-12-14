"""三个列表接口的**分页形状**与**游标语义**（`UE-env-01`）。

## 为什么要用 sqlite 真跑一遍 SQL

被测的不是「有没有包一层 ``Page``」，而是游标本身对不对：

- 有下一页时 ``next_cursor`` 非空、翻到底时是 ``None``；
- **同一 ``created_at`` 的多行**翻两页不重复不漏（主键消歧生效）。

第一条用内存对象就能假绿——外包一层壳、``next_cursor`` 永远 ``None``，
「有下一页」的断言根本不会被执行到。第二条更是只有真按 SQL 过滤才能发现：
只按 ``created_at`` 做 keyset 时，翻页会把同一时间戳的行切在中间，漏一半。

本仓的单测没有 MySQL（``aiosqlite`` 也没装），所以这里把 route 里**真实的
SQL 文本**放到 stdlib ``sqlite3`` 上执行：命名参数语法（``:name``）两边一致，
``ORDER BY``/``LIMIT``/``WHERE`` 语义也一致。替身 Session 只做三件事——
执行、按列名回转类型、``commit`` 空转。

> 这不是「另写一套查询」。SQL 全部由 route 生成，替身只负责把它喂给真引擎；
> 一旦 route 的谓词写错（比如漏了主键消歧），这里就会真的漏行。
"""

from __future__ import annotations

import sqlite3
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.modules.account.api.routes import billing
from sparkrise.modules.plan.api.routes import contents, plans

#: 列名 → 回转类型。MySQL 驱动会把 DATETIME 读成 ``datetime``、DATE 读成
#: ``date``；sqlite 只会给 str，这里补回同一形状，否则 route 的
#: ``ensure_utc`` 会看到与线上不同的类型。
#:
#: ⚠️ JSON 列**不在此列**：``asyncmy`` + ``text()`` 实测返回 **str**（未解析），
#: sqlite 也返回 str，两者本来就一致。曾经这里对 JSON 列 ``json.loads``
#: 「补形状」，结果替身喂 ``dict``、线上喂 ``str``，``dict(str)`` 的
#: ``ValueError`` 被永久掩埋——真实缺陷：``plan_plan`` 只要有 1 行，
#: ``GET /plan/plans`` 就 500 E0006，而 2500+ 测试全绿。
#: **不要恢复这段**，否则同类缺陷（任何依赖「驱动会解码」的代码）会再次被掩埋。
_DATETIME_COLS = {
    "created_at", "updated_at", "paid_at", "expires_at", "confirmed_at",
}
_DATE_COLS = {"schedule_date", "period_start", "period_end"}
#: 保留变量名只为说明「这些列在 DDL 里是 JSON」：**故意不在此解码**，
#: 让 route 自己经 ``common.jsoncol`` 解，替身才与 asyncmy 行为一致。
_JSON_COLS = {
    "offer_snapshot", "scenes", "selling_points", "content_style",
    "platforms", "knowledge_ids", "custom_fields",
}


def _bind(value: Any) -> Any:
    """把 Python 值转成 sqlite 能比对的文本（与入库格式一致）。"""
    if isinstance(value, datetime):
        aware = value if value.tzinfo else value.replace(tzinfo=UTC)
        return aware.astimezone(UTC).replace(tzinfo=None).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def _decode_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    for key in list(out):
        value = out[key]
        if value is None:
            continue
        if key in _DATETIME_COLS and isinstance(value, str):
            out[key] = datetime.fromisoformat(value)
        elif key in _DATE_COLS and isinstance(value, str):
            out[key] = date.fromisoformat(value)
        # JSON 列**原样保留字符串**（见 _JSON_COLS 注释）：线上就是这么来的
    return out


class _Result:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> "_Result":
        return self

    def all(self) -> list[dict[str, Any]]:
        return self._rows


class _SqliteSession:
    """替身 Session：把 route 生成的 SQL 真的跑在 sqlite 上。"""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    async def execute(self, clause: Any, params: dict[str, Any] | None = None) -> _Result:
        sql = getattr(clause, "text", None) or str(clause)
        bound = {k: _bind(v) for k, v in (params or {}).items()}
        cur = self._conn.execute(sql, bound)
        cols = [d[0] for d in (cur.description or [])]
        return _Result([_decode_row(dict(zip(cols, row))) for row in cur.fetchall()])

    async def commit(self) -> None:
        self._conn.commit()

    async def rollback(self) -> None:
        self._conn.rollback()


def _fake_request(caps: tuple[str, ...], *, tenant_id: str = "t-1") -> Any:
    """够 route 用的最小 Request：``state.auth.actor`` + ``app.state.sr.engine``。"""
    inner = SimpleNamespace(tenant_id=tenant_id, workspace_id="w-1", library_id="lib-1")
    actor = SimpleNamespace(
        actor_id="acc-1", scope=inner, capabilities=list(caps)
    )
    return SimpleNamespace(
        state=SimpleNamespace(auth=SimpleNamespace(actor=actor)),
        app=SimpleNamespace(
            state=SimpleNamespace(sr=SimpleNamespace(engine=object()))
        ),
    )


@pytest.fixture()
def use_sqlite(monkeypatch):
    """把三个 route 用到的 ``session_scope`` 都指向 sqlite 替身。"""
    def wire(conn: sqlite3.Connection) -> None:
        session = _SqliteSession(conn)

        @asynccontextmanager
        async def scope(_engine: Any):
            yield session

        # billing 在函数体里 import（走 common.db 的模块属性）
        monkeypatch.setattr("sparkrise.common.db.session_scope", scope)
        # plan 两个模块在文件顶部 import（打模块属性）
        monkeypatch.setattr(plans, "session_scope", scope)
        monkeypatch.setattr(contents, "session_scope", scope)

    yield wire


async def _collect(call, *, limit: int, pages: int = 20) -> tuple[list[dict], int]:
    """跟着 ``next_cursor`` 翻到底，返回 (全部 items, 页数)。"""
    items: list[dict] = []
    cursor = None
    used = 0
    for _ in range(pages):
        page = await call(limit=limit, cursor=cursor)
        used += 1
        items.extend(page.items)
        cursor = page.next_cursor
        if cursor is None:
            return items, used
    raise AssertionError("游标没有收敛（翻页不终止）")


# ---------------------------------------------------------------------------
# AC-19 充值订单
# ---------------------------------------------------------------------------


def _recharge_db(timestamps: list[str]) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE account_recharge_order ("
        " order_id TEXT PRIMARY KEY, tenant_id TEXT, status TEXT,"
        " cash_amount TEXT, currency TEXT, points INTEGER, offer_snapshot TEXT,"
        " expires_at TEXT, paid_at TEXT, created_at TEXT)"
    )
    for i, ts in enumerate(timestamps, start=1):
        conn.execute(
            "INSERT INTO account_recharge_order VALUES (?,?,?,?,?,?,?,?,?,?)",
            (f"o-{i}", "t-1", "pending", "10.00", "CNY", 100,
             "{}", None, None, ts),
        )
    conn.commit()
    return conn


class TestRechargeOrdersPage:
    async def test_shape_is_page_and_has_no_total(self, use_sqlite) -> None:
        """`31:226` ``Page<RechargeOrderView>``；`31` §1 不给 ``total``。"""
        conn = _recharge_db(["2026-12-01T00:00:00", "2026-12-02T00:00:00"])
        use_sqlite(conn)
        page = await billing.list_recharge_orders(
            _fake_request(("account_manage",)), limit=1, cursor=None
        )
        dumped = page.model_dump()
        assert set(dumped) == {"items", "next_cursor"}, "多余的 total 字段违反 31:11"
        assert len(dumped["items"]) == 1
        assert dumped["next_cursor"], "还有下一页时 next_cursor 必须非空"

    async def test_last_page_cursor_is_none(self, use_sqlite) -> None:
        conn = _recharge_db(["2026-12-01T00:00:00", "2026-12-02T00:00:00"])
        use_sqlite(conn)
        items, pages = await _collect(
            lambda **kw: billing.list_recharge_orders(
                _fake_request(("account_manage",)), **kw
            ),
            limit=1,
        )
        assert pages == 2
        assert [i.order_id for i in items] == ["o-2", "o-1"]

    async def test_same_created_at_does_not_leak_or_repeat(self, use_sqlite) -> None:
        """三笔订单同一 ``created_at``：只按时间戳翻页会漏行，主键消歧才不漏。"""
        ts = "2026-12-01T00:00:00"
        conn = _recharge_db([ts, ts, ts, "2026-12-02T00:00:00"])
        use_sqlite(conn)
        items, _ = await _collect(
            lambda **kw: billing.list_recharge_orders(
                _fake_request(("account_manage",)), **kw
            ),
            limit=1,
        )
        ids = [i.order_id for i in items]
        assert len(ids) == 4, f"漏行或重复：{ids}"
        assert len(set(ids)) == 4

    async def test_cursor_is_bound_to_tenant(self, use_sqlite) -> None:
        """游标绑租户（`31` §1）：拿 A 的游标去翻 B 必须 422，不能静默错页。"""
        conn = _recharge_db(["2026-12-01T00:00:00", "2026-12-02T00:00:00"])
        use_sqlite(conn)
        first = await billing.list_recharge_orders(
            _fake_request(("account_manage",), tenant_id="t-1"), limit=1, cursor=None
        )
        from sparkrise.common.contracts.errors import ValidationError

        with pytest.raises(ValidationError) as exc:
            await billing.list_recharge_orders(
                _fake_request(("account_manage",), tenant_id="t-2"),
                limit=1,
                cursor=first.next_cursor,
            )
        assert exc.value.http_status == 422


# ---------------------------------------------------------------------------
# PL-01 计划
# ---------------------------------------------------------------------------


def _plan_row(i: int, ts: str) -> tuple:
    return (
        f"p-{i}", "launch", "audience", "[]", "[]", "{}", "[]", "month",
        None, None, "draft", None, "CNY", "[]", None, "{}", None, 1,
        None, ts, ts,
    )


def _plans_db(timestamps: list[str]) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE plan_plan ("
        " plan_id TEXT PRIMARY KEY, tenant_id TEXT, product_stage TEXT,"
        " audience TEXT, scenes TEXT, selling_points TEXT, content_style TEXT,"
        " platforms TEXT, plan_period TEXT, period_start TEXT, period_end TEXT,"
        " status TEXT, budget TEXT, pricing_currency TEXT, knowledge_ids TEXT,"
        " brand_constraints TEXT, custom_fields TEXT, workflow_run_id TEXT,"
        " revision INTEGER, confirmed_at TEXT, created_at TEXT, updated_at TEXT,"
        " deleted_at TEXT)"
    )
    for i, ts in enumerate(timestamps, start=1):
        row = _plan_row(i, ts)
        conn.execute(
            "INSERT INTO plan_plan (plan_id, product_stage, audience, scenes,"
            " selling_points, content_style, platforms, plan_period, period_start,"
            " period_end, status, budget, pricing_currency, knowledge_ids,"
            " brand_constraints, custom_fields, workflow_run_id, revision,"
            " confirmed_at, created_at, updated_at, tenant_id, deleted_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 't-1', NULL)",
            row,
        )
    conn.commit()
    return conn


class TestPlansPage:
    async def test_shape_is_page_and_has_no_total(self, use_sqlite) -> None:
        conn = _plans_db(["2026-12-01T00:00:00", "2026-12-02T00:00:00"])
        use_sqlite(conn)
        page = await plans.list_plans(
            _fake_request(("plan_manage",)), limit=1, status=None, cursor=None
        )
        assert set(page.model_dump()) == {"items", "next_cursor"}
        assert page.next_cursor

    async def test_same_created_at_does_not_leak_or_repeat(self, use_sqlite) -> None:
        ts = "2026-12-01T00:00:00"
        conn = _plans_db([ts, ts, ts, "2026-12-02T00:00:00"])
        use_sqlite(conn)
        items, _ = await _collect(
            lambda **kw: plans.list_plans(
                _fake_request(("plan_manage",)), status=None, **kw
            ),
            limit=1,
        )
        ids = [i.plan_id for i in items]
        assert len(ids) == 4, f"漏行或重复：{ids}"
        assert len(set(ids)) == 4

    async def test_changing_filter_resets_cursor(self, use_sqlite) -> None:
        """`31` §1「变过滤重置 cursor」：换 status 还拿旧游标必须 422。"""
        conn = _plans_db(["2026-12-01T00:00:00", "2026-12-02T00:00:00"])
        use_sqlite(conn)
        first = await plans.list_plans(
            _fake_request(("plan_manage",)), limit=1, status=None, cursor=None
        )
        from sparkrise.common.contracts.errors import ValidationError

        with pytest.raises(ValidationError) as exc:
            await plans.list_plans(
                _fake_request(("plan_manage",)), limit=1, status="draft",
                cursor=first.next_cursor,
            )
        assert exc.value.http_status == 422


# ---------------------------------------------------------------------------
# PL-09 内容项
# ---------------------------------------------------------------------------


def _contents_db(rows: list[tuple[str, str]]) -> sqlite3.Connection:
    """``rows`` = ``(content_id, schedule_date)``。"""
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE plan_content_item ("
        " content_id TEXT PRIMARY KEY, tenant_id TEXT, plan_id TEXT,"
        " schedule_date TEXT, content_type TEXT, title TEXT, status TEXT,"
        " current_script_revision_id TEXT, confirmed_script_revision_id TEXT,"
        " requires_reconfirmation INTEGER, revision INTEGER, updated_at TEXT,"
        " deleted_at TEXT)"
    )
    for content_id, sched in rows:
        conn.execute(
            "INSERT INTO plan_content_item VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (content_id, "t-1", "p-1", sched, "video", f"t-{content_id}",
             "draft", None, None, 0, 1, "2026-12-01T00:00:00", None),
        )
    conn.commit()
    return conn


class TestContentItemsPage:
    async def test_shape_is_page_and_has_no_total(self, use_sqlite) -> None:
        conn = _contents_db([("c-1", "2026-12-01"), ("c-2", "2026-12-02")])
        use_sqlite(conn)
        page = await contents.list_content_items(
            _fake_request(("plan_manage",)), plan_id="p-1",
            date_from=None, date_to=None, limit=1, cursor=None,
        )
        assert set(page.model_dump()) == {"items", "next_cursor"}
        assert page.next_cursor

    async def test_last_page_cursor_is_none(self, use_sqlite) -> None:
        conn = _contents_db([("c-1", "2026-12-01"), ("c-2", "2026-12-02")])
        use_sqlite(conn)
        items, pages = await _collect(
            lambda **kw: contents.list_content_items(
                _fake_request(("plan_manage",)), plan_id="p-1",
                date_from=None, date_to=None, **kw
            ),
            limit=1,
        )
        assert pages == 2
        assert [i.content_id for i in items] == ["c-1", "c-2"]

    async def test_same_schedule_date_does_not_leak_or_repeat(self, use_sqlite) -> None:
        """同一天多条内容（真实日历常态）：按 ``schedule_date`` 翻页必须消歧。"""
        conn = _contents_db([
            ("c-1", "2026-12-01"), ("c-2", "2026-12-01"),
            ("c-3", "2026-12-01"), ("c-4", "2026-12-03"),
        ])
        use_sqlite(conn)
        items, _ = await _collect(
            lambda **kw: contents.list_content_items(
                _fake_request(("plan_manage",)), plan_id="p-1",
                date_from=None, date_to=None, **kw
            ),
            limit=1,
        )
        ids = [i.content_id for i in items]
        assert len(ids) == 4, f"漏行或重复：{ids}"
        assert len(set(ids)) == 4

    async def test_changing_date_window_resets_cursor(self, use_sqlite) -> None:
        conn = _contents_db([("c-1", "2026-12-01"), ("c-2", "2026-12-02")])
        use_sqlite(conn)
        first = await contents.list_content_items(
            _fake_request(("plan_manage",)), plan_id="p-1",
            date_from=None, date_to=None, limit=1, cursor=None,
        )
        from sparkrise.common.contracts.errors import ValidationError

        with pytest.raises(ValidationError) as exc:
            await contents.list_content_items(
                _fake_request(("plan_manage",)), plan_id="p-1",
                date_from=date(2026, 12, 1), date_to=None,
                limit=1, cursor=first.next_cursor,
            )
        assert exc.value.http_status == 422
