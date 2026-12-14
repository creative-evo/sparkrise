"""审计与 CSRF 测试。

真实验证（审计落库、CSRF 三态）已在 WL-127 完成，本文件固化断言。
"""

from __future__ import annotations

import hashlib

import pytest

from sparkrise.app.middleware.csrf import (
    CSRF_EXEMPT,
    CSRF_HEADER,
    UNSAFE_METHODS,
)
from sparkrise.modules.account.infrastructure.persistence.audit_repository import (
    SAFE_METADATA_KEYS,
    ActorType,
    AuditAction,
    AuditReason,
    Decision,
    _filter_safe_metadata,
    hash_identifier,
)


class TestSafeMetadataFilter:
    """``safe_metadata`` 白名单——审计不能成为泄露通道。"""

    def test_allows_whitelisted(self) -> None:
        out = _filter_safe_metadata(
            {"client_ip": "1.2.3.4", "role_code": "admin", "http_status": 200}
        )
        assert out == {"client_ip": "1.2.3.4", "role_code": "admin", "http_status": 200}

    def test_drops_password(self) -> None:
        """**关键**：口令绝不能进审计。"""
        out = _filter_safe_metadata({"password": "secret", "client_ip": "1.2.3.4"})
        assert "password" not in out
        assert out == {"client_ip": "1.2.3.4"}

    def test_drops_token(self) -> None:
        out = _filter_safe_metadata(
            {"csrf_token": "abc", "session_token": "xyz", "client_ip": "1.1.1.1"}
        )
        assert set(out) == {"client_ip"}

    def test_drops_nested_objects(self) -> None:
        """嵌套对象可能藏业务正文，一律丢弃。"""
        out = _filter_safe_metadata({"client_ip": "1.2.3.4"})
        assert all(not isinstance(v, (dict, list)) for v in out.values())

        # 即使键在白名单内，嵌套值也丢
        out2 = _filter_safe_metadata({"endpoint": {"nested": "x"}})
        assert "endpoint" not in out2

    def test_drops_unknown_keys(self) -> None:
        out = _filter_safe_metadata({"whatever": "x", "client_ip": "1.2.3.4"})
        assert out == {"client_ip": "1.2.3.4"}

    def test_empty_in_empty_out(self) -> None:
        assert _filter_safe_metadata({}) == {}

    def test_whitelist_has_no_secret_keys(self) -> None:
        """白名单本身不能含敏感键名。"""
        for bad in ("password", "token", "secret", "csrf_token", "authorization"):
            assert bad not in SAFE_METADATA_KEYS


class TestAuditEnums:
    def test_action_prefix(self) -> None:
        """所有 action 以 ``account.`` 开头，便于按域过滤。"""
        for a in AuditAction:
            assert a.value.startswith("account."), a.value

    def test_decision_values(self) -> None:
        assert Decision.ALLOW.value == "allow"
        assert Decision.DENY.value == "deny"

    def test_actor_types(self) -> None:
        assert ActorType.CUSTOMER.value == "customer"
        assert ActorType.ANONYMOUS.value == "anonymous"

    def test_reason_codes_uppercase(self) -> None:
        for r in AuditReason:
            assert r.value == r.value.upper()


class TestHashIdentifier:
    def test_deterministic(self) -> None:
        assert hash_identifier("user@x.com") == hash_identifier("user@x.com")

    def test_case_insensitive(self) -> None:
        assert hash_identifier("User@X.com") == hash_identifier("user@x.com")

    def test_not_reversible_length(self) -> None:
        h = hash_identifier("user@x.com")
        assert len(h) == 32
        assert "user" not in h

    def test_different_inputs_differ(self) -> None:
        assert hash_identifier("a@x.com") != hash_identifier("b@x.com")


class TestCsrfConfig:
    def test_unsafe_methods(self) -> None:
        assert UNSAFE_METHODS == frozenset({"POST", "PUT", "PATCH", "DELETE"})
        assert "GET" not in UNSAFE_METHODS
        assert "HEAD" not in UNSAFE_METHODS

    def test_login_exempt(self) -> None:
        """登录必须在豁免列表（此时还没有会话，无法有 csrf token）。"""
        assert any("login" in p for p in CSRF_EXEMPT)

    def test_callbacks_exempt(self) -> None:
        """回调走签名校验，不需要 CSRF。"""
        assert any("callbacks" in p for p in CSRF_EXEMPT)

    def test_health_exempt(self) -> None:
        assert "/healthz" in CSRF_EXEMPT
        assert "/readyz" in CSRF_EXEMPT

    def test_header_name(self) -> None:
        assert CSRF_HEADER == "x-csrf-token"


class TestCsrfTokenComparison:
    def test_compare_uses_hash(self) -> None:
        """CSRF 比对必须 hash 后 ``compare_digest``，不能明文比。"""
        import inspect

        from sparkrise.app.middleware.csrf import CsrfMiddleware

        src = inspect.getsource(CsrfMiddleware.__call__)
        assert "sha256" in src
        assert "compare_digest" in src

    def test_hash_matches_session_storage(self) -> None:
        """中间件算的 hash 必须与会话存储的一致（否则永远对不上）。"""
        token = "a" * 64
        # 会话侧：_hash_token(token)
        from sparkrise.modules.account.application.session_service import _hash_token

        # 中间件侧：hashlib.sha256(provided.encode()).hexdigest()
        middleware_side = hashlib.sha256(token.encode()).hexdigest()
        assert middleware_side == _hash_token(token)


