"""viral 路由契约测试。

断言的是路由层的**三条贯穿约束**——它们错了不会报错，只会悄悄泄露数据
或让客户端伪造成功：

1. 范围取自认证上下文（不接受 query/body 的 ``tenant_id``）
2. 只返回白名单字段（``response_model`` + ``extra="forbid"``）
3. 写操作幂等 + 乐观并发

外加 viral 专属的三条硬约束：``rights_declaration`` 硬门槛、
合规确认进生产门槛、软删返回 200 带 ``deleted_at``。
"""

from __future__ import annotations

import ast
import inspect
import re
import textwrap

from pydantic import BaseModel

from sparkrise.modules.viral.api.routes import viral


def _code_of(fn) -> str:
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    node = tree.body[0]
    body = node.body
    if body and isinstance(body[0], ast.Expr) and isinstance(
        getattr(body[0], "value", None), ast.Constant
    ) and isinstance(body[0].value.value, str):
        body = body[1:]
    return "\n".join(ast.unparse(n) for n in body)


def _src() -> str:
    return inspect.getsource(viral)


class TestRoutesRegistered:
    """覆盖 `03` §2 的 VR-01 ~ VR-08（+ 1 个已标注的补充软删）。"""

    def test_expected_paths(self) -> None:
        paths = {(tuple(sorted(r.methods)), r.path) for r in viral.router.routes}
        expected = {
            (("POST",), "/api/v1/viral/viral-items"),                                # VR-01
            (("GET",), "/api/v1/viral/viral-items/{viral_id}"),                     # VR-02
            (("POST",), "/api/v1/viral/viral-items/{viral_id}/rewrite-requests"),   # VR-03
            (("POST",), "/api/v1/viral/viral-versions/{version_id}/confirmations"),  # VR-04
            (
                ("POST",),
                "/api/v1/viral/viral-versions/{version_id}/production-handoffs",
            ),                                                                      # VR-05
            (("GET",), "/api/v1/viral/viral-items"),                                # VR-06
            (("GET",), "/api/v1/viral/viral-items/{viral_id}/versions"),            # VR-07
            (("GET",), "/api/v1/viral/viral-versions/{version_id}"),                # VR-08
        }
        assert expected.issubset(paths)

    def test_vr09_is_the_only_route_outside_vr01_vr08(self) -> None:
        """本补充**已由 WL-160 / CG-01 登记进 `03` §2 成为 VR-09**。

        锁住「除 VR-01~VR-09 外不得再多出路由」——将来谁想加接口，
        必须像 VR-09 一样走契约变更，不能直接写个路由糊上去。
        """
        extras = {
            (tuple(sorted(r.methods)), r.path)
            for r in viral.router.routes
        } - {
            (("POST",), "/api/v1/viral/viral-items"),
            (("GET",), "/api/v1/viral/viral-items/{viral_id}"),
            (("POST",), "/api/v1/viral/viral-items/{viral_id}/rewrite-requests"),
            (("POST",), "/api/v1/viral/viral-versions/{version_id}/confirmations"),
            (
                ("POST",),
                "/api/v1/viral/viral-versions/{version_id}/production-handoffs",
            ),
            (("GET",), "/api/v1/viral/viral-items"),
            (("GET",), "/api/v1/viral/viral-items/{viral_id}/versions"),
            (("GET",), "/api/v1/viral/viral-versions/{version_id}"),
        }
        assert extras == {(("DELETE",), "/api/v1/viral/viral-items/{viral_id}")}
        # 模块文档必须写明登记来源，不能只留一个来路不明的 DELETE
        src = _src()
        assert "VR-09" in src
        assert "WL-160" in src
        assert "CG-01" in src

    def test_create_returns_202_run_accepted(self) -> None:
        """D1（31:155）：VR-01 成功返回 202 严格 ``RunAccepted``，不再是 201。"""
        route = next(
            r for r in viral.router.routes
            if r.path == "/api/v1/viral/viral-items" and "POST" in r.methods
        )
        assert route.status_code == 202
        assert route.response_model is viral.RunAccepted
        # 首响应严格 RunAccepted：不得夹带 viral_id（资源 ID 经 run/VR-02/VR-06 取得）
        assert set(viral.RunAccepted.model_fields) == {
            "owner_service",
            "run_id",
            "command_id",
            "status_url",
            "events_url",
            "status",
            "revision",
        }
        assert "viral_id" not in viral.RunAccepted.model_fields

    def test_async_actions_return_202(self) -> None:
        """`VR-03` / `VR-05` 是异步受理，必须 202 不是 200。"""
        for suffix in ("/rewrite-requests", "/production-handoffs"):
            route = next(r for r in viral.router.routes if r.path.endswith(suffix))
            assert route.status_code == 202, suffix

    def test_confirm_returns_200(self) -> None:
        route = next(
            r for r in viral.router.routes if r.path.endswith("/confirmations")
        )
        assert route.status_code == 200

    def test_soft_delete_returns_200_not_204(self) -> None:
        """软删要回 ``deleted_at``，204 不能带 body，所以是 200。"""
        route = next(r for r in viral.router.routes if "DELETE" in r.methods)
        assert route.status_code in (None, 200), route.status_code


