"""OIDC ID Token 校验（**只支持 RS256**，验签交给 ``cryptography``）。

## 依据

`03` §9.3（`deliverables/03-技术方案.md:297`）原文要求核验
「核签/issuer/aud/exp/nonce 和 MFA 的 acr/amr/auth_time」；`31:174`
（MG-02）要求「服务端兑换与完整OIDC/MFA验证」。少验任何一项都等于可伪造，
所以本模块把 **header 算法、签名、iss、aud、exp、nonce** 全部列为强制项。

## 为什么用 ``cryptography`` 而不是自己写 PKCS#1 v1.5 比对

曾经为绕开装不上的依赖手写过一版「``s^e mod n`` + 逐字节比 EM」的验签。
它能通过 RFC 7515 A.2 向量，但**风险不对称**：

- 正常路径（合法 token）两种实现都通绿，写错了测试看不出来
- 只有负向用例能抓出「padding 比对写松了 → 任意伪造 token 都能过」
- 而这类错误的后果是**后台无鉴权**

所以验签改回库实现：``RSAPublicNumbers(e, n).public_key().verify(...)``，
padding 校验由库负责。本模块只保留**策略**（算法白名单、claim 校验、
JWK 过滤），不保留任何密码学原语。

## 参数顺序提醒

``RSAPublicNumbers(e, n)`` 是 **(e, n)**，与 JWK 的字段顺序 ``n``/``e`` 相反。
写反了不报错、只是验签全失败——所以 :func:`parse_jwks` 里显式传关键字不传位置。

## 不做的事

- 不验 `access_token`（本仓不保存/不转发 IdP token，`27` §5）
- 不验 `at_hash`/`c_hash`（我们不用 hybrid flow）
- 不解 `x5c`/`jku`/`x5u`：`27:125` 明确「不信客户端 URL/jku/x5u」，
  JWKS 只能来自受控配置的 URL
"""

from __future__ import annotations

import base64
import binascii
import hmac
import json
import time
from dataclasses import dataclass
from typing import Any, Mapping

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

#: 唯一支持的签名算法（`27:71` 只约定 RS256 家族；多一个就是多一条攻击面）
ALG_RS256 = "RS256"

#: 允许的时钟偏移（秒）。只放宽「过期」和「尚未生效」，**不放宽 iss/aud/nonce**。
DEFAULT_LEEWAY = 60


class IdTokenInvalid(Exception):
    """ID Token 不可信。

    ``code`` 是**机器可读的分类**，只用于日志/测试断言与内部错误映射，
    **不要直接回给浏览器**——`31:174` 要求不对客户端泄漏 claim 内容。
    """

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def b64u_decode(text: str) -> bytes:
    """严格 base64url 解码（无填充、无空白、无 ``+``/``/``）。"""
    if not isinstance(text, str) or not text:
        raise IdTokenInvalid("segment_empty")
    if any(c in text for c in "+/=\n\r \t"):
        # 标准 base64 字符或填充出现在 base64url 里 = 非合规编码，直接拒
        raise IdTokenInvalid("segment_not_base64url")
    pad = "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(text + pad)
    except (binascii.Error, ValueError) as exc:  # pragma: no cover - 防御性
        raise IdTokenInvalid("segment_decode_failed") from exc


@dataclass(frozen=True, slots=True)
class PublicKey:
    """一把 RS256 验签公钥（JWK 的 ``n``/``e`` + 已构造的库对象）。"""

    kid: str
    n: int
    e: int
    #: ``cryptography`` 的 RSA 公钥对象。
    #: 在解析 JWKS 时就构造好：n/e 不合法（比如不是 RSA 尺寸）应当**在解析阶段**
    #: 就暴露，而不是等到第一个用户登录时才炸。
    key: rsa.RSAPublicKey


def _public_key(n: int, e: int) -> rsa.RSAPublicKey:
    """由 JWK 的 ``n``/``e`` 构造验签公钥。

    ``RSAPublicNumbers(e, n)`` 的参数顺序是 **(e, n)**——与 JWK 相反。
    这里两个都用关键字传，避免「写反了不报错、只是全部验签失败」的坑。
    """
    return rsa.RSAPublicNumbers(e=e, n=n).public_key()


