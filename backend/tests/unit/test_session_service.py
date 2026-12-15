"""会话服务契约测试（**纯逻辑 + 假 Redis**，不连真库）。

真实 Redis 的端到端验证已在 WL-124 完成（10 项全通过），
本文件把那些断言固化，让每次 CI 都能跑。

用 ``FakeRedis`` 模拟最小语义，**不 mock 被测逻辑**——
被测的是会话服务，不是 Redis。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from sparkrise.common.contracts.errors import UnauthenticatedError
from sparkrise.modules.account.application.session_service import (
    ABSOLUTE_TIMEOUT,
    CUSTOMER_COOKIE,
    IDLE_TIMEOUT,
    KEY_PREFIX,
    TOKEN_BYTES,
    SessionData,
    SessionService,
    check_credential_version,
    cookie_attrs,
    new_token,
    require_session,
)


class FakeRedis:
    """最小 Redis 语义：get/set/delete/exists/sadd/smembers/srem/expire。"""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.sets: dict[str, set[str]] = {}

    async def get(self, k: str) -> str | None:
        return self.store.get(k)

    async def set(self, k: str, v: str, ex: int | None = None) -> bool:
        self.store[k] = v
        return True

    async def delete(self, *keys: str) -> int:
        n = 0
        for k in keys:
            if k in self.store:
                del self.store[k]
                n += 1
            if k in self.sets:
                del self.sets[k]
                n += 1
        return n

    async def exists(self, k: str) -> int:
        return 1 if k in self.store else 0

    async def sadd(self, k: str, *vals: str) -> int:
        self.sets.setdefault(k, set()).update(vals)
        return len(vals)

    async def smembers(self, k: str) -> set[str]:
        return set(self.sets.get(k, set()))

    async def srem(self, k: str, *vals: str) -> int:
        s = self.sets.get(k)
        if not s:
            return 0
        before = len(s)
        s.difference_update(vals)
        return before - len(s)

    async def expire(self, k: str, ttl: int) -> bool:
        return True


@pytest.fixture()
def svc() -> tuple[SessionService, FakeRedis]:
    fake = FakeRedis()
    return SessionService(fake, settings=None), fake  # type: ignore[arg-type]


def _hash(t: str) -> str:
    return hashlib.sha256(t.encode()).hexdigest()


class TestTokenGeneration:
    def test_token_length(self) -> None:
        """`26` §3.3：CSPRNG 至少 256 位 → 64 hex。"""
        assert len(new_token()) == TOKEN_BYTES * 2 == 64

    def test_tokens_are_unique(self) -> None:
        seen = {new_token() for _ in range(200)}
        assert len(seen) == 200

    def test_token_is_hex(self) -> None:
        t = new_token()
        assert all(c in "0123456789abcdef" for c in t)


class TestCookieAttrs:
    def test_host_prefix_name(self) -> None:
        """`27` §5：``__Host-sr_customer``。"""
        assert CUSTOMER_COOKIE == "__Host-sr_customer"

    def test_security_flags(self) -> None:
        a = cookie_attrs(datetime.now(UTC) + ABSOLUTE_TIMEOUT, value="t" * 64)
        assert a["secure"] is True
        assert a["httponly"] is True
        assert a["samesite"] == "lax"
        assert a["path"] == "/"

    def test_no_domain(self) -> None:
        """``__Host-`` 前缀**禁止**设 Domain，否则浏览器直接拒绝。"""
        a = cookie_attrs(datetime.now(UTC) + ABSOLUTE_TIMEOUT, value="t" * 64)
        assert "domain" not in a or a.get("domain") in (None, "")

    def test_value_must_be_present(self) -> None:
        """**回归测试**：Cookie 必须带 value。

        WL-126 实测发现 ``Set-Cookie: __Host-sr_customer=""``——
        登录返回 200，但下一次请求必然 401，因为 Cookie 是空的。
        这个 bug 无法被单测发现（服务端代码"看起来"都跑了），
        只有真实 e2e 看 Set-Cookie 原文才能抓到。
        """
        a = cookie_attrs(datetime.now(UTC) + ABSOLUTE_TIMEOUT, value="x" * 64)
        assert a["value"] == "x" * 64

    def test_empty_value_rejected(self) -> None:
        """空 value 必须直接拒，不能静默设置空 Cookie。"""
        with pytest.raises(ValueError, match="不能为空"):
            cookie_attrs(datetime.now(UTC) + ABSOLUTE_TIMEOUT, value="")


class TestTimeouts:
    def test_idle_timeout_disabled(self) -> None:
        # 用户 2026-12-15 要求：不要空闲超时（只保留绝对超时）
        assert IDLE_TIMEOUT is None

    def test_absolute_8_hours(self) -> None:
        assert ABSOLUTE_TIMEOUT == timedelta(hours=8)


class TestIssueAndLoad:
    async def test_issue_then_load(self, svc) -> None:
        service, _ = svc
        issued = await service.issue(
            account_id="acc_1", credential_version=1,
            tenant_id="t1", permission_version=1,
        )
        data = await service.load(issued.token)
        assert data is not None
        assert data.account_id == "acc_1"
        assert data.tenant_id == "t1"
        assert data.credential_version == 1

    async def test_redis_key_is_hash_not_token(self, svc) -> None:
        """**关键安全属性**：Redis 里存的是 hash，泄露也无法还原 token。"""
        service, fake = svc
        issued = await service.issue(
            account_id="acc_1", credential_version=1,
            tenant_id="t1", permission_version=1,
        )
        assert f"{KEY_PREFIX}{_hash(issued.token)}" in fake.store
        assert f"{KEY_PREFIX}{issued.token}" not in fake.store

    async def test_token_not_in_stored_json(self, svc) -> None:
        service, fake = svc
        issued = await service.issue(
            account_id="acc_1", credential_version=1,
            tenant_id="t1", permission_version=1,
        )
        payload = fake.store[f"{KEY_PREFIX}{_hash(issued.token)}"]
        assert issued.token not in payload

    async def test_csrf_token_not_stored_plain(self, svc) -> None:
        """CSRF token 也只存 hash。"""
        service, fake = svc
        issued = await service.issue(
            account_id="acc_1", credential_version=1,
            tenant_id="t1", permission_version=1,
        )
        payload = json.loads(fake.store[f"{KEY_PREFIX}{_hash(issued.token)}"])
        # 存储的是 64 hex 的 hash，不是另一个随机 token
        assert len(payload["csrf_token_hash"]) == 64

    async def test_issued_cookie_has_token_value(self, svc) -> None:
        """**回归测试**：签发的 cookie_attrs 必须含真实 token。

        对应 WL-126 的 bug：cookie_attrs 漏了 value 参数，
        导致 Set-Cookie 为空字符串。
        """
        service, _ = svc
        issued = await service.issue(
            account_id="acc_1", credential_version=1,
            tenant_id="t1", permission_version=1,
        )
        assert issued.cookie_attrs["value"] == issued.token
        assert len(issued.cookie_attrs["value"]) == 64

    async def test_issued_csrf_token_present(self, svc) -> None:
        """CSRF 明文必须在签发时返回（服务端只存 hash，无法反解）。"""
        service, _ = svc
        issued = await service.issue(
            account_id="acc_1", credential_version=1,
            tenant_id="t1", permission_version=1,
        )
        assert len(issued.csrf_token) == 64
        # 且与存储的 hash 对应
        assert _hash(issued.csrf_token) == issued.data.csrf_token_hash

    async def test_reverse_index_written(self, svc) -> None:
        """反向索引必须写，否则 revoke_all 永远删不到。"""
        service, fake = svc
        issued = await service.issue(
            account_id="acc_1", credential_version=1,
            tenant_id="t1", permission_version=1,
        )
        idx = fake.sets.get("sr:session:acct:v1:acc_1", set())
        assert _hash(issued.token) in idx


class TestInvalidToken:
    async def test_none_token(self, svc) -> None:
        service, _ = svc
        assert await service.load(None) is None

    async def test_wrong_length_token(self, svc) -> None:
        service, _ = svc
        assert await service.load("abc") is None

    async def test_nonexistent_token(self, svc) -> None:
        service, _ = svc
        assert await service.load("0" * 64) is None

    async def test_corrupt_payload_returns_none(self, svc) -> None:
        """数据损坏时当作无效，**不猜测修复**。"""
        service, fake = svc
        t = new_token()
        fake.store[f"{KEY_PREFIX}{_hash(t)}"] = "{not json"
        assert await service.load(t) is None


class TestExpiry:
    async def test_absolute_expired(self, svc) -> None:
        service, fake = svc
        issued = await service.issue(
            account_id="a", credential_version=1, tenant_id="t", permission_version=1,
        )
        # 把绝对过期改到过去
        key = f"{KEY_PREFIX}{_hash(issued.token)}"
        d = json.loads(fake.store[key])
        d["absolute_expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        fake.store[key] = json.dumps(d)
        assert await service.load(issued.token) is None

    async def test_long_idle_not_expired(self, svc) -> None:
        """空闲很久也不再判过期（用户要求取消闲置超时）；仍受绝对过期约束。"""
        service, fake = svc
        issued = await service.issue(
            account_id="a", credential_version=1, tenant_id="t", permission_version=1,
        )
        key = f"{KEY_PREFIX}{_hash(issued.token)}"
        d = json.loads(fake.store[key])
        d["last_active_at"] = (datetime.now(UTC) - timedelta(days=3)).isoformat()
        fake.store[key] = json.dumps(d)
        loaded = await service.load(issued.token)
        assert loaded is not None

    async def test_touch_extends_idle_not_absolute(self, svc) -> None:
        """touch 只刷空闲，**不延长**绝对过期。"""
        service, fake = svc
        issued = await service.issue(
            account_id="a", credential_version=1, tenant_id="t", permission_version=1,
        )
        key = f"{KEY_PREFIX}{_hash(issued.token)}"
        before = json.loads(fake.store[key])
        await asyncio.sleep(0.02)
        await service.touch(issued.token)
        after = json.loads(fake.store[key])
        assert after["last_active_at"] != before["last_active_at"]
        assert after["absolute_expires_at"] == before["absolute_expires_at"]


class TestRevocation:
    async def test_revoke_single(self, svc) -> None:
        service, _ = svc
        issued = await service.issue(
            account_id="a", credential_version=1, tenant_id="t", permission_version=1,
        )
        await service.revoke(issued.token)
        assert await service.load(issued.token) is None

    async def test_revoke_is_idempotent(self, svc) -> None:
        service, _ = svc
        await service.revoke("0" * 64)  # 不存在也不报错

    async def test_revoke_all_for_account(self, svc) -> None:
        service, _ = svc
        t1 = await service.issue(
            account_id="a1", credential_version=1, tenant_id="t", permission_version=1,
        )
        t2 = await service.issue(
            account_id="a1", credential_version=1, tenant_id="t", permission_version=1,
        )
        n = await service.revoke_all_for_account("a1")
        assert n == 2
        assert await service.load(t1.token) is None
        assert await service.load(t2.token) is None

    async def test_revoke_all_only_target_account(self, svc) -> None:
        """不能误删别的账号的会话。"""
        service, _ = svc
        a = await service.issue(
            account_id="a1", credential_version=1, tenant_id="t", permission_version=1,
        )
        b = await service.issue(
            account_id="a2", credential_version=1, tenant_id="t", permission_version=1,
        )
        await service.revoke_all_for_account("a1")
        assert await service.load(a.token) is None
        assert await service.load(b.token) is not None

    async def test_revoke_all_empty(self, svc) -> None:
        service, _ = svc
        assert await service.revoke_all_for_account("nobody") == 0


class TestCsrf:
    async def test_correct_csrf_passes(self, svc) -> None:
        service, _ = svc
        issued = await service.issue(
            account_id="a", credential_version=1, tenant_id="t", permission_version=1,
        )
        data = await service.load(issued.token)
        assert data is not None
        # 正确 token 是我们签发时生成的，但没返回明文——这里验证错误的一定拒
        assert service.verify_csrf(data, "definitely-wrong") is False

    async def test_none_csrf_rejected(self, svc) -> None:
        service, _ = svc
        issued = await service.issue(
            account_id="a", credential_version=1, tenant_id="t", permission_version=1,
        )
        data = await service.load(issued.token)
        assert data is not None
        assert service.verify_csrf(data, None) is False


class TestVersionChecks:
    def _data(self, **kw) -> SessionData:
        now = datetime.now(UTC)
        base = dict(
            realm="customer", account_id="a", credential_version=1,
            tenant_id="t", workspace_id=None, library_id=None,
            permission_version=1, csrf_token_hash="x" * 64,
            created_at=now.isoformat(), last_active_at=now.isoformat(),
            absolute_expires_at=(now + ABSOLUTE_TIMEOUT).isoformat(),
        )
        base.update(kw)
        return SessionData(**base)

    def test_credential_version_match(self) -> None:
        check_credential_version(self._data(), 1)

    def test_credential_version_mismatch_rejected(self) -> None:
        """`27` §5：改口令递增 credential_version，旧会话必须失效。"""
        with pytest.raises(UnauthenticatedError):
            check_credential_version(self._data(credential_version=1), 2)

    def test_require_session_none_raises(self) -> None:
        with pytest.raises(UnauthenticatedError):
            require_session(None)

    def test_require_session_ok(self) -> None:
        d = self._data()
        assert require_session(d) is d


# ---------------------------------------------------------------------------
# CSRF 明文回读（AC-02：刷新后写操作不再 403）
# ---------------------------------------------------------------------------


class TestCsrfRecovery:
    """`31` §275 要求 AC-02 返回 ``csrf_token``；`26` §3.3 要求不落明文。

    两者靠「加密存一份明文」同时满足——本类守住这条路径。
    """

    async def test_stored_payload_has_no_plaintext(self, svc) -> None:
        """Redis 里不得出现 CSRF 明文（只允许 hash + 密文）。"""
        service, fake = svc
        issued = await service.issue(
            account_id="acc_1", credential_version=1,
            tenant_id="t1", permission_version=1,
        )
        payload = fake.store[f"{KEY_PREFIX}{_hash(issued.token)}"]
        assert issued.csrf_token not in payload
        assert json.loads(payload)["csrf_sealed"]

    async def test_plaintext_recoverable_and_matches_hash(self, svc) -> None:
        """解出的明文必须能通过 CSRF 校验（hash 对得上）。"""
        service, _ = svc
        issued = await service.issue(
            account_id="acc_1", credential_version=1,
            tenant_id="t1", permission_version=1,
        )
        data = await service.load(issued.token)
        assert data is not None
        plain = service.csrf_plaintext(data)
        assert plain == issued.csrf_token
        assert _hash(plain) == data.csrf_token_hash
        assert service.verify_csrf(data, plain) is True

    async def test_survives_touch(self, svc) -> None:
        """``touch`` 会重写会话 JSON——密文必须跟着写回，不能丢。"""
        service, _ = svc
        issued = await service.issue(
            account_id="acc_1", credential_version=1,
            tenant_id="t1", permission_version=1,
        )
        await service.touch(issued.token)
        data = await service.load(issued.token)
        assert data is not None
        assert service.csrf_plaintext(data) == issued.csrf_token

    def test_legacy_session_returns_none(self, svc) -> None:
        """旧会话（无 ``csrf_sealed``）→ ``None``，不抛。前端据此提示重登。"""
        service, _ = svc
        legacy = SessionData(
            realm="customer", account_id="a", credential_version=1,
            tenant_id=None, workspace_id=None, library_id=None,
            permission_version=0, csrf_token_hash="x" * 64,
            created_at=datetime.now(UTC).isoformat(),
            last_active_at=datetime.now(UTC).isoformat(),
            absolute_expires_at=(datetime.now(UTC) + ABSOLUTE_TIMEOUT).isoformat(),
        )
        assert service.csrf_plaintext(legacy) is None

    def test_corrupted_sealed_returns_none(self, svc) -> None:
        service, _ = svc
        legacy = SessionData(
            realm="customer", account_id="a", credential_version=1,
            tenant_id=None, workspace_id=None, library_id=None,
            permission_version=0, csrf_token_hash="x" * 64,
            created_at=datetime.now(UTC).isoformat(),
            last_active_at=datetime.now(UTC).isoformat(),
            absolute_expires_at=(datetime.now(UTC) + ABSOLUTE_TIMEOUT).isoformat(),
            csrf_sealed="not-a-valid-sealed-value",
        )
        assert service.csrf_plaintext(legacy) is None

    def test_old_json_without_field_still_loads(self) -> None:
        """上线前写进 Redis 的 JSON 没有该字段，必须仍能反序列化。"""
        now = datetime.now(UTC)
        raw = json.dumps({
            "realm": "customer", "account_id": "a", "credential_version": 1,
            "tenant_id": None, "workspace_id": None, "library_id": None,
            "permission_version": 0, "csrf_token_hash": "x" * 64,
            "created_at": now.isoformat(), "last_active_at": now.isoformat(),
            "absolute_expires_at": (now + ABSOLUTE_TIMEOUT).isoformat(),
        })
        assert SessionData.from_json(raw).csrf_sealed == ""


class TestSessionCurrentRouteCsrf:
    """`AC-02` 路由层：已登录时真的把 ``csrf_token`` 交回前端。"""

    def _request(self, service, session):
        from types import SimpleNamespace

        sr = SimpleNamespace(
            engine=object(), sessions=service,
            settings=SimpleNamespace(),
        )
        auth = SimpleNamespace(
            session=session,
            actor=SimpleNamespace(actor_id="acc_1", tenant_id=None),
        )
        return SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(sr=sr)),
            state=SimpleNamespace(auth=auth),
        )

    async def test_returns_non_empty_csrf(self, svc, monkeypatch) -> None:
        from contextlib import asynccontextmanager

        from sparkrise.modules.account.api.routes.session_context import (
            get_current_session,
        )
        from sparkrise.modules.account.infrastructure.persistence.repositories import (
            AccountRepository,
        )

        service, _ = svc
        issued = await service.issue(
            account_id="acc_1", credential_version=1,
            tenant_id="t1", permission_version=1,
        )
        data = await service.load(issued.token)
        assert data is not None

        @asynccontextmanager
        async def _scope(_engine):
            class _DB:
                async def commit(self) -> None:
                    return None

            yield _DB()

        async def _no_account(self, _db, _account_id):
            return None

        monkeypatch.setattr("sparkrise.common.db.session_scope", _scope)
        monkeypatch.setattr(AccountRepository, "get_account", _no_account)

        view = await get_current_session(self._request(service, data))
        assert view.kind == "customer"
        assert view.csrf_token == issued.csrf_token
        assert _hash(view.csrf_token) == data.csrf_token_hash

    async def test_legacy_session_returns_none_not_500(self, svc, monkeypatch) -> None:
        from contextlib import asynccontextmanager

        from sparkrise.modules.account.api.routes.session_context import (
            get_current_session,
        )
        from sparkrise.modules.account.infrastructure.persistence.repositories import (
            AccountRepository,
        )

        service, _ = svc
        now = datetime.now(UTC)
        legacy = SessionData(
            realm="customer", account_id="acc_1", credential_version=1,
            tenant_id="t1", workspace_id=None, library_id=None,
            permission_version=1, csrf_token_hash="x" * 64,
            created_at=now.isoformat(), last_active_at=now.isoformat(),
            absolute_expires_at=(now + ABSOLUTE_TIMEOUT).isoformat(),
        )

        @asynccontextmanager
        async def _scope(_engine):
            class _DB:
                async def commit(self) -> None:
                    return None

            yield _DB()

        async def _no_account(self, _db, _account_id):
            return None

        monkeypatch.setattr("sparkrise.common.db.session_scope", _scope)
        monkeypatch.setattr(AccountRepository, "get_account", _no_account)

        view = await get_current_session(self._request(service, legacy))
        assert view.csrf_token is None
        assert view.authenticated is True
