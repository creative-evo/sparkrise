"""自助注册限流（Redis 计数，cache 实例，**按客户端 IP**）。

依据与边界：

- 登录有「账号 + IP」双维度限流（``login_limiter.LoginRateLimiter``，`31` §410）；
  自助注册**还没有账号**（账号正是这一次要建的），所以注册只能按 **IP** 计数：
  防止脚本/代理池批量开户刷租户、刷 32 行角色能力、刷素材库。
- 计数归 **cache 空间**（``KeyKind.RATE_LIMIT``），可重建、丢了最多放宽一下。
- **不做账号维度**：被注册出来的账号名本身就是攻击者的输入，按它计数等于
  允许一个攻击者用不同账号名绕过；真正被消耗的资源是「这个 IP 开了几个户」。
- 限流命中 = 拒绝新注册（429 ``E0008``），**不写任何行**（账号/租户/能力/点数都不建）。
- 只统计**成功建户**：检查与占位在事务前一次原子完成（``reserve``），
  开户失败时由路由调 ``release`` 归还配额——否则一个正常用户的笔误会把自己锁在注册之外。
- Redis 不可用时 **fail-closed**（与登录同口径，`27` §5）：注册是写库动作，
  宁可暂时不可用也不放开无限开户。

窗口/阈值：15 分钟窗口内同一 IP 最多成功注册 **5 个**。数字与登录限流
（``MAX_FAILURES = 5`` / ``WINDOW_SECONDS = 15 * 60``）保持同一量级，便于运维
只记一套「15 分钟 5 次」心智。

## 为什么是 ``reserve`` 而不是「先 ``check`` 再 ``record``」

旧实现先读计数判断、等开户提交后再 ``record``，读与写之间有整个开户事务的窗口：
并发突发时 10 个请求都能读到 0 并全部通过，最后开出 10 个户；提交后 ``record``
写失败还会丢配额。现在把「判断 + 占位」合并进一个 Redis Lua 脚本（单线程原子执行），
路由在事务开始**前**占位；任一步失败再 ``release``（``DECR``，下限 0）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sparkrise.common.config.settings import Environment, Settings
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.transport.redis_keys import KeyKind, key

if TYPE_CHECKING:
    from redis.asyncio.client import Redis

log = get_logger("account.registration.limiter")

#: 同一 IP 在窗口内最多能成功注册多少个账号
MAX_REGISTRATIONS = 5

#: 窗口长度：15 分钟（与登录限流同窗口）
WINDOW_SECONDS = 15 * 60

#: 原子占位：计数 < 上限则 INCR 并返回放行，否则返回剩余 TTL 拒绝。
#:
#: 返回值 ``{allowed(1/0), remaining, retry_after}``。判断与 INCR 在同一个
#: 脚本里完成，Redis 单线程执行期间不会插入其它请求，因此并发突发不会超发。
#: 首次占位（count == 1）时设置窗口 TTL；后续不重置，保持固定窗口语义。
_RESERVE_SCRIPT = """
local current = tonumber(redis.call('GET', KEYS[1]) or '0')
local limit = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
if current >= limit then
  local ttl = tonumber(redis.call('TTL', KEYS[1]))
  if ttl == nil or ttl < 1 then ttl = window end
  return {0, 0, ttl}
end
local count = redis.call('INCR', KEYS[1])
if count == 1 then
  redis.call('EXPIRE', KEYS[1], window)
