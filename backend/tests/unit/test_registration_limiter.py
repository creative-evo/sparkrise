"""``RegistrationRateLimiter`` 的原子占位 / 释放 / fail-closed 单元测试。

## 要证明的三件事

| 主张 | 怎么证明 |
| --- | --- |
| 检查与占位是一个原子操作 | 10 个并发 ``reserve`` 同 IP 只有 5 个放行；假 cache 的 ``get/incr`` 故意让出事件循环，非原子的「先读后写」会全部放行 |
| 失败释放配额且不误伤别人 | ``release`` 只减本 IP 计数、下限 0，不删除/不动其它 IP 的 key |
| Redis 不可用 fail-closed | ``reserve`` 返回 ``allowed=False``（路由据此拒绝），``release`` 不抛异常掩盖原错误 |

## 变异验证说明

把 ``reserve`` 改回「先 ``check`` 再 ``record``」（两次 cache 往返、中间让出事件循环），
``test_concurrent_reserve_is_atomic`` 会得到 10 个放行而不是 5 个，测试变红；
把 ``release`` 的 ``DECR`` 改成删除 key 或不设下限，对应释放/隔离用例变红。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.common.config.settings import Environment
from sparkrise.modules.account.application.registration_limiter import (
    MAX_REGISTRATIONS,
    WINDOW_SECONDS,
    RegistrationLimiterUnavailableError,
    RegistrationLimitResult,
    RegistrationRateLimiter,
)


class _FakeSettings:
    environment = Environment.DEV


class AtomicEvalCache:
    """可控假 cache：``eval`` 原子执行 Lua 语义，``get/incr`` 故意让出事件循环。

    - ``eval``：进入后先 ``await asyncio.sleep(0)`` 模拟网络往返；之后的读改写
      **不再 await**，等价于 Redis 单线程执行 Lua 的原子性。
    - ``get`` / ``incr``：每次调用都让出事件循环；若生产代码退回「先读后写」，
      并发任务会全部读到旧值，从而暴露竞态。
    """

    def __init__(self) -> None:
        self.store: dict[str, int] = {}
        self.ttls: dict[str, int] = {}
        self.fail = False
        self.eval_calls = 0

    async def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> Any:
        if self.fail:
            raise RuntimeError("redis down")
        await asyncio.sleep(0)
        self.eval_calls += 1
        k = keys_and_args[0]
        if "DECR" in script:
            cur = self.store.get(k, 0)
            if cur <= 0:
                return 0
            self.store[k] = cur - 1
            return self.store[k]
        if "INCR" in script:
            limit = int(keys_and_args[1])
            window = int(keys_and_args[2])
            cur = self.store.get(k, 0)
            if cur >= limit:
                ttl = self.ttls.get(k, -2)
                if ttl < 1:
                    ttl = window
                return [0, 0, ttl]
            new = cur + 1
            self.store[k] = new
            if new == 1:
                self.ttls[k] = window
            return [1, limit - new, 0]
        raise AssertionError(f"unexpected script: {script[:60]}")

    async def get(self, k: str) -> str | None:
        if self.fail:
            raise RuntimeError("redis down")
        await asyncio.sleep(0)
        v = self.store.get(k)
        return str(v) if v is not None else None

    async def incr(self, k: str) -> int:
        if self.fail:
            raise RuntimeError("redis down")
        await asyncio.sleep(0)
        self.store[k] = self.store.get(k, 0) + 1
        return self.store[k]

    async def expire(self, k: str, ttl: int, nx: bool = False) -> bool:
        if self.fail:
            raise RuntimeError("redis down")
        await asyncio.sleep(0)
        if nx and k in self.ttls:
            return False
        self.ttls[k] = ttl
        return True

    async def ttl(self, k: str) -> int:
        if self.fail:
            raise RuntimeError("redis down")
        await asyncio.sleep(0)
        return self.ttls.get(k, -2)


def _limiter(cache: Any) -> RegistrationRateLimiter:
    return RegistrationRateLimiter(cache, _FakeSettings())  # type: ignore[arg-type]


class TestReserveAtomicity:
    def test_reserve_allows_max_then_denies(self) -> None:
        cache = AtomicEvalCache()
        limiter = _limiter(cache)

        results = asyncio.run(_reserve_many(limiter, "9.9.9.9", MAX_REGISTRATIONS))
        assert all(r.allowed for r in results)
        assert [r.remaining for r in results] == [4, 3, 2, 1, 0]

        denied = asyncio.run(limiter.reserve("9.9.9.9"))
        assert denied.allowed is False
        assert denied.remaining == 0
        assert denied.retry_after == WINDOW_SECONDS
        # 被拒不增加计数（超限时不再 INCR）
        assert cache.store[limiter._key("9.9.9.9")] == MAX_REGISTRATIONS

    def test_expire_only_set_on_first_reserve(self) -> None:
        cache = AtomicEvalCache()
        limiter = _limiter(cache)

        asyncio.run(limiter.reserve("7.7.7.7"))
        key = limiter._key("7.7.7.7")
        assert cache.ttls[key] == WINDOW_SECONDS
        cache.ttls[key] = 123
        asyncio.run(limiter.reserve("7.7.7.7"))
        # 后续占位不重置 TTL（固定窗口语义）
        assert cache.ttls[key] == 123

    def test_concurrent_reserve_is_atomic(self) -> None:
        """并发突发 10 个只能放行 5 个。

        变异验证：把 ``reserve`` 改回 ``check()`` + ``record()``（读与写之间
        有 cache 往返 await），本用例会放行 >5 个。
        """
        cache = AtomicEvalCache()
        limiter = _limiter(cache)

        results = asyncio.run(_reserve_many(limiter, "8.8.8.8", 10))

        allowed = [r for r in results if r.allowed]
        denied = [r for r in results if not r.allowed]
        assert len(allowed) == MAX_REGISTRATIONS
        assert len(denied) == 5
        assert cache.store[limiter._key("8.8.8.8")] == MAX_REGISTRATIONS

    def test_naive_read_then_write_would_over_admit(self) -> None:
        """证明假 cache 确实能暴露非原子写法（原子用例不是空跑）。"""
        cache = AtomicEvalCache()
        limiter = _limiter(cache)
        key = limiter._key("6.6.6.6")

        async def naive() -> bool:
            current = int(await cache.get(key) or 0)
            if current >= MAX_REGISTRATIONS:
                return False
            await cache.incr(key)
            return True

        async def run() -> list[bool]:
            return list(await asyncio.gather(*(naive() for _ in range(10))))

        outcomes = asyncio.run(run())
        assert sum(outcomes) > MAX_REGISTRATIONS

    def test_different_ips_do_not_share_quota(self) -> None:
        cache = AtomicEvalCache()
        limiter = _limiter(cache)
        asyncio.run(_reserve_many(limiter, "1.1.1.1", MAX_REGISTRATIONS))
        assert asyncio.run(limiter.reserve("2.2.2.2")).allowed is True

    def test_key_namespace_is_registration_specific(self) -> None:
        limiter = _limiter(AtomicEvalCache())
        k = limiter._key("3.3.3.3")
        assert ":rl:register:ip:" in k
        assert "login" not in k


class TestRelease:
    def test_release_returns_quota(self) -> None:
        cache = AtomicEvalCache()
        limiter = _limiter(cache)

        asyncio.run(_reserve_many(limiter, "5.5.5.5", 2))
        asyncio.run(limiter.release("5.5.5.5"))
        assert cache.store[limiter._key("5.5.5.5")] == 1

        asyncio.run(limiter.release("5.5.5.5"))
        assert cache.store[limiter._key("5.5.5.5")] == 0

        # 仍可继续占满 5 次（释放确实归还了配额）
        results = asyncio.run(_reserve_many(limiter, "5.5.5.5", MAX_REGISTRATIONS))
        assert all(r.allowed for r in results)

    def test_release_never_goes_negative(self) -> None:
        cache = AtomicEvalCache()
        limiter = _limiter(cache)
        asyncio.run(limiter.release("4.4.4.4"))
        asyncio.run(limiter.release("4.4.4.4"))
        assert cache.store.get(limiter._key("4.4.4.4"), 0) == 0

    def test_release_only_touches_own_ip(self) -> None:
        cache = AtomicEvalCache()
        limiter = _limiter(cache)
        asyncio.run(_reserve_many(limiter, "1.1.1.1", 3))
        asyncio.run(_reserve_many(limiter, "2.2.2.2", 2))

        asyncio.run(limiter.release("1.1.1.1"))

        assert cache.store[limiter._key("1.1.1.1")] == 2
        assert cache.store[limiter._key("2.2.2.2")] == 2


class TestFailClosed:
    def test_redis_error_raises_unavailable_not_quota_full(self) -> None:
        """Redis 故障必须与「配额已满」区分：抛依赖不可用异常，而非 429 结果。

        变异验证：把 ``reserve`` 改回吞异常返回 ``allowed=False``，本用例变红，
        且路由会把依赖故障误报成 429 ``E0008`` 并写 ``rate_limited`` 审计。
        """
        cache = AtomicEvalCache()
        cache.fail = True
        limiter = _limiter(cache)

        with pytest.raises(RegistrationLimiterUnavailableError):
            asyncio.run(limiter.reserve("9.9.9.9"))

    def test_quota_full_is_plain_denied_result(self) -> None:
        """只有配额满才是 ``allowed=False``（路由据此 429 E0008）。"""
        cache = AtomicEvalCache()
        limiter = _limiter(cache)
        asyncio.run(_reserve_many(limiter, "9.9.9.9", MAX_REGISTRATIONS))
        result = asyncio.run(limiter.reserve("9.9.9.9"))
        assert isinstance(result, RegistrationLimitResult)
        assert result.allowed is False
        assert result.remaining == 0
        assert result.retry_after == WINDOW_SECONDS

    def test_release_error_is_swallowed(self) -> None:
        cache = AtomicEvalCache()
        cache.fail = True
        limiter = _limiter(cache)
        # 不得抛出掩盖业务原始异常
        asyncio.run(limiter.release("9.9.9.9"))

    def test_check_is_read_only(self) -> None:
        cache = AtomicEvalCache()
        limiter = _limiter(cache)
        r = asyncio.run(limiter.check("9.9.9.9"))
        assert r.allowed is True and r.remaining == MAX_REGISTRATIONS
        assert cache.store == {}


async def _reserve_many(
    limiter: RegistrationRateLimiter, ip: str, n: int
) -> list[RegistrationLimitResult]:
    return list(await asyncio.gather(*(limiter.reserve(ip) for _ in range(n))))


# 让 pytest-asyncio 未安装时也不影响（本文件全部用 asyncio.run）
pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")
