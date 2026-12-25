"""模型准入与自定义字段路由（`AS-21` / `AS-22` / `AS-23`）。

| ID | 方法/路径 | 实现 |
| --- | --- | --- |
| AS-21 | ``GET /api/v1/asset/model-options`` | ✅（``ModelOptions{stage,items,default_model_version_id,revision}``，目录 ∩ 准入策略） |
| AS-22 | ``GET /api/v1/asset/model-access-policies`` | ✅（``Page<ModelAccessPolicyView>``，游标分页） |
| AS-22 | ``PUT /api/v1/asset/model-access-policies`` | ✅ |
| AS-23 | ``GET /api/v1/asset/custom-fields`` | ✅（``Page<CustomFieldView>``，游标分页，只列最新定义） |
| AS-23 | ``POST /api/v1/asset/custom-fields`` | ✅ |
| AS-23 | ``PATCH /api/v1/asset/custom-fields`` | ✅（新定义版本，历史解释冻结） |

## ``scope_key`` 由服务端算，不接受客户端自报

`AS-22` 的作用域是「当前范围」。若让客户端传 ``scope_key``，
它就能给任意租户写准入策略——这正是 `24` §2「不信客户端自报范围」要防的。
这里按 ``library:{library_id}`` 由认证范围推出。

## 自定义字段的 PATCH 为什么是「新版本」而不是原地改

`AS-23` 原文「更新定义冻结历史解释快照」。字段从「单选」改成「多选」后，
历史值是 ``"A"`` 还是 ``["A"]`` 取决于当时的定义。原地改定义会让旧值
按新定义解释，得出错的结论。所以改定义 = 插一条 ``definition_version + 1``，
旧值与旧定义快照一一对应保留。

## 不执行用户表达式

``validation_schema`` 只允许白名单 JSON：任何 ``$`` 开头的键（``$where``/
``$expr`` 是 MongoDB 风格的表达式注入入口）一律拒绝。本系统不做表达式求值，
但把可疑结构存进库再被下游误用，等同于埋雷。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.auth.capabilities import Capability
from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    NotFoundError,
    ReasonCode,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.common.db import session_scope
from sparkrise.common.jsoncol import json_dict
from sparkrise.modules.asset.api.routes.shared import (
    Page,
    current_scope,
    engine_of,
    idempotency_key,
    if_match_revision,
    reject_expressions,
    resolve_library,
    workspace_of,
)
from sparkrise.modules.asset.application.queries.model_options import (
    pick_default_model,
    policy_revision,
    select_model_options,
)
from sparkrise.modules.asset.infrastructure.persistence.artifact_repository import (
    ModelAccessPolicyRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.label_repository import (
    CustomFieldRepository,
)

router = APIRouter(prefix="/api/v1/asset", tags=["asset"])


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------


class ModelOptionView(BaseModel):
    """`AS-21`：可选模型（**只返回可公开字段**，不含凭据）。"""

    model_config = ConfigDict(extra="forbid")

    model_version_id: str
    display_name: str
    stage: str
    enabled: bool


class ModelOptionsView(BaseModel):
    """`AS-21` 的完整响应（`31:403`）。

    `31:403` 原文：``AS-21返回{stage,items:[ModelOption],
    default_model_version_id,revision}``，**不是单个模型也不是未知全目录**。

    ## 为什么是固定对象而不是裸数组 / ``Page``

    ``stage``、``default_model_version_id``、``revision`` 是**同一屏数据的一部分**：
    前端要先知道「这屏是哪个阶段的」，才能在切换阶段时区分「换了筛选」与
    「模型变少了」。裸数组会把这些信息丢掉；再套一层 ``Page`` 则暗示
    「还有下一页」——而本接口按契约是一次返回全部可选项，没有游标
    （`31:102` 的 `ListQuery` 在本行被 `stage` 单一查询参数覆盖）。
    """

    model_config = ConfigDict(extra="forbid")

    stage: str
    items: list[ModelOptionView]
    default_model_version_id: str | None
    revision: RevisionInt


class ModelAccessPolicyView(BaseModel):
    """`AS-22`：准入策略。

    ``default_stage`` 是**阶段名**不是布尔；「是否默认」由 ``is_default`` 表达。
    混用这两者会写出「默认阶段 = true」这种无法解释的数据。
    """

    model_config = ConfigDict(extra="forbid")

    policy_id: str
    scope_key: str
    model_version_id: str
    stage: str
    enabled: bool
    is_default: bool
    default_stage: str | None
    budget_policy_ref: str | None
    revision: RevisionInt
    created: bool


class ModelAccessPolicyPutRequest(BaseModel):
    """`AS-22` PUT：按 (模型版本, 阶段) upsert。"""

    model_config = ConfigDict(extra="forbid")

    model_version_id: str = Field(min_length=1, max_length=150)
    stage: str = Field(min_length=1, max_length=32)
    enabled: bool = True
    is_default: bool = False
    default_stage: str | None = Field(default=None, max_length=32)
    budget_policy_ref: str | None = Field(default=None, max_length=150)
    business_node_id: str | None = Field(default=None, max_length=150)
    command_id: str | None = Field(default=None, max_length=150)


class CustomFieldView(BaseModel):
    """`AS-23`：字段定义（带版本）。"""

    model_config = ConfigDict(extra="forbid")

    field_id: str
    field_name: str
    field_type: str
    required: bool
    definition_version: int
    validation_schema: dict[str, Any]
    status: str


class CustomFieldDefineRequest(BaseModel):
    """`AS-23` POST/PATCH：类型 / schema / 版本。"""

    model_config = ConfigDict(extra="forbid")

    business_node_id: str = Field(min_length=1, max_length=150)
    field_name: str = Field(min_length=1, max_length=255)
    field_type: str = Field(min_length=1, max_length=32)
    required: bool = False
    validation_schema: dict[str, Any] = Field(default_factory=dict)
    command_id: str | None = Field(default=None, max_length=150)


# ---------------------------------------------------------------------------
# AS-21 模型目录
# ---------------------------------------------------------------------------


def catalog_port_of(request: Request):
    """取 ``app/ports.py`` 装配好的 AI 目录只读端口。

    **未装配时抛 503**（``E0007``）：那是真的「依赖不可用」——
    DB 未就绪或 ``build_ports`` 失败，此时连策略都读不出来。
    注意这与「目录里没有模型」是两件事：后者返回空 ``items``，
    见 `list_model_options` 的 docstring。

    取端口**必须**经 ``app.state.sr.ports``：装配点只有一个
    （``app/ports.py``），路由里 ``new`` 适配器会让「换实现」变成全仓搜改。
    """
    state = getattr(request.app.state, "sr", None)
    ports = getattr(state, "ports", None)
    catalog = getattr(ports, "model_catalog", None)
    if catalog is None:
        # ``DEPENDENCY_TIMEOUT`` 而不是 ``POLICY_MISSING``：这是「依赖没装配/没起来」，
        # 与 `engine_of` 的「数据库未就绪」同一语义。用 POLICY_MISSING 会被前端
        # 归到「准入策略未配置」——那会让运维去配策略，而实际上是进程装配失败。
        raise DependencyUnavailableError(
            message="跨模块端口未装配（DB 未就绪或装配失败），模型目录不可用",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )
    return catalog


@router.get("/model-options", response_model=ModelOptionsView)
async def list_model_options(
    request: Request,
    stage: str = Query(min_length=1, max_length=32),
) -> ModelOptionsView:
    """`AS-21` GET：AI 目录能力与 asset 选用权限的**交集**。

    ## 数据怎么来的（两半，谁也不能越界）

    | 半边 | 表 | 读它的代码 |
    | --- | --- | --- |
    | 目录能力（``status='active'``） | ``ai_model_version``（AI 域） | `AiModelCatalogPort`（协议在 ``ai/application/ports``，实现在 ``ai/infrastructure/adapters``） |
    | 选用权限（本库本阶段 ``enabled``） | ``asset_model_access_policy``（asset 域） | `ModelAccessPolicyRepository.list_by_scope` |

    `AGENTS.md` 硬边界禁止跨模块 SQL，所以两边各读各的，交集在
    `select_model_options` 这个**纯函数**里做（见该模块 docstring 的两条规则）。
    目录那一半走的是 AI 域发布的 typed port（`AiModelCatalogPort`）——
    asset 侧**一行 `ai_` 表的 SQL 都不能有**。

    ## 三种「没有模型」必须区分开

    | 情形 | 返回 | 为什么 |
    | --- | --- | --- |
    | 目录空 / 策略空 / 交集为空 | ``200`` + ``items: []`` | 「没有可用模型」是**合法业务状态**，不是服务不可用 |
    | 端口未装配（DB 未就绪） | ``503`` ``E0007`` | 这时连策略都读不到，给 200 会是「假装查过」 |
    | ``stage`` 参数不合法 | ``422`` | 参数错误不该伪装成依赖不可用 |

    这一条是上一版的直接教训：上一版无条件 503，理由是「等 AI 目录端口」，
    于是「管理员还没配策略」在界面上表现为「服务端挂了」——
    用户点「重试」永远没用，运维去查日志也查不出东西。

    ## ``default_model_version_id`` 与 ``revision``

    默认值在**交集结果内部**挑（`pick_default_model`）：策略里标的默认模型
    若已下线，不能被返回成「预选但选不到」。
    ``revision`` 是本作用域策略集合的最大修订号（`policy_revision`），
    用于让客户端发现「我这一屏对应的是哪版配置」，**不是**业务版本号。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(None, scope)
    scope_key = f"library:{lib}"

    catalog = catalog_port_of(request)
    # 先取目录：端口未装配/DB 挂了要在这里就 503，而不是读完策略再挂
    models = await catalog.list_public_models(tenant_id=scope.tenant_id)

    repo = ModelAccessPolicyRepository()
    async with session_scope(engine_of(request)) as db:
        # **一次读全作用域**（不限 stage），再在内存里按 stage 分。
        # 两次带/不带 stage 的查询会给出两份可能不一致的快照，
        # 而 ``revision`` 与 ``items`` 必须来自同一份配置。
        policies: list[dict] = []
        cursor: str | None = None
        while True:
            rows, cursor = await repo.list_by_scope(
                db,
                tenant_id=scope.tenant_id,
                scope_key=scope_key,
                cursor=cursor,
                limit=200,
            )
            policies.extend(rows)
            if cursor is None:
                break

    options = select_model_options(
        catalog=models,
        policies=[row for row in policies if str(row.get("stage")) == stage],
        stage=stage,
    )
    return ModelOptionsView(
        stage=stage,
        items=[
            ModelOptionView(
                model_version_id=o.model_version_id,
                display_name=o.display_name,
                stage=o.stage,
                enabled=o.enabled,
            )
            for o in options
        ],
        default_model_version_id=pick_default_model(options, policies),
        revision=policy_revision(policies),
    )


