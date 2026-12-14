"""asset 侧两条列表接口的**分页形状**与**游标语义**（`UE-env-01`）。

被测的两条（`31:80` / `31:109`）：

- `AS-06` ``GET /api/v1/asset/categories`` → ``Page<CategoryView>``
- `AS-25` ``GET /api/v1/asset/artifacts`` → ``Page<ArtifactView>``

## 为什么用 sqlite 真跑一遍 route 生成的 SQL

只断言「返回的不是 list」是能被假绿的：外面包一层 ``{items, next_cursor:
None}`` 也能过。真正要锁的是游标本身——

1. 有下一页时 ``next_cursor`` 非空、翻到底为 ``None``；
2. **同一 ``created_at`` 的多行**翻两页不重复不漏（主键消歧生效）；
3. 响应里没有 ``total``（`31:11`）；
4. 换过滤条件/换租户后旧游标必须 422，不能按旧位置继续读。

本仓单测没有 MySQL（也没装 ``aiosqlite``），所以把 route 里**真实的 SQL
文本**放到 stdlib ``sqlite3`` 上执行：命名参数（``:name``）、
``ORDER BY``/``LIMIT``/行构造器比较（``(a,b) < (x,y)``）语义两边一致。
替身 Session 只做三件事——执行、按列名回转类型、``commit`` 空转。

> 与被测代码同规格的 harness 在 ``test_list_pagination_shape.py`` 里也有一份
> （那边锁 account/plan）。这里独立一份是为了 asset 侧单测可以单独演进，
> 不需要为了加一个用例去改别人正在改的文件。
"""

from __future__ import annotations

import sqlite3
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.common.contracts.errors import ValidationError
from sparkrise.modules.asset.api.routes import artifacts, categories

#: 列名 → 回转类型（与 MySQL 驱动读出的形状对齐）。
_DATETIME_COLS = {"created_at", "updated_at"}
_JSON_COLS: set[str] = set()


def _bind(value: Any) -> Any:
    """把 Python 值转成 sqlite 能比对的文本（与入库格式一致）。"""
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
        elif key in _JSON_COLS and isinstance(value, str):
            import json

            out[key] = json.loads(value)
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
    """替身 Session：把 route 生成的 SQL 真的跑在 sqlite 上。"""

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

    async def rollback(self) -> None:
        self._conn.rollback()


def _fake_request(caps: tuple[str, ...], *, tenant_id: str = "t-1") -> Any:
    """够 route 用的最小 Request：``state.auth.actor`` + ``app.state.sr.engine``。"""
    inner = SimpleNamespace(
        tenant_id=tenant_id, workspace_id="w-1", library_id="lib-1"
    )
    actor = SimpleNamespace(actor_id="acc-1", scope=inner, capabilities=list(caps))
    return SimpleNamespace(
        state=SimpleNamespace(auth=SimpleNamespace(actor=actor)),
        app=SimpleNamespace(state=SimpleNamespace(sr=SimpleNamespace(engine=object()))),
    )


@pytest.fixture()
def use_sqlite(monkeypatch):
    """把两个 route 模块里的 ``session_scope`` 指向 sqlite 替身。

    两个模块都是**文件顶部** import，所以要打模块属性（而不是
    ``sparkrise.common.db.session_scope``）。
    """
    def wire(conn: sqlite3.Connection) -> None:
        session = _SqliteSession(conn)

        @asynccontextmanager
        async def scope(_engine: Any):
            yield session

        monkeypatch.setattr(categories, "session_scope", scope)
        monkeypatch.setattr(artifacts, "session_scope", scope)

    yield wire


async def _collect(call, *, pages: int = 20) -> tuple[list[Any], int]:
    """跟着 ``next_cursor`` 翻到底，返回 (全部 items, 页数)。"""
    items: list[Any] = []
    cursor = None
    used = 0
    for _ in range(pages):
        page = await call(cursor=cursor)
        used += 1
        items.extend(page.items)
        cursor = page.next_cursor
        if cursor is None:
            return items, used
    raise AssertionError("游标没有收敛（翻页不终止）")


# ---------------------------------------------------------------------------
# AS-06 分类
# ---------------------------------------------------------------------------


def _categories_db(timestamps: list[str]) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE asset_category ("
        " category_id TEXT PRIMARY KEY, tenant_id TEXT, library_id TEXT,"
        " parent_id TEXT, parent_scope_key TEXT, name TEXT, type_hint TEXT,"
        " sort_order INTEGER, depth INTEGER, path_revision INTEGER,"
        " business_node_id TEXT, revision INTEGER,"
        " created_at TEXT, updated_at TEXT)"
    )
    for i, ts in enumerate(timestamps, start=1):
        conn.execute(
            "INSERT INTO asset_category VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                f"cat-{i}", "t-1", "lib-1", None, "root", f"分类{i}", None,
                i, 1, 1, "node-1", 1, ts, ts,
            ),
        )
    conn.commit()
    return conn


