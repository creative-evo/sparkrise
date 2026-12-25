"""业务层级路由（`AS-30` ~ `AS-38`）。

| ID | 方法/路径 | 实现 |
| --- | --- | --- |
| AS-30 | ``GET /api/v1/asset/hierarchy-schemas`` | ✅（``Page<HierarchySchemaView>``，游标分页） |
| AS-30 | ``POST /api/v1/asset/hierarchy-schemas`` | ✅ |
| AS-31 | ``PATCH /api/v1/asset/hierarchy-schemas/{schema_id}`` | ✅（改 draft / seal） |
| AS-32 | ``GET /api/v1/asset/business-nodes`` | ✅（``Page<BusinessNodeView>``，游标分页） |
| AS-32 | ``POST /api/v1/asset/business-nodes`` | ✅ |
| AS-33 | ``GET /api/v1/asset/business-nodes/{node_id}`` | ✅ |
| AS-33 | ``PATCH /api/v1/asset/business-nodes/{node_id}`` | ✅（仅展示字段；审计接线见 docstring） |
| AS-34 | ``POST /api/v1/asset/hierarchy-change-previews`` | ✅（影响集 + 10 分钟 ``preview_token``） |
| AS-35 | ``POST /api/v1/asset/hierarchy-changes`` | ✅（``move_node``/``retire_node``/``restore_node``/``activate_schema``） |
| AS-36 | ``GET /api/v1/asset/hierarchy-changes/{change_id}`` | ✅ |
| AS-37 | ``GET /api/v1/asset/business-nodes/{node_id}/profile`` | ✅ |
| AS-37 | ``PATCH /api/v1/asset/business-nodes/{node_id}/profile`` | ✅ |
| AS-38 | ``GET /api/v1/asset/business-context`` | ✅ |

## 结构变更为什么必须两级（preview → apply）

`AS-34`/`AS-35` 的设计是「先干跑看影响集，再拿 token 原子执行」。
移动一个节点会重建整棵子树的闭包边，影响面可能是几百个节点；
没有预览就直接执行，用户没法知道自己在动什么。

`AS-34` 算出四件事——**影响集**（`application/hierarchy_impact.py`）、
**权限**、**活跃引用**、**配置兼容**——然后签发 10 分钟 ``preview_token``
（`application/hierarchy_preview.py`：HMAC 签名 + 六项声明固定）。
`AS-35` 逐项比对令牌，**再回库重算一遍影响集**（预览到执行之间可能新增引用），
才在同一个事务里改树 + 写闭包 + 记 ``hierarchy_change`` + 发 Outbox 事件。

`AS-34` 是**纯 dry-run**：只用只读查询（``HierarchyRepository.get`` 而不是
``get_or_create``），一行 INSERT/UPDATE/DELETE 都没有。

## 变更日志必须归属某个 schema

``asset_hierarchy_change.before_schema_id`` / ``after_schema_id`` 在真实 DDL 里
是 **NOT NULL**：层级结构的每次改动都在某个「节点类型定义」之下发生，
不存在「无 schema 的变更」。所以库还没激活 schema 时，结构变更无法登记——
这时明确拒绝，而不是塞空串进一个 NOT NULL 列。

## 闭包表：移动时「全删再重建」

`AS-35` 的移动走 ``ClosureRepository.move_subtree``：删掉子树作为后代的
全部外部边，再按新父祖先链重建。**只改直接边会让孙节点的祖先仍是旧链**，
这是闭包表最常见的错。
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from sparkrise.common.auth.capabilities import Capability
from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    ForbiddenError,
    InternalError,
    NotFoundError,
    ReasonCode,
    RevisionMismatchError,
    ValidationError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.common.db import session_scope
from sparkrise.common.db_cas import lock_row
from sparkrise.common.jsoncol import json_dict
from sparkrise.common.outbox import OutboxRepository
from sparkrise.modules.asset.api.routes.shared import (
    Page,
    current_scope,
    engine_of,
    idempotency_key,
    if_match_revision,
    not_implemented,
    reject_expressions,
    resolve_library,
    workspace_of,
)
from sparkrise.modules.asset.application.hierarchy_impact import (
    Impact,
    compute_impact,
)
from sparkrise.modules.asset.application.hierarchy_preview import (
    derive_preview_key,
    open_preview_token,
    payload_hash,
    sign_preview_token,
    verify_claims,
)
from sparkrise.modules.asset.infrastructure.persistence.hierarchy_repository import (
    ClosureRepository,
    HierarchyChangeRepository,
    HierarchyRepository,
    HierarchySchemaRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.hierarchy_structure import (
    HierarchyStructureRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.profile_repository import (
    BrandProfileRepository,
    CompanyProfileRepository,
    ProductProfileRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    BusinessNodeRepository,
)

router = APIRouter(prefix="/api/v1/asset", tags=["asset"])

#: ``AS-37`` 允许的 profile 类型（白名单，防任意字符串打到别的表）
PROFILE_KINDS: frozenset[str] = frozenset({"company", "brand", "product"})

#: ``AS-35`` 已实现的结构变更类型（`03` §244 白名单）。
#: ``create_node``/``rename_node``/``update_profile`` 不走这里——它们由
#: `AS-32`/`AS-33`/`AS-37` 各自执行，只是共用同一张变更日志表。
#: 其余名字（``delete_node``/``schema_activate``）是历史拼法，明确拒绝，
#: 免得「退役节点」被当成「删掉」或「激活配置」被当成「移动」执行。
IMPLEMENTED_OPERATIONS: frozenset[str] = frozenset(
    {"move_node", "retire_node", "restore_node", "activate_schema"}
)

#: 目标节点的两种字段名：`31` 写的是 ``target_id``，早先实现用了
#: ``target_node_id``。两者都收，但**必须恰好给一个**。
_TARGET_FIELDS: tuple[str, str] = ("target_id", "target_node_id")

#: 两个模型共用同一份 operation 正则：白名单改一处就够，不会一边收一边拒
_OPERATION_PATTERN = "^(" + "|".join(sorted(IMPLEMENTED_OPERATIONS)) + ")$"


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------


class HierarchySchemaView(BaseModel):
    """`AS-30/31`：节点类型定义（版本化、封版后不可改）。"""

    model_config = ConfigDict(extra="forbid")

    schema_id: str
    version_no: int
    status: str
    definition: dict[str, Any]
    definition_hash: str | None
    sealed_at: datetime | None
    revision: RevisionInt


class HierarchySchemaCreateRequest(BaseModel):
    """`AS-30` POST：配置草稿（**限白名单 JSON**）。"""

    model_config = ConfigDict(extra="forbid")

    definition: dict[str, Any]
    command_id: str | None = Field(default=None, max_length=150)


class HierarchySchemaPatchRequest(BaseModel):
    """`AS-31` PATCH：改草稿 / 封版请求（同资源动作）。

    ``seal=true`` 时对 ``definition_hash`` 做封版；否则要求带 ``definition``
    改草稿。两种意图不能同时表达——一次请求既改内容又封版，
    封的是「改了一半的定义」还是「改完的定义」就说不清了。
    """

    model_config = ConfigDict(extra="forbid")

    seal: bool = False
    definition: dict[str, Any] | None = None


class BusinessNodeView(BaseModel):
    """`AS-32/33`：业务节点。

    带 ``revision``：节点自己的行修订号（**不是库的 ``tree_revision``**）。
    PATCH 之后客户端要拿它做下一次 ``If-Match``，缺了这个字段就只能
    「改完再查一次」才知道新版本。

    ``attributes`` 是 schema 允许的扩展字段（`26`：只存类型 schema 允许的键，
    不复制品牌/产品核心字段），``sort_order`` 是同父展示顺序。
    三者在 `AS-33` 契约里点名为「节点revision/名称/排序/扩展字段」。

    ``asset_count`` 是该节点**子树内**未删除素材条数（**含自身**），口径与
    `AS-11` 的 ``business_node_id`` 过滤严格一致。**查询期算，不是表列**
    （`26` DBT-079 明确禁止冗余计数列）。列表与详情必须是同一个值——
    否则会出现「列表 12 条、点进去 0 条」。
    """

    model_config = ConfigDict(extra="forbid")

    node_id: str
    library_id: str
    parent_node_id: str | None
    node_type_code: str
    display_name: str | None
    profile_kind: str | None
    asset_count: int
    attributes: dict[str, Any]
    sort_order: int
    revision: RevisionInt
    tree_revision: RevisionInt


class BusinessNodeCreateRequest(BaseModel):
    """`AS-32` POST：``expected_tree_revision`` 必带（并发建节点防护）。"""

    model_config = ConfigDict(extra="forbid")

    node_type_code: str = Field(min_length=1, max_length=64)
    display_name: str | None = Field(default=None, max_length=255)
    parent_node_id: str | None = Field(default=None, max_length=150)
    profile_kind: str | None = Field(default=None, max_length=16)
    expected_tree_revision: RevisionInt = Field(ge=1)
    command_id: str | None = Field(default=None, max_length=150)


class BusinessNodePatchRequest(BaseModel):
    """`AS-33` PATCH：**只接合法非结构编辑**。

    ``parent_node_id``/``node_type_code``/``status`` 不在模型里——
    它们属于结构变更，必须走 `AS-34`/`AS-35` 的预检 + 执行。
    裸 PATCH 改父级等于绕过影响集校验。
    """

    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, min_length=1, max_length=255)
    sort_order: int | None = None


class _TargetMixin(BaseModel):
    """``AS-34``/``AS-35`` 共用的目标节点字段解析。

    `31` 的入参名是 ``target_id``，早期实现写成了 ``target_node_id``。
    两个名字都收（``extra="forbid"`` 下不认的名字会 422），但**必须恰好给一个**：
    两个都给且不一致时无从判断用户想改谁。
    """

    model_config = ConfigDict(extra="forbid")

    target_id: str | None = Field(default=None, min_length=1, max_length=150)
    target_node_id: str | None = Field(default=None, min_length=1, max_length=150)

    @model_validator(mode="after")
    def _check_target(self) -> "_TargetMixin":
        given = {f: getattr(self, f) for f in _TARGET_FIELDS if getattr(self, f)}
        if len(given) > 1:
            raise ValueError("target_id 与 target_node_id 只能给一个")
        return self

    @property
    def resolved_target_id(self) -> str | None:
        return self.target_id or self.target_node_id


class HierarchyPreviewRequest(_TargetMixin):
    """`AS-34` POST：干跑（**不授权、不执行**）。

    ``operation`` 只收 `03` §244 的四个结构动作：``create_node`` 走 `AS-32`、
    改名/排序走 `AS-33`，它们没有「影响集」可言，不该占用预览闸门。

    ``schema_id`` 只对 ``activate_schema`` 有意义（要激活哪一版）；其余操作
    留空即可——执行时会用「当前活跃 schema」重算兼容性。
    """

    model_config = ConfigDict(extra="forbid")

    operation: str = Field(pattern=_OPERATION_PATTERN)
    payload: dict[str, Any] = Field(default_factory=dict)
    expected_tree_revision: RevisionInt = Field(ge=1)
    schema_id: str | None = Field(default=None, max_length=150)
    command_id: str | None = Field(default=None, max_length=150)


class HierarchyPreviewView(BaseModel):
    """`AS-34`：影响集 + 10 分钟预览令牌。

    字段对应契约 `31` 的 ``HierarchyPreview``：``preview_token`` /
    ``expires_at`` / ``expected_tree_revision`` / ``impact_summary`` /
    ``blocking_reasons`` / ``hash``；另外把「权限」「活跃引用」「配置兼容」
    三块拆成独立字段返回，前端不用再解析 ``impact_summary``。

    ``executable=false`` 时 ``blocking_reasons`` 必非空——这是「为什么不能执行」
    的唯一出处，只用布尔值会让前端只能显示「不可执行」而说不出原因。
    """

    model_config = ConfigDict(extra="forbid")

    preview_token: str
    expires_at: datetime
    expected_tree_revision: RevisionInt
    #: payload 规范化 sha256（`31` 的 ``hash``）：令牌里也存同一份
    hash: str
    operation: str
    target_id: str
    executable: bool
    impact_summary: dict[str, Any]
    affected_node_ids: list[str]
    permissions: dict[str, Any]
    active_refs: list[dict[str, Any]]
    blocking_refs: list[dict[str, Any]]
    blocking_reasons: list[dict[str, str]]
    config_compat: dict[str, Any]


class HierarchyChangeRequest(_TargetMixin):
    """`AS-35` POST：原子执行结构变更。

    契约 `31` 的入参只有 ``preview_token`` / ``command_id`` /
    ``expected_tree_revision``：**operation 与 target 由令牌携带**，客户端不必
    重报。重报了就必须与令牌一致（``verify_claims`` 逐项比对）——既能拦住
    「预览 A、执行 B」，也不给客户端用自报字段覆盖令牌的机会。
    """

    model_config = ConfigDict(extra="forbid")

    preview_token: str = Field(min_length=1, max_length=4096)
    expected_tree_revision: RevisionInt = Field(ge=1)
    operation: str | None = Field(default=None, pattern=_OPERATION_PATTERN)
    payload: dict[str, Any] = Field(default_factory=dict)
    command_id: str | None = Field(default=None, max_length=150)


class HierarchyChangeView(BaseModel):
    """`AS-35/36`：已提交变更（最小不可变审计）。

    ``after_schema_id`` 只有 ``activate_schema`` 时才与 ``before`` 不同——
    「返回已提交 change_id 和版本」（`03`）里的「版本」包含 schema 版本。
    """

    model_config = ConfigDict(extra="forbid")

    change_id: str
    operation: str
    target_node_id: str
    before_tree_revision: RevisionInt
    after_tree_revision: RevisionInt
    after_schema_id: str | None = None
    applied_at: datetime
    idempotent: bool


class ProfileView(BaseModel):
    """`AS-37`：业务资料（company / brand / product 三选一）。

    ``company``/``product`` 挂在 ``node_id`` 上；``brand`` 的 ``brand_id``
    就是节点 id（DDL 原文），所以三者可以用同一个壳返回。
    品牌资料与 `AS-02` 是同一份数据，这里只换入口不换实现。
    """

    model_config = ConfigDict(extra="forbid")

    node_id: str
    profile_kind: str
    fields: dict[str, Any]
    revision: RevisionInt


class ProfilePatchRequest(BaseModel):
    """`AS-37` PATCH：``profile_kind`` + 该类型的字段。"""

    model_config = ConfigDict(extra="forbid")

    profile_kind: str = Field(pattern="^(company|brand|product)$")
    fields: dict[str, Any] = Field(default_factory=dict)


class BusinessContextView(BaseModel):
    """`AS-38`：当前路径 + 语义版本。

    ``tree_revision``/``authz_revision``/``schema_hash`` 三个版本一起返回，
    前端才能判断「我手里的上下文是不是过期了」。
    写命令仍由服务端重核，这个接口的结果**不能当作授权凭据**。
    """

    model_config = ConfigDict(extra="forbid")

    library_id: str
    node_id: str
    path_node_ids: list[str]
    tree_revision: RevisionInt
    authz_revision: RevisionInt
    active_schema_id: str | None
    schema_definition_hash: str | None
    query_mode: str


# ---------------------------------------------------------------------------
# AS-30 / AS-31 层级 schema
# ---------------------------------------------------------------------------


@router.get("/hierarchy-schemas", response_model=Page[HierarchySchemaView])
async def list_hierarchy_schemas(
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=50, ge=1, le=200),
) -> Page[HierarchySchemaView]:
    """`AS-30` GET：本库 schema 版本列表。

    返回**全部状态**（draft/sealed/active）：配置页要同时回答
    「草稿还差什么」和「线上跑的是哪一版」。哪个版本生效由
    ``asset_business_hierarchy.active_schema_id`` 决定，`AS-38` 会给，
    这里不去猜（「封版」≠「上线」，`AS-31` 原文）。

    游标**不透明，前端不得解析或构造，只能原样回传**。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)

    repo = HierarchySchemaRepository()
    async with session_scope(engine_of(request)) as db:
        rows, next_cursor = await repo.list_by_library(
            db,
            tenant_id=scope.tenant_id,
            library_id=lib,
            cursor=cursor,
            limit=limit,
        )
        await db.commit()

    return Page[HierarchySchemaView](
        items=[_schema_view(row) for row in rows],
        next_cursor=next_cursor,
    )


