"""account 业务路由契约测试。

真库端到端在 WL-158 记录（`/tmp/e2e_routes.py`）。

这里断言的是路由层的**三条贯穿约束**——它们错了不会报错，
只会悄悄泄露数据或让客户端伪造成功。
"""

from __future__ import annotations

import ast
import inspect
import re
import textwrap

import pytest
from pydantic import BaseModel

from sparkrise.modules.account.api.routes import billing


def _code_of(fn) -> str:
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    node = tree.body[0]
    body = node.body
    if body and isinstance(body[0], ast.Expr) and isinstance(
        getattr(body[0], "value", None), ast.Constant
    ) and isinstance(body[0].value.value, str):
        body = body[1:]
    return "\n".join(ast.unparse(n) for n in body)


class TestRoutesRegistered:
    """覆盖 `03` §2 的 7 个接口。"""

    def test_expected_paths(self) -> None:
        paths = {(tuple(r.methods), r.path) for r in billing.router.routes}
        expected = {
            (("GET",), "/api/v1/account/points-accounts"),
            (("GET",), "/api/v1/account/billing-records"),
            (("GET",), "/api/v1/account/notifications"),
            (("PATCH",), "/api/v1/account/notifications/{notification_id}"),
            (("GET",), "/api/v1/account/business-policies"),
            (("POST",), "/api/v1/account/recharge-orders"),
            (("GET",), "/api/v1/account/recharge-orders"),
            (("GET",), "/api/v1/account/recharge-orders/{order_id}"),
            (
                ("POST",),
                "/api/v1/account/recharge-orders/{order_id}/refund-requests",
            ),
        }
        assert expected.issubset(paths)

    def test_refund_returns_202(self) -> None:
        """`AC-21`：退款**只受理不出款**，所以是 202 不是 200。"""
        route = next(
            r for r in billing.router.routes
            if r.path.endswith("/refund-requests")
        )
        assert route.status_code == 202

    def test_create_order_returns_201(self) -> None:
        route = next(
            r for r in billing.router.routes
            if r.path == "/api/v1/account/recharge-orders"
            and "POST" in r.methods
        )
        assert route.status_code == 201


class TestScopeFromAuth:
    """**范围一律取自认证上下文，不信客户端**（`AC-04`）。"""

    def test_scope_reads_request_state(self) -> None:
        src = _code_of(billing.current_scope)
        assert re.search(r"getattr\(request\.state, .auth.", src)

    def test_no_tenant_from_query(self) -> None:
        """路由不得从 query 取 ``tenant_id``。

        接受 query 里的 tenant_id 就等于允许越权。
        """
        src = inspect.getsource(billing)
        # 查找 Query(...) 里带 tenant_id 的
        assert not re.search(
            r"tenant_id\s*:\s*str\s*=\s*Query", src
        ), "路由从 query 取 tenant_id"

    def test_no_tenant_from_body(self) -> None:
        """请求模型不得含 ``tenant_id`` 字段。"""
        for name, obj in vars(billing).items():
            if not (isinstance(obj, type) and issubclass(obj, BaseModel)):
                continue
            if not obj.__module__.startswith("sparkrise.modules.account.api"):
                continue
            fields = set(getattr(obj, "model_fields", {}))
            assert "tenant_id" not in fields, f"{name} 含 tenant_id 字段"

    def test_capability_checked(self) -> None:
        """能力校验读注入的 ``capabilities``，不按 UI 推断。"""
        src = _code_of(billing.Scope.require)
        assert "cap not in self.capabilities" in src
        assert "AUTH_SCOPE_MISSING" in src

    def test_account_manage_required_for_orders(self) -> None:
        """充值订单涉及资金，必须有 ``account_manage``。"""
        for fn in (
            billing.create_recharge_order,
            billing.list_recharge_orders,
            billing.get_recharge_order,
            billing.request_refund,
        ):
            src = _code_of(fn)
            assert re.search(r"scope\.require\(.account_manage.\)", src), fn.__name__


class TestResponseWhitelist:
    """**只返回白名单字段，不序列化 ORM/dict**（`03` §2 表头）。"""

    def test_all_responses_are_models(self) -> None:
        """每个路由都声明 ``response_model``。"""
        for r in billing.router.routes:
            assert getattr(r, "response_model", None) is not None, r.path

    def test_models_forbid_extra(self) -> None:
        """所有响应模型 ``extra="forbid"``——多出字段会报错而不是静默透传。"""
        for name, obj in vars(billing).items():
            if not (isinstance(obj, type) and issubclass(obj, BaseModel)):
                continue
            # **跳过 BaseModel 自身与外部导入的模型**，只看本模块定义的
            if obj is BaseModel:
                continue
            if not obj.__module__.startswith("sparkrise.modules.account.api"):
                continue
            cfg = getattr(obj, "model_config", {})
            assert cfg.get("extra") == "forbid", f"{name} 未 forbid extra"

    def test_no_raw_dict_response(self) -> None:
        """**不许直接 return dict**——那会把仓储的所有字段透给前端。"""
        src = _code_of(billing.list_billing_records)
        assert "return rows" not in src
        assert "BillingRecordView(" in src

    def test_points_view_has_no_internal_fields(self) -> None:
        """积分视图不得含内部字段。"""
        fields = set(billing.PointsAccountView.model_fields)
        forbidden = {"scope_snapshot", "idempotency_key", "request_hash"}
        assert not (fields & forbidden)

    def test_policy_summary_is_whitelisted(self) -> None:
        """`AC-15`：**只暴露公开摘要**，不返回供应商价格/内部参数。"""
        src = _code_of(billing.list_business_policies)
        assert "public_keys" in src
        assert re.search(r"points_per_action", src)
        # 不许整体透传 policy_body
        assert "summary=body" not in src


