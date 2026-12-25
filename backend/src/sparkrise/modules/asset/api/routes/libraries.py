"""素材库路由（`AS-04` / `AS-05`）。

| ID | 方法/路径 | 实现 |
| --- | --- | --- |
| AS-04 | ``GET /api/v1/asset/libraries`` | ✅（``Page<LibraryView>``，游标分页） |
| AS-04 | ``POST /api/v1/asset/libraries`` | ✅ |
| AS-05 | ``GET /api/v1/asset/libraries/{library_id}`` | ✅ |
| AS-05 | ``PATCH /api/v1/asset/libraries/{library_id}`` | ✅（只改 status/description，CAS） |

## 建库为什么连根节点一起建

`03` §2 原文「原子建立库/默认schema/状态/唯一root」。

根节点不能后补：``asset_business_node`` 有唯一键
``(tenant, library, root_slot)``，且 ``root_slot`` 是「父为空则 1」的生成列——
一个库永远只能有一个根。若允许「先建库、稍后建根」，
中间态下任何树操作都无根可挂。所以库与根必须同事务。

## 停用 ≠ 软删

`AS-05` 原文「停用与软删分开」。停用是 ``status='disabled'``（历史保留、
可恢复、不可新增素材）；软删是 ``deleted_at`` 非空（会释放 ``active_name``
唯一键，让同名库可重建）。两者语义不同，不能用一个 PATCH 混着做。
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.auth.capabilities import Capability
from sparkrise.common.contracts.errors import (
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.common.db import session_scope
from sparkrise.modules.asset.api.routes.shared import (
    Page,
    current_scope,
    engine_of,
    idempotency_key,
    if_match_revision,
    workspace_of,
)
from sparkrise.modules.asset.infrastructure.persistence.hierarchy_repository import (
    ClosureRepository,
    HierarchyRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    BusinessNodeRepository,
    LibraryRepository,
)

router = APIRouter(prefix="/api/v1/asset", tags=["asset"])

#: 库根节点的类型编码。根在原 schema 里是一个正式类型，
#: 建库时 schema 还没激活，所以先落这个稳定编码，激活 schema 时按定义校验。
ROOT_NODE_TYPE = "library_root"


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------


class LibraryView(BaseModel):
    """`AS-04/05`：素材库白名单。

    **不含 ``active_name``**——那是归一后的唯一键（NFKC + casefold），
    给前端只会让人误以为它可写。
    """

    model_config = ConfigDict(extra="forbid")

    library_id: str
    library_name: str
    description: str | None
    status: str
    revision: RevisionInt
    created_at: datetime
    updated_at: datetime


class LibraryCreatedView(LibraryView):
    """`AS-04` POST 的返回：额外带上同事务建出的根节点与树版本。"""

    root_node_id: str
    tree_revision: RevisionInt


class LibraryCreateRequest(BaseModel):
    """`AS-04` POST：**不接收 brand_id**。

    `03` §2 原文「不接收 brand_id」——品牌不再是库的父级，
    库是独立的命名空间容器。老接口里的 brand_id 参数必须删掉，
    否则语义上会出现「库属于品牌」的错误模型。
    """

    model_config = ConfigDict(extra="forbid")

    library_name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    command_id: str | None = Field(default=None, max_length=150)


class LibraryPatchRequest(BaseModel):
    """`AS-05` PATCH：只允许改状态与说明。"""

    model_config = ConfigDict(extra="forbid")

    status: str | None = Field(default=None, pattern="^(enabled|disabled)$")
    description: str | None = Field(default=None, max_length=2000)


# ---------------------------------------------------------------------------
# AS-04 库列表 / 建库
# ---------------------------------------------------------------------------


@router.get("/libraries", response_model=Page[LibraryView])
async def list_libraries(
    request: Request,
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=50, ge=1, le=200),
) -> Page[LibraryView]:
    """`AS-04` GET：本租户的素材库列表。

    范围只来自认证上下文：**没有 ``workspace_id`` query 参数**——
    工作区选择器要列「我能进的工作区」，而那是 account 的接口；
    这里列出的是「当前会话所在租户的库」。

    软删的库不返回（回收站语义对库不成立），停用（``status='disabled'``）
    仍返回并带上状态，让前端能区分「没有这个库」和「这个库停用了」。

    游标**不透明，前端不得解析或构造，只能原样回传**；
    ``next_cursor is None`` 即到底。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)

    libraries = LibraryRepository()
    async with session_scope(engine_of(request)) as db:
        rows, next_cursor = await libraries.list_by_tenant(
            db, tenant_id=scope.tenant_id, cursor=cursor, limit=limit
        )
        await db.commit()

    return Page[LibraryView](
        items=[_library_view(lib) for lib in rows],
        next_cursor=next_cursor,
    )


