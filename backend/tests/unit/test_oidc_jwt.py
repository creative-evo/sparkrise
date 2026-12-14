"""ID Token 校验的单测（`common/auth/oidc_jwt.py`）。

依据：`03` §9.3（`deliverables/03-技术方案.md:297`）「核签/issuer/aud/exp/nonce
和 MFA 的 acr/amr/auth_time」；`27:71`「声明缺失或不可信即拒绝」。

## 为什么用 RFC 7515 附录 A.2 的向量

自签自验只能证明「我的签名函数和验签函数互相一致」——两边一起写错（比如
都用 `sha1`）照样全绿。RFC 7515 A.2 是**外部独立**的期望值：如果实现
把哈希算法、DigestInfo 前缀或填充写错，这一条立刻红。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

import pytest

from sparkrise.common.auth.oidc_jwt import (
    IdTokenInvalid,
    IdTokenVerifier,
    b64u_decode,
    parse_jwks,
    verify_rs256,
)
from tests.support import mock_oidc_provider as idp

# ---- RFC 7515 附录 A.2：RSASSA-PKCS1-v1_5 + SHA-256 的官方向量 ----------

RFC_N = (
    "ofgWCuLjybRlzo0tZWJjNiuSfb4p4fAkd_wWJcyQoTbji9k0l8W26mPddxHmfHQp-Vaw-4qPCJrcS2"
    "mJPMEzP1Pt0Bm4d4QlL-yRT-SFd2lZS-pCgNMsD1W_YpRPEwOWvG6b32690r2jZ47soMZo9wGzjb_7OM"
    "g0LOL-bSf63kpaSHSXndS5z5rexMdbBYUsLA9e-KXBdQOS-UTo7WTBEMa2R2CapHg665xsmtdVMTBQ"
    "Y4uDZlxvb3qCo5ZwKh9kG4LT6_I5IhlJH7aGhyxXFvUK-DWNmoudF8NAco9_h9iaGNj8q2ethFkMLs9"
    "1kzk2PAcDTW9gb54h4FRWyuXpoQ"
)
RFC_SIG = (
    "cC4hiUPoj9Eetdgtv3hF80EGrhuB__dzERat0XF9g2VtQgr9PJbu3XOiZj5RZmh7AAuHIm4Bh-0Qc_lF"
    "5YKt_O8W2Fp5jujGbds9uJdbF9CUAr7t1dnZcAcQjbKBYNX4BAynRFdiuB--f_nZLgrnbyTyWzO75vR"
    "K5h6xBArLIARNPvkSjtQBMHlb1L07Qe7K0GarZRmB_eSN9383LcOLn6_dO--xi12jzDwusC-eOkHWEsq"
    "tFZESc6BfI7noOPqvhJ1phCnvWh6IeYI2w9QOYEUipUTI8np6LbgGY9Fs98rqVt5AXLIhWkWywlVmtV"
    "rBp0igcN_IoypGlUPQGe77Rw"
)
RFC_HEADER_B64 = "eyJhbGciOiJSUzI1NiJ9"
RFC_PAYLOAD_B64 = (
    "eyJpc3MiOiJqb2UiLA0KICJleHAiOjEzMDA4MTkzODAsDQogImh0dHA6Ly9leGFtcGxlLmNvbS9pc19y"
    "b290Ijp0cnVlfQ"
)


def _rfc_keys() -> dict:
    return parse_jwks(
        {"keys": [{"kty": "RSA", "kid": "rfc-2011-04-29", "n": RFC_N, "e": "AQAB"}]}
    )


class TestRs256Primitive:
    def test_rfc7515_a2_vector_verifies(self) -> None:
        """官方向量必须通过——哈希/DigestInfo/填充任一处写错都会红。"""
        key = _rfc_keys()["rfc-2011-04-29"]
        signing_input = f"{RFC_HEADER_B64}.{RFC_PAYLOAD_B64}".encode("ascii")
        assert verify_rs256(signing_input, b64u_decode(RFC_SIG), key) is True

    def test_tampered_payload_fails(self) -> None:
        key = _rfc_keys()["rfc-2011-04-29"]
        # 改掉 payload 最后一个字符（等价于篡改 claim）
        bad = f"{RFC_HEADER_B64}.{RFC_PAYLOAD_B64[:-1]}A"
        assert verify_rs256(bad.encode("ascii"), b64u_decode(RFC_SIG), key) is False

    def test_truncated_signature_fails(self) -> None:
        key = _rfc_keys()["rfc-2011-04-29"]
        signing_input = f"{RFC_HEADER_B64}.{RFC_PAYLOAD_B64}".encode("ascii")
        assert verify_rs256(signing_input, b64u_decode(RFC_SIG)[:-1], key) is False

    def test_signature_ge_modulus_fails(self) -> None:
        """签名值 >= n 必须拒（RFC 8017 §8.2.2 步骤 1），否则是伪造入口。"""
        key = _rfc_keys()["rfc-2011-04-29"]
        k = (key.n.bit_length() + 7) // 8
        oversized = key.n.to_bytes(k, "big")
        assert verify_rs256(b"a.b", oversized, key) is False

    def test_jwks_skips_non_rs256_keys(self) -> None:
        keys = parse_jwks(
            {
                "keys": [
                    {"kty": "EC", "kid": "ec-1", "crv": "P-256", "x": "a", "y": "b"},
                    {"kty": "RSA", "kid": "enc-1", "use": "enc", "n": RFC_N, "e": "AQAB"},
                    {"kty": "RSA", "kid": "ok", "n": RFC_N, "e": "AQAB"},
                ]
            }
        )
        assert set(keys) == {"ok"}

    def test_jwks_without_usable_key_raises(self) -> None:
        with pytest.raises(IdTokenInvalid):
            parse_jwks({"keys": [{"kty": "EC", "kid": "ec-1"}]})


# ---------------------------------------------------------------------------
# 完整 claim 校验（用 mock IdP 的固定测试密钥自签）
# ---------------------------------------------------------------------------

ISSUER = "https://idp.example.test"
AUD = "sparkrise-console"


def _keys() -> dict:
    return parse_jwks(
        {"keys": [{"kty": "RSA", "kid": idp.KID, "n": idp.b64u_int(idp.N), "e": "AQAB"}]}
    )


def _claims(**overrides) -> dict:
    import time

    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "sub": "sub-alpha",
        "aud": AUD,
        "exp": now + 300,
        "iat": now,
        "auth_time": now,
        "nonce": "nonce-1",
        "acr": "urn:sparkrise:acr:mfa",
        "amr": ["pwd", "totp"],
    }
    claims.update(overrides)
    return claims


def _token(claims: dict | None = None, *, header: dict | None = None) -> str:
    return idp.make_jwt(claims or _claims(), header=header)


def _verifier() -> IdTokenVerifier:
    return IdTokenVerifier(_keys(), issuer=ISSUER, audience=AUD)


class TestIdTokenClaims:
    def test_valid_token_passes(self) -> None:
        claims = _verifier().verify(_token(), nonce="nonce-1")
        assert claims.subject == "sub-alpha"
        assert claims.amr == ("pwd", "totp")
        assert claims.acr == "urn:sparkrise:acr:mfa"

    def test_alg_none_rejected(self) -> None:
        """`alg: none` 在**解析 header 阶段**就拒，不进签名验证。"""
        body = idp.b64u(json.dumps(_claims(), separators=(",", ":")).encode())
        unsigned = f"{idp.b64u(b'{\"alg\":\"none\"}')}.{body}."
        with pytest.raises(IdTokenInvalid) as ei:
            _verifier().verify(unsigned, nonce="nonce-1")
        assert ei.value.code == "alg_not_allowed"

    def test_hs256_with_public_key_rejected(self) -> None:
        """经典算法混淆：拿 RSA 公钥当 HMAC 密钥。只认 RS256 就没有这条路。"""
        head = idp.b64u(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
        body = idp.b64u(json.dumps(_claims(), separators=(",", ":")).encode())
        sig = hmac.new(
            idp.b64u_int(idp.N).encode(), f"{head}.{body}".encode(), hashlib.sha256
        ).digest()
        token = f"{head}.{body}.{idp.b64u(sig)}"
        with pytest.raises(IdTokenInvalid) as ei:
            _verifier().verify(token, nonce="nonce-1")
        assert ei.value.code == "alg_not_allowed"

    def test_lowercase_alg_rejected(self) -> None:
        """``rs256`` 大小写变体也不放行（白名单是精确匹配）。"""
        token = _token(header={"alg": "rs256", "kid": idp.KID})
        with pytest.raises(IdTokenInvalid) as ei:
            _verifier().verify(token, nonce="nonce-1")
        assert ei.value.code == "alg_not_allowed"

    def test_issuer_mismatch_rejected(self) -> None:
        token = _token(_claims(iss="https://evil-idp.test"))
        with pytest.raises(IdTokenInvalid) as ei:
            _verifier().verify(token, nonce="nonce-1")
        assert ei.value.code == "issuer_mismatch"

    def test_audience_mismatch_rejected(self) -> None:
        token = _token(_claims(aud="another-client"))
        with pytest.raises(IdTokenInvalid) as ei:
            _verifier().verify(token, nonce="nonce-1")
        assert ei.value.code == "audience_mismatch"

    def test_multi_audience_requires_azp(self) -> None:
        token = _token(_claims(aud=[AUD, "other-client"]))
        with pytest.raises(IdTokenInvalid) as ei:
            _verifier().verify(token, nonce="nonce-1")
        assert ei.value.code == "azp_mismatch"

    def test_expired_rejected(self) -> None:
        import time

        token = _token(_claims(exp=int(time.time()) - 3600, iat=int(time.time()) - 4000))
        with pytest.raises(IdTokenInvalid) as ei:
            _verifier().verify(token, nonce="nonce-1")
        assert ei.value.code == "expired"

    def test_nonce_mismatch_rejected(self) -> None:
        with pytest.raises(IdTokenInvalid) as ei:
            _verifier().verify(_token(), nonce="another-nonce")
        assert ei.value.code == "nonce_mismatch"

    def test_missing_nonce_rejected(self) -> None:
        claims = _claims()
        claims.pop("nonce")
        with pytest.raises(IdTokenInvalid) as ei:
            _verifier().verify(_token(claims), nonce="nonce-1")
        assert ei.value.code == "nonce_mismatch"

    def test_unknown_kid_rejected(self) -> None:
        token = _token(header={"alg": "RS256", "kid": "not-in-jwks"})
        with pytest.raises(IdTokenInvalid) as ei:
            _verifier().verify(token, nonce="nonce-1")
        assert ei.value.code == "kid_unknown"

    def test_missing_exp_rejected(self) -> None:
        claims = _claims()
        claims.pop("exp")
        with pytest.raises(IdTokenInvalid) as ei:
            _verifier().verify(_token(claims), nonce="nonce-1")
        assert ei.value.code == "exp_missing"

    def test_wrong_signature_key_rejected(self) -> None:
        """换一把公钥（同一 kid）→ 签名必须不成立。"""
        other = parse_jwks(
            {"keys": [{"kty": "RSA", "kid": "rfc-2011-04-29", "n": RFC_N, "e": "AQAB"}]}
        )
        verifier = IdTokenVerifier(other, issuer=ISSUER, audience=AUD)
        # 用 idp 的 kid，但 verifier 只认识 rfc 的 kid → kid_unknown；换成同 kid
        token = _token(header={"alg": "RS256", "kid": "rfc-2011-04-29"})
        with pytest.raises(IdTokenInvalid) as ei:
            verifier.verify(token, nonce="nonce-1")
        assert ei.value.code == "signature_invalid"

    def test_segment_with_standard_base64_chars_rejected(self) -> None:
        """带 ``+``/``/``/``=`` 的不是 base64url：直接拒，不猜。"""
        token = _token()
        head, body, sig = token.split(".")
        with pytest.raises(IdTokenInvalid):
            _verifier().verify(f"{head}.{body}.{sig}=", nonce="nonce-1")

    def test_not_three_segments_rejected(self) -> None:
        with pytest.raises(IdTokenInvalid) as ei:
            _verifier().verify("only.two", nonce="nonce-1")
        assert ei.value.code == "not_compact_jws"

    def test_header_json_roundtrip(self) -> None:
        """防「测了个假的」：确认 header 段确实是 base64url JSON。"""
        head = _token().split(".")[0]
        assert json.loads(base64.urlsafe_b64decode(head + "==")) == {
            "alg": "RS256",
            "typ": "JWT",
            "kid": idp.KID,
        }


# ---------------------------------------------------------------------------
# 签名负向用例（团队负责人点名的 1/2 两条）
# ---------------------------------------------------------------------------
#
# 这两条最容易被写成「看着在测，其实签名没被验」：
# 如果断言只是 ``pytest.raises(Exception)``，那么**任何**下游错误都会让测试变绿。
# 所以这里一律断言具体分类码 ``signature_invalid``——它只有在
# 「算法过了 + 找到 kid + 签名验证失败」这条唯一路径上才会产生。

from cryptography.hazmat.primitives import hashes as _hashes
from cryptography.hazmat.primitives.asymmetric import padding as _padding
from cryptography.hazmat.primitives.asymmetric import rsa as _rsa

#: 另一对**完全无关**的 RSA 密钥（泄漏也无所谓：只用来伪造签名）
_OTHER_KEY = _rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _sign_with_other_key(signing_input: bytes) -> str:
    sig = _OTHER_KEY.sign(signing_input, _padding.PKCS1v15(), _hashes.SHA256())
    return idp.b64u(sig)


def _raw_token(claims: dict, *, kid: str = idp.KID) -> str:
    """拼一个 header/payload 正确、但**签名待定**的 token。"""
    head = idp.b64u(json.dumps({"alg": "RS256", "typ": "JWT", "kid": kid}).encode())
    body = idp.b64u(json.dumps(claims, separators=(",", ":")).encode())
    return f"{head}.{body}"


class TestSignatureNegatives:
    def test_tampered_payload_without_resign_rejected(self) -> None:
        """改 payload（sub/exp）但不重签 → 签名必须不成立。"""
        token = _token()
        head, body, sig = token.split(".")
        claims = json.loads(base64.urlsafe_b64decode(body + "=="))
        claims["sub"] = "sub-attacker"  # 篡改身份
        forged_body = idp.b64u(json.dumps(claims, separators=(",", ":")).encode())
        with pytest.raises(IdTokenInvalid) as ei:
            _verifier().verify(f"{head}.{forged_body}.{sig}", nonce="nonce-1")
        assert ei.value.code == "signature_invalid"

    def test_signed_by_another_keypair_rejected(self) -> None:
        """换一对 RSA 私钥签、kid 仍指向 JWKS 里那把 → 必须 401。"""
        claims = _claims()
        unsigned = _raw_token(claims)
        forged = f"{unsigned}.{_sign_with_other_key(unsigned.encode('ascii'))}"
        with pytest.raises(IdTokenInvalid) as ei:
            _verifier().verify(forged, nonce="nonce-1")
        assert ei.value.code == "signature_invalid"

    def test_other_keypair_still_rejected_when_claims_are_fine(self) -> None:
        """反证：把该伪造 token 的签名位换成真签名就必须**通过**。

        没有这一条，「上面那条红」可能只是因为 token 本身拼错了。
        """
        claims = _claims()
        unsigned = _raw_token(claims)
        good = f"{unsigned}.{idp.b64u(idp.rsa_sign(unsigned.encode('ascii')))}"
        assert _verifier().verify(good, nonce="nonce-1").subject == "sub-alpha"
