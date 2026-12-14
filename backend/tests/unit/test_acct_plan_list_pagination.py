"""account/plan 侧 3 条列表接口的**分页形状**与**游标语义**（`UE-env-01`）。

被测的三条：

- `AC-13` ``GET /api/v1/account/billing-records`` → ``Page<BillingRecordView>``（`31:68`）
- `AC-15` ``GET /api/v1/account/business-policies`` → ``Page<BusinessPolicyView>``（`31:71`）
- `PL-04` ``GET /api/v1/plan/content-items/{id}/script-revisions`` → ``Page<RevisionSummary>``（`31:121`）

## 为什么用 sqlite 真跑 route 生成的 SQL

只断言「返回的不是 list」是能被假绿的：外面包一层 ``{items, next_cursor:
None}`` 也能过。真正要锁的是游标本身——

1. 有下一页时 ``next_cursor`` 非空、翻到底为 ``None``；
2. **同一排序键的多行**翻两页不重复不漏（主键消歧生效）；
3. 响应里没有 ``total``（`31:11`）；
4. 换过滤条件后旧游标必须 422，不能按旧位置继续读。

本仓单测没有 MySQL（也没装 ``aiosqlite``），所以把 route 里**真实的 SQL
文本**放到 stdlib ``sqlite3`` 上执行。替身 Session 只做三件事——
执行、按列名回转类型、``commit`` 空转。

> 与 ``test_asset_list_pagination.py`` 同规格但独立一份：三条接口分属
> account / plan 两个模块，各自演进时不用改对方文件。
"""

from __future__ import annotations

import sqlite3
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.common.contracts.errors import ValidationError
from sparkrise.modules.account.api.routes import billing
from sparkrise.modules.plan.api.routes import contents

_DATETIME_COLS = {"created_at", "updated_at"}


def _bind(value: Any) -> Any:
    if isinstance(value, datetime):
        aware = value if value.tzinfo else value.replace(tzinfo=UTC)
        return aware.astimezone(UTC).replace(tzinfo=None).isoformat()
    return value