class TestMoneySafety:
    """资金相关接口的安全约束。"""

    def test_create_order_does_not_add_points(self) -> None:
        """`AC-19`：**创建订单不自行入点**。

        积分只在支付回调确认后增加。客户端不能凭一句话获得积分。
        """
        src = _code_of(billing.create_recharge_order)
        # 不得调用 settle / grant
        assert "settle" not in src
        assert "change_points" not in src

    def test_refund_marks_refunding_not_refunded(self) -> None:
        """`AC-21`：**只申请退款，不表示银行已出款**。

        标 ``refunding`` 而非 ``refunded``——真实出款由渠道回调驱动。
        """
        src = _code_of(billing.request_refund)
        assert "refunding" in src
        assert "refunded" not in src.replace("refunding", "")

    def test_refund_only_for_paid(self) -> None:
        """未支付订单不能申请退款。"""
        src = _code_of(billing.request_refund)
        assert re.search(r"status.\] != .paid.", src)

    def test_offer_snapshot_taken_at_creation(self) -> None:
        """订单必须记录下单时的价格快照——政策会变。"""
        src = _code_of(billing.create_recharge_order)
        assert "offer_snapshot=offer" in src


class TestIdempotency:
    def test_order_uses_idempotency_key(self) -> None:
        src = _code_of(billing.create_recharge_order)
        assert "creation_command_id=body.idempotency_key" in src

    def test_replay_returns_existing(self) -> None:
        src = _code_of(billing.create_recharge_order)
        assert re.search(r"if not created\[.created.\]", src)


class TestNotFoundHiding:
    def test_cross_user_returns_404(self) -> None:
        """跨用户访问通知返回 404，**不泄露存在性**。"""
        src = _code_of(billing.mark_notification_read)
        assert "NotFoundError" in src
        assert "不泄露存在性" in inspect.getsource(
            billing.mark_notification_read
        )

    def test_notification_scoped_to_account(self) -> None:
        src = _code_of(billing.mark_notification_read)
        assert "account_id = :a" in src


class TestScopeReadsRealAuthState:
    """**``current_scope`` 必须读真实的 ``AuthState`` 结构**（WL-159 修的真实缺陷）。

    `app/middleware/auth.py` 的 ``AuthState`` 只有
    ``session / actor / token / error``，**本身没有 ``tenant_id``**——
    ``tenant_id`` 在 ``actor.scope`` 里。

    初版写成 ``getattr(auth, "tenant_id")``，取到 ``None`` 后抛
    「会话缺少租户上下文」，**所有业务路由真实请求一律 401**。
    静态契约测试抓不到（它只检查源码里有没有 ``request.state.auth``），
    只有真构造一个 ``AuthState`` 调一次才能发现。
    """

    def test_real_auth_state_shape(self) -> None:
        """用真实 ``AuthState`` 跑一遍 ``current_scope``。"""
        from types import SimpleNamespace

        from sparkrise.app.middleware.auth import AuthState

        actor = SimpleNamespace(
            actor_id="acc_1",
            scope=SimpleNamespace(
                tenant_id="tnt_1", workspace_id="wsp_1", library_id="lib_1"
            ),
            capabilities=("account_manage", "data_view_export"),
        )
        state = AuthState(session=None, actor=actor, token="tok")
        request = SimpleNamespace(state=SimpleNamespace(auth=state))

        sc = billing.current_scope(request)
        assert sc.tenant_id == "tnt_1"
        assert sc.account_id == "acc_1"
        assert sc.workspace_id == "wsp_1"
        assert "account_manage" in sc.capabilities

    def test_missing_actor_raises_401(self) -> None:
        from types import SimpleNamespace

        from sparkrise.app.middleware.auth import AuthState
        from sparkrise.common.contracts.errors import UnauthenticatedError

        state = AuthState(session=None, actor=None, token=None)
        request = SimpleNamespace(state=SimpleNamespace(auth=state))
        with pytest.raises(UnauthenticatedError):
            billing.current_scope(request)

    def test_missing_tenant_raises_401(self) -> None:
        """平台域 actor 的 ``scope.tenant_id`` 可空，但客户业务路由必须有租户。"""
        from types import SimpleNamespace

        from sparkrise.app.middleware.auth import AuthState
        from sparkrise.common.contracts.errors import UnauthenticatedError

        actor = SimpleNamespace(
            actor_id="acc_1",
            scope=SimpleNamespace(
                tenant_id=None, workspace_id=None, library_id=None
            ),
            capabilities=(),
        )
        state = AuthState(session=None, actor=actor, token="tok")
        request = SimpleNamespace(state=SimpleNamespace(auth=state))
        with pytest.raises(UnauthenticatedError, match="租户"):
            billing.current_scope(request)


