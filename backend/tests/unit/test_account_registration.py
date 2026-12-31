"""自助注册（``POST /api/v1/account/registrations``）的落库级测试。

## 这组断言要证明的六件事

| 主张 | 怎么证明 |
| --- | --- |
| 开户真的开出来了 | ``account_tenant`` / ``account_workspace`` / 32 行能力 / 0 点 / 1 条 admin 成员逐表查 |
| **不发**首管理员邀请 | ``account_customer_invitation`` 行数为 0（``admin_login_name=None``） |
| 注册完能登录 | 库里的 ``password_hash`` 与明文匹配 + 归一后的登录名查得到 |
| 登录名/租户名冲突 → 409 | 两个 ``ConflictError``，且没有多出任何行 |
| 口令与账号名不合格 → 一次写库都不发生 | 长度/字符集两类，各断言表里仍为空 |
| 建库失败不回滚账号 | port 抛错时账号/租户仍在，``library_id=None`` + ``notes`` 说清原因 |

## 走真代码

真路由函数（``registrations.register_account``）、真 ``TenantProvisioner``、
真 ``AccountRepository`` / ``InvitationRepository`` / ``AuditRepository``，
SQL 真跑在 stdlib ``sqlite3`` 上（表结构从 ``db/ddl-DB-0*.sql`` 转出，
列名写错直接 ``no such column``）。

替身只有三处外部边界：``session_scope``（连库）、``_library_port``（asset 侧
端口）、``create_account``（只在并发那一例里换掉，用来造 ``IntegrityError``）。

**sqlite 替身不证明事务回滚**：``SqliteDB`` 是 ``isolation_level=None``
（自动提交），因此「抛错后行会不会留下」在真库上靠 ``session_scope`` 的
rollback，这里只能断言「抛了什么错」。
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.exc import IntegrityError

import sparkrise.common.db as db_mod
from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    RateLimitedError,
    ReasonCode,
    ValidationError,
)
from sparkrise.modules.account.infrastructure.persistence.audit_repository import (
    hash_identifier,
)
from sparkrise.modules.account.api.routes import registrations as reg_route
from sparkrise.modules.account.api.routes.auth import LoginRequest
from sparkrise.modules.account.application.password_service import verify_password
from sparkrise.modules.account.application.ports.library_provisioning import (
    LibraryProvisioned,
)
from sparkrise.modules.account.application.tenant_provisioning import (
    DEFAULT_ADMIN_ROLE,
)
from sparkrise.modules.account.infrastructure.persistence.repositories import (
    AccountRepository,
)
from tests.unit._sqlite_session import SqliteDB, SqliteSession

#: 注册路径会碰到的表（顺序无关；FK 在 DDL 转换时已剥掉）
TABLES = (
    "account_tenant",
    "account_account",
    "account_membership",
    "account_membership_scope",
    "account_role_capability",
    "account_workspace",
    "account_points_account",
    "account_customer_invitation",
    "account_security_audit",
)

PASSWORD = "correct-horse-battery"
ACCOUNT = "alice.reg"
TENANT = "爱丽丝工作室"


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


class _FakeLibraryPort:
    """asset 侧端口的替身（真端口要连 asset 的表）。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail = False

    async def create_default_library(
        self,
        *,
        tenant_id: str,
        workspace_id: str,
        library_name: str,
        description: str | None = None,
    ) -> LibraryProvisioned:
        if self.fail:
            raise RuntimeError("asset 不可用")
        self.calls.append(
            {
                "tenant_id": tenant_id,
                "workspace_id": workspace_id,
                "library_name": library_name,
            }
        )
        return LibraryProvisioned(
            library_id="lib_reg",
            library_name=library_name,
            status="enabled",
            revision=1,
            created=True,
            root_node_id="nod_reg",
        )


class _Request:
    """``Request`` 的最小替身：只用到 ``app.state.sr`` / ``headers`` / ``state`` / ``client``。"""

    def __init__(
        self,
        engine: Any,
        headers: dict[str, str] | None = None,
        *,
        client_ip: str | None = None,
        cache: Any = None,
        settings: Any = None,
    ) -> None:
        self.app = SimpleNamespace(
            state=SimpleNamespace(
                sr=SimpleNamespace(engine=engine, cache=cache, settings=settings)
            )
        )
        self.headers = headers or {}
        self.client = SimpleNamespace(host=client_ip) if client_ip else None
        self.state = SimpleNamespace(trace_id="trace-reg-test")


class _Env(SimpleNamespace):
    db: SqliteDB
    port: _FakeLibraryPort


@pytest.fixture()
def env(monkeypatch: pytest.MonkeyPatch) -> Any:
    db = SqliteDB(TABLES)
    port = _FakeLibraryPort()

    monkeypatch.setattr(
        db_mod, "session_scope", lambda _engine: db.session_factory()()
    )
    monkeypatch.setattr(reg_route, "_library_port", lambda _request: port)

    yield _Env(db=db, port=port)
    db.close()


def _body(**over: Any) -> Any:
    base: dict[str, Any] = {
        "account_name": ACCOUNT,
        "password": PASSWORD,
        "tenant_name": TENANT,
    }
    base.update(over)
    return reg_route.RegistrationRequest(**base)


_UNSET: Any = object()


def _register(
    engine: Any = object(),
    *,
    headers: dict[str, str] | None = None,
    client_ip: str | None = None,
    cache: Any = _UNSET,
    settings: Any = _UNSET,
    **over: Any,
) -> Any:
    """调真路由函数（缺陷在函数体里，绕过 HTTP 层）。

    默认给一份可用的假 cache/settings（真 ``RegistrationRateLimiter`` 走
    ``reserve``），这样普通用例聚焦业务；显式传 ``cache=None, settings=None``
    才是「装配缺失」场景（限流 fail-closed）。
    """
    if cache is _UNSET:
        cache = _FakeCache()
    if settings is _UNSET:
        settings = _FakeSettings()
    return _run(
        reg_route.register_account(
            body=_body(**over),
            request=_Request(
                engine, headers, client_ip=client_ip, cache=cache, settings=settings
            ),
        )
    )


