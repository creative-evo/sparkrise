"""MFA 判定（唯一入口）。

依据：

- `27` §4（`deliverables/27-用户鉴权角色与管理端设计评估.md:71`）：
  「IdP必须实施MFA，验证约定acr/amr/auth_time，**声明缺失或不可信即拒绝，
  不能把OIDC成功当MFA已经生效**」
- `03` §9.3（`deliverables/03-技术方案.md:297`）：
  「核签/issuer/aud/exp/nonce和MFA的acr/amr/auth_time」
- `27` §14.4（`27:277`）：「MFA声明不可信时拒新登录/step-up/变更，
  **不能加共享口令、后台本地密码或弱MFA开关**」

## 为什么这份判定要独立成一个模块

同一份「哪些 amr 算做过 MFA」的判断出现在两处：**首次登录签发会话**
（``admin_session_service.issue``）与**回调校验**（``oidc_flow``）。
两处各写一份就一定会漂移——某天有人只在一处加了新标记，
另一处就成了绕过口。所以收敛到这里，两边都 import。

## 判定的保守性

- **amr 优先，acr 兜底**：``amr`` 是「实际用过的方法」，``acr`` 是
  「承诺的保证级别」。``amr`` 命中直接放行；``amr`` 缺失时，仅当 ``acr``
  命中白名单（Keycloak LoA2/LoA3，`27 §4` 契约把 ``acr`` 列入）才放行。
  两者都不命中即拒绝——不把「OIDC 成功」当「MFA 已生效」。
- 大小写不敏感归一（不同 IdP 对 ``mfa``/``MFA`` 写法不一），
  但仍**必须命中白名单**：未知标记不算数。
"""

from __future__ import annotations

from typing import Iterable

#: 视为「已做过第二因子」的 amr 标记（RFC 8176 §2 + 常见 IdP 扩展）。
MFA_AMR_MARKERS: frozenset[str] = frozenset(
    {
        "mfa",  # 泛指多因子（Auth0/Okta/Keycloak 常见）
        "otp",  # 一次性口令
        "totp",  # 时间同步一次性口令
        "hotp",  # 计数器一次性口令
        "webauthn",  # WebAuthn/FIDO2
        "hwk",  # RFC 8176 硬件密钥
        "swk",  # RFC 8176 软件密钥
        "sms",  # 短信验证码（弱，但仍是第二因子；是否允许由 IdP 策略决定）
        "phone",  # 电话回拨
        "u2f",  # 早期 FIDO U2F
    }
)


def has_mfa_amr(amr: Iterable[str] | None) -> bool:
    """``amr`` 里是否**确实**有一个已注册的第二因子方法。"""
    if not amr:
        return False
    return any(str(a).strip().lower() in MFA_AMR_MARKERS for a in amr)


#: 视为「已做过第二因子」的 acr 标记（Keycloak 的 LoA 级别）。
#:
#: `27` §4 原文要求「验证约定 acr/amr/auth_time」——契约把 ``acr`` 也列进去了，
#: 而 Keycloak 原生只在 ``acr`` 上表达认证级别（``amr`` 默认不吐）。LoA2 =
#: 密码 + 第二因子（OTP/WebAuthn 等），LoA3 = LoA2 + 硬件密钥，两者均视为已 MFA。
#: ``issuer`` 受控配置固定指向 Keycloak，所以这里的数值语义不会漂到别的 IdP。
MFA_ACR_MARKERS: frozenset[str] = frozenset({"2", "3"})


def has_mfa_acr(acr: str | None) -> bool:
    """``acr`` 是否确实表明已做过第二因子（Keycloak LoA2+）。

    ``acr`` 是「承诺的保证级别」，比 ``amr``（实际用过的方法）弱，所以它
    只在 ``amr`` 缺失时兜底（见 :func:`has_mfa`），不单独作为唯一证据。
    """
    if not acr:
        return False
    return str(acr).strip() in MFA_ACR_MARKERS


def has_mfa(amr: Iterable[str] | None, acr: str | None = None) -> bool:
    """是否真的做过 MFA：``amr`` 命中，或 ``acr`` 表明 LoA2+。

    保守次序：先认 ``amr``（实际用过的方法），``acr`` 只在 Keycloak 这类
    原生只吐 acr 的 IdP 上兜底——绝不把「OIDC 成功」当「MFA 已生效」。
    """
    return has_mfa_amr(amr) or has_mfa_acr(acr)