@router.post("/hierarchy-schemas", response_model=HierarchySchemaView, status_code=201)
async def create_hierarchy_schema(
    body: HierarchySchemaCreateRequest,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> HierarchySchemaView:
    """`AS-30` POST：建 schema 草稿（201，版本号自动 +1）。

    定义只允许白名单 JSON：``$`` 开头的键直接拒（表达式注入入口）。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)
    idempotency_key(request, body.command_id)
    reject_expressions(body.definition, "definition")

    repo = HierarchySchemaRepository()
    async with session_scope(engine_of(request)) as db:
        created = await repo.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_of(scope),
            library_id=lib,
            definition=body.definition,
            status="draft",
        )
        row = await repo.get(
            db,
            tenant_id=scope.tenant_id,
            library_id=lib,
            schema_id=str(created["schema_id"]),
        )
        await db.commit()
    if row is None:
        raise NotFoundError(message="schema 不存在")
    return _schema_view(row)


@router.patch(
    "/hierarchy-schemas/{schema_id}", response_model=HierarchySchemaView
)
async def patch_hierarchy_schema(
    schema_id: str,
    body: HierarchySchemaPatchRequest,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> HierarchySchemaView:
    """`AS-31` PATCH：改草稿（``definition``）或封版（``seal=true``）。

    ## 两条分支，同一个资源动作

    `AS-31` 原文「seal 请求在同资源动作提交」，所以封版不是单独的 POST，
    而是同一个 PATCH 的 ``seal=true``。两条分支都吃同一个 ``If-Match``。

    ## 只编辑 draft

    改定义走 ``update_draft``，SQL 条件里带 ``status='draft' AND sealed_at IS NULL``：
    已封版的定义是封版凭据（``definition_hash`` 被激活指针引用），
    改了它已生效的层级语义就对不上历史。仓储一并重算 ``definition_hash``，
    否则封版校验会指向旧内容。

    ## 封版后 ``sealed_at`` 非空，定义冻结

    **活动指针不在这里推断**——哪个版本生效由 ``activate`` 单独管理，
    「封版」≠「上线」（`AS-31` 原文）。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)
    expected_revision = if_match_revision(request)

    if not body.seal:
        if body.definition is None:
            raise ValidationError(
                message="非封版请求必须带 definition",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        # 与 POST 同一道闸：``$`` 开头的键是表达式注入入口
        reject_expressions(body.definition, "definition")

    repo = HierarchySchemaRepository()
    async with session_scope(engine_of(request)) as db:
        if body.seal:
            await repo.seal(
                db,
                tenant_id=scope.tenant_id,
                library_id=lib,
                schema_id=schema_id,
                expected_revision=expected_revision,
            )
        else:
            await repo.update_draft(
                db,
                tenant_id=scope.tenant_id,
                library_id=lib,
                schema_id=schema_id,
                definition=body.definition or {},
                expected_revision=expected_revision,
            )
        row = await repo.get(
            db, tenant_id=scope.tenant_id, library_id=lib, schema_id=schema_id
        )
        await db.commit()
    if row is None:
        raise NotFoundError(message="schema 不存在")
    return _schema_view(row)


# ---------------------------------------------------------------------------
# AS-32 / AS-33 业务节点
# ---------------------------------------------------------------------------


@router.get("/business-nodes", response_model=Page[BusinessNodeView])
async def list_business_nodes(
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
    parent_node_id: str | None = Query(default=None, max_length=150),
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=50, ge=1, le=200),
) -> Page[BusinessNodeView]:
    """`AS-32` GET：树查询（**只返有权节点及必要祖先**）。

    ## ``parent_node_id`` 为空 = 列全库节点

    树控件要能回答「本库有哪些类型的节点」，只给「某个父的直接子节点」
    会让它必须从根逐层点开才发现有的类型。给了父节点就只列直接子节点，
    祖先链由 `AS-38` 一次取回（闭包表正是为此存在），不在列表里重复。

    ## 权限：先按库过滤，再谈节点

    ``tenant_id`` + ``library_id`` 都是仓储 SQL 的条件，不是「查回来再筛」。
    跨库传别人的 ``parent_node_id`` 只会返回空页。

    ## 分页

    按 ``created_at DESC`` 稳定排序（`31` §1 默认），游标
    **不透明，前端不得解析或构造，只能原样回传**。``sort_order`` 作为字段
    返回，本页内怎么排由前端决定。

    ``tree_revision`` 对整页是同一个值——它是库级版本（`AS-38` 那个），
    不是每行的行修订号。

    ## 读接口不建树：容器缺失就返回空页

    这里用只读 ``HierarchyRepository.get`` 而不是 ``get_or_create``。原来的
    ``get_or_create`` 会在「库还没建树」时 INSERT 一行 ``asset_business_hierarchy``，
    而该表对 ``asset_library`` 有外键——空库 + 会话里还带着已被删除的
    workspace/library 时，这条 INSERT 直接外键失败，把一次**查询**变成 500
    `IntegrityError`（正常库的容器由 `AS-04` 建库时同事务建好，不靠读接口补）。
    容器不存在 = 这一库还没有树 = 没有节点，如实返回空页。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)

    nodes = BusinessNodeRepository()
    hierarchy = HierarchyRepository()
    async with session_scope(engine_of(request)) as db:
        container = await hierarchy.get(
            db, tenant_id=scope.tenant_id, library_id=lib
        )
        if container is None:
            await db.commit()
            return Page[BusinessNodeView](items=[], next_cursor=None)
        rows, next_cursor = await nodes.list_by_parent(
            db,
            tenant_id=scope.tenant_id,
            library_id=lib,
            parent_node_id=parent_node_id,
            cursor=cursor,
            limit=limit,
        )
        await db.commit()

    tree_revision = int(container["tree_revision"])
    return Page[BusinessNodeView](
        items=[_node_view(row, tree_revision) for row in rows],
        next_cursor=next_cursor,
    )


@router.post("/business-nodes", response_model=BusinessNodeView, status_code=201)
async def create_business_node(
    body: BusinessNodeCreateRequest,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> BusinessNodeView:
    """`AS-32` POST：建节点（按 ``profile_kind`` 同事务建资料）。

    ## 为什么节点与资料必须同事务

    `AS-32` 原文「创建按 profile_kind 同事务建资料」。分两次写会出现
    「节点存在但资料空」的中间态：前端点进公司节点看到空白表单，
    以为数据丢了。同事务保证要么都有、要么都没有。

    ## ``expected_tree_revision`` 必带

    建节点改的是树，两个管理员同时给你加子节点会撞
    ``uk (tenant, library, parent_node_id, sibling_key)``。
    带前置树版本可直接给出「请刷新」而不是让唯一键报错。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)
    idempotency_key(request, body.command_id)
    if body.profile_kind is not None and body.profile_kind not in PROFILE_KINDS:
        raise ValidationError(
            message=f"profile_kind 只允许 {sorted(PROFILE_KINDS)}",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    workspace_id = workspace_of(scope)
    nodes = BusinessNodeRepository()
    hierarchy = HierarchyRepository()
    closure = ClosureRepository()
    async with session_scope(engine_of(request)) as db:
        container = await hierarchy.get_or_create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_id,
            library_id=lib,
        )
        if body.expected_tree_revision != int(container["tree_revision"]):
            raise RevisionMismatchError(
                message="树版本已变化，请刷新后重试",
                reason=ReasonCode.REVISION_CONFLICT,
            )

        node_id = await nodes.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_id,
            library_id=lib,
            node_type_code=body.node_type_code,
            display_name=body.display_name,
            parent_node_id=body.parent_node_id,
        )
        await closure.add_node(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_id,
            library_id=lib,
            node_id=node_id,
            parent_node_id=body.parent_node_id,
            max_depth=int(container["max_depth"]),
        )
        if body.profile_kind is not None:
            await _upsert_profile(
                db,
                kind=body.profile_kind,
                tenant_id=scope.tenant_id,
                workspace_id=workspace_id,
                library_id=lib,
                node_id=node_id,
                fields={},
            )
        tree_revision = await hierarchy.bump_tree_revision(
            db,
            tenant_id=scope.tenant_id,
            library_id=lib,
            expected_revision=int(container["revision"]),
        )
        await db.commit()

    return BusinessNodeView(
        node_id=node_id,
        library_id=lib,
        parent_node_id=body.parent_node_id,
        node_type_code=body.node_type_code,
        display_name=body.display_name,
        profile_kind=body.profile_kind,
        # 刚在本事务里建的节点，任何素材都还不可能挂在它上面（外键约束），
        # 所以 0 是事实不是占位。显式写出来，避免以后有人以为这里漏了查库。
        asset_count=0,
        attributes={},
        sort_order=0,
        revision=1,
        tree_revision=tree_revision,
    )


