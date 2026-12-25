"""分类树路由（`AS-06` / `AS-07`）。

| ID | 方法/路径 | 实现 |
| --- | --- | --- |
| AS-06 | ``GET /api/v1/asset/categories`` | ✅ |
| AS-06 | ``POST /api/v1/asset/categories`` | ✅ |
| AS-06 | ``PATCH /api/v1/asset/categories`` | ✅（改名或移动） |
| AS-07 | ``DELETE /api/v1/asset/categories/{category_id}`` | ✅ |

## PATCH 为什么没有 ``{category_id}``

`03` §2 写的是 ``GET/POST/PATCH /categories``——分类以「集合 + 体内 id」的方式
寻址，和库/素材那种「路径带 id」不同。这是冻结的契约，不能自行改成
``PATCH /categories/{id}``，否则前端按文档写会 404。

## 有子级为什么返回 409 而不是 400

「有子级」不是参数写错，是**当前状态不允许**——换成正确参数重试也一样失败。
``E0005 CONFLICT`` 才能让前端提示「请先处理子分类」，
``E0001 INVALID_ARGUMENT`` 会让前端以为是表单校验错误。
仓储用 ``ValidationError`` 表达这个业务拒绝，路由层负责翻译成 409。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.auth.capabilities import Capability
from sparkrise.common.contracts.errors import (
    ConflictError,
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
    resolve_library,
    workspace_of,
)
from sparkrise.modules.asset.infrastructure.persistence.category_repository import (
    CategoryRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.pagination import (
    filter_fingerprint,
)

router = APIRouter(prefix="/api/v1/asset", tags=["asset"])


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------


class CategoryView(BaseModel):
    """`AS-06`：单条分类（列表项 + 创建/改名/移动后返回）。

    列表与详情共用一个视图：合同 `31:80` 写的是 ``Page<CategoryView>``，
    列表项若再分出一套精简模型，两个视图迟早会各自漂移
    （加了字段只改一边，前端就时有时无）。
    """

    model_config = ConfigDict(extra="forbid")

    category_id: str
    parent_id: str | None
    name: str
    type_hint: str | None
    sort_order: int
    depth: int
    path_revision: RevisionInt
    business_node_id: str
    revision: RevisionInt
    created_at: datetime
    updated_at: datetime


class CategoryCreateRequest(BaseModel):
    """`AS-06` POST：父节点 / 名称 / 排序。

    ``business_node_id`` 是 DDL 硬约束（复合外键
    ``(tenant, library, business_node_id)``）——分类不跨业务节点，
    父子必须同节点。不是可选的业务字段。
    """

    model_config = ConfigDict(extra="forbid")

    business_node_id: str = Field(min_length=1, max_length=150)
    name: str = Field(min_length=1, max_length=255)
    parent_id: str | None = Field(default=None, max_length=150)
    type_hint: str | None = Field(default=None, max_length=64)
    sort_order: int = 0
    command_id: str | None = Field(default=None, max_length=150)


class CategoryPatchRequest(BaseModel):
    """`AS-06` PATCH：改名或移动，二选一或同时。

    ``move`` 显式区分「不动父级」与「移到根」——两者都用 ``parent_id=None``
    表达时会歧义：前者是「没传」，后者是「移到根」。
    """

    model_config = ConfigDict(extra="forbid")

    category_id: str = Field(min_length=1, max_length=150)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    move: bool = False
    parent_id: str | None = Field(default=None, max_length=150)


class CategoryDeletedView(BaseModel):
    """`AS-07`：删除结果。分类是**物理删**（DDL 无 ``deleted_at``）。"""

    model_config = ConfigDict(extra="forbid")

    category_id: str
    deleted: bool
    force: bool


# ---------------------------------------------------------------------------
# AS-06 分类列表 / 建分类 / 改分类
# ---------------------------------------------------------------------------


@router.get("/categories", response_model=Page[CategoryView])
async def list_categories(
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
    parent_id: str | None = Query(
        default=None, max_length=150, description="省略则列根层"
    ),
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=50, ge=1, le=200),
) -> Page[CategoryView]:
    """`AS-06` GET：列某层的直接子分类（``parent_id`` 省略 = 根层）。

    返回 ``Page<CategoryView>``（`31:80`）：``next_cursor is None`` 即到底，
    游标不透明、只能原样回传。

    ## 为什么列表项就是 ``CategoryView`` 而不是精简视图

    合同这一行写的是 ``Page<CategoryView>``，且前端左树的选择器要
    ``sort_order``/``revision`` 等完整字段。原来的精简视图里有
    ``has_children``（逐行再查一次子级）——分页后逐行查询会把一次列表
    变成 1 + N 次往返，而前端并没有消费该字段（树的展开状态由前端按
    ``parent_id`` 自己归位）。所以按合同返回完整视图，去掉这个 N+1。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)

    # 指纹含租户与库：换库/换层却复用旧游标必须 422，不能按旧位置继续翻
    filters = filter_fingerprint("asset.categories", scope.tenant_id, lib, parent_id)
    repo = CategoryRepository()
    async with session_scope(engine_of(request)) as db:
        rows, next_cursor = await repo.list_children_page(
            db,
            tenant_id=scope.tenant_id,
            library_id=lib,
            parent_id=parent_id,
            cursor=cursor,
            filters=filters,
            limit=limit,
        )
        await db.commit()
    return Page[CategoryView](
        items=[_category_view(r) for r in rows], next_cursor=next_cursor
    )