class TestCapabilityNamesInEnum:
    """路由用到的能力名**必须在 ``Capability`` 八项枚举内**。

    初版我写了 ``scope.require("points_view")``——枚举里没有这个值，
    运行时不报错（只是永远不通过），**等于一条永远拒绝的权限**。
    """

    def test_all_required_caps_exist(self) -> None:
        """用 **AST** 收集 ``scope.require(...)`` 的全部字符串实参。

        正则 ``require("([a-z_]+)")`` 只能匹配单参形式，
        ``require("a", "b")`` 会被漏检——而 ``require`` 是**多参交集**语义。
        这个疏漏由成员在实践中发现（WL-159），改用 AST 后两者都能覆盖。
        """
        from sparkrise.common.auth.capabilities import Capability

        tree = ast.parse(inspect.getsource(billing))
        used: set[str] = set()
        for node in ast.walk(tree):
            # 匹配 scope.require("x", "y") 形态
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            if not (
                isinstance(fn, ast.Attribute)
                and fn.attr == "require"
                and isinstance(fn.value, ast.Name)
                and fn.value.id == "scope"
            ):
                continue
            for arg in node.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    used.add(arg.value)

        assert used, "没找到任何能力校验"
        allowed = {c.value for c in Capability}
        unknown = used - allowed
        assert not unknown, f"路由用了枚举外的能力名: {unknown}；允许 {sorted(allowed)}"

    def test_eight_capabilities(self) -> None:
        from sparkrise.common.auth.capabilities import Capability

        assert len(list(Capability)) == 8


# ---------------------------------------------------------------------------
# AC-02 ~ AC-18：客户域 9 个接口（session_context / workspaces / quotes /
# invitations / credentials 五个文件）
# ---------------------------------------------------------------------------


def _all_account_routers():
    from sparkrise.modules.account.api.routes import (
        credentials,
        invitations,
        memberships,
        points_quotes,
        role_capabilities,
        session_context,
        workspaces,
    )

    return [
        session_context,
        workspaces,
        memberships,
        role_capabilities,
        points_quotes,
        invitations,
        credentials,
    ]


def _body_of(sent: list[dict]) -> str:
    """从 ASGI 消息序列里取响应体（``http.response.body``）。

    ``sent[0]`` 是 ``http.response.start``（**没有 body**），直接取会 KeyError。
    """
    for msg in sent:
        if msg.get("type") == "http.response.body":
            return (msg.get("body") or b"").decode("utf-8")
    raise AssertionError("没有收到 http.response.body 消息")


class TestCustomerContractPaths:
    """9 个接口按 `03` §2 / `31` §54-172 的路径与方法注册。"""

    def test_all_nine_paths_registered(self) -> None:
        paths: set[tuple[tuple[str, ...], str]] = set()
        for mod in _all_account_routers():
            for r in mod.router.routes:
                paths.add((tuple(sorted(r.methods)), r.path))

        expected = {
            (("GET",), "/api/v1/account/sessions/current"),
            (("DELETE",), "/api/v1/account/sessions/current"),
            (("GET",), "/api/v1/account/context"),
            (("POST",), "/api/v1/account/context-selections"),
            (("GET",), "/api/v1/account/tenants"),
            (("PATCH",), "/api/v1/account/workspaces/{workspace_id}"),
            (("POST",), "/api/v1/account/points-quotes"),
            (("POST",), "/api/v1/account/invitation-claims"),
            (("POST",), "/api/v1/account/password-changes"),
        }
        assert expected.issubset(paths), expected - paths

    def test_mounted_into_app(self) -> None:
        """路由必须真的挂进 ``build_router``——否则前端调用 404。

        （与 asset/insight/distribution 的契约测试同一做法。）
        """
        from sparkrise.app.routers import build_router

        mounted = {getattr(r, "path", "") for r in build_router().routes}
        for p in (
            "/api/v1/account/sessions/current",
            "/api/v1/account/context",
            "/api/v1/account/context-selections",
            "/api/v1/account/tenants",
            "/api/v1/account/workspaces/{workspace_id}",
            "/api/v1/account/points-quotes",
            "/api/v1/account/invitation-claims",
            "/api/v1/account/password-changes",
        ):
            assert p in mounted, p

    def test_every_route_has_response_model(self) -> None:
        for mod in _all_account_routers():
            for r in mod.router.routes:
                assert getattr(r, "response_model", None) is not None, (
                    f"{mod.__name__} {r.path}"
                )

    def test_all_models_forbid_extra(self) -> None:
        for mod in _all_account_routers():
            for name, obj in vars(mod).items():
                if not (isinstance(obj, type) and issubclass(obj, BaseModel)):
                    continue
                if obj is BaseModel:
                    continue
                if not obj.__module__.startswith("sparkrise.modules.account.api"):
                    continue
                cfg = getattr(obj, "model_config", {})
                assert cfg.get("extra") == "forbid", f"{mod.__name__}.{name}"


