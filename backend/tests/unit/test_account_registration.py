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
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.exc import IntegrityError

import sparkrise.common.db as db_mod
from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    ReasonCode,
    ValidationError,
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


def _register(
    engine: Any = object(),
    *,
    headers: dict[str, str] | None = None,
    client_ip: str | None = None,
    cache: Any = None,
    settings: Any = None,
    **over: Any,
) -> Any:
    """调真路由函数（缺陷在函数体里，绕过 HTTP 层）。"""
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
    """最小 Redis 语义（get/incr/expire/ttl/pipeline）。"""

    def __init__(self) -> None:
        self.store: dict[str, int] = {}
        self.ttl: dict[str, int] = {}

    async def get(self, k: str) -> str | None:
        v = self.store.get(k)
        return str(v) if v is not None else None

    async def incr(self, k: str) -> int:
        self.store[k] = self.store.get(k, 0) + 1
        return self.store[k]

    async def expire(self, k: str, ttl: int, nx: bool = False) -> bool:
        self.ttl.setdefault(k, ttl)
        return True

    async def ttl(self, k: str) -> int:
        return self.ttl.get(k, -2)

    def pipeline(self) -> "_FakePipeline":
        return _FakePipeline(self)


class _FakePipeline:
    def __init__(self, redis: _FakeCache) -> None:
        self._r = redis
        self._ops: list[tuple[str, tuple[Any, ...]]] = []

    def incr(self, k: str) -> "_FakePipeline":
        self._ops.append(("incr", (k,)))
        return self

    def expire(self, k: str, ttl: int, nx: bool = False) -> "_FakePipeline":
        self._ops.append(("expire", (k, ttl)))
        return self

    async def execute(self) -> list[Any]:
        out = []
        for name, args in self._ops:
            out.append(await getattr(self._r, name)(*args))
        return out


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
        class BrokenCache(_FakeCache):
            async def get(self, k: str) -> str | None:  # noqa: ARG002
                raise RuntimeError("redis down")

        with pytest.raises(Exception) as excinfo:
            _register(
                client_ip="4.4.4.4", cache=BrokenCache(), settings=_FakeSettings(),
                account_name="xone", tenant_name="团1",
            )
        assert excinfo.value.__class__.__name__ == "RateLimitedError"
        assert env.db.count("account_account") == 0
