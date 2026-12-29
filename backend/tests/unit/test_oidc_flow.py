"""OIDC 流程单测（`modules/account/application/oidc_flow.py`）。

覆盖合同里那几条「少一个就等于可伪造」的项：

| 项 | 依据 | 测试 |
| --- | --- | --- |
| state 一次性 | `03:267` 一次性 state/nonce | `TestStateStore` |
| PKCE 只 S256 | `03:297` | `TestAuthorizeUrl` |
| 回调只回站内路径 | 防开放重定向 | `TestSafeReturnTo` |
| 真 token 兑换 + 校验 | `03:268`、`31:174` | `TestEndToEndWithMockIdp` |
| amr 必须含 MFA | `03:297`、`27:71` | `TestMfaGate` |

端到端那条**不是**自签自验：token 由 `tests/support/mock_oidc_provider.py`
（真 RSA 签名 + RFC 6238 TOTP 第二因子）签发，本模块只做校验。
"""

from __future__ import annotations

import json
import time

import httpx
import pytest

from sparkrise.common.auth.oidc_jwt import IdTokenInvalid
from sparkrise.common.contracts.errors import (
    ForbiddenError,
    ReasonCode,
    UnauthenticatedError,
)
from sparkrise.modules.account.application.oidc_flow import (
    JWKS_CACHE_SECONDS,
    OidcClient,
    OidcConfig,
    OidcStateStore,
    require_fresh_auth,
    require_mfa,
    safe_return_to,
)
from tests.support import mock_oidc_provider as idp

# ---------------------------------------------------------------------------
# 替身
# ---------------------------------------------------------------------------


class FakeRedis:
    """只实现 state store 用到的四个命令（含 ``getdel`` 语义）。"""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}

    async def set(self, key: str, value: str, ex: int | None = None) -> None:  # noqa: A002
        self.data[key] = value
        self.ttls[key] = ex

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def getdel(self, key: str) -> str | None:
        return self.data.pop(key, None)

    async def delete(self, key: str) -> None:
        self.data.pop(key, None)


def _config(**overrides) -> OidcConfig:
    base = dict(
        issuer=idp.ISSUER,
        client_id=idp.CLIENT_ID,
        client_secret=idp.CLIENT_SECRET,
        redirect_uri=idp.REDIRECT_URI,
        authorize_endpoint=idp.ISSUER + idp.AUTHORIZE_PATH,
        token_endpoint=idp.ISSUER + idp.TOKEN_PATH,
        jwks_uri=idp.ISSUER + idp.JWKS_PATH,
        scope="openid profile",
        acr_values="",
        return_path="/tenants",
        timeout_seconds=5.0,
        state_ttl_seconds=600,
        max_auth_age_seconds=600,
    )
    base.update(overrides)
    return OidcConfig(**base)


@pytest.fixture()
def cache() -> FakeRedis:
    return FakeRedis()


@pytest.fixture(autouse=True)
def _reset_idp():
    idp.reset()
    yield
    idp.reset()


# ---------------------------------------------------------------------------
# state 一次性
# ---------------------------------------------------------------------------