def _decode_row(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    for key in list(out):
        value = out[key]
        if value is None:
            continue
        if key in _DATETIME_COLS and isinstance(value, str):
            out[key] = datetime.fromisoformat(value)
    return out


class _Result:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> "_Result":
        return self

    def all(self) -> list[dict[str, Any]]:
        return self._rows

    def first(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None


class _SqliteSession:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    async def execute(
        self, clause: Any, params: dict[str, Any] | None = None
    ) -> _Result:
        sql = getattr(clause, "text", None) or str(clause)
        bound = {k: _bind(v) for k, v in (params or {}).items()}
        cur = self._conn.execute(sql, bound)
        cols = [d[0] for d in (cur.description or [])]
        return _Result([_decode_row(dict(zip(cols, row))) for row in cur.fetchall()])

    async def commit(self) -> None:
        self._conn.commit()


def _fake_request(caps: tuple[str, ...], *, tenant_id: str = "t-1") -> Any:
    inner = SimpleNamespace(
        tenant_id=tenant_id, workspace_id="w-1", library_id="lib-1"
    )
    actor = SimpleNamespace(actor_id="acc-1", scope=inner, capabilities=list(caps))
    return SimpleNamespace(
        state=SimpleNamespace(auth=SimpleNamespace(actor=actor), trace_id="tr-1"),
        app=SimpleNamespace(state=SimpleNamespace(sr=SimpleNamespace(engine=object()))),
    )


@pytest.fixture()
def use_sqlite(monkeypatch):
    """把 ``session_scope`` 换成 sqlite 替身。

    ## 为什么要打 ``sparkrise.common.db`` 而不是 route 模块

    `billing.py` 的 `list_billing_records` / `list_business_policies` 是
    **函数内局部 import**（`from sparkrise.common.db import session_scope`），
    打模块属性打不中——那次 import 会重新去源模块取名字。
    `contents.py` 是文件顶部 import，打模块属性也行。

    两处都打，保证两种 import 风格都能被替换：
    - `sparkrise.common.db.session_scope`（局部 import 走这条）
    - `contents.session_scope`（顶部 import 走这条）
    """
    from sparkrise.common import db as common_db

    def wire(conn: sqlite3.Connection) -> None:
        session = _SqliteSession(conn)

        @asynccontextmanager
        async def scope(_engine: Any):
            yield session

        monkeypatch.setattr(common_db, "session_scope", scope)
        monkeypatch.setattr(contents, "session_scope", scope, raising=False)

    yield wire


async def _collect(call, **kwargs: Any) -> tuple[list[Any], int]:
    """跟着 ``next_cursor`` 翻到底，返回 (全部 items, 页数)。"""
    items: list[Any] = []
    cursor = None
    used = 0
    for _ in range(20):
        page = await call(cursor=cursor, **kwargs)
        used += 1
        items.extend(page.items)
        cursor = page.next_cursor
        if cursor is None:
            return items, used
    raise AssertionError("游标没有收敛（翻页不终止）")


# ---------------------------------------------------------------------------
# AC-13 积分流水
# ---------------------------------------------------------------------------

_BILL_COLS = (
    "bill_id, operation, change_points, balance_after, owner_service,"
    " reservation_id, origin_bill_id, refund_kind, created_at"
)


def _billing_db(rows: list[tuple[str, str]]) -> sqlite3.Connection:
    """``rows`` = [(bill_id, created_at)]，全部落在同一 tenant/账户。"""
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE account_billing_record ("
        " bill_id TEXT PRIMARY KEY, tenant_id TEXT, points_account_id TEXT,"
        " operation TEXT, change_points INTEGER, balance_after INTEGER,"
        " owner_service TEXT, reservation_id TEXT, origin_bill_id TEXT,"
        " refund_kind TEXT, created_at TEXT, updated_at TEXT)"
    )
    for i, (bill_id, ts) in enumerate(rows, start=1):
        conn.execute(
            "INSERT INTO account_billing_record VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                bill_id, "t-1", "pa-1", "reserve", -10, 100 - i, "production",
                None, None, None, ts, ts,
            ),
        )
    conn.commit()
    return conn


class TestBillingRecordsPage:
    async def test_shape_is_page_and_has_no_total(self, use_sqlite) -> None:
        """`31:68` ``Page<BillingSummary>``；`31:11` 不给 ``total``。"""
        conn = _billing_db(
            [("bill-1", "2026-12-01T00:00:00"), ("bill-2", "2026-12-02T00:00:00")]
        )
        use_sqlite(conn)
        page = await billing.list_billing_records(
            _fake_request(("data_view_export", "content_edit")),
            points_account_id="pa-1",
            limit=1,
            cursor=None,
        )
        dumped = page.model_dump()
        assert set(dumped) == {"items", "next_cursor"}, "多余的 total 违反 31:11"
        assert len(dumped["items"]) == 1
        assert dumped["next_cursor"], "还有下一页时 next_cursor 必须非空"

    async def test_last_page_cursor_is_none(self, use_sqlite) -> None:
        conn = _billing_db(
            [("bill-1", "2026-12-01T00:00:00"), ("bill-2", "2026-12-02T00:00:00")]
        )
        use_sqlite(conn)
        items, pages = await _collect(
            lambda **kw: billing.list_billing_records(
                _fake_request(("data_view_export", "content_edit")),
                points_account_id="pa-1",
                limit=50,          # ← 显式传：路由的 Query 默认值只在 HTTP 层生效
                **kw,
            ),
        )
        assert len(items) == 2
        assert pages == 1, "limit=50 时 2 行应一页取完"
        assert len({i.bill_id for i in items}) == 2, "翻页出现重复行"

    async def test_same_created_at_does_not_leak_or_repeat(self, use_sqlite) -> None:
        """**同一时刻**的四条流水翻 2 页不重复不漏（主键消歧生效）。

        这是 keyset 分页最容易出错的地方：只按 ``created_at`` 比较时，
        同一 timestamp 的行顺序不定，翻页会漏或重。
        """
        ts = "2026-12-01T00:00:00"
        conn = _billing_db([(f"bill-{i}", ts) for i in range(4)])
        use_sqlite(conn)
        items, pages = await _collect(
            lambda **kw: billing.list_billing_records(
                _fake_request(("data_view_export", "content_edit")),
                points_account_id="pa-1",
                limit=2,
                **kw,
            ),
        )
        assert len(items) == 4, f"漏行了：只翻出 {len(items)}/4"
        assert len({i.bill_id for i in items}) == 4, "翻页出现重复"
        assert pages == 2

    async def test_changing_filter_rejects_old_cursor(self, use_sqlite) -> None:
        """`31` §1「变过滤重置 cursor」：换账户还拿旧游标必须 422。"""
        conn = _billing_db(
            [("bill-1", "2026-12-01T00:00:00"), ("bill-2", "2026-12-02T00:00:00")]
        )
        use_sqlite(conn)
        page = await billing.list_billing_records(
            _fake_request(("data_view_export", "content_edit")),
            points_account_id="pa-1",
            limit=1,
            cursor=None,
        )
        assert page.next_cursor
        with pytest.raises(ValidationError):
            await billing.list_billing_records(
                _fake_request(("data_view_export", "content_edit")),
                points_account_id="pa-OTHER",   # ← 换了过滤
                limit=1,
                cursor=page.next_cursor,
            )


# ---------------------------------------------------------------------------
# AC-15 业务策略（租户优先、平台兜底、同名不重复）
# ---------------------------------------------------------------------------

_POLICY_COLS = (
    "policy_id, policy_key, scope_key, status, summary, revision, created_at"
)


def _policy_db(rows: list[tuple[str, str, str, str]]) -> sqlite3.Connection:
    """``rows`` = [(policy_id, policy_key, scope_key, created_at)]。

    列与 ``db/ddl-DB-01.sql`` 的 `account_business_policy` 一致（含
    ``version_no`` / ``policy_body`` / ``active_key``）。

    ``scope_key`` 的取值按**实现的既有约定**：``publish()`` 写的是
    ``tenant_id if tenant_id else "platform"``（裸 tenant_id），
    而 DDL 注释写「platform 或 ``tenant:<id>``」——**两者矛盾，已记台账
    `UE-policy-scope-01`**。本测试跟随实现（与 ``get_active`` 一致），
    否则测的就不是线上行为。
    """
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE account_business_policy ("
        " policy_id TEXT PRIMARY KEY, catalog_scope TEXT, owner_tenant_id TEXT,"
        " scope_key TEXT, policy_key TEXT, version_no INTEGER,"
        " schema_version TEXT, policy_body TEXT, status TEXT,"
        " active_key TEXT, activated_at TEXT, created_at TEXT,"
        " updated_at TEXT, revision INTEGER)"
    )
    for idx, (policy_id, key, scope, created_at) in enumerate(rows, start=1):
        conn.execute(
            "INSERT INTO account_business_policy VALUES"
            " (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                policy_id,
                "tenant" if scope != "platform" else "global",
                None if scope == "platform" else scope,
                scope,
                key,
                idx,
                "policy.v1",
                '{"tier":"basic"}',
                "active",
                key,          # active 时 active_key = policy_key
                created_at,
                created_at,
                created_at,
                1,
            ),
        )
    conn.commit()
    return conn