end
return {1, limit - count, 0}
"""

#: 失败释放：只减本 IP 的计数，**下限 0**（不把计数减成负数，也不删 key——
#: 删除 key 会清掉窗口 TTL 与其它并发占位，等于放宽限流）。
_RELEASE_SCRIPT = """
local current = tonumber(redis.call('GET', KEYS[1]) or '0')
if current <= 0 then return 0 end
return redis.call('DECR', KEYS[1])
"""


@dataclass(frozen=True, slots=True)
class RegistrationLimitResult:
    """限流判定结果（与 ``RateLimitResult`` 同形状，独立定义避免跨模块耦合）。"""

    allowed: bool
    remaining: int
    retry_after: int  # 秒；allowed=True 时为 0


class RegistrationLimiterUnavailableError(RuntimeError):
    """注册限流依赖（Redis）不可用。

    与「配额已满」是两件事：配额满 = 用户被限流（429 ``E0008``）；
    依赖故障 = 服务不可用（503 ``E0007``），必须让路由写
    ``limiter_unavailable`` 审计而不是 ``rate_limited``。
    """


class RegistrationRateLimiter:
    """按客户端 IP 的自助注册限流。**只依赖 cache 实例**。

    用法::

        r = await limiter.reserve(client_ip)
        if not r.allowed:
            raise RateLimitedError(retry_after_seconds=r.retry_after)
        try:
            # ... 开户事务 ...
        except Exception:
            await limiter.release(client_ip)
            raise

    ``reserve`` 对 Redis 依赖故障抛 ``RegistrationLimiterUnavailableError``
    （fail-closed，由路由转 503 ``E0007``），**不**伪装成配额已满的 429。
    """

    def __init__(self, cache: Redis, settings: Settings) -> None:
        self._cache = cache
        self._env: Environment = settings.environment

    def _key(self, client_ip: str) -> str:
        return key(
            KeyKind.RATE_LIMIT,
            "register",
            "ip",
            client_ip,
            environment=self._env,
        )

    async def check(self, client_ip: str) -> RegistrationLimitResult:
        """只读判断（**不写**）。保留给观测/兼容，路由用 ``reserve``。"""
        ip_key = self._key(client_ip)
        try:
            count = int(await self._cache.get(ip_key) or 0)
        except Exception:  # noqa: BLE001
            # Redis 不可用 → fail-closed（不放开无限开户）
            return RegistrationLimitResult(
                allowed=False, remaining=0, retry_after=WINDOW_SECONDS
            )

        if count >= MAX_REGISTRATIONS:
            try:
                retry = max(int(await self._cache.ttl(ip_key)), 1)
            except Exception:  # noqa: BLE001
                retry = WINDOW_SECONDS
            return RegistrationLimitResult(allowed=False, remaining=0, retry_after=retry)

        return RegistrationLimitResult(
            allowed=True,
            remaining=max(0, MAX_REGISTRATIONS - count),
            retry_after=0,
        )

    async def reserve(self, client_ip: str) -> RegistrationLimitResult:
        """原子占位：放行则计数 +1，配额已满则返回 ``allowed=False``（不动计数）。

        只有「配额已满」返回 ``allowed=False``（429 ``E0008``）；Redis 故障/超时
        抛 ``RegistrationLimiterUnavailableError``（fail-closed，路由转 503
        ``E0007`` 并写 ``limiter_unavailable`` 审计）——两者语义不同，不能混为一谈。
        """
        ip_key = self._key(client_ip)
        try:
            raw = await self._cache.eval(
                _RESERVE_SCRIPT,
                1,
                ip_key,
                MAX_REGISTRATIONS,
                WINDOW_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "注册限流占位失败（依赖故障，fail-closed 503）",
                extra=log_extra(
                    event_name="account.registration.limiter_failed",
                    error_type=type(exc).__name__,
                ),
            )
            raise RegistrationLimiterUnavailableError(
                "注册限流依赖不可用"
            ) from exc
        return _result_from_script(raw)

    async def release(self, client_ip: str) -> None:
        """归还一次占位（开户事务失败时调用）。失败只记日志，不掩盖原异常。

        即使释放失败也只是让本 IP 少一次机会——方向仍然是收紧配额，不会放宽。
        """
        ip_key = self._key(client_ip)
        try:
            await self._cache.eval(_RELEASE_SCRIPT, 1, ip_key)
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "注册配额释放失败（不放宽限流）",
                extra=log_extra(
                    event_name="account.registration.limiter_release_failed",
                    error_type=type(exc).__name__,
                ),
            )


def _result_from_script(raw: Any) -> RegistrationLimitResult:
    """把 Lua 返回的 ``[allowed, remaining, retry_after]`` 转成结果对象。"""
    allowed = int(raw[0]) == 1
    remaining = max(0, int(raw[1]))
    if allowed:
        return RegistrationLimitResult(allowed=True, remaining=remaining, retry_after=0)
    return RegistrationLimitResult(
        allowed=False,
        remaining=0,
        retry_after=max(1, int(raw[2])),
    )