class TestMiddlewareOrder:
    """中间件顺序错了会导致所有写请求被误拒。"""

    def test_trace_outside_auth_outside_csrf(self) -> None:
        from sparkrise.app.main import app

        names = [m.cls.__name__ for m in app.user_middleware]
        # Starlette: 后 add 的在外层。列表顺序即外→内。
        assert names.index("TraceMiddleware") < names.index("AuthGuardMiddleware"), (
            "Trace 必须在 Auth 外层，否则 Auth 拒绝时无 trace_id"
        )
        assert names.index("AuthGuardMiddleware") < names.index("CsrfMiddleware"), (
            "Auth 必须在 CSRF 外层，否则 CSRF 读不到 session 会误拒所有写请求"
        )


class TestAuditCommandId:
    """`UE-audit-02`：审计必须能关联到产生它的幂等命令。

    审计表是 **append-only、无更新通道**（写错了补不回来）。原来
    `account_security_audit.command_id` 恒为 NULL，于是「重复提交 / 重放 /
    超时后重试」的排查只能靠 `trace_id` 猜。

    **`trace_id` 替代不了它**：`trace_id` 跨重试复用，而 `command_id` 才是幂等
    命令的唯一标识。没有它，「一次操作产生三条审计」到底是**三次点击**还是
    **一次重试**，在审计里判定不了。
    """

    class _CapturingSession:
        def __init__(self) -> None:
            self.params: dict | None = None

        async def execute(self, stmt, params=None):  # noqa: ANN001
            self.params = dict(params or {})

            class _R:
                rowcount = 1

            return _R()

    async def _record(self, **over):
        from sparkrise.modules.account.infrastructure.persistence.audit_repository import (
            ActorType,
            AuditAction,
            AuditReason,
            AuditRepository,
            Decision,
        )

        session = self._CapturingSession()
        kwargs = {
            "action": AuditAction.LOGOUT,
            "decision": Decision.ALLOW,
            "reason_code": AuditReason.OK,
            "trace_id": "trace-abc",
        }
        kwargs.update(over)
        await AuditRepository().record(session, **kwargs)
        return session.params

    @pytest.mark.asyncio
    async def test_command_id_is_written_when_provided(self) -> None:
        params = await self._record(command_id="cmd-xyz-123")
        assert params is not None
        assert params["cmd"] == "cmd-xyz-123", (
            "command_id 必须真的落库——写死 NULL 的话这条审计永远关联不到命令"
        )

    @pytest.mark.asyncio
    async def test_command_id_is_optional(self) -> None:
        """不是所有审计都来自幂等写操作（登录失败/权限拒绝也要记）。"""
        params = await self._record()
        assert params is not None
        assert params["cmd"] is None

    def test_insert_no_longer_hardcodes_null(self) -> None:
        """防止有人把 `:cmd` 改回字面量 `NULL`。"""
        import inspect

        from sparkrise.modules.account.infrastructure.persistence.audit_repository import (
            AuditRepository,
        )

        src = inspect.getsource(AuditRepository.record)
        assert ":trace, :cmd," in src, "INSERT 的 command_id 必须是参数，不能写死 NULL"
        assert ":trace, NULL," not in src, "发现 command_id 被硬编码成 NULL"

    def test_logout_passes_command_id(self) -> None:
        """登出是幂等写操作，审计必须带 command_id。"""
        import inspect

        from sparkrise.modules.account.api.routes import auth as routes_auth

        src = inspect.getsource(routes_auth.logout)
        assert "command_id=" in src, "logout 的审计没传 command_id"
        assert "X-Idempotency-Key" in src, (
            "logout 无 body，幂等键只能从请求头取"
        )

    @pytest.mark.parametrize(
        ("module_name", "func_name", "why"),
        [
            ("credentials", "change_password", "改密"),
            ("invitations", "_audit", "领取邀请"),
            ("billing", "request_refund", "退款申请"),
        ],
    )
    def test_idempotent_writes_pass_command_id(
        self, module_name: str, func_name: str, why: str
    ) -> None:
        """凡是来自幂等写操作的审计都必须传 `command_id`。

        这条用参数化逐个点名，而不是只查 `logout`——`logout` 传了不等于别人传了。
        `record()` 有了参数**不代表调用方会传**，正是 `UE-audit-02` 那种
        「机制已通、调用点没补」的形态。
        """
        import inspect

        import importlib

        mod = importlib.import_module(
            f"sparkrise.modules.account.api.routes.{module_name}"
        )
        src = inspect.getsource(getattr(mod, func_name))
        assert "command_id=" in src, f"{why}（{module_name}.{func_name}）的审计没传 command_id"
        assert "X-Idempotency-Key" in src, f"{why}（{module_name}.{func_name}）没从请求头取幂等键"

    def test_refund_requested_action_is_registered_for_visibility(self) -> None:
        """退款申请写进审计表还不够，必须对 A/R 可见。

        `admin_catalog._AUDIT_ACTIONS_ALL` 是审计可见性的白名单——注册了动作却
        不在白名单里，等于「写了但查不出来」。
        """
        from sparkrise.modules.account.api.admin_catalog import _AUDIT_ACTIONS_ALL
        from sparkrise.modules.account.infrastructure.persistence.audit_repository import (
            AuditAction,
        )

        assert AuditAction.REFUND_REQUESTED.value in _AUDIT_ACTIONS_ALL, (
            "account.refund.requested 未进审计可见性白名单"
        )

    def test_refund_request_writes_audit(self) -> None:
        """退款申请必须落一条审计——资金动作不能只在订单状态里留痕。"""
        import inspect

        from sparkrise.modules.account.api.routes import billing

        src = inspect.getsource(billing.request_refund)
        assert "AuditRepository()" in src and "record_safely(" in src, (
            "AC-21 退款申请没有写审计"
        )
        assert "AuditAction.REFUND_REQUESTED" in src
        # 审计必须与状态变更同事务：先 mark 后 commit 之前写，不能各提交各的
        assert src.index("mark_refund_requested") < src.index("record_safely")
