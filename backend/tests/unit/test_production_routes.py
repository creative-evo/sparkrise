"""production 业务路由契约测试（`03` §2 的 PR-01~PR-09）。

除了通用的「范围/白名单/幂等」三条，这里额外锁死 production 特有的
**点数三段式**：

| 阶段 | 谁做 | 断言 |
| --- | --- | --- |
| 报价 | 路由（校验 + 带进 run） | 缺价直接拒，``quoted_points`` 必须 > 0 |
| 冻结 | 路由（``reserve_points``） | 必须在 ``create`` **之后**、提交**之前** |
| 结算 | **worker，不在路由** | 路由源码里不得出现 ``settle`` |

如果哪天有人在路由里「顺手把点数扣了」，`test_no_settle_in_routes` 会立刻红。
"""

from __future__ import annotations

import ast
import inspect
import re
import textwrap
from datetime import datetime

import pytest
from pydantic import BaseModel

from sparkrise.common.contracts.errors import ValidationError
from sparkrise.modules.production.api.routes import edits, shared, tasks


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


ALL_MODULES = (tasks, edits)


def _routes():
    for module in ALL_MODULES:
        yield from module.router.routes


class TestRoutesMatchContract:
    """覆盖 `03` §2 的 9 个接口。"""

    def test_expected_paths(self) -> None:
        paths = {(tuple(sorted(r.methods)), r.path) for r in _routes()}
        expected = {
            (("POST",), "/api/v1/production/generation-tasks"),
            (("GET",), "/api/v1/production/generation-tasks"),
            (("GET",), "/api/v1/production/generation-tasks/{task_id}"),
            (("POST",), "/api/v1/production/edit-versions"),
            (("GET",), "/api/v1/production/edit-versions"),
            (("GET",), "/api/v1/production/edit-versions/{edit_id}"),
            (("PATCH",), "/api/v1/production/edit-versions/{edit_id}"),
            (
                ("POST",),
                "/api/v1/production/edit-versions/{edit_id}/confirmation-requests",
            ),
            (
                ("POST",),
                "/api/v1/production/edit-versions/{edit_id}"
                "/shot-regeneration-requests",
            ),
            (
                ("POST",),
                "/api/v1/production/edit-versions/{edit_id}"
                "/audio-generation-requests",
            ),
        }
        assert expected.issubset(paths)

    def test_async_requests_are_202(self) -> None:
        """`PR-01`/`PR-06`/`PR-07`/`PR-08` 都是「受理 + run」，必须 202。"""
        for suffix in (
            "/generation-tasks",
            "/confirmation-requests",
            "/shot-regeneration-requests",
            "/audio-generation-requests",
        ):
            route = next(
                r
                for r in _routes()
                if r.path.endswith(suffix) and "POST" in r.methods
            )
            assert route.status_code == 202, suffix

    def test_create_edit_version_is_201(self) -> None:
        route = next(
            r
            for r in _routes()
            if r.path == "/api/v1/production/edit-versions" and "POST" in r.methods
        )
        assert route.status_code == 201


class TestScopeFromAuth:
    def test_scope_reads_request_state(self) -> None:
        src = _code_of(shared.current_scope)
        assert re.search(r"getattr\(request\.state, .auth.", src)
        assert "actor" in src
        assert re.search(r'getattr\(actor, ["\']scope["\']', src)

    def test_no_tenant_from_query(self) -> None:
        for module in ALL_MODULES:
            assert not re.search(
                r"tenant_id\s*:\s*str\s*=\s*Query", inspect.getsource(module)
            )

    def test_no_tenant_in_request_models(self) -> None:
        for module in ALL_MODULES:
            for name, obj in vars(module).items():
                if not (isinstance(obj, type) and issubclass(obj, BaseModel)):
                    continue
                if not obj.__module__.startswith("sparkrise.modules.production.api"):
                    continue
                if not name.endswith("Request"):
                    continue
                fields = set(getattr(obj, "model_fields", {}))
                assert "tenant_id" not in fields, f"{name} 含 tenant_id 字段"
                assert "workspace_id" not in fields, f"{name} 含 workspace_id 字段"

    def test_capability_checked(self) -> None:
        src = _code_of(shared.Scope.require)
        assert "not in self.capabilities" in src
        assert "AUTH_SCOPE_MISSING" in src

    def test_every_handler_requires_capability(self) -> None:
        for route in _routes():
            assert "scope.require(" in _code_of(route.endpoint), route.path