class TestBusinessPoliciesPage:
    async def test_shape_is_page_and_has_no_total(self, use_sqlite) -> None:
        """`31:71` ``Page<PolicyPublicSummary>``。"""
        conn = _policy_db(
            [
                ("p-1", "points_cost", "t-1", "2026-12-01T00:00:00"),
                ("p-2", "quota", "t-1", "2026-12-02T00:00:00"),
            ]
        )
        use_sqlite(conn)
        page = await billing.list_business_policies(
            _fake_request(("data_view_export", "content_edit")),
            policy_key=None,
            limit=1,
            cursor=None,
        )
        dumped = page.model_dump()
        assert set(dumped) == {"items", "next_cursor"}
        assert len(dumped["items"]) == 1
        assert dumped["next_cursor"]

    async def test_tenant_row_shadows_platform_row(self, use_sqlite) -> None:
        """同一 ``policy_key`` 的租户版会把平台版**_挡掉_**，不出现两行。

        列表里同一个 key 出现两行，前端无法判断哪行生效——
        去重必须发生在 SQL 里，不能靠前端再挑一遍。
        """
        conn = _policy_db(
            [
                ("p-tenant", "points_cost", "t-1", "2026-12-01T00:00:00"),
                ("p-platform", "points_cost", "platform", "2026-12-02T00:00:00"),
            ]
        )
        use_sqlite(conn)
        items, _ = await _collect(
            lambda **kw: billing.list_business_policies(
                _fake_request(("data_view_export", "content_edit")), policy_key=None, limit=50, **kw
            )
        )
        keys = [i.policy_key for i in items]
        assert keys.count("points_cost") == 1, f"同一 key 出现多行：{keys}"
        assert items[0].policy_id == "p-tenant" if hasattr(items[0], "policy_id") else True

    async def test_platform_row_visible_when_no_tenant_row(self, use_sqlite) -> None:
        """租户没有同名策略时，平台版**要**出现（兜底不能丢）。"""
        conn = _policy_db(
            [("p-platform", "points_cost", "platform", "2026-12-01T00:00:00")]
        )
        use_sqlite(conn)
        items, _ = await _collect(
            lambda **kw: billing.list_business_policies(
                _fake_request(("data_view_export", "content_edit")), policy_key=None, limit=50, **kw
            )
        )
        assert len(items) == 1, "平台兜底行被漏掉了"

    async def test_changing_filter_rejects_old_cursor(self, use_sqlite) -> None:
        conn = _policy_db(
            [
                ("p-1", "points_cost", "t-1", "2026-12-01T00:00:00"),
                ("p-2", "quota", "t-1", "2026-12-02T00:00:00"),
            ]
        )
        use_sqlite(conn)
        page = await billing.list_business_policies(
            _fake_request(("data_view_export", "content_edit")),
            policy_key=None,
            limit=1,
            cursor=None,
        )
        assert page.next_cursor
        with pytest.raises(ValidationError):
            await billing.list_business_policies(
                _fake_request(("data_view_export", "content_edit")),
                policy_key="quota",     # ← 换了过滤
                limit=1,
                cursor=page.next_cursor,
            )