class TestStateStore:
    @pytest.mark.asyncio
    async def test_roundtrip_and_single_use(self, cache: FakeRedis) -> None:
        store = OidcStateStore(cache, ttl_seconds=600)
        pending = await store.begin(
            _config(), purpose="login", return_to="/tenants?tab=x"
        )
        record = await store.consume(pending.state)
        assert record.purpose == "login"
        assert record.nonce == pending.nonce
        assert record.return_to == "/tenants?tab=x"
        # PKCE：verifier 只在服务端，challenge 与它必须对应（S256）
        challenge = __import__("base64").urlsafe_b64encode(
            __import__("hashlib").sha256(record.code_verifier.encode()).digest()
        ).rstrip(b"=").decode()
        assert challenge == pending.code_challenge

        # 第二次消费 = 重放 → 401
        with pytest.raises(UnauthenticatedError) as ei:
            await store.consume(pending.state)
        assert ei.value.data.reason is ReasonCode.AUTH_CSRF_INVALID

    @pytest.mark.asyncio
    async def test_state_not_stored_in_plaintext(self, cache: FakeRedis) -> None:
        """Redis key 里只能是 state 的摘要——泄库不等于能重放。"""
        store = OidcStateStore(cache, ttl_seconds=600)
        pending = await store.begin(_config(), purpose="login", return_to=None)
        assert pending.state not in "".join(cache.data)
        assert len(cache.data) == 1
        assert cache.ttls[next(iter(cache.data))] == 600

    @pytest.mark.asyncio
    async def test_unknown_state_rejected(self, cache: FakeRedis) -> None:
        store = OidcStateStore(cache, ttl_seconds=600)
        with pytest.raises(UnauthenticatedError) as ei:
            await store.consume("never-issued")
        assert ei.value.data.reason is ReasonCode.AUTH_CSRF_INVALID

    @pytest.mark.asyncio
    async def test_missing_state_rejected(self, cache: FakeRedis) -> None:
        store = OidcStateStore(cache, ttl_seconds=600)
        with pytest.raises(UnauthenticatedError):
            await store.consume(None)

    @pytest.mark.asyncio
    async def test_corrupt_record_rejected(self, cache: FakeRedis) -> None:
        store = OidcStateStore(cache, ttl_seconds=600)
        pending = await store.begin(_config(), purpose="login", return_to=None)
        # 篡改 Redis 里的记录（模拟存储被写坏/被人改）
        key = next(iter(cache.data))
        cache.data[key] = json.dumps({"purpose": "steal-the-console"})
        with pytest.raises(UnauthenticatedError):
            await store.consume(pending.state)

    @pytest.mark.asyncio
    async def test_step_up_records_operator_and_prev_auth_time(
        self, cache: FakeRedis
    ) -> None:
        store = OidcStateStore(cache, ttl_seconds=600)
        pending = await store.begin(
            _config(),
            purpose="step_up",
            return_to=None,
            operator_id="opr_1",
            prev_auth_time=1_700_000_000.0,
        )
        record = await store.consume(pending.state)
        assert record.operator_id == "opr_1"
        assert record.prev_auth_time == 1_700_000_000.0

    @pytest.mark.asyncio
    async def test_unknown_purpose_rejected(self, cache: FakeRedis) -> None:
        store = OidcStateStore(cache, ttl_seconds=600)
        with pytest.raises(ValueError):
            await store.begin(_config(), purpose="admin", return_to=None)


# ---------------------------------------------------------------------------
# 授权 URL / PKCE
# ---------------------------------------------------------------------------


class TestAuthorizeUrl:
    def test_url_carries_pkce_s256_and_nonce(self) -> None:
        from urllib.parse import parse_qs, urlparse

        url = _config().authorize_url(
            state="st", nonce="no", code_challenge="cc"
        )
        q = parse_qs(urlparse(url).query)
        assert q["code_challenge_method"] == ["S256"]
        assert q["code_challenge"] == ["cc"]
        assert q["nonce"] == ["no"]
        assert q["state"] == ["st"]
        assert q["response_type"] == ["code"]
        assert q["client_id"] == [idp.CLIENT_ID]
        assert q["redirect_uri"] == [idp.REDIRECT_URI]
        assert "plain" not in url

    def test_acr_values_only_when_configured(self) -> None:
        assert "acr_values" not in _config().authorize_url(
            state="s", nonce="n", code_challenge="c"
        )
        assert "acr_values" in _config(acr_values="urn:mfa").authorize_url(
            state="s", nonce="n", code_challenge="c"
        )


# ---------------------------------------------------------------------------
# 回调跳转目标（防开放重定向）
# ---------------------------------------------------------------------------


class TestSafeReturnTo:
    @pytest.mark.parametrize(
        "value",
        [
            "https://evil.com",
            "http://evil.com/x",
            "//evil.com",
            "/\\evil.com",
            "\\\\evil.com",
            "evil.com",
            "javascript:alert(1)",
            " /tenants",
            "/te\nnants",
            "",
            None,
            "/" + "a" * 600,
        ],
    )
    def test_rejected_values_fall_back(self, value: str | None) -> None:
        assert safe_return_to(value, "/tenants") == "/tenants"

    @pytest.mark.parametrize(
        "value", ["/tenants", "/tenants?tab=1", "/operations/opr_1", "/a/b/c"]
    )
    def test_internal_paths_kept(self, value: str) -> None:
        assert safe_return_to(value, "/tenants") == value


