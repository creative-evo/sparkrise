"""`AC-05` 上下文选择必须**写回会话**（回归测试）。

## 这条缺陷是什么

前端调 ``POST /api/v1/account/context-selections`` 选了租户 + 工作空间 +
素材库后，UI 显示已选中，但**之后的每个请求 scope 还是登录时那一份**
（只有 ``tenant_id``）：

- 建计划 → ``plan/api/routes/shared.py`` 报「会话未选中工作区」
- 列素材 → 同处报「缺少 library_id（且会话未选中素材库）」

根因：``select_context`` 只把请求参数原样回显进响应，**没有写会话**；
而中间件构造 ``Scope.workspace_id / library_id`` 时读的正是会话里这两个字段。

## 这个文件测什么（都不是源码文本匹配）

1. ``SessionService.update_scope`` 真的改会话，且**只**改范围三个字段
2. 写回**不延长绝对过期**（Redis TTL 由未改动的 ``absolute_expires_at`` 推出）
3. 会话不存在 / 已过期 → ``None``（调用方 401）
4. 路由核验失败（非成员 / 工作空间不属于该租户）→ **会话范围不变**（防越权写入）
5. **端到端行为**：登录态（只有 tenant_id）→ AC-05 → 再用真实
   ``load_auth_state`` 构造一次认证上下文 → ``scope.workspace_id/library_id`` 有值
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.common.contracts.envelopes import ActorContext, Realm, Scope
from sparkrise.common.contracts.errors import (
    ForbiddenError,
    ReasonCode,
    UnauthenticatedError,
)
from sparkrise.modules.account.api.routes.session_context import (
    ContextSelectionRequest,
    select_context,
)
from sparkrise.modules.account.application.session_service import (
    ABSOLUTE_TIMEOUT,
    KEY_PREFIX,
    SessionData,
    SessionService,
    new_token,
)

# ---------------------------------------------------------------------------
# 假 Redis：记录每次 ``set`` 的 ``ex``，用来证明 TTL 没被延长
# ---------------------------------------------------------------------------


class RecordingRedis:
    """最小 Redis 语义 + 记录 TTL。"""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.sets: dict[str, set[str]] = {}
        #: 每次 set 的 ``(key, ex)``，按调用顺序
        self.ttls: list[tuple[str, int | None]] = []

    async def get(self, k: str) -> str | None:
        return self.store.get(k)

    async def set(self, k: str, v: str, ex: int | None = None) -> bool:
        self.store[k] = v
        self.ttls.append((k, ex))
        return True

    async def delete(self, *keys: str) -> int:
        n = 0
        for k in keys:
            if k in self.store:
                del self.store[k]
                n += 1
            if k in self.sets:
                del self.sets[k]
                n += 1
        return n

    async def sadd(self, k: str, *vals: str) -> int:
        self.sets.setdefault(k, set()).update(vals)
        return len(vals)

    async def smembers(self, k: str) -> set[str]:
        return set(self.sets.get(k, set()))

    async def srem(self, k: str, *vals: str) -> int:
        s = self.sets.get(k)
        if not s:
            return 0
        before = len(s)
        s.difference_update(vals)
        return before - len(s)

    async def expire(self, k: str, ttl: int) -> bool:
        return True


def _key(token: str) -> str:
    from sparkrise.modules.account.application.session_service import _hash_token

    return f"{KEY_PREFIX}{_hash_token(token)}"


def _raw(redis: RecordingRedis, token: str) -> dict[str, Any]:
    return json.loads(redis.store[_key(token)])


# ---------------------------------------------------------------------------
# 第 1 组：SessionService.update_scope
# ---------------------------------------------------------------------------


class TestUpdateScope:
    """`update_scope` 只改范围，不动身份与安全锚点。"""

    async def test_writes_scope_to_session(self) -> None:
        redis = RecordingRedis()
        svc = SessionService(redis, None)  # type: ignore[arg-type]
        issued = await svc.issue(
            account_id="acct-1",
            credential_version=4,
            tenant_id="tenant-1",
            permission_version=9,
        )

        updated = await svc.update_scope(
            issued.token,
            tenant_id="tenant-1",
            workspace_id="ws-1",
            library_id="lib-1",
        )

        assert updated is not None
        assert (updated.workspace_id, updated.library_id) == ("ws-1", "lib-1")

        # 真的写进 Redis 了（不是只改内存对象）
        stored = SessionData.from_json(redis.store[_key(issued.token)])
        assert stored.workspace_id == "ws-1"
        assert stored.library_id == "lib-1"
        assert stored.tenant_id == "tenant-1"

        # 再次 load 也能读到 —— 下一个请求中间件读的就是这一份
        reloaded = await svc.load(issued.token)
        assert reloaded is not None
        assert (reloaded.workspace_id, reloaded.library_id) == ("ws-1", "lib-1")

    async def test_keeps_identity_and_security_fields(self) -> None:
        """不改 csrf / credential_version / permission_version / account_id / realm。"""
        redis = RecordingRedis()
        svc = SessionService(redis, None)  # type: ignore[arg-type]
        issued = await svc.issue(
            account_id="acct-1",
            credential_version=4,
            tenant_id="tenant-1",
            permission_version=9,
        )
        before = _raw(redis, issued.token)

        await svc.update_scope(
            issued.token,
            tenant_id="tenant-2",
            workspace_id="ws-1",
            library_id="lib-1",
        )
        after = _raw(redis, issued.token)

        for field in (
            "account_id",
            "realm",
            "credential_version",
            "permission_version",
            "csrf_token_hash",
            "csrf_sealed",
            "created_at",
        ):
            assert after[field] == before[field], field
        # 范围确实变了
        assert after["tenant_id"] == "tenant-2"

    async def test_does_not_extend_absolute_expiry(self) -> None:
        """TTL 取「绝对过期 - 现在」，绝对过期时间本身不变。"""
        redis = RecordingRedis()
        svc = SessionService(redis, None)  # type: ignore[arg-type]
        issued = await svc.issue(
            account_id="acct-1",
            credential_version=1,
            tenant_id="tenant-1",
            permission_version=1,
        )
        abs_before = issued.data.absolute_expires_at
        redis.ttls.clear()

        await svc.update_scope(
            issued.token,
            tenant_id="tenant-1",
            workspace_id="ws-1",
            library_id=None,
        )

        after = _raw(redis, issued.token)
        # 绝对过期时间**一字未改**（8 小时硬上限不动）
        assert after["absolute_expires_at"] == abs_before
        # 且 Redis TTL 是「剩余时间」而不是重新给满 8 小时
        written = [ex for k, ex in redis.ttls if k == _key(issued.token)]
        assert written, "必须写回 Redis"
        remaining = (
            datetime.fromisoformat(abs_before) - datetime.now(UTC)
        ).total_seconds()
        assert written[-1] is not None
        assert written[-1] <= ABSOLUTE_TIMEOUT.total_seconds()
        assert abs(written[-1] - remaining) <= 2  # 只差执行时的那几毫秒

    async def test_missing_session_returns_none(self) -> None:
        svc = SessionService(RecordingRedis(), None)  # type: ignore[arg-type]
        assert (
            await svc.update_scope(
                new_token(), tenant_id="t", workspace_id="w", library_id=None
            )
            is None
        )

    async def test_expired_session_returns_none_and_deletes_key(self) -> None:
        redis = RecordingRedis()
        svc = SessionService(redis, None)  # type: ignore[arg-type]
        issued = await svc.issue(
            account_id="acct-1",
            credential_version=1,
            tenant_id="tenant-1",
            permission_version=1,
        )
        # 手工把绝对过期改到过去
        raw = _raw(redis, issued.token)
        raw["absolute_expires_at"] = (
            datetime.now(UTC) - timedelta(minutes=1)
        ).isoformat()
        redis.store[_key(issued.token)] = json.dumps(raw)

        assert (
            await svc.update_scope(
                issued.token, tenant_id="t", workspace_id="w", library_id=None
            )
            is None
        )
        assert _key(issued.token) not in redis.store


# ---------------------------------------------------------------------------
# 第 2/3 组：路由行为（假仓储 + 假 DB 会话，不连 MySQL）
# ---------------------------------------------------------------------------


@asynccontextmanager
async def _fake_session_scope(engine):  # noqa: ANN001, ANN202
    """替身 UoW：只为 ``await db.commit()`` 提供方法。"""

    class _Db:
        async def commit(self) -> None:
            return None

    yield _Db()


def _stub(**kw: Any) -> SimpleNamespace:
    return SimpleNamespace(**kw)


def _membership(tenant_id: str = "tenant-1", *, status: str = "active",
                permission_version: int = 9, role_code: str = "owner") -> Any:
    return _stub(
        tenant_id=tenant_id,
        status=_stub(value=status),
        permission_version=permission_version,
        role_code=role_code,
    )


def _tenant(tenant_id: str = "tenant-1", *, status: str = "active") -> Any:
    return _stub(tenant_id=tenant_id, name=f"{tenant_id}-name",
                 status=_stub(value=status), revision=1)


def _account(credential_version: int = 4) -> Any:
    return _stub(
        account_id="acct-1",
        credential_version=credential_version,
        is_enabled=True,
        display_name="Tester",
        revision=1,
    )


class FakeAccountRepository:
    """只实现 ``select_context`` / ``load_auth_state`` 用到的读方法。"""

    def __init__(
        self,
        *,
        memberships: dict[str, Any] | None = None,
        tenants: dict[str, Any] | None = None,
        capabilities: dict[str, list[tuple[str, bool]]] | None = None,
    ) -> None:
        self._memberships = memberships if memberships is not None else {
            "tenant-1": _membership("tenant-1")
        }
        self._tenants = tenants if tenants is not None else {"tenant-1": _tenant()}
        #: ``tenant_id -> [(capability, allowed), ...]``；未登记的租户用默认两份
        self._capabilities = capabilities or {}

    async def get_membership(self, db, tenant_id, account_id):  # noqa: ANN001
        return self._memberships.get(tenant_id)

    async def get_tenant(self, db, tenant_id):  # noqa: ANN001
        return self._tenants.get(tenant_id)

    async def get_account(self, db, account_id):  # noqa: ANN001
        return _account()

    async def list_memberships(self, db, account_id):  # noqa: ANN001
        return list(self._memberships.values())

    async def is_token_revoked(self, db, jti):  # noqa: ANN001
        return False

    async def list_capabilities(self, db, tenant_id, role_codes):  # noqa: ANN001
        pairs = self._capabilities.get(
            tenant_id, [("plan.create", True), ("asset.read", True)]
        )
        return [_stub(capability=c, allowed=a) for c, a in pairs]


class FakeWorkspaceRepository:
    def __init__(self, workspaces: dict[str, Any] | None = None) -> None:
        self._workspaces = workspaces if workspaces is not None else {
            "ws-1": {"workspace_id": "ws-1", "name": "WS 1", "status": "active",
                     "revision": 3},
        }

    async def get(self, db, *, tenant_id, workspace_id):  # noqa: ANN001
        return self._workspaces.get(workspace_id)

    async def list_for_tenant(self, db, *, tenant_id, status, limit):  # noqa: ANN001
        return [w for w in self._workspaces.values() if w["status"] == status]


#: 假 ``LibraryLookupPort`` 认识的库：``(tenant_id, library_id) -> status``
#: 未登记 = 不存在/别家租户/已删，一律返回 ``None``（= 不可选）。
_KNOWN_LIBRARIES: dict[tuple[str, str], str] = {
    ("tenant-1", "lib-1"): "enabled",
    ("tenant-2", "lib-2"): "enabled",
}

#: 假库的**归属工作空间**：``(tenant_id, library_id) -> workspace_id``。
#:
#: ## 为什么必须可配（这是踩过的坑）
#:
#: 上一版把这个值**写死成 `"ws-1"`**，于是「库属于哪个工作空间」这件事在测试里
#: 永远只有一个答案。后果：路由层漏掉「库必须属于所选工作空间」的校验时，
#: **没有任何测试会红**——因为所有用例恰好都是 ws-1 + ws-1。
#:
#: 一个写死的关键字段，会让它本来要守的那条规则失去可测性。所以这里做成映射，
#: 默认值保持 ws-1（不让既有用例变动），需要构造不一致时显式覆盖。
_LIBRARY_WORKSPACE: dict[tuple[str, str], str] = {
    ("tenant-1", "lib-1"): "ws-1",
    ("tenant-2", "lib-2"): "ws-2",
}


class FakeLibraryLookup:
    """``AssetLibraryProvisioner`` 的替身（只读端口）。

    路由内部 ``from ...asset_library_provisioner import AssetLibraryProvisioner``
    是**调用时**取模块属性，所以 patch 这个类就能拦住真实的 asset 查询。
    """

    #: 本实例认识的库；子类/测试可替换
    libraries: dict[tuple[str, str], str] = _KNOWN_LIBRARIES

    #: 库 → 归属工作空间；子类/测试可替换
    library_workspace: dict[tuple[str, str], str] = _LIBRARY_WORKSPACE

    #: 被调用了几次（用于断言「同范围回传不必再查」）
    calls: list[tuple[str, str]] = []

    def __init__(self, engine: Any = None) -> None:
        self._engine = engine

    async def get_library_scope(self, *, tenant_id: str, library_id: str):  # noqa: ANN201
        type(self).calls.append((tenant_id, library_id))
        status = type(self).libraries.get((tenant_id, library_id))
        if status is None:
            return None
        return SimpleNamespace(
            library_id=library_id,
            # 真实归属从映射取，**不再写死**——否则「库不属该工作空间」无从测试
            workspace_id=type(self).library_workspace.get(
                (tenant_id, library_id), "ws-1"
            ),
            status=status,
            revision=1,
        )


def _auth_state(session: SessionData | None, token: str | None) -> Any:
    """模拟中间件构造的 ``AuthState``（范围从会话来）。"""
    from sparkrise.app.middleware.auth import AuthState

    actor = None
    if session is not None and session.tenant_id is not None:
        actor = ActorContext(
            realm=Realm.CUSTOMER,
            actor_id=session.account_id,
            scope=Scope(
                tenant_id=session.tenant_id,
                workspace_id=session.workspace_id,
                library_id=session.library_id,
            ),
            roles=("owner",),
            capabilities=("plan.create", "asset.read"),
            authenticated_at=datetime.fromisoformat(session.created_at),
        )
    return AuthState(session=session, actor=actor, token=token)


def _request(auth: Any, sr: Any) -> Any:
    """最小 Request 替身：路由只读 ``request.state.auth`` 与 ``app.state.sr``。"""
    return SimpleNamespace(
        state=SimpleNamespace(auth=auth),
        app=SimpleNamespace(state=SimpleNamespace(sr=sr)),
    )


@pytest.fixture(autouse=True)
def _patch_db_session_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    """路由内部 ``from sparkrise.common.db import session_scope`` 用替身。"""
    import sparkrise.common.db as db_mod

    monkeypatch.setattr(db_mod, "session_scope", _fake_session_scope)


@pytest.fixture()
def wired(monkeypatch: pytest.MonkeyPatch):
    """装配：假 Redis 会话服务 + 假仓储 + 一个只有 tenant_id 的登录态会话。

    库归属走 ``LibraryLookupPort``（真实适配器会查 asset 的表），
    所以这里把适配器类换成 ``FakeLibraryLookup``——测试不该连 asset 的库。
    """
    from sparkrise.modules.account.api.routes import session_context as mod
    from sparkrise.modules.account.infrastructure.adapters import (
        asset_library_provisioner as adapter_mod,
    )

    redis = RecordingRedis()
    svc = SessionService(redis, None)  # type: ignore[arg-type]
    monkeypatch.setattr(mod, "AccountRepository", FakeAccountRepository)
    monkeypatch.setattr(mod, "WorkspaceRepository", FakeWorkspaceRepository)
    monkeypatch.setattr(
        adapter_mod, "AssetLibraryProvisioner", FakeLibraryLookup
    )
    FakeLibraryLookup.libraries = dict(_KNOWN_LIBRARIES)
    FakeLibraryLookup.calls = []
    return SimpleNamespace(redis=redis, sessions=svc, sr=SimpleNamespace(
        sessions=svc, engine=object()
    ))


async def _login_only_tenant(svc: SessionService) -> Any:
    """登录只写 tenant_id（与 ``auth.py`` 的 ``issue`` 调用一致）。"""
    return await svc.issue(
        account_id="acct-1",
        credential_version=4,
        tenant_id="tenant-1",
        permission_version=9,
    )


class TestSelectContextPersists:
    """`AC-05` 成功路径必须把范围写回会话。"""

    async def test_selection_is_written_to_session(self, wired) -> None:
        issued = await _login_only_tenant(wired.sessions)
        assert issued.data.workspace_id is None

        session = await wired.sessions.load(issued.token)
        result = await select_context(
            ContextSelectionRequest(
                tenant_id="tenant-1", workspace_id="ws-1", library_id="lib-1"
            ),
            _request(_auth_state(session, issued.token), wired.sr),
        )

        # 响应回显的是**写回会话后的权威值**
        assert (result.workspace_id, result.library_id) == ("ws-1", "lib-1")

        # 关键断言：会话对象真的变了
        stored = SessionData.from_json(wired.redis.store[_key(issued.token)])
        assert stored.tenant_id == "tenant-1"
        assert stored.workspace_id == "ws-1"
        assert stored.library_id == "lib-1"
        # 不是授予：能力/版本不变
        assert stored.permission_version == 9
        assert stored.credential_version == 4

    async def test_omitted_library_keeps_previous_selection(self, wired) -> None:
        """不传 ``library_id`` 且工作区没变 → 沿用会话里已选的库。"""
        issued = await _login_only_tenant(wired.sessions)
        first = await wired.sessions.load(issued.token)
        await select_context(
            ContextSelectionRequest(
                tenant_id="tenant-1", workspace_id="ws-1", library_id="lib-1"
            ),
            _request(_auth_state(first, issued.token), wired.sr),
        )

        second = await wired.sessions.load(issued.token)
        result = await select_context(
            ContextSelectionRequest(tenant_id="tenant-1", workspace_id="ws-1"),
            _request(_auth_state(second, issued.token), wired.sr),
        )
        assert result.library_id == "lib-1"

    async def test_missing_session_token_is_401(self, wired) -> None:
        session = await wired.sessions.load(
            (await _login_only_tenant(wired.sessions)).token
        )
        with pytest.raises(UnauthenticatedError):
            await select_context(
                ContextSelectionRequest(tenant_id="tenant-1", workspace_id="ws-1"),
                _request(_auth_state(session, None), wired.sr),
            )


class TestSelectContextDeniedDoesNotWrite:
    """核验失败时**不得**把范围写进会话（防止越权写入）。"""

    async def test_non_member_keeps_session_unchanged(
        self, wired, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sparkrise.modules.account.api.routes import session_context as mod

        monkeypatch.setattr(
            mod,
            "AccountRepository",
            lambda: FakeAccountRepository(memberships={}, tenants={"tenant-1": _tenant()}),
        )
        issued = await _login_only_tenant(wired.sessions)
        session = await wired.sessions.load(issued.token)

        with pytest.raises(ForbiddenError):
            await select_context(
                ContextSelectionRequest(
                    tenant_id="tenant-1", workspace_id="ws-1", library_id="lib-1"
                ),
                _request(_auth_state(session, issued.token), wired.sr),
            )

        stored = SessionData.from_json(wired.redis.store[_key(issued.token)])
        assert stored.workspace_id is None
        assert stored.library_id is None

    async def test_workspace_not_in_tenant_keeps_session_unchanged(
        self, wired, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sparkrise.modules.account.api.routes import session_context as mod

        # 工作空间不存在于该租户（跨租户探测）
        monkeypatch.setattr(mod, "WorkspaceRepository", lambda: FakeWorkspaceRepository({}))
        issued = await _login_only_tenant(wired.sessions)
        session = await wired.sessions.load(issued.token)

        with pytest.raises(ForbiddenError):
            await select_context(
                ContextSelectionRequest(
                    tenant_id="tenant-1", workspace_id="ws-other", library_id="lib-1"
                ),
                _request(_auth_state(session, issued.token), wired.sr),
            )

        stored = SessionData.from_json(wired.redis.store[_key(issued.token)])
        assert stored.workspace_id is None
        assert stored.library_id is None

    async def test_expired_session_cannot_persist(self, wired) -> None:
        """会话在写入前过期 → 401，而不是写进一个幽灵会话。"""
        issued = await _login_only_tenant(wired.sessions)
        session = await wired.sessions.load(issued.token)
        wired.redis.store.pop(_key(issued.token))

        with pytest.raises(UnauthenticatedError):
            await select_context(
                ContextSelectionRequest(tenant_id="tenant-1", workspace_id="ws-1"),
                _request(_auth_state(session, issued.token), wired.sr),
            )


# ---------------------------------------------------------------------------
# 第 4 组：端到端行为——登录 → 选范围 → 下一次请求的 scope 有值
# ---------------------------------------------------------------------------


class TestScopeVisibleOnNextRequest:
    """**本缺陷的回归守卫**：测的是 ``Scope`` 的实际取值，不是源码文本。"""

    async def test_next_request_scope_has_workspace_and_library(self, wired) -> None:
        from sparkrise.app.middleware.auth import load_auth_state

        # 1) 登录态：只有 tenant_id
        issued = await _login_only_tenant(wired.sessions)
        first = await wired.sessions.load(issued.token)
        assert first is not None and first.workspace_id is None

        # 2) AC-05 选 workspace + library
        await select_context(
            ContextSelectionRequest(
                tenant_id="tenant-1", workspace_id="ws-1", library_id="lib-1"
            ),
            _request(_auth_state(first, issued.token), wired.sr),
        )

        # 3) 下一次请求：走真实 load_auth_state（中间件装配 ActorContext 的那段）
        state = SimpleNamespace(
            sessions=wired.sessions,
            repo=FakeAccountRepository(),
            engine=object(),
        )
        auth = await load_auth_state(state, issued.token)

        assert auth.error is None, auth.error
        assert auth.actor is not None
        # 就是 plan/api/routes/shared.py 读的那两个字段
        assert auth.actor.scope.workspace_id == "ws-1"
        assert auth.actor.scope.library_id == "lib-1"
        assert auth.actor.scope.tenant_id == "tenant-1"
        # 能力没有被「选择」放大（仍是角色展开的那一份）
        assert set(auth.actor.capabilities) == {"plan.create", "asset.read"}

    async def test_switch_tenant_without_workspace_clears_workspace(self, wired) -> None:
        """只选另一个租户 → 工作区/库必须清空，不能把上一个租户的留在 scope。"""
        issued = await _login_only_tenant(wired.sessions)
        first = await wired.sessions.load(issued.token)
        await select_context(
            ContextSelectionRequest(
                tenant_id="tenant-1", workspace_id="ws-1", library_id="lib-1"
            ),
            _request(_auth_state(first, issued.token), wired.sr),
        )

        second = await wired.sessions.load(issued.token)
        await select_context(
            ContextSelectionRequest(tenant_id="tenant-1"),
            _request(_auth_state(second, issued.token), wired.sr),
        )

        stored = SessionData.from_json(wired.redis.store[_key(issued.token)])
        assert stored.workspace_id is None
        assert stored.library_id is None


# ---------------------------------------------------------------------------
# 第 5 组：跨租户切换不能把用户踢下线（permission_version 刷新规则）
# ---------------------------------------------------------------------------

#: tenant-1（登录租户，permission_version=3）与 tenant-2（切换目标，=7）
_TWO_TENANTS = {
    "memberships": {
        "tenant-1": _membership("tenant-1", permission_version=3),
        "tenant-2": _membership("tenant-2", permission_version=7),
    },
    "tenants": {"tenant-1": _tenant("tenant-1"), "tenant-2": _tenant("tenant-2")},
}

_TWO_WORKSPACES = {
    "ws-1": {"workspace_id": "ws-1", "name": "WS 1", "status": "active", "revision": 3},
    "ws-2": {"workspace_id": "ws-2", "name": "WS 2", "status": "active", "revision": 1},
}


def _two_tenant_repo() -> FakeAccountRepository:
    return FakeAccountRepository(**_TWO_TENANTS)


async def _login_into_tenant_a(svc: SessionService) -> Any:
    """登录进 tenant-1，``permission_version=3``（与 ``_TWO_TENANTS`` 一致）。"""
    return await svc.issue(
        account_id="acct-1",
        credential_version=4,
        tenant_id="tenant-1",
        permission_version=3,
    )


class TestCrossTenantSwitch:
    """`permission_version`：**同租户不刷，跨租户才刷**。

    中间件每次请求都比对该值（``app/middleware/auth.py``）：
    不一致 = 租户内权限矩阵被改过 → 401 重新登录。
    - 跨租户不刷 → 旧租户的值比新租户的 membership → 必然 401（切租户=踢下线）
    - 同租户也刷 → 一次「选择」就能把「权限被改过」这件事刷掉（撤权失效）
    """

    async def test_cross_tenant_switch_does_not_401(
        self, wired, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """tenant-A（pv=3）→ tenant-B（pv=7）→ 下一请求 200 且 scope 是 B。"""
        from sparkrise.app.middleware.auth import load_auth_state
        from sparkrise.modules.account.api.routes import session_context as mod

        repo = _two_tenant_repo()
        monkeypatch.setattr(mod, "AccountRepository", lambda: repo)
        monkeypatch.setattr(
            mod, "WorkspaceRepository", lambda: FakeWorkspaceRepository(_TWO_WORKSPACES)
        )

        issued = await _login_into_tenant_a(wired.sessions)
        session = await wired.sessions.load(issued.token)
        assert session is not None and session.permission_version == 3

        await select_context(
            ContextSelectionRequest(tenant_id="tenant-2", workspace_id="ws-2"),
            _request(_auth_state(session, issued.token), wired.sr),
        )

        stored = SessionData.from_json(wired.redis.store[_key(issued.token)])
        assert stored.tenant_id == "tenant-2"
        # 关键：换成了新租户的值，否则下一请求必然 401
        assert stored.permission_version == 7

        state = SimpleNamespace(sessions=wired.sessions, repo=repo, engine=object())
        auth = await load_auth_state(state, issued.token)

        assert auth.error is None, f"跨租户切换后不该 401：{auth.error}"
        assert auth.actor is not None
        assert auth.actor.scope.tenant_id == "tenant-2"
        assert auth.actor.scope.workspace_id == "ws-2"

    async def test_same_tenant_keeps_permission_version(self, wired) -> None:
        """同租户内换工作区：``permission_version`` 一字不改。"""
        issued = await _login_into_tenant_a(wired.sessions)
        session = await wired.sessions.load(issued.token)

        await select_context(
            ContextSelectionRequest(tenant_id="tenant-1", workspace_id="ws-1"),
            _request(_auth_state(session, issued.token), wired.sr),
        )

        stored = SessionData.from_json(wired.redis.store[_key(issued.token)])
        assert stored.workspace_id == "ws-1"
        # 同租户：保持登录时的 3（没有被选择动作刷成别的值）
        assert stored.permission_version == 3

    async def test_update_scope_ignores_permission_version_same_tenant(
        self, wired
    ) -> None:
        """服务层兜底：同租户即使调用方传了值也忽略（不只靠路由层把关）。"""
        issued = await _login_into_tenant_a(wired.sessions)

        updated = await wired.sessions.update_scope(
            issued.token,
            tenant_id="tenant-1",
            workspace_id="ws-1",
            library_id=None,
            permission_version=999,
        )

        assert updated is not None
        assert updated.permission_version == 3
        stored = SessionData.from_json(wired.redis.store[_key(issued.token)])
        assert stored.permission_version == 3

    async def test_same_tenant_permission_change_still_401(
        self, wired, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """会话 pv=3，DB membership 已变 5：同租户切换后下一请求**仍须 401**。

        这条断言防的是「为了让切换能过而把保护删掉」。
        """
        from sparkrise.app.middleware.auth import load_auth_state
        from sparkrise.modules.account.api.routes import session_context as mod

        # 租户内权限矩阵事后被改过：DB 里是 5，会话里还是登录时的 3
        changed_repo = FakeAccountRepository(
            memberships={"tenant-1": _membership("tenant-1", permission_version=5)},
            tenants={"tenant-1": _tenant("tenant-1")},
        )
        monkeypatch.setattr(mod, "AccountRepository", lambda: changed_repo)

        issued = await _login_into_tenant_a(wired.sessions)
        session = await wired.sessions.load(issued.token)

        # 同租户内再选一次工作区（不换租户）
        await select_context(
            ContextSelectionRequest(tenant_id="tenant-1", workspace_id="ws-1"),
            _request(_auth_state(session, issued.token), wired.sr),
        )
        stored = SessionData.from_json(wired.redis.store[_key(issued.token)])
        assert stored.permission_version == 3  # 没被刷成 5

        state = SimpleNamespace(
            sessions=wired.sessions, repo=changed_repo, engine=object()
        )
        auth = await load_auth_state(state, issued.token)

        assert auth.error is not None, "租户内权限变更后必须仍要求重新登录"
        assert auth.error[2] == 401
        assert auth.error[1] == ReasonCode.AUTH_SESSION_EXPIRED
        assert auth.actor is None


# ---------------------------------------------------------------------------
# 第 6 组：切租户后**立刻**拿到新租户的能力（A）
# ---------------------------------------------------------------------------


#: tenant-2 的权限矩阵：``asset.read`` 被显式拒绝（deny 优先），
#: 还有一个 tenant-1 完全没有的能力
_TENANT_B_CAPS = [
    ("plan.create", True),
    ("asset.read", True),
    ("asset.read", False),  # 显式拒绝优先
    ("viral.analyze", True),
]


class TestCapabilitiesFollowSelectedTenant:
    """`AC-05` 响应的 ``capabilities`` 必须是**选中那个租户**的。

    前端（``frontend/src/app/providers/session.ts``）把这个字段原样写进 store，
    所以跨租户后返回旧租户的能力 → 界面按钮滞后到下一次 AC-04 才正确。
    """

    async def test_cross_tenant_returns_new_tenant_capabilities(
        self, wired, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sparkrise.modules.account.api.routes import session_context as mod

        repo = FakeAccountRepository(
            memberships={
                "tenant-1": _membership("tenant-1", permission_version=3),
                "tenant-2": _membership("tenant-2", permission_version=7),
            },
            tenants={"tenant-1": _tenant("tenant-1"), "tenant-2": _tenant("tenant-2")},
            capabilities={
                "tenant-1": [("plan.create", True), ("asset.read", True)],
                "tenant-2": _TENANT_B_CAPS,
            },
        )
        monkeypatch.setattr(mod, "AccountRepository", lambda: repo)
        monkeypatch.setattr(
            mod, "WorkspaceRepository", lambda: FakeWorkspaceRepository(_TWO_WORKSPACES)
        )

        issued = await _login_into_tenant_a(wired.sessions)
        session = await wired.sessions.load(issued.token)
        assert session is not None

        result = await select_context(
            ContextSelectionRequest(tenant_id="tenant-2", workspace_id="ws-2"),
            _request(_auth_state(session, issued.token), wired.sr),
        )

        # 新租户的能力，且 deny 优先（asset.read 被显式拒绝）
        assert result.capabilities == ["plan.create", "viral.analyze"]
        # 且与中间件下一次请求算出来的一致（口径不能分叉）
        from sparkrise.app.middleware.auth import load_auth_state

        auth = await load_auth_state(
            SimpleNamespace(sessions=wired.sessions, repo=repo, engine=object()),
            issued.token,
        )
        assert auth.actor is not None
        assert list(auth.actor.capabilities) == result.capabilities

    async def test_same_tenant_keeps_session_capabilities(
        self, wired, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """同租户选工作区：不重查、沿用会话那一份（语义等价，省一次查询）。"""
        from sparkrise.modules.account.api.routes import session_context as mod

        # 故意让 DB 里的 tenant-1 能力与会话里的不同：若同租户也重查，
        # 结果就会变成 DB 的；断言沿用会话值即可证明「没有重查」。
        repo = FakeAccountRepository(
            capabilities={"tenant-1": [("totally.other", True)]},
        )
        monkeypatch.setattr(mod, "AccountRepository", lambda: repo)

        issued = await _login_into_tenant_a(wired.sessions)
        session = await wired.sessions.load(issued.token)

        result = await select_context(
            ContextSelectionRequest(tenant_id="tenant-1", workspace_id="ws-1"),
            _request(_auth_state(session, issued.token), wired.sr),
        )

        assert result.capabilities == ["asset.read", "plan.create"]
        assert result.capabilities != ["totally.other"]


# ---------------------------------------------------------------------------
# 第 7 组：库归属校验（B）——错值不得写进会话
# ---------------------------------------------------------------------------


class TestLibraryOwnership:
    """传入不存在 / 别家租户 / 已停用的 ``library_id`` → 403 且会话不变。"""

    async def test_unknown_library_is_403_and_session_unchanged(self, wired) -> None:
        issued = await _login_into_tenant_a(wired.sessions)
        session = await wired.sessions.load(issued.token)

        with pytest.raises(ForbiddenError):
            await select_context(
                ContextSelectionRequest(
                    tenant_id="tenant-1", workspace_id="ws-1",
                    library_id="lib-ghost",
                ),
                _request(_auth_state(session, issued.token), wired.sr),
            )

        stored = SessionData.from_json(wired.redis.store[_key(issued.token)])
        assert stored.workspace_id is None
        assert stored.library_id is None

    async def test_other_tenant_library_is_403(self, wired) -> None:
        """lib-2 属于 tenant-2，拿它填 tenant-1 必须 403（不区分「不存在」）。"""
        issued = await _login_into_tenant_a(wired.sessions)
        session = await wired.sessions.load(issued.token)

        with pytest.raises(ForbiddenError):
            await select_context(
                ContextSelectionRequest(
                    tenant_id="tenant-1", workspace_id="ws-1",
                    library_id="lib-2",
                ),
                _request(_auth_state(session, issued.token), wired.sr),
            )

        stored = SessionData.from_json(wired.redis.store[_key(issued.token)])
        assert stored.library_id is None

    async def test_disabled_library_is_403(self, wired) -> None:
        issued = await _login_into_tenant_a(wired.sessions)
        session = await wired.sessions.load(issued.token)
        FakeLibraryLookup.libraries = {("tenant-1", "lib-1"): "disabled"}

        with pytest.raises(ForbiddenError):
            await select_context(
                ContextSelectionRequest(
                    tenant_id="tenant-1", workspace_id="ws-1",
                    library_id="lib-1",
                ),
                _request(_auth_state(session, issued.token), wired.sr),
            )

        stored = SessionData.from_json(wired.redis.store[_key(issued.token)])
        assert stored.library_id is None

    async def test_repicking_current_selection_needs_no_lookup(self, wired) -> None:
        """前端 ``peekAvailableWorkspaces`` 原样回传当前选择 → 不该再查一次库。"""
        issued = await _login_into_tenant_a(wired.sessions)
        first = await wired.sessions.load(issued.token)
        await select_context(
            ContextSelectionRequest(
                tenant_id="tenant-1", workspace_id="ws-1", library_id="lib-1"
            ),
            _request(_auth_state(first, issued.token), wired.sr),
        )
        lookups_after_first = len(FakeLibraryLookup.calls)

        second = await wired.sessions.load(issued.token)
        result = await select_context(
            ContextSelectionRequest(
                tenant_id="tenant-1", workspace_id="ws-1", library_id="lib-1"
            ),
            _request(_auth_state(second, issued.token), wired.sr),
        )

        assert result.library_id == "lib-1"
        assert len(FakeLibraryLookup.calls) == lookups_after_first


# ---------------------------------------------------------------------------
# 第 6 组：跨租户切换后 roles 必须来自**新租户**（复审 F 项的回归守卫）
# ---------------------------------------------------------------------------


class TestCrossTenantRolesComeFromNewTenant:
    """`actor.roles` 取的是**当前租户**的 membership.role_code。

    ## 为什么单独测这一条

    中间件 `app/middleware/auth.py:355` 写的是 ``roles=(membership.role_code,)``，
    而 ``membership`` 是 ``get_membership(db, data.tenant_id, ...)`` 查出来的。
    只要 ``data.tenant_id`` 已换成新租户，role_code 自然来自新租户 —— 但这是
    **读代码得出的结论**，没有回归守卫。

    如果哪天有人把 `data.tenant_id` 的更新挪到装配之后，或者缓存了旧
    membership，``scope.tenant_id`` 仍会是对的，而 ``roles`` 会静默错成旧租户的
    角色。那就是「跨租户权限污染」：同一账号在 A 租户是 admin，切到 B 租户
    本该是 viewer，却还带着 admin。
    """

    async def test_roles_switch_with_tenant(self, wired, monkeypatch) -> None:
        from sparkrise.app.middleware.auth import load_auth_state
        from sparkrise.modules.account.api.routes import session_context as mod

        # 两个租户的角色**不同**：tenant-1 是 owner，tenant-2 是 viewer
        repo = FakeAccountRepository(
            memberships={
                "tenant-1": _membership("tenant-1", permission_version=3,
                                        role_code="owner"),
                "tenant-2": _membership("tenant-2", permission_version=7,
                                        role_code="viewer"),
            },
            tenants={"tenant-1": _tenant("tenant-1"), "tenant-2": _tenant("tenant-2")},
        )
        monkeypatch.setattr(mod, "AccountRepository", lambda: repo)
        monkeypatch.setattr(
            mod, "WorkspaceRepository", lambda: FakeWorkspaceRepository(_TWO_WORKSPACES)
        )

        issued = await _login_into_tenant_a(wired.sessions)
        session = await wired.sessions.load(issued.token)

        # 切换前：owner
        state = SimpleNamespace(sessions=wired.sessions, repo=repo, engine=object())
        before = await load_auth_state(state, issued.token)
        assert before.actor is not None
        assert before.actor.roles == ("owner",)

        await select_context(
            ContextSelectionRequest(tenant_id="tenant-2", workspace_id="ws-2"),
            _request(_auth_state(session, issued.token), wired.sr),
        )

        # 切换后：**必须是 viewer**，不能还带着 owner
        after = await load_auth_state(state, issued.token)
        assert after.error is None, f"跨租户切换后不该 401：{after.error}"
        assert after.actor is not None
        assert after.actor.scope.tenant_id == "tenant-2"
        assert after.actor.roles == ("viewer",), (
            f"跨租户后 roles 应为新租户的 viewer，实际 {after.actor.roles}"
        )


# ---------------------------------------------------------------------------
# 第 7 组：库必须属于所选工作空间（复审 B 项遗留）
# ---------------------------------------------------------------------------


class TestLibraryWorkspaceConsistency:
    """同一租户下，把 A 工作空间的库配到 B 工作空间 → 403。

    ## 为什么不越权也要挡

    库仍在**本租户**内，所以不算越权。但会话里会留下「ws-2 + 属于 ws-1 的库」
    这种不自洽组合：后续按工作空间聚合的查询会算错，而且这种错**极难从现象
    反推原因**（数据看着都在，只是归组不对）。所以入口就挡掉。

    前端 `onWorkspaceChange` 会清空库，正常路径走不到这里；这条守的是
    **直接调 API 的调用方**。

    ## 这条测试之前为什么不存在（两次修正）

    1. `FakeLibraryLookup` 原先把 `workspace_id` 写死成 `"ws-1"`，所有用例恰好
       都是 ws-1 配库，「库归属哪个工作空间」在测试里永远只有一个取值。
    2. 改完替身之后第一次跑变异**仍然全绿**：因为 fixture 的
       `FakeWorkspaceRepository` 用的是默认构造，**只认识 ws-1**，我传 ws-2 时
       在「工作空间不可选」那步就被拒了，**根本走不到 workspace↔library 校验**。
       一个因为「更早的分支先返回」而通过的测试，等于没测目标分支。

    所以下面显式给 fixture 装上 ws-2。教训：**变异验证不是走过场**——
    它专门用来抓这种「绿着但没测到」的测试。
    """

    async def test_library_from_other_workspace_is_403(
        self, wired, monkeypatch
    ) -> None:
        from sparkrise.modules.account.api.routes import session_context as mod

        # 让本租户同时拥有 ws-1 与 ws-2，否则会在「工作空间不可选」提前返回
        monkeypatch.setattr(
            mod, "WorkspaceRepository",
            lambda: FakeWorkspaceRepository(
                {
                    "ws-1": {"workspace_id": "ws-1", "name": "WS 1",
                             "status": "active", "revision": 3},
                    "ws-2": {"workspace_id": "ws-2", "name": "WS 2",
                             "status": "active", "revision": 1},
                }
            ),
        )

        issued = await _login_into_tenant_a(wired.sessions)
        session = await wired.sessions.load(issued.token)

        # lib-1 属于 ws-1；这里把它配到 ws-2（两者都属于 tenant-1，且都 active）
        with pytest.raises(ForbiddenError) as ei:
            await select_context(
                ContextSelectionRequest(
                    tenant_id="tenant-1",
                    workspace_id="ws-2",
                    library_id="lib-1",
                ),
                _request(_auth_state(session, issued.token), wired.sr),
            )

        # 断言是**目标分支**拒的，不是别的分支碰巧拒的
        assert "工作空间" in str(ei.value)

        # 会话一字未改
        stored = SessionData.from_json(wired.redis.store[_key(issued.token)])
        assert stored.workspace_id is None
        assert stored.library_id is None

    async def test_matching_workspace_and_library_succeeds(self, wired) -> None:
        """对照组：库与工作空间一致时必须通过（防止上面那条靠「一律拒绝」通过）。"""
        issued = await _login_into_tenant_a(wired.sessions)
        session = await wired.sessions.load(issued.token)

        result = await select_context(
            ContextSelectionRequest(
                tenant_id="tenant-1", workspace_id="ws-1", library_id="lib-1",
            ),
            _request(_auth_state(session, issued.token), wired.sr),
        )

        assert (result.workspace_id, result.library_id) == ("ws-1", "lib-1")
        stored = SessionData.from_json(wired.redis.store[_key(issued.token)])
        assert (stored.workspace_id, stored.library_id) == ("ws-1", "lib-1")


class TestResolveLibraryMessage:
    """缺库时的报错必须是**人话**（不含下划线字段名）。

    前端 `shared/api/errors.ts` 会把含 snake_case 的 message 当成「技术文案」
    洗成泛化提示「提交的内容有字段不符合要求」——用户不知道下一步该做什么
    （47 §449 缺陷 2）。所以这里的文案不能出现 ``library_id``。
    """

    def test_missing_library_message_is_human_readable(self) -> None:
        from sparkrise.common.contracts.errors import ValidationError
        from sparkrise.modules.asset.api.routes.shared import resolve_library

        scope = Scope(tenant_id="t-1", workspace_id="ws-1", library_id=None)
        with pytest.raises(ValidationError) as err:
            resolve_library(None, scope)

        msg = err.value.message
        assert "素材库" in msg
        assert "library_id" not in msg
        assert "未选中" not in msg

    def test_explicit_library_still_wins(self) -> None:
        from sparkrise.modules.asset.api.routes.shared import resolve_library

        scope = Scope(tenant_id="t-1", workspace_id="ws-1", library_id=None)
        assert resolve_library("lib-1", scope) == "lib-1"