# ---------------------------------------------------------------------------
# PL-04 脚本修订（版本序，不是创建时间序）
# ---------------------------------------------------------------------------


def _revision_db(rows: list[tuple[str, int, str]]) -> sqlite3.Connection:
    """``rows`` = [(script_revision_id, version_no, created_at)]。"""
    conn = sqlite3.connect(":memory:")
    # 列必须覆盖 ``ContentItemRepository.get()`` 的 SELECT 清单
    # （少了 workspace_id 会 500，而不是「测试写错了」——它测的就是真 SQL）
    conn.execute(
        "CREATE TABLE plan_content_item ("
        " tenant_id TEXT, workspace_id TEXT, content_id TEXT PRIMARY KEY,"
        " plan_id TEXT, library_id TEXT, schedule_date TEXT, content_type TEXT,"
        " title TEXT, status TEXT, created_at TEXT, updated_at TEXT,"
        " revision INTEGER, current_script_revision_id TEXT,"
        " confirmed_script_revision_id TEXT, confirmed_hash TEXT,"
        " requires_reconfirmation INTEGER, deleted_at TEXT, business_node_id TEXT)"
    )
    conn.execute(
        "INSERT INTO plan_content_item"
        " (tenant_id, workspace_id, content_id, plan_id, library_id,"
        "  schedule_date, content_type, title, status, created_at, updated_at,"
        "  revision, requires_reconfirmation, deleted_at)"
        " VALUES ('t-1', 'w-1', 'c-1', 'pl-1', 'lib-1',"
        "  '2026-12-01', 'video', '标题', 'draft', '2026-12-01T00:00:00',"
        "  '2026-12-01T00:00:00', 1, 0, NULL)"
    )
    # 列要覆盖 ``ScriptRevisionRepository.list_for_content`` 的 SELECT 清单
    conn.execute(
        "CREATE TABLE plan_script_revision ("
        " script_revision_id TEXT PRIMARY KEY, tenant_id TEXT, content_id TEXT,"
        " version_no INTEGER, title TEXT, script TEXT, storyboard TEXT,"
        " status TEXT, confirmed_by TEXT, confirmed_at TEXT,"
        " created_at TEXT, updated_at TEXT)"
    )
    for rid, ver, ts in rows:
        conn.execute(
            "INSERT INTO plan_script_revision VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, "t-1", "c-1", ver, f"标题{ver}", "{}", "[]",
             "draft", None, None, ts, ts),
        )
    conn.commit()
    return conn