# ---------------------------------------------------------------------------
# 端到端：mock IdP 签，本模块验
# ---------------------------------------------------------------------------


class TestEndToEndWithMockIdp:
    @pytest.mark.asyncio
    async def test_full_flow_with_totp(self, cache: FakeRedis) -> None:
        config = _config()
        store = OidcStateStore(cache, ttl_seconds=600)
        pending = await store.begin(config, purpose="login", return_to="/tenants")
        record = await store.consume(pending.state)

        transport = httpx.ASGITransport(app=idp.app)
        async with httpx.AsyncClient(
            transport=transport, base_url=idp.ISSUER, follow_redirects=False
        ) as browser:
            resp = await browser.get(
                idp.AUTHORIZE_PATH,
                params={
                    "client_id": idp.CLIENT_ID,
                    "redirect_uri": idp.REDIRECT_URI,
                    "response_type": "code",
                    "scope": "openid profile",
                    "state": pending.state,
                    "nonce": pending.nonce,
                    "code_challenge": pending.code_challenge,
                    "code_challenge_method": "S256",
                    "login_hint": "alpha",
                    "password": "pw-alpha",
                    # 真 TOTP：mock IdP 按 RFC 6238 现算，这里用同一密钥算
                    "totp": idp.totp(idp.USERS["alpha"].totp_secret),
                },
            )
        assert resp.status_code == 302
        location = resp.headers["location"]
        assert location.startswith(idp.REDIRECT_URI)
        code = location.split("code=")[1].split("&")[0]

        client = OidcClient(config, transport=transport)
        id_token = await client.exchange_code(
            code=code, code_verifier=record.code_verifier
        )
        claims = await client.verify_id_token(id_token, nonce=record.nonce)
        require_mfa(claims)
        require_fresh_auth(claims, max_age_seconds=600)

        assert claims.issuer == idp.ISSUER
        assert claims.subject == "sub-alpha"
        assert claims.amr == ("pwd", "totp")
        assert claims.acr == idp.ACR_MFA

    @pytest.mark.asyncio
    async def test_wrong_code_verifier_rejected(self, cache: FakeRedis) -> None:
        """PKCE：verifier 不对 → IdP 拒绝兑换（400 invalid_grant）。"""
        config = _config()
        store = OidcStateStore(cache, ttl_seconds=600)
        pending = await store.begin(config, purpose="login", return_to=None)
        await store.consume(pending.state)
        transport = httpx.ASGITransport(app=idp.app)
        async with httpx.AsyncClient(
            transport=transport, base_url=idp.ISSUER, follow_redirects=False
        ) as browser:
            resp = await browser.get(
                idp.AUTHORIZE_PATH,
                params={
                    "client_id": idp.CLIENT_ID,
                    "redirect_uri": idp.REDIRECT_URI,
                    "response_type": "code",
                    "scope": "openid",
                    "state": pending.state,
                    "nonce": pending.nonce,
                    "code_challenge": pending.code_challenge,
                    "code_challenge_method": "S256",
                    "login_hint": "alpha",
                    "password": "pw-alpha",
                    "totp": idp.totp(idp.USERS["alpha"].totp_secret),
                },
            )
        code = resp.headers["location"].split("code=")[1].split("&")[0]
        client = OidcClient(config, transport=transport)
        with pytest.raises(UnauthenticatedError) as ei:
            await client.exchange_code(code=code, code_verifier="wrong-verifier")
        assert ei.value.data.reason is ReasonCode.AUTH_REALM_MISMATCH

    @pytest.mark.asyncio
    async def test_code_single_use(self, cache: FakeRedis) -> None:
        config = _config()
        store = OidcStateStore(cache, ttl_seconds=600)
        pending = await store.begin(config, purpose="login", return_to=None)
        record = await store.consume(pending.state)
        transport = httpx.ASGITransport(app=idp.app)
        async with httpx.AsyncClient(
            transport=transport, base_url=idp.ISSUER, follow_redirects=False
        ) as browser:
            resp = await browser.get(
                idp.AUTHORIZE_PATH,
                params={
                    "client_id": idp.CLIENT_ID,
                    "redirect_uri": idp.REDIRECT_URI,
                    "response_type": "code",
                    "scope": "openid",
                    "state": pending.state,
                    "nonce": pending.nonce,
                    "code_challenge": pending.code_challenge,
                    "code_challenge_method": "S256",
                    "login_hint": "alpha",
                    "password": "pw-alpha",
                    "totp": idp.totp(idp.USERS["alpha"].totp_secret),
                },
            )
        code = resp.headers["location"].split("code=")[1].split("&")[0]
        client = OidcClient(config, transport=transport)
        await client.exchange_code(code=code, code_verifier=record.code_verifier)
        with pytest.raises(UnauthenticatedError):
            await client.exchange_code(code=code, code_verifier=record.code_verifier)

    @pytest.mark.asyncio
    async def test_nonce_mismatch_after_real_exchange(self, cache: FakeRedis) -> None:
        """nonce 由服务端保管：拿 A 的 token 配 B 的 nonce 必须失败。"""
        config = _config()
        store = OidcStateStore(cache, ttl_seconds=600)
        pending = await store.begin(config, purpose="login", return_to=None)
        record = await store.consume(pending.state)
        transport = httpx.ASGITransport(app=idp.app)
        async with httpx.AsyncClient(
            transport=transport, base_url=idp.ISSUER, follow_redirects=False
        ) as browser:
            resp = await browser.get(
                idp.AUTHORIZE_PATH,
                params={
                    "client_id": idp.CLIENT_ID,
                    "redirect_uri": idp.REDIRECT_URI,
                    "response_type": "code",
                    "scope": "openid",
                    "state": pending.state,
                    "nonce": pending.nonce,
                    "code_challenge": pending.code_challenge,
                    "code_challenge_method": "S256",
                    "login_hint": "alpha",
                    "password": "pw-alpha",
                    "totp": idp.totp(idp.USERS["alpha"].totp_secret),
                },
            )
        code = resp.headers["location"].split("code=")[1].split("&")[0]
        client = OidcClient(config, transport=transport)
        id_token = await client.exchange_code(
            code=code, code_verifier=record.code_verifier
        )
        with pytest.raises(IdTokenInvalid) as ei:
            await client.verify_id_token(id_token, nonce="some-other-nonce")
        assert ei.value.code == "nonce_mismatch"

    @pytest.mark.asyncio
    async def test_wrong_issuer_config_rejected(self) -> None:
        """受控配置的 issuer 与 token 的 iss 不一致 → 拒（不能「谁都能当 IdP」）。"""
        config = _config(issuer="https://evil-idp.test")
        token = idp.make_jwt(
            {
                "iss": idp.ISSUER,
                "sub": "sub-alpha",
                "aud": idp.CLIENT_ID,
                "exp": int(time.time()) + 300,
                "iat": int(time.time()),
                "nonce": "n1",
                "acr": idp.ACR_MFA,
                "amr": ["pwd", "totp"],
            }
        )
        client = OidcClient(config, transport=httpx.ASGITransport(app=idp.app))
        with pytest.raises(IdTokenInvalid) as ei:
            await client.verify_id_token(token, nonce="n1")
        assert ei.value.code == "issuer_mismatch"

    @pytest.mark.asyncio
    async def test_jwks_cache_used_within_ttl(self) -> None:
        client = OidcClient(_config(), transport=httpx.ASGITransport(app=idp.app))
        first = await client.keys()
        second = await client.keys()
        assert first is second  # 缓存生效（未重复拉取）
        assert JWKS_CACHE_SECONDS > 0


