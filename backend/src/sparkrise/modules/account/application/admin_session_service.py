"""后台会话（console realm，`__Host-sr_admin`）。

依据：
- `27` §5：``__Host-sr_admin`` **仅 console 主机**，空闲 **15 分钟** / 绝对 **4 小时**
- `27` §5：高风险动作需 **5 分钟内 MFA 再认证**（step-up）
- `27` §5：客户/后台会话**用途与 ACL 隔离，互不接受**
- `26` DBT-084：``account_platform_operator``（OIDC 身份绑定，不按 email 合并）
- `31` §14.1：读能力（会话已验 MFA 不额外要求 step-up）

## 与客户会话的四点差异

| 项 | 客户 | 后台 |
| --- | --- | --- |
| Cookie | `__Host-sr_customer` | **`__Host-sr_admin`** |
| 空闲 | 30 分钟 | **15 分钟** |
| 绝对 | 8 小时 | **4 小时** |
| realm | `customer` | **`platform_admin`** |
| 认证方式 | 口令（Argon2id） | **OIDC + 强制 MFA** |

## 为什么必须有 step-up

后台能操作租户停用、点数调整、退款。若一次登录 4 小时内一直有效，
攻击者拿到一次会话就能做任意高危操作。

step-up 要求：**高危动作前 5 分钟内**有一次 MFA 验证。
这缩短了「会话被盗」到「造成损失」的窗口。

## 为什么会话不存 OIDC token

`27` §5：IdP token **只在服务端**，浏览器不存 JWT/refresh token。
所以会话只存 ``operator_id`` 与 ``auth_time``，不存 id_token。
每次请求不复验 JWT——那是 IdP 的职责；我们只信任「登录时已验证」。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from sparkrise.common.auth.mfa import has_mfa
from sparkrise.common.crypto_stream import seal, unseal
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.account.application.session_service import csrf_master_key

if TYPE_CHECKING:
    from redis.asyncio.client import Redis

    from sparkrise.common.config.settings import Settings

log = get_logger("account.admin_session")

#: 后台 Cookie 名（`27` §5）。仅 console 主机。
ADMIN_COOKIE = "__Host-sr_admin"

#: 后台空闲超时 15 分钟（`27` §5）
ADMIN_IDLE_TIMEOUT = timedelta(minutes=15)

#: 后台绝对超时 4 小时（`27` §5）
ADMIN_ABSOLUTE_TIMEOUT = timedelta(hours=4)

#: 高危动作的 step-up 窗口：5 分钟（`27` §5）
STEP_UP_WINDOW = timedelta(minutes=5)

#: 键前缀（`26` §3.3：``sr:admin_session:v1:{sha256(token)}``）
ADMIN_KEY_PREFIX = "sr:admin_session:v1:"

#: 平台四种岗位（`31` §14：A/O/F/R）
PLATFORM_ROLES: frozenset[str] = frozenset(
    {"platform_admin", "platform_ops", "platform_finance", "platform_auditor"}
)


def _hash(t: str) -> str:
    return hashlib.sha256(t.encode()).hexdigest()


@dataclass
class AdminSessionData:
    """后台会话内容（`27` §5 + `31` §14）。

    **不含** id_token / refresh_token（`27` §5：只有服务端持有）。
    """

    realm: str
    operator_id: str
    role_codes: tuple[str, ...]
    permission_version: int
    #: IdP 身份摘要（issuer+subject 的 hash），便于审计关联
    identity_digest: str
    #: 认证时间（step-up 判断基准）
    auth_time: str
    #: 本次认证的 acr/amr（用于确认 MFA 真的发生）
    acr: str
    amr: tuple[str, ...]
    csrf_token_hash: str
    created_at: str
    last_active_at: str
    absolute_expires_at: str
    #: **加密的 CSRF 明文**。Redis 里不是明文，MG-03 解密后回给前端。
    #: 为什么需要它：后台刷新页面后会话仍有效，但 CSRF 明文只在登录时下发一次，
    #: 没有它所有写操作都会被 CSRF 中间件拒绝（403 AUTH_CSRF_INVALID）。
    #: 与客户域 ``SessionData.csrf_sealed`` 同构，共用 ``common/crypto_stream``。
    csrf_sealed: str = ""

    def to_json(self) -> str:
        return json.dumps(
            {
                "realm": self.realm,
                "operator_id": self.operator_id,
                "role_codes": list(self.role_codes),
                "permission_version": self.permission_version,
                "identity_digest": self.identity_digest,
                "auth_time": self.auth_time,
                "acr": self.acr,
                "amr": list(self.amr),
                "csrf_token_hash": self.csrf_token_hash,
                "csrf_sealed": self.csrf_sealed,
                "created_at": self.created_at,
                "last_active_at": self.last_active_at,
                "absolute_expires_at": self.absolute_expires_at,
            },
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, raw: str) -> AdminSessionData:
        d = json.loads(raw)
        return cls(
            realm=d["realm"],
            operator_id=d["operator_id"],
            role_codes=tuple(d["role_codes"]),
            permission_version=int(d["permission_version"]),
            identity_digest=d["identity_digest"],
            auth_time=d["auth_time"],
            acr=d.get("acr", ""),
            amr=tuple(d.get("amr", [])),
            csrf_token_hash=d["csrf_token_hash"],
            created_at=d["created_at"],
            last_active_at=d["last_active_at"],
            absolute_expires_at=d["absolute_expires_at"],
            # 旧会话没有该字段：缺省空串 → csrf_plaintext 返回 None（不 500）
            csrf_sealed=d.get("csrf_sealed", ""),
        )

    # ---- 过期判断 ----

    def is_absolutely_expired(self, now: datetime | None = None) -> bool:
        return (now or datetime.now(UTC)) >= datetime.fromisoformat(
            self.absolute_expires_at
        )

    def is_idle_expired(self, now: datetime | None = None) -> bool:
        last = datetime.fromisoformat(self.last_active_at)
        return (now or datetime.now(UTC)) - last >= ADMIN_IDLE_TIMEOUT

    # ---- step-up ----

    def needs_step_up(self, now: datetime | None = None) -> bool:
        """高危动作是否需要重新验证 MFA。

        `27` §5：**高危动作需 5 分钟内 MFA**。
        判断基准是 ``auth_time``（最近一次真实验证的时间），
        不是 ``last_active_at``——后者每次请求都刷，会导致永不需要 step-up。
        """
        auth = datetime.fromisoformat(self.auth_time)
        return (now or datetime.now(UTC)) - auth > STEP_UP_WINDOW

    def has_mfa(self) -> bool:
        """是否真的做过 MFA（amr 含 MFA 方法，或 acr 表明 LoA2+）。

        `27` §5：不能把「OIDC 成功」当作「MFA 已生效」。
        """
        return has_mfa(self.amr, self.acr)


@dataclass
class IssuedAdminSession:
    token: str
    csrf_token: str
    data: AdminSessionData


class AdminSessionService:
    """后台会话读写。**只依赖 cache**（配置仅用于派生 CSRF 密钥），
    与客户会话共享实例但**键前缀独立**。"""

    def __init__(self, cache: Redis, settings: Settings | None = None) -> None:
        self._cache = cache
        # 与客户域共用同一个派生（``csrf_master_key``），不另立一套密钥。
        # ``settings is None`` 只出现在单测里，生产由 ``_sessions()`` 传真实配置。
        self._csrf_key = csrf_master_key(settings)

    def _key(self, token: str) -> str:
        return f"{ADMIN_KEY_PREFIX}{_hash(token)}"

    def csrf_plaintext(self, data: AdminSessionData) -> str | None:
        """解出 CSRF 明文（供 ``MG-03`` 回给前端）。

        与客户域 ``SessionService.csrf_plaintext`` 同构：

        - 本字段上线后签发的会话：能解出，后台刷新页面后仍可继续写操作
        - 旧会话（``csrf_sealed`` 为空）或密文损坏：返回 ``None``，**不抛 500**
        """
        if not data.csrf_sealed:
            return None
        return unseal(self._csrf_key, data.csrf_sealed)

    async def issue(
        self,
        *,
        operator_id: str,
        role_codes: tuple[str, ...],
        permission_version: int,
        oidc_issuer: str,
        oidc_subject: str,
        acr: str,
        amr: tuple[str, ...],
    ) -> IssuedAdminSession:
        """签发后台会话。

        **强制要求 MFA**：``amr``/``acr`` 都不含 MFA 标记时拒绝签发。
        `27` §5：「声明缺失或不可信即拒绝，不能把 OIDC 成功当 MFA 已生效」。
        """
        if not has_mfa(amr, acr):
            raise _MfaRequired(
                f"后台登录要求 MFA，但 amr={list(amr)}/acr={acr} 均不含 MFA 标记"
            )

        # 岗位必须都在受控集合内
        unknown = set(role_codes) - PLATFORM_ROLES
        if unknown:
            raise _InvalidOperator(f"未知平台岗位: {sorted(unknown)}")

        token = secrets.token_hex(32)
        csrf = secrets.token_hex(32)
        now = datetime.now(UTC)
        absolute = now + ADMIN_ABSOLUTE_TIMEOUT

        data = AdminSessionData(
            realm="platform_admin",
            operator_id=operator_id,
            role_codes=role_codes,
            permission_version=permission_version,
            identity_digest=_hash(f"{oidc_issuer}|{oidc_subject}"),
            auth_time=now.isoformat(),
            acr=acr,
            amr=amr,
            csrf_token_hash=_hash(csrf),
            csrf_sealed=seal(self._csrf_key, csrf),
            created_at=now.isoformat(),
            last_active_at=now.isoformat(),
            absolute_expires_at=absolute.isoformat(),
        )

        await self._cache.set(
            self._key(token),
            data.to_json(),
            ex=int(ADMIN_ABSOLUTE_TIMEOUT.total_seconds()),
        )
        log.info(
            "后台会话已签发",
            extra=log_extra(event_name="admin_session.issued"),
        )
        return IssuedAdminSession(token=token, csrf_token=csrf, data=data)

    async def load(self, token: str | None) -> AdminSessionData | None:
        """加载并校验过期。"""
        if not token or len(token) != 64:
            return None
        raw = await self._cache.get(self._key(token))
        if raw is None:
            return None
        try:
            data = AdminSessionData.from_json(raw)
        except Exception:  # noqa: BLE001
            log.warning(
                "后台会话数据损坏",
                extra=log_extra(event_name="admin_session.corrupt"),
            )
            return None

        if data.is_absolutely_expired() or data.is_idle_expired():
            await self._cache.delete(self._key(token))
            return None
        # 会话必须真的做过 MFA（防伪造会话）
        if not data.has_mfa():
            await self._cache.delete(self._key(token))
            log.error(
                "后台会话缺少 MFA 标记，已销毁",
                extra=log_extra(event_name="admin_session.no_mfa"),
            )
            return None
        return data

    async def touch(self, token: str) -> None:
        """刷新空闲时间（不延长绝对过期，不刷新 auth_time）。"""
        raw = await self._cache.get(self._key(token))
        if raw is None:
            return
        try:
            data = AdminSessionData.from_json(raw)
        except Exception:  # noqa: BLE001
            return
        data.last_active_at = datetime.now(UTC).isoformat()
        ttl = int(
            (
                datetime.fromisoformat(data.absolute_expires_at) - datetime.now(UTC)
            ).total_seconds()
        )
        if ttl <= 0:
            await self._cache.delete(self._key(token))
            return
        await self._cache.set(self._key(token), data.to_json(), ex=ttl)

    async def elevate(self, token: str, *, acr: str, amr: tuple[str, ...]) -> bool:
        """完成一次 step-up 再认证：刷新 ``auth_time``。

        只有真正带 MFA 标记的再认证才会刷新。
        """
        if not has_mfa(amr, acr):
            return False
        raw = await self._cache.get(self._key(token))
        if raw is None:
            return False
        try:
            data = AdminSessionData.from_json(raw)
        except Exception:  # noqa: BLE001
            return False
        data.auth_time = datetime.now(UTC).isoformat()
        data.acr = acr
        data.amr = amr
        ttl = int(
            (
                datetime.fromisoformat(data.absolute_expires_at) - datetime.now(UTC)
            ).total_seconds()
        )
        if ttl <= 0:
            return False
        await self._cache.set(self._key(token), data.to_json(), ex=ttl)
        log.info("后台 step-up 完成", extra=log_extra(event_name="admin_session.step_up"))
        return True

    async def revoke(self, token: str) -> None:
        await self._cache.delete(self._key(token))


class _MfaRequired(Exception):
    """未满足 MFA 要求。"""


class _InvalidOperator(Exception):
    """岗位码非法。"""


def admin_cookie_attrs(expires: datetime, *, value: str) -> dict[str, object]:
    """后台 Cookie 属性。

    与客户会话相同的安全标志，但**名字不同**——
    `27` §5：客户/后台 Cookie 不共享，互不接受。
    """
    if not value:
        raise ValueError("cookie value 不能为空")
    return {
        "key": ADMIN_COOKIE,
        "value": value,
        "secure": True,
        "httponly": True,
        "samesite": "strict",  # 后台更严：Strict 而非 Lax
        "path": "/",
        "expires": expires,
    }
