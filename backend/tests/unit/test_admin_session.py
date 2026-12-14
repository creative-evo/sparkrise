"""后台会话测试（`__Host-sr_admin`）。

重点验证与客户会话的**差异**——若两者混用就是严重越权。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from sparkrise.modules.account.application.admin_session_service import (
    ADMIN_ABSOLUTE_TIMEOUT,
    ADMIN_COOKIE,
    ADMIN_IDLE_TIMEOUT,
    ADMIN_KEY_PREFIX,
    PLATFORM_ROLES,
    STEP_UP_WINDOW,
    AdminSessionData,
    AdminSessionService,
    admin_cookie_attrs,
)
from sparkrise.modules.account.application.session_service import (
    ABSOLUTE_TIMEOUT,
    CUSTOMER_COOKIE,
    IDLE_TIMEOUT,
)


class FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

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
        return n


@pytest.fixture()
def svc() -> tuple[AdminSessionService, FakeRedis]:
    fake = FakeRedis()
    return AdminSessionService(fake), fake


def _issue_kwargs(**kw):
    base = dict(
        operator_id="op_1",
        role_codes=("platform_admin",),
        permission_version=1,
        oidc_issuer="https://idp.example.com",
        oidc_subject="sub_123",
        acr="urn:mace:incommon:iap:silver",
        amr=("mfa", "otp"),
    )
    base.update(kw)
    return base


class TestSeparationFromCustomer:
    """**最关键**：后台与客户会话不能混用（`27` §5）。"""

    def test_different_cookie_names(self) -> None:
        assert ADMIN_COOKIE != CUSTOMER_COOKIE
        assert ADMIN_COOKIE == "__Host-sr_admin"
        assert CUSTOMER_COOKIE == "__Host-sr_customer"

    def test_different_key_prefix(self) -> None:
        assert ADMIN_KEY_PREFIX == "sr:admin_session:v1:"
        assert not ADMIN_KEY_PREFIX.startswith("sr:session:")

    def test_shorter_timeouts(self) -> None:
        """后台更短：15 分钟 / 4 小时（客户 30 分钟 / 8 小时）。"""
        assert ADMIN_IDLE_TIMEOUT < IDLE_TIMEOUT
        assert ADMIN_ABSOLUTE_TIMEOUT < ABSOLUTE_TIMEOUT
        assert ADMIN_IDLE_TIMEOUT == timedelta(minutes=15)
        assert ADMIN_ABSOLUTE_TIMEOUT == timedelta(hours=4)

    def test_stricter_samesite(self) -> None:
        """后台用 Strict，客户用 Lax。"""
        a = admin_cookie_attrs(datetime.now(UTC) + timedelta(hours=4), value="x" * 64)
        assert a["samesite"] == "strict"


class TestMfaRequirement:
    """`27` §5：不能把 OIDC 成功当作 MFA 已生效。"""

    async def test_issue_requires_mfa_amr(self, svc) -> None:
        service, _ = svc
        with pytest.raises(Exception, match="MFA"):
            await service.issue(**_issue_kwargs(amr=("pwd",)))

    async def test_issue_with_mfa_succeeds(self, svc) -> None:
        service, _ = svc
        issued = await service.issue(**_issue_kwargs(amr=("mfa", "pwd")))
        assert len(issued.token) == 64
        assert len(issued.csrf_token) == 64

    async def test_session_without_mfa_amr_is_destroyed(self, svc) -> None:
        """伪造/降级会话（amr 无 MFA）在加载时被销毁。"""
        service, fake = svc
        issued = await service.issue(**_issue_kwargs())
        # 篡改存储的 amr
        key = f"{ADMIN_KEY_PREFIX}{__import__('hashlib').sha256(issued.token.encode()).hexdigest()}"
        d = json.loads(fake.store[key])
        d["amr"] = ["pwd"]
        fake.store[key] = json.dumps(d)
        assert await service.load(issued.token) is None
        assert key not in fake.store, "无 MFA 的会话应被删除"


class TestRoleCodes:
    async def test_only_platform_roles(self, svc) -> None:
        service, _ = svc
        with pytest.raises(Exception, match="未知平台岗位"):
            await service.issue(**_issue_kwargs(role_codes=("superuser",)))

    async def test_all_four_roles_valid(self, svc) -> None:
        service, _ = svc
        assert PLATFORM_ROLES == {
            "platform_admin", "platform_ops",
            "platform_finance", "platform_auditor",
        }
        for r in PLATFORM_ROLES:
            issued = await service.issue(**_issue_kwargs(role_codes=(r,)))
            assert issued.data.role_codes == (r,)


class TestStepUp:
    def _data(self, minutes_ago: int) -> AdminSessionData:
        now = datetime.now(UTC)
        return AdminSessionData(
            realm="platform_admin",
            operator_id="op",
            role_codes=("platform_admin",),
            permission_version=1,
            identity_digest="x" * 32,
            auth_time=(now - timedelta(minutes=minutes_ago)).isoformat(),
            acr="silver",
            amr=("mfa",),
            csrf_token_hash="y" * 64,
            created_at=now.isoformat(),
            last_active_at=now.isoformat(),
            absolute_expires_at=(now + timedelta(hours=4)).isoformat(),
        )

    def test_recent_auth_no_step_up(self) -> None:
        assert self._data(2).needs_step_up() is False

    def test_old_auth_needs_step_up(self) -> None:
        """`27` §5：高危动作需 5 分钟内 MFA。"""
        assert self._data(10).needs_step_up() is True

    def test_window_is_5_minutes(self) -> None:
        assert STEP_UP_WINDOW == timedelta(minutes=5)

    async def test_elevate_refreshes_auth_time(self, svc) -> None:
        service, _ = svc
        issued = await service.issue(**_issue_kwargs())
        # 手工把 auth_time 调旧
        fake = svc[1]
        key = f"{ADMIN_KEY_PREFIX}{__import__('hashlib').sha256(issued.token.encode()).hexdigest()}"
        d = json.loads(fake.store[key])
        d["auth_time"] = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()
        fake.store[key] = json.dumps(d)

        data = await service.load(issued.token)
        assert data is not None and data.needs_step_up()

        ok = await service.elevate(issued.token, acr="silver", amr=("otp",))
        assert ok is True
        data2 = await service.load(issued.token)
        assert data2 is not None and data2.needs_step_up() is False

    async def test_elevate_without_mfa_rejected(self, svc) -> None:
        service, _ = svc
        issued = await service.issue(**_issue_kwargs())
        ok = await service.elevate(issued.token, acr="silver", amr=("pwd",))
        assert ok is False


class TestExpiry:
    async def test_idle_expired(self, svc) -> None:
        service, fake = svc
        issued = await service.issue(**_issue_kwargs())
        key = f"{ADMIN_KEY_PREFIX}{__import__('hashlib').sha256(issued.token.encode()).hexdigest()}"
        d = json.loads(fake.store[key])
        d["last_active_at"] = (
            datetime.now(UTC) - ADMIN_IDLE_TIMEOUT - timedelta(seconds=1)
        ).isoformat()
        fake.store[key] = json.dumps(d)
        assert await service.load(issued.token) is None

    async def test_absolute_expired(self, svc) -> None:
        service, fake = svc
        issued = await service.issue(**_issue_kwargs())
        key = f"{ADMIN_KEY_PREFIX}{__import__('hashlib').sha256(issued.token.encode()).hexdigest()}"
        d = json.loads(fake.store[key])
        d["absolute_expires_at"] = (
            datetime.now(UTC) - timedelta(seconds=1)
        ).isoformat()
        fake.store[key] = json.dumps(d)
        assert await service.load(issued.token) is None

    async def test_token_not_stored_plain(self, svc) -> None:
        """token 只存 hash（与客户会话一致）。"""
        service, fake = svc
        issued = await service.issue(**_issue_kwargs())
        for k in fake.store:
            assert issued.token not in k

    async def test_no_id_token_stored(self, svc) -> None:
        """`27` §5：不存 id_token / refresh_token。"""
        service, fake = svc
        issued = await service.issue(**_issue_kwargs())
        payload = next(iter(fake.store.values()))
        for bad in ("id_token", "refresh_token", "access_token"):
            assert bad not in payload


class TestRevoke:
    async def test_revoke(self, svc) -> None:
        service, _ = svc
        issued = await service.issue(**_issue_kwargs())
        await service.revoke(issued.token)
        assert await service.load(issued.token) is None
