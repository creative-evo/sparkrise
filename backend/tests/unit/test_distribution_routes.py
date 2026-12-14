"""distribution 路由契约测试（DS-01 ~ DS-08）。

重点盯三类「不会报错但会出事」的问题：

1. **凭据泄露**：响应模型里混进 ``secret_ref`` / ``key_id`` / 密文；
2. **假装成功**：路由层把 ``outcome_state`` 写成 ``confirmed``；
3. **越权/重发**：范围来自 query，或 unknown 结果被当失败重发。
"""

from __future__ import annotations

import ast
import inspect
import re
import textwrap

import pytest
from pydantic import BaseModel

from sparkrise.modules.distribution.api.routes import deps, platforms, publishing

#: 任何响应模型都不许出现的凭据类字段
CREDENTIAL_FIELDS = {
    "secret_ref",
    "key_id",
    "ciphertext",
    "nonce",
    "aad_hash",
    "token",
    "access_token",
    "refresh_token",
    "client_secret",
    "password",
}


def _code_of(fn) -> str:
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


def _code_module(module) -> str:
    """模块源码（去模块 docstring），避免断言命中说明文字。"""
    tree = ast.parse(textwrap.dedent(inspect.getsource(module)))
    if (
        tree.body
        and isinstance(tree.body[0], ast.Expr)
        and isinstance(getattr(tree.body[0], "value", None), ast.Constant)
        and isinstance(tree.body[0].value.value, str)
    ):
        tree.body = tree.body[1:]
    return ast.unparse(tree)


def _all_routes():
    return list(platforms.router.routes) + list(publishing.router.routes)


def _module_models(module) -> dict[str, type[BaseModel]]:
    out = {}
    for name, obj in vars(module).items():
        if isinstance(obj, type) and issubclass(obj, BaseModel) and obj is not BaseModel:
            if obj.__module__.startswith("sparkrise.modules.distribution.api"):
                out[name] = obj
    return out


# ---------------------------------------------------------------------------
# 路由与 `03` §2 一致
# ---------------------------------------------------------------------------


class TestRoutesRegistered:
    def test_expected_paths(self) -> None:
        paths = {(tuple(r.methods), r.path) for r in _all_routes()}
        expected = {
            (("GET",), "/api/v1/distribution/platform-accounts"),
            (("POST",), "/api/v1/distribution/platform-accounts"),
            (("POST",), "/api/v1/distribution/platform-accounts/{pa_id}/revocations"),
            (
                ("PATCH",),
                "/api/v1/distribution/platform-accounts/{pa_id}/sync-policy",
            ),
            (("POST",), "/api/v1/distribution/publish-tasks"),
            (("GET",), "/api/v1/distribution/publish-tasks"),
            (
                ("POST",),
                "/api/v1/distribution/publish-tasks/{publish_id}"
                "/reconciliation-requests",
            ),
            (
                ("POST",),
                "/api/v1/distribution/publish-tasks/{publish_id}"
                "/manual-export-requests",
            ),
            (("POST",), "/api/v1/distribution/caption-generation-requests"),
        }
        assert expected.issubset(paths)

    def test_registered_in_app_router(self) -> None:
        from sparkrise.app.routers import build_router

        paths = {r.path for r in build_router().routes}
        assert "/api/v1/distribution/platform-accounts" in paths
        assert "/api/v1/distribution/publish-tasks" in paths

    def test_external_side_effects_are_202(self) -> None:
        """有外部副作用/异步受理的一律 202。"""
        async_routes = {
            (("POST",), "/api/v1/distribution/platform-accounts"),
            (("POST",), "/api/v1/distribution/platform-accounts/{pa_id}/revocations"),
            (("POST",), "/api/v1/distribution/publish-tasks"),
            (
                ("POST",),
                "/api/v1/distribution/publish-tasks/{publish_id}"
                "/reconciliation-requests",
            ),
            (
                ("POST",),
                "/api/v1/distribution/publish-tasks/{publish_id}"
                "/manual-export-requests",
            ),
            (("POST",), "/api/v1/distribution/caption-generation-requests"),
        }
        seen = set()
        for route in _all_routes():
            key = (tuple(sorted(route.methods)), route.path)
            if key in async_routes:
                assert route.status_code == 202, route.path
                seen.add(key)
        assert seen == async_routes

    def test_sync_policy_is_patch_200(self) -> None:
        route = next(r for r in platforms.router.routes if "sync-policy" in r.path)
        assert "PATCH" in route.methods
        assert route.status_code in (None, 200)


