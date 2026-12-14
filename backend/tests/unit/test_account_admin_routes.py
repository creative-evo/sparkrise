"""console realm（``/admin-api/v1``）契约测试：MG-01 ~ MG-20。

这里断言的六件事**错了不会抛异常**，只会静静越权或静静撒谎：

| # | 断言 | 错了会怎样 |
| --- | --- | --- |
| 1 | 22 条路由的路径/方法与 `03` §9.1 一致 | 前端调不到，或调到了错域 |
| 2 | 每条路由都有 ``response_model`` 且 ``extra=forbid`` | 仓储 dict 直接外泄内部字段 |
| 3 | 响应模型不含 token/口令/客户正文 | 一次序列化就把 IdP token 发出去 |
| 4 | MG-11 不能自审、hash 必须一致、MFA 必须新鲜 | 一个人单点完成停用/赠点/退款 |
| 5 | MG-10 状态原样透出（``approved`` ≠ ``executed``） | 操作员以为已完成，不再盯 |
| 6 | MG-17 未知影响必须阻断（不能填 0） | 一次「以为没影响」的价格上线 |

真库端到端不在本文件（无 IdP/无 owner 执行适配器，见模块文档）。
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import inspect
import json
import re
import textwrap
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import BaseModel

from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    ForbiddenError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.modules.account.api import admin_catalog as catalog
from sparkrise.modules.account.api import (
    admin_configurations,
    admin_deps,
    admin_operations,
    admin_routes,
)
from sparkrise.modules.account.api.admin_deps import (
    NON_TERMINAL_STATUSES,
    AdminPrincipal,
    canonical_hash,
    check_approval_hash,
    check_mfa_fresh,
    check_not_self_approval,
    idempotency_key,
    normalize_status,
    operation_actions,
)

ALL_ROUTERS = (
    admin_routes.router,
    admin_operations.router,
    admin_configurations.router,
)

#: 契约冻结的 22 条路由（20 个接口 ID；MG-03 两个方法、MG-09 两个方法）
EXPECTED_ROUTES: set[tuple[tuple[str, ...], str]] = {
    (("GET",), "/admin-api/v1/auth/oidc/start"),                        # MG-01
    (("GET",), "/admin-api/v1/auth/oidc/callback"),                     # MG-02
    (("GET",), "/admin-api/v1/sessions/current"),                       # MG-03
    (("DELETE",), "/admin-api/v1/sessions/current"),                    # MG-03
    (("GET",), "/admin-api/v1/operators"),                              # MG-04
    (("GET",), "/admin-api/v1/tenants"),                                # MG-05
    (("GET",), "/admin-api/v1/policy-versions"),                        # MG-06
    (("GET",), "/admin-api/v1/audit-events"),                           # MG-07
    (("GET",), "/admin-api/v1/points-ledger"),                          # MG-08
    (("GET",), "/admin-api/v1/operations"),                             # MG-09
    (("POST",), "/admin-api/v1/operations"),                            # MG-09
    (("GET",), "/admin-api/v1/operations/{operation_id}"),              # MG-10
    (("POST",), "/admin-api/v1/operations/{operation_id}/approvals"),   # MG-11
    (
        ("POST",),
        "/admin-api/v1/operations/{operation_id}/execution-requests",
    ),                                                                  # MG-12
    (("GET",), "/admin-api/v1/runtime-summary"),                        # MG-13
    (("GET",), "/admin-api/v1/configuration-catalog"),                  # MG-14
    (("GET",), "/admin-api/v1/configurations/{config_key}"),            # MG-15
    (("POST",), "/admin-api/v1/configuration-drafts"),                  # MG-16
    (("POST",), "/admin-api/v1/configuration-previews"),                # MG-17
    (("GET",), "/admin-api/v1/configuration-changes"),                  # MG-18
    (("GET",), "/admin-api/v1/recharge-orders"),                        # MG-19
    (("GET",), "/admin-api/v1/cash-ledger"),                            # MG-20
    (
        ("GET",),
        "/admin-api/v1/points-accounts/{points_account_id}",
    ),                                                                  # MG-21
}


def _src(fn) -> str:
    return textwrap.dedent(inspect.getsource(fn))


def _principal(
    *,
    operator_id: str = "opr_a",
    roles: tuple[str, ...] = ("platform_admin",),
    auth_minutes_ago: int = 0,
    mfa: bool = True,
) -> AdminPrincipal:
    now = datetime.now(UTC)
    return AdminPrincipal(
        operator_id=operator_id,
        display_name="测试运营",
        role_codes=roles,
        permission_version=1,
        status="active",
        auth_time=now - timedelta(minutes=auth_minutes_ago),
        idle_expires_at=now + timedelta(minutes=15),
        absolute_expires_at=now + timedelta(hours=4),
        csrf_token_hash="0" * 64,
        acr="urn:mfa",
        amr=("mfa", "otp") if mfa else ("pwd",),
        mfa_verified=mfa,
    )


def _operation(
    *,
    status: str = "pending_approval",
    requester: str = "opr_a",
    approver: str | None = None,
    action_key: str = "tenant.suspend",
    expires_in: int = 900,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = datetime.now(UTC)
    return {
        "operation_id": "aop_1",
        "action_key": action_key,
        "target_tenant_id": "ten_1",
        "target_service": "account",
        "target_resource_type": "tenant",
        "target_resource_id": "ten_1",
        "requester_operator_id": requester,
        "approver_operator_id": approver,
        "status": status,
        "approval_required": True,
        "request_body": body
        or {
            "action_key": action_key,
            "target": {"resource_type": "tenant", "resource_id": "ten_1"},
            "parameters": {"expected_revision": "3", "reason_code": "OPS_REQUEST"},
        },
        "result_summary": None,
        "error_code": None,
        "expires_at": now + timedelta(seconds=expires_in),
        "approved_at": now if status == "approved" else None,
        "executed_at": None,
        "revision": 1,
        "created_at": now,
    }


# ---------------------------------------------------------------------------
# 1. 路径/方法/前缀
# ---------------------------------------------------------------------------


class TestRoutesMatchContract:
    def test_exact_route_set(self) -> None:
        got = {
            (tuple(sorted(r.methods)), r.path)
            for router in ALL_ROUTERS
            for r in router.routes
        }
        assert got == EXPECTED_ROUTES

    def test_all_paths_are_console_realm(self) -> None:
        """`03` §9.1：console 路径是 ``/admin-api/v1``，**不追加 /api/v1/{owner}**。"""
        for router in ALL_ROUTERS:
            for r in router.routes:
                assert r.path.startswith("/admin-api/v1/"), r.path
                assert "/api/v1/account/" not in r.path, r.path
                assert "{owner}" not in r.path, r.path

    def test_router_prefixes(self) -> None:
        for router in ALL_ROUTERS:
            assert router.prefix == "/admin-api/v1"

    def test_mg19_mg20_path_not_double_prefixed(self) -> None:
        """MG-19/20 的契约原文已带 ``/admin-api/v1``，不能重复拼。"""
        paths = {r.path for r in admin_routes.router.routes}
        assert "/admin-api/v1/recharge-orders" in paths
        assert "/admin-api/v1/cash-ledger" in paths
        assert "/admin-api/v1/admin-api/v1/recharge-orders" not in paths


# ---------------------------------------------------------------------------
# 2/3. 响应模型
# ---------------------------------------------------------------------------


def _iter_models(model: Any) -> list[type[BaseModel]]:
    """递归收集 Pydantic 模型（含 Page[T] 的元素类型）。"""
    out: list[type[BaseModel]] = []
    seen: set[type] = set()

    def walk(m: Any) -> None:
        origin = getattr(m, "__origin__", None)
        if origin is not None:
            for arg in getattr(m, "__args__", ()):
                walk(arg)
            return
        if isinstance(m, type) and issubclass(m, BaseModel):
            if m in seen:
                return
            seen.add(m)
            out.append(m)
            for field in m.model_fields.values():
                walk(field.annotation)

    walk(model)
    return out


class TestResponseModels:
    def test_every_route_has_response_model(self) -> None:
        for router in ALL_ROUTERS:
            for r in router.routes:
                assert getattr(r, "response_model", None) is not None, r.path

    def test_every_model_forbids_extra(self) -> None:
        models: list[type[BaseModel]] = []
        for router in ALL_ROUTERS:
            for r in router.routes:
                models.extend(_iter_models(getattr(r, "response_model", None)))
        assert models
        for m in models:
            assert m.model_config.get("extra") == "forbid", m.__name__

    def test_request_models_forbid_extra(self) -> None:
        for model in (
            admin_operations.OperationCreateRequest,
            admin_operations.OperationCreateTarget,
            admin_operations.ApprovalRequest,
            admin_configurations.ConfigurationDraftRequest,
            admin_configurations.ConfigurationPreviewRequest,
        ):
            assert model.model_config.get("extra") == "forbid", model.__name__

    def test_no_secret_or_body_fields_leak(self) -> None:
        """响应模型不得含 token/口令/客户正文/原参数包。"""
        forbidden = {
            "idp_token",
            "access_token",
            "refresh_token",
            "id_token",
            "token",
            "password",
            "password_hash",
            "secret",
            "request_body",
            "authentication_context",
            "issuer",
            "subject",
            "client_secret",
            "customer_content",
            "raw_text",
            "payload",
        }
        for router in ALL_ROUTERS:
            for r in router.routes:
                for m in _iter_models(getattr(r, "response_model", None)):
                    bad = forbidden & set(m.model_fields)
                    assert not bad, f"{m.__name__} 泄露字段 {bad}"

    def test_operation_view_exposes_no_raw_body(self) -> None:
        fields = set(admin_operations.OperationView.model_fields)
        assert "request_body" not in fields
        assert "request_preview" in fields  # 受控预览是允许的
        assert "actions" in fields


# ---------------------------------------------------------------------------
# 4. MG-11 审批：自审 / hash / MFA
# ---------------------------------------------------------------------------


class TestApprovalGuards:
    def test_self_approval_rejected(self) -> None:
        """自己发起的操作不能自己批准（职责分离）。"""
        op = _operation(requester="opr_a")
        with pytest.raises(ConflictError) as ei:
            check_not_self_approval(op, _principal(operator_id="opr_a"))
        assert ei.value.data.reason is ReasonCode.AUTH_SELF_APPROVAL_DENIED

    def test_different_operator_allowed(self) -> None:
        op = _operation(requester="opr_a")
        check_not_self_approval(op, _principal(operator_id="opr_b"))

    def test_hash_mismatch_rejected(self) -> None:
        """防「批准 A、执行 B」：hash 必须与库里 body 一致。

        reason 必须是 ``OPERATION_CHANGED``（`03` §9.3），
        不能复用 ``REVISION_CONFLICT``——后者是「行被并发改」，
        前端据此提示的动作不同（重新填写 vs 刷新重试）。
        """
        op = _operation()
        with pytest.raises(ConflictError) as ei:
            check_approval_hash(op, "deadbeef" * 8)
        assert ei.value.data.reason is ReasonCode.OPERATION_CHANGED

    def test_hash_match_allowed(self) -> None:
        op = _operation()
        check_approval_hash(op, canonical_hash(dict(op["request_body"])))

    def test_stale_mfa_rejected(self) -> None:
        with pytest.raises(ForbiddenError) as ei:
            check_mfa_fresh(
                _principal(auth_minutes_ago=10), action="tenant.suspend"
            )
        assert ei.value.data.reason is ReasonCode.AUTH_MFA_REQUIRED

    def test_non_mfa_session_rejected(self) -> None:
        with pytest.raises(ForbiddenError) as ei:
            check_mfa_fresh(_principal(mfa=False), action="tenant.suspend")
        assert ei.value.data.reason is ReasonCode.AUTH_MFA_REQUIRED

    def test_fresh_mfa_allowed(self) -> None:
        check_mfa_fresh(_principal(auth_minutes_ago=1), action="tenant.suspend")

    def test_approver_stale_mfa_uses_dedicated_reason(self) -> None:
        """审批人超窗 → ``APPROVER_REAUTH_REQUIRED``（`31` §18.2）。"""
        with pytest.raises(ForbiddenError) as ei:
            check_mfa_fresh(
                _principal(auth_minutes_ago=10),
                action="tenant.suspend",
                reason=ReasonCode.APPROVER_REAUTH_REQUIRED,
            )
        assert ei.value.data.reason is ReasonCode.APPROVER_REAUTH_REQUIRED

    def test_applicant_stale_mfa_keeps_generic_reason(self) -> None:
        """申请人/执行人超窗仍是通用 ``AUTH_MFA_REQUIRED``，不冒充审批人。"""
        with pytest.raises(ForbiddenError) as ei:
            check_mfa_fresh(_principal(auth_minutes_ago=10), action="points.grant")
        assert ei.value.data.reason is ReasonCode.AUTH_MFA_REQUIRED

    def test_contract_reasons_registered(self) -> None:
        """两个契约原文 reason 必须在枚举里且互不重叠（方案 A）。"""
        assert ReasonCode.OPERATION_CHANGED.value == "OPERATION_CHANGED"
        assert (
            ReasonCode.APPROVER_REAUTH_REQUIRED.value
            == "APPROVER_REAUTH_REQUIRED"
        )
        assert ReasonCode.OPERATION_CHANGED is not ReasonCode.REVISION_CONFLICT
        assert (
            ReasonCode.APPROVER_REAUTH_REQUIRED
            is not ReasonCode.AUTH_MFA_REQUIRED
        )

    def test_approval_route_uses_approver_reason(self) -> None:
        """审批入口把审批人超窗标成 ``APPROVER_REAUTH_REQUIRED``。"""
        src = _src(admin_operations.decide_approval)
        assert "APPROVER_REAUTH_REQUIRED" in src

    def test_route_calls_three_checks(self) -> None:
        """路由层真的调用了三件事（不是只在仓储里做）。"""
        src = _src(admin_operations.decide_approval)
        for name in (
            "check_not_self_approval",
            "check_approval_hash",
            "check_mfa_fresh",
        ):
            assert name in src, name

    def test_approve_uses_repository_cas(self) -> None:
        """审批走仓储 CAS（expected_revision），不直接 UPDATE。"""
        src = _src(admin_operations.decide_approval)
        assert ".approve(" in src
        assert ".reject(" in src
        tree = ast.parse(src)
        joined = "\n".join(ast.unparse(n) for n in tree.body)
        assert "UPDATE account_admin_operation" not in joined


# ---------------------------------------------------------------------------
# 5. MG-10 状态原样
# ---------------------------------------------------------------------------


class TestStatusPassthrough:
    def test_approved_is_not_executed(self) -> None:
        assert normalize_status("approved") == "approved"
        assert normalize_status("approved") != "executed"

    def test_unknown_passthrough(self) -> None:
        assert normalize_status("unknown") == "unknown"

    def test_unknown_is_non_terminal(self) -> None:
        assert "unknown" in NON_TERMINAL_STATUSES
        assert "approved" in NON_TERMINAL_STATUSES

    def test_unknown_status_not_collapsed(self) -> None:
        op = _operation(status="unknown")
        view = admin_operations._view(
            op, _principal(operator_id="opr_b"), with_preview=False
        )
        assert view.status == "unknown"
        assert view.executed_at is None

    def test_approved_view_has_no_executed_at(self) -> None:
        op = _operation(status="approved", approver="opr_b")
        view = admin_operations._view(
            op, _principal(operator_id="opr_b"), with_preview=False
        )
        assert view.status == "approved"
        assert view.executed_at is None
        assert "AWAITING_EXECUTION" in view.safe_reasons

    def test_garbage_status_becomes_unknown(self) -> None:
        """库里出现未注册状态时按 unknown 处理，**不猜成 completed**。"""
        assert normalize_status("weird_state") == "unknown"

    def test_can_execute_requires_approved_and_requester(self) -> None:
        spec = catalog.action_spec("tenant.suspend")
        approved = _operation(status="approved", approver="opr_b")
        me = _principal(operator_id="opr_a")
        assert operation_actions(approved, me, spec)["can_execute"] is True
        other = _principal(operator_id="opr_c")
        assert operation_actions(approved, other, spec)["can_execute"] is False


# ---------------------------------------------------------------------------
# 6. MG-08/19/20 只读
# ---------------------------------------------------------------------------


class TestLedgerIsReadOnly:
    def test_ledger_routes_are_get_only(self) -> None:
        for path in (
            "/admin-api/v1/points-ledger",
            "/admin-api/v1/cash-ledger",
            "/admin-api/v1/recharge-orders",
        ):
            found = [
                r for router in ALL_ROUTERS for r in router.routes
                if r.path == path
            ]
            assert found, path
            for r in found:
                assert set(r.methods) == {"GET"}, (path, r.methods)

    def test_no_patch_or_put_anywhere_in_console(self) -> None:
        for router in ALL_ROUTERS:
            for r in router.routes:
                assert not ({"PATCH", "PUT"} & set(r.methods)), r.path

    def test_write_methods_are_only_the_registered_ones(self) -> None:
        """写方法只允许出现在这几个受审入口。"""
        writes = {
            (tuple(sorted(r.methods)), r.path)
            for router in ALL_ROUTERS
            for r in router.routes
            if {"POST", "DELETE", "PATCH", "PUT"} & set(r.methods)
        }
        assert writes == {
            (("DELETE",), "/admin-api/v1/sessions/current"),
            (("POST",), "/admin-api/v1/operations"),
            (("POST",), "/admin-api/v1/operations/{operation_id}/approvals"),
            (
                ("POST",),
                "/admin-api/v1/operations/{operation_id}/execution-requests",
            ),
            (("POST",), "/admin-api/v1/configuration-drafts"),
            (("POST",), "/admin-api/v1/configuration-previews"),
        }

    def test_points_ledger_never_updates_balance(self) -> None:
        src = _src(admin_routes.list_points_ledger)
        assert "UPDATE" not in src.upper()
        assert "account_points_account" not in src


# ---------------------------------------------------------------------------
# 6b. MG-19 退款状态三态（AC-21 延伸）
# ---------------------------------------------------------------------------


class TestRechargeOrderRefundStatus:
    """管理端必须能读到「退款申请中」。

    用户侧 `AC-21` 退款成功后会进 ``refunding``；若后台把它塌成 ``none``，
    运营看到的是「没退款」，与用户侧「退款申请中」对不上。
    """

    def test_refunding_is_visible(self) -> None:
        """``status='refunding'`` → ``refund_status == "refunding"``（不是 none）。"""
        assert (
            admin_routes._refund_status(
                {"status": "refunding", "refund_entry_id": None}
            )
            == "refunding"
        )

    def test_paid_without_application_is_none(self) -> None:
        assert (
            admin_routes._refund_status({"status": "paid", "refund_entry_id": None})
            == "none"
        )

    def test_entry_wins_over_status(self) -> None:
        """真实资金分录落了才算 ``refunded``，且优先于 ``refunding``。"""
        assert (
            admin_routes._refund_status(
                {"status": "refunding", "refund_entry_id": "ent_refund_1"}
            )
            == "refunded"
        )

    def test_refund_status_is_three_state_only(self) -> None:
        """**不把「申请退款」当「已退款」**：``refunding`` ≠ ``refunded``。"""
        statuses = {
            admin_routes._refund_status(row)
            for row in (
                {"status": "paid", "refund_entry_id": None},
                {"status": "refunding", "refund_entry_id": None},
                {"status": "refunding", "refund_entry_id": "ent_1"},
            )
        }
        assert statuses == {"none", "refunding", "refunded"}

    def test_route_projects_through_helper(self) -> None:
        """路由必须走 ``_refund_status``，不能回退成两态内联表达式。"""
        src = _src(admin_routes.list_recharge_orders)
        assert "_refund_status" in src
        assert 'if r.get("refund_entry_id") else "none"' not in src

    def test_query_selects_status(self) -> None:
        """``_refund_status`` 依赖行里的 ``status``——查询必须取到。"""
        from sparkrise.modules.account.infrastructure.persistence import (
            admin_queries,
        )

        src = _src(admin_queries.page_recharge_orders)
        assert "status" in src


# ---------------------------------------------------------------------------
# MG-17 预览：未知影响必须阻断
# ---------------------------------------------------------------------------


class TestPreviewUnknownBlocks:
    def test_finance_key_blocked_when_impact_unknown(self) -> None:
        spec = catalog.config_spec("account.pricing")
        impacts, blocked, reason = (
            admin_configurations.evaluate_preview_impacts(
                spec,
                binding_revision=None,
                expected_binding_revision=None,
                active_policy_version=3,
            )
        )
        assert blocked is True
        # 判据改按数据算后，reason 必须说清「缺什么」而不是含糊的「未核实」
        assert reason == "FINANCE_CONSUMERS_UNKNOWN"
        assert any(i.status == "unknown" for i in impacts)

    def test_other_owner_blocked(self) -> None:
        spec = catalog.config_spec("ai.model_catalog")
        impacts, blocked, reason = (
            admin_configurations.evaluate_preview_impacts(
                spec,
                binding_revision=None,
                expected_binding_revision=None,
                active_policy_version=None,
            )
        )
        assert blocked is True
        assert reason == "OWNER_IMPACT_UNKNOWN"

    def test_account_generic_not_blocked_when_versions_match(self) -> None:
        spec = catalog.config_spec("account.site_profile")
        impacts, blocked, _ = admin_configurations.evaluate_preview_impacts(
            spec,
            binding_revision="2",
            expected_binding_revision="2",
            active_policy_version=None,
        )
        assert blocked is False
        assert all(i.status == "known" for i in impacts)

    def test_binding_revision_change_blocks(self) -> None:
        spec = catalog.config_spec("account.notification_templates")
        _, blocked, reason = admin_configurations.evaluate_preview_impacts(
            spec,
            binding_revision="5",
            expected_binding_revision="4",
            active_policy_version=None,
        )
        assert blocked is True
        assert reason == "BINDING_REVISION_CHANGED"

    def test_unknown_never_reported_as_zero(self) -> None:
        """任何 ``unknown`` 项都必须伴随 ``blocked=True``。"""
        for key in ("account.pricing", "ai.model_catalog", "ai.provider_budget"):
            spec = catalog.config_spec(key)
            impacts, blocked, _ = (
                admin_configurations.evaluate_preview_impacts(
                    spec,
                    binding_revision=None,
                    expected_binding_revision=None,
                    active_policy_version=None,
                )
            )
            if any(i.status == "unknown" for i in impacts):
                assert blocked, key
            for i in impacts:
                assert i.status in {"known", "unknown"}, i


# ---------------------------------------------------------------------------
# console / customer 两域隔离
# ---------------------------------------------------------------------------


class TestRealmIsolation:
    def test_platform_roles_are_four(self) -> None:
        assert catalog.PLATFORM_ROLES == {
            "platform_admin",
            "platform_ops",
            "platform_finance",
            "platform_auditor",
        }
        # 租户角色不能当平台岗位（03 §9.1）
        assert "admin" not in catalog.PLATFORM_ROLES

    def test_current_operator_reads_admin_cookie(self) -> None:
        src = _src(admin_deps.current_operator)
        assert "ADMIN_COOKIE" in src
        assert "__Host-sr_admin" in src or "ADMIN_COOKIE" in src

    def test_customer_cookie_rejected_with_realm_mismatch(self) -> None:
        src = _src(admin_deps.current_operator)
        assert "CUSTOMER_COOKIE" in src
        assert "AUTH_REALM_MISMATCH" in src

    def test_operator_state_rechecked_from_db(self) -> None:
        """岗位/状态必须查库复核，不能只信会话快照。"""
        src = _src(admin_deps.current_operator)
        assert "PlatformOperatorRepository" in src
        assert "permission_version" in src

    def test_auth_guard_isolates_console_paths(self) -> None:
        from sparkrise.app.middleware import auth_guard

        src = inspect.getsource(auth_guard)
        assert '"/admin-api/"' in src
        # 后台分支必须是「不加载客户会话」的早返回
        branch = src.split('if path.startswith("/admin-api/"):', 1)[1]
        assert 'scope["state"]["auth"] = None' in branch[:400]


# ---------------------------------------------------------------------------
# 目录注册
# ---------------------------------------------------------------------------


class TestCatalog:
    def test_counts(self) -> None:
        assert len(catalog.ACTIONS) == 21
        assert len(catalog.CONFIG_CATALOG) == 32

    def test_points_quote_key_maps_to_quote_policy(self) -> None:
        """`account.points_quote` 必须派生为 `points_quote`（报价路由读的键）。

        管理端一律按 ``config_key.split(".", 1)[1]`` 落 ``policy_key``；
        若目录里没有这条，管理端只能写出 ``pricing``，客户端报价永远 503。
        """
        spec = catalog.config_spec("account.points_quote")
        assert spec.object_kind == "business_policy"
        assert spec.config_key.split(".", 1)[1] == "points_quote"
        # business_policy 没有 seal 状态这条不能破
        assert catalog.draft_action_for(spec, "seal") is None
        assert catalog.draft_action_for(spec, "create") == "policy.create_draft"
        # 原有的 account.pricing 未被改名（另有引用）
        assert catalog.config_spec("account.pricing").config_key == "account.pricing"

    def test_unknown_action_rejected(self) -> None:
        with pytest.raises(ValidationError) as ei:
            catalog.action_spec("tenant.delete")
        assert ei.value.http_status == 422

    def test_unknown_config_key_rejected(self) -> None:
        with pytest.raises(ValidationError) as ei:
            catalog.config_spec("account.unknown_key")
        assert ei.value.http_status == 422

    def test_business_policy_has_no_seal(self) -> None:
        """`27` §14.5：business_policy 没有 sealed 状态。"""
        spec = catalog.config_spec("account.feature_access")
        assert catalog.draft_action_for(spec, "seal") is None
        assert catalog.draft_action_for(spec, "create") == "policy.create_draft"

    def test_provider_budget_has_no_draft_actions(self) -> None:
        spec = catalog.config_spec("ai.provider_budget")
        assert spec.draft_actions == frozenset()
        assert catalog.draft_action_for(spec, "create") is None

    def test_generic_key_supports_seal(self) -> None:
        spec = catalog.config_spec("account.runtime_guard")
        assert catalog.draft_action_for(spec, "seal") is None  # 031 只 create/edit
        spec2 = catalog.config_spec("account.notification_templates")
        assert catalog.draft_action_for(spec2, "seal") == "config.seal_draft"

    def test_finance_actions_are_marked(self) -> None:
        for key in (
            "points.grant",
            "points.adjustment",
            "payment.confirm_receipt",
            "payment.authorize_refund",
            "payment.reconcile_refund",
        ):
            assert catalog.action_spec(key).finance is True

    def test_ledger_capability_only_finance_and_auditor(self) -> None:
        assert catalog.CAP_LEDGER in catalog.READ_CAPABILITIES["platform_finance"]
        assert catalog.CAP_LEDGER in catalog.READ_CAPABILITIES["platform_auditor"]
        assert catalog.CAP_LEDGER not in catalog.READ_CAPABILITIES["platform_ops"]

    def test_operator_read_limited_to_admin_and_auditor(self) -> None:
        assert catalog.CAP_OPERATOR in catalog.READ_CAPABILITIES["platform_admin"]
        assert catalog.CAP_OPERATOR in catalog.READ_CAPABILITIES["platform_auditor"]
        assert catalog.CAP_OPERATOR not in catalog.READ_CAPABILITIES[
            "platform_finance"
        ]


# ---------------------------------------------------------------------------
# MG-01/02：无 IdP 必须 503，不能伪造登录
# ---------------------------------------------------------------------------


class TestOidcNotWired:
    @pytest.mark.asyncio
    async def test_start_returns_503(self) -> None:
        with pytest.raises(DependencyUnavailableError) as ei:
            await admin_routes.oidc_start(purpose="login")
        assert ei.value.data.reason is ReasonCode.NOT_IMPLEMENTED

    @pytest.mark.asyncio
    async def test_callback_returns_503(self) -> None:
        with pytest.raises(DependencyUnavailableError) as ei:
            await admin_routes.oidc_callback(code="abc", state="xyz")
        assert ei.value.data.reason is ReasonCode.NOT_IMPLEMENTED

    def test_callback_does_not_log_query_params(self) -> None:
        """`03` §9.3（`deliverables/03-技术方案.md:307`）：「认证/回调/邀请日志
        脱敏，不记录口令、原token、code/nonce或完整claim」。

        这条测试原来断言的是「整个函数里没有 ``log.``」——那是**手段**不是
        目的，而且在「登录失败必须留拒绝证据」（`27:146`）之后就不再成立。
        现在断言真正的合同：**任何一行日志都不许带上凭据值**。
        分类码（``code=exc.code``）是枚举值，不是凭据，允许出现。
        """
        src = inspect.getsource(admin_routes.oidc_callback)
        assert "print(" not in src
        banned = (
            "code=code",
            "state=state",
            "nonce=nonce",
            "code_verifier=",
            "id_token=",
            "claims=",
        )
        log_lines = [
            line
            for line in src.splitlines()
            if "log." in line or "log_extra(" in line
        ]
        assert log_lines, "回调失败/成功都应有事件日志（27:146 拒绝要留证据）"
        for line in log_lines:
            for token in banned:
                assert token not in line, f"日志行泄漏凭据: {line.strip()}"


# ---------------------------------------------------------------------------
# MG-12：执行前再核验
# ---------------------------------------------------------------------------


class TestExecutionReverification:
    def test_execution_rechecks_everything(self) -> None:
        src = _src(admin_operations.request_execution)
        for token in (
            "requester_operator_id",
            "has_any_role",
            "is_expired",
            "check_mfa_fresh",
        ):
            assert token in src, token

    def test_unregistered_action_does_not_mark_executed(self) -> None:
        """**未注册执行器**的动作不能写 executed（不伪造完成）。

        `tenant.create` 已接线，所以本函数里会看到 ``mark_executed``；
        但它在 ``executor_for(...) is None`` 的 503 分支**之后**——
        没接线的动作仍然一行都不写。
        """
        src = _src(admin_operations.request_execution)
        assert "NOT_IMPLEMENTED" in src
        assert "executor_for(" in src
        assert src.index("executor_for(") < src.index("mark_executed("), (
            "必须先判有没有执行器，再写 executed"
        )
        # 503 分支必须在执行器调用之前退出
        assert src.index("NOT_IMPLEMENTED") < src.index("outcome = await executor(")

    def test_expired_operation_is_advanced_not_just_rejected(self) -> None:
        """`UE-op-exec-01`：过期的操作要**真的推进到 expired**。

        原先只在读时判断（`if is_expired(row): raise`），状态列永远不动，
        于是 `RuntimeSummary.operations_by_status` 长期虚高 approved。

        **这条测的是「有没有写」而不是「报不报错」**——报错原来就有，
        缺的是那一次 UPDATE。
        """
        src = _src(admin_operations.request_execution)
        assert "expire_stale(" in src, "过期时没有推进状态，approved 会永远停着"
        assert src.index("is_expired(row)") < src.index("expire_stale("), (
            "必须先判断过期再推进，不能无条件过期一批"
        )
        # 推进后要提交，否则事务回滚、等于没做
        assert "await db.commit()" in src

    def test_expired_checked_before_any_authorization_branch(self) -> None:
        """过期的判断要在「是不是原申请人/岗位还在不在」之前。

        反过来写的话：一个已过期、且申请人岗位刚被撤的操作会返回
        「申请岗位已变更」——**用户被指向错误的修复方向**（以为要补权限，
        实际是要重新申请）。错误信息的方向性也是正确性的一部分。
        """
        src = _src(admin_operations.request_execution)
        assert src.index("is_expired(row)") < src.index("requester_operator_id\"")

    def test_executing_is_not_treated_as_expired(self) -> None:
        """`executing` 不是过期。

        `expire_stale` 只扫 `pending_approval` / `approved`；`executing`
        单独给一条「正在执行中，请勿重复发起」，不能被说成「已过期」。
        """
        src = _src(admin_operations.request_execution)
        assert '"executing"' in src
        repo_src = _src(
            __import__(
                "sparkrise.modules.account.infrastructure.persistence.billing_repositories",
                fromlist=["AdminOperationRepository"],
            ).AdminOperationRepository.expire_stale
        )
        assert "pending_approval" in repo_src
        assert "'approved'" in repo_src
        # 只看 SQL（docstring 里为了解释会提到 executing/executed，那是说明不是实现）
        sql_start = repo_src.index("UPDATE account_admin_operation")
        sql = repo_src[sql_start : sql_start + 400]
        assert "executing" not in sql, "expire_stale 不能扫 executing（会把正在跑的标成过期）"
        assert "executed" not in sql, "expire_stale 不能扫终态（会反复刷 revision）"


class TestAdminOperationExpireStale:
    """`AdminOperationRepository.expire_stale` 的 SQL 语义。"""

    class _Capture:
        def __init__(self) -> None:
            self.sql = ""
            self.params: dict[str, Any] = {}

        async def execute(self, stmt, params=None):  # noqa: ANN001
            self.sql = str(stmt)
            self.params = dict(params or {})

            class _R:
                rowcount = 3

            return _R()

    async def test_returns_rowcount_and_limits(self) -> None:
        from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
            AdminOperationRepository,
        )

        s = self._Capture()
        n = await AdminOperationRepository().expire_stale(s, limit=7)  # type: ignore[arg-type]
        assert n == 3, "要返回受影响行数，调用方才看得见扫掉了多少"
        assert isinstance(s.params["lim"], int) and s.params["lim"] == 7
        assert "revision = revision + 1" in s.sql, "CAS 版本必须递增，否则前端拿着旧版本一直冲突"

    async def test_only_nonterminal_statuses(self) -> None:
        from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
            AdminOperationRepository,
        )

        s = self._Capture()
        await AdminOperationRepository().expire_stale(s)  # type: ignore[arg-type]
        assert "IN ('pending_approval', 'approved')" in s.sql


# ---------------------------------------------------------------------------
# 幂等键
# ---------------------------------------------------------------------------


class TestIdempotencyKey:
    def test_missing_header_rejected(self) -> None:
        class _Req:
            headers: dict[str, str] = {}

        with pytest.raises(ValidationError) as ei:
            idempotency_key(_Req())  # type: ignore[arg-type]
        assert ei.value.http_status == 422

    def test_present_and_trimmed(self) -> None:
        class _Req:
            headers = {"idempotency-key": "  key-1  "}

        assert idempotency_key(_Req()) == "key-1"  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 分页游标
# ---------------------------------------------------------------------------


class TestCursor:
    def test_roundtrip(self) -> None:
        now = datetime.now(UTC)
        cur = admin_deps.encode_cursor(now, "id_1", filters="f1")
        got = admin_deps.decode_cursor(cur, filters="f1")
        assert got is not None
        assert got[1] == "id_1"

    def test_filter_change_rejected(self) -> None:
        now = datetime.now(UTC)
        cur = admin_deps.encode_cursor(now, "id_1", filters="f1")
        with pytest.raises(ValidationError):
            admin_deps.decode_cursor(cur, filters="f2")

    def test_none_cursor(self) -> None:
        assert admin_deps.decode_cursor(None, filters="f1") is None


# ---------------------------------------------------------------------------
# OpenAPI：依赖签名不能把内部参数暴露成 query/body
# ---------------------------------------------------------------------------


class TestOpenAPI:
    @staticmethod
    def _app():
        from fastapi import FastAPI

        from sparkrise.app.middleware.error_handler import register_error_handlers

        app = FastAPI()
        register_error_handlers(app)
        for router in ALL_ROUTERS:
            app.include_router(router)
        return app

    def test_openapi_builds(self) -> None:
        """依赖签名写错（如把 dataclass 主体当 body）会在这里炸。"""
        spec = self._app().openapi()
        # 21 个接口 ID：MG-01~MG-21（MG-21 为点数账户只读摘要，`03` §9.1）
        assert len(spec["paths"]) == 21

    def test_no_internal_params_exposed(self) -> None:
        spec = self._app().openapi()
        banned = {"principal", "admin_principal", "csrf_token", "token"}
        for path, ops in spec["paths"].items():
            for op in ops.values():
                names = {p["name"] for p in op.get("parameters", [])}
                assert not (names & banned), (path, names & banned)


# ---------------------------------------------------------------------------
# 7. MG-03：CSRF 明文可恢复（与客户域 AC-02 同构）
# ---------------------------------------------------------------------------


class _MemCache:
    """最小内存 Redis 替身：只实现后台会话服务用到的 set/get/delete。"""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.store[key] = value

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def delete(self, *keys: str) -> int:
        n = 0
        for k in keys:
            if self.store.pop(k, None) is not None:
                n += 1
        return n


def _admin_issue_kwargs() -> dict[str, Any]:
    return {
        "operator_id": "opr_a",
        "role_codes": ("platform_admin",),
        "permission_version": 1,
        "oidc_issuer": "https://idp.example.com",
        "oidc_subject": "sub_1",
        "acr": "urn:mfa",
        "amr": ("mfa", "otp"),
    }


class TestAdminCsrfRecoverable:
    @pytest.mark.asyncio
    async def test_issue_then_reload_recovers_plaintext(self) -> None:
        """进程内等价验证：签发 → 从「Redis」重读 → 解出的明文与签发值一致。"""
        from sparkrise.modules.account.application.admin_session_service import (
            AdminSessionData,
            AdminSessionService,
        )

        cache = _MemCache()
        svc = AdminSessionService(cache)
        issued = await svc.issue(**_admin_issue_kwargs())

        # 模拟「后台刷新页面」：进程重启视角，只剩 Redis 里的 JSON
        reloaded = AdminSessionData.from_json(cache.store[svc._key(issued.token)])
        assert svc.csrf_plaintext(reloaded) == issued.csrf_token

    def test_mg03_view_carries_non_empty_csrf_token(self) -> None:
        """MG-03 已登录时必须回非空 csrf_token，否则刷新后写操作全 403。"""
        view = admin_routes._session_view(
            dataclasses.replace(_principal(), csrf_plaintext="deadbeef")
        )
        assert view.csrf_token == "deadbeef"

    @pytest.mark.asyncio
    async def test_returned_token_matches_stored_hash(self) -> None:
        """回给前端的明文必须能通过会话里的 hash 校验。"""
        from sparkrise.modules.account.application.admin_session_service import (
            AdminSessionData,
            AdminSessionService,
        )

        cache = _MemCache()
        svc = AdminSessionService(cache)
        issued = await svc.issue(**_admin_issue_kwargs())
        data = AdminSessionData.from_json(cache.store[svc._key(issued.token)])

        got = svc.csrf_plaintext(data)
        assert got is not None
        assert hashlib.sha256(got.encode()).hexdigest() == data.csrf_token_hash

    @pytest.mark.asyncio
    async def test_legacy_session_returns_none_not_500(self) -> None:
        """旧会话（无 csrf_sealed）→ None，且 MG-03 正常出响应。"""
        from sparkrise.modules.account.application.admin_session_service import (
            AdminSessionData,
            AdminSessionService,
        )

        svc = AdminSessionService(_MemCache())
        legacy = AdminSessionData(
            realm="platform_admin",
            operator_id="opr_a",
            role_codes=("platform_admin",),
            permission_version=1,
            identity_digest="x" * 64,
            auth_time=datetime.now(UTC).isoformat(),
            acr="urn:mfa",
            amr=("mfa", "otp"),
            csrf_token_hash="0" * 64,
            created_at=datetime.now(UTC).isoformat(),
            last_active_at=datetime.now(UTC).isoformat(),
            absolute_expires_at=(datetime.now(UTC) + timedelta(hours=4)).isoformat(),
        )
        assert svc.csrf_plaintext(legacy) is None
        view = admin_routes._session_view(_principal())
        assert view.csrf_token is None

    @pytest.mark.asyncio
    async def test_corrupt_sealed_returns_none_not_500(self) -> None:
        """密文损坏 / 换过部署密钥：退化为 None（要求重新登录），不是 500。"""
        from sparkrise.modules.account.application.admin_session_service import (
            AdminSessionData,
            AdminSessionService,
        )

        svc = AdminSessionService(_MemCache())
        data = AdminSessionData(
            realm="platform_admin",
            operator_id="opr_a",
            role_codes=("platform_admin",),
            permission_version=1,
            identity_digest="x" * 64,
            auth_time=datetime.now(UTC).isoformat(),
            acr="urn:mfa",
            amr=("mfa", "otp"),
            csrf_token_hash="0" * 64,
            created_at=datetime.now(UTC).isoformat(),
            last_active_at=datetime.now(UTC).isoformat(),
            absolute_expires_at=(datetime.now(UTC) + timedelta(hours=4)).isoformat(),
            csrf_sealed="not-a-valid-sealed-value",
        )
        assert svc.csrf_plaintext(data) is None

    @pytest.mark.asyncio
    async def test_redis_json_never_contains_plaintext(self) -> None:
        """Redis 里只存密封值：序列化结果不得出现 CSRF 明文。"""
        from sparkrise.modules.account.application.admin_session_service import (
            AdminSessionService,
        )

        cache = _MemCache()
        svc = AdminSessionService(cache)
        issued = await svc.issue(**_admin_issue_kwargs())
        raw = cache.store[svc._key(issued.token)]

        assert issued.csrf_token not in raw
        sealed = json.loads(raw)["csrf_sealed"]
        assert sealed
        assert sealed != issued.csrf_token

    @pytest.mark.asyncio
    async def test_admin_and_customer_share_master_key(self) -> None:
        """两侧共用同一派生：同一 db_password 下密钥必须相同。"""
        from sparkrise.modules.account.application.admin_session_service import (
            AdminSessionService,
        )
        from sparkrise.modules.account.application.session_service import (
            SessionService,
        )

        assert (
            AdminSessionService(_MemCache())._csrf_key
            == SessionService(_MemCache(), None)._csrf_key
        )

    @pytest.mark.asyncio
    async def test_touch_preserves_sealed_value(self) -> None:
        """``touch`` 会重写会话 JSON——必须带上 ``csrf_sealed``，否则每次
        读请求之后明文就永久丢了（这正是「刷新后 403」的复现路径）。"""
        from sparkrise.modules.account.application.admin_session_service import (
            AdminSessionData,
            AdminSessionService,
        )

        cache = _MemCache()
        svc = AdminSessionService(cache)
        issued = await svc.issue(**_admin_issue_kwargs())

        await svc.touch(issued.token)

        reloaded = AdminSessionData.from_json(cache.store[svc._key(issued.token)])
        assert svc.csrf_plaintext(reloaded) == issued.csrf_token


# ---------------------------------------------------------------------------
# MG-05 / MG-09：管理端两处契约缺口（TenantSummary.revision / tenant.create 目标）
# ---------------------------------------------------------------------------


class TestTenantSummaryRevision:
    """``tenant.suspend``/``resume`` 要 ``expected_revision``，列表必须给得出来。

    `31` §277 的 ``TenantSummary`` 是 ``{tenant_id,name,status,revision}``；
    少了 ``revision``，前端只能要求操作者手填，那个数字没法核对。
    """

    def test_model_exposes_int_revision(self) -> None:
        fields = admin_routes.TenantSummary.model_fields
        assert "revision" in fields
        assert fields["revision"].annotation is int

    def test_query_selects_row_revision(self) -> None:
        """取自 ``account_tenant.revision`` 列，不是从 settings_version 派生。"""
        from sparkrise.modules.account.infrastructure.persistence import (
            admin_queries,
        )

        src = _src(admin_queries.page_tenants)
        assert "settings_version," in src
        assert "revision," in src

    def test_route_fills_revision_from_row(self) -> None:
        src = _src(admin_routes.list_tenants)
        assert 'revision=int(r["revision"])' in src


class TestOperatorSummaryRevision:
    """`UE-mg04-01`：`operator.set_roles` 要 `expected_revision`，MG-04 必须给得出来。

    `31:269` 的 ``OperatorSummary`` 字段清单里**本来就有** ``revision``
    （`operator_id, display_name, role_codes, status, permission_version, revision`），
    是实现漏了。缺它 → 前端只能拿 ``permission_version`` 顶替或让用户手填，
    两者都是猜（前者语义不同，后者等于让用户编一个 CAS 值）。
    """

    def test_model_exposes_revision(self) -> None:
        fields = admin_routes.OperatorSummary.model_fields
        assert "revision" in fields, "MG-04 缺 revision，set_roles 的 CAS 版本无来源"
        # 与 permission_version 并列存在——不能靠把 permission_version 改名糊过去
        assert "permission_version" in fields

    def test_model_is_strict_about_extra(self) -> None:
        """``extra='forbid'``：别把 issuer/subject/token 顺手塞进来。"""
        assert admin_routes.OperatorSummary.model_config.get("extra") == "forbid"

    def test_query_selects_row_revision(self) -> None:
        """取自 ``account_platform_operator.revision`` 列（行 CAS），不是派生值。"""
        from sparkrise.modules.account.infrastructure.persistence import (
            admin_queries,
        )

        src = _src(admin_queries.page_operators)
        assert "revision" in src, "page_operators 的 SELECT 没取 revision"
        assert "permission_version" in src, "permission_version 不能因此被删（会话复核要用）"

    def test_route_fills_revision_from_row(self) -> None:
        src = _src(admin_routes.list_operators)
        assert 'revision=str(r["revision"])' in src

    def test_set_roles_requires_expected_revision(self) -> None:
        """反向锚定：`operator.set_roles` 的 `expected_revision` 仍是必填。

        如果哪天契约把它改成可选，这条会红——那时 `OperatorSummary.revision`
        的存在意义也要重新论证，不能默默留着。
        """
        spec = catalog.ACTIONS["operator.set_roles"]
        assert spec.parameters.get("expected_revision") is True, (
            "expected_revision 必须仍是必填参数——若契约改成可选，"
            "OperatorSummary.revision 的存在意义要重新论证"
        )


class TestCreateActionTarget:
    """``tenant.create`` 的新建 ID 由服务端生成（`31` §18.4）。

    旧实现既要求 ``resource_id`` 省略，又要求 ``target.tenant_id`` 必填——
    新租户还没有 ID 就要填 ID，客户端只能编一个，必 422 或绑错对象。
    """

    def _target(self, **kw: Any) -> Any:
        return admin_operations.OperationCreateTarget(**kw)

    def test_tenant_create_without_tenant_id_passes(self) -> None:
        spec = catalog.action_spec("tenant.create")
        admin_operations._validate_target(
            spec, self._target(resource_type="tenant")
        )

    def test_tenant_create_still_rejects_resource_id(self) -> None:
        spec = catalog.action_spec("tenant.create")
        with pytest.raises(ValidationError) as ei:
            admin_operations._validate_target(
                spec,
                self._target(
                    resource_type="tenant", resource_id="ten_new", tenant_id="t"
                ),
            )
        assert ei.value.http_status == 422
        assert "resource_id 必须省略" in ei.value.message  # type: ignore[attr-defined]

    def test_existing_tenant_action_still_requires_tenant_id(self) -> None:
        """例外只给新建——``tenant.suspend`` 仍必须带可信目标租户。"""
        spec = catalog.action_spec("tenant.suspend")
        with pytest.raises(ValidationError) as ei:
            admin_operations._validate_target(
                spec, self._target(resource_type="tenant", resource_id="ten_1")
            )
        assert ei.value.http_status == 422
        assert "tenant_id" in ei.value.message  # type: ignore[attr-defined]

    def test_config_create_draft_still_requires_tenant_id(self) -> None:
        """``config.create_draft`` 不是平台对象，仍要目标租户（只有
        ``tenant.create`` 这一类被豁免）。"""
        spec = catalog.action_spec("config.create_draft")
        with pytest.raises(ValidationError) as ei:
            admin_operations._validate_target(
                spec, self._target(resource_type="configuration")
            )
        assert ei.value.http_status == 422


class TestConfigurationTargetScope:
    """配置的目标租户要求**按 scope 判**，不按 resource_type 一刀切。

    ``config.publish``/``config.revert`` 的 target 是 ``configuration``，
    而 ``028 account.site_profile`` 只有 ``platform`` 一个作用域：平台作用域
    没有租户可填，若仍要求 ``target.tenant_id``，这类平台配置**永远发不出去**。
    但也不能把 ``configuration`` 整个豁免——``scope=tenant`` 的配置（如
    ``027``）丢掉 ``tenant_id`` 就等于开了跨租户发布的口子。
    """

    def _target(self, **kw: Any) -> Any:
        return admin_operations.OperationCreateTarget(**kw)

    def test_platform_scope_config_publish_needs_no_tenant_id(self) -> None:
        """``028`` 平台作用域：不 422。"""
        spec = catalog.action_spec("config.publish")
        admin_operations._validate_target(
            spec,
            self._target(
                resource_type="configuration",
                resource_id="cfv_1",
                config_key="account.site_profile",
                scope="platform",
            ),
        )

    def test_tenant_scope_config_publish_still_requires_tenant_id(self) -> None:
        """``scope=tenant`` 少了 ``tenant_id`` 仍 422——保护没丢。"""
        spec = catalog.action_spec("config.publish")
        with pytest.raises(ValidationError) as ei:
            admin_operations._validate_target(
                spec,
                self._target(
                    resource_type="configuration",
                    resource_id="cfv_1",
                    config_key="account.notification_templates",
                    scope="tenant",
                ),
            )
        assert ei.value.http_status == 422
        assert "tenant_id" in ei.value.message  # type: ignore[attr-defined]

    def test_dual_scope_key_works_on_both_paths(self) -> None:
        """``027`` 双作用域：platform 免 tenant_id，tenant 带 tenant_id 才过。"""
        spec = catalog.action_spec("config.revert")
        base = {
            "resource_type": "configuration",
            "resource_id": "cfv_1",
            "config_key": "account.notification_templates",
        }
        admin_operations._validate_target(
            spec, self._target(**base, scope="platform")
        )
        admin_operations._validate_target(
            spec, self._target(**base, scope="tenant", tenant_id="t_1")
        )

    def test_scope_not_allowed_by_config_key_is_422(self) -> None:
        """``028`` 只有 platform：按 tenant 作用域发布要明确拒绝。"""
        spec = catalog.action_spec("config.publish")
        with pytest.raises(ValidationError) as ei:
            admin_operations._validate_target(
                spec,
                self._target(
                    resource_type="configuration",
                    resource_id="cfv_1",
                    config_key="account.site_profile",
                    scope="tenant",
                    tenant_id="t_1",
                ),
            )
        assert ei.value.http_status == 422
        assert "不支持 scope=tenant" in ei.value.message  # type: ignore[attr-defined]


class TestReconcileOutcomeRegistry:
    """`31` §20.2：``payment.reconcile_refund`` 的 ``outcome`` 是注册枚举。

    ``confirmed``/``not_sent``/``unknown`` 三态决定「冻结的钱放不放」；
    未注册值（如前端误用的 ``failed``）不许进 request_hash 与审批回执。
    """

    _base = {
        "expected_revision": "3",
        "source_entry_id": "csh_1",
        "reason_code": "FIN_RECONCILE",
    }

    def _validate(self, **extra: Any) -> None:
        spec = catalog.action_spec("payment.reconcile_refund")
        admin_operations._validate_parameters(spec, {**self._base, **extra})

    def test_unregistered_outcome_rejected(self) -> None:
        with pytest.raises(ValidationError) as ei:
            self._validate(outcome="succeeded")
        assert ei.value.http_status == 422

    def test_confirmed_requires_full_evidence(self) -> None:
        with pytest.raises(ValidationError) as ei:
            self._validate(outcome="confirmed", merchant_ref="m1")
        assert "证据" in ei.value.message  # type: ignore[attr-defined]

    def test_confirmed_with_evidence_passes(self) -> None:
        self._validate(
            outcome="confirmed",
            merchant_ref="m1",
            external_transaction_id="bank_1",
            amount="10.00",
            currency="CNY",
            occurred_at="2026-12-11T00:00:00Z",
            evidence_ref="ev_1",
            evidence_hash="a" * 64,
        )

    def test_not_sent_requires_evidence_only(self) -> None:
        with pytest.raises(ValidationError):
            self._validate(outcome="not_sent", evidence_ref="ev_1")
        self._validate(outcome="not_sent", evidence_ref="ev_1", evidence_hash="b" * 64)

    def test_unknown_needs_nothing_extra(self) -> None:
        """unknown 保冻结，不重付——只留安全说明码。"""
        self._validate(outcome="unknown")


class TestReceiptClassificationRegistry:
    """`31:750`：``payment.confirm_receipt`` 的 ``classification`` 只有
    ``matched``/``unmatched``——它决定这笔记不记点，不能被自造值左右。"""

    _base = {
        "expected_revision": "3",
        "expected_account_revision": "7",
        "merchant_ref": "m1",
        "external_transaction_id": "bank_1",
        "amount": "10.00",
        "currency": "CNY",
        "occurred_at": "2026-12-11T00:00:00Z",
        "evidence_ref": "ev_1",
        "evidence_hash": "a" * 64,
        "reason_code": "FIN_RECEIPT",
    }

    def _validate(self, **extra: Any) -> None:
        spec = catalog.action_spec("payment.confirm_receipt")
        admin_operations._validate_parameters(spec, {**self._base, **extra})

    def test_matched_and_unmatched_pass(self) -> None:
        self._validate(classification="matched")
        self._validate(classification="unmatched")

    def test_unregistered_classification_rejected(self) -> None:
        with pytest.raises(ValidationError) as ei:
            self._validate(classification="partial")
        assert ei.value.http_status == 422

    def test_missing_classification_is_rejected_as_required(self) -> None:
        spec = catalog.action_spec("payment.confirm_receipt")
        params = dict(self._base)
        params.pop("classification", None)
        with pytest.raises(ValidationError) as ei:
            admin_operations._validate_parameters(spec, params)
        assert "classification" in ei.value.message  # type: ignore[attr-defined]


class _FakeSession:
    async def __aenter__(self) -> Any:
        return object()

    async def __aexit__(self, *exc: Any) -> None:
        return None


class _FakeFactory:
    def __call__(self, request: Any) -> _FakeSession:
        return _FakeSession()


@pytest.fixture()
def points_account(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """把账户查询换成桩：``total=1200 / reserved=200 / revision=7``。"""
    account = {
        "points_account_id": "pta_1",
        "tenant_id": "ten_1",
        "workspace_id": None,
        "scope_kind": "tenant",
        "total_points": 1200,
        "reserved_points": 200,
        "revision": 7,
        "updated_at": datetime(2026, 3, 1, 10, 5, tzinfo=UTC),
    }

    async def fake_fetch_account(session, *, tenant_id, points_account_id):
        if points_account_id == "pta_missing":
            return None
        return dict(account)

    monkeypatch.setattr(admin_routes.q, "fetch_points_account", fake_fetch_account)
    monkeypatch.setattr(admin_routes, "db_session_factory", _FakeFactory())
    return account


class TestPointsAccountSummary:
    """MG-21：console 拿账户 revision 的**唯一**来源（`03` §9.1）。

    没有它，``points.grant``/``points.adjustment`` 的 ``expected_revision``
    与 ``payment.*`` 的 ``expected_account_revision`` 只能让操作者手填——
    而 CAS 版本号手填没有意义（没人知道正确值）。
    """

    @pytest.mark.asyncio
    async def test_returns_contract_shape_and_available_points(
        self, points_account: dict[str, Any]
    ) -> None:
        view = await admin_routes.get_points_account(
            points_account_id="pta_1",
            request=object(),
            tenant_id="ten_1",
            principal=_principal(roles=("platform_finance",)),
        )
        # `31` §277 PointsSummary 就这 5 个字段，不许多吐内部列
        assert set(type(view).model_fields) == {
            "points_account_id",
            "total_points",
            "reserved_points",
            "available_points",
            "revision",
        }
        assert view.revision == "7"
        assert view.available_points == 1000  # 1200 - 200，不取客户端口算

    @pytest.mark.asyncio
    async def test_revision_is_positive_decimal_string(
        self, points_account: dict[str, Any]
    ) -> None:
        """`31:687`「所有 expected_revision/版本值为正十进制字符串」。

        钉住 **wire 类型**：有人把它「顺手统一成 int」就是违约，前端还要
        再转一次。下发 ``LocalModuleCommand.expected_revision: int`` 的那次
        转换属于执行适配器（本仓尚未接，MG-12 直接 503），不在 DTO 这层做。
        """
        view = await admin_routes.get_points_account(
            points_account_id="pta_1",
            request=object(),
            tenant_id="ten_1",
            principal=_principal(roles=("platform_finance",)),
        )
        assert isinstance(view.revision, str)
        assert re.fullmatch(r"[1-9][0-9]*", view.revision), view.revision
        # 与账户行同值，且转 int 不丢精度（适配器只需一次 int()）
        assert int(view.revision) == points_account["revision"]

    async def test_revision_feeds_points_and_payment_parameters(
        self, points_account: dict[str, Any]
    ) -> None:
        """取到的 revision 必须能原样进申请参数，不因类型/格式 422。"""
        view = await admin_routes.get_points_account(
            points_account_id="pta_1",
            request=object(),
            tenant_id="ten_1",
            principal=_principal(roles=("platform_finance",)),
        )
        for action_key, params in (
            ("points.grant", {"expected_revision": view.revision, "points": 500}),
            (
                "points.adjustment",
                {"expected_revision": view.revision, "delta_points": -50},
            ),
            (
                "payment.authorize_refund",
                {"expected_account_revision": view.revision},
            ),
        ):
            spec = catalog.action_spec(action_key)
            provided = {
                key: {
                    "reason_code": "customer_request",
                    "evidence_ref": "ev_1",
                    "source_entry_id": "csh_1",
                }.get(key, "1")
                for key in spec.required_parameters
            }
            provided.update(params)
            admin_operations._validate_parameters(spec, provided)  # 不抛即通过

    @pytest.mark.asyncio
    async def test_missing_account_is_404(
        self, points_account: dict[str, Any]
    ) -> None:
        """查错租户时不能回一个全 0 的假摘要——那会让 CAS 变成瞎比。"""
        with pytest.raises(NotFoundError):
            await admin_routes.get_points_account(
                points_account_id="pta_missing",
                request=object(),
                tenant_id="ten_1",
                principal=_principal(roles=("platform_finance",)),
            )

    @pytest.mark.asyncio
    async def test_ops_role_has_no_ledger_read(self) -> None:
        with pytest.raises(ForbiddenError):
            await admin_routes.get_points_account(
                points_account_id="pta_1",
                request=object(),
                tenant_id="ten_1",
                principal=_principal(roles=("platform_ops",)),
            )

    def test_route_registered_with_response_model(self) -> None:
        hits = [
            r
            for r in admin_routes.router.routes
            if getattr(r, "path", "").endswith(
                "/points-accounts/{points_account_id}"
            )
        ]
        assert len(hits) == 1
        assert hits[0].response_model is admin_routes.PointsSummary


# ---------------------------------------------------------------------------
# MG-14 目录的 `fields` 语义（UE-cfg-04）
# ---------------------------------------------------------------------------


class TestConfigurationCatalogFieldsSemantics:
    """`MG-14.fields` 装的是**草稿动作的参数名**，不是 `document` 内部字段。

    ## 为什么要专门钉这个

    字段名 `fields` + `28:123`/`26:5672` 要求目录注册「字段/控件白名单、硬界」，
    两者撞在一起会被读成「document 已按 schema 校验过」——**这个误读已经发生过一次**
    （前端曾把它当字段白名单展示）。

    契约字段名不能改（`31:296` 写死 `fields`），所以只能在实现侧把语义钉死：
    函数名说清 + 测试断言「它给的确实是动作参数，而不是 document 里的东西」。

    `document` 真正的 schema 缺口在 `UE-cfg-03`（已按交付边界声明处理），
    与本条不重叠：那条是「没有 schema」，本条是「别把参数名当 schema」。
    """

    def test_function_name_says_draft_parameters(self) -> None:
        """名字必须自解释——`_fields_of` 这个名字本身就是误读源。"""
        from sparkrise.modules.account.api import admin_configurations as mod

        assert hasattr(mod, "_draft_parameter_names"), (
            "函数应命名为 _draft_parameter_names，让人一眼看出它给的是草稿参数"
        )
        assert not hasattr(mod, "_fields_of"), (
            "旧名 _fields_of 会让下一个实现者以为它给的是 document 内部字段"
        )

    def test_returns_draft_action_parameters_not_document_keys(self) -> None:
        """返回值必须是 draft action 的 `parameters` 键集合。"""
        from sparkrise.modules.account.api import admin_configurations as mod

        from sparkrise.modules.account.api.admin_catalog import CONFIG_CATALOG

        spec = next(
            s for s in CONFIG_CATALOG.values()
            if s.object_kind == "configuration" and s.draft_actions
        )
        names = mod._draft_parameter_names(spec)
        # `document` 是参数名（要传一个 JSON），它本身就在列表里——
        # 这正是最容易误读的地方：看到 `document` 以为列表描述的是 document 内部
        assert "document" in names, "草稿动作的 document 参数名应当在列表里"
        # 而 document 内部的键（比如站点名）不该出现在这里
        assert not any(n for n in names if n.startswith("site_")), (
            "出现了 document 内部字段名，说明这个函数被改成了别的东西"
        )

    def test_every_name_is_a_real_action_parameter(self) -> None:
        """列表里每个名字都要能在对应 draft action 的 parameters 里找到。"""
        from sparkrise.modules.account.api import admin_catalog
        from sparkrise.modules.account.api import admin_configurations as mod
        from sparkrise.modules.account.api.admin_catalog import CONFIG_CATALOG

        for spec in CONFIG_CATALOG.values():
            names = mod._draft_parameter_names(spec)
            allowed: set[str] = set()
            for action in spec.draft_actions:
                key = mod.draft_action_for(spec, action)
                if key:
                    allowed |= set(admin_catalog.ACTIONS[key].parameters)
            assert set(names) <= allowed, (
                f"{spec.config_key} 的 fields 里出现了非动作参数名：{set(names) - allowed}"
            )

    def test_unregistered_action_yields_empty_not_garbage(self) -> None:
        """`draft_action_for` 返回空时跳过，不塞占位值。"""
        from sparkrise.modules.account.api import admin_configurations as mod
        from sparkrise.modules.account.api.admin_catalog import CONFIG_CATALOG

        empty = next(
            (s for s in CONFIG_CATALOG.values() if not s.draft_actions), None
        )
        if empty is not None:
            assert mod._draft_parameter_names(empty) == []