class TestSessionCurrent:
    """`AC-02` / `AC-03`。"""

    def test_no_internal_fields_in_session_view(self) -> None:
        """`AC-02`：无 JWT/API key/口令 hash。"""
        from sparkrise.modules.account.api.routes import session_context

        fields = set(session_context.CurrentSessionView.model_fields)
        fields |= set(session_context.SessionAccountView.model_fields)
        forbidden = {
            "password_hash",
            "token",
            "access_token",
            "jwt",
            "api_key",
            "credential_version",
            "session_token",
        }
        assert not (fields & forbidden), fields & forbidden

    def test_reads_auth_state_not_request_body(self) -> None:
        from sparkrise.modules.account.api.routes import session_context

        src = _code_of(session_context.get_current_session)
        assert "request.state" in src or "_authenticated_actor" in src
        # 不得把会话 token 放进响应
        assert "csrf_token=None" in src or "csrf_token" in src

    def test_delete_is_idempotent_no_404(self) -> None:
        """`AC-03`：幂等——没有 Cookie / 已过期也是 200 anonymous。"""
        from sparkrise.modules.account.api.routes import session_context

        src = _code_of(session_context.delete_current_session)
        assert "NotFoundError" not in src
        assert "'anonymous'" in src

    def test_delete_revokes_session_and_cookie(self) -> None:
        from sparkrise.modules.account.api.routes import session_context

        src = _code_of(session_context.delete_current_session)
        assert ".revoke(" in src
        assert "delete_cookie" in src

    def test_revoke_failure_is_not_faked(self) -> None:
        """撤销失败（Redis 不可用）必须报错，不能返回「已退出」。"""
        from sparkrise.modules.account.api.routes import session_context

        src = _code_of(session_context.delete_current_session)
        assert "DependencyUnavailableError" in src
        assert "try:" in src and "except Exception" in src


class TestContext:
    """`AC-04` / `AC-05`：能力与权限版本取自注入上下文。"""

    def test_capabilities_from_actor(self) -> None:
        """**不按 UI 推断**：直接取 ``scope.capabilities``。"""
        from sparkrise.modules.account.api.routes import session_context

        for fn in (session_context.get_context, session_context.select_context):
            src = _code_of(fn)
            assert "sorted(scope.capabilities)" in src, fn.__name__

    def test_permission_version_returned(self) -> None:
        """前端靠它判断「权限是否变了」。"""
        from sparkrise.modules.account.api.routes import session_context

        fields = set(session_context.AuthorizedContextView.model_fields)
        assert "permission_version" in fields
        src = _code_of(session_context.get_context)
        assert "membership.permission_version" in src

    def test_selection_is_not_grant(self) -> None:
        """`AC-05` 只是「选择」：不写任何授权表、不发能力。"""
        from sparkrise.modules.account.api.routes import session_context

        src = inspect.getsource(session_context)
        assert "MembershipScopeRepository" not in src
        assert not re.search(r"\.grant\(", src), "选择接口不得写授权"
        sel = _code_of(session_context.select_context)
        # 能力仍是当前会话那一份
        assert "sorted(scope.capabilities)" in sel

    def test_selection_rechecks_membership(self) -> None:
        """逐层授权：先核成员关系，再核工作空间。"""
        from sparkrise.modules.account.api.routes import session_context

        src = _code_of(session_context.select_context)
        assert "get_membership" in src
        assert "AUTH_SCOPE_MISSING" in src
        assert "ws_repo.get(" in src or "workspace_id=body.workspace_id" in src

    def test_available_contexts_returned(self) -> None:
        """`03` §2：还要返回「可选上下文」。"""
        from sparkrise.modules.account.api.routes import session_context

        fields = set(session_context.ContextSelectionResult.model_fields)
        assert {"available", "tenant_id", "capabilities"} <= fields


class TestTenants:
    """`AC-06`：客户不能建租户。"""

    def test_get_only_no_post(self) -> None:
        from sparkrise.modules.account.api.routes import session_context

        methods = {m for r in session_context.router.routes for m in r.methods}
        assert "POST" not in methods or all(
            not r.path.endswith("/tenants") or "POST" not in r.methods
            for r in session_context.router.routes
        )

    def test_only_active_memberships(self) -> None:
        from sparkrise.modules.account.api.routes import session_context

        src = _code_of(session_context.list_my_tenants)
        assert "list_memberships" in src
        assert '"active"' in src or "'active'" in src.replace('"', "'")
        # 租户停用不返回
        assert "tenant.status.value" in src


class TestWorkspacesPatch:
    """`AC-08`：If-Match 必带；停用不级联删。"""

    def test_if_match_required_428(self) -> None:
        from sparkrise.modules.account.api.routes import workspaces

        src = _code_of(workspaces.patch_workspace)
        assert "if_match_revision" in src
        body = inspect.getsource(workspaces._if_match_revision)
        assert "428" in body

    def test_no_cascade_delete(self) -> None:
        """停用只改本行——**不删业务/账本**。"""
        from sparkrise.modules.account.api.routes import workspaces

        src = inspect.getsource(workspaces)
        assert "DELETE FROM" not in src.upper()
        patch_src = _code_of(workspaces.patch_workspace)
        assert "repo.patch(" in patch_src

    def test_requires_account_manage(self) -> None:
        from sparkrise.modules.account.api.routes import workspaces

        assert re.search(
            r"scope\.require\(.account_manage.\)",
            _code_of(workspaces.patch_workspace),
        )