# ---------------------------------------------------------------------------
# AS-22 模型准入策略
# ---------------------------------------------------------------------------


@router.get(
    "/model-access-policies", response_model=Page[ModelAccessPolicyView]
)
async def list_model_access_policies(
    request: Request,
    stage: str | None = Query(default=None, max_length=32),
    library_id: str | None = Query(default=None, max_length=150),
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=50, ge=1, le=200),
) -> Page[ModelAccessPolicyView]:
    """`AS-22` GET：当前范围的准入策略列表。

    ## 作用域同样由服务端算

    ``scope_key`` 取 ``library:{library_id}``，与 PUT 用的是同一个函数——
    读和写必须落在同一个作用域键上，否则「我在哪」和「我写哪」对不上。
    客户端不能传 ``scope_key``（`24` §2）。

    ``stage`` 只做过滤，不影响作用域：同范围可以有多个阶段的策略。

    ``ModelAccessPolicyView.created`` 在这里恒为 ``False``——
    「是不是这次新建的」只对 PUT 有意义，列表接口没有这个语义。

    游标**不透明，前端不得解析或构造，只能原样回传**。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)
    scope_key = f"library:{lib}"

    repo = ModelAccessPolicyRepository()
    async with session_scope(engine_of(request)) as db:
        rows, next_cursor = await repo.list_by_scope(
            db,
            tenant_id=scope.tenant_id,
            scope_key=scope_key,
            stage=stage,
            cursor=cursor,
            limit=limit,
        )
        await db.commit()

    return Page[ModelAccessPolicyView](
        items=[
            ModelAccessPolicyView(
                policy_id=str(row["policy_id"]),
                scope_key=str(row["scope_key"]),
                model_version_id=str(row["model_version_id"]),
                stage=str(row["stage"]),
                enabled=bool(row["enabled"]),
                is_default=bool(row["is_default"]),
                default_stage=row.get("default_stage"),
                budget_policy_ref=row.get("budget_policy_ref"),
                revision=int(row["revision"]),
                created=False,
            )
            for row in rows
        ],
        next_cursor=next_cursor,
    )


@router.put("/model-access-policies", response_model=ModelAccessPolicyView)
async def put_model_access_policy(
    body: ModelAccessPolicyPutRequest,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> ModelAccessPolicyView:
    """`AS-22` PUT：按 (模型版本, 阶段) upsert。

    ## 不能改 AI 目录能力与凭据

    `AS-22` 原文「不能改 AI 目录能力/凭据」。本接口只写 ``enabled`` 与
    ``default_stage`` 这类**策略开关**，凭据与目录由 AI 域维护——
    这里连对应字段都不出现在请求模型里（``extra="forbid"`` 会直接拒）。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)
    idempotency_key(request, body.command_id)

    # 作用域由服务端算：客户端传什么都不能给别人写策略
    scope_key = f"library:{lib}"
    repo = ModelAccessPolicyRepository()
    async with session_scope(engine_of(request)) as db:
        if body.is_default and body.default_stage:
            current = await repo.resolve_default_stage(
                db, tenant_id=scope.tenant_id, scope_key=scope_key
            )
            # uk (tenant, scope_key, default_stage)：一个范围只能有一个默认阶段
            if current is not None and current != body.default_stage:
                raise ConflictError(
                    message=f"该范围已有默认阶段 {current}，请先解除",
                    reason=ReasonCode.UNIQUE_CONFLICT,
                )
        written = await repo.upsert(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_of(scope),
            model_version_id=body.model_version_id,
            stage=body.stage,
            scope_key=scope_key,
            enabled=body.enabled,
            is_default=body.is_default,
            default_stage=body.default_stage,
            budget_policy_ref=body.budget_policy_ref,
            library_id=lib,
            business_node_id=body.business_node_id,
        )
        await db.commit()

    return ModelAccessPolicyView(
        policy_id=str(written["policy_id"]),
        scope_key=scope_key,
        model_version_id=body.model_version_id,
        stage=body.stage,
        enabled=body.enabled,
        is_default=body.is_default,
        default_stage=body.default_stage,
        budget_policy_ref=body.budget_policy_ref,
        revision=int(written["revision"]),
        created=bool(written["created"]),
    )