# ---------------------------------------------------------------------------
# 范围只来自认证上下文
# ---------------------------------------------------------------------------


class TestScopeFromAuth:
    def test_scope_reads_actor(self) -> None:
        src = _code_of(deps.current_scope)
        assert re.search(r"getattr\(auth, .actor.", src)
        assert re.search(r"getattr\(actor, .scope.", src)

    def test_no_tenant_from_query(self) -> None:
        for module in (platforms, publishing):
            src = inspect.getsource(module)
            assert not re.search(r"tenant_id\s*:\s*str\s*=\s*Query", src), module.__name__

    def test_no_tenant_in_body_models(self) -> None:
        for module in (platforms, publishing):
            for name, model in _module_models(module).items():
                assert "tenant_id" not in set(model.model_fields), (
                    f"{module.__name__}.{name}"
                )

    def test_capability_intersection_for_sync_policy(self) -> None:
        """DS-07：account_manage ∩ publish ∩ data_view_export，缺一不可。"""
        src = _code_of(platforms.update_sync_policy)
        assert re.search(
            r'scope\.require\(\s*.account_manage.\s*,\s*.publish.\s*,'
            r"\s*.data_view_export.",
            src,
        )

    def test_publish_requires_publish_cap(self) -> None:
        src = _code_of(publishing.create_publish_tasks)
        assert re.search(r"scope\.require\(\s*.publish.", src)


# ---------------------------------------------------------------------------
# 凭据绝不泄露
# ---------------------------------------------------------------------------


class TestNoCredentialLeak:
    def test_response_models_have_no_credential_fields(self) -> None:
        for route in _all_routes():
            model = getattr(route, "response_model", None)
            assert model is not None, route.path
            fields = set(getattr(model, "model_fields", {}))
            leaked = fields & CREDENTIAL_FIELDS
            assert not leaked, f"{route.path} 泄露 {leaked}"

    def test_account_view_whitelist(self) -> None:
        fields = set(platforms.PlatformAccountView.model_fields)
        assert "secret_ref" not in fields
        assert "key_id" not in fields
        assert "pa_id" in fields

    def test_no_select_star(self) -> None:
        """``SELECT *`` 会把凭据列一起捞出来。"""
        for module in (platforms, publishing):
            code = _code_module(module)
            assert "SELECT *" not in code, module.__name__
            assert "SELECT\n*" not in code, module.__name__

    def test_secret_ref_is_write_only(self) -> None:
        """请求模型可以收 secret_ref（写入用），响应不行。"""
        assert "secret_ref" in set(platforms.BindRequest.model_fields)


# ---------------------------------------------------------------------------
# 白名单 / 幂等 / If-Match
# ---------------------------------------------------------------------------


class TestResponseWhitelist:
    def test_models_forbid_extra(self) -> None:
        for module in (platforms, publishing):
            for name, model in _module_models(module).items():
                cfg = getattr(model, "model_config", {})
                assert cfg.get("extra") == "forbid", f"{module.__name__}.{name}"

    def test_no_raw_row_returned(self) -> None:
        src = _code_of(publishing.list_publish_tasks)
        assert "return rows" not in src
        assert "PublishTaskView(" in src


class TestIdempotencyAndConcurrency:
    def test_write_commands_have_idempotency_key(self) -> None:
        for fn in (publishing.create_publish_tasks,):
            src = _code_of(fn)
            assert "_command_id(" in src, fn.__name__
            assert "Idempotency-Key" in inspect.getsource(fn)

    def test_revoke_uses_if_match(self) -> None:
        src = _code_of(platforms.revoke_platform_account)
        assert "if_match" in src
        assert "_revision_from(" in src

    def test_sync_policy_cas(self) -> None:
        """DS-07：If-Match 不符必须 409，不能覆盖。"""
        src = _code_of(platforms.update_sync_policy)
        assert "revision = :rev" in src
        assert "ConflictError" in src