class TestPointsQuote:
    """`AC-12`：未配置动作拒绝，**不猜免费**。"""

    def test_missing_policy_returns_e0011(self) -> None:
        from sparkrise.modules.account.api.routes import points_quotes

        src = _code_of(points_quotes.create_points_quote)
        assert "PolicyNotConfiguredError" in src
        assert "POLICY_MISSING" in src
        # 两处：策略缺失 + 动作缺失
        assert src.count("PolicyNotConfiguredError") >= 2

    def test_never_returns_zero_cost(self) -> None:
        """不许「猜 0 点」——那会让付费动作免费跑。

        唯一例外是 ``SPARKRISE_POINTS_ENABLED=false``（点数功能关闭）时的
        显式 0 点分支：它必须由 ``points_enabled()`` 判定门控，而不是缺省回落。
        """
        from sparkrise.modules.account.api.routes import points_quotes

        src = inspect.getsource(points_quotes)
        assert not re.search(r"or\s+0\s*#.*默认", src)
        # 价格只能来自策略体
        assert 'entry.get("cost_points")' in src
        # 0 点只允许出现在「点数功能已关闭」分支内：函数体里 ``if not points_enabled()``
        # 判定后的分支才写 ``cost_points=0``（docstring 里的说明文字不算代码）
        fn_src = inspect.getsource(points_quotes.create_points_quote)
        assert "if not points_enabled():" in fn_src
        after_gate = fn_src.split("if not points_enabled():", 1)[1]
        assert "cost_points=0," in after_gate
        # 判定分支之前（策略解析段）不许出现 zero 赋值
        assert "cost_points=0" not in fn_src.split("if not points_enabled():", 1)[0].split('"""')[-1]

    def test_cost_not_from_client(self) -> None:
        """金额不可由客户赋值（`31` §279）。"""
        from sparkrise.modules.account.api.routes import points_quotes

        fields = set(points_quotes.PointsQuoteRequest.model_fields)
        assert "cost_points" not in fields
        assert "pricing_policy_id" not in fields

    def test_signature_binds_actor_and_scope(self) -> None:
        from sparkrise.modules.account.api.routes import points_quotes

        src = inspect.getsource(points_quotes._sign_quote)
        assert "hmac" in src
        quote_src = _code_of(points_quotes.create_points_quote)
        for key in ("'actor_id'", "'tenant_id'", "'workspace_id'", "'input_hash'"):
            assert key in quote_src, key

    def test_expires_at_present(self) -> None:
        from sparkrise.modules.account.api.routes import points_quotes

        assert "expires_at" in points_quotes.QuoteView.model_fields
        assert "signature" in points_quotes.QuoteView.model_fields


class TestInvitationClaim:
    """`AC-17`：新账号同事务；既有账号先登录；不自动开付费权益。"""

    def test_existing_account_requires_login(self) -> None:
        from sparkrise.modules.account.api.routes import invitations

        src = _code_of(invitations.claim_invitation)
        assert "requires_login" in src
        assert "AcceptOutcome" in src or "accept_invitation" in src

    def test_new_account_hashes_password(self) -> None:
        """口令只以哈希落库（明文不进 DB、不进日志）。"""
        from sparkrise.modules.account.api.routes import invitations

        src = _code_of(invitations.claim_invitation)
        assert "hash_password" in src
        assert "create_account" in src
        assert "create_membership" in src
        assert "consume" in src
        # 同一个 session_scope 内完成 = 同事务
        assert src.count("async with session_scope(") == 1

    def test_no_paid_entitlement_grant(self) -> None:
        """不自动开付费权益：不建积分账户、不发点。"""
        from sparkrise.modules.account.api.routes import invitations

        src = inspect.getsource(invitations)
        assert "PointsAccountRepository" not in src
        assert "BillingRecordRepository" not in src
        assert "reserve_points" not in src

    def test_returns_no_password(self) -> None:
        from sparkrise.modules.account.api.routes import invitations

        fields = set(invitations.InvitationClaimResult.model_fields)
        assert not ({"password", "password_hash", "new_password"} & fields)
        # token 也不回显
        assert "token" not in fields

    def test_claim_path_is_public_for_new_accounts(self) -> None:
        """新用户没有会话——领取路径必须是 pre-auth。

        **断言「行为」而不是某份清单的字面量**：白名单正在合并为单一来源
        （`auth-cleanup` 的 `public_paths.py`），而历史上它曾有三份且只有一份
        生效——把 `/api/v1/account/invitation-claims` 加到 `auth.py` 那份死代码
        里，线上 AC-17 仍然 401。所以这里断言**实际挂载的守卫判定的结果**。
        """
        from pathlib import Path

        from sparkrise.app.middleware.auth_guard import _is_public

        assert _is_public("/api/v1/account/invitation-claims") is True
        # 不能顺手把整个 account 前缀放开：其余客户接口仍须认证
        assert _is_public("/api/v1/account/context") is False
        assert _is_public("/api/v1/account/points-quotes") is False
        assert _is_public("/api/v1/account/tenants") is False

        main_src = (
            Path(__file__).resolve().parents[2]
            / "src" / "sparkrise" / "app" / "main.py"
        ).read_text(encoding="utf-8")
        assert "AuthGuard" in main_src, (
            "挂载的中间件变了——请确认白名单加在了真正生效的那一份上"
        )


