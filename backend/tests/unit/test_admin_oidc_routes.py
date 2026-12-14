"""MG-01 / MG-02 路由层测试（`admin_routes.oidc_start` / `oidc_callback`）。

依据：
- `03:267`（MG-01）：固定受信 issuer/redirect，创建一次性 state/nonce/PKCE
- `03:268`（MG-02）：服务端兑换 + 完整 OIDC/MFA 验证后签发 platform_admin Cookie
- `31:174`：callback 303 仅 console 白名单路径
- `03:307`：回调日志脱敏；`27:71`：MFA 声明缺失即拒

真实链路：HTTP 层走 `httpx.ASGITransport` 打到
`tests/support/mock_oidc_provider.py`（真 RSA 签名 + 真 TOTP），
数据库走 `tests/unit/_sqlite_session.py`（表结构从 `db/ddl-*.sql` 转出，
列名写错会直接红）。
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ForbiddenError,
    ReasonCode,
    UnauthenticatedError,
)
from sparkrise.modules.account.api import admin_routes
from sparkrise.modules.account.application import oidc_flow
from tests.support import mock_oidc_provider as idp

from ._sqlite_session import SqliteDB

TABLES = ("account_platform_operator",)

ISSUER = idp.ISSUER
SUBJECT = "sub-alpha"


# ---------------------------------------------------------------------------
# 替身
# ---------------------------------------------------------------------------


class FakeRedis:
    """会话/state 用到的命令子集（含 ``getdel`` 的一次性语义）。"""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttl: dict[str, int | None] = {}

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        if nx and key in self.data:
            return False
        self.data[key] = value
        self.ttl[key] = ex
        return True

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def getdel(self, key: str) -> str | None:
        return self.data.pop(key, None)

    async def delete(self, key: str) -> None:
        self.data.pop(key, None)


class PatchedOidcClient(oidc_flow.OidcClient):
    """把 token/JWKS 请求指向进程内 mock IdP（不打网络）。"""

    def __init__(self, config: oidc_flow.OidcConfig) -> None:
        super().__init__(config, transport=httpx.ASGITransport(app=idp.app))


def _settings(**overrides) -> Settings:
    base: dict[str, Any] = dict(
        release_id="test",
        db_user="test",
        db_password="test-db-password",  # noqa: S106 —— 单测
        redis_cache_password="test-cache-password",  # noqa: S106
        redis_work_password="test-work-password",  # noqa: S106
        oidc_issuer=ISSUER,
        oidc_client_id=idp.CLIENT_ID,
        oidc_client_secret=idp.CLIENT_SECRET,
        oidc_redirect_uri=idp.REDIRECT_URI,
        oidc_authorize_endpoint=ISSUER + idp.AUTHORIZE_PATH,
        oidc_token_endpoint=ISSUER + idp.TOKEN_PATH,
        oidc_jwks_uri=ISSUER + idp.JWKS_PATH,
    )
    base.update(overrides)
    return Settings(**base)


def _request(cache: FakeRedis, *, settings: Settings | None = None, cookies=None):
    sr = SimpleNamespace(
        settings=settings or _settings(),
        cache=cache,
        engine=object(),  # session_scope 已被 monkeypatch，不真的连库
    )
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(sr=sr)),
        cookies=cookies or {},
        state=SimpleNamespace(),
    )


@pytest.fixture()
def db() -> SqliteDB:
    d = SqliteDB(TABLES)
    d.seed(
        "account_platform_operator",
        operator_id="opr_alpha",
        linked_account_id=None,
        oidc_issuer=ISSUER,
        oidc_subject=SUBJECT,
        display_name="Alpha",
        role_codes=json.dumps(["platform_admin"]),
        status="active",
        permission_version=1,
        last_login_at=None,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
        revision=1,
    )
    try:
        yield d
    finally:
        d.close()


@pytest.fixture()
def wired(monkeypatch, db: SqliteDB):
    """把 ``session_scope`` 与 ``OidcClient`` 换成测试替身。"""
    import sparkrise.common.db as db_mod

    monkeypatch.setattr(db_mod, "session_scope", lambda _engine: db.session_factory()())
    monkeypatch.setattr(admin_routes, "OidcClient", PatchedOidcClient)
    idp.reset()
    yield
    idp.reset()


@pytest.fixture()
def cache() -> FakeRedis:
    return FakeRedis()


async def _authorize(
    state: str, nonce: str, challenge: str, *, hint: str = "alpha", password: str = "pw-alpha"
) -> str:
    """在 mock IdP 完成登录（含真 TOTP），返回授权码。"""
    transport = httpx.ASGITransport(app=idp.app)
    async with httpx.AsyncClient(
        transport=transport, base_url=ISSUER, follow_redirects=False
    ) as browser:
        resp = await browser.get(
            idp.AUTHORIZE_PATH,
            params={
                "client_id": idp.CLIENT_ID,
                "redirect_uri": idp.REDIRECT_URI,
                "response_type": "code",
                "scope": "openid profile",
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "login_hint": hint,
                "password": password,
                "totp": idp.totp(idp.USERS[hint].totp_secret)
                if idp.USERS[hint].totp_secret
                else "",
            },
        )
    location = resp.headers.get("location", "")
    assert "code=" in location, location
    return location.split("code=")[1].split("&")[0]


# ---------------------------------------------------------------------------
# 未配置 → 503（`TestOidcNotWired` 的语义走配置路径再验一遍）
# ---------------------------------------------------------------------------


class TestNotConfigured:
    @pytest.mark.asyncio
    async def test_start_503_when_oidc_missing(self, cache: FakeRedis) -> None:
        unconfigured = _settings(oidc_issuer="", oidc_client_id="")
        req = _request(cache, settings=unconfigured)
        with pytest.raises(DependencyUnavailableError) as ei:
            await admin_routes.oidc_start(request=req, purpose="login")
        assert ei.value.data.reason is ReasonCode.NOT_IMPLEMENTED

    @pytest.mark.asyncio
    async def test_callback_503_when_oidc_missing(self, cache: FakeRedis) -> None:
        unconfigured = _settings(oidc_jwks_uri="")
        req = _request(cache, settings=unconfigured)
        with pytest.raises(DependencyUnavailableError) as ei:
            await admin_routes.oidc_callback(request=req, code="c", state="s")
        assert ei.value.data.reason is ReasonCode.NOT_IMPLEMENTED


# ---------------------------------------------------------------------------
# MG-01：起点
# ---------------------------------------------------------------------------


class TestOidcStart:
    @pytest.mark.asyncio
    async def test_returns_pkce_s256_and_stores_state(
        self, wired, cache: FakeRedis
    ) -> None:
        req = _request(cache)
        view = await admin_routes.oidc_start(request=req, purpose="login")
        assert view.code_challenge_method == "S256"
        assert len(view.state) >= 32
        assert len(view.nonce) >= 32
        assert view.location.startswith(ISSUER + idp.AUTHORIZE_PATH)
        assert "code_challenge_method=S256" in view.location
        assert "plain" not in view.location
        # state 只是摘要在 Redis 里
        assert view.state not in "".join(cache.data)
        assert len(cache.data) == 1
        assert list(cache.ttl.values()) == [600]

    @pytest.mark.asyncio
    async def test_step_up_requires_current_operator(
        self, wired, cache: FakeRedis
    ) -> None:
        """step_up 必须绑当前 operator：没有后台会话就该 401，不能当匿名登录。"""
        req = _request(cache)
        with pytest.raises(UnauthenticatedError) as ei:
            await admin_routes.oidc_start(request=req, purpose="step_up")
        assert ei.value.data.reason is ReasonCode.AUTH_SESSION_EXPIRED

    @pytest.mark.asyncio
    async def test_step_up_records_operator_and_previous_auth_time(
        self, wired, cache: FakeRedis
    ) -> None:
        from sparkrise.modules.account.application.admin_session_service import (
            AdminSessionService,
            admin_cookie_attrs,
        )

        settings = _settings()
        sessions = AdminSessionService(cache, settings)
        issued = await sessions.issue(
            operator_id="opr_alpha",
            role_codes=("platform_admin",),
            permission_version=1,
            oidc_issuer=ISSUER,
            oidc_subject=SUBJECT,
            acr=idp.ACR_MFA,
            amr=("pwd", "totp"),
        )
        req = _request(cache, settings=settings, cookies={admin_cookie_attrs(
            datetime.now(UTC), value=issued.token
        )["key"]: issued.token})
        view = await admin_routes.oidc_start(request=req, purpose="step_up")
        # state 记录里必须带上 operator 与「当前 auth_time」
        raw = cache.data[
            next(k for k in cache.data if "oidc-state" in k)
        ]
        record = json.loads(raw)
        assert record["purpose"] == "step_up"
        assert record["operator_id"] == "opr_alpha"
        assert float(record["prev_auth_time"]) > 0
        assert view.state not in json.dumps(record)


# ---------------------------------------------------------------------------
# MG-02：回调
# ---------------------------------------------------------------------------


class TestOidcCallback:
    @pytest.mark.asyncio
    async def test_happy_path_sets_cookie_and_redirects(
        self, wired, cache: FakeRedis, db: SqliteDB
    ) -> None:
        req = _request(cache)
        view = await admin_routes.oidc_start(request=req, purpose="login")
        code = await _authorize(view.state, view.nonce, view.code_challenge)

        resp = await admin_routes.oidc_callback(
            request=req, code=code, state=view.state
        )
        assert resp.status_code == 303
        assert resp.headers["location"] == "/tenants"
        cookie = resp.headers["set-cookie"]
        assert cookie.startswith("__Host-sr_admin=")
        assert "HttpOnly" in cookie
        assert "Secure" in cookie
        assert "SameSite=strict" in cookie or "SameSite=Strict" in cookie
        # 会话真的落库（Redis）且含 MFA 标记
        session_keys = [k for k in cache.data if k.startswith("sr:admin_session:v1:")]
        assert len(session_keys) == 1
        session = json.loads(cache.data[session_keys[0]])
        assert "totp" in session["amr"]
        assert session["operator_id"] == "opr_alpha"
        # last_login_at 被记录（「通过 MFA 并建立会话时间」）
        row = db.fetch("account_platform_operator", operator_id="opr_alpha")
        assert row is not None and row["last_login_at"] is not None

    @pytest.mark.asyncio
    async def test_state_is_single_use(self, wired, cache: FakeRedis) -> None:
        req = _request(cache)
        view = await admin_routes.oidc_start(request=req, purpose="login")
        code = await _authorize(view.state, view.nonce, view.code_challenge)
        await admin_routes.oidc_callback(request=req, code=code, state=view.state)
        with pytest.raises(UnauthenticatedError) as ei:
            await admin_routes.oidc_callback(request=req, code=code, state=view.state)
        assert ei.value.data.reason is ReasonCode.AUTH_CSRF_INVALID

    @pytest.mark.asyncio
    async def test_return_to_attack_falls_back_to_default(
        self, wired, cache: FakeRedis
    ) -> None:
        for evil in ("https://evil.com", "//evil.com", "/\\evil.com"):
            req = _request(cache)
            view = await admin_routes.oidc_start(
                request=req, purpose="login", return_to=evil
            )
            code = await _authorize(view.state, view.nonce, view.code_challenge)
            resp = await admin_routes.oidc_callback(
                request=req, code=code, state=view.state
            )
            assert resp.headers["location"] == "/tenants", evil

    @pytest.mark.asyncio
    async def test_internal_return_to_is_honoured(
        self, wired, cache: FakeRedis
    ) -> None:
        req = _request(cache)
        view = await admin_routes.oidc_start(
            request=req, purpose="login", return_to="/operations/opr_1"
        )
        code = await _authorize(view.state, view.nonce, view.code_challenge)
        resp = await admin_routes.oidc_callback(request=req, code=code, state=view.state)
        assert resp.headers["location"] == "/operations/opr_1"

    @pytest.mark.asyncio
    async def test_mfa_less_token_rejected(
        self, wired, cache: FakeRedis
    ) -> None:
        """amr 只有 pwd → 403 AUTH_MFA_REQUIRED，**不签发会话**。"""
        idp.state().forge["claims"] = {"amr": ["pwd"], "acr": idp.ACR_PWD}
        req = _request(cache)
        view = await admin_routes.oidc_start(request=req, purpose="login")
        code = await _authorize(view.state, view.nonce, view.code_challenge)
        with pytest.raises(ForbiddenError) as ei:
            await admin_routes.oidc_callback(request=req, code=code, state=view.state)
        assert ei.value.data.reason is ReasonCode.AUTH_MFA_REQUIRED
        assert not [k for k in cache.data if k.startswith("sr:admin_session:v1:")]

    @pytest.mark.asyncio
    async def test_unknown_identity_rejected(self, wired, cache: FakeRedis, db) -> None:
        """IdP 认证通过但 operator 没绑定（或已停用）→ 403，不泄漏存在性。"""
        idp.state().forge["claims"] = {"sub": "sub-nobody"}
        req = _request(cache)
        view = await admin_routes.oidc_start(request=req, purpose="login")
        code = await _authorize(view.state, view.nonce, view.code_challenge)
        with pytest.raises(ForbiddenError) as ei:
            await admin_routes.oidc_callback(request=req, code=code, state=view.state)
        assert ei.value.data.reason is ReasonCode.AUTH_SCOPE_MISSING

    @pytest.mark.asyncio
    async def test_suspended_operator_rejected(
        self, wired, cache: FakeRedis, db: SqliteDB
    ) -> None:
        db.conn.execute(
            "UPDATE account_platform_operator SET status = 'suspended'"
            " WHERE operator_id = 'opr_alpha'"
        )
        req = _request(cache)
        view = await admin_routes.oidc_start(request=req, purpose="login")
        code = await _authorize(view.state, view.nonce, view.code_challenge)
        with pytest.raises(ForbiddenError) as ei:
            await admin_routes.oidc_callback(request=req, code=code, state=view.state)
        assert ei.value.data.reason is ReasonCode.AUTH_SCOPE_MISSING

    @pytest.mark.asyncio
    async def test_idp_error_param_rejected(self, wired, cache: FakeRedis) -> None:
        req = _request(cache)
        view = await admin_routes.oidc_start(request=req, purpose="login")
        with pytest.raises(UnauthenticatedError):
            await admin_routes.oidc_callback(
                request=req, code=None, state=view.state, error="access_denied"
            )

    @pytest.mark.asyncio
    async def test_step_up_token_for_other_operator_rejected(
        self, wired, cache: FakeRedis
    ) -> None:
        """step_up 必须回到同一个 IdP 主体：换 subject 就是换了人。"""
        from sparkrise.modules.account.application.admin_session_service import (
            AdminSessionService,
            admin_cookie_attrs,
        )

        settings = _settings()
        sessions = AdminSessionService(cache, settings)
        issued = await sessions.issue(
            operator_id="opr_alpha",
            role_codes=("platform_admin",),
            permission_version=1,
            oidc_issuer=ISSUER,
            oidc_subject=SUBJECT,
            acr=idp.ACR_MFA,
            amr=("pwd", "totp"),
        )
        key = admin_cookie_attrs(datetime.now(UTC), value=issued.token)["key"]
        req = _request(cache, settings=settings, cookies={key: issued.token})
        view = await admin_routes.oidc_start(request=req, purpose="step_up")

        # 换一个人来完成 IdP 认证（auth_time 给足「更新」，以便走到绑定校验）
        idp.state().forge["claims"] = {
            "sub": "sub-someone-else",
            "auth_time": int(time.time()) + 1,
        }
        code = await _authorize(view.state, view.nonce, view.code_challenge)
        with pytest.raises(ForbiddenError) as ei:
            await admin_routes.oidc_callback(request=req, code=code, state=view.state)
        assert ei.value.data.reason is ReasonCode.AUTH_REALM_MISMATCH

    @pytest.mark.asyncio
    async def test_step_up_replayed_old_auth_time_rejected(
        self, wired, cache: FakeRedis
    ) -> None:
        """`03:297`「step_up 强制新的 MFA」：旧 auth_time 的重放不算再认证。"""
        from sparkrise.modules.account.application.admin_session_service import (
            AdminSessionService,
            admin_cookie_attrs,
        )

        settings = _settings()
        sessions = AdminSessionService(cache, settings)
        issued = await sessions.issue(
            operator_id="opr_alpha",
            role_codes=("platform_admin",),
            permission_version=1,
            oidc_issuer=ISSUER,
            oidc_subject=SUBJECT,
            acr=idp.ACR_MFA,
            amr=("pwd", "totp"),
        )
        key = admin_cookie_attrs(datetime.now(UTC), value=issued.token)["key"]
        req = _request(cache, settings=settings, cookies={key: issued.token})
        view = await admin_routes.oidc_start(request=req, purpose="step_up")

        # token 的 auth_time 比发起时更旧 = 不是新的 MFA
        idp.state().forge["claims"] = {"auth_time": int(time.time()) - 120}
        code = await _authorize(view.state, view.nonce, view.code_challenge)
        with pytest.raises(ForbiddenError) as ei:
            await admin_routes.oidc_callback(request=req, code=code, state=view.state)
        assert ei.value.data.reason is ReasonCode.AUTH_MFA_REQUIRED

    @pytest.mark.parametrize(
        ("claims_override", "why"),
        [
            ({"aud": "some-other-client"}, "aud 不匹配"),
            ({"nonce": "not-the-issued-nonce"}, "nonce 不匹配"),
            ({"exp": int(time.time()) - 3600, "iat": int(time.time()) - 4000}, "已过期"),
            ({"iss": "https://evil-idp.test"}, "issuer 不匹配"),
        ],
    )
    @pytest.mark.asyncio
    async def test_claim_mismatch_rejected_with_401(
        self, wired, cache: FakeRedis, claims_override: dict, why: str
    ) -> None:
        """`03:297` 的四项必验 claim：任一项不符都不得签发会话。

        IdP 侧一切正常（签名真实、code 有效），只让 id_token 的某一项 claim 错——
        这样失败原因只能是被测的那条校验，签名不会先抛。
        """
        idp.state().forge["claims"] = claims_override
        req = _request(cache)
        view = await admin_routes.oidc_start(request=req, purpose="login")
        code = await _authorize(view.state, view.nonce, view.code_challenge)
        with pytest.raises(UnauthenticatedError) as ei:
            await admin_routes.oidc_callback(request=req, code=code, state=view.state)
        assert ei.value.data.reason is ReasonCode.AUTH_REALM_MISMATCH, why
        assert not [k for k in cache.data if k.startswith("sr:admin_session:v1:")], why
