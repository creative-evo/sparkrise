"""口令服务与登录限流测试。

真实环境验证（argon2 125ms/次、限流双维度）已在 WL-125 完成，
本文件固化那些断言。

**用 FakeRedis 而非 mock 被测逻辑**：被测的是限流算法，不是 Redis。
"""

from __future__ import annotations

import hashlib
from typing import Any

import pytest

from sparkrise.common.contracts.errors import ValidationError
from sparkrise.modules.account.application.login_limiter import (
    MAX_FAILURES,
    WINDOW_SECONDS,
    LoginLimiterUnavailableError,
    LoginRateLimiter,
)
from sparkrise.modules.account.application.password_service import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    generate_temporary_password,
    hash_password,
    needs_rehash,
    verify_password,
)


class FakeRedis:
    """最小 Redis 语义（含 pipeline/ttl）。"""

    def __init__(self) -> None:
        self.store: dict[str, int] = {}

    async def get(self, k: str) -> str | None:
        v = self.store.get(k)
        return str(v) if v is not None else None

    async def incr(self, k: str) -> int:
        self.store[k] = self.store.get(k, 0) + 1
        return self.store[k]

    async def expire(self, k: str, ttl: int, nx: bool = False) -> bool:
        return True

    async def ttl(self, k: str) -> int:
        return WINDOW_SECONDS if k in self.store else -2

    async def delete(self, *keys: str) -> int:
        n = 0
        for k in keys:
            if k in self.store:
                del self.store[k]
                n += 1
        return n

    def pipeline(self) -> FakePipeline:
        return FakePipeline(self)


class FakePipeline:
    def __init__(self, redis: FakeRedis) -> None:
        self._r = redis
        self._ops: list[tuple[str, tuple[Any, ...]]] = []

    def incr(self, k: str) -> FakePipeline:
        self._ops.append(("incr", (k,)))
        return self

    def expire(self, k: str, ttl: int, nx: bool = False) -> FakePipeline:
        self._ops.append(("expire", (k, ttl)))
        return self

    async def execute(self) -> list[Any]:
        out = []
        for name, args in self._ops:
            out.append(await getattr(self._r, name)(*args))
        return out


# ---------------------------------------------------------------------------
# 口令
# ---------------------------------------------------------------------------


class TestPasswordHashing:
    def test_phc_format(self) -> None:
        """`26` DBT-001：PHC 格式，不是单次 SHA256。"""
        h = hash_password("correct-horse-battery")
        assert h.startswith("$argon2id$v=19$m=65536,t=3,p=4$")
        assert not h.startswith("sha256")

    def test_verify_correct(self) -> None:
        h = hash_password("correct-horse-battery")
        assert verify_password(h, "correct-horse-battery") is True

    def test_verify_wrong(self) -> None:
        h = hash_password("correct-horse-battery")
        assert verify_password(h, "wrong") is False

    def test_random_salt(self) -> None:
        """同一口令两次哈希必须不同（随机盐）。"""
        a = hash_password("correct-horse-battery")
        b = hash_password("correct-horse-battery")
        assert a != b

    def test_needs_rehash_false_for_new(self) -> None:
        assert needs_rehash(hash_password("correct-horse-battery")) is False

    def test_needs_rehash_true_for_garbage(self) -> None:
        assert needs_rehash("not-a-valid-hash") is True

    def test_verify_garbage_hash_returns_false(self) -> None:
        """坏哈希不能抛异常（否则成为探测点）。"""
        assert verify_password("garbage", "x") is False

    def test_verify_empty_inputs(self) -> None:
        assert verify_password("", "x") is False
        assert verify_password("$argon2id$...", "") is False


