"""本地 mock OIDC Provider（**仅测试/联调用，不参与生产**）。

为什么需要它
------------
`03` §9.3（`deliverables/03-技术方案.md:297`）要求 MG-01/MG-02 必须核验
「签名 / issuer / aud / exp / nonce + MFA 的 acr/amr/auth_time」。这些校验
**没有真实 IdP 就无法验证**——而真实 IdP 是外部待验证事实（`33` EXT-09）。
所以本模块提供一个**行为真实**的授权码 + PKCE S256 + nonce + MFA(TOTP)
提供方：

- 真 RSA-2048 签名（RSASSA-PKCS1-v1_5 + SHA-256），JWKS 端点给真 `n`/`e`
- `/authorize` 强制 `code_challenge_method=S256`（`plain` 直接拒）
- 授权码**单次消费**、绑定 `redirect_uri` + `code_challenge` + `nonce`
- 第二步因子是**真 TOTP**（RFC 6238，`hmac`+`struct` 手写，无第三方依赖）
- `id_token` 的 `acr`/`amr`/`auth_time` 由登录方式决定：
  - 走完 TOTP → `amr=["pwd","totp"]`、`acr=ACR_MFA`
  - **只输口令** → `amr=["pwd"]`、`acr="urn:sparkrise:acr:pwd"`（用于验证
    「OIDC 成功 ≠ MFA 已生效」必须被后端拒绝，`27:71`）

用法
----
两种都支持，不需要改生产代码：

1. 进程内 ASGI（单元/集成测试最省事）::

       from tests.support.mock_oidc_provider import app, reset
       transport = httpx.ASGITransport(app=app)

2. 单独跑（本地联调，把它当真的 IdP）::

       python -m tests.support.mock_oidc_provider --port 18080

   然后设 ``SPARKRISE_OIDC_ISSUER=http://127.0.0.1:18080`` 等。

**安全声明**：本文件里的 RSA 私钥是硬编码的测试密钥，只能用于本地；
任何人都能读到它，绝不可用于任何真实环境。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse

# ---------------------------------------------------------------------------
# 测试 RSA 密钥（2048 bit，硬编码；**测试专用**）
# ---------------------------------------------------------------------------

N = int(
    "ed5e865175eab18fc1f6625ecbcc58509fd66f1f32eb002c14d796bde67ca3905cfcc4d90b0c1444"
    "e23f8373a4d2d4e415eb824f2dbcd48683d3786bb87143960518c1d8ad43be22a15c2ecef11006"
    "ff37dc3f47adc4d5a1202ec8d654e3dac39e0e6153298a5023176bd2026fb09c6abac4c1839d98"
    "5bba00d8d4d6e7b712204819e4cb382e8e5b5d635279e23e931dc2ece148d2812765c57e948a01"
    "a6bd6da91aa49c4d66c350afd2862737c288507ebec0af74d782903217c46a2426282151aa4b2e"
    "2ba7fb8676702997d57cb63969b148d26d013898db383694a8c92bb1ef477180b212226724e9c3"
    "b3dd083af823cd5c58579b12028e60eaf660e6efaf",
    16,
)
E = 65537
D = int(
    "5a06b7babd963db1e046aa187a030e9bc58376b1c6860a92ad74f6df1f43b665525f2be9859f17"
    "30e8fe5dc4c6868fe7d1c878abbf151725cd69af0a6bf1c94864b6770ecee81a7cd7e6367a964315"
    "e446336a6cad233242e209dc722dd01d7083c9c06fe2196b3b63eea8bff3cc7006aabf65059e07e3"
    "0230c00c3955b8c14e71fc9dca764e18cdecb54ec33171b33438e5e59fb82383c1617f8e8d35371"
    "5888588e1bf2c886093c8157ace3dd3b6de83c788b435c43f5907e8f67f79070a1c90c4a7e2dc87"
    "0494a233feb67fba38fffb179af00f5acd3a0780020a2a8796dcf20ac1ab38484e3bfb7ee98a5f6"
    "7a405dc7403ea5d4500863cad6eb6fa68cc5",
    16,
)
KID = "mock-idp-rs256-1"

#: SHA-256 的 DigestInfo 前缀（RFC 8017 §9.2 注 1）
_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")

ISSUER = "https://mock-idp.local"
CLIENT_ID = "sparkrise-console"
CLIENT_SECRET = "mock-client-secret"  # noqa: S105 —— 测试值
REDIRECT_URI = "https://console.sparkrise.local/admin-api/v1/auth/oidc/callback"

#: 允许的 redirect_uri（**精确匹配**）。默认只有上面那一个；
#: 单独跑本进程做端到端联调时，用 ``MOCK_IDP_EXTRA_REDIRECT_URIS``（逗号分隔）
#: 临时加一条**完全相等**的地址——不做通配/前缀匹配，否则「开放重定向」
#: 就成了这个测试替身自带的漏洞。
REDIRECT_URIS: set[str] = {REDIRECT_URI} | {
    u.strip()
    for u in os.environ.get("MOCK_IDP_EXTRA_REDIRECT_URIS", "").split(",")
    if u.strip()
}

ACR_MFA = "urn:sparkrise:acr:mfa"
ACR_PWD = "urn:sparkrise:acr:pwd"

AUTHORIZE_PATH = "/authorize"
TOKEN_PATH = "/token"
JWKS_PATH = "/jwks"
DISCOVERY_PATH = "/.well-known/openid-configuration"


# ---------------------------------------------------------------------------
# 工具：base64url / RS256 / TOTP
# ---------------------------------------------------------------------------


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64u_int(value: int) -> str:
    return b64u(value.to_bytes((value.bit_length() + 7) // 8, "big"))


def b64u_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def rsa_sign(message: bytes) -> bytes:
    """RSASSA-PKCS1-v1_5 + SHA-256（测试签名）。"""
    k = (N.bit_length() + 7) // 8
    t = _SHA256_DIGEST_INFO + hashlib.sha256(message).digest()
    em = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return pow(int.from_bytes(em, "big"), D, N).to_bytes(k, "big")


def rsa_verify(message: bytes, signature: bytes) -> bool:
    k = (N.bit_length() + 7) // 8
    if len(signature) != k:
        return False
    em = pow(int.from_bytes(signature, "big"), E, N).to_bytes(k, "big")
    t = _SHA256_DIGEST_INFO + hashlib.sha256(message).digest()
    expected = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return hmac.compare_digest(em, expected)


def make_jwt(claims: dict[str, Any], *, header: dict[str, Any] | None = None) -> str:
    """签一个 RS256 JWT。``header`` 可覆盖（用于构造算法混淆的攻击样本）。"""
    head = {"alg": "RS256", "typ": "JWT", "kid": KID}
    if header is not None:
        head = header
    signing_input = (
        b64u(json.dumps(head, separators=(",", ":")).encode()) + "." +
        b64u(json.dumps(claims, separators=(",", ":")).encode())
    )
    sig = rsa_sign(signing_input.encode("ascii"))
    return signing_input + "." + b64u(sig)


def totp(secret: bytes, at: float | None = None, *, step: int = 30, digits: int = 6) -> str:
    """RFC 6238 TOTP（HMAC-SHA1 截断，`hmac`+`struct` 实现）。"""
    counter = int((time.time() if at is None else at) // step)
    mac = hmac.new(secret, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF) % (10**digits)
    return str(code).zfill(digits)


def verify_totp(secret: bytes, code: str, *, window: int = 1) -> bool:
    now = time.time()
    return any(
        hmac.compare_digest(totp(secret, now + delta * 30), code or "")
        for delta in range(-window, window + 1)
    )


def pkce_challenge(verifier: str) -> str:
    return b64u(hashlib.sha256(verifier.encode("ascii")).digest())


# ---------------------------------------------------------------------------
# 状态（进程内；测试用）
# ---------------------------------------------------------------------------


@dataclass
class MockUser:
    sub: str
    password: str
    totp_secret: bytes | None = None
    name: str = ""


@dataclass
class AuthorizationRequest:
    redirect_uri: str
    nonce: str
    code_challenge: str
    scope: str
    sub: str
    amr: list[str]
    acr: str
    auth_time: int


@dataclass
class MockState:
    codes: dict[str, AuthorizationRequest] = field(default_factory=dict)
    used_codes: set[str] = field(default_factory=set)
    #: 交换过的授权码 → 次数（验证「单次消费」）
    exchange_count: dict[str, int] = field(default_factory=dict)
    #: 让 token 端点故意返回的坏 token 形态（测试用），空 = 正常
    forge: dict[str, Any] = field(default_factory=dict)
    token_requests: int = 0
    #: discovery / id_token 的 ``iss`` 覆盖（默认取 create_app 的 issuer）
    issuer_hint: str | None = None


USERS: dict[str, MockUser] = {
    # 走完 TOTP 的工作人员
    "alpha": MockUser(
        sub="sub-alpha", password="pw-alpha", totp_secret=b"alpha-totp-secret", name="Alpha"
    ),
    # 第二个**真实双因子**工作人员：MG-11「不同审批人」需要两个能登录的 operator
    "gamma": MockUser(
        sub="sub-gamma", password="pw-gamma", totp_secret=b"gamma-totp-secret", name="Gamma"
    ),
    # 只输口令（无 MFA）——用于验证后端**必须**拒绝
    "beta": MockUser(sub="sub-beta", password="pw-beta", totp_secret=None, name="Beta"),
}

_state = MockState()


def reset() -> None:
    """清空全部一次性状态（每个测试用例开头调用）。"""
    global _state
    _state = MockState()


def state() -> MockState:
    return _state


# ---------------------------------------------------------------------------
# ASGI 应用
# ---------------------------------------------------------------------------


def create_app(*, issuer: str = ISSUER) -> FastAPI:
    app = FastAPI(title="mock-oidc-provider", docs_url=None, redoc_url=None)

    @app.get(DISCOVERY_PATH)
    async def discovery() -> JSONResponse:  # noqa: D401
        base = str(_state.issuer_hint or issuer)
        return JSONResponse(
            {
                "issuer": base,
                "authorization_endpoint": base + AUTHORIZE_PATH,
                "token_endpoint": base + TOKEN_PATH,
                "jwks_uri": base + JWKS_PATH,
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code"],
                "id_token_signing_alg_values_supported": ["RS256"],
                "code_challenge_methods_supported": ["S256"],
                "scopes_supported": ["openid", "profile"],
                "acr_values_supported": [ACR_MFA, ACR_PWD],
            }
        )

    @app.get(JWKS_PATH)
    async def jwks() -> JSONResponse:
        return JSONResponse(
            {
                "keys": [
                    {
                        "kty": "RSA",
                        "use": "sig",
                        "alg": "RS256",
                        "kid": KID,
                        "n": b64u_int(N),
                        "e": b64u_int(E),
                    }
                ]
            }
        )

    @app.get(AUTHORIZE_PATH, response_model=None)
    async def authorize(  # noqa: PLR0913
        response_type: str = Query(default="code"),
        client_id: str = Query(default=""),
        redirect_uri: str = Query(default=""),
        scope: str = Query(default="openid"),
        state: str = Query(default="", alias="state"),
        nonce: str = Query(default=""),
        code_challenge: str = Query(default=""),
        code_challenge_method: str = Query(default=""),
        login_hint: str = Query(default=""),
        password: str = Query(default=""),
        totp_code: str = Query(default="", alias="totp"),
    ) -> JSONResponse | RedirectResponse:
        """授权端点。

        行为与真实 IdP 一致：校验通过 → 302 回 ``redirect_uri?code=&state=``；
        不通过 → 302 回 ``redirect_uri?error=...&state=``（不回显口令/OTP）。
        """
        if client_id != CLIENT_ID:
            return _error(redirect_uri, "unauthorized_client", state)
        if redirect_uri not in REDIRECT_URIS:
            return _error(redirect_uri, "invalid_redirect_uri", state)
        if response_type != "code":
            return _error(redirect_uri, "unsupported_response_type", state)
        if not state or not nonce:
            return _error(redirect_uri, "invalid_request", state)
        # PKCE 必须是 S256（`03` §9.3 原文）
        if code_challenge_method != "S256" or not code_challenge:
            return _error(redirect_uri, "invalid_request", state)

        user = USERS.get(login_hint)
        if user is None or password != user.password:
            return _error(redirect_uri, "access_denied", state)

        amr = ["pwd"]
        acr = ACR_PWD
        if user.totp_secret is not None:
            if not totp_code:
                # 没给第二因子：**不降级**，回到授权端点等用户补 OTP
                return _error(redirect_uri, "interaction_required", state)
            if not verify_totp(user.totp_secret, totp_code):
                return _error(redirect_uri, "access_denied", state)
            amr = ["pwd", "totp"]
            acr = ACR_MFA

        code = secrets.token_urlsafe(24)
        _state.codes[code] = AuthorizationRequest(
            redirect_uri=redirect_uri,
            nonce=nonce,
            code_challenge=code_challenge,
            scope=scope,
            sub=user.sub,
            amr=amr,
            acr=acr,
            auth_time=int(time.time()),
        )
        return RedirectResponse(
            f"{redirect_uri}?code={code}&state={state}", status_code=302
        )

    @app.post(TOKEN_PATH)
    async def token(request: Request) -> JSONResponse:
        """令牌端点：``application/x-www-form-urlencoded``（RFC 6749 §4.1.3）。

        这里**手解表单**而不用 ``Form(...)``：FastAPI 的 ``Form`` 依赖
        ``python-multipart``，本仓没装也不该为一个测试替身引入它。
        """
        raw = (await request.body()).decode("utf-8", "replace")
        form = {k: v[-1] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}
        grant_type = form.get("grant_type", "")
        code = form.get("code", "")
        redirect_uri = form.get("redirect_uri", "")
        code_verifier = form.get("code_verifier", "")
        client_id = form.get("client_id", "")
        client_secret = form.get("client_secret", "")
        _state.token_requests += 1
        if grant_type != "authorization_code":
            return _json_error("unsupported_grant_type", 400)
        if client_id != CLIENT_ID or client_secret != CLIENT_SECRET:
            return _json_error("invalid_client", 401)
        req = _state.codes.get(code)
        if req is None or code in _state.used_codes:
            # 单次消费：重放/未知码一律 invalid_grant
            return _json_error("invalid_grant", 400)
        if redirect_uri != req.redirect_uri:
            return _json_error("invalid_grant", 400)
        if not code_verifier or pkce_challenge(code_verifier) != req.code_challenge:
            # 缺 verifier 或对不上 = PKCE 失败
            return _json_error("invalid_grant", 400)

        _state.used_codes.add(code)
        _state.exchange_count[code] = _state.exchange_count.get(code, 0) + 1

        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": _state.issuer_hint or issuer,
            "sub": req.sub,
            "aud": CLIENT_ID,
            "azp": CLIENT_ID,
            "exp": now + 300,
            "iat": now,
            "auth_time": req.auth_time,
            "nonce": req.nonce,
            "acr": req.acr,
            "amr": req.amr,
        }
        claims.update(_state.forge.get("claims", {}))
        header = _state.forge.get("header")

        id_token = make_jwt(claims, header=header)
        if _state.forge.get("alg_none"):
            # 攻击样本：无签名
            id_token = (
                b64u(json.dumps({"alg": "none", "typ": "JWT"}, separators=(",", ":")).encode())
                + "."
                + b64u(json.dumps(claims, separators=(",", ":")).encode())
                + "."
            )
        elif _state.forge.get("hs256_with_public_key"):
            # 攻击样本：拿公钥当 HMAC 密钥
            head = b64u(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
            body = b64u(json.dumps(claims, separators=(",", ":")).encode())
            sig = hmac.new(b64u_int(N).encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
            id_token = f"{head}.{body}.{b64u(sig)}"

        return JSONResponse(
            {
                "access_token": secrets.token_urlsafe(24),
                "token_type": "Bearer",
                "expires_in": 300,
                "id_token": id_token,
            }
        )

    return app


def _error(redirect_uri: str, error: str, state: str) -> JSONResponse | RedirectResponse:
    if not redirect_uri:
        return JSONResponse({"error": error}, status_code=400)
    suffix = f"error={error}"
    if state:
        suffix += f"&state={state}"
    return RedirectResponse(f"{redirect_uri}?{suffix}", status_code=302)


def _json_error(error: str, status: int) -> JSONResponse:
    return JSONResponse({"error": error}, status_code=status)


app = create_app()


if __name__ == "__main__":  # pragma: no cover - 手工联调用
    import sys

    import uvicorn

    port = 18080
    if "--port" in sys.argv:
        port = int(sys.argv[sys.argv.index("--port") + 1])
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