@router.get("/business-nodes/{node_id}", response_model=BusinessNodeView)
async def get_business_node(
    node_id: str,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> BusinessNodeView:
    """`AS-33` GET：节点详情。

    ``profile_kind`` 由仓储按「哪张档案表里有这行」现算，
    不用 ``node_type_code`` 猜：类型编码是 schema 自定义的，
    把 ``company_a`` 猜成 company 迟早猜错。

    已软删的节点返回 404：详情页能打开一个已被删除的节点，
    只会让人以为树数据没同步。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)

    nodes = BusinessNodeRepository()
    hierarchy = HierarchyRepository()
    async with session_scope(engine_of(request)) as db:
        node = await nodes.get(
            db, tenant_id=scope.tenant_id, library_id=lib, node_id=node_id
        )
        if node is None or node["deleted_at"] is not None:
            await db.commit()
            raise NotFoundError(message="业务节点不存在")
        # 契约要求详情与列表同口径，所以详情也要给 asset_count；
        # 聚合单独一条查询，不让 nodes.get（AS-16 受理、AS-02 品牌详情也用）为它付费
        node["asset_count"] = await nodes.asset_count(
            db, tenant_id=scope.tenant_id, library_id=lib, node_id=node_id
        )
        container = await hierarchy.get_or_create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_of(scope),
            library_id=lib,
        )
        await db.commit()

    return _node_view(node, int(container["tree_revision"]))


@router.patch("/business-nodes/{node_id}", response_model=BusinessNodeView)
async def patch_business_node(
    node_id: str,
    body: BusinessNodePatchRequest,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> BusinessNodeView:
    """`AS-33` PATCH：只接受合法非结构编辑（名称 / 排序）。

    ## 结构字段根本进不来

    ``parent_node_id`` / ``node_type_code`` / ``status`` 不在
    ``BusinessNodePatchRequest`` 里，且模型是 ``extra="forbid"``——
    传了就 422。它们属于结构变更，必须走 `AS-34` 的影响集预检再执行：
    裸改父级会重建闭包边却没人算过影响集。

    ## 排序不推树版本

    `03` §2：纯排序只更新节点自己的 ``revision``（编排层规则：不让未影响
    路径的任务盲目重跑）。改名会改 ``sibling_key``（同父重名唯一键的一部分），
    仓储一并处理，冲突给 409。

    结构性审计日志（``hierarchy_change`` 的 ``rename_node`` 记录）尚未接线：
    该表的 ``before/after_schema_id`` 是 NOT NULL，需要库已激活 schema。
    这里先保证 CAS 与唯一键正确，审计接线在 `AS-35` 批次一并补。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)
    expected_revision = if_match_revision(request)
    if body.display_name is None and body.sort_order is None:
        raise ValidationError(
            message="没有要更新的字段", reason=ReasonCode.VALIDATION_FAILED
        )

    nodes = BusinessNodeRepository()
    hierarchy = HierarchyRepository()
    async with session_scope(engine_of(request)) as db:
        node = await nodes.get(
            db, tenant_id=scope.tenant_id, library_id=lib, node_id=node_id
        )
        if node is None or node["deleted_at"] is not None:
            await db.commit()
            raise NotFoundError(message="业务节点不存在")

        await nodes.update_meta(
            db,
            tenant_id=scope.tenant_id,
            library_id=lib,
            node_id=node_id,
            display_name=body.display_name,
            sort_order=body.sort_order,
            expected_revision=expected_revision,
        )
        updated = await nodes.get(
            db, tenant_id=scope.tenant_id, library_id=lib, node_id=node_id
        )
        if updated is not None:
            # 与 `AS-32` 列表同口径：改名/改排序后返回的数量不能和列表里看到的差
            updated["asset_count"] = await nodes.asset_count(
                db, tenant_id=scope.tenant_id, library_id=lib, node_id=node_id
            )
        container = await hierarchy.get_or_create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_of(scope),
            library_id=lib,
        )
        await db.commit()

    if updated is None:
        raise NotFoundError(message="业务节点不存在")
    return _node_view(updated, int(container["tree_revision"]))