class TestCategoriesPage:
    async def test_shape_is_page_and_has_no_total(self, use_sqlite) -> None:
        """`31:80` ``Page<CategoryView>``；`31:11` 不给 ``total``。"""
        conn = _categories_db(["2026-12-01T00:00:00", "2026-12-02T00:00:00"])
        use_sqlite(conn)
        page = await categories.list_categories(
            _fake_request(("asset_manage",)),
            library_id=None,
            parent_id=None, cursor=None, limit=1
        )
        dumped = page.model_dump()
        assert set(dumped) == {"items", "next_cursor"}, "多余的 total 字段违反 31:11"
        assert len(dumped["items"]) == 1
        assert dumped["next_cursor"], "还有下一页时 next_cursor 必须非空"
        # 列表项是完整的 CategoryView（`31:80` 的视图名），不是精简视图
        assert "revision" in dumped["items"][0] and "sort_order" in dumped["items"][0]

    async def test_last_page_cursor_is_none(self, use_sqlite) -> None:
        conn = _categories_db(["2026-12-01T00:00:00", "2026-12-02T00:00:00"])
        use_sqlite(conn)
        items, pages = await _collect(
            lambda **kw: categories.list_categories(
                _fake_request(("asset_manage",)),
            library_id=None,
            parent_id=None, limit=1, **kw
            )
        )
        assert pages == 2
        assert [i.category_id for i in items] == ["cat-2", "cat-1"]

    async def test_same_created_at_does_not_leak_or_repeat(self, use_sqlite) -> None:
        """同一秒批量建出的分类：只按时间戳翻页会漏行，主键消歧才不漏。"""
        ts = "2026-12-01T00:00:00"
        conn = _categories_db([ts, ts, ts, "2026-12-02T00:00:00"])
        use_sqlite(conn)
        items, _ = await _collect(
            lambda **kw: categories.list_categories(
                _fake_request(("asset_manage",)),
            library_id=None,
            parent_id=None, limit=1, **kw
            )
        )
        ids = [i.category_id for i in items]
        assert len(ids) == 4, f"漏行或重复：{ids}"
        assert len(set(ids)) == 4

    async def test_changing_parent_resets_cursor(self, use_sqlite) -> None:
        """`31` §1「变过滤重置 cursor」：换层还拿旧游标必须 422。"""
        conn = _categories_db(["2026-12-01T00:00:00", "2026-12-02T00:00:00"])
        use_sqlite(conn)
        first = await categories.list_categories(
            _fake_request(("asset_manage",)),
            library_id=None,
            parent_id=None, cursor=None, limit=1
        )
        with pytest.raises(ValidationError) as exc:
            await categories.list_categories(
                _fake_request(("asset_manage",)),
                library_id=None,
                parent_id="cat-1",
                cursor=first.next_cursor,
                limit=1,
            )
        assert exc.value.http_status == 422

    async def test_cursor_is_bound_to_tenant(self, use_sqlite) -> None:
        """拿 A 租户的游标去翻 B 租户必须 422，不能静默错页。"""
        conn = _categories_db(["2026-12-01T00:00:00", "2026-12-02T00:00:00"])
        use_sqlite(conn)
        first = await categories.list_categories(
            _fake_request(("asset_manage",), tenant_id="t-1"),
            library_id=None,
            parent_id=None,
            cursor=None,
            limit=1,
        )
        with pytest.raises(ValidationError) as exc:
            await categories.list_categories(
                _fake_request(("asset_manage",), tenant_id="t-2"),
                library_id=None,
                parent_id=None,
                cursor=first.next_cursor,
                limit=1,
            )
        assert exc.value.http_status == 422


# ---------------------------------------------------------------------------
# AS-25 产物
# ---------------------------------------------------------------------------


def _artifacts_rows(statuses: list[str], timestamps: list[str]) -> list[tuple]:
    out = []
    for i, (status, ts) in enumerate(zip(statuses, timestamps), start=1):
        out.append(
            (
                f"art-{i}", "t-1", "lib-1", "node-1", None, None, 1, status,
                1 if status == "archived" else 0, f"asset/art-{i}.mp4", None,
                0, None, "production", "run-1", "att-1", None, f"obj-{i}",
                1, ts, ts, None,
            )
        )
    return out