def parse_jwks(payload: Mapping[str, Any]) -> dict[str, PublicKey]:
    """把 JWKS 文档解析成 ``kid -> PublicKey``。

    **只接受** ``kty=RSA`` + ``use`` 为空或 ``sig`` + ``alg`` 为空或 ``RS256``。
    其它 key 一律丢弃（不是报错）：JWKS 里混了 EC/加密用密钥是常态，
    但用它们验 RS256 签名必须不可能发生。
    """
    keys = payload.get("keys")
    if not isinstance(keys, list):
        raise IdTokenInvalid("jwks_malformed")
    out: dict[str, PublicKey] = {}
    for item in keys:
        if not isinstance(item, Mapping):
            continue
        if str(item.get("kty", "")).upper() != "RSA":
            continue
        if item.get("use") not in (None, "", "sig"):
            continue
        if item.get("alg") not in (None, "", ALG_RS256):
            continue
        kid = item.get("kid")
        if not isinstance(kid, str) or not kid:
            continue
        try:
            n = int.from_bytes(b64u_decode(str(item["n"])), "big")
            e = int.from_bytes(b64u_decode(str(item["e"])), "big")
        except (KeyError, IdTokenInvalid, ValueError):
            continue
        if n <= 0 or e <= 1:
            continue
        try:
            key = _public_key(n, e)
        except ValueError:
            # 不是合法 RSA 模数/指数（过小、偶数模数等）→ 直接跳过这一把
            continue
        out[kid] = PublicKey(kid=kid, n=n, e=e, key=key)
    if not out:
        raise IdTokenInvalid("jwks_no_usable_key")
    return out


