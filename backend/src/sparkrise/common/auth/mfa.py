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

- **只看 amr**，不把 ``acr`` 单独当证据：``acr`` 是「承诺的保证级别」，
  ``amr`` 才是「实际用过的方法」。只信前者等于信 IdP 的口头保证。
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