@router.post("/libraries", response_model=LibraryCreatedView, status_code=201)
async def create_library(
    body: LibraryCreateRequest, request: Request
) -> LibraryCreatedView:
    """`AS-04` POST：建库 + 层级容器 + 唯一根节点（同事务）。

    幂等由 ``(tenant, workspace, active_name)`` 唯一键保证：
    同名库第二次提交会被 ``LibraryRepository.create`` 预检拦成 409，
    不会出现两个同名库。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    workspace_id = workspace_of(scope)
    idempotency_key(request, body.command_id)

    libraries = LibraryRepository()
    nodes = BusinessNodeRepository()
    hierarchy = HierarchyRepository()
    closure = ClosureRepository()
    async with session_scope(engine_of(request)) as db:
        lib = await libraries.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_id,
            library_name=body.library_name,
            description=body.description,
        )
        container = await hierarchy.get_or_create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_id,
            library_id=lib.library_id,
        )
        root_id = await nodes.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_id,
            library_id=lib.library_id,
            node_type_code=ROOT_NODE_TYPE,
            display_name=None,  # 根显示库名，此列为 NULL（DDL 原文）
        )
        # 根也要有自引用闭包行，否则「查根的祖先」查不到自己
        await closure.add_node(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_id,
            library_id=lib.library_id,
            node_id=root_id,
            parent_node_id=None,
        )
        await db.commit()

    return LibraryCreatedView(
        library_id=lib.library_id,
        library_name=lib.library_name,
        description=lib.description,
        status=lib.status.value,
        revision=lib.revision,
        created_at=lib.created_at,
        updated_at=lib.updated_at,
        root_node_id=root_id,
        tree_revision=int(container["tree_revision"]),
    )


# ---------------------------------------------------------------------------
# AS-05 库详情 / 库更新
# ---------------------------------------------------------------------------


@router.get("/libraries/{library_id}", response_model=LibraryView)
async def get_library(library_id: str, request: Request) -> LibraryView:
    """`AS-05` GET：库详情。

    ``library_id`` 来自路径，但``tenant_id`` 仍来自认证上下文——
    跨租户传别人的 library_id 只会 404。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    libraries = LibraryRepository()
    async with session_scope(engine_of(request)) as db:
        lib = await libraries.get(
            db, tenant_id=scope.tenant_id, library_id=library_id
        )
        await db.commit()
    if lib is None:
        raise NotFoundError(message="素材库不存在")
    return _library_view(lib)


@router.patch("/libraries/{library_id}", response_model=LibraryView)
async def patch_library(
    library_id: str, body: LibraryPatchRequest, request: Request
) -> LibraryView:
    """`AS-05` PATCH：改状态 / 说明（``If-Match`` 必带）。

    ## 停用不是软删

    仓储有 ``update_meta``（只改 ``status``/``description``）与 ``soft_delete``
    （写 ``deleted_at`` 并释放 ``active_name``）两条路。PATCH 只走前者：
    用软删顶替会把「停用」变成「删除」，库里的历史素材会跟着进回收站，
    且同名库能被立刻重建——`AS-05` 原文「停用与软删分开」。

    ## 「没传」和「传了 null」不是一回事

    ``description=None`` 既可能是「不动说明」也可能是「清空说明」。
    两者靠 ``body.model_fields_set`` 区分：只有真正出现在请求体里的键
    才进 UPDATE，避免一次改状态顺手把说明清空。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    expected_revision = if_match_revision(request)

    changes = {name: getattr(body, name) for name in body.model_fields_set}
    if not changes:
        raise ValidationError(
            message="没有要更新的字段", reason=ReasonCode.VALIDATION_FAILED
        )

    libraries = LibraryRepository()
    async with session_scope(engine_of(request)) as db:
        existing = await libraries.get(
            db, tenant_id=scope.tenant_id, library_id=library_id
        )
        if existing is None or existing.deleted_at is not None:
            await db.commit()
            raise NotFoundError(message="素材库不存在")

        await libraries.update_meta(
            db,
            tenant_id=scope.tenant_id,
            library_id=library_id,
            expected_revision=expected_revision,
            fields=changes,
        )
        updated = await libraries.get(
            db, tenant_id=scope.tenant_id, library_id=library_id
        )
        await db.commit()

    if updated is None:
        raise NotFoundError(message="素材库不存在")
    return _library_view(updated)


def _library_view(lib) -> LibraryView:  # type: ignore[no-untyped-def]
    return LibraryView(
        library_id=lib.library_id,
        library_name=lib.library_name,
        description=lib.description,
        status=lib.status.value,
        revision=lib.revision,
        created_at=lib.created_at,
        updated_at=lib.updated_at,
    )