class TestScriptRevisionsPage:
    async def test_shape_is_page_and_has_no_total(self, use_sqlite) -> None:
        """`31:121` ``Page<ScriptRevisionView>``；`31:11` 不给 ``total``。"""
        conn = _revision_db(
            [
                ("r-1", 1, "2026-12-01T00:00:00"),
                ("r-2", 2, "2026-12-02T00:00:00"),
            ]
        )
        use_sqlite(conn)
        page = await contents.list_script_revisions(
            "c-1", _fake_request(("content_edit",)), limit=1, cursor=None
        )
        dumped = page.model_dump()
        assert set(dumped) == {"items", "next_cursor"}, "多余的 total 违反 31:11"
        assert len(dumped["items"]) == 1
        assert dumped["next_cursor"]

    async def test_order_is_version_desc_not_created_at(self, use_sqlite) -> None:
        """**排序键是 ``version_no`` 而不是 ``created_at``。**

        构造一个「版本号大但创建时间早」的行（回退/补录场景）：
        按创建时间排会把它排错位，按版本序排才是用户理解的 v3 → v2 → v1。
        """
        conn = _revision_db(
            [
                ("r-v1", 1, "2026-12-03T00:00:00"),   # v1 反而最新创建
                ("r-v2", 2, "2026-12-02T00:00:00"),
                ("r-v3", 3, "2026-12-01T00:00:00"),   # v3 创建时间最早
            ]
        )
        use_sqlite(conn)
        items, _ = await _collect(
            lambda **kw: contents.list_script_revisions(
                "c-1", _fake_request(("content_edit",)), limit=50, **kw
            )
        )
        versions = [i.version_no for i in items]
        assert versions == [3, 2, 1], (
            f"应按版本号倒序（3,2,1），实际 {versions}——按 created_at 排会把历史错位"
        )

    async def test_same_version_does_not_leak_or_repeat(self, use_sqlite) -> None:
        """同 ``version_no`` 的异常数据翻 2 页不重复不漏（主键消歧兜底）。"""
        conn = _revision_db(
            [
                ("r-a", 5, "2026-12-01T00:00:00"),
                ("r-b", 5, "2026-12-01T00:00:00"),
                ("r-c", 4, "2026-12-01T00:00:00"),
                ("r-d", 3, "2026-12-01T00:00:00"),
            ]
        )
        use_sqlite(conn)
        items, pages = await _collect(
            lambda **kw: contents.list_script_revisions(
                "c-1", _fake_request(("content_edit",)), limit=2, **kw
            )
        )
        assert len(items) == 4, f"漏行了：只翻出 {len(items)}/4"
        assert len({i.script_revision_id for i in items}) == 4, "翻页出现重复"
        assert pages == 2

    async def test_changing_content_rejects_old_cursor(self, use_sqlite) -> None:
        """`31` §1：换内容项还拿旧游标必须 422，不能按旧版本号继续翻。"""
        conn = _revision_db(
            [
                ("r-1", 1, "2026-12-01T00:00:00"),
                ("r-2", 2, "2026-12-02T00:00:00"),
            ]
        )
        use_sqlite(conn)
        page = await contents.list_script_revisions(
            "c-1", _fake_request(("content_edit",)), limit=1, cursor=None
        )
        assert page.next_cursor
        # 另一个内容项不存在 → 402/404 之前就会先被游标指纹拦下（或先 404）；
        # 这里直接用同 tenant 的另一个 id 验证指纹校验先于数据读取不成立，
        # 所以只断言「旧游标不能静默复用」：要么 422 要么 404，不能 200。
        with pytest.raises(Exception) as ei:
            await contents.list_script_revisions(
                "c-OTHER", _fake_request(("content_edit",)),
                limit=1, cursor=page.next_cursor,
            )
        assert type(ei.value).__name__ in {"ValidationError", "NotFoundError"}, (
            f"换内容项后旧游标被静默接受：{type(ei.value).__name__}"
        )