class TestScopeFromAuth:
    """**范围一律取自认证上下文，不信客户端。**"""

    def test_scope_reads_request_state(self) -> None:
        src = _code_of(viral.current_scope)
        assert re.search(r"getattr\(request\.state, .auth.", src)

    def test_scope_reads_actor_not_session(self) -> None:
        """``request.state.auth`` 是 ``AuthState``，范围在 ``.actor`` 上。"""
        src = _code_of(viral.current_scope)
        assert re.search(r"getattr\(auth, ['\"]actor['\"]", src)
        assert re.search(r"getattr\(actor, ['\"]scope['\"]", src)

    def test_no_tenant_from_query(self) -> None:
        assert not re.search(r"tenant_id\s*:\s*str\s*=\s*Query", _src()), (
            "路由从 query 取 tenant_id"
        )

    def test_no_tenant_in_request_models(self) -> None:
        for name, obj in vars(viral).items():
            if not (isinstance(obj, type) and issubclass(obj, BaseModel)):
                continue
            if not obj.__module__.startswith("sparkrise.modules.viral.api"):
                continue
            fields = set(getattr(obj, "model_fields", {}))
            assert "tenant_id" not in fields, f"{name} 含 tenant_id 字段"
            assert "account_id" not in fields, f"{name} 含 account_id 字段"

    def test_capability_checked(self) -> None:
        src = _code_of(viral.Scope.require)
        assert "cap not in self.capabilities" in src
        assert "AUTH_SCOPE_MISSING" in src

    def test_other_routes_keep_content_edit(self) -> None:
        for fn in (
            viral.request_rewrite,
            viral.list_viral_items,
            viral.get_viral_item,
            viral.list_viral_versions,
            viral.get_viral_version,
            viral.confirm_viral_version,
            viral.handoff_to_production,
            viral.delete_viral_item,
        ):
            assert re.search(r"scope\.require\(.content_edit.\)", _code_of(fn)), (
                fn.__name__
            )

    def test_import_requires_plan_manage(self) -> None:
        """`31:155`：VR-01 权限为 ``plan_manage``（导入即起分析 run）。"""
        src = _code_of(viral.import_viral_item)
        assert re.search(r"scope\.require\(.plan_manage.\)", src)
        assert "content_edit" not in src

    def test_location_from_session_not_body(self) -> None:
        """库/工作空间是不可信来源不能指定的范围，只能来自会话。"""
        src = _code_of(viral.Scope.location)
        assert "self.workspace_id" in src and "self.library_id" in src
        for name in ("ImportItemRequest", "RewriteRequest"):
            fields = set(getattr(viral, name).model_fields)
            assert "library_id" not in fields, name
            assert "workspace_id" not in fields, name


