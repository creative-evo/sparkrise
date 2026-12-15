"""自助注册限流（Redis 计数，cache 实例，**按客户端 IP**）。

依据与边界：

- 登录有「账号 + IP」双维度限流（``login_limiter.LoginRateLimiter``，`31` §410）；
  自助注册**还没有账号**（账号正是这一次要建的），所以注册只能按 **IP** 计数：
  防止脚本/代理池批量开户刷租户、刷 32 行角色能力、刷素材库。
- 计数归 **cache 空间**（``KeyKind.RATE_LIMIT``），可重建、丢了最多放宽一下。
- **不做账号维度**：被注册出来的账号名本身就是攻击者的输入，按它计数等于
  允许一个攻击者用不同账号名绕过；真正被消耗的资源是「这个 IP 开了几个户」。
- 限流命中 = 拒绝新注册（429 ``E0008``），**不写任何行**（账号/租户/能力/点数都不建）。
- 只统计**成功建户**（``record()``）；参数非法、重名冲突这类失败不计数——
  否则一个正常用户的笔误会把自己锁在注册之外。
- Redis 不可用时 **fail-closed**（与登录同口径，`27` §5）：注册是写库动作，
  宁可暂时不可用也不放开无限开户。

窗口/阈值：15 分钟窗口内同一 IP 最多成功注册 **5 个**。数字与登录限流
（`MAX_FAILURES = 5` / `WINDOW_SECONDS = 15 * 60`）保持同一量级，便于运维
只记一套「15 分钟 5 次」心智。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sparkrise.common.config.settings import Environment, Settings
from sparkrise.common.transport.redis_keys import KeyKind, key

if TYPE_CHECKING:
    from redis.asyncio.client import Redis

#: 同一 IP 在窗口内最多能成功注册多少个账号
MAX_REGISTRATIONS = 5

#: 窗口长度：15 分钟（与登录限流同窗口）
WINDOW_SECONDS = 15 * 60


@dataclass(frozen=True, slots=True)
class RegistrationLimitResult:
    """限流判定结果（与 ``RateLimitResult`` 同形状，独立定义避免跨模块耦合）。"""

    allowed: bool
    remaining: int
    retry_after: int  # 秒；allowed=True 时为 0


class RegistrationRateLimiter:
    """按客户端 IP 的自助注册限流。**只依赖 cache 实例**。

    用法::

        r = await limiter.check(client_ip)
        if not r.allowed:
            raise RateLimitedError(retry_after_seconds=r.retry_after)
        # ... 建户成功 ...
        await limiter.record(client_ip)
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
        """读当前计数判断是否放行（**不写**；写由 ``record`` 做）。"""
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

    async def record(self, client_ip: str) -> None:
        """记一次成功注册（IP 维度 +1，首次设 15 分钟 TTL）。"""
        ip_key = self._key(client_ip)
        try:
            pipe = self._cache.pipeline()
            pipe.incr(ip_key)
            pipe.expire(ip_key, WINDOW_SECONDS, nx=True)
            await pipe.execute()
        except Exception:  # noqa: BLE001
            # 计数写不进不阻断本次成功（check 已放行）；下次 check 仍按当前计数判定
            pass
