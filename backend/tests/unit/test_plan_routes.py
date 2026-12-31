"""plan 业务路由契约测试（`03` §2 的 PL-01~PL-10）。

断言的是路由层那几条**错了不会报错**的约束：

1. 路径/方法与 `03` 逐条对齐（契约冻结，不能自行发明）
2. 范围取自 ``request.state.auth``，query/body 里不许有 ``tenant_id``
3. 每个路由都有 ``response_model``，模型 ``extra="forbid"``
4. 写接口有幂等键 / ``If-Match``，读接口不创建版本
5. plan 域的 SQL 只碰 ``plan_*`` 表（`AGENTS.md` 硬边界）
"""

from __future__ import annotations

import ast
import inspect
import re
import textwrap

import pytest
from pydantic import BaseModel

from sparkrise.modules.plan.api.routes import contents, plans, scripts, shared
from sparkrise.modules.plan.api.routes.shared import content_fingerprint


def _code_of(fn) -> str:
    """取函数体源码（去掉 docstring），用于断言「代码里有没有写这件事」。"""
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


ALL_MODULES = (plans, contents, scripts)


def _routes():
    for module in ALL_MODULES:
        yield from module.router.routes


class TestRoutesMatchContract:
    """覆盖 `03` §2 的 10 个接口（PL-01 三个方法算三条路由）。"""

    def test_expected_paths(self) -> None:
        paths = {(tuple(sorted(r.methods)), r.path) for r in _routes()}
        expected = {
            (("GET",), "/api/v1/plan/plans"),
            (("POST",), "/api/v1/plan/plans"),
            (("PATCH",), "/api/v1/plan/plans"),
            (("POST",), "/api/v1/plan/plans/{plan_id}/generation-requests"),
            (("GET",), "/api/v1/plan/content-items"),
            (("POST",), "/api/v1/plan/content-items"),
            (("GET",), "/api/v1/plan/content-items/{content_id}"),
            (("PATCH",), "/api/v1/plan/content-items/{content_id}"),
            (
                ("GET",),
                "/api/v1/plan/content-items/{content_id}/script-revisions",
            ),
            (
                ("POST",),
                "/api/v1/plan/content-items/{content_id}/script-revisions",
            ),
            (("POST",), "/api/v1/plan/content-items/{content_id}/confirmations"),
            (
                ("POST",),
                "/api/v1/plan/content-items/{content_id}/reversion-requests",
            ),
            (("POST",), "/api/v1/plan/content-item-batches"),
            (("GET",), "/api/v1/plan/script-revisions/{script_revision_id}"),
            (("POST",), "/api/v1/plan/plans/{plan_id}/export-requests"),
        }
        assert expected.issubset(paths)

    def test_async_endpoints_are_202(self) -> None:
        """`PL-02`/`PL-06`/`PL-08` 是异步受理，必须是 **202** 不是 200。"""
        for suffix in (
            "/generation-requests",
            "/reversion-requests",
            "/export-requests",
        ):
            route = next(r for r in _routes() if r.path.endswith(suffix))
            assert route.status_code == 202, suffix

    def test_create_endpoints_are_201(self) -> None:
        """新建计划/内容项/修订是 **201**。"""
        for path in (
            "/api/v1/plan/plans",
            "/api/v1/plan/content-items",
            "/api/v1/plan/content-items/{content_id}/script-revisions",
        ):
            route = next(
                r for r in _routes() if r.path == path and "POST" in r.methods
            )
            assert route.status_code == 201, path