class TestResponseWhitelist:
    def test_all_routes_have_response_model(self) -> None:
        for route in _routes():
            assert getattr(route, "response_model", None) is not None, route.path

    def test_models_forbid_extra(self) -> None:
        for module in ALL_MODULES:
            for name, obj in vars(module).items():
                if not (isinstance(obj, type) and issubclass(obj, BaseModel)):
                    continue
                if obj is BaseModel:
                    continue
                if not obj.__module__.startswith("sparkrise.modules.production.api"):
                    continue
                cfg = getattr(obj, "model_config", {})
                assert cfg.get("extra") == "forbid", f"{name} 未 forbid extra"

    def test_no_private_url_in_task_views(self) -> None:
        """`PR-02` 原文「不返回私有永久URL」。"""
        for model in (tasks.GenerationTaskSummary, tasks.GenerationTaskDetail):
            fields = set(model.model_fields)
            assert not {f for f in fields if f.endswith("_url")}, model.__name__
        assert "output_key" not in tasks.GenerationTaskSummary.model_fields

    def test_no_raw_dict_response(self) -> None:
        for fn in (
            tasks.list_generation_tasks,
            tasks.get_generation_task,
            edits.list_edit_versions,
            edits.get_edit_version,
        ):
            src = _code_of(fn)
            assert "return rows" not in src, fn.__name__

    def test_list_response_has_summary(self) -> None:
        """`FE-P04-01`：列表响应带 `summary.by_status`，供首页工作台「生成中任务」计数。"""
        assert "summary" in tasks.GenerationTaskListResponse.model_fields


class TestPointsThreeStage:
    """点数三段式的**顺序与归属**。"""

    def test_reserve_after_create_before_commit(self) -> None:
        """先建任务（拿到 task_id / revision），再冻结。"""
        src = _code_of(tasks.create_generation_task)
        assert src.index("tasks.create") < src.index("reserve_points")
        # 冻结必须在同一个事务里提交，否则出现「任务在跑但没冻结点数」
        # （幂等命中分支会提前 commit，所以看**最后一次**提交）
        assert src.index("reserve_points") < src.rindex("await db.commit()")

    def test_reserved_points_come_from_quote(self) -> None:
        src = _code_of(tasks.create_generation_task)
        assert "reserved_points=body.quote.quoted_points" in src

    def test_no_settle_in_routes(self) -> None:
        """**路由层绝不结算**——settle 只能由 worker 成功回调驱动。"""
        for module in ALL_MODULES:
            src = inspect.getsource(module)
            assert "settle(" not in src
            assert "billing_command_id=" not in src

    def test_quote_is_required(self) -> None:
        """`PR-01`：报价确认是必填项，缺价不发请求。"""
        assert "quote" in tasks.CreateGenerationTaskRequest.model_fields
        quote_fields = tasks.Quote.model_fields
        assert quote_fields["quoted_points"].metadata
        src = _code_of(tasks.create_generation_task)
        assert "_validate(body)" in src
        assert "POLICY_MISSING" in _code_of(tasks._validate)

    def test_billing_state_explains_settlement(self) -> None:
        """详情必须区分「已出片未结算」——不能只看 ``status='ready'``。"""
        src = _code_of(tasks._billing_state)
        assert "billing_command_id" in src
        assert "reserved" in src and "settled" in src

    def test_action_pricing_guard_on_regen(self) -> None:
        """`PR-07`/`PR-08`：未配置动作定价不发供应商请求（503 E0011）。"""
        for fn in (edits.request_shot_regeneration, edits.request_audio_generation):
            src = _code_of(fn)
            assert "_require_priced(" in src, fn.__name__
        guard = _code_of(edits._require_priced)
        assert "PolicyNotConfiguredError" in guard
        assert "POLICY_MISSING" in guard