def _rows(db: SqliteDB) -> dict[str, int]:
    """注册路径相关的行数快照（断言「没多出任何行」用）。"""
    return {
        t: db.count(t)
        for t in (
            "account_tenant",
            "account_account",
            "account_membership",
            "account_role_capability",
            "account_workspace",
            "account_points_account",
            "account_customer_invitation",
        )
    }


# ---------------------------------------------------------------------------
# 1. 正常注册：真的开出了一整套东西
# ---------------------------------------------------------------------------


class TestRegistersAccount:
    def test_creates_tenant_workspace_capabilities_points(self, env: _Env) -> None:
        result = _register()

        assert result.account_name == ACCOUNT
        assert result.requires_login is True
        assert result.tenant_id.startswith("ten_")
        assert result.workspace_id.startswith("wsp_")
        assert result.library_id == "lib_reg"
        assert result.notes == []

        tenant = env.db.fetch("account_tenant", tenant_id=result.tenant_id)
        assert tenant is not None and tenant["status"] == "active"
        ws = env.db.fetch("account_workspace", workspace_id=result.workspace_id)
        assert ws is not None and ws["name"] == reg_route.DEFAULT_WORKSPACE_NAME
        # 32 行能力矩阵：少一行就意味着该租户某些接口必然 403
        assert env.db.count("account_role_capability", tenant_id=result.tenant_id) == 32
        points = env.db.fetch("account_points_account", tenant_id=result.tenant_id)
        assert points is not None
        assert int(points["total_points"]) == 0
        assert int(points["reserved_points"]) == 0

    def test_account_row_carries_hashed_password(self, env: _Env) -> None:
        _register(display_name="爱丽丝")

        row = env.db.fetch("account_account", account_name=ACCOUNT)
        assert row is not None
        assert row["status"] == "enabled"
        assert row["display_name"] == "爱丽丝"
        assert row["credential_version"] == 1
        # 库里**不是明文**，且能用明文校验通过
        assert row["password_hash"] != PASSWORD
        assert verify_password(row["password_hash"], PASSWORD) is True
        assert verify_password(row["password_hash"], "wrong-password-x") is False

    def test_membership_is_admin(self, env: _Env) -> None:
        result = _register()

        rows = env.db.conn.execute(
            'SELECT tenant_id, account_id, role_code, status FROM "account_membership"'
        ).fetchall()
        assert len(rows) == 1
        tenant_id, account_id, role_code, status = rows[0]
        assert tenant_id == result.tenant_id
        assert role_code == DEFAULT_ADMIN_ROLE
        assert status == "active"
        # 账号确实是自己那条
        acc = env.db.fetch("account_account", account_name=ACCOUNT)
        assert acc is not None and acc["account_id"] == account_id

    def test_no_invitation_row(self, env: _Env) -> None:
        """自助注册**不发邀请**：账号自己建、直挂成员关系。

        多发一条 pending 邀请的后果：管理员列表里永远挂着一张没人领的链接。
        """
        _register()
        assert env.db.count("account_customer_invitation") == 0

    def test_writes_audit_row(self, env: _Env) -> None:
        """注册要留痕：「这个租户是被谁注册出来的」。"""
        result = _register()

        row = env.db.fetch("account_security_audit", action="account.registered")
        assert row is not None
        assert row["decision"] == "allow"
        assert row["reason_code"] == "OK"
        assert row["actor_type"] == "customer"
        assert row["tenant_id"] == result.tenant_id
        # 账号名只落 hash，不落明文
        assert ACCOUNT not in row["safe_metadata"]
        assert row["command_id"] is None

    def test_idempotency_header_beats_body_command_id(self, env: _Env) -> None:
        _register(
            headers={"idempotency-key": "cmd_header"},
            command_id="cmd_body",
        )

        row = env.db.fetch("account_security_audit", action="account.registered")
        assert row is not None and row["command_id"] == "cmd_header"

    def test_body_command_id_used_when_header_absent(self, env: _Env) -> None:
        _register(command_id="cmd_body")

        row = env.db.fetch("account_security_audit", action="account.registered")
        assert row is not None and row["command_id"] == "cmd_body"

    def test_workspace_name_can_be_chosen(self, env: _Env) -> None:
        result = _register(workspace_name="主工作空间")

        ws = env.db.fetch("account_workspace", workspace_id=result.workspace_id)
        assert ws is not None and ws["name"] == "主工作空间"
        # 默认素材库沿用工作空间名（与 tenant.create 的执行器同一口径）
        assert env.port.calls[0]["library_name"] == "主工作空间"

    def test_two_registrations_are_isolated(self, env: _Env) -> None:
        first = _register(account_name="alice.reg", tenant_name="爱丽丝工作室")
        second = _register(account_name="bob.reg", tenant_name="鲍勃工作室")

        assert first.tenant_id != second.tenant_id
        assert first.workspace_id != second.workspace_id
        assert env.db.count("account_tenant") == 2
        assert env.db.count("account_account") == 2
        assert env.db.count("account_membership") == 2
        # 每个租户各 32 行能力，不共享
        assert env.db.count("account_role_capability") == 64


# ---------------------------------------------------------------------------
# 2. 注册完能登录（归一与登录同一口径）
# ---------------------------------------------------------------------------


class TestLoginAfterRegistration:
    def test_normalized_name_matches_login_normalization(self, env: _Env) -> None:
        """注册与登录对登录名的归一口径必须一致，否则「注册完登不进去」。"""
        result = _register(account_name="  Alice.Reg  ")
        assert result.account_name == ACCOUNT

        login_name = LoginRequest(
            account_name="ALICE.REG", password=PASSWORD, nonce="nonce-12345678"
        ).account_name
        assert login_name == ACCOUNT

        loaded = _run(
            AccountRepository().get_account_by_name(
                SqliteSession(env.db.conn), login_name
            )
        )
        assert loaded is not None
        assert verify_password(loaded.password_hash, PASSWORD) is True

    def test_membership_visible_through_account_repository(self, env: _Env) -> None:
        _register()

        row = env.db.fetch("account_account", account_name=ACCOUNT)
        assert row is not None
        memberships = _run(
            AccountRepository().list_memberships(
                SqliteSession(env.db.conn), row["account_id"]
            )
        )
        assert len(memberships) == 1
        assert memberships[0].role_code == DEFAULT_ADMIN_ROLE
        assert memberships[0].status.value == "active"