class TestScopeFromAuth:
    """**范围一律取自认证上下文，不信客户端**（`AC-04`）。"""

    def test_scope_reads_request_state(self) -> None:
        src = _code_of(shared.current_scope)
        assert re.search(r"getattr\(request\.state, .auth.", src)
        assert "actor" in src
        assert re.search(r'getattr\(actor, ["\']scope["\']', src)

    def test_no_tenant_from_query(self) -> None:
        assert not re.search(r"tenant_id\s*:\s*str\s*=\s*Query", inspect.getsource(contents))
        assert not re.search(r"tenant_id\s*:\s*str\s*=\s*Query", inspect.getsource(plans))

    def test_no_tenant_in_request_models(self) -> None:
        """请求模型不得含 ``tenant_id``/``library_id`` 字段。"""
        for module in ALL_MODULES:
            for name, obj in vars(module).items():
                if not (isinstance(obj, type) and issubclass(obj, BaseModel)):
                    continue
                if not obj.__module__.startswith("sparkrise.modules.plan.api"):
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
        """每个 handler 都要 ``scope.require(...)``——漏一个就是裸奔接口。"""
        for route in _routes():
            fn = route.endpoint
            assert "scope.require(" in _code_of(fn), f"{fn.__name__} 未校验能力"


class TestResponseWhitelist:
    """**只返回白名单字段，不序列化 ORM/dict**。"""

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
                if not obj.__module__.startswith("sparkrise.modules.plan.api"):
                    continue
                cfg = getattr(obj, "model_config", {})
                assert cfg.get("extra") == "forbid", f"{name} 未 forbid extra"

    def test_no_raw_dict_response(self) -> None:
        for fn in (
            plans.list_plans,
            contents.list_content_items,
            scripts.get_script_revision,
        ):
            src = _code_of(fn)
            assert "return rows" not in src, fn.__name__
            assert "return out" not in src, fn.__name__


class TestWriteSafety:
    """写接口的幂等 / 乐观并发。"""

    def test_mutations_use_if_match_or_idempotency(self) -> None:
        cases = {
            contents.update_content_item: "if_match_revision(request)",
            contents.create_script_revision: "if_match_revision(request)",
            contents.confirm_script: "if_match_revision(request)",
            contents.request_reversion: "if_match_revision(request)",
            contents.create_content_item: "idempotency_key(request",
            plans.create_plan: "idempotency_key(request",
            plans.request_plan_generation: "idempotency_key(request",
            plans.request_plan_export: "idempotency_key(request",
        }
        for fn, needle in cases.items():
            assert needle in _code_of(fn), fn.__name__

    def test_reversion_forces_reconfirmation(self) -> None:
        """`PL-06`：**不复用旧批准**——回退必须置 ``requires_reconfirmation = 1``。"""
        src = _code_of(contents.request_reversion)
        assert "requires_reconfirmation = 1" in src
        assert "plan.revert" in src

    def test_reversion_blocks_active_production(self) -> None:
        """`PL-06`：回退前保护生产引用（本域状态投影）。"""
        src = _code_of(contents.request_reversion)
        assert "in_production" in src
        assert "HIER_ACTIVE_REFERENCE" in src

    def test_manual_create_does_not_touch_confirmation(self) -> None:
        """`PL-09` POST：**不伪造确认、不触发生成**。"""
        src = _code_of(contents.create_content_item)
        assert "confirmed_script_revision_id" not in src
        assert "WorkflowRunRepository" not in src
        assert "Outbox" not in src

    def test_batch_limits_to_100(self) -> None:
        """`PL-10`：同一 plan 单批最多 100 项（超限拒绝，不截断）。"""
        assert contents.BATCH_LIMIT == 100
        src = _code_of(contents.apply_content_item_batch)
        assert "BATCH_LIMIT" in src
        assert "FOR UPDATE" in src  # 先锁父 plan
        assert "sorted(" in src  # 稳定锁序

    def test_batch_rejects_delete_in_production(self) -> None:
        src = _code_of(contents.apply_content_item_batch)
        assert "HIER_ACTIVE_REFERENCE" in src

    def test_confirm_checks_fingerprint(self) -> None:
        """`PL-05`：确认要核对**内容指纹**，不能只认 id。

        指纹走 ``content_fingerprint`` 这一唯一入口——与 `PL-07` 返回值
        同源，否则「前端拿到的指纹」与「确认比对的指纹」可能是两个值。
        """
        src = _code_of(contents.confirm_script)
        assert "content_fingerprint" in src
        assert "input_hash" in src
        assert "RevisionMismatchError" in src

    def test_revision_pointer_backfilled_after_create(self) -> None:
        """`PL-04`：循环外键顺序——先建修订，再切指针。"""
        src = _code_of(contents.create_script_revision)
        assert src.index("revisions.create") < src.index("set_current_script")