def _artifacts_db(statuses: list[str], timestamps: list[str]) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE asset_artifact ("
        " artifact_id TEXT PRIMARY KEY, tenant_id TEXT, library_id TEXT,"
        " business_node_id TEXT, content_id TEXT, task_id TEXT, version_no INTEGER,"
        " status TEXT, archived INTEGER, file_key TEXT, cover_key TEXT,"
        " ai_label INTEGER, model_version_id TEXT, producer_service TEXT,"
        " producer_run_id TEXT, producer_attempt_id TEXT, edit_version_ref TEXT,"
        " object_id TEXT, revision INTEGER, created_at TEXT, updated_at TEXT,"
        " deleted_at TEXT)"
    )
    for row in _artifacts_rows(statuses, timestamps):
        conn.execute(
            "INSERT INTO asset_artifact VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            row,
        )
    conn.commit()
    return conn


class TestArtifactsPage:
    async def test_shape_is_page_and_has_no_total(self, use_sqlite) -> None:
        """`31:109` ``Page<ArtifactView>``；`31:11` 不给 ``total``。"""
        conn = _artifacts_db(
            ["ready", "ready"], ["2026-12-01T00:00:00", "2026-12-02T00:00:00"]
        )
        use_sqlite(conn)
        page = await artifacts.list_artifacts(
            _fake_request(("asset_manage",)),
            business_node_id="node-1",
            archived=None,
            cursor=None,
            limit=1,
        )
        dumped = page.model_dump()
        assert set(dumped) == {"items", "next_cursor"}, "多余的 total 字段违反 31:11"
        assert len(dumped["items"]) == 1
        assert dumped["next_cursor"], "还有下一页时 next_cursor 必须非空"
        # 列表项就是详情视图（合同视图名 ArtifactView）
        assert "producer_run_id" in dumped["items"][0]

    async def test_last_page_cursor_is_none(self, use_sqlite) -> None:
        conn = _artifacts_db(
            ["ready", "ready"], ["2026-12-01T00:00:00", "2026-12-02T00:00:00"]
        )
        use_sqlite(conn)
        items, pages = await _collect(
            lambda **kw: artifacts.list_artifacts(
                _fake_request(("asset_manage",)),
                business_node_id="node-1",
                archived=None,
                limit=1,
                **kw,
            )
        )
        assert pages == 2
        assert [i.artifact_id for i in items] == ["art-2", "art-1"]

    async def test_same_created_at_does_not_leak_or_repeat(self, use_sqlite) -> None:
        """同一次生成任务批量落库（时间戳相同）必须翻页不重不漏。"""
        ts = "2026-12-01T00:00:00"
        conn = _artifacts_db(
            ["ready", "ready", "ready", "ready"], [ts, ts, ts, "2026-12-02T00:00:00"]
        )
        use_sqlite(conn)
        items, _ = await _collect(
            lambda **kw: artifacts.list_artifacts(
                _fake_request(("asset_manage",)),
                business_node_id="node-1",
                archived=None,
                limit=1,
                **kw,
            )
        )
        ids = [i.artifact_id for i in items]
        assert len(ids) == 4, f"漏行或重复：{ids}"
        assert len(set(ids)) == 4

    async def test_archived_filter_is_in_sql(self, use_sqlite) -> None:
        """归档过滤下推 SQL：过滤后每页都要装满，不能「空页但还有下一页」。"""
        conn = _artifacts_db(
            ["ready", "archived", "ready", "archived"],
            [
                "2026-12-01T00:00:00",
                "2026-12-02T00:00:00",
                "2026-12-03T00:00:00",
                "2026-12-04T00:00:00",
            ],
        )
        use_sqlite(conn)
        page = await artifacts.list_artifacts(
            _fake_request(("asset_manage",)),
            business_node_id="node-1",
            archived=True,
            cursor=None,
            limit=2,
        )
        assert [i.status for i in page.items] == ["archived", "archived"]
        assert page.next_cursor is None, "两行归档已是全部，不该再给游标"

    async def test_changing_archived_filter_resets_cursor(self, use_sqlite) -> None:
        conn = _artifacts_db(
            ["ready", "archived"], ["2026-12-01T00:00:00", "2026-12-02T00:00:00"]
        )
        use_sqlite(conn)
        first = await artifacts.list_artifacts(
            _fake_request(("asset_manage",)),
            business_node_id="node-1",
            archived=None,
            cursor=None,
            limit=1,
        )
        with pytest.raises(ValidationError) as exc:
            await artifacts.list_artifacts(
                _fake_request(("asset_manage",)),
                business_node_id="node-1",
                archived=True,
                cursor=first.next_cursor,
                limit=1,
            )
        assert exc.value.http_status == 422
