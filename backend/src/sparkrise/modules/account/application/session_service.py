"""客户会话服务（Redis 存储，不透明 token）。

依据：
- `26` §3.3：``sr:session:v1:{sha256(token)}`` 的字段清单
- `27` §5：Cookie ``__Host-sr_customer``，Secure/HttpOnly/SameSite=Lax/Path=/，无 Domain
- `27` §5：默认空闲 **30 分钟** / 绝对 **8 小时**
- `27` §5：Redis 不可用 → **fail-closed**（拒绝新认证，不降级）
- `31` §17：会话相关错误用 E0002（未登录）

## 设计要点

1. **token 只存 hash**
   客户端拿到随机 token，服务端只存 ``sha256(token)``。
   数据库/Redis 泄露也无法还原 token。

2. **不透明**
   token 里不含 account_id 或任何可推断信息，纯随机 256 bit。

3. **两级过期**
   - ``last_active_at`` + 30 分钟闲置 → 过期（滑动）
   - ``absolute_expires_at`` 8 小时 → 无论活跃与否（绝对）

4. **每次请求复核 credential_version**
   `27` §5：改口令/全局停用递增 ``credential_version``，旧会话立即失效。
   这意味着**每次请求都要查 DB**——这是正确的，
   因为会话本身不应成为绕过撤权的后门。

5. **Cookie 前缀 ``__Host-`` 的硬约束**
   `__Host-` 前缀要求：Secure + Path=/ + **不得设 Domain**。
   设了 Domain 浏览器会直接拒绝该 Cookie。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from sparkrise.common.config.settings import Settings
from sparkrise.common.crypto_stream import seal, unseal
from sparkrise.common.contracts.errors import ReasonCode, UnauthenticatedError
from sparkrise.common.observability.logging import get_logger, log_extra

if TYPE_CHECKING:
    from redis.asyncio.client import Redis

log = get_logger("account.session")

#: Cookie 名（`27` §5）。``__Host-`` 前缀由浏览器强制 Secure/Path=/ 无 Domain。
CUSTOMER_COOKIE = "__Host-sr_customer"

#: 空闲超时：**已按用户要求取消**（2026-12-15，用户反馈「不要设置闲置超时了」）。
#: 保留常量与字段（旧会话/前端口径仍引用）但置为 ``None``，表示不按空闲判过期；
#: 会话只受 ABSOLUTE_TIMEOUT 约束（另可随时注销/撤销）。``is_idle_expired`` 对
#: ``None`` 恒返回 False。
IDLE_TIMEOUT: timedelta | None = None

#: 绝对超时 8 小时（`27` §5）
ABSOLUTE_TIMEOUT = timedelta(hours=8)

#: 会话键前缀（`26` §3.3：``sr:session:v1:{sha256(token)}``）
KEY_PREFIX = "sr:session:v1:"

#: token 随机字节数（`26` §3.3：CSPRNG 至少 256 位）
TOKEN_BYTES = 32


def _hash_token(token: str) -> str:
    """token → sha256 hex。**只存这个，不存 token 本身**。"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _key(token: str) -> str:
    return f"{KEY_PREFIX}{_hash_token(token)}"


def new_token() -> str:
    """生成新会话 token（CSPRNG，256 位 → 64 hex）。"""
    return secrets.token_hex(TOKEN_BYTES)


def csrf_master_key(settings: Settings | None) -> bytes:
    """从**已有**配置派生 CSRF 明文加密的主密钥。

    ## 为什么复用 ``db_password``

    `26` §3.3 要求不落 CSRF 明文，`31` §275 又要求 AC-02 能返回它；
    唯一同时满足的做法是「加密存、按需解密」。加密需要一把主密钥，
    而**新增必填环境变量会让现有部署直接起不来**（Settings 是
    ``extra="forbid"`` + 必填校验）。所以这里用已注入的 DB 口令派生：

    ``HMAC(db_password, b"session-csrf-v1")``

    用途隔离由固定标签保证（同一口令派生出别的用途也是不同密钥）。
    代价：换 DB 口令 → 旧会话的 CSRF 解不开 → 退化为「重新登录」，
    这在改口令本来就要踢会话的前提下完全可接受。

    ``settings is None`` 只出现在单测里（``SessionService(fake, None)``），
    此时用空口令派生——**生产配置里 db_password 必填，不会走到这条路径**。
    """
    pwd = settings.db_password.get_secret_value() if settings is not None else ""
    return hmac.new(pwd.encode("utf-8"), b"session-csrf-v1", hashlib.sha256).digest()


