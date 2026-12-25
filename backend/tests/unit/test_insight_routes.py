"""insight 路由契约测试（IN-01 ~ IN-08）。

断言的是**错了不会报错、只会悄悄出错**的那些约束：
范围是否来自认证上下文、响应是否白名单、异步语义是否被说成同步成功、
行错误里有没有把原始行带出来。

真库端到端由 `insight` 仓储测试 + 后续 E2E 覆盖，这里只锁契约。
"""

from __future__ import annotations

import ast
import inspect
import re
import textwrap

import pytest
from pydantic import BaseModel

from sparkrise.modules.insight.api.routes import deps, metrics, reports


def _code_of(fn) -> str:
    """取函数体源码（去掉 docstring），便于断言「实际执行了什么」。"""
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    node = tree.body[0]
    body = node.body
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(getattr(body[0], "value", None), ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    return "\n".join(ast.unparse(n) for n in body)


def _module_models(module) -> dict[str, type[BaseModel]]:
    out = {}
    for name, obj in vars(module).items():
        if isinstance(obj, type) and issubclass(obj, BaseModel) and obj is not BaseModel:
            if obj.__module__.startswith("sparkrise.modules.insight.api"):
                out[name] = obj
    return out


# ---------------------------------------------------------------------------
# 路由与 `03` §2 一致
# ---------------------------------------------------------------------------


class TestRoutesRegistered:
    def test_expected_paths(self) -> None:
        paths = {
            (tuple(r.methods), r.path)
            for r in list(metrics.router.routes) + list(reports.router.routes)
        }
        expected = {
            (("POST",), "/api/v1/insight/metric-imports"),
            (("GET",), "/api/v1/insight/metric-imports/{import_id}/row-errors"),
            (("POST",), "/api/v1/insight/metric-sync-requests"),
            (("GET",), "/api/v1/insight/metric-observations"),
            (("POST",), "/api/v1/insight/report-requests"),
            (("GET",), "/api/v1/insight/reports/{report_id}"),
            (
                ("POST",),
                "/api/v1/insight/suggestions/{suggestion_id}/application-requests",
            ),
            (("POST",), "/api/v1/insight/events"),
        }
        assert expected.issubset(paths)
        assert len(expected) == 8

    def test_registered_in_app_router(self) -> None:
        """必须挂进主 router，否则 404。"""
        from sparkrise.app.routers import build_router

        paths = {r.path for r in build_router().routes}
        assert "/api/v1/insight/metric-imports" in paths
        assert "/api/v1/insight/events" in paths

    def test_async_writes_are_202(self) -> None:
        """IN-01/03/05/07 都是长任务/跨域命令：202 而不是 200/201。"""
        async_paths = {
            "/api/v1/insight/metric-imports",
            "/api/v1/insight/metric-sync-requests",
            "/api/v1/insight/report-requests",
            "/api/v1/insight/suggestions/{suggestion_id}/application-requests",
        }
        seen = set()
        for route in metrics.router.routes + reports.router.routes:
            if route.path in async_paths:
                assert route.status_code == 202, route.path
                seen.add(route.path)
        assert seen == async_paths

    def test_event_only_is_201(self) -> None:
        route = next(r for r in reports.router.routes if r.path.endswith("/events"))
        assert route.status_code == 201


# ---------------------------------------------------------------------------
# 范围只来自认证上下文
# ---------------------------------------------------------------------------


class TestScopeFromAuth:
    def test_scope_reads_actor(self) -> None:
        """`AC-04`：读 middleware 核验后的 actor，不读客户端。"""
        src = _code_of(deps.current_scope)
        assert re.search(r"getattr\(auth, .actor.", src)
        assert re.search(r"getattr\(actor, .scope.", src)

    def test_no_tenant_from_query(self) -> None:
        for module in (metrics, reports):
            src = inspect.getsource(module)
            assert not re.search(r"tenant_id\s*:\s*str\s*=\s*Query", src), module.__name__

    def test_no_tenant_in_request_models(self) -> None:
        """请求/响应模型都不得含 tenant_id / account_id 字段。"""
        for module in (metrics, reports):
            for name, model in _module_models(module).items():
                fields = set(model.model_fields)
                assert "tenant_id" not in fields, f"{module.__name__}.{name}"
        # IN-08：服务端绑定账号，客户端不许自报
        assert "account_id" not in set(reports.EventRequest.model_fields)

    def test_capability_checked(self) -> None:
        src = _code_of(deps.Scope.require)
        assert "cap not in self.capabilities" in src or "c not in self.capabilities" in src
        assert "AUTH_SCOPE_MISSING" in src

    def test_paid_actions_need_both_caps(self) -> None:
        """`03` §2：IN-01/03/05 要 data_view_export + plan_manage（viewer 只读）。"""
        for fn in (
            metrics.create_metric_import,
            metrics.create_metric_sync,
            reports.create_report_request,
            reports.request_suggestion_application,
        ):
            src = _code_of(fn)
            assert re.search(
                r'scope\.require\(\s*.data_view_export.\s*,\s*.plan_manage.', src
            ), fn.__name__


# ---------------------------------------------------------------------------
# 只回白名单字段
# ---------------------------------------------------------------------------


class TestResponseWhitelist:
    def test_all_routes_have_response_model(self) -> None:
        for route in metrics.router.routes + reports.router.routes:
            assert getattr(route, "response_model", None) is not None, route.path

    def test_models_forbid_extra(self) -> None:
        for module in (metrics, reports):
            for name, model in _module_models(module).items():
                cfg = getattr(model, "model_config", {})
                assert cfg.get("extra") == "forbid", f"{module.__name__}.{name}"

    def test_no_raw_repo_row_returned(self) -> None:
        src = _code_of(metrics.list_metric_observations)
        assert "return rows" not in src
        assert "ObservationView(" in src

    def test_row_error_view_has_no_raw_row(self) -> None:
        """IN-02：只回 safe_detail，**绝不回原始行**（可能含 PII）。"""
        fields = set(metrics.RowErrorView.model_fields)
        assert "source_row" not in fields
        assert "source_row_hash" not in fields
        assert "safe_detail" in fields
        src = _code_of(metrics.list_import_row_errors)
        assert "safe_detail" in src
        assert not re.search(r"source_row\s*=", src)

    def test_import_view_has_no_error_msg(self) -> None:
        """导入错误摘要可能夹带数据片段，不回给前端。"""
        assert "error_msg" not in set(metrics.ImportView.model_fields)

    def test_report_view_no_snapshot_dump(self) -> None:
        """IN-06 只回摘要与 data_hash，不回整份快照。"""
        fields = set(reports.ReportView.model_fields)
        assert "data_hash" in fields
        assert "data_snapshot" not in fields


# ---------------------------------------------------------------------------
# 异步 + 幂等 + 去重
# ---------------------------------------------------------------------------


class TestImportSemantics:
    def test_import_hash_dedup(self) -> None:
        """IN-01：同 hash 复用原批次，不新建。"""
        src = _code_of(metrics.create_metric_import)
        assert "find_existing" in src
        assert "deduplicated=True" in src
        assert "response.status_code = 200" in src

    def test_correction_mode_allows_reimport(self) -> None:
        """同 hash 异意图必须显式 correction——否则指标翻倍。"""
        src = _code_of(metrics.create_metric_import)
        assert re.search(r'body\.mode != .correction.', src)

    def test_import_starts_run(self) -> None:
        """批次记录要求 workflow_run_id 非空，路由必须建 run。"""
        src = _code_of(metrics.create_metric_import)
        assert "start_run(" in src
        assert "workflow_run_id=run_id" in src

    def test_idempotency_key_required(self) -> None:
        for fn in (
            metrics.create_metric_import,
            metrics.create_metric_sync,
            reports.create_report_request,
            reports.request_suggestion_application,
        ):
            src = _code_of(fn)
            assert "_command_id(" in src, fn.__name__


class TestSyncWindow:
    def test_window_order_rejected(self) -> None:
        """IN-03：窗口反了要 400，不能静默拉空集。"""
        src = _code_of(metrics.create_metric_sync)
        assert re.search(r"if we <= ws", src)
        assert "window_end 必须晚于 window_start" in src


class TestApplyNotClaimed:
    def test_apply_does_not_mark_applied(self) -> None:
        """IN-07：plan 未确认前不许报「已应用」；路由只置 applying。"""
        src = _code_of(reports.request_suggestion_application)
        assert "applied=False" in src
        assert "mark_applied" not in src
        assert "mark_applying" in src, "路由必须把 suggestion CAS 置 applying"
        assert "OutboxRepository" not in src
        assert "destination=" not in src, "不再写 destination=plan 的不可路由 outbox"

    def test_apply_checks_revision(self) -> None:
        """If-Match 仅在提供时按建议 revision 校验，不符 409 E0009。"""
        src = _code_of(reports.request_suggestion_application)
        assert "if_match" in src
        assert "REVISION_CONFLICT" in src
        assert "RevisionMismatchError" in src

    def test_apply_prechecks_via_port_before_creating_run(self) -> None:
        """预检必须在建 run 之前（失败不建 run）；节点取建议行真实值。"""
        src = _code_of(reports.request_suggestion_application)
        assert "precheck_apply(" in src
        assert src.index("precheck_apply(") < src.index("runs.start(")
        helper_src = _code_of(reports._raise_for_precheck_failure)
        assert "SUCCESS_OUTCOMES" in helper_src
        assert "data_view_export" in src and "plan_manage" in src
        # 不得把 scope.library_id 当 business_node_id（:484/:509 回归）
        assert "business_node_id=scope.library_id" not in src
        assert "str(row['business_node_id'])" in src or 'str(row["business_node_id"])' in src
        assert "in07_apply_enabled" in src


class TestApplyRequestContract:
    """`31:149`：请求 DTO 仅 target_plan_id / target_plan_revision / confirmed。"""

    def test_fields_are_exact(self) -> None:
        assert set(reports.ApplyRequest.model_fields) == {
            "target_plan_id",
            "target_plan_revision",
            "confirmed",
        }

    @pytest.mark.parametrize(
        "extra",
        [
            {"command_id": "cmd-1"},
            {"reason": "想应用"},
            {"expected_plan_revision": 3},
        ],
    )
    def test_extra_body_fields_rejected(self, extra: dict) -> None:
        with pytest.raises(Exception):  # pydantic ValidationError → FastAPI 422 E0001
            reports.ApplyRequest(
                target_plan_id="pln_1", target_plan_revision=3, confirmed=True, **extra
            )

    @pytest.mark.parametrize(
        "missing",
        [
            {"target_plan_id": "pln_1", "target_plan_revision": 3},
            {"target_plan_revision": 3, "confirmed": True},
            {"target_plan_id": "pln_1", "confirmed": True},
        ],
    )
    def test_missing_fields_rejected(self, missing: dict) -> None:
        with pytest.raises(Exception):
            reports.ApplyRequest(**missing)

    @pytest.mark.parametrize(
        "raw",
        [0, -1, "0", "-1", "0123", "1.5", "1e3", " 1x", True, 1.5, None],
    )
    def test_plan_revision_must_be_positive_decimal(self, raw) -> None:
        with pytest.raises(Exception):
            reports.ApplyRequest(
                target_plan_id="pln_1", target_plan_revision=raw, confirmed=True
            )

    def test_plan_revision_accepts_int_and_decimal_string(self) -> None:
        assert (
            reports.ApplyRequest(
                target_plan_id="pln_1", target_plan_revision="3", confirmed=True
            ).target_plan_revision
            == 3
        )
        assert (
            reports.ApplyRequest(
                target_plan_id="pln_1", target_plan_revision=3, confirmed=True
            ).target_plan_revision
            == 3
        )
        big = "9007199254740993"
        assert (
            reports.ApplyRequest(
                target_plan_id="pln_1", target_plan_revision=big, confirmed=True
            ).target_plan_revision
            == int(big)
        )

    @pytest.mark.parametrize("raw", [None, "true", 1, 0])
    def test_confirmed_must_be_strict_bool(self, raw) -> None:
        """非布尔值（1/0/"true"）→ 模型层 422；``False`` 由路由 422 E0001 拒绝。"""
        with pytest.raises(Exception):
            reports.ApplyRequest(
                target_plan_id="pln_1", target_plan_revision=3, confirmed=raw
            )

    def test_missing_or_false_confirmed_is_422_e0001(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """路由层：``confirmed is not True`` → ValidationError E0001 / 422。"""
        from types import SimpleNamespace

        from sparkrise.common.contracts.errors import ErrorCode, ValidationError

        def _req():
            actor = SimpleNamespace(
                actor_id="acc_1",
                scope=SimpleNamespace(
                    tenant_id="t1", workspace_id="w1", library_id="lib1"
                ),
                capabilities=("data_view_export", "plan_manage"),
            )
            return SimpleNamespace(
                state=SimpleNamespace(auth=SimpleNamespace(actor=actor)),
                app=SimpleNamespace(state=SimpleNamespace(sr=None)),
            )

        # 绕过模型校验构造 confirmed=False（模拟旧客户端/绕过路径）
        body = reports.ApplyRequest.model_construct(
            target_plan_id="pln_1",
            target_plan_revision=3,
            confirmed=False,
        )
        with pytest.raises(ValidationError) as err:
            import asyncio

            asyncio.run(
                reports.request_suggestion_application(
                    "sug_1", body, _req(), SimpleNamespace(status_code=None),
                    idempotency_key="cmd-1", if_match=None,
                )
            )
        assert err.value.code == ErrorCode.INVALID_ARGUMENT
        assert err.value.code.value == "E0001"
        assert err.value.http_status == 422

    def test_missing_idempotency_key_is_422(self) -> None:
        from types import SimpleNamespace

        from sparkrise.common.contracts.errors import ErrorCode, ValidationError

        actor = SimpleNamespace(
            actor_id="acc_1",
            scope=SimpleNamespace(tenant_id="t1", workspace_id="w1", library_id="lib1"),
            capabilities=("data_view_export", "plan_manage"),
        )
        request = SimpleNamespace(
            state=SimpleNamespace(auth=SimpleNamespace(actor=actor)),
            app=SimpleNamespace(state=SimpleNamespace(sr=None)),
        )
        body = reports.ApplyRequest(
            target_plan_id="pln_1", target_plan_revision=3, confirmed=True
        )
        import asyncio

        for key in (None, "", "   "):
            with pytest.raises(ValidationError) as err:
                asyncio.run(
                    reports.request_suggestion_application(
                        "sug_1", body, request, SimpleNamespace(status_code=None),
                        idempotency_key=key, if_match=None,
                    )
                )
            assert err.value.code == ErrorCode.INVALID_ARGUMENT
            assert err.value.http_status == 422


class TestEventWhitelist:
    def test_payload_whitelisted(self) -> None:
        """IN-08：只采白名单键，未知键丢弃。"""
        src = _code_of(reports.record_event)
        assert "EVENT_PAYLOAD_KEYS" in src
        assert "safe_payload" in src
        assert "payload" in set(reports.EventRequest.model_fields)

    def test_scope_bound_server_side(self) -> None:
        src = _code_of(reports.record_event)
        assert "account_id=scope.account_id" in src
        assert "tenant_id=scope.tenant_id" in src


# ---------------------------------------------------------------------------
# 真实 AuthState 结构（WL-159 的真实缺陷防复发）
# ---------------------------------------------------------------------------


class TestScopeReadsRealAuthState:
    """``current_scope`` 必须读**真实的** ``AuthState`` 结构。

    `app/middleware/auth.py` 的 ``AuthState`` 只有
    ``session / actor / token / error``，**本身没有 ``tenant_id``**——
    范围在 ``actor.scope`` 里。静态测试只查「有没有读 request.state.auth」，
    抓不到「读的字段不存在」；只有真构造一次对象调用才发现。
    """

    def test_real_auth_state_shape(self) -> None:
        from types import SimpleNamespace

        from sparkrise.app.middleware.auth import AuthState

        actor = SimpleNamespace(
            actor_id="acc_1",
            scope=SimpleNamespace(
                tenant_id="tnt_1", workspace_id="wsp_1", library_id="lib_1"
            ),
            capabilities=("data_view_export", "plan_manage"),
        )
        state = AuthState(session=None, actor=actor, token="tok")
        request = SimpleNamespace(state=SimpleNamespace(auth=state))

        sc = deps.current_scope(request)
        assert sc.tenant_id == "tnt_1"
        assert sc.account_id == "acc_1"
        assert sc.workspace_id == "wsp_1"
        assert sc.require_library() == "lib_1"
        assert "plan_manage" in sc.capabilities
        # 能力校验真的按注入值放行/拒绝
        sc.require("data_view_export", "plan_manage")
        with pytest.raises(Exception):  # noqa: B017 - ForbiddenError
            sc.require("publish")

    def test_missing_actor_raises_401(self) -> None:
        from types import SimpleNamespace

        from sparkrise.app.middleware.auth import AuthState
        from sparkrise.common.contracts.errors import UnauthenticatedError

        state = AuthState(session=None, actor=None, token=None)
        request = SimpleNamespace(state=SimpleNamespace(auth=state))
        with pytest.raises(UnauthenticatedError):
            deps.current_scope(request)

    def test_missing_tenant_raises_401(self) -> None:
        """平台域 actor 的 ``scope.tenant_id`` 可空，但客户业务路由必须有租户。"""
        from types import SimpleNamespace

        from sparkrise.app.middleware.auth import AuthState
        from sparkrise.common.contracts.errors import UnauthenticatedError

        actor = SimpleNamespace(
            actor_id="acc_1",
            scope=SimpleNamespace(tenant_id=None, workspace_id=None, library_id=None),
            capabilities=(),
        )
        state = AuthState(session=None, actor=actor, token="tok")
        request = SimpleNamespace(state=SimpleNamespace(auth=state))
        with pytest.raises(UnauthenticatedError, match="租户"):
            deps.current_scope(request)


class TestCapabilityNamesInEnum:
    """路由用到的能力名**必须在 ``Capability`` 八项枚举内**。

    枚举外的名字运行时不报错，只是永远不通过——等于一条永远拒绝的权限。
    """

    def test_all_required_caps_exist(self) -> None:
        from sparkrise.common.auth.capabilities import Capability

        used: set[str] = set()
        for module in (metrics, reports):
            tree = ast.parse(textwrap.dedent(inspect.getsource(module)))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "require"
                ):
                    for arg in node.args:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                            used.add(arg.value)
        assert used, "没找到任何能力校验"
        unknown = used - {c.value for c in Capability}
        assert not unknown, f"枚举外的能力名: {unknown}"
        # 契约要求的四个都在用
        assert {"data_view_export", "plan_manage"} <= used