def verify_rs256(signing_input: bytes, signature: bytes, key: PublicKey) -> bool:
    """RSASSA-PKCS1-v1_5 + SHA-256 验签（委托 ``cryptography``）。

    返回 ``False`` 而不是抛异常：调用方只需要「过/不过」，
    具体原因由 :class:`IdTokenVerifier` 归类成 ``signature_invalid``。

    ``ValueError`` 也要接住：签名长度与模数不匹配时库抛的是 ``ValueError``
    而不是 ``InvalidSignature``，漏接会变成 500。
    """
    try:
        key.key.verify(
            signature,
            signing_input,
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
    except (InvalidSignature, ValueError):
        return False
    return True


@dataclass(frozen=True, slots=True)
class IdTokenClaims:
    """校验通过后的**最小**声明集（其余 claim 不进入业务代码）。"""

    issuer: str
    subject: str
    audience: tuple[str, ...]
    expires_at: int
    issued_at: int
    nonce: str
    acr: str
    amr: tuple[str, ...]
    auth_time: int
    raw: Mapping[str, Any]


class IdTokenVerifier:
    """按受控配置校验 ID Token。

    ``issuer``/``audience`` **只能来自服务端配置**，绝不取自请求或 token 自身——
    否则「谁都能当 IdP」。
    """

    def __init__(
        self,
        keys: Mapping[str, PublicKey],
        *,
        issuer: str,
        audience: str,
        leeway: int = DEFAULT_LEEWAY,
    ) -> None:
        if not issuer or not audience:
            raise ValueError("issuer / audience 不能为空（受控配置）")
        self._keys = dict(keys)
        self._issuer = issuer
        self._audience = audience
        self._leeway = leeway

    # -- 内部 ---------------------------------------------------------
    @staticmethod
    def _split(token: str) -> tuple[dict[str, Any], dict[str, Any], bytes, str]:
        if not isinstance(token, str) or token.count(".") != 2:
            raise IdTokenInvalid("not_compact_jws")
        head_b64, body_b64, sig_b64 = token.split(".")
        try:
            header = json.loads(b64u_decode(head_b64))
            payload = json.loads(b64u_decode(body_b64))
        except (ValueError, UnicodeDecodeError) as exc:
            raise IdTokenInvalid("segment_not_json") from exc
        if not isinstance(header, dict) or not isinstance(payload, dict):
            raise IdTokenInvalid("segment_not_json_object")
        signing_input = f"{head_b64}.{body_b64}".encode("ascii")
        # 签名段**先不解码**：`alg` 白名单要在碰签名之前生效
        return header, payload, signing_input, sig_b64

    def _pick_key(self, header: Mapping[str, Any]) -> PublicKey:
        """算法白名单 + 选 key。

        **第一步就拒非 RS256**：``none`` 与 ``HS256`` 在这里就结束，
        不会走到模幂那一步（防算法混淆，`27:71`）。
        """
        alg = header.get("alg")
        if alg != ALG_RS256:  # 严格相等：'rs256' / 'RS256 ' / 'none' 全拒
            raise IdTokenInvalid("alg_not_allowed")
        if header.get("crit"):
            raise IdTokenInvalid("crit_unsupported")
        kid = header.get("kid")
        if kid is None:
            if len(self._keys) != 1:
                raise IdTokenInvalid("kid_missing")
            return next(iter(self._keys.values()))
        if not isinstance(kid, str):
            raise IdTokenInvalid("kid_invalid")
        key = self._keys.get(kid)
        if key is None:
            raise IdTokenInvalid("kid_unknown")
        return key

    # -- 对外 ---------------------------------------------------------
    def verify(
        self,
        token: str,
        *,
        nonce: str,
        now: int | None = None,
    ) -> IdTokenClaims:
        """完整校验。任何一项不过都抛 :class:`IdTokenInvalid`。"""
        header, payload, signing_input, sig_b64 = self._split(token)
        # 1) 算法白名单（`none`/`HS256` 到此为止）
        key = self._pick_key(header)
        # 2) 签名（此刻才解 base64url，`alg` 不对时连解码都不做）
        if not verify_rs256(signing_input, b64u_decode(sig_b64), key):
            raise IdTokenInvalid("signature_invalid")

        now = int(time.time()) if now is None else int(now)

        # iss：**精确字符串相等**（不做大小写/尾斜杠归一化，归一化本身就是绕过）
        if payload.get("iss") != self._issuer:
            raise IdTokenInvalid("issuer_mismatch")

        aud = payload.get("aud")
        audiences: tuple[str, ...]
        if isinstance(aud, str):
            audiences = (aud,)
        elif isinstance(aud, list) and all(isinstance(a, str) for a in aud):
            audiences = tuple(aud)
        else:
            raise IdTokenInvalid("audience_malformed")
        if self._audience not in audiences:
            raise IdTokenInvalid("audience_mismatch")
        if len(audiences) > 1 and payload.get("azp") != self._audience:
            # OIDC Core §3.1.3.7 第 4 条：多 aud 时 azp 必须是本客户端
            raise IdTokenInvalid("azp_mismatch")

        exp = payload.get("exp")
        if not isinstance(exp, int) or isinstance(exp, bool):
            raise IdTokenInvalid("exp_missing")
        if now > exp + self._leeway:
            raise IdTokenInvalid("expired")

        iat = payload.get("iat")
        if not isinstance(iat, int) or isinstance(iat, bool):
            raise IdTokenInvalid("iat_missing")
        if iat > now + self._leeway:
            raise IdTokenInvalid("iat_in_future")

        nbf = payload.get("nbf")
        if isinstance(nbf, int) and not isinstance(nbf, bool) and now + self._leeway < nbf:
            raise IdTokenInvalid("not_yet_valid")

        # nonce：一次性、绑定本次授权请求。用 compare_digest 防时序侧信道。
        got_nonce = payload.get("nonce")
        if not isinstance(got_nonce, str) or not hmac.compare_digest(got_nonce, nonce):
            raise IdTokenInvalid("nonce_mismatch")

        sub = payload.get("sub")
        if not isinstance(sub, str) or not sub.strip():
            raise IdTokenInvalid("subject_missing")

        raw_amr = payload.get("amr")
        amr: tuple[str, ...]
        if raw_amr is None:
            amr = ()
        elif isinstance(raw_amr, list) and all(isinstance(a, str) for a in raw_amr):
            amr = tuple(raw_amr)
        else:
            raise IdTokenInvalid("amr_malformed")

        auth_time = payload.get("auth_time")
        if auth_time is not None and (
            not isinstance(auth_time, int) or isinstance(auth_time, bool)
        ):
            raise IdTokenInvalid("auth_time_malformed")

        acr = payload.get("acr")
        if acr is not None and not isinstance(acr, str):
            raise IdTokenInvalid("acr_malformed")

        return IdTokenClaims(
            issuer=str(payload["iss"]),
            subject=sub,
            audience=audiences,
            expires_at=exp,
            issued_at=iat,
            nonce=got_nonce,
            acr=acr or "",
            amr=amr,
            # 没有 auth_time 时用 iat：两者都代表「这次的认证时刻」，
            # 但绝不因此放宽 MFA 要求（MFA 只认 amr/acr）。
            auth_time=int(auth_time) if auth_time is not None else iat,
            raw=payload,
        )