class TestPasswordStrength:
    def test_too_short(self) -> None:
        with pytest.raises(ValidationError):
            hash_password("a" * (MIN_PASSWORD_LENGTH - 1))

    def test_too_long(self) -> None:
        with pytest.raises(ValidationError):
            hash_password("aB3$" * (MAX_PASSWORD_LENGTH // 4 + 1))

    def test_repeated_chars_rejected(self) -> None:
        with pytest.raises(ValidationError):
            hash_password("a" * 20)

    def test_min_length_accepted(self) -> None:
        # 12 字符且字符集足够
        hash_password("abcd1234EFGH")

    def test_no_complexity_rules(self) -> None:
        """刻意不强制大小写/数字/符号（NIST SP 800-63B 反对该规则）。"""
        # 全小写但够长且字符多样 → 应通过
        hash_password("correcthorsebattery")


class TestTemporaryPassword:
    def test_length(self) -> None:
        assert len(generate_temporary_password()) >= 20

    def test_unique(self) -> None:
        assert len({generate_temporary_password() for _ in range(50)}) == 50


# ---------------------------------------------------------------------------
# 限流
# ---------------------------------------------------------------------------


class _FakeSettings:
    """只带限流需要的字段（environment）。"""

    class environment:  # noqa: N801
        value = "dev"


@pytest.fixture()
def limiter() -> tuple[LoginRateLimiter, FakeRedis]:
    fake = FakeRedis()
    return LoginRateLimiter(fake, _FakeSettings()), fake  # type: ignore[arg-type]


class TestLoginLimiter:
    async def test_initial_allowed(self, limiter) -> None:
        lim, _ = limiter
        r = await lim.check("a@b.c", "1.2.3.4")
        assert r.allowed is True
        assert r.remaining == MAX_FAILURES

    async def test_blocked_after_max_failures(self, limiter) -> None:
        """`31` §410：5 次失败后拒绝，窗口 15 分钟。"""
        lim, _ = limiter
        for _ in range(MAX_FAILURES):
            await lim.record_failure("a@b.c", "1.2.3.4")
        r = await lim.check("a@b.c", "1.2.3.4")
        assert r.allowed is False
        assert r.retry_after > 0

    async def test_remaining_decreases(self, limiter) -> None:
        lim, _ = limiter
        await lim.record_failure("a@b.c", "1.2.3.4")
        r = await lim.check("a@b.c", "1.2.3.4")
        assert r.remaining == MAX_FAILURES - 1

    async def test_reset_clears_account_only(self, limiter) -> None:
        """登录成功只清本账号维度；IP 维度计数保留（防止用合法账号重置 IP 限流）。"""
        lim, fake = limiter
        for _ in range(3):
            await lim.record_failure("a@b.c", "1.2.3.4")
        acct_key, ip_key = lim._keys("a@b.c", "1.2.3.4")
        assert fake.store.get(acct_key) == 3
        assert fake.store.get(ip_key) == 3
        await lim.reset("a@b.c")
        assert acct_key not in fake.store
        assert fake.store.get(ip_key) == 3
        assert (await lim.check("a@b.c", "1.2.3.4")).allowed is True

    async def test_reset_does_not_clear_ip_counter(self, limiter) -> None:
        """**撞库防护回归**：同 IP 对 victim 试错 5 次后，另一个合法账号登录成功
        不能清掉 IP 计数——否则攻击者可用自己的账号无限重置 IP 维度。"""
        lim, _ = limiter
        ip = "1.2.3.4"
        for _ in range(MAX_FAILURES):
            await lim.record_failure("victim@b.c", ip)
        await lim.reset("attacker@b.c")  # 合法账号登录成功
        r = await lim.check("victim2@b.c", ip)
        assert r.allowed is False

    async def test_ip_dimension_blocks_other_accounts(self, limiter) -> None:
        """**撞库防护**：同 IP 试错多账号后，换新账号也被拒。"""
        lim, _ = limiter
        ip = "1.2.3.4"
        for _ in range(MAX_FAILURES):
            await lim.record_failure("victim1@b.c", ip)
        r = await lim.check("victim2@b.c", ip)
        assert r.allowed is False

    async def test_account_dimension_blocks_other_ips(self, limiter) -> None:
        """**爆破防护**：同账号换 IP 仍被拒（防代理池绕过）。"""
        lim, _ = limiter
        acct = "target@b.c"
        for _ in range(MAX_FAILURES):
            await lim.record_failure(acct, "10.0.0.1")
        r = await lim.check(acct, "10.0.0.99")
        assert r.allowed is False

    async def test_account_name_not_in_key(self, limiter) -> None:
        """**PII 保护**：key 里不能有明文邮箱。"""
        lim, fake = limiter
        acct = "someone@example.com"
        await lim.record_failure(acct, "1.2.3.4")
        for k in fake.store:
            assert "someone@example.com" not in k
            assert "someone" not in k
        # 但应有 hash 版本
        h = hashlib.sha256(acct.lower().encode()).hexdigest()[:32]
        assert any(h in k for k in fake.store)

    async def test_case_insensitive_account(self, limiter) -> None:
        """账号名归一（小写）后再 hash，大小写变体不能绕过限流。"""
        lim, _ = limiter
        for _ in range(MAX_FAILURES):
            await lim.record_failure("User@B.C", "1.2.3.4")
        r = await lim.check("user@b.c", "1.2.3.4")
        assert r.allowed is False

    async def test_window_seconds_is_15min(self) -> None:
        assert WINDOW_SECONDS == 900

    async def test_fail_closed_on_redis_error(self) -> None:
        """Redis 不可用 → **fail-closed**（`27` §5：拒绝新认证，不降级）。"""

        class BrokenRedis(FakeRedis):
            async def get(self, k: str) -> str | None:
                raise ConnectionError("redis down")

        lim = LoginRateLimiter(BrokenRedis(), _FakeSettings())  # type: ignore[arg-type]
        with pytest.raises(LoginLimiterUnavailableError):
            await lim.check("a@b.c", "1.2.3.4")
        # 依赖故障不是「配额已满」：必须抛依赖不可用（路由转 503），
        # 不能返回 allowed=False 让路由误报 429「尝试次数过多」。


class TestRateLimitErrorKwarg:
    """限流异常的**参数名必须正确**（WL-175 由前端联调实测发现的真 bug）。

    `AppError.__init__` 的形参是 ``retry_after_seconds``，而代码曾写成
    ``retry_after=`` → `TypeError` → 本应 429 E0008 的响应变成 500 E0006。

    **为什么测试抓不到**：`RateLimitedError` 只在「登录失败次数超限」时构造，
    而既有测试只测了 `LoginLimiter.check()` 的返回值，没有真的构造异常。
    这类「只在某条分支构造对象」的缺陷，主路径测试天然覆盖不到。
    """

    def test_rate_limited_error_accepts_retry_after_seconds(self) -> None:
        from sparkrise.common.contracts.errors import RateLimitedError

        e = RateLimitedError(message="请稍后重试", retry_after_seconds=30)
        assert e.http_status == 429
        # retry_after_seconds 落在错误信封的 data 里（不是异常自身的属性）
        assert e.data.retry_after_seconds == 30

    def test_rate_limited_error_rejects_retry_after_kwarg(self) -> None:
        """**反证**：``retry_after=`` 必须抛 TypeError。

        这条断言固定「正确参数名是 ``retry_after_seconds``」这个事实，
        防止后人照着错误的写法「修回来」。
        """
        import pytest

        from sparkrise.common.contracts.errors import RateLimitedError

        with pytest.raises(TypeError):
            RateLimitedError(message="x", retry_after=30)  # type: ignore[call-arg]

    def test_auth_route_uses_correct_kwarg(self) -> None:
        """路由源码里不许出现 ``retry_after=``（只许 ``retry_after_seconds=``）。"""
        import re
        from pathlib import Path

        p = (
            Path(__file__).resolve().parents[2]
            / "src" / "sparkrise" / "modules" / "account"
            / "api" / "routes" / "auth.py"
        )
        src = p.read_text(encoding="utf-8")
        # 匹配「retry_after=」但排除「retry_after_seconds=」
        bad = re.findall(r"\bretry_after\s*=(?!=)", src)
        assert not bad, (
            f"auth.py 里有 {len(bad)} 处 ``retry_after=``，"
            f"应为 ``retry_after_seconds=``（AppError 无 retry_after 形参）"
        )