class TestReadOnlyEndpoints:
    """`03` 原文「GET 从不自动新建」。"""

    def test_get_detail_does_not_create(self) -> None:
        for fn in (
            contents.get_content_item,
            scripts.get_script_revision,
            plans.list_plans,
            contents.list_script_revisions,
            contents.list_content_items,
        ):
            src = _code_of(fn)
            assert ".create(" not in src, fn.__name__
            assert "INSERT INTO" not in src, fn.__name__


class TestPlanDomainSqlIsolation:
    """plan 路由的 SQL **只碰 plan_* 表**（AGENTS.md 禁止跨模块 SQL）。"""

    def test_only_plan_tables(self) -> None:
        tables: set[str] = set()
        for module in (*ALL_MODULES, shared):
            src = inspect.getsource(module)
            for sql in re.findall(r'"[^"]*(?:SELECT|INSERT INTO|UPDATE|FROM)[^"]*"', src):
                for table in re.findall(
                    r"\b(?:FROM|JOIN|INTO|UPDATE)\s+`?([a-z0-9_]+)`?", sql, re.I
                ):
                    if table.lower() in {"dual", "information_schema"}:
                        continue
                    tables.add(table.lower())
        foreign = {
            t
            for t in tables
            if "_" in t and not t.startswith("plan_")
        }
        assert not foreign, f"plan 路由引用了非本模块表：{sorted(foreign)}"


# ---------------------------------------------------------------------------
# content_hash：前端**不要自己算**指纹
# ---------------------------------------------------------------------------


def _revision_row(
    script_revision_id: str = "sr_1",
    *,
    title: str = "T",
    script: str = "正文",
    storyboard: object = None,
) -> dict:
    """一行 ``plan_script_revision``（字段与仓储 ``get`` 返回对齐）。"""
    from datetime import UTC, datetime

    ts = datetime(2026, 12, 11, tzinfo=UTC)
    return {
        "script_revision_id": script_revision_id,
        "content_id": "ct_1",
        "version_no": 1,
        "title": title,
        "script": script,
        "storyboard": storyboard,
        "bgm_suggestion": None,
        "cover_suggestion": None,
        "input_hash": None,
        "source_service": None,
        "source_version_id": None,
        "status": "draft",
        "confirmed_by": None,
        "confirmed_at": None,
        "revision": 1,
        "created_at": ts,
        "updated_at": ts,
    }


def _install_plan_fakes(monkeypatch, *, revision_row: dict, item_row: dict | None = None):
    """把两个路由模块的 DB 依赖换成内存假实现（不起库）。"""
    from contextlib import asynccontextmanager

    from sparkrise.modules.plan.infrastructure.persistence.repositories import (
        script_fingerprint,
    )

    class _Db:
        async def commit(self) -> None:
            return None

    @asynccontextmanager
    async def _scope(_engine):  # type: ignore[no-untyped-def]
        yield _Db()

    class _Scope:
        tenant_id = "t1"
        account_id = "ac_1"
        workspace_id = "ws_1"
        library_id = "lib_1"

        def require(self, capability) -> None:  # type: ignore[no-untyped-def]
            return None

    class _Revisions:
        async def get(self, db, *, tenant_id, script_revision_id):  # type: ignore[no-untyped-def]
            if script_revision_id == revision_row["script_revision_id"]:
                return dict(revision_row)
            return None

        async def create(self, db, **kwargs):  # type: ignore[no-untyped-def]
            return {
                "script_revision_id": "sr_new",
                "version_no": 2,
                "title": kwargs["title"],
                "script": kwargs["script"],
                "storyboard": kwargs["storyboard"],
            }

    class _Items:
        def __init__(self) -> None:
            self.confirmed: dict | None = None

        async def get(self, db, *, tenant_id, content_id):  # type: ignore[no-untyped-def]
            return item_row

        async def set_current_script(self, db, **kwargs):  # type: ignore[no-untyped-def]
            return {"requires_reconfirmation": True}

        async def confirm_script(self, db, **kwargs):  # type: ignore[no-untyped-def]
            self.confirmed = kwargs
            return {
                "confirmed_hash": script_fingerprint(
                    revision_row["title"],
                    revision_row["script"],
                    revision_row["storyboard"],
                ).hex()
            }

    items = _Items()
    for module in (contents, scripts):
        monkeypatch.setattr(module, "current_scope", lambda request: _Scope())
        monkeypatch.setattr(module, "session_scope", _scope)
        monkeypatch.setattr(module, "engine_of", lambda request: None)
        monkeypatch.setattr(module, "ScriptRevisionRepository", _Revisions)
    monkeypatch.setattr(contents, "ContentItemRepository", lambda: items)
    monkeypatch.setattr(contents, "if_match_revision", lambda request: 1)
    return items