class TestPasswordChange:
    """`AC-18`：递增 credential_version、撤旧会话、Redis 故障不伪造成功。"""

    def test_order_of_operations(self) -> None:
        """校验旧口令 → 递增版本 → 撤会话 → 轮换。"""
        from sparkrise.modules.account.api.routes import credentials

        src = _code_of(credentials.change_password)
        i_verify = src.index("verify_password")
        i_change = src.index("change_password")
        i_revoke = src.index("revoke_all_for_account")
        i_issue = src.index(".issue(")
        assert i_verify < i_change < i_revoke < i_issue

    def test_old_password_checked(self) -> None:
        from sparkrise.modules.account.api.routes import credentials

        src = _code_of(credentials.change_password)
        assert "旧口令" in inspect.getsource(credentials.change_password)
        assert "verify_password" in src

    def test_redis_failure_is_honest(self) -> None:
        """Redis 故障：回 ``anonymous`` + notice，**不伪造保持登录**。"""
        from sparkrise.modules.account.api.routes import credentials

        src = _code_of(credentials.change_password)
        assert "PARTIAL_SUCCESS_NOTICE" in src
        assert "authenticated=False" in src
        assert "delete_cookie" in src
        assert "请重新登录" in credentials.PARTIAL_SUCCESS_NOTICE

    def test_rotates_session_with_csrf(self) -> None:
        from sparkrise.modules.account.api.routes import credentials

        src = _code_of(credentials.change_password)
        assert "set_cookie" in src
        assert "csrf_token=issued.csrf_token" in src

    def test_credential_version_incremented_by_repo(self) -> None:
        import inspect as _inspect

        from sparkrise.modules.account.infrastructure.persistence.repositories import (
            AccountRepository,
        )

        body = _inspect.getsource(AccountRepository.change_password)
        assert "credential_version = credential_version + 1" in body
        assert "revision = :rev" in body


class TestRealmHeaderGuard:
    """Nginx 注入的 ``X-Realm`` 与路径 realm 不一致 → 403（21 §3）。"""

    async def test_mismatched_header_rejected(self) -> None:
        import json

        from sparkrise.app.middleware.auth_guard import AuthGuardMiddleware

        called = {"app": False}

        async def _app(scope, receive, send):  # noqa: ANN001
            called["app"] = True

        mw = AuthGuardMiddleware(_app)
        sent: list[dict] = []

        async def _send(msg: dict) -> None:
            sent.append(msg)

        scope = {
            "type": "http",
            "method": "GET",
            "path": "/admin-api/v1/operations",
            "headers": [(b"x-realm", b"customer")],
            "state": {},
        }
        await mw(scope, None, _send)
        assert called["app"] is False
        assert sent[0]["status"] == 403
        body = json.loads(_body_of(sent))
        assert body["code"] == "E0003"
        assert body["data"]["reason"] == "AUTH_REALM_MISMATCH"

    async def test_matching_header_passes_through(self) -> None:
        from sparkrise.app.middleware.auth_guard import AuthGuardMiddleware

        called = {"app": False}

        async def _app(scope, receive, send):  # noqa: ANN001
            called["app"] = True

        mw = AuthGuardMiddleware(_app)
        sent: list[dict] = []

        async def _send(msg: dict) -> None:
            sent.append(msg)

        scope = {
            "type": "http",
            "method": "GET",
            "path": "/admin-api/v1/operations",
            "headers": [(b"x-realm", b"console")],
            "state": {},
        }
        await mw(scope, None, _send)
        assert called["app"] is True

    async def test_missing_header_not_rejected(self) -> None:
        """直连/测试环境无 Nginx 时没有头：不做拒绝（仅一致性交叉校验）。"""
        from sparkrise.app.middleware.auth_guard import AuthGuardMiddleware

        called = {"app": False}

        async def _app(scope, receive, send):  # noqa: ANN001
            called["app"] = True

        mw = AuthGuardMiddleware(_app)
        sent: list[dict] = []

        async def _send(msg: dict) -> None:
            sent.append(msg)

        scope = {
            "type": "http",
            "method": "GET",
            "path": "/admin-api/v1/operations",
            "headers": [],
            "state": {},
        }
        await mw(scope, None, _send)
        assert called["app"] is True


