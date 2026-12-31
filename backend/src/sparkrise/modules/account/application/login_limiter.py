"""登录失败限流（Redis 计数，cache 实例）。

依据：
- `31` §410：登录失败 **15 分钟窗口 / 5 次** 后拒绝
- `31` §410：登录/邀请/恢复用**统一失败提示** + 限流，防账号枚举与暴力尝试
- `24` §16：限流计数属 **cache**（可重建，丢了最多放宽一下）

## 为什么按「账号 + IP」双维度

| 维度 | 防什么 | 若不限的后果 |
| --- | --- | --- |
| 按账号 | 针对某人的口令爆破 | 攻击者慢慢试这个账号 |
| 按 IP | 用字典扫大量账号（撞库） | 攻击者换账号试同一个口令 |

只按账号：攻击者换账号扫，每个账号试 4 次（不触发）→ 10 万账号 × 4 次。
只按 IP：攻击者用代理池，每个 IP 试 4 次。
**两个都限**才能同时挡住这两类。

## 为什么不锁账号

锁定是**拒绝服务放大器**：攻击者故意输错别人账号的口令就能锁死他。
所以这里**只延时/拒绝新尝试，不改变账号状态**；已登录的会话不受影响。

## 计数用固定窗口而非滑动窗口

固定窗口实现简单（一个 INCR + EXPIRE），代价是窗口边界可能有 2 倍突发。
对登录场景完全可接受——真正的防护是「总尝试次数」的量级约束。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sparkrise.common.config.settings import Environment, Settings
from sparkrise.common.transport.redis_keys import KeyKind, key

if TYPE_CHECKING:
    from redis.asyncio.client import Redis

#: 窗口内最大失败次数（`31` §410）
MAX_FAILURES = 5

#: 窗口长度：15 分钟（`31` §410）
WINDOW_SECONDS = 15 * 60


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    """限流判定结果。"""

    allowed: bool
    remaining: int
    retry_after: int  # 秒；allowed=True 时为 0


class LoginLimiterUnavailableError(RuntimeError):
    """登录限流依赖（Redis）不可用。

    与「配额已满」是两件事：配额满 = 用户被限流（429 ``E0008``）；
    依赖故障 = 服务不可用（503 ``E0007``），必须让路由写
    ``LOGIN_LIMITER_UNAVAILABLE`` 审计而不是 ``LOGIN_RATE_LIMITED``。
    """


class LoginRateLimiter:
    """登录失败限流。**只依赖 cache 实例**。

    用法::

        try:
            r = await limiter.check(account_name, client_ip)
        except LoginLimiterUnavailableError:
            raise DependencyUnavailableError(...)   # 503 E0007
        if not r.allowed:
            raise RateLimitedError(retry_after_seconds=r.retry_after)
        # ...校验口令...
        if ok:
            await limiter.reset(account_name)
        else:
            await limiter.record_failure(account_name, client_ip)
    """

    def __init__(self, cache: Redis, settings: Settings) -> None:
        self._cache = cache
        self._env: Environment = settings.environment

    def _keys(self, account_name: str, client_ip: str) -> tuple[str, str]:
        """两个维度的 key。**账号名先 hash 再入 key**，避免 key 里出现邮箱等 PII。"""
        import hashlib

        acct_hash = hashlib.sha256(account_name.lower().encode()).hexdigest()[:32]
        acct_key = key(KeyKind.RATE_LIMIT, "login", "acct", acct_hash, environment=self._env)
        ip_key = key(KeyKind.RATE_LIMIT, "login", "ip", client_ip, environment=self._env)
        return acct_key, ip_key

    async def check(self, account_name: str, client_ip: str) -> RateLimitResult:
        """读当前计数，判断是否放行。**不写**（写由 record_failure 做）。

        Redis 故障时抛 :class:`LoginLimiterUnavailableError`（fail-closed，
        路由转 503 ``E0007``），不伪装成「尝试次数过多」的 429。
        """
        acct_key, ip_key = self._keys(account_name, client_ip)

        try:
            acct_count = int(await self._cache.get(acct_key) or 0)
            ip_count = int(await self._cache.get(ip_key) or 0)
        except Exception as exc:  # noqa: BLE001
            # Redis 不可用时 **fail-closed**（`27` §5：拒绝新认证，不降级）；
            # 与「配额已满」区分：抛依赖不可用，由路由转 503 而不是 429。
            from sparkrise.common.observability.logging import get_logger, log_extra

            get_logger("account.login.limiter").warning(
                "登录限流检查失败（依赖故障，fail-closed 503）",
                extra=log_extra(
                    event_name="account.login.limiter_failed",
                    error_type=type(exc).__name__,
                ),
            )
            raise LoginLimiterUnavailableError("登录限流依赖不可用") from exc

        worst = max(acct_count, ip_count)
        remaining = max(0, MAX_FAILURES - worst)
        if worst >= MAX_FAILURES:
            # 取两个 key 中更长的剩余 TTL
            try:
                ttl_a = await self._cache.ttl(acct_key)
                ttl_i = await self._cache.ttl(ip_key)
                retry = max(int(ttl_a), int(ttl_i), 1)
            except Exception:  # noqa: BLE001
                retry = WINDOW_SECONDS
            return RateLimitResult(allowed=False, remaining=0, retry_after=retry)

        return RateLimitResult(allowed=True, remaining=remaining, retry_after=0)

    async def record_failure(self, account_name: str, client_ip: str) -> None:
        """记录一次失败（两个维度都 +1）。"""
        acct_key, ip_key = self._keys(account_name, client_ip)
        try:
            pipe = self._cache.pipeline()
            for k in (acct_key, ip_key):
                pipe.incr(k)
                pipe.expire(k, WINDOW_SECONDS, nx=True)  # 只在首次设 TTL
            await pipe.execute()
        except Exception:  # noqa: BLE001
            # 失败计数写不进也不影响主流程（check 的 fail-closed 已兜底）
            pass

    async def reset(self, account_name: str) -> None:
        """登录成功后只清本账号维度。

        **不能清 IP 维度**：若攻击者用同一 IP 试错多个账号，只要有一个合法账号
        登录成功就清 IP 计数，IP 维度的撞库防护会被无限重置。IP 计数只随
        15 分钟窗口自然过期。
        """
        acct_key, _ = self._keys(account_name, "")
        try:
            await self._cache.delete(acct_key)
        except Exception:  # noqa: BLE001
            pass

    async def remaining(self, account_name: str, client_ip: str) -> int:
        """剩余尝试次数（供 UI 提示，不暴露给未认证方以外的场景）。"""
        r = await self.check(account_name, client_ip)
        return r.remaining