# ---------------------------------------------------------------------------
# 不假装成功 / 不重复外发
# ---------------------------------------------------------------------------


class TestNoFakeSuccess:
    def test_publish_starts_unknown(self) -> None:
        """DS-03：创建即 ``unknown``，绝不写 confirmed/published。"""
        src = _code_of(publishing.create_publish_tasks)
        assert "set_outcome" not in src
        assert "confirmed" not in src.replace("confirmed=true", "").replace(
            "if not body.confirmed", ""
        )
        assert "outcome_state" in src

    def test_publish_requires_explicit_confirmation(self) -> None:
        src = _code_of(publishing.create_publish_tasks)
        assert re.search(r"if not body\.confirmed", src)

    def test_per_target_command(self) -> None:
        """每平台独立命令/run，一失败不能牵连整批。"""
        src = _code_of(publishing.create_publish_tasks)
        assert "pair_command" in src
        assert re.search(r"pair_command = f.\{command_id\}:", src)

    def test_reconcile_only_for_unknown(self) -> None:
        """DS-05：非 unknown 直接 409，不重发。"""
        src = _code_of(publishing.request_reconciliation)
        assert re.search(r"outcome_state.\] != .unknown.", src)
        assert "set_outcome" not in src
        assert "create" not in src

    def test_manual_export_freezes_artifact_version(self) -> None:
        """DS-06：导出必须用任务冻结的产物版本。"""
        src = _code_of(publishing.request_manual_export)
        assert "artifact_revision" in src
        assert "ConflictError" in src

    def test_account_must_be_authorized_before_publish(self) -> None:
        src = _code_of(publishing.create_publish_tasks)
        assert "_ensure_schedulable(" in src
        body = _code_of(publishing._ensure_schedulable)
        assert "revoked" in body
        assert "auth_expire" in body


class TestCaptionIsReadOnly:
    def test_caption_whitelists_platforms(self) -> None:
        src = _code_of(publishing.request_captions)
        assert "PLATFORMS" in src
        assert "ValidationError" in src

    def test_caption_does_not_publish(self) -> None:
        src = _code_of(publishing.request_captions)
        assert "publish" not in src.replace("PLATFORMS", "")
        assert "candidates=[]" in src


# ---------------------------------------------------------------------------
# 真实 AuthState 结构（WL-159 的真实缺陷防复发）
# ---------------------------------------------------------------------------


class TestScopeReadsRealAuthState:
    """``current_scope`` 必须读**真实的** ``AuthState`` 结构。

    ``AuthState`` 只有 ``session / actor / token / error``，没有 ``tenant_id``；
    租户在 ``actor.scope`` 里。写错的话真实请求一律 401，
    而静态测试看起来「读了认证上下文」，所以必须真构造对象调一次。
    """

    def test_real_auth_state_shape(self) -> None:
        from types import SimpleNamespace

        from sparkrise.app.middleware.auth import AuthState

        actor = SimpleNamespace(
            actor_id="acc_9",
            scope=SimpleNamespace(
                tenant_id="tnt_9", workspace_id="wsp_9", library_id="lib_9"
            ),
            capabilities=("account_manage", "publish", "data_view_export"),
        )
        state = AuthState(session=None, actor=actor, token="tok")
        request = SimpleNamespace(state=SimpleNamespace(auth=state))

        sc = deps.current_scope(request)
        assert sc.tenant_id == "tnt_9"
        assert sc.account_id == "acc_9"
        assert sc.workspace_id == "wsp_9"
        assert sc.require_library() == "lib_9"
        # DS-07 的三能力交集必须能通过
        sc.require("account_manage", "publish", "data_view_export")
        with pytest.raises(Exception):  # noqa: B017 - ForbiddenError
            sc.require("content_edit")

    def test_missing_actor_raises_401(self) -> None:
        from types import SimpleNamespace

        from sparkrise.app.middleware.auth import AuthState
        from sparkrise.common.contracts.errors import UnauthenticatedError

        state = AuthState(session=None, actor=None, token=None)
        request = SimpleNamespace(state=SimpleNamespace(auth=state))
        with pytest.raises(UnauthenticatedError):
            deps.current_scope(request)

    def test_missing_tenant_raises_401(self) -> None:
        from types import SimpleNamespace

        from sparkrise.app.middleware.auth import AuthState
        from sparkrise.common.contracts.errors import UnauthenticatedError

        actor = SimpleNamespace(
            actor_id="acc_9",
            scope=SimpleNamespace(tenant_id=None, workspace_id=None, library_id=None),
            capabilities=(),
        )
        state = AuthState(session=None, actor=actor, token="tok")
        request = SimpleNamespace(state=SimpleNamespace(auth=state))
        with pytest.raises(UnauthenticatedError, match="租户"):
            deps.current_scope(request)