@dataclass
class SessionData:
    """会话内容（`26` §3.3 字段清单）。"""

    realm: str
    account_id: str
    credential_version: int
    tenant_id: str | None
    workspace_id: str | None
    library_id: str | None
    #: 权限版本（membership.permission_version）——撤权时递增使会话失效
    permission_version: int
    csrf_token_hash: str
    created_at: str
    last_active_at: str
    absolute_expires_at: str
    #: **加密的 CSRF 明文**。Redis 里不是明文，AC-02 解密后回给前端。
    #: 为什么需要它：`31` §275 的 ``SessionView`` customer 分支要求返回
    #: ``csrf_token``，而 `26` §3.3 要求不落明文——两者只能靠「加密存储」
    #: 同时满足（前端刷新后拿不到明文就会让所有写操作 403）。
    #: 默认空串：兼容本字段上线前签发的旧会话（那时解不出，AC-02 给 null）。
    csrf_sealed: str = ""

    def to_json(self) -> str:
        return json.dumps(
            {
                "realm": self.realm,
                "account_id": self.account_id,
                "credential_version": self.credential_version,
                "tenant_id": self.tenant_id,
                "workspace_id": self.workspace_id,
                "library_id": self.library_id,
                "permission_version": self.permission_version,
                "csrf_token_hash": self.csrf_token_hash,
                "csrf_sealed": self.csrf_sealed,
                "created_at": self.created_at,
                "last_active_at": self.last_active_at,
                "absolute_expires_at": self.absolute_expires_at,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, raw: str) -> SessionData:
        d = json.loads(raw)
        return cls(
            realm=d["realm"],
            account_id=d["account_id"],
            credential_version=int(d["credential_version"]),
            tenant_id=d.get("tenant_id"),
            workspace_id=d.get("workspace_id"),
            library_id=d.get("library_id"),
            permission_version=int(d.get("permission_version", 0)),
            csrf_token_hash=d["csrf_token_hash"],
            created_at=d["created_at"],
            last_active_at=d["last_active_at"],
            absolute_expires_at=d["absolute_expires_at"],
            csrf_sealed=d.get("csrf_sealed", ""),
        )

    def is_absolutely_expired(self, now: datetime | None = None) -> bool:
        exp = datetime.fromisoformat(self.absolute_expires_at)
        return (now or datetime.now(UTC)) >= exp

    def is_idle_expired(self, now: datetime | None = None) -> bool:
        if IDLE_TIMEOUT is None:
            return False
        last = datetime.fromisoformat(self.last_active_at)
        return (now or datetime.now(UTC)) - last >= IDLE_TIMEOUT


@dataclass
class IssuedSession:
    """签发结果。

    ``token`` 只在此处出现一次，之后服务端只有 hash。
    ``csrf_token`` 明文也在此处出现，但服务端另存了一份**加密**副本
    （``SessionData.csrf_sealed``），供 `AC-02` 回读——见该字段注释。
    调用方必须：
    - ``token`` 写进 Set-Cookie（不进响应体）
    - ``csrf_token`` 返回给前端（一次性，用于后续 ``X-CSRF-Token`` 头）
    """

    token: str
    csrf_token: str
    data: SessionData
    cookie_attrs: dict[str, object] = field(default_factory=dict)


class SessionService:
    """会话读写。**只依赖 cache 实例**（`24` §16：会话属 cache）。"""

    def __init__(self, cache: Redis, settings: Settings) -> None:
        self._cache = cache
        self._settings = settings
        # 主密钥在构造时派生一次：每个请求都要解 CSRF 明文，别重复算 HMAC
        self._csrf_key = csrf_master_key(settings)

    # ---------------- 签发 ----------------

    async def issue(
        self,
        *,
        account_id: str,
        credential_version: int,
        tenant_id: str | None,
        permission_version: int,
        workspace_id: str | None = None,
        library_id: str | None = None,
        realm: str = "customer",
    ) -> IssuedSession:
        """签发新会话。

        **CSRF token 同时生成**并返回——前端需要它放进 ``X-CSRF-Token``。
        服务端存 hash 供比对；**另存一份加密的明文**，让 AC-02 在页面刷新
        后还能把它交回前端（否则写操作全部 403）。
        """
        token = new_token()
        csrf_token = new_token()  # 与 session token 等强度，但独立
        now = datetime.now(UTC)
        absolute = now + ABSOLUTE_TIMEOUT

        data = SessionData(
            realm=realm,
            account_id=account_id,
            credential_version=credential_version,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            library_id=library_id,
            permission_version=permission_version,
            csrf_token_hash=_hash_token(csrf_token),
            created_at=now.isoformat(),
            last_active_at=now.isoformat(),
            absolute_expires_at=absolute.isoformat(),
            csrf_sealed=seal(self._csrf_key, csrf_token),
        )

        # TTL 取绝对过期（Redis 层面兜底）；空闲过期由业务判断
        ttl = int(ABSOLUTE_TIMEOUT.total_seconds())
        await self._cache.set(_key(token), data.to_json(), ex=ttl)

        # 维护反向索引：account_id -> {token_hash}，供 revoke_all_for_account 用。
        # 索引 TTL 与用户活跃周期对齐（绝对过期 + 1h 余量），避免长期堆积。
        idx_key = f"sr:session:acct:v1:{account_id}"
        await self._cache.sadd(idx_key, _hash_token(token))
        await self._cache.expire(idx_key, ttl + 3600)

        log.info(
            "会话已签发",
            extra=log_extra(event_name="session.issued"),
        )
        return IssuedSession(
            token=token,
            csrf_token=csrf_token,
            data=data,
            cookie_attrs=cookie_attrs(absolute, value=token),
        )

    # ---------------- 读取 ----------------

    async def load(self, token: str | None) -> SessionData | None:
        """读会话并做**过期与版本校验**。

        校验顺序（任一失败即视为过期，返回 None 由调用方决定错误码）：
        1. token 存在且格式合理
        2. Redis 中有记录
        3. 未绝对过期
        4. 未空闲过期
        """
        if not token or len(token) != TOKEN_BYTES * 2:
            return None

        raw = await self._cache.get(_key(token))
        if raw is None:
            return None

        try:
            data = SessionData.from_json(raw)
        except Exception:  # noqa: BLE001
            # 数据损坏：当作无效会话（不猜测修复）
            log.warning(
                "会话数据损坏",
                extra=log_extra(event_name="session.corrupt"),
            )
            return None

        if data.is_absolutely_expired():
            await self._cache.delete(_key(token))
            return None
        if data.is_idle_expired():
            await self._cache.delete(_key(token))
            return None

        return data

    async def touch(self, token: str) -> None:
        """刷新空闲时间（滑动过期）。

        每次成功认证后调用。**不延长绝对过期**。
        """
        raw = await self._cache.get(_key(token))
        if raw is None:
            return
        try:
            data = SessionData.from_json(raw)
        except Exception:  # noqa: BLE001
            return
        data.last_active_at = datetime.now(UTC).isoformat()
        # TTL 保持到绝对过期，不因 touch 而延长
        ttl = int(
            (
                datetime.fromisoformat(data.absolute_expires_at) - datetime.now(UTC)
            ).total_seconds()
        )
        if ttl <= 0:
            await self._cache.delete(_key(token))
            return
        await self._cache.set(_key(token), data.to_json(), ex=ttl)

    async def update_scope(
        self,
        token: str,
        *,
        tenant_id: str,
        workspace_id: str | None,
        library_id: str | None,
        permission_version: int | None = None,
    ) -> SessionData | None:
        """改写**已存在**会话的范围（``AC-05`` 上下文选择）。

        ## 为什么需要这个方法

        `AC-05` 的语义是「选择上下文」——选择必须**留在会话里**，
        否则下一次请求的 ``scope`` 还是登录时那一份（只有 ``tenant_id``），
        建计划/列素材都会报「会话未选中工作区/素材库」。
        登录只写 ``tenant_id``（`issue`` 的默认值是空的），
        所以「选择」这一步必须能改会话，否则前端 UI 选了也没用。

        ## 身份与安全锚点：除 ``permission_version`` 跨租户刷外一律不动

        - ``account_id`` / ``realm``：会话身份，改了就是换人
        - ``credential_version``：改了等于伪造「口令已轮换」
        - ``csrf_token_hash`` / ``csrf_sealed``：换了 CSRF 会让在途写请求全 403

        ## ``permission_version`` 的规则：同租户不刷，跨租户才刷

        中间件每次请求都比对 ``membership.permission_version``
        （``app/middleware/auth.py``）：不一致 = 租户内权限矩阵被改过，
        旧会话的 ``capabilities`` 已过期 → 401 要求重新登录。
        **这个保护不能因为「选择」而被绕过**，所以：

        - **同租户**（``session.tenant_id == tenant_id``）：**一字不动**。
          即使调用方传了 ``permission_version`` 也忽略——否则一次选择动作
          就能把「权限被改过」这件事刷掉，撤权失效。
        - **跨租户**（租户真的变了）：旧值是**上一个租户**的，与新租户无关；
          不刷就会让下一次请求拿旧值比新租户的 membership → 必然 401，
          等于「切租户 = 被踢下线」。所以此时采用调用方传入的
          ``permission_version``（路由层已经查过新租户的 membership，
          不在这里重复查库，保持 application 不依赖仓储）。

        范围是否**合法**由调用方（路由）先核验完再调用本方法；
        本方法只负责「写」。顺序很重要：先写后核验等于把未授权范围写进会话。

        ## TTL

        与 ``touch`` 同一口径：``absolute_expires_at`` **不重新计算**，
        Redis TTL 取「绝对过期 - 现在」。所以本方法既不会延长绝对过期
        （8 小时硬上限不变），也不会因为写回而丢掉 TTL（不会变成永久键）。

        会话不存在 / 已绝对过期 / 已空闲过期 → 返回 ``None``，由调用方 401。
        """
        # 复用 load：token 形状、Redis 缺失、两级过期的判断只应有一份实现
        data = await self.load(token)
        if data is None:
            return None

        # 先判断「换租户」再改字段——改完就比不出来了
        tenant_changed = data.tenant_id != tenant_id

        data.tenant_id = tenant_id
        data.workspace_id = workspace_id
        data.library_id = library_id

        # 同租户内保持原值（保护仍然生效）；只有真的换了租户才接手新值
        if tenant_changed and permission_version is not None:
            data.permission_version = int(permission_version)

        # TTL 由**未改动**的 absolute_expires_at 推出，写回不会延长绝对过期
        ttl = int(
            (
                datetime.fromisoformat(data.absolute_expires_at) - datetime.now(UTC)
            ).total_seconds()
        )
        if ttl <= 0:
            await self._cache.delete(_key(token))
            return None

        await self._cache.set(_key(token), data.to_json(), ex=ttl)
        log.info(
            "会话范围已更新",
            extra=log_extra(event_name="session.scope_updated"),
        )
        return data

    # ---------------- 失效 ----------------

    async def revoke(self, token: str) -> None:
        """注销当前会话（退出登录）。**幂等**：不存在也不报错。"""
        h = _hash_token(token)
        # 先从索引移除（需要知道 account_id，所以先读）
        raw = await self._cache.get(_key(token))
        if raw is not None:
            try:
                aid = SessionData.from_json(raw).account_id
                await self._cache.srem(f"sr:session:acct:v1:{aid}", h)
            except Exception:  # noqa: BLE001
                pass
        await self._cache.delete(_key(token))
        log.info("会话已注销", extra=log_extra(event_name="session.revoked"))

    async def revoke_all_for_account(self, account_id: str) -> int:
        """注销某账号的所有会话（改口令/停用/撤权时调用）。

        `27` §5：递增 ``credential_version`` 后旧会话应失效。
        后者由 ``credential_version`` 比对兜底；本方法主动清理，
        双保险。

        **实现说明**：Redis 无法按 value 索引，这里额外维护反向索引
        ``sr:session:acct:v1:{account_id}`` 存 token hash 集合。
        不使用 ``SCAN`` 全库扫（会阻塞慢查询）。
        """
        idx_key = f"sr:session:acct:v1:{account_id}"
        hashes = await self._cache.smembers(idx_key)
        if not hashes:
            return 0
        # key 用 hash 直接拼（索引里存的就是 hash）
        keys = [f"{KEY_PREFIX}{h}" for h in hashes]
        deleted = await self._cache.delete(*keys)
        await self._cache.delete(idx_key)
        log.info(
            "账号全部会话已注销",
            extra=log_extra(event_name="session.revoked_all"),
        )
        return int(deleted)

    # ---------------- CSRF ----------------

    def csrf_plaintext(self, data: SessionData) -> str | None:
        """解出会话里保存的 CSRF 明文（供 `AC-02` 回给前端）。

        - 本字段上线后签发的会话：能解出，前端刷新后仍可继续写操作
        - 旧会话（``csrf_sealed`` 为空）：返回 ``None``，前端提示重新登录
        - 密文损坏/换过部署密钥：``unseal`` 返回 ``None``，**不抛 500**
        """
        if not data.csrf_sealed:
            return None
        return unseal(self._csrf_key, data.csrf_sealed)

    def verify_csrf(self, data: SessionData, csrf_token: str | None) -> bool:
        """校验 CSRF token。

        `26` §3.3：服务端存 ``csrf_token_hash``，比对 hash。
        用 ``secrets.compare_digest`` 防时序攻击。
        """
        if not csrf_token:
            return False
        return secrets.compare_digest(_hash_token(csrf_token), data.csrf_token_hash)


def cookie_attrs(expires: datetime, *, value: str) -> dict[str, object]:
    """客户 Cookie 属性（`27` §5）。

    - ``value``：会话 token（**必须传**，否则 Cookie 值为空）
    - ``secure=True``：``__Host-`` 前缀要求
    - ``httponly=True``：JS 不可读，防 XSS 窃取
    - ``samesite="lax"``：跨站 POST 不携带（CSRF 第一道防线）
    - ``path="/"``：``__Host-`` 要求
    - **不设 domain**：``__Host-`` 明确禁止

    .. warning::
       早期版本漏了 ``value`` 参数，导致 ``Set-Cookie: __Host-sr_customer=""``
       ——登录返回 200 但下一次请求必然 401。这是 WL-126 用真实 e2e 抓到的。
    """
    if not value:
        raise ValueError("cookie value 不能为空（会话 token 必须写入 Cookie）")
    return {
        "key": CUSTOMER_COOKIE,
        "value": value,
        "secure": True,
        "httponly": True,
        "samesite": "lax",
        "path": "/",
        "expires": expires,
    }


def require_session(data: SessionData | None) -> SessionData:
    """断言会话存在，否则抛 401。"""
    if data is None:
        raise UnauthenticatedError(
            message="会话已过期，请重新登录",
            reason=ReasonCode.AUTH_SESSION_EXPIRED,
        )
    return data


def check_credential_version(data: SessionData, current_version: int) -> None:
    """比对 ``credential_version``（`27` §5）。

    不等即说明口令已改/账号已停用 → 会话必须失效。
    """
    if data.credential_version != current_version:
        raise UnauthenticatedError(
            message="凭据已变更，请重新登录",
            reason=ReasonCode.AUTH_SESSION_EXPIRED,
        )
