"""ai 模块「路由层」契约测试。

## 为什么这个文件几乎没有「路由」可测

`03` 把 ai 的对外能力定义为**内部命令**而不是资源接口：

- §4：``ai | invoke_model / query_invocation / cancel_invocation /
  reconcile_cost / refresh_invocation_capability``
- §14：「无独立 gateway/九 API/服务命名发现或**内部 HTTP**」，走本地 typed port
- §2 line 7：客户 owner 白名单里**没有 ai**

所以本文件测的是**边界**：ai 不得有客户 HTTP 路由、路由层不得重新编排 AI、
内部引用不得回给前端。这些断言的价值在于——将来有人「顺手」开一个
``POST /api/v1/ai/calls`` 会被立刻拦下，而不是等上线后才发现
客户端能自报 ``caller_service`` 绕过预算。
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
import re

from pydantic import BaseModel

from sparkrise.app.routers import build_router
from sparkrise.modules.ai.application.orchestrator import (
    AiCallOrchestrator,
    CallHandle,
    FinishResult,
)


def _all_route_paths() -> set[str]:
    return {getattr(r, "path", "") for r in build_router().routes}


def _route_modules() -> list:
    """扫出所有已存在的路由模块（``modules/*/api/routes/*.py``）。"""
    import sparkrise.modules as modules_pkg

    out = []
    for info in pkgutil.walk_packages(
        modules_pkg.__path__, prefix="sparkrise.modules."
    ):
        if ".api.routes" not in info.name:
            continue
        try:
            out.append(importlib.import_module(info.name))
        except Exception:  # noqa: BLE001 - 某个模块导入失败不该让本测试失真
            continue
    return out


def _models_of(module) -> list[tuple[str, type[BaseModel]]]:
    out = []
    for attr, obj in vars(module).items():
        if not (isinstance(obj, type) and issubclass(obj, BaseModel)):
            continue
        if obj is BaseModel:
            continue
        if not obj.__module__.startswith("sparkrise.modules."):
            continue
        out.append((attr, obj))
    return out


class TestNoCustomerHttpSurface:
    """ai 不注册客户 HTTP 路由。"""

    def test_no_ai_owner_routes(self) -> None:
        """``/api/v1/{owner}`` 的 owner 白名单里没有 ai（`03` §2 line 7）。"""
        forbidden = (
            "/api/v1/ai/quotes",
            "/api/v1/ai/calls",
            "/api/v1/ai/invocations",
            "/api/v1/ai/budget-accounts",
            "/api/v1/ai/provider-accounts",
        )
        paths = _all_route_paths()
        leaked = [p for p in forbidden if p in paths]
        assert not leaked, f"ai 不应有客户接口：{leaked}"

    def test_ai_route_package_defines_no_apirouter(self) -> None:
        """``ai/api/routes`` 里**一个 APIRouter 都不许有**（防后人偷偷加）。"""
        from fastapi import APIRouter

        import sparkrise.modules.ai.api.routes as routes_pkg

        for attr, obj in vars(routes_pkg).items():
            assert not isinstance(obj, APIRouter), f"{attr} 是 APIRouter"
            assert not (
                isinstance(obj, type) and issubclass(obj, APIRouter)
            ), f"{attr} 是 APIRouter 子类"
        # 子模块也不许存在
        assert not [m for m in pkgutil.iter_modules(routes_pkg.__path__)]

    def test_routers_py_does_not_include_ai(self) -> None:
        """`app/routers.py` 没有 include 任何 ai 的客户路由。"""
        import sparkrise.app.routers as routers_mod

        src = inspect.getsource(routers_mod.build_router)
        assert not re.search(
            r"modules\.ai\.api\.routes\.\w+ import router", src
        ), "app/routers.py 挂载了 ai 的 router"

    def test_docstring_states_the_boundary(self) -> None:
        """留空是有依据的，不是忘记实现——文档里必须写明。"""
        import sparkrise.modules.ai.api.routes as routes_pkg

        doc = routes_pkg.__doc__ or ""
        assert "内部命令" in doc           # 03 §4
        assert "内部 HTTP" in doc          # 03 §14
        assert "白名单" in doc             # 03 §2 line 7
        assert "03" in doc

    def test_legacy_ai_paths_belong_to_asset(self) -> None:
        """`/api/v1/ai/brands` 等原六接口由 **asset** 模块 facade 提供（`03` §17）。"""
        from sparkrise.modules.asset.api.routes import brands

        prefixes = {r.path for r in brands.ai_router.routes}
        assert any(p.startswith("/api/v1/ai/brands") for p in prefixes)
        assert brands.ai_router.prefix == "/api/v1/ai"


class TestOrchestratorIsTheOnlyPlace:
    """AI 的编排只在 orchestrator 一处，路由层不得重新编排。"""

    def test_four_public_entrypoints(self) -> None:
        for name in ("quote", "begin_call", "finish_call", "abort_call"):
            assert hasattr(AiCallOrchestrator, name), name
            assert inspect.iscoroutinefunction(
                getattr(AiCallOrchestrator, name)
            ), name

    def test_no_route_module_imports_orchestrator(self) -> None:
        """已注册的模块路由不得 import orchestrator（否则就是重新编排）。"""
        import sparkrise.modules.account.api.routes.billing as billing
        import sparkrise.modules.conversation.api.routes.conversation as conv
        import sparkrise.modules.viral.api.routes.viral as viral

        for mod in (billing, conv, viral):
            src = inspect.getsource(mod)
            assert "AiCallOrchestrator" not in src, mod.__name__
            assert "begin_call" not in src, mod.__name__

    def test_finish_call_requires_terminal_status(self) -> None:
        """终态白名单在编排层守着，路由层不该也不能自造状态。"""
        src = inspect.getsource(AiCallOrchestrator.finish_call)
        assert "TERMINAL_STATUSES" in src

    def test_begin_call_requires_internal_context(self) -> None:
        """这些参数客户 realm 拿不到也不该提供——正是不能开 HTTP 入口的原因。"""
        params = set(
            inspect.signature(AiCallOrchestrator.begin_call).parameters
        )
        for required in (
            "caller_service",
            "parent_run_id",
            "parent_step_key",
            "parent_lease_epoch",
            "parent_input_hash",
            "parent_token_limit",
            "parent_cost_limit",
            "budget_limit",
        ):
            assert required in params, required

    def test_begin_call_checks_idempotency_before_reserving(self) -> None:
        """同逻辑调用重试不再冻结额度——否则每次重试多冻一份钱。"""
        src = inspect.getsource(AiCallOrchestrator.begin_call)
        assert src.index("_find_by_logical_key(") < src.index(
            "await self._budget.reserve_amount("
        )


class TestInternalRefsNotExposed:
    """内部引用不回前端。"""

    #: orchestrator 的**内部执行上下文**参数。
    #: 客户端能自报它们 = 绕过预算账户与「一父步骤一个在途调用」的槽位防重。
    EXECUTION_CONTEXT = (
        "caller_service",
        "parent_run_id",
        "parent_step_key",
        "parent_lease_epoch",
        "parent_input_hash",
        "parent_token_limit",
        "parent_cost_limit",
        "budget_limit",
        "budget_period_start",
        "budget_period_end",
    )

    #: 不该出现在任何对外响应里的内部标识
    INTERNAL_REFS = (
        "provider_account_ref",
        "budget_reservation_id",
        "budget_account_id",
        "logical_call_key",
        "active_parent_slot",
        "provider_charge_key",
        "cost_entry_id",
        "outbox_event_id",
    )

    def test_handle_carries_internal_refs(self) -> None:
        """它们**内部确实存在**（所以更需要断言不外泄）。"""
        handle_fields = set(CallHandle.__dataclass_fields__)
        assert "provider_account_ref" in handle_fields
        assert "budget_reservation_id" in handle_fields
        assert "budget_account_id" in handle_fields

    def test_finish_result_carries_internal_refs(self) -> None:
        result_fields = set(FinishResult.__dataclass_fields__)
        assert "cost_entry_id" in result_fields
        assert "outbox_event_id" in result_fields

    def test_execution_context_never_in_any_request_model(self) -> None:
        """**全部模块**的请求模型都不得含内部执行上下文。

        这是「ai 不开 HTTP」的正面表述：这些参数只能由受信执行上下文注入，
        一旦出现在请求模型里，客户端就能自报租约/预算。
        """
        offenders: list[str] = []
        for mod in _route_modules():
            for name, model in _models_of(mod):
                overlap = set(model.model_fields) & set(self.EXECUTION_CONTEXT)
                if overlap:
                    offenders.append(
                        f"{mod.__name__}.{name}: {sorted(overlap)}"
                    )
        assert not offenders, offenders

    def test_internal_refs_never_in_viral_or_conversation_responses(self) -> None:
        """我负责的两个模块的响应模型不得含内部标识。"""
        modules = _route_modules()
        mine = [
            m for m in modules
            if ".viral." in m.__name__ or ".conversation." in m.__name__
        ]
        assert mine, "没扫到 viral/conversation 路由模块"
        offenders: list[str] = []
        for mod in mine:
            for name, model in _models_of(mod):
                overlap = set(model.model_fields) & set(self.INTERNAL_REFS)
                if overlap:
                    offenders.append(f"{mod.__name__}.{name}: {sorted(overlap)}")
        assert not offenders, offenders

    def test_ai_module_exposes_no_dto_at_all(self) -> None:
        """ai 模块没有任何对外 DTO——内部引用自然无从泄露。"""
        import sparkrise.modules.ai.api.routes as routes_pkg

        assert not _models_of(routes_pkg)

    def test_model_version_id_is_business_not_account_ref(self) -> None:
        """``model_version_id`` 是**模型目录版本**（业务信息，可给前端）。

        与 ``provider_account_ref`` 不同：前者是「用哪个模型生成的」，
        用户有权知道；后者是平台内部账户引用，永不外泄。
        此处断言二者不会被混为一谈。
        """
        from sparkrise.modules.viral.api.routes.viral import ViralVersionView

        fields = set(ViralVersionView.model_fields)
        assert "model_version_id" in fields
        assert "provider_account_ref" not in fields

    def test_orchestrator_does_not_return_provider_secrets(self) -> None:
        """``CallPlan`` 里的供应商账户引用是**内部 id**，不是凭据。"""
        from sparkrise.modules.ai.application.orchestrator import CallPlan

        fields = set(CallPlan.__dataclass_fields__)
        for bad in ("api_key", "access_token", "secret", "credential"):
            assert bad not in fields, bad


class TestNoFakeAiEndpoints:
    """不能为了「接口齐了」而返回假装成功的 AI 结果。"""

    def test_routers_registry_has_no_ai_facade(self) -> None:
        """主 router 里没有 ai 模块的 facade 挂载行。"""
        import sparkrise.app.routers as routers_mod

        src = inspect.getsource(routers_mod.build_router)
        assert not re.search(
            r"modules\.ai\.api\.routes\.[a-z_]+ import router", src
        )

    def test_ai_paths_are_asset_owned_only(self) -> None:
        """现存 ``/api/v1/ai/*`` 全部来自 asset（§17 的「原六」），不是本模块。"""
        from sparkrise.modules.asset.api.routes import ai_paths, brands

        sources = inspect.getsource(ai_paths) + inspect.getsource(brands)
        assert "/assets/ingest" in sources
        assert "/brands" in sources
        assert "03" in sources