class TestWriteSafety:
    def test_mutations_use_idempotency_or_if_match(self) -> None:
        cases = {
            tasks.create_generation_task: "idempotency_key(request",
            edits.create_edit_version: "idempotency_key(request",
            edits.confirm_edit_version: "idempotency_key(request",
            edits.request_shot_regeneration: "idempotency_key(request",
            edits.request_audio_generation: "idempotency_key(request",
            edits.update_edit_version: "if_match_revision(request)",
            edits.confirm_edit_version: "if_match_revision(request)",
        }
        for fn, needle in cases.items():
            assert needle in _code_of(fn), fn.__name__

    def test_timeline_written_in_one_cas(self) -> None:
        """`PR-05`：轨道/样式/字幕同一次 CAS（分三次会写出中间态）。"""
        src = _code_of(edits.update_edit_version)
        assert src.count("update_timeline") == 1
        assert "expected_revision=expected" in src

    def test_audio_binds_expected_revision(self) -> None:
        """`PR-08`：不覆盖并发修改——``expected_revision`` 必须对得上。"""
        src = _code_of(edits.request_audio_generation)
        assert "body.expected_revision != current" in src
        assert "REVISION_CONFLICT" in src

    def test_shot_regen_binds_parent_revision(self) -> None:
        src = _code_of(edits.request_shot_regeneration)
        assert "parent_edit_revision=body.parent_edit_revision" in src

    def test_confirmation_registers_render_run(self) -> None:
        """`PR-06`：登记 run 并把编辑打到 ``rendering``（render_run_id 外键）。"""
        src = _code_of(edits.confirm_edit_version)
        assert "render_run_id = :rid" in src
        assert "status = 'rendering'" in src


class TestReadOnlyEndpoints:
    """`03`：「GET 从不自动新建」（`PR-04`/`PR-09` 都写了这句）。"""

    def test_get_does_not_create_version(self) -> None:
        for fn in (
            edits.get_edit_version,
            edits.list_edit_versions,
            tasks.get_generation_task,
            tasks.list_generation_tasks,
        ):
            src = _code_of(fn)
            assert ".create(" not in src, fn.__name__
            assert "INSERT INTO" not in src, fn.__name__

    def test_list_requires_scope_selector(self) -> None:
        """`PR-09`：``task_id`` 或 ``artifact_id`` 至少给一个。"""
        src = _code_of(edits.list_edit_versions)
        assert "task_id 或 artifact_id" in src


class TestCursorPaging:
    def test_cursor_roundtrip(self) -> None:
        stamp = datetime(2026, 12, 11, 10, 0, 0)
        cursor = shared.encode_cursor(stamp, "ptk_1")
        assert shared.decode_cursor(cursor) == (stamp, "ptk_1")

    def test_bad_cursor_rejected(self) -> None:
        with pytest.raises(ValidationError):
            shared.decode_cursor("not-a-cursor")

    def test_lists_use_keyset(self) -> None:
        for fn in (tasks.list_generation_tasks, edits.list_edit_versions):
            src = _code_of(fn)
            assert "decode_cursor" in src
            assert "created_at < :c_at" in src
            assert "OFFSET" not in src.upper()


class TestProductionDomainSqlIsolation:
    """production 路由的 SQL **只碰 production_* 表**。"""

    def test_only_production_tables(self) -> None:
        tables: set[str] = set()
        for module in (*ALL_MODULES, shared):
            src = inspect.getsource(module)
            for sql in re.findall(
                r'"[^"]*(?:SELECT|INSERT INTO|UPDATE|FROM)[^"]*"', src
            ):
                for table in re.findall(
                    r"\b(?:FROM|JOIN|INTO|UPDATE)\s+`?([a-z0-9_]+)`?", sql, re.I
                ):
                    if table.lower() in {"dual", "information_schema"}:
                        continue
                    tables.add(table.lower())
        foreign = {t for t in tables if "_" in t and not t.startswith("production_")}
        assert not foreign, f"production 路由引用了非本模块表：{sorted(foreign)}"