# ---------------------------------------------------------------------------
# AS-23 自定义字段
# ---------------------------------------------------------------------------


@router.get("/custom-fields", response_model=Page[CustomFieldView])
async def list_custom_fields(
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=50, ge=1, le=200),
) -> Page[CustomFieldView]:
    """`AS-23` GET：本库字段定义。

    只列每个字段的**最新定义版本**（``definition_version`` 最大那条）：
    改定义会插新版本以冻结历史解释，把历史版本也列出来会让同一字段
    在表单里出现十几次。

    只列 ``status='active'``：停用字段不该出现在录入表单里
    （历史值仍可读，走字段值接口）。

    游标**不透明，前端不得解析或构造，只能原样回传**。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)

    repo = CustomFieldRepository()
    async with session_scope(engine_of(request)) as db:
        rows, next_cursor = await repo.list_defs(
            db,
            tenant_id=scope.tenant_id,
            library_id=lib,
            cursor=cursor,
            limit=limit,
        )
        await db.commit()

    return Page[CustomFieldView](
        items=[
            CustomFieldView(
                field_id=str(row["field_id"]),
                field_name=str(row["field_name"]),
                field_type=str(row["field_type"]),
                required=bool(row["required"]),
                definition_version=int(row["definition_version"]),
                validation_schema=json_dict(
                    row.get("validation_schema"),
                    column="asset_custom_field_def.validation_schema",
                ),
                status=str(row["status"]),
            )
            for row in rows
        ],
        next_cursor=next_cursor,
    )


@router.post("/custom-fields", response_model=CustomFieldView, status_code=201)
async def create_custom_field(
    body: CustomFieldDefineRequest,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> CustomFieldView:
    """`AS-23` POST：定义字段（版本从 1 起）。

    幂等由 ``(tenant, library, field_name, definition_version)`` 唯一键保证：
    重复提交同名定义会得到 version+1 而不是覆盖。
    """
    return await _define_field(body, request, library_id)


@router.patch("/custom-fields", response_model=CustomFieldView)
async def patch_custom_field(
    body: CustomFieldDefineRequest,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> CustomFieldView:
    """`AS-23` PATCH：改定义 = 插新版本（历史解释快照冻结）。

    ``If-Match`` 必带：改定义前要确认「我看到的是最新定义」，
    否则两个管理员同时改会互相覆盖。
    """
    if_match_revision(request)
    return await _define_field(body, request, library_id)


async def _define_field(
    body: CustomFieldDefineRequest,
    request: Request,
    library_id: str | None,
) -> CustomFieldView:
    """POST 与 PATCH 共用：写一条新定义版本。

    仓储的 ``define`` 每次都插新 ``definition_version``，
    所以「定义」和「改定义」在存储层是同一个动作，只有 HTTP 语义不同。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)
    idempotency_key(request, body.command_id)
    reject_expressions(body.validation_schema, "validation_schema")

    repo = CustomFieldRepository()
    async with session_scope(engine_of(request)) as db:
        written = await repo.define(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_of(scope),
            library_id=lib,
            business_node_id=body.business_node_id,
            field_name=body.field_name,
            field_type=body.field_type,
            validation_schema=body.validation_schema,
            required=body.required,
        )
        row = await repo.get_active_def(
            db, tenant_id=scope.tenant_id, library_id=lib, field_name=body.field_name
        )
        await db.commit()
    if row is None:
        raise NotFoundError(message="字段定义不存在")
    return CustomFieldView(
        field_id=str(row["field_id"]),
        field_name=str(row["field_name"]),
        field_type=str(row["field_type"]),
        required=bool(row["required"]),
        definition_version=int(row["definition_version"]),
        validation_schema=json_dict(
            row.get("validation_schema"),
            column="asset_custom_field_def.validation_schema",
        ),
        status=str(row["status"]),
    )


__all__ = [
    "CustomFieldView",
    "ModelAccessPolicyView",
    "ModelOptionView",
    "ModelOptionsView",
    "router",
]