class TestContentHashExposed:
    """`PL-07`/`PL-04` 必须**把内容指纹直接给前端**。

    让前端复刻 ``sha256(json.dumps(...))`` 是不可行的：Python 与 JS 的
    JSON 序列化在浮点上不一致（``1.0`` vs ``1``），分镜里只要有一个浮点数
    （如时长 3.0 秒），前端算出的指纹就永远与后端不同 → 确认恒 409。
    """

    def test_pl07_returns_hex_content_hash(self, monkeypatch) -> None:
        import asyncio

        _install_plan_fakes(monkeypatch, revision_row=_revision_row())
        view = asyncio.run(scripts.get_script_revision("sr_1", None))
        assert len(view.content_hash) == 64
        int(view.content_hash, 16)  # 必须是 hex

    def test_pl07_hash_usable_for_confirmation(self, monkeypatch) -> None:
        """**核心回归**：前端拿到的 ``content_hash`` 原样回传就能确认（不 409）。"""
        import asyncio

        items = _install_plan_fakes(
            monkeypatch,
            revision_row=_revision_row(),
            item_row={
                "content_id": "ct_1",
                "deleted_at": None,
                "current_script_revision_id": "sr_1",
            },
        )
        view = asyncio.run(scripts.get_script_revision("sr_1", None))
        result = asyncio.run(
            contents.confirm_script(
                "ct_1",
                contents.ConfirmationRequest(
                    script_revision_id="sr_1", input_hash=view.content_hash
                ),
                None,
            )
        )
        assert result.status == "confirmed"
        assert result.confirmed_hash == view.content_hash

        # 反向锚点：错指纹必须 409，否则上面的断言就是空的
        from sparkrise.common.contracts.errors import RevisionMismatchError

        with pytest.raises(RevisionMismatchError):
            asyncio.run(
                contents.confirm_script(
                    "ct_1",
                    contents.ConfirmationRequest(
                        script_revision_id="sr_1", input_hash="0" * 64
                    ),
                    None,
                )
            )

    def test_float_storyboard_hash_matches_backend(self, monkeypatch) -> None:
        """含浮点分镜：返回值与后端自算值一致（防序列化漂移）。"""
        import asyncio

        from sparkrise.modules.plan.infrastructure.persistence.repositories import (
            script_fingerprint,
        )

        storyboard = [{"shot": 1, "duration": 3.0}]
        row = _revision_row(storyboard=storyboard)
        _install_plan_fakes(monkeypatch, revision_row=row)
        view = asyncio.run(scripts.get_script_revision("sr_1", None))
        assert view.content_hash == script_fingerprint("T", "正文", storyboard).hex()
        # 浮点在 Python 序列化里保留 ``3.0``——这正是 JS 算不对的地方
        import json

        assert "3.0" in json.dumps(
            {"title": "T", "script": "正文", "storyboard": storyboard},
            ensure_ascii=False,
            sort_keys=True,
        )

    def test_float_storyboard_confirmation_passes(self, monkeypatch) -> None:
        import asyncio

        _install_plan_fakes(
            monkeypatch,
            revision_row=_revision_row(storyboard=[{"duration": 3.0}]),
            item_row={
                "content_id": "ct_1",
                "deleted_at": None,
                "current_script_revision_id": "sr_1",
            },
        )
        view = asyncio.run(scripts.get_script_revision("sr_1", None))
        result = asyncio.run(
            contents.confirm_script(
                "ct_1",
                contents.ConfirmationRequest(
                    script_revision_id="sr_1", input_hash=view.content_hash
                ),
                None,
            )
        )
        assert result.confirmed_hash == view.content_hash

    def test_pl04_create_returns_content_hash(self, monkeypatch) -> None:
        """`PL-04` POST 直接回指纹：省掉「新建 → GET → 才能确认」的往返。"""
        import asyncio

        from sparkrise.modules.plan.infrastructure.persistence.repositories import (
            script_fingerprint,
        )

        _install_plan_fakes(
            monkeypatch,
            revision_row=_revision_row(),
            item_row={
                "content_id": "ct_1",
                "deleted_at": None,
                "workspace_id": "ws_1",
                "library_id": "lib_1",
                "business_node_id": "bn_1",
                "current_script_revision_id": "sr_1",
            },
        )
        body = contents.CreateRevisionRequest(
            title="新标题", script="新正文", storyboard=[{"duration": 3.0}]
        )
        created = asyncio.run(contents.create_script_revision("ct_1", body, None))
        assert created.content_hash == script_fingerprint(
            "新标题", "新正文", [{"duration": 3.0}]
        ).hex()
        assert len(created.content_hash) == 64