# ---------------------------------------------------------------------------
# AS-34 结构变更干跑
# ---------------------------------------------------------------------------


@router.post(
    "/hierarchy-change-previews", response_model=HierarchyPreviewView, status_code=200
)
async def create_hierarchy_change_preview(
    body: HierarchyPreviewRequest,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> HierarchyPreviewView:
    """`AS-34` POST：dry-run（200，**不授权、不执行**）。

    ## 四件事分别怎么来

    | 契约要求 | 来源 |
    | --- | --- |
    | 影响集 | 闭包表一次查出「目标 + 全部后代」，再按 operation 归并 |
    | 权限 | ``scope.require(ASSET_MANAGE)`` + 目标节点是否真在本库 |
    | 活跃引用 | 三张引用表的 ``business_node_id`` 现查（退役时阻断） |
    | 配置兼容 | 活跃 schema 的 ``allowed_edges`` / ``required_ancestor_roles`` |

    ## 为什么这里一行写操作都没有

    契约原文「不授权或执行」。所以容器用只读的 ``HierarchyRepository.get``
    而不是 ``get_or_create``（后者在库没建树时会 INSERT），整个过程不 commit
    ——session 关闭即回滚，dry-run 才是真的 dry。

    没激活 schema 时**照样签发令牌**（证据链完整），但 ``executable=false``
    + ``POLICY_MISSING``：`AS-35` 会因为 ``before_schema_id`` NOT NULL 明确拒绝，
    不如在这里就说清「缺配置」。
    """
    scope = current_scope(request)
    # 权限：只用 ASSET_MANAGE，**未按 `31` §163 加 account_manage**（记 UE-perm-01）。
    # 理由：移动/退役节点是 asset 域操作，要求「管账」能力是过度的——
    # `03` §17 的矩阵里 asset_manage 与 account_manage 是正交的两项，
    # 只做内容运营、不管账的 planner 本来就该能整理节点树。
    # 若后续要收紧，应改 `31` 那一列的文档，而不是在这里加能力。
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)
    # 预览令牌也要幂等：重复点击不该签发出多个 10 分钟 token
    idempotency_key(request, body.command_id)
    reject_expressions(body.payload, "payload")

    target_id = body.resolved_target_id
    if not target_id:
        raise ValidationError(
            message="缺少 target_id", reason=ReasonCode.VALIDATION_FAILED
        )

    hierarchy = HierarchyRepository()
    structure = HierarchyStructureRepository()
    async with session_scope(engine_of(request)) as db:
        container = await hierarchy.get(
            db, tenant_id=scope.tenant_id, library_id=lib
        )
        impact, facts = await _preview_impact(
            db,
            structure=structure,
            tenant_id=scope.tenant_id,
            library_id=lib,
            container=container,
            operation=body.operation,
            target_id=target_id,
            payload=dict(body.payload),
            schema_id=body.schema_id,
        )

    active_schema_id = None if container is None else container["active_schema_id"]
    claims: dict[str, Any] = {
        "tenant_id": scope.tenant_id,
        "library_id": lib,
        "actor_id": scope.account_id,
        "operation": body.operation,
        "target_id": target_id,
        # payload 全文进令牌：`31` 的 AS-35 入参不带 payload，执行时的 payload
        # 只能来自这里；hash 覆盖全字段，改一个字节签名就对不上
        "payload": dict(body.payload),
        "payload_hash": payload_hash(dict(body.payload)),
        "expected_tree_revision": body.expected_tree_revision,
        "schema_id": body.schema_id
        or (str(active_schema_id) if active_schema_id else None),
    }
    token, expires_at = sign_preview_token(claims, key=_preview_key(request))

    node = facts.get("node")
    return HierarchyPreviewView(
        preview_token=token,
        expires_at=expires_at,
        expected_tree_revision=body.expected_tree_revision,
        hash=claims["payload_hash"],
        operation=body.operation,
        target_id=target_id,
        executable=impact.executable,
        impact_summary={
            "affected_count": len(impact.affected_node_ids),
            "active_ref_count": len(impact.active_refs),
            "blocking_ref_count": len(impact.blocking_refs),
            "scanned_nodes": impact.scanned_nodes,
            "tree_revision": None if container is None else int(container["tree_revision"]),
            "schema_id": str(active_schema_id) if active_schema_id else None,
        },
        affected_node_ids=impact.affected_node_ids,
        permissions={
            "required": [str(Capability.ASSET_MANAGE)],
            "granted": True,  # scope.require 已在入口拦过
            "target_in_scope": node is not None,
            "target_status": None if node is None else str(node["status"]),
            # 影响集是按旧树版本算的；客户端拿新版本执行必然被 AS-35 拒
            "tree_revision_matches": container is not None
            and body.expected_tree_revision == int(container["tree_revision"]),
        },
        active_refs=impact.active_refs,
        blocking_refs=impact.blocking_refs,
        blocking_reasons=impact.blocking_reasons,
        config_compat={
            "ok": not impact.config_problems,
            "checks": impact.config_checks,
            "problems": impact.config_problems,
        },
    )


