"""`GET /account/points-accounts`（AC-11）的作用域传参回归测试。

> R5-3（C4）起该接口带 ``limit/cursor`` 走 ``Page{items,next_cursor}``（`31:67`）；
> 本文件改为显式传分页参数并读 ``resp.items``（旧裸数组仅保留给无分页参数的
> 旧客户端，兼容分支的完整验证在 `test_ac11_pagination.py`）。

## 这条测试守的是什么

真实缺陷：会话里选了工作空间时，这个接口**每一次都是 400**。
路由把 `scope_kind="workspace"` 和 `scope_key=workspace_id` 传给了仓储，
却**漏传 `workspace_id`**，而仓储明确要求：

```
scope_kind == "tenant"   -> workspace_id 必须为空
scope_kind == "workspace" -> workspace_id 必填（否则 E0001）
```

于是「正常配置」（登录后选了工作空间）下接口完全不可用，界面把
`scope_kind=workspace 时 workspace_id 必填` 这句内部校验原文直接摊给了用户。

## 为什么用 sqlite 跑真实 SQL

本仓单测没有 MySQL。`tests/unit/_sqlite_session.py` 把**DDL 原文**转成 sqlite
建表语句执行真实的仓储 SQL——所以这里验的是：
1. 接口返回 200 且**同时**给出 tenant 与 workspace 两个账户（不是只返回一个）；
2. 落库行里 `workspace_id` **真的写进去了**（这一列就是漏传时被丢掉的值）；
3. `scope_key` 用的是裸 `workspace_id`（`26` §524 口径，不是 `ws:<id>` 前缀）。

变异验证：把路由里的 `workspace_id=...` 删掉，第 2、3 条立刻红。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.common.contracts.errors import ValidationError
from sparkrise.modules.account.api.routes import billing
from tests.unit._sqlite_session import SqliteDB

TENANT = "tenant-e2e"
WORKSPACE = "ws-e2e"
ACCOUNT = "acct-e2e"


def _request(workspace_id: str | None) -> Any:
    """最小 Request 替身：只要 `state.auth.actor.scope` 与 `app.state.sr.engine`。"""
    scope = SimpleNamespace(
        tenant_id=TENANT, workspace_id=workspace_id, library_id="lib-e2e"
    )
    actor = SimpleNamespace(
        actor_id=ACCOUNT,
        scope=scope,
        # AC-11 读余额要求「有权执行相应任务」（`03:311`）：
        # data_view_export 只证明能看数据，还需一个能发起消耗任务的写能力。
        # 本文件测的是 workspace 范围选择，不是权限边界，故给足够能力。
        capabilities=("data_view_export", "content_edit"),
    )
    auth = SimpleNamespace(actor=actor, session=None, token=None, error=None)
    return SimpleNamespace(
        state=SimpleNamespace(auth=auth),
        app=SimpleNamespace(state=SimpleNamespace(sr=SimpleNamespace(engine=object()))),
        # 带分页参数的新客户端请求：路由据此返回 Page 而不是兼容期裸数组
        query_params={"limit": "50"},
    )


@pytest.fixture()
def db(monkeypatch: pytest.MonkeyPatch) -> SqliteDB:
    """内存库（表结构来自 `db/ddl-*.sql`）+ 把 `session_scope` 换成它。"""
    database = SqliteDB(("account_points_account",))
    inner = database.session_factory()
    # 路由里的 `session_scope(engine)` 带一个位置参数，替身忽略它即可
    monkeypatch.setattr(
        "sparkrise.common.db.session_scope", lambda _engine: inner(), raising=True
    )
    yield database
    database.close()


async def test_workspace_scope_passes_workspace_id(db: SqliteDB) -> None:
    """会话带 workspace_id：返回 200，且两个账户都在。"""
    resp = await billing.list_points_accounts(_request(WORKSPACE), limit=50, cursor=None)
    accounts = resp.items

    kinds = [account.scope_kind for account in accounts]
    assert kinds == ["tenant", "workspace"], (
        "AC-11 要求 tenant 与（已选的）workspace 两个作用域都在且 tenant 在前，"
        f"实际 {kinds}"
    )


async def test_workspace_row_persists_workspace_id(db: SqliteDB) -> None:
    """落库行必须带 `workspace_id`，且 `scope_key` 是裸 id。"""
    await billing.list_points_accounts(_request(WORKSPACE), limit=50, cursor=None)

    row = db.fetch("account_points_account", scope_kind="workspace")
    assert row is not None, "没有建出 workspace 作用域的账户（漏传 workspace_id 时仓储会直接抛 E0001）"
    assert row["workspace_id"] == WORKSPACE, (
        "`account_points_account.workspace_id` 必须写真实工作空间 id；"
        f"实际 {row['workspace_id']!r}（漏传参数时这里会是 NULL）"
    )
    assert row["scope_key"] == WORKSPACE, "scope_key 用裸 id，不加前缀（26 §524）"

    tenant_row = db.fetch("account_points_account", scope_kind="tenant")
    assert tenant_row is not None
    # 仓储对 tenant 作用域要求 workspace_id 必须为空，反过来传错会 E0001
    assert tenant_row["workspace_id"] is None
    assert tenant_row["scope_key"] == TENANT


async def test_no_workspace_in_session_returns_only_tenant(db: SqliteDB) -> None:
    """会话没选工作空间：只返回租户账户，不伪造一个 workspace 账户。"""
    resp = await billing.list_points_accounts(_request(None), limit=50, cursor=None)
    accounts = resp.items

    assert [account.scope_kind for account in accounts] == ["tenant"]
    assert resp.next_cursor is None
    assert db.count("account_points_account") == 1


async def test_missing_capability_is_forbidden(db: SqliteDB) -> None:
    """能力来自认证上下文，不是前端推断。"""
    request = _request(WORKSPACE)
    request.state.auth.actor.capabilities = ()

    with pytest.raises(Exception) as excinfo:
        await billing.list_points_accounts(request, limit=50, cursor=None)
    # ForbiddenError 是 AppError 子类（中间件统一转信封）
    assert "E0003" in str(getattr(excinfo.value, "code", "")) or getattr(
        excinfo.value, "http_status", 0
    ) == 403


async def test_repository_still_guards_both_directions() -> None:
    """仓储两条校验都还在（防止有人为了让路由过而放宽仓储）。"""
    from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
        PointsAccountRepository,
    )

    repo = PointsAccountRepository()
    with pytest.raises(ValidationError):
        await repo.get_or_create(
            None,  # type: ignore[arg-type]  # 校验在触库之前
            tenant_id=TENANT,
            scope_kind="tenant",
            scope_key=TENANT,
            workspace_id=WORKSPACE,
        )
    with pytest.raises(ValidationError):
        await repo.get_or_create(
            None,  # type: ignore[arg-type]
            tenant_id=TENANT,
            scope_kind="workspace",
            scope_key=WORKSPACE,
            workspace_id=None,
        )