class TestContentHashStableAcrossViews:
    """**同一版本只能有一个指纹**。

    前端把 `PL-04` 响应里的 ``content_hash`` 写进修订历史前缀，
    点开该版本后再用 `PL-07` 的值覆盖同一个 key。两条路径若归一化不同
    （DB 的 JSON 文本 vs 已解析对象），用户会看到「同一版本两个指纹」，
    误以为内容被改了。所以这里用**模拟 DB 往返**（写 JSON 文本、读时解析）
    把两条路径钉在一起。
    """

    @pytest.mark.parametrize(
        "storyboard",
        [None, [], [{"shot": 1, "duration": 3.0}], {"scenes": [{"duration": 2.5}]}],
        ids=["null", "empty-list", "list-with-float", "dict"],
    )
    def test_create_and_get_same_hash(self, monkeypatch, storyboard) -> None:
        import asyncio
        import json
        from contextlib import asynccontextmanager
        from datetime import UTC, datetime

        from sparkrise.common.contracts.errors import RevisionMismatchError

        ts = datetime(2026, 12, 11, tzinfo=UTC)
        store: dict[str, dict] = {}

        class _Db:
            async def commit(self) -> None:
                return None

        @asynccontextmanager
        async def _scope(_engine):  # type: ignore[no-untyped-def]
            yield _Db()

        class _Scope:
            tenant_id = "t1"
            account_id = "ac_1"
            workspace_id = "ws_1"
            library_id = "lib_1"

            def require(self, capability) -> None:  # type: ignore[no-untyped-def]
                return None

        def _read_back(row: dict) -> dict:
            """模拟 DB：JSON 列读出来是**文本**，仓储 ``get`` 会解析。"""
            out = dict(row)
            raw = out.get("storyboard")
            if isinstance(raw, (str, bytes)):
                out["storyboard"] = json.loads(raw)
            return out

        class _Revisions:
            async def create(self, db, **kwargs):  # type: ignore[no-untyped-def]
                rid = "sr_new"
                store[rid] = {
                    "script_revision_id": rid,
                    "content_id": kwargs["content_id"],
                    "version_no": 2,
                    "title": kwargs["title"],
                    "script": kwargs["script"],
                    # 落库形态：JSON 文本（与仓储 ``CAST(:sb AS JSON)`` 一致）
                    "storyboard": json.dumps(
                        kwargs["storyboard"] or {}, ensure_ascii=False, sort_keys=True
                    ),
                    "bgm_suggestion": kwargs.get("bgm_suggestion"),
                    "cover_suggestion": kwargs.get("cover_suggestion"),
                    "input_hash": None,
                    "source_service": None,
                    "source_version_id": None,
                    "status": "draft",
                    "confirmed_by": None,
                    "confirmed_at": None,
                    "revision": 1,
                    "created_at": ts,
                    "updated_at": ts,
                }
                return {"script_revision_id": rid, "version_no": 2}

            async def get(self, db, *, tenant_id, script_revision_id):  # type: ignore[no-untyped-def]
                row = store.get(script_revision_id)
                return None if row is None else _read_back(row)

        class _Items:
            async def get(self, db, *, tenant_id, content_id):  # type: ignore[no-untyped-def]
                return {
                    "content_id": content_id,
                    "deleted_at": None,
                    "workspace_id": "ws_1",
                    "library_id": "lib_1",
                    "business_node_id": "bn_1",
                    "current_script_revision_id": "sr_new",
                }

            async def set_current_script(self, db, **kwargs):  # type: ignore[no-untyped-def]
                return {"requires_reconfirmation": True}

            async def confirm_script(self, db, **kwargs):  # type: ignore[no-untyped-def]
                row = _read_back(next(iter(store.values())))
                return {
                    "confirmed_hash": content_fingerprint(
                        row["title"], row["script"], row["storyboard"]
                    ).hex()
                }

        for module in (contents, scripts):
            monkeypatch.setattr(module, "current_scope", lambda request: _Scope())
            monkeypatch.setattr(module, "session_scope", _scope)
            monkeypatch.setattr(module, "engine_of", lambda request: None)
            monkeypatch.setattr(module, "ScriptRevisionRepository", _Revisions)
        monkeypatch.setattr(contents, "ContentItemRepository", lambda: _Items())
        monkeypatch.setattr(contents, "if_match_revision", lambda request: 1)

        created = asyncio.run(
            contents.create_script_revision(
                "ct_1",
                contents.CreateRevisionRequest(
                    title="第 2 版", script="正文 B", storyboard=storyboard
                ),
                None,
            )
        )
        view = asyncio.run(scripts.get_script_revision(created.script_revision_id, None))

        # 1) 两个视图对同一版本给出**同一个**指纹
        assert created.content_hash == view.content_hash, storyboard

        # 2) 该指纹拿去 PL-05 确认必须通过（三处同源：PL-04 / PL-07 / PL-05）
        result = asyncio.run(
            contents.confirm_script(
                "ct_1",
                contents.ConfirmationRequest(
                    script_revision_id=created.script_revision_id,
                    input_hash=created.content_hash,
                ),
                None,
            )
        )
        assert result.confirmed_hash == view.content_hash
        with pytest.raises(RevisionMismatchError):
            asyncio.run(
                contents.confirm_script(
                    "ct_1",
                    contents.ConfirmationRequest(
                        script_revision_id=created.script_revision_id,
                        input_hash="f" * 64,
                    ),
                    None,
                )
            )


class TestSingleFingerprintEntrypoint:
    """**指纹只有一个入口**（``shared.content_fingerprint``）。

    分散调用 ``script_fingerprint`` 就会有「一处解析了 storyboard、
    另一处没解析」的分叉；集中到一个函数，才不会出现同版本两个指纹。
    """

    def test_routes_do_not_call_script_fingerprint_directly(self) -> None:
        for module in (contents, scripts):
            assert "script_fingerprint(" not in inspect.getsource(module), module.__name__

    def test_helper_accepts_json_text_and_objects(self) -> None:
        """DB 的 JSON 文本与已解析对象必须算出同一个指纹。"""
        assert content_fingerprint(
            "T", "正文", '[{"duration": 3.0}]'
        ) == content_fingerprint("T", "正文", [{"duration": 3.0}])
        assert content_fingerprint("T", "正文", "{}") == content_fingerprint(
            "T", "正文", None
        )
        assert content_fingerprint("T", "正文", None) == content_fingerprint(
            "T", "正文", []
        )