class TestCapabilityNamesInEnum:
    """路由用到的能力名必须在 ``Capability`` 八项枚举内。"""

    def test_all_required_caps_exist(self) -> None:
        from sparkrise.common.auth.capabilities import Capability

        used: set[str] = set()
        for module in (platforms, publishing):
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
        assert {"account_manage", "publish", "data_view_export"} <= used


class TestSyncPolicyCasIsConditional:
    """DS-07 的 CAS **必须**带版本条件，否则就是无条件覆盖。"""

    def test_update_has_revision_guard(self) -> None:
        src = _code_of(platforms.update_sync_policy)
        assert re.search(r"WHERE tenant_id = :t AND pa_id = :p", src)
        assert "revision = :rev" in src
        assert "revoked_at IS NULL" in src
        assert "revision = revision + 1" in src

    def test_rowcount_checked(self) -> None:
        """0 行受影响就是并发冲突，必须 409 而不是静默成功。"""
        src = _code_of(platforms.update_sync_policy)
        assert "rowcount" in src
        assert "ConflictError" in src



class TestSyncFrequencyEnum:
    """DS-07 `sync_frequency` 是**闭集四值**（`26` §2391 / `31` §37 / `03` §371）。

    早期只校验长度，``dailly`` 也能落库——调度器按未知值静默不跑，
    用户以为同步开了，其实一次都没跑。
    """

    @pytest.mark.parametrize("freq", ["manual", "hourly", "every_6h", "daily"])
    def test_four_values_accepted(self, freq: str) -> None:
        from pydantic import ValidationError as PydanticValidationError

        body: dict = {"sync_frequency": freq, "timezone": "Asia/Shanghai"}
        if freq == "daily":
            body["sync_time_of_day"] = "08:00"
        req = platforms.SyncPolicyRequest(**body)
        assert req.sync_frequency == freq

    @pytest.mark.parametrize("freq", ["dailly", "Daily", "every6h", "", "weekly"])
    def test_non_contract_value_rejected(self, freq: str) -> None:
        from pydantic import ValidationError as PydanticValidationError

        with pytest.raises(PydanticValidationError):
            platforms.SyncPolicyRequest(
                sync_frequency=freq, sync_time_of_day="08:00", timezone="Asia/Shanghai"
            )

    def test_daily_requires_time_of_day(self) -> None:
        from pydantic import ValidationError as PydanticValidationError

        with pytest.raises(PydanticValidationError):
            platforms.SyncPolicyRequest(sync_frequency="daily", timezone="Asia/Shanghai")

    def test_daily_rejects_bad_hhmm(self) -> None:
        from pydantic import ValidationError as PydanticValidationError

        with pytest.raises(PydanticValidationError):
            platforms.SyncPolicyRequest(
                sync_frequency="daily", sync_time_of_day="25:99", timezone="UTC"
            )

    @pytest.mark.parametrize("freq", ["manual", "hourly", "every_6h"])
    def test_non_daily_rejects_time_of_day(self, freq: str) -> None:
        """`31` §37：hourly/every_6h 不接 time_of_day，**拒绝混传**。"""
        from pydantic import ValidationError as PydanticValidationError

        with pytest.raises(PydanticValidationError):
            platforms.SyncPolicyRequest(
                sync_frequency=freq, sync_time_of_day="08:00", timezone="UTC"
            )

    def test_timezone_must_be_iana(self) -> None:
        """偏移量字符串无法表达夏令时，必须在入口拒绝。"""
        from pydantic import ValidationError as PydanticValidationError

        with pytest.raises(PydanticValidationError):
            platforms.SyncPolicyRequest(sync_frequency="hourly", timezone="+08:00")