class TestResponseWhitelist:
    def test_all_responses_are_models(self) -> None:
        for r in viral.router.routes:
            assert getattr(r, "response_model", None) is not None, r.path

    def test_models_forbid_extra(self) -> None:
        for name, obj in vars(viral).items():
            if not (isinstance(obj, type) and issubclass(obj, BaseModel)):
                continue
            if obj is BaseModel:
                continue
            if not obj.__module__.startswith("sparkrise.modules.viral.api"):
                continue
            cfg = getattr(obj, "model_config", {})
            assert cfg.get("extra") == "forbid", f"{name} 未 forbid extra"

    def test_no_raw_dict_response(self) -> None:
        for fn in (
            viral.list_viral_items,
            viral.get_viral_item,
            viral.list_viral_versions,
        ):
            src = _code_of(fn)
            assert "return rows" not in src, fn.__name__
            assert "return page" not in src, fn.__name__

    def test_item_view_hides_rights_declaration(self) -> None:
        """权利声明是合规存证，前端只需要知道「声明过没有」。"""
        fields = set(viral.ViralItemView.model_fields)
        assert "rights_declaration" not in fields
        assert "rights_declared" in fields
        assert "workflow_run_id" not in fields

    def test_version_view_keeps_immutable_evidence(self) -> None:
        """`31` §404：``source_snapshot.rewrite_output`` 是比对依据，必须回。"""
        assert "source_snapshot" in viral.ViralVersionView.model_fields
        src = _code_of(viral.get_viral_version)
        assert "source_snapshot" in inspect.getsource(viral._version_view)

    def test_no_internal_identifiers_leaked(self) -> None:
        """**响应**模型不得含内部标识；请求模型可以有 ``source_text``（那是输入）。"""
        response_models = (
            viral.ViralItemView,
            viral.ViralItemPage,
            viral.ViralVersionView,
            viral.ViralVersionSummaryView,
            viral.ViralVersionPage,
            viral.HandoffView,
            viral.RewriteAcceptedResponse,
            viral.HandoffAcceptedResponse,
            viral.RunAccepted,
            viral.DeleteItemResponse,
        )
        forbidden = {
            "workflow_run_id",
            "source_text",
            "prompt_version_id",
            "workflow_version_id",
            "idempotency_key",
            "handoff_command_id",
        }
        for model in response_models:
            overlap = set(model.model_fields) & forbidden
            assert not overlap, f"{model.__name__} 泄露 {overlap}"


class TestRightsAndCompliance:
    """viral 的版权合规硬门槛。"""

    def test_rights_declaration_required_as_400(self) -> None:
        """缺 ``rights_declaration`` 必须 400，不能被仓储异常吞成 500。"""
        src = _code_of(viral.import_viral_item)
        assert re.search(r"if not body\.rights_declaration", src)
        assert "ValidationError" in src
        assert "rights_declaration" in src

    def test_rights_declaration_is_required_field(self) -> None:
        field = viral.ImportItemRequest.model_fields["rights_declaration"]
        assert field.is_required()

    def test_structuring_placeholder_not_faked(self) -> None:
        """结构是异步 run 的产出，导入时落显式「未就绪」占位而不是假结构。"""
        src = _code_of(viral.import_viral_item)
        assert "pending_analysis" in src

    def test_confirm_is_compliance_gate(self) -> None:
        """`VR-04`：合规确认是进生产硬门槛，不是可跳过旁路。"""
        src = _code_of(viral.confirm_viral_version)
        assert "compliance_confirmed" in src
        assert "confirm_compliance" in src

    def test_handoff_blocked_without_compliance(self) -> None:
        src = _code_of(viral.handoff_to_production)
        assert "compliance_confirmed" in src
        assert re.search(r"ver\[.status.\] != .confirmed.", src)

    def test_handoff_requires_confirmed_and_quote(self) -> None:
        src = _code_of(viral.handoff_to_production)
        assert "body.confirmed" in src
        assert "body.quote" in src