class TestAuthGuardErrorEnvelope:
    """`AuthGuardMiddleware` 的错误信封必须能构造出来。

    真实缺陷：``_send_error`` 早期写 ``data=ErrorData(reason=reason) if reason
    else None``，而 ``ErrorEnvelope.data`` 是非可空字段。于是「认证服务未就绪」
    这条 503 分支（``reason=None``）会抛 pydantic ``ValidationError``，
    在中间件里无人捕获 → **每个受保护请求变成 500**，fail-closed 的语义
    （明确报 503 让前端提示重试）反而丢了。
    """

    async def test_503_without_reason_is_valid_envelope(self) -> None:
        import json

        from sparkrise.app.middleware.auth_guard import _send_error
        from sparkrise.common.contracts.errors import ErrorCode

        sent: list[dict] = []

        async def _send(message: dict) -> None:
            sent.append(message)

        scope = {
            "type": "http",
            "path": "/api/v1/account/context",
            "headers": [],
            "state": {},
        }
        await _send_error(
            scope, _send, 503, "认证服务未就绪", ErrorCode.DEPENDENCY_UNAVAILABLE
        )

        assert sent[0]["status"] == 503
        body = json.loads(_body_of(sent))
        assert body["code"] == "E0007"
        # ``reason`` 缺省时不得出现 ``data.reason: null`` 噪音
        assert "reason" not in body.get("data", {})

    async def test_401_with_reason_keeps_reason(self) -> None:
        import json

        from sparkrise.app.middleware.auth_guard import _send_error
        from sparkrise.common.contracts.errors import ErrorCode, ReasonCode

        sent: list[dict] = []

        async def _send(message: dict) -> None:
            sent.append(message)

        scope = {"type": "http", "path": "/x", "headers": [], "state": {}}
        await _send_error(
            scope, _send, 401, "请先登录", ErrorCode.UNAUTHENTICATED,
            ReasonCode.AUTH_SESSION_EXPIRED,
        )

        body = json.loads(_body_of(sent))
        assert body["code"] == "E0002"
        assert body["data"]["reason"] == "AUTH_SESSION_EXPIRED"



class TestLoginNonce:
    """AC-01 登录 nonce **必须真校验**（`03` §1、`31` §53/§411）。

    早期实现只在 ``LoginRequest`` 里声明 ``nonce``，全文件再未出现——
    等于把防重放降级成「客户端自觉」。这里锁住三条不变量：
    一次性、TTL、Redis 不可用时 fail-closed。
    """

    @staticmethod
    def _fake_redis() -> object:
        class _Fake:
            def __init__(self) -> None:
                self.store: dict[str, str] = {}
                self.calls: list[tuple] = []

            async def set(self, k, v, nx=False, ex=None):  # noqa: ANN001
                self.calls.append((k, v, nx, ex))
                if nx and k in self.store:
                    return None
                self.store[k] = v
                return True

        return _Fake()

    def _store(self, redis: object):
        from sparkrise.common.config.settings import Environment
        from sparkrise.modules.account.api.routes.auth import LoginNonceStore

        return LoginNonceStore(redis, Environment.DEV)

    @pytest.mark.asyncio
    async def test_first_use_allowed(self) -> None:
        redis = self._fake_redis()
        await self._store(redis).consume("nonce-aaaaaaaa")

    @pytest.mark.asyncio
    async def test_replay_rejected(self) -> None:
        from sparkrise.common.contracts.errors import UnauthenticatedError

        redis = self._fake_redis()
        store = self._store(redis)
        await store.consume("nonce-aaaaaaaa")
        with pytest.raises(UnauthenticatedError) as ei:
            await store.consume("nonce-aaaaaaaa")
        assert ei.value.data.reason.value == "AUTH_CSRF_INVALID"

    @pytest.mark.asyncio
    async def test_ttl_is_ten_minutes(self) -> None:
        redis = self._fake_redis()
        await self._store(redis).consume("nonce-aaaaaaaa")
        assert redis.calls[0][3] == 600
        assert redis.calls[0][2] is True  # NX：只有不存在才写入

    @pytest.mark.asyncio
    async def test_key_is_hashed_not_plaintext(self) -> None:
        """nonce 是凭据类数据，不落 Redis key 明文。"""
        redis = self._fake_redis()
        await self._store(redis).consume("nonce-supersecret")
        assert "nonce-supersecret" not in redis.calls[0][0]

    @pytest.mark.asyncio
    async def test_redis_missing_fails_closed(self) -> None:
        from sparkrise.common.contracts.errors import DependencyUnavailableError

        with pytest.raises(DependencyUnavailableError):
            await self._store(None).consume("nonce-aaaaaaaa")

    def test_login_actually_consumes_nonce(self) -> None:
        """``login`` 必须真的调用 consume，而不是只声明字段。"""
        from sparkrise.modules.account.api.routes import auth

        src = inspect.getsource(auth.login)
        assert "nonce_store.consume(" in src
        assert "body.nonce" in src

    def test_consume_before_password_check(self) -> None:
        """先消费再验口令：一次 nonce 只能配一次口令校验。"""
        from sparkrise.modules.account.api.routes import auth

        src = inspect.getsource(auth.login)
        assert src.index("nonce_store.consume(") < src.index("verify_password")