# ---------------------------------------------------------------------------
# AS-35 / AS-36 结构变更执行与查询
# ---------------------------------------------------------------------------


@router.post("/hierarchy-changes", response_model=HierarchyChangeView, status_code=200)
async def create_hierarchy_change(
    body: HierarchyChangeRequest,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> HierarchyChangeView:
    """`AS-35` POST：原子执行结构变更（200；幂等命中仍是 200）。

    ## 顺序：幂等 → 验令牌 → 库级前置 → **重算影响集** → 执行

    1. **幂等靠 ``command_id`` 唯一键**：``find_by_command`` 先查，同一命令
       重复提交返回原 ``change_id``。CAS（``revision = :rev``）只防并发，
       防不了「超时重试」——重试时树版本已经是新的，没有 command 幂等
       就会移动两次。放在最前面还有一层含义：重试时令牌可能已过期，
       已经成功的命令不该因为令牌过期而报错。
    2. **验令牌**：签名 + 过期 + 六项声明逐项比对（见
       ``application/hierarchy_preview.py``）。operation/target/payload
       即使客户端没重报也由令牌给出，客户端重报了就必须一致。
    3. **库级前置**：容器与活跃 schema 必须存在。``before_schema_id``/
       ``after_schema_id`` 是 NOT NULL，未激活 schema 时**明确拒绝**，
       不往 NOT NULL 列塞空串。
    4. **重算影响集**：不能只信令牌——预览到执行之间可能新增了引用、树被执行
       别人改过。重算用的就是 `AS-34` 的同一段逻辑，结论不一致就拒。
    5. **执行**：树/状态 + 闭包 + ``hierarchy_change`` + Outbox 同一事务提交。
    """
    scope = current_scope(request)
    # 权限：同 `AS-34`，只用 ASSET_MANAGE，未加 account_manage（UE-perm-01）。
    # 执行端与预览端必须用**同一套**能力判定，否则「能预览不能执行」会被
    # 当成 bug 反复排查。
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)
    command_id = idempotency_key(request, body.command_id)

    workspace_id = workspace_of(scope)
    hierarchy = HierarchyRepository()
    closure = ClosureRepository()
    structure = HierarchyStructureRepository()
    schemas = HierarchySchemaRepository()
    changes = HierarchyChangeRepository()
    outbox = OutboxRepository("asset")

    async with session_scope(engine_of(request)) as db:
        # 1) 幂等回放：重试不该因为令牌过期而失败，也不该执行第二次
        existing = await changes.find_by_command(
            db, tenant_id=scope.tenant_id, library_id=lib, command_id=command_id
        )
        if existing is not None:
            await db.commit()
            return _change_view(existing, idempotent=True)

        # 2) 令牌验签 + 逐项比对
        claims = open_preview_token(body.preview_token, key=_preview_key(request))
        declared_payload = dict(body.payload or {})
        verify_claims(
            claims,
            {
                "tenant_id": scope.tenant_id,
                "library_id": lib,
                "actor_id": scope.account_id,
                "operation": body.operation,
                "target_id": body.resolved_target_id,
                # 客户端重传 payload 时才比；不传就以令牌里的 payload 为准
                "payload_hash": payload_hash(declared_payload)
                if declared_payload
                else None,
                "expected_tree_revision": body.expected_tree_revision,
            },
        )
        operation = str(claims["operation"])
        target_id = str(claims["target_id"])
        payload = dict(claims.get("payload") or {})
        if declared_payload and payload_hash(declared_payload) != claims["payload_hash"]:
            # verify_claims 比的是「重传 payload 的 hash vs 令牌」，
            # 这一行比的是「令牌内 payload vs 令牌内 hash」，防令牌自身被改
            raise ForbiddenError(
                message="preview_token 内的 payload 与其 hash 不一致",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )
        if operation not in IMPLEMENTED_OPERATIONS:
            raise ValidationError(
                message=f"operation {operation} 不在已实现白名单",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        # 3) 库级前置
        container = await hierarchy.get(
            db, tenant_id=scope.tenant_id, library_id=lib
        )
        if container is None or container["active_schema_id"] is None:
            raise ValidationError(
                message="本库尚未激活层级 schema，无法登记结构变更",
                reason=ReasonCode.POLICY_MISSING,
            )
        if body.expected_tree_revision != int(container["tree_revision"]):
            raise RevisionMismatchError(
                message="树版本已变化，请刷新后重试",
                reason=ReasonCode.REVISION_CONFLICT,
            )
        before_schema_id = str(container["active_schema_id"])
        token_schema_id = claims.get("schema_id")
        if (
            operation != "activate_schema"
            and token_schema_id
            and str(token_schema_id) != before_schema_id
        ):
            # 配置换过之后，预览时算的「配置兼容」已经不作数
            raise RevisionMismatchError(
                message="预览依据的 schema 已变化，请重新预览",
                reason=ReasonCode.REVISION_CONFLICT,
            )

        # 4) 重新校验影响集（与 AS-34 同一段计算）
        impact, _facts = await _preview_impact(
            db,
            structure=structure,
            tenant_id=scope.tenant_id,
            library_id=lib,
            container=container,
            operation=operation,
            target_id=target_id,
            payload=payload,
            schema_id=str(token_schema_id) if token_schema_id else None,
        )
        if not impact.executable:
            # 有引用阻断 → HIER_ACTIVE_REFERENCE（与 AS-07 删除分类同码），
            # 其余（边不合法/根节点退役/状态不对）→ HIER_INVALID_EDGE
            raise ConflictError(
                message="；".join(r["message"] for r in impact.blocking_reasons)
                or "结构变更未通过重新校验",
                reason=ReasonCode.HIER_ACTIVE_REFERENCE
                if impact.blocking_refs
                else ReasonCode.HIER_INVALID_EDGE,
            )

        # 5) 执行（同一事务）
        before_revision = int(container["tree_revision"])
        row_revision = int(container["revision"])
        after_schema_id = before_schema_id
        if operation == "move_node":
            new_parent_id = payload.get("parent_node_id")
            affected_count = await closure.move_subtree(
                db,
                tenant_id=scope.tenant_id,
                workspace_id=workspace_id,
                library_id=lib,
                node_id=target_id,
                new_parent_id=str(new_parent_id) if new_parent_id is not None else None,
                max_depth=int(container["max_depth"]),
            )
            after_revision, after_authz = await structure.bump_revisions(
                db,
                tenant_id=scope.tenant_id,
                library_id=lib,
                expected_revision=row_revision,
            )
        elif operation in ("retire_node", "restore_node"):
            target_status = "retired" if operation == "retire_node" else "active"
            affected_count = await structure.set_subtree_status(
                db,
                tenant_id=scope.tenant_id,
                library_id=lib,
                node_ids=impact.affected_node_ids,
                status=target_status,
            )
            after_revision, after_authz = await structure.bump_revisions(
                db,
                tenant_id=scope.tenant_id,
                library_id=lib,
                expected_revision=row_revision,
            )
        else:  # activate_schema：换配置指针，不动节点
            new_schema_id = str(token_schema_id or "")
            await schemas.activate(
                db,
                tenant_id=scope.tenant_id,
                library_id=lib,
                schema_id=new_schema_id,
                expected_revision=row_revision,
            )
            # activate 已经把行 revision +1，紧接着的 CAS 要用新值；
            # 配置换版是「上下文变更」，只推 authz_revision（树形没变）
            after_revision, after_authz = await structure.bump_revisions(
                db,
                tenant_id=scope.tenant_id,
                library_id=lib,
                expected_revision=row_revision + 1,
                bump_tree=False,
            )
            after_schema_id = new_schema_id
            affected_count = 0

        # 6) 审计 + Outbox（与业务写同一事务，投递由 control 轮询）
        change_id = await changes.record(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_id,
            library_id=lib,
            command_id=command_id,
            operation=operation,
            target_node_id=target_id,
            before_tree_revision=before_revision,
            after_tree_revision=after_revision,
            before_schema_id=before_schema_id,
            after_schema_id=after_schema_id,
            # JS-16：最小前后 + 影响集/hash + 权限版本，回放时能复核
            change_body={
                "payload": payload,
                "payload_hash": str(claims["payload_hash"]),
                "affected_node_ids": impact.affected_node_ids,
                "affected_count": affected_count,
                "active_ref_count": len(impact.active_refs),
                "before_authz_revision": int(container["authz_revision"]),
                "after_authz_revision": after_authz,
            },
            actor_account_id=scope.account_id,
            trace_id=request.headers.get("x-trace-id", ""),
            inverse_of_change_id=None,
        )
        await outbox.append(
            db,
            aggregate_type="business_hierarchy",
            aggregate_id=str(container["hierarchy_id"]),
            # 用 authz_revision 而不是 tree_revision：激活配置不改树，
            # 两个操作若落在同一个 tree_revision 上会被唯一键判成重复事件
            aggregate_revision=after_authz,
            event_type=f"asset.hierarchy.{operation}",
            payload={
                "change_id": change_id,
                "operation": operation,
                "target_node_id": target_id,
                "affected_count": affected_count,
                "tree_revision": after_revision,
                "schema_id": after_schema_id,
            },
            destination="asset.hierarchy",
            tenant_id=scope.tenant_id,
            workspace_id=workspace_id,
            library_id=lib,
            business_node_id=target_id,
        )
        recorded = await changes.find_by_command(
            db, tenant_id=scope.tenant_id, library_id=lib, command_id=command_id
        )
        await db.commit()

    if recorded is None:
        raise InternalError(message="变更记录写入后无法读回")
    return HierarchyChangeView(
        change_id=change_id,
        operation=operation,
        target_node_id=target_id,
        before_tree_revision=before_revision,
        after_tree_revision=after_revision,
        after_schema_id=after_schema_id,
        applied_at=recorded["applied_at"],
        idempotent=False,
    )


@router.get("/hierarchy-changes/{change_id}", response_model=HierarchyChangeView)
async def get_hierarchy_change(
    change_id: str,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> HierarchyChangeView:
    """`AS-36` GET：查变更（最小不可变审计）。

    ## 按 ``change_id`` 查，不是 ``command_id``

    ``find_by_command`` 回答的是「这个命令执行过没有」（幂等回放），
    键是**客户端提交的** ``command_id``；这里回答的是「那次变更改了什么」，
    键是**服务端生成的** ``change_id``。混用等于让客户端用自己编的命令 id
    读到别人的审计记录。

    ``idempotent`` 恒为 ``False``：这个字段表达「本次请求是否命中幂等回放」，
    是一次按 id 的查询，没有回放这回事。

    变更日志不提供裸回滚（`03` §2）：回退是新的 preview + apply，
    不是把这条记录反过来写一遍。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)

    changes = HierarchyChangeRepository()
    async with session_scope(engine_of(request)) as db:
        row = await changes.get_by_change_id(
            db, tenant_id=scope.tenant_id, library_id=lib, change_id=change_id
        )
        await db.commit()

    if row is None:
        raise NotFoundError(message="结构变更不存在")
    return _change_view(row, idempotent=False)


# ---------------------------------------------------------------------------
# AS-37 业务资料
# ---------------------------------------------------------------------------


@router.get(
    "/business-nodes/{node_id}/profile", response_model=ProfileView
)
async def get_business_profile(
    node_id: str,
    request: Request,
    profile_kind: str = Query(pattern="^(company|brand|product)$"),
) -> ProfileView:
    """`AS-37` GET：取对应资料。

    ``profile_kind`` 走白名单（正则约束）而不是自由字符串——
    自由字符串意味着「客户端说查哪张表就查哪张表」。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    row = await _load_profile(request, scope.tenant_id, node_id, profile_kind)
    if row is None:
        raise NotFoundError(message="业务资料不存在")
    return _profile_view(node_id, profile_kind, row)


@router.patch("/business-nodes/{node_id}/profile", response_model=ProfileView)
async def patch_business_profile(
    node_id: str,
    body: ProfilePatchRequest,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> ProfileView:
    """`AS-37` PATCH：upsert 对应资料（``If-Match`` 必带）。

    ``If-Match`` 是**乐观锁**，不是「有就行」的仪式：客户端必须带上它读到
    的 ``revision``，失配返回 409，否则两个编辑者会互相覆盖（`31` §15）。

    品牌资料与 `AS-02` 是同一张表同一个实现——`03` §2 原文
    「品牌资料与 AS-02 同一实现」。这里只换入口（按节点寻址），不复制逻辑。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)
    expected_revision = if_match_revision(request)

    async with session_scope(engine_of(request)) as db:
        await _assert_profile_revision(
            db,
            kind=body.profile_kind,
            tenant_id=scope.tenant_id,
            node_id=node_id,
            expected_revision=expected_revision,
        )
        await _upsert_profile(
            db,
            kind=body.profile_kind,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_of(scope),
            library_id=lib,
            node_id=node_id,
            fields=body.fields,
        )
        await db.commit()
    row = await _load_profile(request, scope.tenant_id, node_id, body.profile_kind)
    if row is None:
        raise NotFoundError(message="业务资料不存在")
    return _profile_view(node_id, body.profile_kind, row)


# ---------------------------------------------------------------------------
# AS-38 业务上下文
# ---------------------------------------------------------------------------


@router.get("/business-context", response_model=BusinessContextView)
async def get_business_context(
    request: Request,
    node_id: str = Query(min_length=1, max_length=150),
    library_id: str | None = Query(default=None, max_length=150),
    query_mode: str = Query(default="path", pattern="^(path|subtree)$"),
) -> BusinessContextView:
    """`AS-38` GET：当前路径 + 语义/授权/配置三个版本。

    ``path_node_ids`` 走闭包表 ``ancestors``（**含自身**，按距离升序）：
    闭包表就是为了这种「一次查出整条祖先链」的查询而存在的，
    逐层查父节点会变成 N 次往返。

    **结果不能当授权凭据**：`03` 原文「写命令仍服务端重核」。
    这里是读快照，写路径每次都要重新校验。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)

    hierarchy = HierarchyRepository()
    closure = ClosureRepository()
    schemas = HierarchySchemaRepository()
    async with session_scope(engine_of(request)) as db:
        container = await hierarchy.get_or_create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_of(scope),
            library_id=lib,
        )
        ancestors = await closure.ancestors(
            db,
            tenant_id=scope.tenant_id,
            library_id=lib,
            node_id=node_id,
            include_self=True,
        )
        schema_hash: str | None = None
        active_schema_id = container["active_schema_id"]
        if active_schema_id is not None:
            schema = await schemas.get(
                db,
                tenant_id=scope.tenant_id,
                library_id=lib,
                schema_id=str(active_schema_id),
            )
            schema_hash = None if schema is None else schema.get("definition_hash")
        await db.commit()

    return BusinessContextView(
        library_id=lib,
        node_id=node_id,
        path_node_ids=[str(a["ancestor_node_id"]) for a in ancestors],
        tree_revision=int(container["tree_revision"]),
        authz_revision=int(container["authz_revision"]),
        active_schema_id=str(active_schema_id) if active_schema_id else None,
        schema_definition_hash=schema_hash,
        query_mode=query_mode,
    )


# ---------------------------------------------------------------------------
# 内部：影响集与预览令牌
# ---------------------------------------------------------------------------


def _preview_key(request: Request) -> bytes:
    """预览令牌的 HMAC 密钥。

    项目没有「令牌签名密钥」这个配置项，也不允许本轮去 `common/` 加一个。
    所以用**只读挂载的 DB 口令 + release_id** 派生（见
    ``application/hierarchy_preview.py`` 的密钥说明）：两者都不进 Git，
    换部署就换密钥，旧令牌自然失效。
    """
    state = getattr(request.app.state, "sr", None)
    settings = getattr(state, "settings", None)
    if settings is None:
        raise DependencyUnavailableError(
            message="运行时配置未就绪，无法签发预览令牌",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )
    return derive_preview_key(
        settings.db_password.get_secret_value(), str(settings.release_id)
    )


async def _preview_impact(
    db,  # type: ignore[no-untyped-def]
    *,
    structure: HierarchyStructureRepository,
    tenant_id: str,
    library_id: str,
    container: dict[str, Any] | None,
    operation: str,
    target_id: str,
    payload: dict[str, Any],
    schema_id: str | None,
) -> tuple[Impact, dict[str, Any]]:
    """把「查回来的事实」喂给 ``compute_impact``。

    **`AS-34` 与 `AS-35` 共用这一段**：预览时算一次、执行前再算一次，
    同一个函数出的结论才可比——两边各写一份「差不多」的逻辑，迟早一个算了
    引用一个没算，预览说能执行、执行说不行。

    **只读**：全是 SELECT。写操作由 `AS-35` 在自己那一段里显式做。
    """
    facts: dict[str, Any] = {"node": None, "schema": None}
    node = await structure.node_row(
        db, tenant_id=tenant_id, library_id=library_id, node_id=target_id
    )
    facts["node"] = node

    schemas = HierarchySchemaRepository()
    definition: dict[str, Any] | None = None
    schema_status: str | None = None

    if operation == "activate_schema":
        if not schema_id:
            impact = Impact()
            impact.block("HIER_INVALID_EDGE", "activate_schema 必须给 schema_id")
            return impact.finish(), facts
        schema = await schemas.get(
            db, tenant_id=tenant_id, library_id=library_id, schema_id=schema_id
        )
        facts["schema"] = schema
        if schema is None:
            impact = Impact()
            impact.block("HIER_TARGET_NOT_FOUND", "要激活的 schema 不存在")
            return impact.finish(), facts
        definition = schema.get("definition")
        schema_status = str(schema["status"])
    else:
        active_schema_id = None if container is None else container["active_schema_id"]
        if active_schema_id is not None:
            schema = await schemas.get(
                db,
                tenant_id=tenant_id,
                library_id=library_id,
                schema_id=str(active_schema_id),
            )
            facts["schema"] = schema
            definition = None if schema is None else schema.get("definition")

    # 目标子树（激活配置不改节点，跳过）
    subtree: list[str] = []
    refs: list[dict[str, Any]] = []
    if operation != "activate_schema":
        subtree = await structure.subtree_ids(
            db, tenant_id=tenant_id, library_id=library_id, node_id=target_id
        )
        refs = await structure.active_references(
            db, tenant_id=tenant_id, library_id=library_id, node_ids=subtree
        )

    # 新父（move 取 payload；restore 取节点当前父；迁移到根时为空）
    new_parent_id: str | None = None
    if operation == "move_node":
        raw_parent = payload.get("parent_node_id")
        new_parent_id = None if raw_parent is None else str(raw_parent)
    elif operation == "restore_node" and node is not None:
        raw_parent = node["parent_node_id"]
        new_parent_id = None if raw_parent is None else str(raw_parent)

    new_parent = None
    ancestor_types: list[str] = []
    if new_parent_id is not None:
        new_parent = await structure.node_row(
            db, tenant_id=tenant_id, library_id=library_id, node_id=new_parent_id
        )
        ancestor_types = await structure.ancestor_types(
            db, tenant_id=tenant_id, library_id=library_id, node_id=new_parent_id
        )

    library_types: list[str] = []
    library_edges: list[tuple[str, str]] = []
    root_node_id: str | None = None
    if operation == "activate_schema":
        library_types = await structure.library_types(
            db, tenant_id=tenant_id, library_id=library_id
        )
        library_edges = await structure.library_edges(
            db, tenant_id=tenant_id, library_id=library_id
        )
    elif operation == "move_node" and new_parent_id is None:
        root_node_id = await structure.root_node_id(
            db, tenant_id=tenant_id, library_id=library_id
        )

    impact = compute_impact(
        operation=operation,
        target_id=target_id,
        subtree_ids=subtree,
        active_refs=refs,
        definition=definition,
        target_type=None if node is None else str(node["node_type_code"]),
        target_status=None if node is None else str(node["status"]),
        is_root=node is not None and node["parent_node_id"] is None,
        new_parent_id=new_parent_id,
        new_parent_type=None if new_parent is None else str(new_parent["node_type_code"]),
        new_ancestor_types=ancestor_types,
        library_types=library_types,
        library_edges=library_edges,
        schema_status=schema_status,
        root_node_id=root_node_id,
    )

    # 两个库级前置条件不属于「影响集」，但同样让 executable=false：
    # 没有活跃 schema 时 hierarchy_change 的 before/after_schema_id 无处可填
    if operation != "activate_schema" and (
        container is None or container["active_schema_id"] is None
    ):
        impact.block(
            "POLICY_MISSING",
            "本库尚未激活层级 schema，结构变更无法登记（before/after_schema_id 非空）",
        )
    if operation == "activate_schema" and node is not None and node["parent_node_id"] is not None:
        # DDL 原文：schema 激活的 target 是库根
        impact.block("HIER_INVALID_EDGE", "schema 激活的目标必须是库根节点")
    return impact.finish(), facts


def _change_view(row: dict[str, Any], *, idempotent: bool) -> HierarchyChangeView:
    """变更行 → 视图。幂等回放与首次提交用同一个壳，避免两处字段名漂移。"""
    return HierarchyChangeView(
        change_id=str(row["change_id"]),
        operation=str(row["operation"]),
        target_node_id=str(row["target_node_id"]),
        before_tree_revision=int(row["before_tree_revision"]),
        after_tree_revision=int(row["after_tree_revision"]),
        after_schema_id=(
            None if row.get("after_schema_id") is None else str(row["after_schema_id"])
        ),
        applied_at=row["applied_at"],
        idempotent=idempotent,
    )


# ---------------------------------------------------------------------------
# 内部：资料读写
# ---------------------------------------------------------------------------


async def _load_profile(
    request: Request, tenant_id: str, node_id: str, kind: str
) -> dict[str, Any] | None:
    async with session_scope(engine_of(request)) as db:
        if kind == "brand":
            row = await BrandProfileRepository().get(
                db, tenant_id=tenant_id, brand_id=node_id
            )
        elif kind == "company":
            row = await CompanyProfileRepository().get(
                db, tenant_id=tenant_id, node_id=node_id
            )
        else:
            row = await ProductProfileRepository().get(
                db, tenant_id=tenant_id, node_id=node_id
            )
        await db.commit()
    return row


#: 三种资料各自的表与定位列。品牌档案的主键是 ``brand_id``（DDL 原文
#: 「``brand_id`` 就是节点 id」），另两种是 ``node_id``。
_PROFILE_LOCATE: dict[str, tuple[str, str]] = {
    "brand": ("asset_brand_profile", "brand_id"),
    "company": ("asset_company_profile", "node_id"),
    "product": ("asset_product_profile", "node_id"),
}


async def _assert_profile_revision(
    db, *, kind: str, tenant_id: str, node_id: str, expected_revision: int
) -> None:  # type: ignore[no-untyped-def]
    """`AS-37` PATCH 的前置修订比对（``If-Match``）。

    ## 为什么锁行，而不是「查一下比对一下」

    读 ``revision`` 与随后的 ``upsert`` 之间有窗口：两个客户端带**同一个**
    ``If-Match`` 都能通过比对，然后依次覆盖对方。``SELECT ... FOR UPDATE``
    把行锁在写事务里，后到的请求等到锁释放时读到的已是新版本，比对必然失败。

    ## 首次写入用 ``If-Match: 0``

    行不存在时没有前置版本可传。``0`` 表示「我确认这是新建」，放行；传非 0
    说明客户端以为在改一个不存在的版本（例如已被别人删掉），属冲突而非新建
    ——返回 409 让它重新拉取，比静默把它当成新建更安全。
    """
    table, key = _PROFILE_LOCATE[kind]
    row = await lock_row(db, table=table, scope={"tenant_id": tenant_id, key: node_id})
    current = 0 if row is None else int(row["revision"])
    if current != expected_revision:
        raise RevisionMismatchError(
            message="业务资料已变化，请刷新后重试",
            reason=ReasonCode.REVISION_CONFLICT,
        )


async def _upsert_profile(db, *, kind: str, tenant_id: str, workspace_id: str,
                          library_id: str, node_id: str, fields: dict[str, Any]) -> None:  # type: ignore[no-untyped-def]
    """按类型写资料。``fields`` 只挑该类型认识的键，多余的直接忽略。

    ## ``AS-37`` PATCH 是**部分更新**

    ``dict.get`` 分不清「没传这个键」与「传了 null」，用它取值会让没出现的
    字段变成 ``None`` 再被全列覆盖写进库——前端只改三个字段就把同一行其它列
    清空（真实数据丢失）。所以这里按**键是否出现**收集 ``updates``，仓库只把
    出现的列放进 ``SET``；键出现且值为 ``None`` 仍表示「显式置空」。
    """
    if kind == "brand":
        await BrandProfileRepository().upsert(
            db,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            library_id=library_id,
            brand_id=node_id,
            slogan=fields.get("slogan"),
            tone_tags=fields.get("tone_tags"),
            target_audience=fields.get("target_audience"),
            banned_words=fields.get("banned_words"),
            brand_colors=fields.get("brand_colors"),
            font_spec=fields.get("font_spec"),
            logo_rules=fields.get("logo_rules"),
            auth_channels=fields.get("auth_channels"),
            industry=fields.get("industry"),
            updates={
                key: fields[key]
                for key in (
                    "slogan",
                    "tone_tags",
                    "target_audience",
                    "banned_words",
                    "brand_colors",
                    "font_spec",
                    "logo_rules",
                    "auth_channels",
                    "industry",
                )
                if key in fields
            },
        )
    elif kind == "company":
        await CompanyProfileRepository().upsert(
            db,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            library_id=library_id,
            node_id=node_id,
            legal_name=fields.get("legal_name"),
            description=fields.get("description"),
            industry=fields.get("industry"),
            website=fields.get("website"),
            updates={
                key: fields[key]
                for key in ("legal_name", "description", "industry", "website")
                if key in fields
            },
        )
    else:
        # 成对语义在部分更新下要按**键的出现**判：只给一侧 → 400（既有契约）。
        # 两侧都没出现 = 本次不改价格，不能顺手把价格清空。
        if ("price_amount" in fields) != ("currency" in fields):
            raise ValidationError(
                message="price_amount 与 currency 必须成对提供",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        raw_price = fields.get("price_amount")
        if raw_price is None:
            price_amount = None
        else:
            # ``fields`` 来自 JSON，金额只可能是 str/int/float。float 直转 Decimal
            # 会带上二进制误差（0.1 → 0.1000000000000000055…），统一经 str 中转。
            try:
                price_amount = (
                    raw_price
                    if isinstance(raw_price, Decimal)
                    else Decimal(str(raw_price).strip())
                )
            except (InvalidOperation, ValueError) as exc:
                raise ValidationError(
                    message="产品价格格式不正确",
                    reason=ReasonCode.VALIDATION_FAILED,
                ) from exc
            # ``Decimal`` 能解析 'nan'/'inf'，但 DECIMAL 列存不进去——放到 SQL 层
            # 才炸就变成 500，所以在这里按格式错误挡掉。
            if not price_amount.is_finite():
                raise ValidationError(
                    message="产品价格格式不正确",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            # ``DECIMAL(18,6)``：整数部分最多 12 位。1e12 仍是**有限** Decimal，
            # 能过上一条守卫，却在 MySQL 写入时溢出成 500——提前挡住，给客户端
            # 一个可自修的 400。
            if abs(price_amount) >= Decimal("1000000000000"):
                raise ValidationError(
                    message="产品价格超出允许范围（整数部分最多 12 位）",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
        product_updates: dict[str, Any] = {
            key: fields[key]
            for key in (
                "product_code",
                "description",
                "selling_points",
                "product_views",
                "scenes",
                "claims_evidence",
            )
            if key in fields
        }
        if "price_amount" in fields:
            product_updates["price_amount"] = price_amount
            product_updates["currency"] = fields["currency"]
        await ProductProfileRepository().upsert(
            db,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            library_id=library_id,
            node_id=node_id,
            product_code=fields.get("product_code"),
            description=fields.get("description"),
            selling_points=fields.get("selling_points"),
            product_views=fields.get("product_views"),
            price_amount=price_amount,
            currency=fields.get("currency"),
            scenes=fields.get("scenes"),
            claims_evidence=fields.get("claims_evidence"),
            updates=product_updates,
        )


def _node_view(row: dict[str, Any], tree_revision: int) -> BusinessNodeView:
    """节点行 → 白名单视图。``tree_revision`` 是**库级**版本，由调用方传入。

    不把 ``status``/``deleted_at``/``sibling_key`` 放进来：停用与软删是结构
    变更的一部分（`AS-33` 不接受裸 PATCH），``sibling_key`` 是归一化唯一键，
    给前端只会让人以为它可写。
    """
    return BusinessNodeView(
        node_id=str(row["node_id"]),
        library_id=str(row["library_id"]),
        parent_node_id=row.get("parent_node_id"),
        node_type_code=str(row["node_type_code"]),
        display_name=row.get("display_name"),
        profile_kind=row.get("profile_kind"),
        asset_count=int(row.get("asset_count") or 0),
        attributes=json_dict(
            row.get("attributes"), column="asset_business_node.attributes"
        ),
        sort_order=int(row.get("sort_order") or 0),
        revision=int(row["revision"]),
        tree_revision=tree_revision,
    )


def _schema_view(row: dict[str, Any]) -> HierarchySchemaView:
    return HierarchySchemaView(
        schema_id=str(row["schema_id"]),
        version_no=int(row["version_no"]),
        status=str(row["status"]),
        definition=json_dict(
            row.get("definition"), column="asset_hierarchy_schema.definition"
        ),
        definition_hash=row.get("definition_hash"),
        sealed_at=row.get("sealed_at"),
        revision=int(row["revision"]),
    )


def _profile_view(node_id: str, kind: str, row: dict[str, Any]) -> ProfileView:
    """资料行 → 白名单视图。

    去掉 ``tenant_id``/``workspace_id``/``library_id``/``deleted_at``
    这类内部列，其余业务字段整体返回——三种资料的字段集不同，
    逐个列字段会在加字段时悄悄丢数据。
    """
    hidden = {
        "tenant_id",
        "workspace_id",
        "library_id",
        "node_id",
        "brand_id",
        "created_at",
        "updated_at",
        "deleted_at",
        "revision",
    }
    return ProfileView(
        node_id=node_id,
        profile_kind=kind,
        fields={k: v for k, v in row.items() if k not in hidden},
        revision=int(row["revision"]),
    )