class TestIdempotencyAndConcurrency:
    def test_import_dedupes_by_source_hash(self) -> None:
        """重复导入回原受理：``find_by_source`` 命中后走 ``RunAccepted`` 而不是建第二条。"""
        src = _code_of(viral.import_viral_item)
        assert "find_by_source" in src
        assert re.search(r"if existing is not None", src)
        assert "return RunAccepted(" in src
        assert re.search(r"run_refs\(.viral.", src)
        # 同 UoW 建真实 run（run_type=viral_analyze）并绑定到素材
        assert re.search(r"run_type=.viral_analyze.", src)
        assert "bind_workflow_run" in src
        # 两个返回分支（命中/新建）都回严格 RunAccepted；形状无 viral_id 由
        # test_create_returns_202_run_accepted 与 test_viral_import_run.py 钉住
        assert src.count("return RunAccepted(") == 2
        assert src.count("**run_refs('viral'") == 2

    def test_import_requires_idempotency_key(self) -> None:
        src = _code_of(viral.import_viral_item)
        assert "_require_idempotency_key(request)" in src
        src_h = _code_of(viral._require_idempotency_key)
        assert "http_status=422" in src_h
        assert "VALIDATION_FAILED" in src_h

    def test_import_request_contract_fields(self) -> None:
        """`31:155`：``model_version_id`` / ``quote`` 必填，``import_type`` 为 url|file|text。"""
        for name in ("model_version_id", "quote", "rights_declaration"):
            assert viral.ImportItemRequest.model_fields[name].is_required(), name
        import_type = viral.ImportItemRequest.model_fields["import_type"]
        assert import_type.is_required()
        # Literal 白名单：只放行 url / file / text
        assert set(import_type.annotation.__args__) == {"url", "file", "text"}

    def test_confirm_is_idempotent(self) -> None:
        """已确认版本重复提交回当前状态，不重复推进 CAS。"""
        src = _code_of(viral.confirm_viral_version)
        assert re.search(r"ver\[.status.\] == .confirmed.", src)

    def test_handoff_key_is_stable_not_random(self) -> None:
        """幂等键不能随机——随机键等于没有幂等，连点会建两个生产任务。"""
        src = _code_of(viral.handoff_to_production)
        assert "_idempotency_key(request)" in src
        assert "secrets" not in src
        assert "viral-handoff:" in src

    def test_version_hash_verified(self) -> None:
        """`VR-04` 输入要点含 hash：确认的必须就是这一版文案。"""
        src = _code_of(viral.confirm_viral_version)
        assert "_assert_hash" in src
        src_h = _code_of(viral._assert_hash)
        assert "startswith" in src_h

    def test_if_match_used_for_mutation(self) -> None:
        src = _code_of(viral.delete_viral_item)
        assert "_revision_header(request)" in src
        src_h = _code_of(viral._revision_header)
        assert "if-match" in src_h
        assert "http_status=428" in src_h

    def test_cas_conflict_is_409(self) -> None:
        """revision 不匹配由仓储抛 ``ConflictError``（E0009 → 409）。"""
        src = _code_of(viral.confirm_viral_version)
        assert "expected_revision=" in src


class TestCursorPagination:
    def test_list_uses_after_seq_not_offset(self) -> None:
        src = _code_of(viral.list_viral_items)
        assert "after_seq" in src
        assert "offset" not in src
        assert "next_cursor" in src

    def test_versions_cursor_is_version_no(self) -> None:
        """`VR-07` 的 ``after_seq`` 就是 ``version_no``（真序号）。"""
        src = _code_of(viral.list_viral_versions)
        assert "after_seq" in src
        assert "version_no < :avno" in src
        assert "offset" not in src
        assert "next_cursor" in src

    def test_viral_item_cursor_naming_explained(self) -> None:
        """素材表无自增列，``after_seq`` 是排序键编码——注释必须说清。"""
        doc = viral.list_viral_items.__doc__ or ""
        assert "排序键编码" in doc

    def test_viral_item_cursor_declared_opaque(self) -> None:
        """游标格式是服务端实现细节，前端不得解析/构造。"""
        doc = viral.list_viral_items.__doc__ or ""
        assert "不透明游标" in doc
        assert "不得解析或构造" in doc

    def test_read_does_not_create_versions(self) -> None:
        """`03` §2 VR-07 原文：读取不能自动新建或确认。"""
        for fn in (viral.list_viral_versions, viral.get_viral_version):
            src = _code_of(fn)
            assert "create(" not in src, fn.__name__
            assert "confirm(" not in src, fn.__name__


class TestNotFoundHiding:
    def test_cross_library_returns_404(self) -> None:
        for fn in (
            viral.get_viral_item,
            viral.request_rewrite,
            viral.list_viral_versions,
            viral.delete_viral_item,
        ):
            src = _code_of(fn)
            assert "NotFoundError" in src, fn.__name__
            assert "library_id" in src, fn.__name__

    def test_version_lookup_scoped_to_library(self) -> None:
        src = _code_of(viral._load_version)
        assert re.search(r"str\(row\[.library_id.\]\) != library_id", src)