# ---------------------------------------------------------------------------
# MFA / auth_time 闸门
# ---------------------------------------------------------------------------


class TestMfaGate:
    def _claims(self, **over):
        base = dict(
            iss=idp.ISSUER,
            sub="sub-beta",
            aud=idp.CLIENT_ID,
            exp=int(time.time()) + 300,
            iat=int(time.time()),
            auth_time=int(time.time()),
            nonce="n1",
            acr=idp.ACR_PWD,
            amr=["pwd"],
        )
        base.update(over)
        return base

    @pytest.mark.asyncio
    async def test_pwd_only_amr_refused(self) -> None:
        """只输口令（amr 只有 pwd）→ 403 AUTH_MFA_REQUIRED，**不降级**。"""
        config = _config()
        client = OidcClient(config, transport=httpx.ASGITransport(app=idp.app))
        token = idp.make_jwt(self._claims())
        claims = await client.verify_id_token(token, nonce="n1")
        with pytest.raises(ForbiddenError) as ei:
            require_mfa(claims)
        assert ei.value.data.reason is ReasonCode.AUTH_MFA_REQUIRED

    @pytest.mark.asyncio
    async def test_missing_amr_refused(self) -> None:
        config = _config()
        client = OidcClient(config, transport=httpx.ASGITransport(app=idp.app))
        claims_dict = self._claims()
        claims_dict.pop("amr")
        claims = await client.verify_id_token(idp.make_jwt(claims_dict), nonce="n1")
        with pytest.raises(ForbiddenError):
            require_mfa(claims)

    @pytest.mark.asyncio
    async def test_acr_loa2_accepted_when_amr_absent(self) -> None:
        """Keycloak 只吐 acr：acr=LoA2("2") 且 amr 无 MFA → 放行。"""
        config = _config()
        client = OidcClient(config, transport=httpx.ASGITransport(app=idp.app))
        claims = await client.verify_id_token(
            idp.make_jwt(self._claims(amr=["pwd"], acr="2")), nonce="n1"
        )
        require_mfa(claims)  # acr=2 表明 LoA2 → 通过，不抛异常

    @pytest.mark.asyncio
    async def test_acr_loa3_accepted(self) -> None:
        config = _config()
        client = OidcClient(config, transport=httpx.ASGITransport(app=idp.app))
        claims = await client.verify_id_token(
            idp.make_jwt(self._claims(amr=[], acr="3")), nonce="n1"
        )
        require_mfa(claims)  # LoA3 也视为 MFA

    @pytest.mark.asyncio
    async def test_acr_loa1_refused_when_amr_absent(self) -> None:
        """acr=LoA1("1") 且 amr 无 MFA → 仍拒绝，不把密码登录当 MFA。"""
        config = _config()
        client = OidcClient(config, transport=httpx.ASGITransport(app=idp.app))
        claims = await client.verify_id_token(
            idp.make_jwt(self._claims(amr=["pwd"], acr="1")), nonce="n1"
        )
        with pytest.raises(ForbiddenError) as ei:
            require_mfa(claims)
        assert ei.value.data.reason is ReasonCode.AUTH_MFA_REQUIRED

    @pytest.mark.asyncio
    async def test_amr_still_wins_over_acr(self) -> None:
        """amr 含 MFA 时，无论 acr 是什么都放行（amr 优先，行为不回退）。"""
        config = _config()
        client = OidcClient(config, transport=httpx.ASGITransport(app=idp.app))
        claims = await client.verify_id_token(
            idp.make_jwt(self._claims(amr=["pwd", "totp"], acr="1")), nonce="n1"
        )
        require_mfa(claims)  # amr 有 totp → 通过，acr=1 不影响

    @pytest.mark.asyncio
    async def test_stale_auth_time_refused(self) -> None:
        config = _config()
        client = OidcClient(config, transport=httpx.ASGITransport(app=idp.app))
        stale = self._claims(amr=["pwd", "totp"], auth_time=int(time.time()) - 3600)
        claims = await client.verify_id_token(idp.make_jwt(stale), nonce="n1")
        require_mfa(claims)  # amr 有 MFA
        with pytest.raises(ForbiddenError) as ei:
            require_fresh_auth(claims, max_age_seconds=600)
        assert ei.value.data.reason is ReasonCode.AUTH_MFA_REQUIRED

    @pytest.mark.asyncio
    async def test_step_up_requires_newer_auth_time(self) -> None:
        config = _config()
        client = OidcClient(config, transport=httpx.ASGITransport(app=idp.app))
        now = int(time.time())
        claims = await client.verify_id_token(
            idp.make_jwt(self._claims(amr=["pwd", "totp"], auth_time=now)),
            nonce="n1",
        )
        # 同一个 auth_time 不算「新的 MFA」
        with pytest.raises(ForbiddenError) as ei:
            require_fresh_auth(claims, max_age_seconds=600, must_be_after=float(now))
        assert ei.value.data.reason is ReasonCode.AUTH_MFA_REQUIRED
        # 严格更新则通过
        require_fresh_auth(claims, max_age_seconds=600, must_be_after=float(now - 5))