class TestPreauthChallenge:
    """``GET /api/v1/account/sessions``：契约 `03` §1 / `31` §52 的 preauth 挑战。

    这个端点存在的唯一理由：**nonce 必须由服务端签发**，否则服务端无从
    判断「这串 nonce 是我发的，还是攻击者现编的」，防重放就退化成
    「防止同一个包重放两次」。
    """

    class _Redis:
        """最小 Redis 替身：set / get / getdel / delete。"""

        def __init__(self) -> None:
            self.store: dict[str, Any] = {}

        async def set(self, k, v, nx=False, ex=None):  # noqa: ANN001, ARG002
            if nx and k in self.store:
                return None
            self.store[k] = v
            return True

        async def get(self, k):  # noqa: ANN001
            return self.store.get(k)

        async def getdel(self, k):  # noqa: ANN001
            # 原子「取出并删除」——重放必然拿到 None
            return self.store.pop(k, None)

        async def delete(self, k):  # noqa: ANN001
            self.store.pop(k, None)
            return 1

    def _store(self, redis: object):
        from sparkrise.common.config.settings import Environment
        from sparkrise.modules.account.api.routes.auth import LoginNonceStore

        return LoginNonceStore(redis, Environment.DEV)

    def _app(self, redis: object):
        from types import SimpleNamespace

        from fastapi import FastAPI

        from sparkrise.common.config.settings import Environment
        from sparkrise.modules.account.api.routes import auth

        app = FastAPI()
        app.include_router(auth.preauth_router)
        app.state.sr = SimpleNamespace(
            cache=redis,
            settings=SimpleNamespace(environment=Environment.DEV),
        )
        return app

    async def test_unauthenticated_get_returns_challenge(self) -> None:
        """验收 1：未登录 GET → 200 + {nonce, csrf_token, expires_at}。"""
        import httpx

        redis = self._Redis()
        transport = httpx.ASGITransport(app=self._app(redis))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            r = await c.get("/api/v1/account/sessions")
        assert r.status_code == 200, r.text
        body = r.json()
        # 只允许这三件套：多一个字段就是多一个泄露面
        assert set(body) == {"nonce", "csrf_token", "expires_at"}
        assert body["nonce"].startswith("srp_")
        assert len(body["nonce"]) >= 32

    async def test_nonce_is_stored_server_side(self) -> None:
        import httpx

        redis = self._Redis()
        transport = httpx.ASGITransport(app=self._app(redis))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            body = (await c.get("/api/v1/account/sessions")).json()
        # 服务端必须留下凭证，否则「签发」就是假的
        assert len(redis.store) == 1
        stored = next(iter(redis.store.values()))
        assert stored == body["csrf_token"]

    async def test_access_token_reuse_rejected(self) -> None:
        """验收 3：同一个 nonce 再用一次 → 401。

        实现基础是 ``GETDEL``：第一次取出并删除，第二次必然拿到 None。
        """
        from sparkrise.common.contracts.errors import UnauthenticatedError

        redis = self._Redis()
        store = self._store(redis)
        issued = await store.issue()
        assert await store.consume(issued["nonce"], issued["csrf_token"]) is True
        with pytest.raises(UnauthenticatedError) as ei:
            await store.consume(issued["nonce"], issued["csrf_token"])
        assert ei.value.data.reason.value == "AUTH_CSRF_INVALID"

    async def test_forged_prefixed_nonce_rejected(self) -> None:
        """没签发过的 ``srp_`` nonce 一律拒——这就是「客户端编不出来」的那半。"""
        from sparkrise.common.contracts.errors import UnauthenticatedError

        with pytest.raises(UnauthenticatedError):
            await self._store(self._Redis()).consume("srp_" + "x" * 40)

    async def test_preauth_csrf_mismatch_rejected(self) -> None:
        from sparkrise.common.contracts.errors import UnauthenticatedError

        store = self._store(self._Redis())
        issued = await store.issue()
        with pytest.raises(UnauthenticatedError):
            await store.consume(issued["nonce"], "wrong-csrf")

    async def test_client_generated_nonce_still_works(self) -> None:
        """验收 4：自编 nonce 仍能成功（兼容），但返回 False 让路由记日志。"""
        store = self._store(self._Redis())
        assert await store.consume("client-made-nonce-123") is False

    async def test_client_nonce_is_single_use(self) -> None:
        from sparkrise.common.contracts.errors import UnauthenticatedError

        store = self._store(self._Redis())
        await store.consume("client-made-nonce-123")
        with pytest.raises(UnauthenticatedError):
            await store.consume("client-made-nonce-123")

    def test_challenge_ttl_shorter_than_consume_window(self) -> None:
        """挑战有效期（5 分钟）必须短于消费窗口，否则票据能躺太久。"""
        from sparkrise.modules.account.api.routes.auth import LoginNonceStore

        assert LoginNonceStore.ISSUE_TTL_SECONDS < LoginNonceStore.TTL_SECONDS

    def test_public_exact_does_not_open_sibling_paths(self) -> None:
        """``/sessions`` 精确放行，**不能**把 ``/sessions/current`` 一起放开。"""
        from sparkrise.app.middleware.auth_guard import _is_public

        assert _is_public("/api/v1/account/sessions") is True
        assert _is_public("/api/v1/account/sessions/current") is False


class TestSessionAccountName:
    """AC-02 现在带 account_name，刷新后顶栏显示登录账号名而不是 account_id。"""

    def test_session_account_view_has_account_name_optional(self) -> None:
        from sparkrise.modules.account.api.routes import session_context

        fields = session_context.SessionAccountView.model_fields
        assert "account_name" in fields
        assert fields["account_name"].is_required() is False