@router.post("/categories", response_model=CategoryView, status_code=201)
async def create_category(
    body: CategoryCreateRequest,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> CategoryView:
    """`AS-06` POST：建分类节点（同库、禁环）。

    幂等由唯一键 ``(tenant, library, parent_scope_key, name)`` 保证：
    同父下同名第二次提交被 ``create`` 预检拦成 409。
    根节点用固定 ``parent_scope_key='root'`` 而不是 NULL——
    MySQL 唯一键里 NULL 不参与比较，用 NULL 能建出无数同名根节点。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)
    idempotency_key(request, body.command_id)

    repo = CategoryRepository()
    async with session_scope(engine_of(request)) as db:
        created = await repo.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_of(scope),
            library_id=lib,
            business_node_id=body.business_node_id,
            name=body.name,
            parent_id=body.parent_id,
            type_hint=body.type_hint,
            sort_order=body.sort_order,
        )
        row = await repo.get(
            db,
            tenant_id=scope.tenant_id,
            library_id=lib,
            category_id=str(created["category_id"]),
        )
        await db.commit()
    if row is None:
        raise NotFoundError(message="分类不存在")
    return _category_view(row)


@router.patch("/categories", response_model=CategoryView)
async def patch_category(
    body: CategoryPatchRequest,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> CategoryView:
    """`AS-06` PATCH：改名 / 移动（``If-Match`` 必带）。

    存储层用 CAS（``WHERE revision = :rev``），并发改名第二个请求会
    拿到 409 而不是静默覆盖。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)
    expected_revision = if_match_revision(request)
    if body.name is None and not body.move:
        raise ValidationError(
            message="未指定任何变更（name 或 move）",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    repo = CategoryRepository()
    async with session_scope(engine_of(request)) as db:
        if body.name is not None:
            await repo.rename(
                db,
                tenant_id=scope.tenant_id,
                library_id=lib,
                category_id=body.category_id,
                new_name=body.name,
                expected_revision=expected_revision,
            )
            expected_revision += 1  # rename 已提交 revision+1，后续操作要用新值
        if body.move:
            await repo.move(
                db,
                tenant_id=scope.tenant_id,
                library_id=lib,
                category_id=body.category_id,
                new_parent_id=body.parent_id,
                expected_revision=expected_revision,
            )
        row = await repo.get(
            db,
            tenant_id=scope.tenant_id,
            library_id=lib,
            category_id=body.category_id,
        )
        await db.commit()
    if row is None:
        raise NotFoundError(message="分类不存在")
    return _category_view(row)


# ---------------------------------------------------------------------------
# AS-07 删分类
# ---------------------------------------------------------------------------


@router.delete("/categories/{category_id}", response_model=CategoryDeletedView)
async def delete_category(
    category_id: str,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
    force: bool = Query(
        default=False, description="为 true 时子分类上移、素材摘除引用后再删"
    ),
) -> CategoryDeletedView:
    """`AS-07` DELETE：删分类（``If-Match`` 必带）。

    有子级或素材引用时**默认拒绝**；``force=true`` 才执行
    「子级上移 + 素材摘除引用」的原子摘除。防并发新增引用靠
    ``delete`` 内部的 ``revision = :rev`` CAS，不加锁。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)
    expected_revision = if_match_revision(request)

    repo = CategoryRepository()
    try:
        async with session_scope(engine_of(request)) as db:
            await repo.delete(
                db,
                tenant_id=scope.tenant_id,
                library_id=lib,
                category_id=category_id,
                expected_revision=expected_revision,
                force=force,
            )
            await db.commit()
    except ValidationError as exc:
        # 仓储用 ValidationError 表达「有子级/有素材」——对外应是状态冲突 409
        raise ConflictError(
            message=exc.message, reason=ReasonCode.HIER_ACTIVE_REFERENCE
        ) from exc

    return CategoryDeletedView(
        category_id=category_id, deleted=True, force=force
    )


def _category_view(row: dict[str, Any]) -> CategoryView:
    return CategoryView(
        category_id=str(row["category_id"]),
        parent_id=row["parent_id"],
        name=str(row["name"]),
        type_hint=row["type_hint"],
        sort_order=int(row["sort_order"]),
        depth=int(row["depth"]),
        path_revision=int(row["path_revision"]),
        business_node_id=str(row["business_node_id"]),
        revision=int(row["revision"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )
