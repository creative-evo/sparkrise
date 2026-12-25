"""`AC-11` ``GET /api/v1/account/points-accounts`` 服务端分页 + 兼容期（R5-3 / C4）。

## 锁的四件事

1. 带 ``limit`` 返回 ``Page{items,next_cursor}``（`31:67` ``Page<PointsSummary>``），
   顺序固定 **tenant 在前、workspace 在后**，``limit=1`` 两页恰好翻出两个账户；
   ``next_cursor`` 只在确有下一页时非空。
2. 游标是绑 ``"points-accounts" + tenant_id + workspace_id`` 的不透明串：
   换 workspace / 换租户 / 伪造损坏 → 422 ``CURSOR_EXPIRED``，且校验先于任何写入
   （``get_or_create`` 会建账户行，坏游标不能留下副作用）。
3. ``limit=0/201`` 由 FastAPI Query 约束拒绝（422），无能力 → 403 保留。
4. **兼容期双形状**：HTTP 请求未带 ``limit`` 且未带 ``cursor`` 时仍返回旧裸数组；
   只要带任一参数就是 ``Page``。旧客户端归零后删除该分支（handoff H3）。

## 变异验证

- 把排序改成 workspace 在前 → 第 1 条红；
- 把 ``filter_fingerprint`` 的 workspace 分量去掉 → 换 workspace 用例红；
- 把兼容分支判据改成「总是 Page」或「总是数组」→ 兼容期用例红；
- 把 ``decode_cursor`` 挪到 ``session_scope`` 之后 → 坏游标不留副作用用例红。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sparkrise.common.contracts.errors import (
    ForbiddenError,
    ReasonCode,
    ValidationError,
)
from sparkrise.app.middleware.error_handler import register_error_handlers
from sparkrise.modules.account.api.routes import billing
from sparkrise.modules.account.api.routes.pagination import (
    Page,
    encode_cursor,
    filter_fingerprint,
)
from tests.unit._sqlite_session import SqliteDB, sqlite_table_ddl

TENANT = "tenant-ac11"
WORKSPACE = "ws-ac11"
OTHER_WORKSPACE = "ws-ac11-other"
ACCOUNT = "acct-ac11"
CAPS = ("data_view_export", "content_edit")
PATH = "/api/v1/account/points-accounts"


def _request(
    workspace_id: str | None = WORKSPACE,
    *,
    query: dict[str, str] | None = None,
    capabilities: tuple[str, ...] = CAPS,
) -> Any:
    """最小 Request 替身；``query=None`` 模拟直接函数调用（无 HTTP query）。"""
    scope = SimpleNamespace(
        tenant_id=TENANT, workspace_id=workspace_id, library_id="lib-ac11"
    )
    actor = SimpleNamespace(
        actor_id=ACCOUNT, scope=scope, capabilities=capabilities
    )
    auth = SimpleNamespace(actor=actor, session=None, token=None, error=None)
    req = SimpleNamespace(
        state=SimpleNamespace(auth=auth, trace_id="tr-ac11"),
        app=SimpleNamespace(state=SimpleNamespace(sr=SimpleNamespace(engine=object()))),
    )
    if query is not None:
        req.query_params = query
    return req


@pytest.fixture()
def db(monkeypatch: pytest.MonkeyPatch) -> SqliteDB:
    # TestClient 在独立线程跑事件循环，sqlite 连接必须允许跨线程（仅测试替身）
    database = SqliteDB(("account_points_account",))
    database.close()
    database.conn = sqlite3.connect(":memory:", check_same_thread=False)
    database.conn.isolation_level = None
    database.conn.execute(sqlite_table_ddl("account_points_account"))
    inner = database.session_factory()
    monkeypatch.setattr(
        "sparkrise.common.db.session_scope", lambda _engine: inner(), raising=True
    )
    yield database
    database.close()


# ---------------------------------------------------------------------------
# 1. 服务端分页：两页翻完两个账户，顺序 tenant → workspace
# ---------------------------------------------------------------------------


async def test_limit_one_two_pages_cover_tenant_then_workspace(db: SqliteDB) -> None:
    page1 = await billing.list_points_accounts(_request(), limit=1, cursor=None)
    assert isinstance(page1, Page), "带 limit 必须走 Page 形状"
    assert [v.scope_kind for v in page1.items] == ["tenant"], "固定 tenant 在前"
    assert page1.next_cursor, "还有 workspace 账户时 next_cursor 必须非空"

    page2 = await billing.list_points_accounts(
        _request(), limit=1, cursor=page1.next_cursor
    )
    assert isinstance(page2, Page)
    assert [v.scope_kind for v in page2.items] == ["workspace"]
    assert page2.next_cursor is None, "最后一页 next_cursor 必须为 null"

    both = [*page1.items, *page2.items]
    assert len({v.points_account_id for v in both}) == 2, "两页合并 = tenant + workspace 两个账户"
    assert {v.scope_key for v in both} == {TENANT, WORKSPACE}


async def test_single_page_has_null_next_cursor(db: SqliteDB) -> None:
    page = await billing.list_points_accounts(_request(), limit=50, cursor=None)
    assert isinstance(page, Page)
    assert [v.scope_kind for v in page.items] == ["tenant", "workspace"]
    assert page.next_cursor is None, "limit=50 一页取完时不应伪造下一页游标"


async def test_no_workspace_returns_only_tenant_page(db: SqliteDB) -> None:
    page = await billing.list_points_accounts(
        _request(None), limit=1, cursor=None
    )
    assert isinstance(page, Page)
    assert [v.scope_kind for v in page.items] == ["tenant"]
    assert page.next_cursor is None


# ---------------------------------------------------------------------------
# 2. 兼容期双形状：只限「未带 limit 且未带 cursor」
# ---------------------------------------------------------------------------


async def test_legacy_request_without_pagination_params_returns_bare_list(
    db: SqliteDB,
) -> None:
    resp = await billing.list_points_accounts(_request(query={}), limit=50, cursor=None)
    assert hasattr(resp, "body"), "兼容分支应返回显式 JSONResponse（绕过 Page response_model）"
    body = json.loads(resp.body)
    assert isinstance(body, list), "无 limit/cursor 的旧请求必须仍是裸数组"
    assert [item["scope_kind"] for item in body] == ["tenant", "workspace"]
    assert set(body[0]) == {
        "points_account_id",
        "scope_kind",
        "scope_key",
        "total_points",
        "reserved_points",
        "available_points",
        "revision",
    }, "兼容数组的元素仍是白名单 PointsAccountView"


async def test_any_pagination_param_switches_to_page(db: SQLiteDB) -> None:
    by_limit = await billing.list_points_accounts(
        _request(query={"limit": "1"}), limit=1, cursor=None
    )
    assert isinstance(by_limit, Page), "带 limit 就应走 Page"
    assert by_limit.next_cursor

    by_cursor = await billing.list_points_accounts(
        _request(query={"cursor": by_limit.next_cursor}), limit=50,
        cursor=by_limit.next_cursor,
    )
    assert isinstance(by_cursor, Page), "只带 cursor 也应走 Page"
    assert [v.scope_kind for v in by_cursor.items] == ["workspace"]


def test_legacy_predicate_only_triggers_without_both_params() -> None:
    assert billing._is_legacy_points_request(_request(query={})) is True
    assert billing._is_legacy_points_request(_request(query={"limit": "50"})) is False
    assert billing._is_legacy_points_request(_request(query={"cursor": "x"})) is False
    # 直接函数调用（无 query_params）按新契约走 Page
    assert billing._is_legacy_points_request(_request()) is False


# ---------------------------------------------------------------------------
# 3. 游标指纹 / 篡改 → 422 CURSOR_EXPIRED
# ---------------------------------------------------------------------------


async def test_changing_workspace_rejects_old_cursor(db: SqliteDB) -> None:
    page1 = await billing.list_points_accounts(_request(), limit=1, cursor=None)
    assert page1.next_cursor

    with pytest.raises(ValidationError) as excinfo:
        await billing.list_points_accounts(
            _request(OTHER_WORKSPACE), limit=1, cursor=page1.next_cursor
        )
    assert excinfo.value.http_status == 422
    assert excinfo.value.data.reason == ReasonCode.CURSOR_EXPIRED


async def test_changing_tenant_rejects_old_cursor(db: SqliteDB) -> None:
    page1 = await billing.list_points_accounts(_request(), limit=1, cursor=None)
    assert page1.next_cursor

    foreign = _request()
    foreign.state.auth.actor.scope.tenant_id = "tenant-other"
    with pytest.raises(ValidationError) as excinfo:
        await billing.list_points_accounts(
            foreign, limit=1, cursor=page1.next_cursor
        )
    assert excinfo.value.http_status == 422
    assert excinfo.value.data.reason == ReasonCode.CURSOR_EXPIRED


@pytest.mark.parametrize(
    "bad_cursor",
    [
        "not-a-cursor",
        "e30=",  # base64("{}")：缺 t/i/f
        encode_cursor(
            datetime(1970, 1, 1, tzinfo=UTC),
            "0:pacct-any",
            filters=filter_fingerprint("points-accounts", TENANT, WORKSPACE),
        ).replace("eyJ", "eyK"),
    ],
    ids=["garbage", "empty-json", "tampered-base64"],
)
async def test_tampered_or_foreign_cursor_is_rejected(
    db: SqliteDB, bad_cursor: str
) -> None:
    with pytest.raises(ValidationError) as excinfo:
        await billing.list_points_accounts(_request(), limit=1, cursor=bad_cursor)
    assert excinfo.value.http_status == 422
    assert excinfo.value.data.reason == ReasonCode.CURSOR_EXPIRED


async def test_invalid_cursor_fails_before_creating_accounts(db: SqliteDB) -> None:
    """游标校验先于 ``get_or_create``：坏游标不能留下任何账户行。"""
    with pytest.raises(ValidationError):
        await billing.list_points_accounts(_request(), limit=1, cursor="###bad###")
    assert db.count("account_points_account") == 0


# ---------------------------------------------------------------------------
# 4. 能力校验保持（data_view_export + content_edit|plan_manage）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "caps",
    [
        (),
        ("data_view_export",),
        ("content_edit",),
        ("plan_manage",),
    ],
    ids=["none", "viewer-only", "edit-without-view", "plan-without-view"],
)
async def test_missing_capability_is_forbidden(
    db: SqliteDB, caps: tuple[str, ...]
) -> None:
    with pytest.raises(ForbiddenError) as excinfo:
        await billing.list_points_accounts(
            _request(capabilities=caps), limit=50, cursor=None
        )
    assert excinfo.value.http_status == 403


async def test_plan_manage_with_data_view_is_allowed(db: SqliteDB) -> None:
    page = await billing.list_points_accounts(
        _request(capabilities=("data_view_export", "plan_manage")),
        limit=50,
        cursor=None,
    )
    assert isinstance(page, Page)
    assert len(page.items) == 2


# ---------------------------------------------------------------------------
# 5. HTTP 层：Query 校验（limit=0/201 → 422）、双形状与 CURSOR_EXPIRED 信封
# ---------------------------------------------------------------------------


def _build_app(
    *,
    workspace_id: str = WORKSPACE,
    capabilities: tuple[str, ...] = CAPS,
) -> FastAPI:
    app = FastAPI()
    register_error_handlers(app)
    app.state.sr = SimpleNamespace(engine=object())
    app.state.auth_state = SimpleNamespace(
        actor=SimpleNamespace(
            actor_id=ACCOUNT,
            scope=SimpleNamespace(
                tenant_id=TENANT, workspace_id=workspace_id, library_id="lib-ac11"
            ),
            capabilities=tuple(capabilities),
        ),
        session=None,
        token=None,
        error=None,
    )

    @app.middleware("http")
    async def _inject_auth(request, call_next):  # type: ignore[no-untyped-def]
        request.state.auth = app.state.auth_state
        request.state.trace_id = "0" * 32
        return await call_next(request)

    app.include_router(billing.router)
    return app


class TestHttpWire:
    def test_legacy_and_page_wire_shapes(self, db: SqliteDB) -> None:
        client = TestClient(_build_app())

        legacy = client.get(PATH)
        assert legacy.status_code == 200
        legacy_body = legacy.json()
        assert isinstance(legacy_body, list), "无分页参数 → 旧裸数组"
        assert [x["scope_kind"] for x in legacy_body] == ["tenant", "workspace"]

        first = client.get(PATH, params={"limit": 1})
        assert first.status_code == 200
        body = first.json()
        assert set(body) == {"items", "next_cursor"}, "31:11 不给 total"
        assert [x["scope_kind"] for x in body["items"]] == ["tenant"]
        assert body["next_cursor"]

        second = client.get(
            PATH, params={"limit": 1, "cursor": body["next_cursor"]}
        )
        assert second.status_code == 200
        body2 = second.json()
        assert [x["scope_kind"] for x in body2["items"]] == ["workspace"]
        assert body2["next_cursor"] is None

    @pytest.mark.parametrize("limit", [0, 201, -1])
    def test_limit_out_of_range_is_422(self, db: SqliteDB, limit: int) -> None:
        client = TestClient(_build_app())
        resp = client.get(PATH, params={"limit": limit})
        assert resp.status_code == 422
        assert resp.json()["code"] == "E0001"

    def test_http_cursor_expired_envelope(self, db: SqliteDB) -> None:
        app = _build_app()
        client = TestClient(app)
        first = client.get(PATH, params={"limit": 1})
        cursor = first.json()["next_cursor"]

        # 换 workspace 后旧游标必须 422 CURSOR_EXPIRED
        app.state.auth_state.actor.scope.workspace_id = OTHER_WORKSPACE
        resp = client.get(PATH, params={"limit": 1, "cursor": cursor})
        assert resp.status_code == 422
        env = resp.json()
        assert env["code"] == "E0001"
        assert env["data"]["reason"] == "CURSOR_EXPIRED"

        # 篡改游标同样 422
        tampered = client.get(PATH, params={"limit": 1, "cursor": "bad-cursor"})
        assert tampered.status_code == 422
        assert tampered.json()["data"]["reason"] == "CURSOR_EXPIRED"

    def test_http_missing_capability_is_403(self, db: SqliteDB) -> None:
        client = TestClient(_build_app(capabilities=("data_view_export",)))
        resp = client.get(PATH, params={"limit": 50})
        assert resp.status_code == 403
        assert resp.json()["code"] == "E0003"
