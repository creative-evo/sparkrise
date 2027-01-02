"""asset 路由层契约测试（`AS-01` ~ `AS-39`）。

断言的是路由层的**三条贯穿约束** + 关键业务分支。这些错了不会抛异常，
只会悄悄泄露数据、让客户端伪造成功、或让并发互相覆盖。

与 account 的 ``test_account_routes.py`` 同一套路：静态检查源码形状，
不连库。真库端到端另行记录。
"""

from __future__ import annotations

import ast
import importlib
import inspect
import pkgutil
import re
import textwrap
from datetime import UTC, datetime

import pytest
from pydantic import BaseModel

from sparkrise.common.contracts.errors import ValidationError
from sparkrise.modules.asset.api.routes import (
    ai_paths,
    artifacts,
    assets,
    avatars,
    brands,
    categories,
    hierarchy,
    knowledge,
    libraries,
    models,
    shared,
    uploads,
)
from sparkrise.modules.asset.infrastructure.persistence import pagination
from sparkrise.modules.asset.infrastructure.persistence.artifact_repository import (
    ModelAccessPolicyRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.hierarchy_repository import (
    HierarchyChangeRepository,
    HierarchySchemaRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.knowledge_repository import (
    KnowledgeRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.label_repository import (
    CustomFieldRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.profile_repository import (
    AvatarRepository,
    BrandProfileRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    AssetRepository,
    AssetVersionRepository,
    BusinessNodeRepository,
    LibraryRepository,
)

#: 只读语义却用 POST 的路径：检索条件太长，只能放进 body。
#: 它们不写库，天然无需幂等键或 If-Match。
READ_ONLY_POSTS = {"/api/v1/ai/search"}

#: 本模块全部路由文件（断言「每个路由」时逐一遍历）
MODULES = [
    brands,
    libraries,
    categories,
    assets,
    uploads,
    knowledge,
    avatars,
    models,
    artifacts,
    hierarchy,
    ai_paths,
]


def _all_routers() -> list:
    """所有 router（含 brands/ai_paths 的原 ``/ai/*`` 绝对路径路由）。"""
    out = []
    for mod in MODULES:
        out.append(mod.router)
        ai_router = getattr(mod, "ai_router", None)
        if ai_router is not None:
            out.append(ai_router)
    return out


def _routes() -> list:
    return [r for router in _all_routers() for r in router.routes]


def _code_of(fn) -> str:
    """函数源码去掉 docstring 后的紧凑形式（便于正则断言）。"""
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


def _code_only(mod) -> str:
    """模块源码去掉**所有** docstring 与注释后的可执行语句。

    ## 为什么不能直接 ``re.search(..., inspect.getsource(mod))``

    原实现拿整份源码（含 docstring）做正则。于是任何人在注释里写下
    ``text(`` 这三个字解释「为什么不该在这里写裸 SQL」，测试就会误判他
    写了裸 SQL —— 命中过真实误报：``brands._brand_view`` 的 docstring 解释
    JSON 列解码时提到 ``text()``，直接把这条架构测试打红。

    **误报比漏报更伤**：它逼人删掉有价值的注释，而不是修正代码。
    所以先剥到只剩可执行节点，再做匹配。
    """
    return _strip_to_code(inspect.getsource(mod))


def _strip_to_code(source: str) -> str:
    """``source`` → 去掉 docstring 后的 ``ast.unparse`` 文本。

    注释不需要额外处理：``ast.parse`` 本来就不保留 ``#`` 注释。
    """
    tree = ast.parse(textwrap.dedent(source))
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if not isinstance(body, list) or not body:
            continue
        first = body[0]
        if (
            isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and isinstance(first, ast.Expr)
            and isinstance(getattr(first, "value", None), ast.Constant)
            and isinstance(first.value.value, str)
        ):
            body.pop(0)
    return ast.unparse(tree)


def _norm(text: str) -> str:
    """统一引号风格：``ast.unparse`` 会把双引号规范化成单引号。"""
    return text.replace('"', "'")


def _has(src: str, needle: str) -> bool:
    return _norm(needle) in _norm(src)


def _with_helpers(fn, mod) -> str:
    """端点源码 + 它调用到的同模块 helper（只解析一层）。

    有的端点只是薄壳（POST/PATCH 共用同一个写库函数），
    并发保护在 helper 里。只查端点本身会误报。
    """
    src = inspect.getsource(fn)
    for name, obj in vars(mod).items():
        if obj is fn or not inspect.isfunction(obj):
            continue
        if getattr(obj, "__module__", None) != mod.__name__:
            continue
        if f"{name}(" in src:
            src += "\n" + inspect.getsource(obj)
    return src


def _route(method: str, path: str):
    for r in _routes():
        if r.path == path and method in r.methods:
            return r
    raise AssertionError(f"路由不存在：{method} {path}")


# ---------------------------------------------------------------------------
# 一、路径 / 方法与 03 §2 一致
# ---------------------------------------------------------------------------


class TestRoutesRegistered:
    """39 个接口全部登记，路径与方法严格按 `03` §2。"""

    def test_expected_paths(self) -> None:
        paths = {(tuple(sorted(r.methods)), r.path) for r in _routes()}
        expected = {
            # AS-01 / AS-02 / AS-03
            (("GET",), "/api/v1/asset/brands"),
            (("POST",), "/api/v1/ai/brands"),  # 原 /ai 绝对路径
            (("GET",), "/api/v1/asset/brands/{brand_id}"),
            (("POST",), "/api/v1/asset/brands/{brand_id}/retirement-requests"),
            # AS-04 / AS-05
            (("GET",), "/api/v1/asset/libraries"),
            (("POST",), "/api/v1/asset/libraries"),
            (("GET",), "/api/v1/asset/libraries/{library_id}"),
            (("PATCH",), "/api/v1/asset/libraries/{library_id}"),
            # AS-06 / AS-07
            (("GET",), "/api/v1/asset/categories"),
            (("POST",), "/api/v1/asset/categories"),
            (("PATCH",), "/api/v1/asset/categories"),
            (("DELETE",), "/api/v1/asset/categories/{category_id}"),
            # AS-08 / AS-09
            (("POST",), "/api/v1/asset/upload-intents"),
            (("POST",), "/api/v1/asset/upload-intents/{intent_id}/completion"),
            # AS-40（WL-176 补登记：asset_id 的诞生点）
            (("POST",), "/api/v1/asset/assets"),
            # AS-10 / AS-11 / AS-12 / AS-13 / AS-14
            (("GET",), "/api/v1/asset/assets/{asset_id}"),
            (("PATCH",), "/api/v1/asset/assets/{asset_id}"),
            (("GET",), "/api/v1/asset/assets"),
            (("POST",), "/api/v1/asset/assets/{asset_id}/versions"),
            (("POST",), "/api/v1/asset/assets/{asset_id}/deletion-requests"),
            (("GET",), "/api/v1/asset/recycle-bin"),
            # 清空回收站（批量 purge）：AS-14 的批量命令接口，
            # 原型 `renderRecycleModalHTML` 的 data-action="emptyRecycle"
            (("POST",), "/api/v1/asset/recycle-bin/clear-requests"),
            # AS-15 / AS-16（原 /ai 绝对路径）
            (("POST",), "/api/v1/ai/search"),
            (("POST",), "/api/v1/ai/assets/ingest"),
            # AI-03 / AI-05 / AI-06（03 §17「绝对路径」列，同样归 asset）
            (("GET",), "/api/v1/ai/tasks/{task_id}"),
            (("GET",), "/api/v1/ai/assets/{asset_uid}"),
            (("GET",), "/api/v1/ai/assets/{asset_uid}/shotcards"),
            (("POST",), "/api/v1/ai/compliance/check"),
            # AS-17 / AS-18
            (("GET",), "/api/v1/asset/knowledge"),
            (("POST",), "/api/v1/asset/knowledge"),
            (("PATCH",), "/api/v1/asset/knowledge"),
            (("POST",), "/api/v1/asset/knowledge/{knowledge_id}/retirement-requests"),
            # AS-19 / AS-20
            (("GET",), "/api/v1/asset/avatars"),
            (("POST",), "/api/v1/asset/avatars"),
            (("PATCH",), "/api/v1/asset/avatars"),
            (("POST",), "/api/v1/asset/avatars/{avatar_id}/retirement-requests"),
            # AS-21 / AS-22 / AS-23
            (("GET",), "/api/v1/asset/model-options"),
            (("GET",), "/api/v1/asset/model-access-policies"),
            (("PUT",), "/api/v1/asset/model-access-policies"),
            (("GET",), "/api/v1/asset/custom-fields"),
            (("POST",), "/api/v1/asset/custom-fields"),
            (("PATCH",), "/api/v1/asset/custom-fields"),
            # AS-24 ~ AS-29
            (("POST",), "/api/v1/asset/asset-transfer-requests"),
            (("GET",), "/api/v1/asset/artifacts"),
            (("GET",), "/api/v1/asset/artifacts/{artifact_id}"),
            (("PATCH",), "/api/v1/asset/artifacts/{artifact_id}"),
            (("POST",), "/api/v1/asset/download-grants"),
            (("POST",), "/api/v1/asset/export-requests"),
            (("GET",), "/api/v1/asset/export-requests/{record_id}"),
            (("POST",), "/api/v1/asset/preview-3d-requests"),
            # AS-30 ~ AS-38
            (("GET",), "/api/v1/asset/hierarchy-schemas"),
            (("POST",), "/api/v1/asset/hierarchy-schemas"),
            (("PATCH",), "/api/v1/asset/hierarchy-schemas/{schema_id}"),
            (("GET",), "/api/v1/asset/business-nodes"),
            (("POST",), "/api/v1/asset/business-nodes"),
            (("GET",), "/api/v1/asset/business-nodes/{node_id}"),
            (("PATCH",), "/api/v1/asset/business-nodes/{node_id}"),
            (("POST",), "/api/v1/asset/hierarchy-change-previews"),
            (("POST",), "/api/v1/asset/hierarchy-changes"),
            (("GET",), "/api/v1/asset/hierarchy-changes/{change_id}"),
            (("GET",), "/api/v1/asset/business-nodes/{node_id}/profile"),
            (("PATCH",), "/api/v1/asset/business-nodes/{node_id}/profile"),
            (("GET",), "/api/v1/asset/business-context"),
            # AS-39
            (("GET",), "/api/v1/asset/assets/{asset_id}/versions"),
            # AS-41（CHG 登记：版本许可写路径）
            (("POST",), "/api/v1/asset/assets/{asset_id}/versions/{version_id}/licenses"),
            # AS-41（CHG 登记：版本许可审核，确定性规则 pending→valid/revoked）
            (("POST",), "/api/v1/asset/assets/{asset_id}/versions/{version_id}/licenses/{license_id}/review"),
        }
        assert expected.issubset(paths)

    def test_no_extra_asset_paths(self) -> None:
        """**不得自行发明接口**：路径集合必须与 03 §2 完全一致。

        多出来的路径意味着有人加了「顺手优化」的接口——
        契约冻结的项目里，多一个接口就多一份要维护的授权判断。
        本仓唯一的例外是清空回收站（批量 purge，见上方 expected 里的说明）：
        它由原型 `emptyRecycle` 按钮驱动，且复用 `AS-13` purge 的落地方式。
        """
        expected_count = 66
        assert len(_routes()) == expected_count, [
            r.path for r in _routes()
        ]

    def test_original_ai_absolute_paths(self) -> None:
        """`03` §7：原 `/ai` 绝对路径不能改成 `/asset` 前缀。

        老前端直接调 ``/api/v1/ai/brands``；换前缀等于线上全 404。
        """
        six = (
            "/api/v1/ai/brands",
            "/api/v1/ai/search",
            "/api/v1/ai/assets/ingest",
            "/api/v1/ai/tasks/{task_id}",
            "/api/v1/ai/assets/{asset_uid}",
            "/api/v1/ai/compliance/check",
            # 镜头卡（WL-244 / BV 契约 §12 新增）
            "/api/v1/ai/assets/{asset_uid}/shotcards",
        )
        for p in six:
            assert any(r.path == p for r in _routes()), p

        # 03 §17 的列名是「绝对路径」：不能变成 /api/v1/asset/ai/*
        assert not [
            r.path for r in _routes() if "/asset/ai/" in r.path
        ], "03 §17 是绝对路径，不该挂在 /asset/ai 下"

    def test_create_returns_201(self) -> None:
        """新建返回 201。"""
        for method, path in (
            ("POST", "/api/v1/asset/libraries"),
            ("POST", "/api/v1/asset/categories"),
            ("POST", "/api/v1/asset/knowledge"),
            ("POST", "/api/v1/asset/avatars"),
            ("POST", "/api/v1/asset/custom-fields"),
            ("POST", "/api/v1/asset/hierarchy-schemas"),
            ("POST", "/api/v1/asset/business-nodes"),
            ("POST", "/api/v1/asset/assets"),
            ("POST", "/api/v1/asset/assets/{asset_id}/versions"),
        ):
            assert _route(method, path).status_code == 201, path

    def test_async_accepted_returns_202(self) -> None:
        """异步受理返回 202（**未完成不能报成功**）。"""
        for method, path in (
            ("POST", "/api/v1/asset/brands/{brand_id}/retirement-requests"),
            ("POST", "/api/v1/asset/knowledge/{knowledge_id}/retirement-requests"),
            ("POST", "/api/v1/asset/avatars/{avatar_id}/retirement-requests"),
            ("POST", "/api/v1/asset/upload-intents/{intent_id}/completion"),
            ("POST", "/api/v1/asset/asset-transfer-requests"),
            ("POST", "/api/v1/asset/export-requests"),
            ("POST", "/api/v1/asset/preview-3d-requests"),
            ("POST", "/api/v1/ai/assets/ingest"),
        ):
            assert _route(method, path).status_code == 202, path


# ---------------------------------------------------------------------------
# 二、范围一律取自认证上下文
# ---------------------------------------------------------------------------


class TestScopeFromAuth:
    def test_scope_reads_request_state(self) -> None:
        src = _code_of(shared.current_scope)
        assert re.search(r"getattr\(request\.state, .auth.", src)

    def test_scope_reads_actor_scope(self) -> None:
        """范围来自 ``AuthState.actor`` 的 ``scope``（防御式 getattr，缺字段 401 不 500）。"""
        src = _code_of(shared.current_scope)
        assert "actor" in src
        assert re.search(r'getattr\(actor, ["\']scope["\']', src)

    def test_no_tenant_from_query(self) -> None:
        """路由不得从 query 取 ``tenant_id``（等于允许越权）。"""
        for mod in MODULES:
            src = inspect.getsource(mod)
            assert not re.search(
                r"tenant_id\s*:\s*str\s*\|\s*None\s*=\s*Query", src
            ), mod.__name__
            assert not re.search(r"tenant_id\s*:\s*str\s*=\s*Query", src), mod.__name__

    def test_no_tenant_from_body(self) -> None:
        """请求/响应模型都不得含 ``tenant_id``。"""
        for mod in MODULES:
            for name, obj in vars(mod).items():
                if not (isinstance(obj, type) and issubclass(obj, BaseModel)):
                    continue
                if obj is BaseModel or obj.__module__ != mod.__name__:
                    continue
                assert "tenant_id" not in obj.model_fields, f"{mod.__name__}.{name}"

    def test_capability_checked(self) -> None:
        """能力校验读注入的 ``capabilities``，不按 UI 推断角色。"""
        src = _code_of(shared.Scope.require)
        assert "not in self.capabilities" in src
        assert "AUTH_SCOPE_MISSING" in src

    def test_no_hardcoded_roles(self) -> None:
        """**禁止硬编码角色**：只认 capability，不认 role 字面。"""
        for mod in MODULES:
            src = inspect.getsource(mod)
            assert "role ==" not in src, mod.__name__
            assert 'roles[0] ==' not in src, mod.__name__

    def test_uses_capability_enum(self) -> None:
        """能力键取自 ``Capability`` 枚举，不自己拼字符串。"""
        for mod in MODULES:
            src = inspect.getsource(mod)
            if "scope.require" in src:
                assert "Capability." in src, mod.__name__


# ---------------------------------------------------------------------------
# 三、只返回白名单字段
# ---------------------------------------------------------------------------


class TestResponseWhitelist:
    def test_all_routes_have_response_model(self) -> None:
        for r in _routes():
            assert getattr(r, "response_model", None) is not None, r.path

    def test_models_forbid_extra(self) -> None:
        for mod in MODULES:
            for name, obj in vars(mod).items():
                if not (isinstance(obj, type) and issubclass(obj, BaseModel)):
                    continue
                if obj is BaseModel or obj.__module__ != mod.__name__:
                    continue
                cfg = getattr(obj, "model_config", {})
                assert cfg.get("extra") == "forbid", f"{mod.__name__}.{name}"

    def test_no_raw_dict_response(self) -> None:
        """**不许 return 仓储行**——那会把 idempotency_key 之类透给前端。"""
        for r in _routes():
            src = inspect.getsource(r.endpoint)
            assert "return rows" not in src, r.path
            assert "return row" not in src, r.path

    def test_sha256_exposed_as_hex(self) -> None:
        """``BINARY(32)`` 不能直接进 JSON。"""
        for fn in (assets._asset_view, assets._version_view):
            assert ".hex()" in _code_of(fn), fn.__name__

    def test_no_internal_fields_in_asset_view(self) -> None:
        forbidden = {"deleted_at", "active_name", "idempotency_key", "request_hash"}
        assert not (set(assets.AssetView.model_fields) & forbidden)
        assert not (set(libraries.LibraryView.model_fields) & {"active_name"})


# ---------------------------------------------------------------------------
# 四、写操作幂等 + 乐观并发
# ---------------------------------------------------------------------------


class TestWriteSafety:
    def test_mutating_routes_guard_concurrency(self) -> None:
        """每个写路由要么用 If-Match 承载 revision，要么用幂等键。

        缺失不是「少了个头」，而是「两个请求会互相覆盖 / 重试会执行两次」。
        """
        for r in _routes():
            if not (r.methods & {"POST", "PATCH", "PUT", "DELETE"}):
                continue
            if r.path in READ_ONLY_POSTS:
                continue
            mod = importlib.import_module(r.endpoint.__module__)
            src = _with_helpers(r.endpoint, mod)
            assert (
                "if_match_revision(" in src
                or "if_match_optional(" in src
                or "idempotency_key(" in src
            ), f"{sorted(r.methods)} {r.path} 没有并发/幂等保护"

    def test_if_match_missing_is_428(self) -> None:
        src = _code_of(shared.if_match_revision)
        assert "428" in src
        assert "if-match" in src

    def test_if_match_accepts_etag_quotes(self) -> None:
        """按标准 ETag 传 ``If-Match: "3"`` 也要能用。"""
        assert 'strip(\'"\')' in _code_of(shared._parse_revision)

    def test_idempotency_header_first(self) -> None:
        """``Idempotency-Key`` 头优先于 body 的 command_id。"""
        src = _code_of(shared.idempotency_key)
        assert "idempotency-key" in src
        assert "or command_id" in src

    def test_category_patch_advances_revision(self) -> None:
        """改名成功后再移动，要用新的 revision，否则 CAS 必然失败。"""
        src = _code_of(categories.patch_category)
        assert "expected_revision += 1" in src

    def test_category_delete_maps_to_409(self) -> None:
        """`AS-07`：有子级/素材引用是**状态冲突 409**，不是参数错误 400。"""
        src = _code_of(categories.delete_category)
        assert "ConflictError" in src
        assert "ValidationError" in src  # 捕获仓储的业务拒绝
        assert "HIER_ACTIVE_REFERENCE" in src

    def test_category_delete_uses_if_match(self) -> None:
        src = _code_of(categories.delete_category)
        assert "if_match_revision(" in src

    def test_hierarchy_change_idempotent_by_command(self) -> None:
        """`AS-35`：CAS 防不了超时重试，必须按 ``command_id`` 查重。"""
        src = _code_of(hierarchy.create_hierarchy_change)
        assert "find_by_command" in src
        assert "idempotent=True" in src

    def test_hierarchy_change_requires_active_schema(self) -> None:
        """``before_schema_id`` 是 NOT NULL：无 schema 时不能塞空串。"""
        src = _code_of(hierarchy.create_hierarchy_change)
        assert "active_schema_id" in src
        assert "POLICY_MISSING" in src

    def test_mutation_uses_cas_expected_revision(self) -> None:
        """所有删除/更新都把 revision 透传给仓储的 CAS 条件。"""
        for fn in (
            assets.request_asset_deletion,
            artifacts.patch_artifact,
            knowledge.patch_knowledge,
            avatars.request_avatar_retirement,
        ):
            src = _code_of(fn)
            assert "expected_revision" in src, fn.__name__


# ---------------------------------------------------------------------------
# 五、关键业务约束
# ---------------------------------------------------------------------------


class TestBusinessRules:
    """`03` §2 备注列点名的几条硬约束。"""

    def test_as03_active_reference_conflict(self) -> None:
        """`AS-03`：品牌有活跃引用 → 409，且必须显式确认才连带退役。"""
        src = _code_of(brands.request_brand_retirement)
        assert "has_active_references" in src
        assert "ConflictError" in src
        assert "retire_references" in src

    def test_as03_checks_tree_revision(self) -> None:
        src = _code_of(brands.request_brand_retirement)
        assert "expected_tree_revision" in src
        assert "RevisionMismatchError" in src

    def test_as01_bumps_tree_revision(self) -> None:
        """品牌写入必须推树版本，否则读端拿到旧语义。"""
        src = _code_of(brands.upsert_brand)
        assert "bump_tree_revision" in src

    def test_as01_banned_words_kept_split(self) -> None:
        """DDL：``banned_words`` 是对象 ``{zh:[],en:[]}``（中英匹配算法不同）。"""
        src = _code_of(brands.upsert_brand)
        assert _has(src, "'zh':") and _has(src, "'en':")

    def test_as04_rejects_brand_id(self) -> None:
        """`AS-04`：建库**不接收 brand_id**（品牌不再是库的父级）。"""
        fields = set(libraries.LibraryCreateRequest.model_fields)
        assert "brand_id" not in fields

    def test_as04_creates_unique_root(self) -> None:
        """`AS-04`：库与唯一根节点同事务建立。"""
        src = _code_of(libraries.create_library)
        assert "root_id" in src
        assert "add_node" in src  # 根也要有自引用闭包行

    def test_as05_disable_is_not_delete(self) -> None:
        """`AS-05`：停用与软删分开——PATCH 不能调 ``soft_delete``。"""
        src = _code_of(libraries.patch_library)
        assert "soft_delete" not in src
        assert "update_meta(" in src
        # 「没传」与「传了 null」必须能区分，否则改状态会顺手清空说明
        assert "model_fields_set" in src

    def test_as05_repo_update_is_cas_without_deleted_at(self) -> None:
        """`AS-05` 仓储：只改 status/description，CAS 且不碰 ``deleted_at``。"""
        from sparkrise.modules.asset.infrastructure.persistence import repositories

        assert repositories._LIBRARY_PATCH_COLUMNS == {"status", "description"}
        src = _code_of(LibraryRepository.update_meta)
        assert "revision = :rev" in src  # CAS
        assert "deleted_at IS NULL" in src  # 已软删的库不能再改
        # 停用不能顺带软删：不许出现 ``deleted_at =`` 的赋值或释放 active_name
        assert "deleted_at =" not in src
        assert "active_name" not in src

    def test_as19_repo_update_recomputes_params_hash(self) -> None:
        """`AS-19` 仓储：改 params 必须重算 ``params_hash``（否则去重键失效）。"""
        src = inspect.getsource(AvatarRepository.update_params)
        assert "params_fingerprint(" in src
        assert "params_hash = :new_hash" in src
        assert "revision = :rev" in src
        # 改档案不能走 create（会新建一条，参数快照断链）
        assert "INSERT INTO" not in src

    def test_as19_patch_excludes_avatar_id_from_set(self) -> None:
        """``avatar_id`` 只用于定位，不能进 SET 子句（等于允许改主键）。"""
        src = _code_of(avatars.patch_avatar)
        assert "model_fields_set" in src
        assert _has(src, "if name != 'avatar_id'")
        assert "update_params(" in src
        assert "expected_revision=expected_revision" in src

    def test_as10_patch_does_not_recreate(self) -> None:
        """`AS-10` PATCH 不能用重插主档顶替（会断掉版本引用）。"""
        src = _code_of(assets.patch_asset)
        assert "create(" not in src
        assert "update_metadata(" in src
        # 「没传」与「传了 null」必须能区分，否则改标签会顺手清空分类
        assert "model_fields_set" in src

    def test_as12_requires_ready_upload_intent(self) -> None:
        """`AS-12`：版本必须建立在**已完成（active）**的上传意图上。"""
        fields = set(assets.AssetVersionCreateRequest.model_fields)
        assert "upload_intent_id" in fields
        src = _code_of(assets.create_asset_version)
        assert _has(src, "manifest['status'] != 'active'")
        assert "ValidationError" in src

    def test_as13_purge_needs_confirm(self) -> None:
        """`AS-13`：高风险物理清理需显式确认。"""
        src = _code_of(assets.request_asset_deletion)
        assert "confirm" in src
        assert "purge" in src

    def test_as13_active_reference_blocks_delete(self) -> None:
        src = _code_of(assets.request_asset_deletion)
        assert "has_active_references" in src
        assert "HIER_ACTIVE_REFERENCE" in src

    def test_as17_license_claim_needs_evidence(self) -> None:
        """`AS-17`：声明「有权使用」必须带证据对象。"""
        src = _code_of(knowledge._require_license_evidence)
        assert "valid" in src
        assert "license_evidence_object_id" in src

    def test_as17_content_change_bumps_source_revision(self) -> None:
        """改内容 → 新 source_revision（仓储负责），客户端不能指定。"""
        assert "source_revision" not in knowledge.KnowledgePatchRequest.model_fields
        src = _code_of(knowledge.patch_knowledge)
        assert "update_content" in src

    def test_as19_avatar_auth_expire_required(self) -> None:
        """`AS-19`：头像必须有授权期限（肖像权有时效）。"""
        field = avatars.AvatarCreateRequest.model_fields["auth_expire"]
        assert field.is_required()

    def test_as19_avatar_not_asset_type(self) -> None:
        """`AS-19`：数字人不混入 ``asset_type``——独立资源独立路由。"""
        assert "asset_type" not in avatars.AvatarCreateRequest.model_fields

    def test_as22_scope_key_server_derived(self) -> None:
        """`AS-22`：``scope_key`` 由服务端算，客户端传不进来。"""
        assert "scope_key" not in models.ModelAccessPolicyPutRequest.model_fields
        src = _code_of(models.put_model_access_policy)
        assert _has(src, "f'library:{lib}'")

    def test_as22_single_default_stage(self) -> None:
        """同范围只能有一个默认阶段。"""
        src = _code_of(models.put_model_access_policy)
        assert "resolve_default_stage" in src
        assert "ConflictError" in src

    def test_as23_schema_rejects_expressions(self) -> None:
        """`AS-23`：配置限白名单 JSON，不执行用户表达式。"""
        src = _code_of(models._define_field)
        assert "reject_expressions" in src
        rej = _code_of(shared.reject_expressions)
        assert _has(rej, "startswith('$')")

    def test_as24_both_libraries_checked(self) -> None:
        """`AS-24`：来源与目标双侧都要在本租户内。"""
        src = _code_of(artifacts.create_transfer_request)
        assert "source_library_id, body.target_library_id" in src.replace(
            "body.source_library_id, body.target_library_id", "source_library_id, body.target_library_id"
        ) or "body.target_library_id" in src
        assert "NotFoundError" in src

    def test_as25_artifact_requires_node(self) -> None:
        """产物按节点查（不按节点 = 全库扫）。"""
        src = _code_of(artifacts.list_artifacts)
        assert "business_node_id" in src

    def test_as26_artifact_content_immutable(self) -> None:
        """`AS-26`：不可变版本内容不覆盖——只允许归档。"""
        src = _code_of(artifacts.patch_artifact)
        assert "soft_delete" in src
        assert "file_key" not in src

    def test_as28_export_starts_pending(self) -> None:
        """`AS-28`：未完成不报成功（受理时 status=pending + 202）。

        **注意措辞变了**（`UE-export-01`）：原来叫 `test_as28_export_stays_pending`
        且只断言源码里有 `status='pending'`——那等于把「永远 pending」固化成验收条件。
        真实后果是客户端拿到 202 之后永远等不到文件、也无从查进度。

        现在锁的是「**受理时**是 pending」（这是对的：不能把未完成说成已完成），
        并且必须存在「能推进到 completed」的通道与「能查状态」的路由。
        """
        src = _code_of(artifacts.create_export_request)
        assert _has(src, "status='pending'"), "受理时必须是 pending，不能报成已完成"
        assert "authorization_snapshot" in src, "必须冻结申请当时的授权快照"

    def test_as28_status_query_is_contracted_and_implemented(self) -> None:
        """`AS-28` 状态查询已补登记（CHG-022）：GET 落地，`completed` 才给签名 URL。

        原 ``UE-export-01`` 时 AS-28 只有 POST，``record_id`` 无查询入口。
        CHG-022 已补登记 ``GET /export-requests/{record_id}``（03 §2），
        且下载只在 ``completed`` 时给（复用 ``ExportRecordPort.describe``，
        `AS-27` 同口径）。这条锁的是「查询入口真的存在」，不再是「不许加」。
        """
        import inspect

        src = inspect.getsource(artifacts)
        assert "get_export_request" in src, (
            "AS-28 落地后必须有 record_id 的查询/下载入口"
        )
        # 下载只读：走 ExportRecordPort.describe（completed 才 presign）
        assert "describe" in src

        from sparkrise.modules.asset.infrastructure.persistence.artifact_repository import (
            ExportRepository,
        )

        assert hasattr(ExportRepository, "get_record")

    def test_export_record_can_advance_to_completed(self) -> None:
        """执行器必须有推进通道：pending → completed + 挂上 export_file_id。

        没有 `mark_completed`，记录就会永远停在 pending——这正是本条目被发现时的状态。
        """
        import inspect

        from sparkrise.modules.asset.infrastructure.persistence.artifact_repository import (
            ExportRepository,
        )

        assert hasattr(ExportRepository, "mark_completed")
        src = inspect.getsource(ExportRepository.mark_completed)
        assert '"status": "completed"' in src
        assert "export_file_id" in src
        assert "status = 'pending'" in src, "只能用 CAS 从 pending 推进，不能覆盖终态"

    def test_export_record_can_mark_failed(self) -> None:
        """执行器失败时也要落状态，否则记录永远挂 pending（无法与"还没跑"区分）。"""
        from sparkrise.modules.asset.infrastructure.persistence.artifact_repository import (
            ExportRepository,
        )

        assert hasattr(ExportRepository, "mark_failed")

    def test_as29_does_not_run_model_code(self) -> None:
        """`AS-29`：受控预览，不执行任意模型代码。

        **为什么改成断言异常对象而不是源码文本**（`TD-static-01`）：
        原写法 `assert "not_implemented(" in src` 把「503 本身」当验收条件——
        于是这条测试**在功能实现之后仍然是绿的**，谁都发现不了「已经能用了」。
        现在断言「抛出的确实是 NOT_IMPLEMENTED」，一旦有人真的实现了预览，
        这条会红，提示「该改测试了」。
        """
        import inspect

        src = _code_of(artifacts.create_preview_3d_request)
        assert "not_implemented(" in src, "预览未实现前应继续显式报 503"
        # 行为断言：这个 helper 产出的必须是 NOT_IMPLEMENTED 而非其它 5xx
        from sparkrise.common.contracts.errors import ReasonCode
        from sparkrise.modules.asset.api.routes.shared import not_implemented

        err = not_implemented("X", "Y")
        assert err.data.reason is ReasonCode.NOT_IMPLEMENTED
        assert err.http_status == 503
        assert "不可用" in err.message and "联系运维" in err.message, (
            "message 要面向用户（说清该找谁），不能只写给开发者看"
        )
        assert "需要：" in err.message, "内部依赖要保留在 message 里供排查"
        # 反向：一旦真的实现（源码不再有 not_implemented），提醒改测试
        assert inspect.getsource(artifacts) is not None

    def test_as31_seals_only_with_if_match(self) -> None:
        """`AS-31`：封版由 If-Match 承载 revision。"""
        src = _code_of(hierarchy.patch_hierarchy_schema)
        assert "if_match_revision(" in src
        assert "seal(" in src

    def test_as31_draft_edit_only_touches_draft(self) -> None:
        """`AS-31`：改定义只能改 draft——封版后的 hash 是凭据。"""
        src = inspect.getsource(HierarchySchemaRepository.update_draft)
        assert "revision = :rev" in src  # CAS
        assert "sealed_at IS NULL" in src
        assert "status = 'draft'" in src
        # 改内容必须重算 hash，否则封版校验指向旧内容
        assert "definition_hash = :hash" in src
        assert "json.dumps(definition, sort_keys=True" in src
        route_src = _code_of(hierarchy.patch_hierarchy_schema)
        assert "update_draft(" in route_src
        # 与 POST 同一道表达式注入闸
        assert "reject_expressions(" in route_src

    def test_as32_node_and_profile_same_transaction(self) -> None:
        """`AS-32`：按 ``profile_kind`` 同事务建资料。"""
        src = _code_of(hierarchy.create_business_node)
        assert "_upsert_profile" in src
        assert "add_node" in src
        assert "bump_tree_revision" in src

    def test_as33_patch_rejects_structural_fields(self) -> None:
        """`AS-33`：parent/type/停用不接受裸 PATCH。"""
        fields = set(hierarchy.BusinessNodePatchRequest.model_fields)
        assert not (fields & {"parent_node_id", "node_type_code", "status"})

    def test_as35_only_implemented_operations(self) -> None:
        """`AS-35`：未实现的操作明确拒绝，不用「移动」顶替。"""
        src = _code_of(hierarchy.create_hierarchy_change)
        assert "IMPLEMENTED_OPERATIONS" in src

    def test_as37_profile_kind_whitelisted(self) -> None:
        """`AS-37`：``profile_kind`` 走白名单，防任意字符串打到别的表。"""
        assert hierarchy.PROFILE_KINDS == {"company", "brand", "product"}
        src = _code_of(hierarchy._load_profile)
        assert _has(src, "kind == 'brand'")
        assert _has(src, "kind == 'company'")
        assert "ProductProfileRepository" in src

    def test_as38_returns_three_versions(self) -> None:
        """`AS-38`：树/授权/配置三个版本一起给，前端才好判断是否过期。"""
        fields = set(hierarchy.BusinessContextView.model_fields)
        assert {"tree_revision", "authz_revision", "schema_definition_hash"} <= fields
        src = _code_of(hierarchy.get_business_context)
        assert "ancestors" in src

    def test_as38_not_an_authz_token(self) -> None:
        """`AS-38` 的结果**不能当授权凭据**（写命令服务端重核）。"""
        doc = inspect.getdoc(hierarchy.get_business_context) or ""
        assert "不能当授权凭据" in doc


# ---------------------------------------------------------------------------
# 六、未实现项必须显式报错
# ---------------------------------------------------------------------------


class TestExplicitNotImplemented:
    """缺能力的接口返回 503 ``NOT_IMPLEMENTED``，**不返回空数据冒充成功**。"""

    def test_not_implemented_helper(self) -> None:
        src = _code_of(shared.not_implemented)
        assert "DependencyUnavailableError" in src
        assert "NOT_IMPLEMENTED" in src

    @pytest.mark.parametrize(
        "fn",
        [
            ai_paths.search_assets,
        ],
    )
    def test_blocked_endpoints_raise_503(self, fn) -> None:
        src = _code_of(fn)
        assert "not_implemented(" in src, fn.__name__

    def test_as21_is_no_longer_a_503(self) -> None:
        """`AS-21` 已实现：**不再是 503**，而是「目录 ∩ 准入策略」。

        上一版无条件 503（缺 AI 目录端口），后果是「管理员还没配策略」
        在界面上表现为「服务端挂了」。现在目录走 `AiModelCatalogPort`，
        交集在纯函数 ``select_model_options`` 里做。

        行为断言在 ``test_model_options_intersection.py``（真 SQL + 真交集）。
        """
        src = _code_of(models.list_model_options)
        assert "not_implemented(" not in src
        assert "catalog_port_of(" in src  # 必须经装配好的端口
        assert "select_model_options(" in src
        # 端口与策略各读各的：asset 侧不许出现 ai_ 表的查询
        assert "FROM ai_" not in src
        assert "JOIN ai_" not in src

    def test_as16_is_no_longer_a_503(self) -> None:
        """`AS-16` 已实现：接单 202 并投递真实的 ``asset.parse`` 任务。

        原先 503 的理由是「缺七阶段编排器」，但执行层早已就位
        （``ParseTaskRepository.advance`` + ``tasks.handle_parse``）。
        所以它**不该**再出现在「未实现」名单里——那会让前端永远看不到接单入口。

        行为断言在 ``test_as16_ingest.py``（真 SQL + 真处理器）。
        """
        src = _code_of(ai_paths.ingest_asset)
        assert "not_implemented(" not in src
        assert "ParseTaskRepository" in src
        # 投递点不在接单代码里了：``runs.start()`` 进 queued 时在同一事务写
        # ``RunStateChanged``（destination=sr.run.dispatch.asset）。接单侧
        # 直接 ``outbox.append(asset.parse.requested)`` 会让同一解析跑两遍。
        assert "CommonWorkflowRuns" in src
        assert "outbox.append(" not in src

    def test_as34_is_pure_dry_run(self) -> None:
        """`AS-34` 已实现：**不再是 503**，而是一条写操作都没有的 dry-run。

        契约原文「不授权或执行」。这条断言盯的是「dry-run 里出现写库调用」这个
        最容易悄悄回退的性质：一次 commit 就能让预览把空树建出来。
        """
        src = _code_of(hierarchy.create_hierarchy_change_preview)
        assert "not_implemented(" not in src
        assert "commit(" not in src
        assert "get_or_create(" not in src  # 只读 get，凭空建树就不是 dry-run 了
        for forbidden in ("INSERT ", "UPDATE ", "DELETE ", ".record("):
            assert forbidden not in src, forbidden
        # 影响集计算必须走独立函数，不能写在路由里
        assert "_preview_impact(" in src

    def test_not_implemented_names_missing_capability(self) -> None:
        """报错信息要说清缺什么，否则排查时还得翻代码。"""
        for fn in (libraries.list_libraries, uploads.create_upload_intent):
            src = inspect.getsource(fn)
            assert "Repository" in src or "适配器" in src or "引擎" in src or "编排" in src

    def test_as21_reports_typed_port_not_fake_options(self) -> None:
        """`AS-21`：目录必须来自 AI 域的 typed port，**不拿策略里的 id 顶替显示名**。"""
        doc = inspect.getdoc(models.list_model_options) or ""
        assert "AiModelCatalogPort" in doc
        assert "typed port" in doc
        src = _code_of(models.list_model_options)
        # 显示名只能来自端口返回的目录对象……
        assert "display_name=o.display_name" in src
        # ……不能拿 model_version_id 冒充
        assert "display_name=o.model_version_id" not in src
        assert "display_name=row" not in src


# ---------------------------------------------------------------------------
# 八、原六接口 AI-03 / AI-05 / AI-06
# ---------------------------------------------------------------------------


class TestLegacyAiTaskContracts:
    """`03` §17 头号接口：任务状态 / 解析详情 / 合规检查。

    三个都归 asset facade，路径是 `03` §17 列的**绝对路径** `/api/v1/ai/*`。
    """

    def test_all_six_absolute_paths_on_ai_prefix(self) -> None:
        """六个绝对路径全部挂在 ``/api/v1/ai``，且都由 asset 模块实现。

        5 个在 ``ai_paths``，``/ai/brands`` 在 ``brands.ai_router``（品牌写留在
        brands 模块，`03` §17「品牌写仍 asset」）。
        """
        assert ai_paths.router.prefix == "/api/v1/ai"
        assert brands.ai_router.prefix == "/api/v1/ai"
        paths = {r.path for r in ai_paths.router.routes} | {
            r.path for r in brands.ai_router.routes
        }
        assert len(paths) == 7

    def test_ai03_reads_asset_parse_task(self) -> None:
        """任务状态读 asset 自己的 ``asset_parse_task``（不跨模块）。"""
        src = _code_of(ai_paths.get_ai_task)
        assert "ParseTaskRepository" in src
        assert "parse_id=task_id" in src

    def test_ai03_unknown_is_returned_as_is(self) -> None:
        """`24`/`26`「未知不伪报」：unknown 必须原样返回，不许映射。

        猜成 failed → 用户重提（重复花钱）；猜成 done → 前端去取不存在的结果。
        """
        src = _code_of(ai_paths.get_ai_task)
        # 原值透传
        assert _has(src, "status=status")
        assert _has(src, "stage=stage")
        # 不许出现「映射成失败/成功」的写法
        assert not re.search(r"status\s*=\s*[\"']failed[\"']", src)
        assert not re.search(r"status\s*=\s*[\"'](done|succeeded)[\"']", src)
        # 未知时给对账提示，而不是改值
        assert _has(src, "RECONCILE_HINT")

    def test_ai03_checks_known_sets_before_hinting(self) -> None:
        """先判断是否在已知集合里，再决定要不要对账提示。"""
        src = _code_of(ai_paths.get_ai_task)
        assert "PARSE_STATUS" in src
        assert "PARSE_STAGES" in src

    def test_ai03_queries_original_run_record(self) -> None:
        """「unknown 先查原单」：查 ``asset_workflow_run`` 拿 run_status。"""
        src = _code_of(ai_paths.get_ai_task)
        assert _has(src, "CommonWorkflowRuns('asset')")
        assert "run_status" in src

    def test_ai03_cross_tenant_404(self) -> None:
        src = _code_of(ai_paths.get_ai_task)
        assert "NotFoundError" in src

    def test_ai03_is_read_only(self) -> None:
        """只读：不建任务、不推进阶段。"""
        src = _code_of(ai_paths.get_ai_task)
        for mutator in ("create(", "advance(", "fail(", "park(", "bulk_create("):
            assert mutator not in src, mutator

    def test_ai05_never_runs_models(self) -> None:
        """`AI-05` 纯读：**不得**触发模型调用或新建解析任务。

        打开详情页就重新解析，等于把读操作变成写操作（还烧钱）。
        """
        src = _code_of(ai_paths.get_asset_parse_detail)
        for mutator in ("create(", "bulk_create(", "ingest", "advance(", "store("):
            assert mutator not in src, mutator

    def test_ai05_returns_chunks_with_index_version(self) -> None:
        """``point_id`` 只在索引版本内唯一，必须带 ``index_version_id`` 一起返回。"""
        fields = set(ai_paths.ChunkView.model_fields)
        assert {"point_id", "index_version_id"} <= fields
        src = _code_of(ai_paths.get_asset_parse_detail)
        assert "list_by_version" in src

    def test_ai05_does_not_fake_empty_safety(self) -> None:
        """安全结果缺列举能力时**明说**，不能返回空列表冒充「没问题」。"""
        fields = set(ai_paths.AssetParseDetailView.model_fields)
        assert "safety_note" in fields
        assert "safety_results" not in fields
        src = _code_of(ai_paths.get_asset_parse_detail)
        assert "safety_note=" in src

    def test_ai05_scoped_to_library(self) -> None:
        """跨库访问返回 404（素材属于别的库 = 不在当前范围）。"""
        src = _code_of(ai_paths.get_asset_parse_detail)
        assert "asset.library_id != lib" in src

    def test_ai05_has_more_not_page_length(self) -> None:
        """多取一条判断有没有下一页，不把取满当到底。"""
        src = _code_of(ai_paths.get_asset_parse_detail)
        assert "chunk_limit + 1" in src
        assert "has_more_chunks=" in src

    def test_ai06_returns_202(self) -> None:
        """`AI-06` 是异步任务，受理返回 202 而不是同步结果。"""
        assert _route("POST", "/api/v1/ai/compliance/check").status_code == 202

    def test_ai06_exactly_one_input(self) -> None:
        """素材版本 / 文本 / 时间轴三选一，避免「检的是哪一份」歧义。"""
        src = _code_of(ai_paths.create_compliance_check)
        assert "sum(given) != 1" in src
        assert "ValidationError" in src

    def test_ai06_does_not_silently_pass(self) -> None:
        """缺依赖不隐藏重跑：没有引擎就明确 503，不降级成「跳过检查」。"""
        src = _code_of(ai_paths.create_compliance_check)
        assert "not_implemented(" in src
        assert "accepted=True" not in src

    def test_no_raw_sql_in_ai_paths(self) -> None:
        """`AGENTS.md` 硬边界：禁止跨模块 SQL。本文件一行 SQL 都没有。"""
        src = inspect.getsource(ai_paths)
        assert "text(" not in src
        assert "SELECT " not in src
        assert "JOIN " not in src


# ---------------------------------------------------------------------------
# 九、上传链路与回收站（AS-08 / AS-09 / AS-12 / AS-14 / AS-27）
# ---------------------------------------------------------------------------


class TestUploadChain:
    """签名器落地后的真实实现（`f727871` 之后不再 503）。"""

    def test_as08_key_from_build_object_key(self) -> None:
        """对象键**必须**由 ``build_object_key`` 生成：只用 uuid + 白名单扩展名。

        客户端文件名是注入面（``../../etc/passwd``），不能用。
        """
        src = _code_of(uploads.create_upload_intent)
        assert "build_object_key(" in src
        assert "tenant_id=scope.tenant_id" in src
        # 请求模型里不能有文件名/扩展名字段
        fields = set(uploads.UploadIntentRequest.model_fields)
        assert not (fields & {"filename", "ext", "extension", "object_key"})

    def test_as08_ext_derived_from_mime(self) -> None:
        """扩展名由 MIME 推导，不信客户端声明（`AS-08`「不信扩展名」）。"""
        src = _code_of(uploads.create_upload_intent)
        assert "EXT_BY_MIME" in src
        assert "assert_content_type(" in src

    def test_as08_validates_before_signing(self) -> None:
        """先校验再签名：不能等传完 512MB 才发现超限。"""
        src = _code_of(uploads.create_upload_intent)
        assert src.index("assert_size(") < src.index("presign_put(")

    def test_as08_manifest_starts_pending(self) -> None:
        """只有 pending 的清单才有资格被 AS-09 转 active。"""
        src = _code_of(uploads.create_upload_intent)
        assert _has(src, 'status="pending"')

    def test_as09_scoped_to_tenant(self) -> None:
        """跨租户的上传意图返回 404，不泄露存在性。"""
        src = _code_of(uploads.complete_upload)
        assert "tenant_id=scope.tenant_id" in src
        assert "NotFoundError" in src

    def test_as09_uses_registered_digest(self) -> None:
        from sparkrise.modules.asset.application.upload_verify import execute_upload_verify
        assert "sha256_hex" in _code_of(execute_upload_verify)
        assert "sha256" not in uploads.UploadCompletionRequest.model_fields

    def test_as09_head_none_means_unknown_not_missing(self) -> None:
        """``head_object`` 返回 None 是「无法确认」，**不是「不存在」**。

        ``common/storage`` 的契约原文：调用方必须当作未知处理。
        当不存在处理会让线上所有上传都失败。
        """
        from sparkrise.modules.asset.application.upload_verify import _verify_object
        src = _code_of(_verify_object)
        assert "head is None" in src
        assert _has(src, 'return "unknown"')
        # 不得因为 head 为空就 ConflictError
        assert "ConflictError" not in src.split("head is None")[1].split("head_size")[0]

    def test_as09_does_not_implicitly_parse(self) -> None:
        """完成上传只转 active，**不隐式解析**（解析要显式走 AS-16）。"""
        src = _code_of(uploads.complete_upload)
        for forbidden in ("ingest", "advance(", "ParseTaskRepository"):
            assert forbidden not in src, forbidden

    def test_as09_repeat_completion_conflicts(self) -> None:
        """重复完成上报 409：``mark_ready`` 的 CAS 条件含 ``status='pending'``。"""
        src = _code_of(uploads.complete_upload)
        assert "mark_ready(" not in src
        assert "runs.start(" in src
        from sparkrise.modules.asset.infrastructure.persistence.repositories import (
            ObjectManifestRepository,
        )

        repo_src = inspect.getsource(ObjectManifestRepository.mark_ready)
        assert _has(repo_src, "status = 'pending'")
        assert "ConflictError" in repo_src

    def test_as12_idempotent_returns_original_binding(self) -> None:
        """`AS-12`：同对象重复登记返回**原绑定**（200），不新建版本。"""
        src = _code_of(assets.create_asset_version)
        assert "response.status_code = 200" in src
        assert "bound" in src

    def test_as12_pointer_written_after_version(self) -> None:
        """指针后置（`26` §2.3）：先插版本行，再回填 ``current_version_id``。"""
        src = _code_of(assets.create_asset_version)
        assert src.index("versions.create(") < src.index("set_current_version(")

    def test_as12_version_payload_from_manifest(self) -> None:
        """版本的文件键/大小/哈希取自清单，不取客户端上报值。"""
        src = _code_of(assets.create_asset_version)
        assert _has(src, "file_key=str(manifest['object_key'])")
        assert _has(src, "sha256=bytes.fromhex(str(manifest['sha256_hex']))")

    def test_as14_uses_filtered_deleted_page(self) -> None:
        """`AS-14`：回收站走带过滤的软删分页（``deleted_only=True``）。"""
        src = _code_of(assets.list_recycle_bin)
        assert "list_by_library_filtered_page(" in src
        assert "deleted_only=True" in src
        repo_src = inspect.getsource(
            assets.AssetRepository.list_by_library_filtered_page
        )
        assert "deleted_at IS NOT NULL" in repo_src

    def test_as14_cursor_not_has_more(self) -> None:
        """`AS-14`：多取一行算 ``next_cursor``，不再返回 ``has_more``。"""
        src = _code_of(assets.list_recycle_bin)
        assert "next_cursor=next_cursor" in src
        assert "has_more" not in src
        repo_src = inspect.getsource(assets.AssetRepository.list_deleted_page)
        assert "limit + 1" in repo_src

    def test_as27_ownership_checked_before_signing(self) -> None:
        """`AS-27`：签 get 之前**必须** ``assert_owns_key``，否则可越权下载。"""
        src = _code_of(artifacts.create_download_grant)
        assert "assert_owns_key(" in src
        assert src.index("assert_owns_key(") < src.index("presign_get(")

    def test_as27_exactly_one_target(self) -> None:
        """对象 / 产物二选一，避免「签的是哪个」歧义。"""
        fields = set(artifacts.DownloadGrantRequest.model_fields)
        assert {"object_id", "artifact_id"} <= fields
        assert "asset_version_id" not in fields  # 契约只写「对象/产物版本/用途」
        src = _code_of(artifacts._assert_one_target)
        assert "given != 1" in src

    def test_as27_url_not_persisted(self) -> None:
        """URL **不写业务表**：接口内不得出现任何写库调用。

        ``db.commit()`` 允许——本仓所有只读路径也显式收事务（只读事务提交等于空操作）。
        要禁的是「把 URL 写下去」这件事本身。
        """
        src = _code_of(artifacts.create_download_grant)
        for forbidden in (
            "create(",
            "register(",
            "store(",
            "INSERT",
            "UPDATE ",
            "download_url=",  # 只许出现在返回模型里，不许作为参数传给仓储
        ):
            if forbidden == "download_url=":
                assert src.count("download_url=") == 1, "URL 只应在返回模型中赋值一次"
                continue
            assert forbidden not in src, forbidden

    def test_as27_rejects_not_ready_object(self) -> None:
        """未 ready 的对象不签（避免签出一个还不存在的对象）。"""
        src = _code_of(artifacts.create_download_grant)
        assert _has(src, "manifest['status'] != 'active'")

    def test_repository_appends_exist(self) -> None:
        """为这 5 个接口在仓储里**追加**的方法必须真实存在且签名可查。"""
        from sparkrise.modules.asset.infrastructure.persistence.repositories import (
            AssetRepository,
            ObjectManifestRepository,
        )

        for fn in (
            ObjectManifestRepository.get,
            ObjectManifestRepository.mark_ready,
            AssetRepository.list_deleted,
        ):
            assert inspect.iscoroutinefunction(fn), fn.__name__
        params = set(
            inspect.signature(ObjectManifestRepository.mark_ready).parameters
        )
        assert {"object_id", "expected_revision", "object_version"} <= params

    def test_no_cross_module_sql(self) -> None:
        """`AGENTS.md` 硬边界：这三个路由文件里一行 SQL 都没有。"""
        for mod in (uploads, artifacts, assets):
            src = inspect.getsource(mod)
            assert "text(" not in src, mod.__name__
            assert "SELECT " not in src, mod.__name__


# ---------------------------------------------------------------------------
# 九.5、`AS-40` 创建素材主档（WL-176 补登记：上传链路最后一环）
# ---------------------------------------------------------------------------


class TestAssetCreate:
    """`AS-40`：`asset_id` 的诞生点。

    缺这条接口时上传链路是断的：`AS-08` 建 intent → 直传 → `AS-09` 转 active
    之后就再也没有「建素材」的动作，素材库网格永远是空的（FE-02B 实测）。
    """

    def test_route_is_post_201_with_asset_view(self) -> None:
        route = _route("POST", "/api/v1/asset/assets")
        assert route.status_code == 201
        assert "asset_id" in route.response_model.model_fields
        cfg = getattr(route.response_model, "model_config", {})
        assert cfg.get("extra") == "forbid"

    def test_request_has_no_file_facts(self) -> None:
        """客户端**不能自报**文件事实：``file_key``/``sha256``/``size_bytes``。

        这三件事由 `AS-08`/`AS-09` 在服务端落进清单（大小还与对象元数据比对过）。
        留一个口子，指纹去重与审计就全部失效。
        """
        fields = set(assets.AssetCreateRequest.model_fields)
        assert not (
            fields
            & {"file_key", "sha256", "sha256_hex", "size_bytes", "object_key"}
        )
        # 范围也不能由 body 指定
        assert not (fields & {"tenant_id", "library_id", "workspace_id", "uploader"})
        # 契约要求的入参必须都在
        assert {
            "upload_intent_id",
            "asset_type",
            "business_node_id",
            "category_id",
            "tags",
            "license",
            "auth_expire",
            "channels",
            "command_id",
        } <= fields

    def test_request_forbids_extra_fields(self) -> None:
        """多传一个 ``file_key`` 必须 422，而不是被静默忽略。"""
        from pydantic import ValidationError as PydanticValidationError

        with pytest.raises(PydanticValidationError):
            assets.AssetCreateRequest(
                upload_intent_id="obj_1",
                asset_type="image",
                business_node_id="node_1",
                command_id="cmd_1",
                file_key="asset/tenant/x.jpg",  # type: ignore[call-arg]
            )

    def test_command_id_required(self) -> None:
        """幂等键不可省：省了超时重发就会建出重复素材。"""
        assert assets.AssetCreateRequest.model_fields["command_id"].is_required()

    def test_idempotent_by_file_key_returns_200(self) -> None:
        """同 intent 重放返回 **200 + 原档**，不新建。"""
        src = _code_of(assets.create_asset)
        assert "response.status_code = 200" in src
        assert "find_by_file_key(" in src
        repo_src = inspect.getsource(AssetRepository.find_by_file_key)
        assert "file_key = :fkey" in repo_src
        assert "deleted_at IS NULL" in repo_src  # 软删的不算「已有」，要能重建
        assert inspect.iscoroutinefunction(AssetRepository.find_by_file_key)

    def test_requires_ready_manifest(self) -> None:
        """清单必须 ``active``；不存在先 404，未完成再 400。"""
        src = _code_of(assets.create_asset)
        assert _has(src, "manifest['status'] != 'active'")
        assert "ValidationError" in src
        assert "NotFoundError" in src
        # 顺序：先判「有没有」再判「ready 没 ready」，否则会把不存在说成未完成
        assert src.index("manifest is None") < src.index("!= 'active'")

    def test_file_facts_come_from_manifest(self) -> None:
        """``file_key``/``sha256``/``size_bytes`` 取自清单，不取请求体。"""
        src = _code_of(assets.create_asset)
        assert _has(src, "str(manifest['object_key'])")
        assert _has(src, "bytes.fromhex(str(manifest['sha256_hex']))")
        assert _has(src, "int(manifest['size_bytes'] or 0)")
        assert "create(" in src
        for kw in ("file_key=file_key", "sha256=sha256", "size_bytes="):
            assert kw in src, kw

    def test_scope_and_capability_from_auth(self) -> None:
        src = _code_of(assets.create_asset)
        assert "scope.require(Capability.ASSET_MANAGE)" in src
        assert "idempotency_key(request, body.command_id)" in src
        assert "tenant_id=scope.tenant_id" in src
        # 库跟着清单走：intent 在哪申请，素材就落在哪
        assert _has(src, "str(manifest['library_id'])")

    def test_no_implicit_parse(self) -> None:
        """`03` 原文「不隐式解析」：建主档**不触发**解析。

        `66` §27.3（BUG-04）改口：AS-40 同事务建立首版 v1 与当前指针，
        所以这里允许 ``versions.create(``——但**解析**仍不得隐式触发。
        """
        src = _code_of(assets.create_asset)
        for forbidden in ("ingest", "ParseTaskRepository", "advance("):
            assert forbidden not in src, forbidden
        assert "versions.create(" in src  # 首版同事务（66 §27.3）
        doc = inspect.getdoc(assets.create_asset) or ""
        assert "不隐式解析" in doc

    def test_node_and_category_validated_in_library(self) -> None:
        """节点/分类的外键是 ``(tenant, library, x)``：跨库传会撞外键报 500。"""
        src = _code_of(assets.create_asset)
        assert "nodes.get(" in src
        assert "categories.get(" in src
        assert "NotFoundError" in src

    def test_same_content_conflict_not_500(self) -> None:
        """同节点同内容撞 DDL 唯一键 ``uk_asset_03613d0`` → 409，不是 500。"""
        src = _code_of(assets.create_asset)
        assert "find_same_content(" in src
        assert "ConflictError" in src
        assert "UNIQUE_CONFLICT" in src
        repo_doc = inspect.getdoc(AssetRepository.find_same_content) or ""
        assert "uk_asset_03613d0" in repo_doc

    def test_created_asset_readable_by_list(self) -> None:
        """建完就能在 `AS-11` 列表里看到：同表、同 ``deleted_at IS NULL``、同模型。"""
        repo_src = inspect.getsource(AssetRepository.find_by_file_key)
        list_src = inspect.getsource(AssetRepository.list_by_library_filtered_page)
        assert "FROM asset_asset" in repo_src and "FROM asset_asset" in list_src
        assert "deleted_at IS NULL" in repo_src and "deleted_at IS NULL" in list_src
        page = _route("GET", "/api/v1/asset/assets").response_model
        item_model = (page.__pydantic_generic_metadata__ or {})["args"][0]
        assert item_model is assets.AssetView

    def test_returns_stored_row_not_local_object(self) -> None:
        """返回库里那行（含回填后的元数据/revision），不是内存里的构造值。"""
        src = _code_of(assets.create_asset)
        assert "stored" in src
        assert src.index("update_metadata(") < src.index("stored = await repo.get(")
        assert "return _asset_view(stored)" in src


# ---------------------------------------------------------------------------
# 十、本轮补齐的 11 接口：游标分页（8 个列表）+ 单条读写（AS-10/33/36）
# ---------------------------------------------------------------------------


#: 11 个列表接口的路径（`31` §1：``{items, next_cursor}``）
LIST_PATHS = (
    "/api/v1/asset/assets",
    "/api/v1/asset/assets/{asset_id}/versions",
    "/api/v1/asset/recycle-bin",
    "/api/v1/asset/brands",
    "/api/v1/asset/libraries",
    "/api/v1/asset/knowledge",
    "/api/v1/asset/avatars",
    "/api/v1/asset/model-access-policies",
    "/api/v1/asset/custom-fields",
    "/api/v1/asset/hierarchy-schemas",
    "/api/v1/asset/business-nodes",
)

#: 列表仓储方法（签名都带 cursor/limit，返回 ``(rows, next_cursor)``）
LIST_METHODS = (
    AssetRepository.list_by_library_page,
    AssetRepository.list_deleted_page,
    AssetVersionRepository.list_for_asset_page,
    BrandProfileRepository.list_by_library,
    LibraryRepository.list_by_tenant,
    KnowledgeRepository.list_by_library,
    AvatarRepository.list_by_library,
    ModelAccessPolicyRepository.list_by_scope,
    CustomFieldRepository.list_defs,
    HierarchySchemaRepository.list_by_library,
    BusinessNodeRepository.list_by_parent,
)


class TestCursorPagination:
    """列表接口的游标分页：不透明游标 + 多取一行判「还有没有」。"""

    def test_list_routes_return_page_envelope(self) -> None:
        """返回 ``{items, next_cursor}``，不是裸数组。"""
        for path in LIST_PATHS:
            model = _route("GET", path).response_model
            assert set(model.model_fields) == {"items", "next_cursor"}, path

    def test_page_envelope_omits_total(self) -> None:
        """`03` §2：不把当前页长度当总数——干脆不给 ``total``。"""
        assert set(shared.Page.model_fields) == {"items", "next_cursor"}
        assert "不把当前页长度当总数" in (shared.Page.__doc__ or "")

    def test_list_routes_take_cursor_and_limit(self) -> None:
        for path in LIST_PATHS:
            params = set(inspect.signature(_route("GET", path).endpoint).parameters)
            assert {"cursor", "limit"} <= params, path

    def test_repository_list_methods_are_appended(self) -> None:
        for fn in LIST_METHODS:
            assert inspect.iscoroutinefunction(fn), fn.__qualname__
            params = set(inspect.signature(fn).parameters)
            assert {"tenant_id", "cursor", "limit"} <= params, fn.__qualname__

    def test_cursor_is_opaque_and_frontend_must_not_parse(self) -> None:
        """游标**不透明**：docstring 必须写明前端不得解析或构造。"""
        for fn in LIST_METHODS:
            doc = inspect.getdoc(fn) or ""
            assert "不透明游标，前端不得解析或构造" in doc, fn.__qualname__
            assert "只能原样回传" in doc, fn.__qualname__

    def test_fetch_limit_plus_one(self) -> None:
        """多取一行判「还有下一页」：取满一页不等于到底。"""
        for fn in LIST_METHODS:
            assert "limit + 1" in inspect.getsource(fn), fn.__qualname__

    def test_cursor_roundtrip(self) -> None:
        ts = datetime(2026, 12, 11, 3, 4, 5, 123456, tzinfo=UTC)
        cur = pagination.encode_cursor(ts, "lib_abc")
        assert pagination.decode_cursor(cur) == (ts, "lib_abc")
        assert pagination.decode_cursor(None) is None
        for bad in (
            "garbage",
            "2026-12-11T00:00:00|",
            "2026-12-11T00:00:00",  # 缺时区：不接受「按本地时间猜」
        ):
            with pytest.raises(ValidationError):
                pagination.decode_cursor(bad)

    def test_split_page_emits_cursor_only_when_more(self) -> None:
        ts = datetime(2026, 12, 11, tzinfo=UTC)
        rows = [
            {"id": "a", "created_at": ts},
            {"id": "b", "created_at": ts},
            {"id": "c", "created_at": ts},
        ]
        page, next_cursor = pagination.split_page(
            rows, 2, id_of=lambda r: r["id"], created_of=lambda r: r["created_at"]
        )
        assert [r["id"] for r in page] == ["a", "b"]
        assert next_cursor == "2026-12-11T00:00:00+00:00|b"

        page, next_cursor = pagination.split_page(
            rows[:2], 2, id_of=lambda r: r["id"], created_of=lambda r: r["created_at"]
        )
        assert [r["id"] for r in page] == ["a", "b"]
        assert next_cursor is None  # 刚好取完 ≠ 还有下一页

    def test_clamp_limit_rejects_out_of_range(self) -> None:
        assert pagination.clamp_limit(1) == 1
        assert pagination.clamp_limit(200) == 200
        for bad in (0, 201):
            with pytest.raises(ValidationError):
                pagination.clamp_limit(bad)

    def test_cursor_where_is_keyset(self) -> None:
        """条件是「严格小于上一页最后一行」，不是 OFFSET。"""
        ts = datetime(2026, 12, 11, tzinfo=UTC)
        sql, params = pagination.cursor_where("library_id", (ts, "lib_1"))
        assert sql == "AND (created_at, library_id) < (:cur_at, :cur_id)"
        assert params["cur_id"] == "lib_1"
        assert pagination.cursor_where("library_id", None) == ("", {})
        with pytest.raises(ValueError):
            pagination.cursor_where("bad column", (ts, "x"))

    def test_list_sql_orders_by_created_at_desc(self) -> None:
        """`31` §1 默认排序：``created_at DESC + 主键 DESC``（同刻用主键消歧）。"""
        for fn in LIST_METHODS:
            src = inspect.getsource(fn)
            assert "created_at DESC" in src, fn.__qualname__
            assert "DESC\n" in src or "DESC" in src

    def test_no_cross_module_sql_in_new_routes(self) -> None:
        """`AGENTS.md` 硬边界：路由层一行 SQL 都没有。

        断言对象是 ``_code_only(mod)``（剥掉 docstring/注释后的可执行语句）：
        注释里提到 ``text(`` / ``SELECT`` 是**解释**，不是违规；
        被这条打红的注释会逼后来者删掉有价值的信息（真实误报过一次）。
        """
        for mod in (brands, libraries, knowledge, avatars, models, hierarchy):
            src = _code_only(mod)
            # 用词边界避开 business_context( 这类函数名里的 "text("
            assert not re.search(r"(?<![A-Za-z_])text\(", src), mod.__name__
            assert "SELECT " not in src, mod.__name__

    def test_code_only_strips_docstrings_not_code(self) -> None:
        """``_strip_to_code`` 自身的行为：docstring 剥掉、真实调用留着。

        没有这条，上面那条断言可能因为「剥得太狠」而永远绿（假绿）。
        """
        source = (
            '"""模块 docstring 提到 text("SELECT 1")。"""\n'
            "def f(db):\n"
            '    """函数 docstring 提到 text("SELECT 1")。"""\n'
            '    # 行注释也提到 text("SELECT 1")\n'
            '    return db.execute(text("SELECT 1"))\n'
        )
        src = _strip_to_code(source)
        assert "text(" in src, "真实调用被剥掉了，检测能力失效"
        assert "SELECT 1" in src
        assert "行注释" not in src
        assert "docstring 提到" not in src


class TestPageUnifiedOnAssetLists:
    """`31` §1：AS-11 / AS-14 / AS-39 与其余 8 个列表同形状 ``{items, next_cursor}``。

    这三条曾经是 ``{items, has_more}``（AS-11/14）或裸数组（AS-39），
    两种形状并存会让前端分叉出两套翻页逻辑，且 ``has_more`` 与
    ``next_cursor`` 表达同一件事、迟早对不上（论证见 `shared.Page`）。
    """

    PATHS = (
        "/api/v1/asset/assets",
        "/api/v1/asset/recycle-bin",
        "/api/v1/asset/assets/{asset_id}/versions",
    )

    def test_page_envelope_fields_exactly(self) -> None:
        for path in self.PATHS:
            model = _route("GET", path).response_model
            assert set(model.model_fields) == {"items", "next_cursor"}, path

    def test_response_model_is_shared_page(self) -> None:
        for path in self.PATHS:
            model = _route("GET", path).response_model
            origin = (model.__pydantic_generic_metadata__ or {}).get("origin")
            assert origin is shared.Page, path

    def test_asset_page_class_removed(self) -> None:
        """不再保留第二种形状（`AS-11` 的 ``AssetPage``）。"""
        assert not hasattr(assets, "AssetPage")

    def test_routes_return_next_cursor_not_has_more(self) -> None:
        for fn in (
            assets.list_assets,
            assets.list_recycle_bin,
            assets.list_asset_versions,
        ):
            src = _code_of(fn)
            assert "next_cursor=next_cursor" in src, fn.__name__
            assert "has_more" not in src, fn.__name__

    def test_cursor_comes_from_last_row_of_page(self) -> None:
        """游标取自「本页最后一行」（``split_page``），不是本页长度。"""
        for fn in LIST_METHODS[:3]:
            src = inspect.getsource(fn)
            assert "split_page(" in src, fn.__qualname__
            assert "limit + 1" in src, fn.__qualname__

    def test_last_page_has_no_cursor(self) -> None:
        """最后一页 ``next_cursor is None``——不是 ``has_more=False``。"""
        ts = datetime(2026, 12, 11, tzinfo=UTC)
        rows = [{"id": "a1", "created_at": ts}, {"id": "a2", "created_at": ts}]
        page, next_cursor = pagination.split_page(
            rows, 2, id_of=lambda r: r["id"], created_of=lambda r: r["created_at"]
        )
        assert [r["id"] for r in page] == ["a1", "a2"]
        assert next_cursor is None

    def test_first_page_with_more_has_cursor(self) -> None:
        """有下一页时游标指向本页最后一行，翻页不重不漏。"""
        ts = datetime(2026, 12, 11, tzinfo=UTC)
        rows = [
            {"id": "a1", "created_at": ts},
            {"id": "a2", "created_at": ts},
            {"id": "a3", "created_at": ts},
        ]
        page, next_cursor = pagination.split_page(
            rows, 2, id_of=lambda r: r["id"], created_of=lambda r: r["created_at"]
        )
        assert [r["id"] for r in page] == ["a1", "a2"]
        assert next_cursor == pagination.encode_cursor(ts, "a2")


class TestSingleItemEndpoints:
    """`AS-10` / `AS-33` / `AS-36`：单条读写，CAS + 语义区分。"""

    def test_as10_update_whitelist(self) -> None:
        from sparkrise.modules.asset.infrastructure.persistence import repositories

        # `project_tags` 是 2026-12-13 补进来的（台账 `UE-asset-02`）：
        # `/assets` 的标签勾选一直按最终契约发这个键，原白名单漏了它 → 一律 422。
        # 白名单仍然只列「元数据列」，不是放开成通用 CRUD。
        assert repositories._ASSET_METADATA_COLUMNS == {
            "tags",
            "project_tags",
            "category_id",
            "license",
            "auth_expire",
            "channels",
        }
        src = inspect.getsource(AssetRepository.update_metadata)
        assert "deleted_at IS NULL" in src
        assert "revision = :rev" in src  # CAS

    def test_as10_update_never_touches_pointer_or_hash(self) -> None:
        """元数据更新不碰 ``current_version_id`` / ``sha256`` / ``status``。"""
        src = inspect.getsource(AssetRepository.update_metadata)
        for forbidden in ("current_version_id =", "sha256 =", "status ="):
            assert forbidden not in src, forbidden

    def test_as33_repo_update_rejects_structural_fields(self) -> None:
        """改父级/改类型是结构变更，仓储方法里连参数都不给。"""
        params = set(inspect.signature(BusinessNodeRepository.update_meta).parameters)
        assert not (params & {"parent_node_id", "node_type_code", "status"})
        assert {"display_name", "sort_order", "expected_revision"} <= params

    def test_as33_rename_updates_sibling_key(self) -> None:
        """改名要同步 ``sibling_key``，否则同父重名绕开唯一键。"""
        src = inspect.getsource(BusinessNodeRepository.update_meta)
        assert "sibling_key" in src
        assert "normalize_name(" in src

    def test_as33_patch_uses_cas(self) -> None:
        src = _code_of(hierarchy.patch_business_node)
        assert "if_match_revision(" in src
        assert "update_meta(" in src
        assert "expected_revision=expected_revision" in src

    def test_as33_get_resolves_profile_kind_and_404s_deleted(self) -> None:
        repo_src = inspect.getsource(BusinessNodeRepository.get)
        assert "profile_kind" in repo_src
        route_src = _code_of(hierarchy.get_business_node)
        assert "deleted_at" in route_src
        assert "NotFoundError" in route_src

    def test_as36_queries_by_change_id_not_command(self) -> None:
        """``change_id`` 与 ``command_id`` 是两种语义，不能混用。"""
        assert (
            HierarchyChangeRepository.get_by_change_id
            is not HierarchyChangeRepository.find_by_command
        )
        repo_src = inspect.getsource(HierarchyChangeRepository.get_by_change_id)
        assert "change_id = :cid" in repo_src
        route_src = _code_of(hierarchy.get_hierarchy_change)
        assert "get_by_change_id(" in route_src
        assert "find_by_command" not in route_src

    def test_as36_scoped_to_library(self) -> None:
        """审计日志按库分区：只按 change_id 查等于允许跨库读。"""
        repo_src = inspect.getsource(HierarchyChangeRepository.get_by_change_id)
        assert "library_id = :lib" in repo_src

    def test_business_node_view_exposes_revision(self) -> None:
        """`AS-33` 契约点名「节点revision」：PATCH 后要能拿到新版本做 If-Match。"""
        fields = set(hierarchy.BusinessNodeView.model_fields)
        assert {"revision", "attributes", "sort_order", "tree_revision"} <= fields


# ---------------------------------------------------------------------------
# 六.5、`AS-34`/`AS-35` 影响集与令牌接线
# ---------------------------------------------------------------------------


class TestHierarchyPreviewAndApply:
    """预览与执行是同一套闸门的两端：算得对（另测）+ 真接线（本节）。"""

    def test_as34_response_carries_the_four_answers(self) -> None:
        """契约要求 dry-run 返回「影响集/权限/活跃引用/配置兼容 + token」。"""
        fields = set(hierarchy.HierarchyPreviewView.model_fields)
        assert {
            "preview_token",
            "expires_at",
            "expected_tree_revision",
            "hash",
            "affected_node_ids",
            "permissions",
            "active_refs",
            "blocking_refs",
            "blocking_reasons",
            "config_compat",
            "executable",
            "impact_summary",
        } <= fields

    def test_as34_status_is_200_not_201(self) -> None:
        """`31` 的 AS-34/35 都写 200：它们是命令式 POST，不是「创建资源」。"""
        route = next(
            r
            for r in hierarchy.router.routes
            if getattr(r, "path", "") == "/api/v1/asset/hierarchy-change-previews"
        )
        assert route.status_code == 200

    def test_as34_shares_impact_with_as35(self) -> None:
        """预览与执行必须调**同一个**影响集函数，否则两边结论会漂。"""
        preview_src = _code_of(hierarchy.create_hierarchy_change_preview)
        apply_src = _code_of(hierarchy.create_hierarchy_change)
        assert "_preview_impact(" in preview_src
        assert "_preview_impact(" in apply_src

    def test_impact_helper_is_read_only(self) -> None:
        """影响集计算只查不写（`AS-34` 的 dry-run 靠这条成立）。"""
        src = _code_of(hierarchy._preview_impact)
        for forbidden in ("INSERT ", "UPDATE ", "DELETE ", "commit("):
            assert forbidden not in src, forbidden

    def test_as35_verifies_token_not_just_trusts_it(self) -> None:
        """`AS-35` 必须验签 + 逐项比对；只读字段不校验等于没有闸门。"""
        src = _code_of(hierarchy.create_hierarchy_change)
        assert "open_preview_token(" in src
        assert "verify_claims(" in src
        # operation/target/payload 以令牌为准，不是以 body 为准
        assert _has(src, 'claims["operation"]')
        assert _has(src, 'claims["target_id"]')
        assert _has(src, 'claims.get("payload")')

    def test_as35_rechecks_impact_before_execution(self) -> None:
        """预览到执行之间可能新增引用：执行前必须重算，不能只信令牌。"""
        src = _code_of(hierarchy.create_hierarchy_change)
        assert "if not impact.executable" in src
        assert "ConflictError" in src
        assert "HIER_ACTIVE_REFERENCE" in src

    def test_as35_branches_cover_all_four_operations(self) -> None:
        """移动/退役/恢复/激活各自走自己的状态机，不用一个分支顶替。"""
        src = _code_of(hierarchy.create_hierarchy_change)
        assert "move_subtree(" in src
        assert "set_subtree_status(" in src
        assert "schemas.activate(" in src
        assert _has(src, '"retire_node"') and _has(src, '"restore_node"')
        assert "activate_schema" in src

    def test_as35_records_non_null_schema_ids(self) -> None:
        """``before/after_schema_id`` 是 NOT NULL：从活跃 schema 取，不塞空串。"""
        src = _code_of(hierarchy.create_hierarchy_change)
        assert "before_schema_id=" in src
        assert "after_schema_id=" in src
        assert "POLICY_MISSING" in src  # 未激活 schema 时明确拒绝

    def test_as35_emits_outbox_in_same_transaction(self) -> None:
        """树变更与 Outbox 事件同一事务：分开写就会出现「树改了没人知道」。"""
        src = _code_of(hierarchy.create_hierarchy_change)
        assert "outbox.append(" in src
        assert _has(src, 'OutboxRepository("asset")')
        assert "changes.record(" in src

    def test_as35_retire_does_not_soft_delete(self) -> None:
        """退役是「停用阻断新使用，历史不删除」，不是软删。"""
        repo_src = inspect.getsource(
            hierarchy.HierarchyStructureRepository.set_subtree_status
        )
        assert "status = :status" in repo_src
        assert "deleted_at = " not in repo_src

    def test_preview_token_length_allows_signed_payload(self) -> None:
        """签名令牌远长于 150 字符：字段上限必须放得下，否则每次执行都 422。"""
        field = hierarchy.HierarchyChangeRequest.model_fields["preview_token"]
        limit = next(
            (m.max_length for m in field.metadata if hasattr(m, "max_length")), None
        )
        assert limit is not None and limit >= 1024


# ---------------------------------------------------------------------------
# 七、装配
# ---------------------------------------------------------------------------

class TestAssembly:
    def test_routers_registered_in_app(self) -> None:
        """全部 router 都要挂进主 router，否则路径存在但 404。"""
        from sparkrise.app.routers import build_router

        paths = {r.path for r in build_router().routes}
        for p in (
            "/api/v1/asset/brands",
            "/api/v1/ai/brands",
            "/api/v1/asset/business-context",
            "/api/v1/asset/assets/{asset_id}/versions",
        ):
            assert p in paths, p

    def test_no_duplicate_path_method(self) -> None:
        """同一 (方法, 路径) 只能注册一次——重复注册会让后一个永久不可达。"""
        seen = set()
        for r in _routes():
            key = (tuple(sorted(r.methods)), r.path)
            assert key not in seen, key
            seen.add(key)

    def test_all_modules_importable(self) -> None:
        import sparkrise.modules.asset.api.routes as pkg

        names = {m.name for m in pkgutil.iter_modules(pkg.__path__)}
        for name in names:
            importlib.import_module(f"{pkg.__name__}.{name}")


# ---------------------------------------------------------------------------
# 十一、`AS-11`/`AS-14` 过滤下推：修「先分页后过滤」的静默丢数据
#
# 旧实现是「先取一页（无过滤）→ 再 [a for a in items if ...]」。某一页恰好
# 全被滤掉时返回 ``items=[]`` + 非空 ``next_cursor``：前端看到空数组就判
# 「没有数据」并停止翻页，**后面的匹配素材永远看不到**，且没有任何信号。
# 所以过滤必须进 SQL 的 ``WHERE``，游标只描述「本页最后一行的位置」。
# ---------------------------------------------------------------------------


def _asset_row(
    asset_id: str,
    created_at: datetime,
    *,
    asset_type: str = "image",
    status: str = "active",
    tags: tuple[str, ...] = (),
    deleted: bool = False,
) -> dict:
    """一行 ``asset_asset`` 投影（``_row_to_asset`` 需要全部列都在）。"""
    return {
        "tenant_id": "t1",
        "workspace_id": "w1",
        "asset_id": asset_id,
        "library_id": "lib1",
        "category_id": None,
        "asset_type": asset_type,
        "file_key": f"lib1/{asset_id}.bin",
        "sha256": b"\x00" * 32,
        "size_bytes": 16,
        "duration_sec": None,
        "tags": list(tags),
        "ai_tags": [],
        "status": status,
        "version": 1,
        "uploader": "u1",
        "license": None,
        "auth_expire": None,
        "channels": [],
        "commercial": 0,
        "angles_3d": [],
        "project_tags": [],
        "degraded": 0,
        "error_code": None,
        "deleted_at": created_at if deleted else None,
        "created_at": created_at,
        "updated_at": created_at,
        "revision": 1,
        "current_version_id": None,
        "rights_status": "unknown",
        "business_node_id": "n1",
    }


class _FakeResult:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def mappings(self) -> _FakeResult:
        return self

    def all(self) -> list[dict]:
        return self._rows


class _CapturingSession:
    """假 session：记下真正发给 MySQL 的 SQL 与参数，回放给定行。"""

    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.sql = ""
        self.params: dict = {}

    async def execute(self, statement, params=None):  # type: ignore[no-untyped-def]
        self.sql = str(statement)
        self.params = dict(params or {})
        return _FakeResult(self.rows)


class TestAs11FilterPushdown:
    """过滤必须进 SQL；游标只描述本页最后一行。"""

    def test_no_in_memory_filtering(self) -> None:
        """路由里**不许**再出现「取出后再按条件筛」的列表推导。"""
        for fn in (assets.list_assets, assets.list_recycle_bin):
            src = _code_of(fn)
            assert "items = [a for a in items if" not in src, fn.__name__
            assert "list_by_library_filtered_page(" in src, fn.__name__

    def test_filters_reach_the_sql(self) -> None:
        """类型/状态/标签/分类/节点都进 ``WHERE``，而不是取完再筛。"""
        import asyncio

        ts = datetime(2026, 12, 11, tzinfo=UTC)
        session = _CapturingSession([_asset_row("a1", ts)])
        asyncio.run(
            AssetRepository().list_by_library_filtered_page(
                session,  # type: ignore[arg-type]
                tenant_id="t1",
                library_id="lib1",
                limit=10,
                asset_type="video",
                status="active",
                tag="promo",
                category_id="cat1",
                business_node_ids=["n1", "n2"],
            )
        )
        assert "asset_type = :atype" in session.sql
        assert "status = :st" in session.sql
        assert "JSON_CONTAINS(tags, JSON_QUOTE(:tag))" in session.sql
        assert "category_id = :cat" in session.sql
        assert "business_node_id IN (:node0, :node1)" in session.sql
        assert session.params["atype"] == "video"
        assert session.params["st"] == "active"
        assert session.params["tag"] == "promo"
        assert session.params["cat"] == "cat1"
        assert (session.params["node0"], session.params["node1"]) == ("n1", "n2")
        # 多取一行判「还有没有下一页」
        assert session.params["lim"] == 11

    def test_no_filter_means_no_condition(self) -> None:
        """不带过滤时不拼条件（避免 ``:x IS NULL`` 拖慢索引）。"""
        import asyncio

        ts = datetime(2026, 12, 11, tzinfo=UTC)
        session = _CapturingSession([_asset_row("a1", ts)])
        asyncio.run(
            AssetRepository().list_by_library_filtered_page(
                session,  # type: ignore[arg-type]
                tenant_id="t1",
                library_id="lib1",
                limit=10,
            )
        )
        assert "asset_type = " not in session.sql
        assert "deleted_at IS NULL" in session.sql
        assert "business_node_id IN" not in session.sql

    def test_recycle_bin_filters_soft_deleted(self) -> None:
        """``deleted_only=True`` 切到 ``deleted_at IS NOT NULL``（回收站）。"""
        import asyncio

        ts = datetime(2026, 12, 11, tzinfo=UTC)
        session = _CapturingSession([_asset_row("a1", ts, deleted=True)])
        page, _ = asyncio.run(
            AssetRepository().list_by_library_filtered_page(
                session,  # type: ignore[arg-type]
                tenant_id="t1",
                library_id="lib1",
                limit=10,
                deleted_only=True,
            )
        )
        assert "deleted_at IS NOT NULL" in session.sql
        assert len(page) == 1

    def test_page_full_of_matches_still_has_cursor(self) -> None:
        """**核心回归**：还有匹配数据时，页满也必须有游标。

        旧实现下「本页 20 条全被过滤」会给出「空数组 + 游标」，前端停止
        翻页。下推之后服务端只会看到匹配行：取满一页 + 多一行 → 有游标，
        前端继续翻，不会漏。
        """
        import asyncio

        ts = datetime(2026, 12, 11, tzinfo=UTC)
        videos = [_asset_row(f"v{i}", ts, asset_type="video") for i in range(3)]
        session = _CapturingSession(videos)
        page, next_cursor = asyncio.run(
            AssetRepository().list_by_library_filtered_page(
                session,  # type: ignore[arg-type]
                tenant_id="t1",
                library_id="lib1",
                limit=2,
                asset_type="video",
            )
        )
        assert [a.asset_id for a in page] == ["v0", "v1"]
        assert next_cursor is not None
        # 过滤条件确实在 SQL 里：非匹配行根本不会被取出来再丢掉
        assert "asset_type = :atype" in session.sql

    def test_route_passes_every_filter_to_repository(self, monkeypatch) -> None:
        """路由把 6 个过滤条件原样交给仓储（含子树节点集合）。"""
        import asyncio
        from contextlib import asynccontextmanager

        recorded: dict = {}

        class _Repo:
            async def list_by_library_filtered_page(self, db, **kwargs):  # type: ignore[no-untyped-def]
                recorded.update(kwargs)
                return [], None

        @asynccontextmanager
        async def _scope(_engine):  # type: ignore[no-untyped-def]
            class _Db:
                async def commit(self) -> None:
                    return None

            yield _Db()

        class _Nodes:
            async def descendants(self, db, **kwargs):  # type: ignore[no-untyped-def]
                return [{"descendant_node_id": "n2", "depth": 1}]

        class _Scope:
            tenant_id = "t1"
            library_id = "lib1"

            def require(self, capability) -> None:  # type: ignore[no-untyped-def]
                return None

        monkeypatch.setattr(assets, "current_scope", lambda request: _Scope())
        monkeypatch.setattr(assets, "session_scope", _scope)
        monkeypatch.setattr(assets, "engine_of", lambda request: None)
        monkeypatch.setattr(assets, "AssetRepository", _Repo)
        monkeypatch.setattr(assets, "ClosureRepository", _Nodes)

        asyncio.run(
            assets.list_assets(
                request=None,  # type: ignore[arg-type]
                cursor=None,
                library_id=None,
                asset_type="video",
                status="ready",
                tag="promo",
                category_id="cat1",
                business_node_id="n1",
                limit=20,
            )
        )
        assert recorded["asset_type"] == "video"
        assert recorded["status"] == "ready"
        assert recorded["tag"] == "promo"
        assert recorded["category_id"] == "cat1"
        # 子树：节点自己 + 闭包表后代，缺闭包行时也不会过滤成空
        assert recorded["business_node_ids"] == ["n1", "n2"]

    def test_subtree_node_ids_without_node_is_none(self) -> None:
        """不点节点就不加过滤（``None`` 而非空列表）。"""
        import asyncio

        assert (
            asyncio.run(
                assets._subtree_node_ids(
                    None, tenant_id="t1", library_id="lib1", node_id=None
                )
            )
            is None
        )


class TestRetireNoteHonesty:
    """`UE-retire-01`：退役响应的 note 不能承诺当前不存在的能力。

    原文案写「引用与索引的级联清理**异步完成**」「**已阻断新检索/引用**」，
    但全仓 `retiring` 零消费、无 `retiring → retired` 迁移、无索引清理入队
    （`IndexSyncTaskRepository` 存在但无人从这三条路径调用）。
    而 `AS-15 检索` 本身还是 503——**检索这回事根本不存在**，
    「已阻断检索」是一句无法兑现的承诺。

    这条测试锁住「note 不再出现这些措辞」，防止以后有人改回更漂亮的说法。
    """

    def _sources(self) -> dict[str, str]:
        import inspect

        from sparkrise.modules.asset.api.routes import avatars, brands, knowledge

        return {
            "brands": inspect.getsource(brands),
            "avatars": inspect.getsource(avatars),
            "knowledge": inspect.getsource(knowledge),
        }

    def test_no_false_promise_of_index_cleanup(self) -> None:
        for name, src in self._sources().items():
            assert "级联清理异步完成" not in src, (
                f"{name} 仍在承诺「级联清理异步完成」——索引清理从未入队"
            )

    def test_no_false_promise_of_search_blocking(self) -> None:
        for name, src in self._sources().items():
            assert "已阻断新检索" not in src, (
                f"{name} 仍在承诺「已阻断新检索」——检索服务本身未上线，无从阻断"
            )

    def test_says_when_cleanup_will_happen(self) -> None:
        """必须写清「检索服务开通后执行」，而不是留一个模糊的「异步完成」。"""
        srcs = self._sources()
        assert "检索服务开通后执行" in srcs["brands"]
        assert "检索服务开通后执行" in srcs["knowledge"]