# ---------------------------------------------------------------------------
# 3. 冲突：登录名 / 租户名
# ---------------------------------------------------------------------------


class TestConflicts:
    def test_duplicate_account_name_is_409(self, env: _Env) -> None:
        _register()
        before = _rows(env.db)

        with pytest.raises(ConflictError) as excinfo:
            _register(tenant_name="另一个工作室")

        assert excinfo.value.data.reason is ReasonCode.UNIQUE_CONFLICT
        assert "已被注册" in str(excinfo.value.message)
        assert _rows(env.db) == before

    def test_duplicate_account_name_is_case_insensitive(self, env: _Env) -> None:
        """归一后同名就是同一个账号（登录按归一名字查）。"""
        _register()

        with pytest.raises(ConflictError):
            _register(account_name="ALICE.REG", tenant_name="另一个工作室")

    def test_duplicate_tenant_name_is_409(self, env: _Env) -> None:
        """**安全边界**：``tenant_id`` 由归一名称派生，同名注册不得落进别人的租户。

        不拦的话，第二个注册者会以 ``admin`` 成为**第一个人租户**的成员。
        """
        first = _register()
        before = _rows(env.db)

        with pytest.raises(ConflictError) as excinfo:
            _register(account_name="bob.reg", tenant_name=TENANT)

        assert excinfo.value.data.reason is ReasonCode.UNIQUE_CONFLICT
        assert "已被使用" in str(excinfo.value.message)
        assert _rows(env.db) == before
        # 第一个人的租户里没有多出成员
        assert (
            env.db.count("account_membership", tenant_id=first.tenant_id) == 1
        )

    def test_integrity_error_becomes_conflict(
        self, env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """并发兜底：两个请求同时注册同一登录名时唯一键会抛 ``IntegrityError``。

        这条把 ``create_account`` 换成直接抛，验证转换发生在路由里
        （真库上先查后插之间确有窗口，靠的唯一键就是这一步）。
        """

        async def _boom(*_args: Any, **_kwargs: Any) -> str:
            raise IntegrityError("INSERT", {}, Exception("duplicate entry"))

        monkeypatch.setattr(AccountRepository, "create_account", _boom)

        with pytest.raises(ConflictError) as excinfo:
            _register()

        assert excinfo.value.data.reason is ReasonCode.UNIQUE_CONFLICT


# ---------------------------------------------------------------------------
# 4. 参数校验：不合格时一次写库都不发生
# ---------------------------------------------------------------------------


class TestValidation:
    def test_short_password_rejected(self, env: _Env) -> None:
        with pytest.raises(PydanticValidationError):
            _body(password="short-pw-1")  # 11 字符
        assert env.db.count("account_tenant") == 0

    def test_weak_password_rejected_by_hash(self, env: _Env) -> None:
        """长度够但过于简单：``hash_password`` 抛，此时一行都还没写。"""
        before = _rows(env.db)

        with pytest.raises(ValidationError) as excinfo:
            _register(password="aaaaaaaaaaaa")

        assert "简单" in str(excinfo.value.message)
        assert _rows(env.db) == before

    @pytest.mark.parametrize("name", ["ab", "  a ", "alice reg", "a\tb c"])
    def test_bad_account_name_rejected(self, env: _Env, name: str) -> None:
        with pytest.raises(PydanticValidationError):
            _body(account_name=name)
        assert env.db.count("account_account") == 0

    def test_blank_tenant_name_rejected(self, env: _Env) -> None:
        with pytest.raises(PydanticValidationError):
            _body(tenant_name="   ")
        assert env.db.count("account_tenant") == 0

    def test_extra_field_forbidden(self, env: _Env) -> None:
        """客户端自报 ``role_code`` / ``tenant_id`` 一律拒（服务端说了算）。"""
        with pytest.raises(PydanticValidationError):
            _body(role_code="viewer")
        with pytest.raises(PydanticValidationError):
            _body(tenant_id="ten_from_client")

    def test_unknown_engine_is_503(self, env: _Env) -> None:
        with pytest.raises(DependencyUnavailableError) as excinfo:
            _register(engine=None)

        assert excinfo.value.data.reason is ReasonCode.DEPENDENCY_TIMEOUT


# ---------------------------------------------------------------------------
# 5. asset 侧：建库失败不回滚账号，如实 null + notes
# ---------------------------------------------------------------------------


class TestLibraryStage:
    def test_library_failure_keeps_account(self, env: _Env) -> None:
        env.port.fail = True

        result = _register()

        assert result.library_id is None
        assert any("素材库" in n for n in result.notes)
        # 账号与租户仍然是好的：asset 是独立事务，失败不倒灌 account
        assert env.db.count("account_account") == 1
        assert env.db.count("account_tenant") == 1
        assert env.db.count("account_membership") == 1
        # 账号可登录（库里的口令 hash 与明文匹配）
        loaded = _run(
            AccountRepository().get_account_by_name(
                SqliteSession(env.db.conn), ACCOUNT
            )
        )
        assert loaded is not None
        assert verify_password(loaded.password_hash, PASSWORD) is True

    def test_no_port_says_so(
        self, env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(reg_route, "_library_port", lambda _request: None)

        result = _register()

        assert result.library_id is None
        assert any("/assets" in n for n in result.notes)
        assert env.db.count("account_account") == 1

# ---------------------------------------------------------------------------
# 6. IP 维度限流（RegistrationRateLimiter，15 分钟窗口 5 次）
# ---------------------------------------------------------------------------


class _FakeSettings:
    """只带限流需要的字段（environment）。"""

    class environment:  # noqa: N801
        value = "dev"


class _FakeCache:
    """最小 Redis 语义（get/incr/expire/ttl/eval）。

    - ``eval`` 原子执行 reserve/release 的 Lua 语义（读改写内部不让出事件循环）；
    - ``get``/``incr``/``expire``/``ttl`` 每次调用都 ``await asyncio.sleep(0)``：
      若生产代码退回「先 check 再 record」的非原子写法，并发下会暴露竞态。
    """

    def __init__(self) -> None:
        self.store: dict[str, int] = {}
        self.ttls: dict[str, int] = {}
        self.fail = False
        self.eval_calls = 0

    async def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> Any:
        if self.fail:
            raise RuntimeError("redis down")
        await asyncio.sleep(0)
        self.eval_calls += 1
        k = keys_and_args[0]
        if "DECR" in script:
            cur = self.store.get(k, 0)
            if cur <= 0:
                return 0
            self.store[k] = cur - 1
            return self.store[k]
        if "INCR" in script:
            limit = int(keys_and_args[1])
            window = int(keys_and_args[2])
            cur = self.store.get(k, 0)
            if cur >= limit:
                ttl = self.ttls.get(k, -2)
                if ttl < 1:
                    ttl = window
                return [0, 0, ttl]
            new = cur + 1
            self.store[k] = new
            if new == 1:
                self.ttls[k] = window
            return [1, limit - new, 0]
        raise AssertionError(f"unexpected script: {script[:60]}")

    async def get(self, k: str) -> str | None:
        if self.fail:
            raise RuntimeError("redis down")
        await asyncio.sleep(0)
        v = self.store.get(k)
        return str(v) if v is not None else None

    async def incr(self, k: str) -> int:
        if self.fail:
            raise RuntimeError("redis down")
        await asyncio.sleep(0)
        self.store[k] = self.store.get(k, 0) + 1
        return self.store[k]

    async def expire(self, k: str, ttl: int, nx: bool = False) -> bool:
        if self.fail:
            raise RuntimeError("redis down")
        await asyncio.sleep(0)
        if nx and k in self.ttls:
            return False
        self.ttls[k] = ttl
        return True

    async def ttl(self, k: str) -> int:
        if self.fail:
            raise RuntimeError("redis down")
        await asyncio.sleep(0)
        return self.ttls.get(k, -2)


class TestRegistrationRateLimit:
    def test_blocks_after_max_and_writes_audit(self, env: _Env) -> None:
        cache = _FakeCache()
        settings = _FakeSettings()
        for i in range(5):
            _register(
                client_ip="9.9.9.9",
                cache=cache,
                settings=settings,
                account_name=f"user{i}",
                tenant_name=f"团队{i}",
            )
        assert env.db.count("account_account") == 5
        before_accounts = env.db.count("account_account")
        before_tenants = env.db.count("account_tenant")

        with pytest.raises(Exception) as excinfo:
            _register(
                client_ip="9.9.9.9",
                cache=cache,
                settings=settings,
                account_name="user6",
                tenant_name="团队6",
            )
        err = excinfo.value
        assert err.__class__.__name__ == "RateLimitedError"
        # 被限流时一行都不写（账号/租户都不新增）
        assert env.db.count("account_account") == before_accounts
        assert env.db.count("account_tenant") == before_tenants
        # 审计记了一条 rate_limited（decision=deny）
        audit = env.db.fetch(
            "account_security_audit", action="account.registration.rate_limited"
        )
        assert audit is not None
        assert audit["decision"] == "deny"
        assert audit["reason_code"] == "RATE_LIMITED"

    def test_other_ip_not_blocked(self, env: _Env) -> None:
        cache = _FakeCache()
        settings = _FakeSettings()
        for i in range(5):
            _register(
                client_ip="1.1.1.1",
                cache=cache,
                settings=settings,
                account_name=f"alpha{i}",
                tenant_name=f"甲{i}",
            )
        # 换一个 IP 照常能注册
        result = _register(
            client_ip="2.2.2.2",
            cache=cache,
            settings=settings,
            account_name="bob0",
            tenant_name="乙0",
        )
        assert result.account_name == "bob0"

    def test_conflict_does_not_consume_quota(self, env: _Env) -> None:
        """失败/冲突不计数：否则正常用户改个名字就被锁在注册之外。"""
        cache = _FakeCache()
        settings = _FakeSettings()
        _register(
            client_ip="3.3.3.3", cache=cache, settings=settings,
            account_name="same", tenant_name="同一团队",
        )
        for _ in range(6):
            with pytest.raises(ConflictError):
                _register(
                    client_ip="3.3.3.3", cache=cache, settings=settings,
                    account_name="same", tenant_name="另一个团队",
                )
        # 同一个 IP 依然能成功注册一个新账号（计数没被冲突消耗完）
        result = _register(
            client_ip="3.3.3.3", cache=cache, settings=settings,
            account_name="new.user", tenant_name="新团队",
        )
        assert result.account_name == "new.user"

    def test_fails_closed_when_redis_down(self, env: _Env) -> None:
        """Redis 故障是依赖不可用（503 E0007 + limiter_unavailable 审计），不是 429。"""
        broken = _FakeCache()
        broken.fail = True

        with pytest.raises(DependencyUnavailableError) as excinfo:
            _register(
                client_ip="4.4.4.4", cache=broken, settings=_FakeSettings(),
                account_name="xone", tenant_name="团1",
            )
        assert excinfo.value.data.reason is ReasonCode.DEPENDENCY_TIMEOUT
        assert _all_business_zero(env.db)
        # 依赖故障留痕：写 limiter_unavailable，不写 rate_limited
        audit = env.db.fetch(
            "account_security_audit",
            action="account.registration.limiter_unavailable",
        )
        assert audit is not None and audit["decision"] == "deny"
        assert audit["reason_code"] == "DEPENDENCY_UNAVAILABLE"
        assert _meta(audit)["http_status"] == 503
        assert _meta(audit)["error_code"] == "E0007"
        assert (
            env.db.count(
                "account_security_audit",
                action="account.registration.rate_limited",
            )
            == 0
        )


# ---------------------------------------------------------------------------
# 7. R2：限流依赖缺失 fail-closed（503 + 审计 + 业务表 0 行）
# ---------------------------------------------------------------------------


def _meta(row: dict[str, Any]) -> dict[str, Any]:
    raw = row["safe_metadata"]
    return json.loads(raw) if isinstance(raw, str) else raw


def _all_business_zero(db: SqliteDB) -> bool:
    return all(v == 0 for v in _rows(db).values())


class TestLimiterFailClosed:
    def test_missing_cache_settings_is_503_with_audit_and_no_rows(
        self, env: _Env
    ) -> None:
        """装配缺失（无 cache/settings）不得跳过限流，必须 503 且一行业务表不写。"""
        with pytest.raises(DependencyUnavailableError) as excinfo:
            _register(cache=None, settings=None)

        assert excinfo.value.data.reason is ReasonCode.DEPENDENCY_TIMEOUT
        assert _all_business_zero(env.db)
        assert env.db.count("account_security_audit") == 1
        audit = env.db.fetch(
            "account_security_audit",
            action="account.registration.limiter_unavailable",
        )
        assert audit is not None
        assert audit["decision"] == "deny"
        assert audit["reason_code"] == "DEPENDENCY_UNAVAILABLE"
        assert audit["actor_type"] == "anonymous"
        meta = _meta(audit)
        assert meta["http_status"] == 503
        assert meta["error_code"] == "E0007"
        assert meta["endpoint"] == "/api/v1/account/registrations"
        assert meta["method"] == "POST"
        # 不泄密：账号名/口令原文都不在审计里
        assert ACCOUNT not in audit["safe_metadata"]
        assert PASSWORD not in audit["safe_metadata"]

    def test_none_limiter_seam_is_fail_closed(
        self, env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """保留 ``_registration_limiter`` 测试替换点：返回 None 同样 503。"""
        monkeypatch.setattr(reg_route, "_registration_limiter", lambda _r: None)
        with pytest.raises(DependencyUnavailableError):
            _register()
        assert _all_business_zero(env.db)
        assert (
            env.db.count(
                "account_security_audit",
                action="account.registration.limiter_unavailable",
            )
            == 1
        )

    def test_limiter_exception_is_503_fail_closed(
        self, env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class _ExplodingLimiter:
            async def reserve(self, _ip: str) -> Any:
                raise RuntimeError("limiter down")

        monkeypatch.setattr(
            reg_route, "_registration_limiter", lambda _r: _ExplodingLimiter()
        )
        with pytest.raises(DependencyUnavailableError):
            _register()
        assert _all_business_zero(env.db)
        assert (
            env.db.count(
                "account_security_audit",
                action="account.registration.limiter_unavailable",
            )
            == 1
        )

    def test_redis_failure_is_503_with_limiter_unavailable_audit(
        self, env: _Env
    ) -> None:
        """Redis 故障 → 503 + limiter_unavailable 审计，且健康查询计入不可用数。"""
        from sparkrise.modules.account.application.queries.registration_health import (
            registration_health,
        )

        broken = _FakeCache()
        broken.fail = True
        with pytest.raises(DependencyUnavailableError) as excinfo:
            _register(cache=broken, settings=_FakeSettings())
        assert excinfo.value.data.reason is ReasonCode.DEPENDENCY_TIMEOUT
        assert excinfo.value.http_status == 503
        assert _all_business_zero(env.db)
        assert (
            env.db.count(
                "account_security_audit",
                action="account.registration.limiter_unavailable",
            )
            == 1
        )
        assert (
            env.db.count(
                "account_security_audit",
                action="account.registration.rate_limited",
            )
            == 0
        )
        view = _run(registration_health(SqliteSession(env.db.conn)))
        assert view.limiter_unavailable_count == 1
        assert view.rate_limited_count == 0


# ---------------------------------------------------------------------------
# 8. R2：原子配额占位与失败释放
# ---------------------------------------------------------------------------


class TestQuotaAtomicity:
    def test_concurrent_burst_caps_at_five(self, env: _Env) -> None:
        """MAX=5，10 个并发注册（不同账号/租户、同 IP）→ 恰 5 成功、5 个 429。

        变异验证：把 ``reserve`` 改成先 ``check`` 再后置 ``record``，并发下
        会 >5 个成功（假 cache 的 get/incr 会主动让出事件循环暴露竞态）。
        """
        cache = _FakeCache()
        settings = _FakeSettings()

        async def burst() -> list[Any]:
            calls = [
                reg_route.register_account(
                    body=_body(
                        account_name=f"burst{i}", tenant_name=f"突发团队{i}"
                    ),
                    request=_Request(
                        object(),
                        client_ip="10.0.0.1",
                        cache=cache,
                        settings=settings,
                    ),
                )
                for i in range(10)
            ]
            return list(await asyncio.gather(*calls, return_exceptions=True))

        outcomes = _run(burst())
        ok = [o for o in outcomes if isinstance(o, reg_route.RegistrationResult)]
        limited = [o for o in outcomes if isinstance(o, RateLimitedError)]
        assert len(ok) == 5
        assert len(limited) == 5
        assert env.db.count("account_account") == 5
        assert env.db.count("account_tenant") == 5
        assert (
            env.db.count(
                "account_security_audit",
                action="account.registration.rate_limited",
            )
            == 5
        )
        limiter = reg_route.RegistrationRateLimiter(cache, settings)
        assert cache.store[limiter._key("10.0.0.1")] == 5

    def test_reserve_happens_before_any_business_write(
        self, env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """占位必须发生在事务写库之前，且成功后不再调用后置 record。"""
        cache = _FakeCache()
        settings = _FakeSettings()
        real = reg_route.RegistrationRateLimiter(cache, settings)
        calls: list[tuple[str, int]] = []

        class _SpyLimiter:
            async def reserve(self, ip: str) -> Any:
                calls.append(("reserve", env.db.count("account_account")))
                return await real.reserve(ip)

            async def release(self, ip: str) -> None:
                calls.append(("release", env.db.count("account_account")))
                await real.release(ip)

            async def record(self, _ip: str) -> None:  # pragma: no cover
                raise AssertionError("route must not call post-commit record")

        monkeypatch.setattr(
            reg_route, "_registration_limiter", lambda _r: _SpyLimiter()
        )
        _register(client_ip="10.0.0.3")

        assert calls == [("reserve", 0)]
        assert env.db.count("account_account") == 1

    def test_conflicts_do_not_consume_quota(self, env: _Env) -> None:
        cache = _FakeCache()
        settings = _FakeSettings()
        _register(
            client_ip="3.3.3.3", cache=cache, settings=settings,
            account_name="same", tenant_name="同一团队",
        )
        for _ in range(4):
            with pytest.raises(ConflictError):
                _register(
                    client_ip="3.3.3.3", cache=cache, settings=settings,
                    account_name="same", tenant_name="另一个团队",
                )
        with pytest.raises(ConflictError):
            _register(
                client_ip="3.3.3.3", cache=cache, settings=settings,
                account_name="other.user", tenant_name="同一团队",
            )

        # 冲突全部释放了配额：还能再成功注册 4 次（累计 5 次）
        for i in range(4):
            result = _register(
                client_ip="3.3.3.3", cache=cache, settings=settings,
                account_name=f"fresh{i}", tenant_name=f"新团队{i}",
            )
            assert result.account_name == f"fresh{i}"
        with pytest.raises(RateLimitedError):
            _register(
                client_ip="3.3.3.3", cache=cache, settings=settings,
                account_name="fresh9", tenant_name="新团队9",
            )

    def test_weak_password_releases_quota(self, env: _Env) -> None:
        """口令校验失败（ValidationError）不消耗配额。"""
        cache = _FakeCache()
        settings = _FakeSettings()
        for _ in range(5):
            with pytest.raises(ValidationError):
                _register(
                    client_ip="3.3.3.4", cache=cache, settings=settings,
                    password="aaaaaaaaaaaa", tenant_name="团队W",
                )
        for i in range(5):
            result = _register(
                client_ip="3.3.3.4", cache=cache, settings=settings,
                account_name=f"weakok{i}", tenant_name=f"团队OK{i}",
            )
            assert result.account_name == f"weakok{i}"
        with pytest.raises(RateLimitedError):
            _register(
                client_ip="3.3.3.4", cache=cache, settings=settings,
                account_name="weakover", tenant_name="团队OVER",
            )

    def test_internal_failure_releases_quota(
        self, env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cache = _FakeCache()
        settings = _FakeSettings()
        monkeypatch.setattr(reg_route, "_library_port", lambda _r: env.port)
        orig = AccountRepository.create_account
        calls = {"n": 0}

        async def flaky(self: Any, session: Any, **kwargs: Any) -> str:
            calls["n"] += 1
            if calls["n"] <= 3:
                raise RuntimeError("db exploded")
            return await orig(self, session, **kwargs)

        monkeypatch.setattr(AccountRepository, "create_account", flaky)
        # 每次用不同的账号/租户名（sqlite 替身自动提交，不能靠回滚清掉租户行）
        for i in range(3):
            with pytest.raises(RuntimeError):
                _register(
                    client_ip="3.3.3.5", cache=cache, settings=settings,
                    account_name=f"boom.user{i}", tenant_name=f"团队B{i}",
                )
        failed = env.db.count(
            "account_security_audit", action="account.registration.failed"
        )
        assert failed == 3
        row = env.db.fetch(
            "account_security_audit", action="account.registration.failed"
        )
        assert row is not None
        assert row["reason_code"] == "INTERNAL_ERROR"
        assert _meta(row)["error_code"] == "E0006"
        assert _meta(row)["http_status"] == 500

        # 内部失败释放配额后，同 IP 仍可成功注册 5 次
        for i in range(5):
            result = _register(
                client_ip="3.3.3.5", cache=cache, settings=settings,
                account_name=f"afterboom{i}", tenant_name=f"团队A{i}",
            )
            assert result.account_name == f"afterboom{i}"

    def test_integrity_error_releases_quota(
        self, env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cache = _FakeCache()
        settings = _FakeSettings()
        orig = AccountRepository.create_account
        calls = {"n": 0}

        async def racing(self: Any, session: Any, **kwargs: Any) -> str:
            calls["n"] += 1
            if calls["n"] == 1:
                raise IntegrityError("INSERT", {}, Exception("duplicate entry"))
            return await orig(self, session, **kwargs)

        monkeypatch.setattr(AccountRepository, "create_account", racing)
        with pytest.raises(ConflictError):
            _register(
                client_ip="3.3.3.6", cache=cache, settings=settings,
                account_name="race.ie", tenant_name="团队IE",
            )
        for i in range(5):
            result = _register(
                client_ip="3.3.3.6", cache=cache, settings=settings,
                account_name=f"raceok{i}", tenant_name=f"团队R{i}",
            )
            assert result.account_name == f"raceok{i}"

    def test_library_failure_does_not_release_quota(self, env: _Env) -> None:
        """提交后建库失败属于开户成功：前置占位已生效，不得归还配额。"""
        cache = _FakeCache()
        settings = _FakeSettings()
        env.port.fail = True

        result = _register(
            client_ip="3.3.3.7", cache=cache, settings=settings,
            account_name="lib.fail.quota", tenant_name="团队Q",
        )
        assert result.library_id is None
        limiter = reg_route.RegistrationRateLimiter(cache, settings)
        assert cache.store[limiter._key("3.3.3.7")] == 1


# ---------------------------------------------------------------------------
# 9. R2：审计动作安全字段 + 健康查询接真路由
# ---------------------------------------------------------------------------


class TestRegistrationAuditAndHealth:
    def test_registration_audit_actions_registered_for_visibility(self) -> None:
        """写了审计动作必须进管理端可见性白名单，否则「写了但查不出来」。

        变异验证：从 ``admin_catalog._AUDIT_ACTIONS_ALL`` 删掉任一
        registration 动作，本用例变红。
        """
        from sparkrise.modules.account.api.admin_catalog import _AUDIT_ACTIONS_ALL
        from sparkrise.modules.account.infrastructure.persistence.audit_repository import (
            AuditAction,
        )

        registration_actions = {
            a.value
            for a in AuditAction
            if a.value.startswith("account.registration.")
            or a is AuditAction.ACCOUNT_REGISTERED
        }
        assert registration_actions <= _AUDIT_ACTIONS_ALL, (
            sorted(registration_actions - _AUDIT_ACTIONS_ALL)
        )

    def test_failed_registration_audit_is_safe(self, env: _Env) -> None:
        _register(account_name="alice.audit", tenant_name="审计团队")
        with pytest.raises(ConflictError):
            _register(
                headers={"idempotency-key": "cmd_fail"},
                account_name="alice.audit",
                tenant_name="另一个审计团队",
            )

        row = env.db.fetch(
            "account_security_audit", action="account.registration.failed"
        )
        assert row is not None
        assert row["decision"] == "deny"
        assert row["reason_code"] == "UNIQUE_CONFLICT"
        assert row["actor_type"] == "anonymous"
        assert row["command_id"] == "cmd_fail"
        meta = _meta(row)
        assert meta["error_code"] == "E0005"
        assert meta["http_status"] == 409
        assert meta["endpoint"] == "/api/v1/account/registrations"
        assert meta["account_name_hash"] == hash_identifier("alice.audit")
        raw = row["safe_metadata"]
        assert "alice.audit" not in raw
        assert PASSWORD not in raw

    def test_password_validation_failure_audit_is_safe(self, env: _Env) -> None:
        with pytest.raises(ValidationError):
            _register(password="aaaaaaaaaaaa")

        row = env.db.fetch(
            "account_security_audit", action="account.registration.failed"
        )
        assert row is not None
        assert row["reason_code"] == "VALIDATION_FAILED"
        meta = _meta(row)
        assert meta["error_code"] == "E0001"
        assert ACCOUNT not in row["safe_metadata"]
        assert "aaaaaaaaaaaa" not in row["safe_metadata"]

    def test_library_failure_audits(self, env: _Env) -> None:
        env.port.fail = True
        result = _register()

        registered = env.db.fetch(
            "account_security_audit", action="account.registered"
        )
        assert registered is not None
        assert _meta(registered)["library_status"] == "failed"
        assert registered["command_id"] is None

        failed = env.db.fetch(
            "account_security_audit",
            action="account.registration.library_failed",
        )
        assert failed is not None
        assert failed["tenant_id"] == result.tenant_id
        assert failed["decision"] == "deny"
        assert failed["reason_code"] == "INTERNAL_ERROR"
        meta = _meta(failed)
        assert meta["error_type"] == "RuntimeError"
        assert meta["library_status"] == "failed"
        # 异常消息/堆栈不得进审计
        assert "asset 不可用" not in failed["safe_metadata"]
        assert "Traceback" not in failed["safe_metadata"]
        assert ACCOUNT not in failed["safe_metadata"]

    def test_not_configured_library_status(
        self, env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(reg_route, "_library_port", lambda _r: None)
        result = _register()
        assert result.library_id is None

        registered = env.db.fetch(
            "account_security_audit", action="account.registered"
        )
        assert registered is not None
        assert _meta(registered)["library_status"] == "not_configured"
        assert (
            env.db.count(
                "account_security_audit",
                action="account.registration.library_failed",
            )
            == 0
        )

    def test_successful_library_status_created(self, env: _Env) -> None:
        _register()
        registered = env.db.fetch(
            "account_security_audit", action="account.registered"
        )
        assert registered is not None
        assert _meta(registered)["library_status"] == "created"

    def test_health_after_registration_flow(self, env: _Env) -> None:
        from sparkrise.modules.account.application.queries.registration_health import (
            registration_health,
        )

        # 1. 成功建库
        _register(account_name="health.ok", tenant_name="健康甲")
        # 2. 建库失败
        env.port.fail = True
        failed = _register(account_name="health.libfail", tenant_name="健康乙")
        env.port.fail = False
        # 3. 冲突失败
        with pytest.raises(ConflictError):
            _register(account_name="health.ok", tenant_name="健康丙")

        failed_row = env.db.fetch(
            "account_security_audit",
            action="account.registered",
            tenant_id=failed.tenant_id,
        )
        assert failed_row is not None
        occurred = datetime.fromisoformat(failed_row["occurred_at"])
        if occurred.tzinfo is None:
            occurred = occurred.replace(tzinfo=UTC)
        view = _run(
            registration_health(
                SqliteSession(env.db.conn),
                now=occurred + timedelta(seconds=120),
            )
        )
        assert view.registered_count == 2
        assert view.library_failed_count == 1
        assert view.library_pending_oldest_age_seconds == 120
        assert view.failed_count == 1
        assert view.rate_limited_count == 0
        assert view.limiter_unavailable_count == 0


# ---------------------------------------------------------------------------
# 10. R2：建库幂等、失败不重开、并发唯一性、参数注入
# ---------------------------------------------------------------------------


class TestLibraryIdempotencyAndRetry:
    def test_library_failure_then_retry_same_account_is_409(
        self, env: _Env
    ) -> None:
        env.port.fail = True
        first = _register(account_name="retry.user", tenant_name="重试团队")
        assert first.library_id is None
        assert env.db.count("account_account") == 1
        assert env.db.count("account_tenant") == 1

        env.port.fail = False
        with pytest.raises(ConflictError):
            _register(account_name="retry.user", tenant_name="重试团队")
        # 不新建租户、不重复开户、也不再调建库
        assert env.db.count("account_account") == 1
        assert env.db.count("account_tenant") == 1
        assert env.db.count("account_membership") == 1
        assert env.db.count("account_workspace") == 1
        assert env.port.calls == []

    def test_provision_library_failure_never_reopens_account(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sparkrise.modules.account.application.tenant_provisioning import (
            TenantProvisioner,
            TenantProvisionResult,
        )

        async def _boom(*_a: Any, **_kw: Any) -> Any:
            raise AssertionError("建库失败不得重开账户")

        monkeypatch.setattr(TenantProvisioner, "provision_account", _boom)

        result = TenantProvisionResult(
            tenant_id="ten_prov",
            tenant_name="开通",
            workspace_id="wsp_prov",
            workspace_name="默认工作空间",
            points_account_id="pts_prov",
            total_points=0,
            capability_rows=32,
            matrix_revision=1,
        )
        provisioner = TenantProvisioner(library_port=env_port_failing())
        out = asyncio.run(
            provisioner.provision_library(
                result, library_name="默认工作空间", engine=object()  # type: ignore[arg-type]
            )
        )
        assert out.library is None
        assert out.library_status == "failed"
        assert out.library_error_type == "RuntimeError"
        assert any("素材库" in n for n in out.notes)

    def test_repeated_provision_library_reuses_default_library(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sparkrise.modules.account.application.tenant_provisioning import (
            TenantProvisioner,
            TenantProvisionResult,
        )
        from sparkrise.modules.account.infrastructure.adapters.asset_library_provisioner import (
            AssetLibraryProvisioner,
        )
        from sparkrise.modules.asset.application import provisioning as asset_prov

        asset_db = SqliteDB(
            (
                "asset_library",
                "asset_business_hierarchy",
                "asset_business_node",
                "asset_business_node_closure",
            )
        )
        monkeypatch.setattr(
            asset_prov, "session_scope", lambda _engine: asset_db.session_factory()()
        )
        try:
            provisioner = TenantProvisioner(
                library_port=AssetLibraryProvisioner(object())
            )

            def _result() -> Any:
                return TenantProvisionResult(
                    tenant_id="ten_idem",
                    tenant_name="幂等团队",
                    workspace_id="wsp_idem",
                    workspace_name="默认工作空间",
                    points_account_id="pts_idem",
                    total_points=0,
                    capability_rows=32,
                    matrix_revision=1,
                )

            first = asyncio.run(
                provisioner.provision_library(
                    _result(), library_name="默认工作空间", engine=object()  # type: ignore[arg-type]
                )
            )
            second = asyncio.run(
                provisioner.provision_library(
                    _result(), library_name="默认工作空间", engine=object()  # type: ignore[arg-type]
                )
            )
            assert first.library is not None and second.library is not None
            assert first.library.library_id == second.library.library_id
            assert first.library_status == "created"
            assert first.library.created is True
            assert second.library.created is False
            assert asset_db.count("asset_library") == 1
            assert asset_db.count("asset_business_node") == 1
        finally:
            asset_db.close()


def env_port_failing() -> Any:
    class _FailingPort:
        async def create_default_library(self, **_kw: Any) -> Any:
            raise RuntimeError("asset 不可用")

    return _FailingPort()


class TestConcurrencyAndInjection:
    def test_same_account_concurrent_only_one_succeeds(self, env: _Env) -> None:
        cache = _FakeCache()
        settings = _FakeSettings()

        async def both() -> list[Any]:
            return list(
                await asyncio.gather(
                    reg_route.register_account(
                        body=_body(account_name="race.user", tenant_name="并发甲"),
                        request=_Request(
                            object(), client_ip="10.0.0.2", cache=cache, settings=settings
                        ),
                    ),
                    reg_route.register_account(
                        body=_body(account_name="race.user", tenant_name="并发乙"),
                        request=_Request(
                            object(), client_ip="10.0.0.2", cache=cache, settings=settings
                        ),
                    ),
                    return_exceptions=True,
                )
            )

        outcomes = _run(both())
        ok = [o for o in outcomes if isinstance(o, reg_route.RegistrationResult)]
        conflicts = [o for o in outcomes if isinstance(o, ConflictError)]
        assert len(ok) == 1 and len(conflicts) == 1
        assert env.db.count("account_account") == 1
        assert env.db.count("account_tenant") == 1
        assert env.db.count("account_membership") == 1
        # 失败请求释放了配额：只剩成功那 1 次
        limiter = reg_route.RegistrationRateLimiter(cache, settings)
        assert cache.store[limiter._key("10.0.0.2")] == 1

    def test_same_tenant_concurrent_only_one_succeeds(self, env: _Env) -> None:
        cache = _FakeCache()
        settings = _FakeSettings()

        async def both() -> list[Any]:
            return list(
                await asyncio.gather(
                    reg_route.register_account(
                        body=_body(account_name="ctenant.a", tenant_name="并发共享"),
                        request=_Request(
                            object(), client_ip="10.0.0.4", cache=cache, settings=settings
                        ),
                    ),
                    reg_route.register_account(
                        body=_body(account_name="ctenant.b", tenant_name="并发共享"),
                        request=_Request(
                            object(), client_ip="10.0.0.4", cache=cache, settings=settings
                        ),
                    ),
                    return_exceptions=True,
                )
            )

        outcomes = _run(both())
        ok = [o for o in outcomes if isinstance(o, reg_route.RegistrationResult)]
        conflicts = [o for o in outcomes if isinstance(o, ConflictError)]
        assert len(ok) == 1 and len(conflicts) == 1
        assert env.db.count("account_account") == 1
        assert env.db.count("account_tenant") == 1
        assert env.db.count("account_membership") == 1
        assert env.db.count("account_workspace") == 1
        assert env.db.count("account_role_capability") == 32

    def test_tenant_create_race_integrity_error_is_409_no_second_tenant(
        self, env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """模拟先查都落空的竞态：租户主键冲突 → 409，不产生第二租户/成员。"""
        from sparkrise.modules.account.infrastructure.persistence.tenant_repository import (
            TenantRepository,
        )

        cache = _FakeCache()
        settings = _FakeSettings()
        _register(
            client_ip="10.0.0.5", cache=cache, settings=settings,
            account_name="tenant.owner", tenant_name="竞态团队",
        )

        async def _miss(self: Any, *_a: Any, **_kw: Any) -> None:
            return None

        async def _dup(self: Any, *_a: Any, **_kw: Any) -> None:
            raise IntegrityError("INSERT", {}, Exception("duplicate tenant pk"))

        monkeypatch.setattr(TenantRepository, "get", _miss)
        monkeypatch.setattr(TenantRepository, "create", _dup)

        with pytest.raises(ConflictError) as excinfo:
            _register(
                client_ip="10.0.0.5", cache=cache, settings=settings,
                account_name="tenant.intruder", tenant_name="竞态团队",
            )
        assert excinfo.value.data.reason is ReasonCode.UNIQUE_CONFLICT
        assert env.db.count("account_tenant") == 1
        assert env.db.count("account_account") == 1
        assert env.db.count("account_membership") == 1
        assert env.db.count("account_role_capability") == 32
        assert env.db.count("account_workspace") == 1
        limiter = reg_route.RegistrationRateLimiter(cache, settings)
        assert cache.store[limiter._key("10.0.0.5")] == 1

    @pytest.mark.parametrize(
        "field,value",
        [
            ("tenant_id", "ten_from_client"),
            ("account_id", "acct_from_client"),
            ("role_code", "viewer"),
        ],
    )
    def test_injected_fields_rejected_422_no_writes(
        self, env: _Env, field: str, value: str
    ) -> None:
        """body 带服务端决定的字段 → FastAPI 422（extra=forbid），一行不写。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        app = FastAPI()
        app.include_router(reg_route.router)
        client = TestClient(app)

        resp = client.post(
            "/api/v1/account/registrations",
            json={
                "account_name": "inject.user",
                "password": PASSWORD,
                "tenant_name": "注入团队",
                field: value,
            },
        )
        assert resp.status_code == 422, resp.text
        assert _all_business_zero(env.db)
        assert env.db.count("account_security_audit") == 0

        # 模型层同样拒绝（不依赖 HTTP 层才成立）
        with pytest.raises(PydanticValidationError):
            _body(**{field: value})
