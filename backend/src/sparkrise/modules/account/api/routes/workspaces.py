"""account 工作空间（`AC-07` ``GET/POST /workspaces``、`AC-08` ``PATCH /workspaces/{id}``）。

依据 `03` §2：

| ID | 方法/路径 | 请求 | 契约要求 |
| --- | --- | --- | --- |
| AC-07 | ``GET /workspaces`` | 游标 | 本租户工作空间；**读不需要管理能力** |
| AC-07 | ``POST /workspaces`` | 名称/说明 | **写需本租户管理能力**；``workspace`` **不是** UI 项目 library |
| AC-08 | ``PATCH /workspaces/{id}`` | ``If-Match``，名称/状态 | **停用不级联删业务/账本** |

## ``workspace`` 与 ``library`` 是两种东西

`03` §2 对 `AC-07` 写得很直白：「workspace不是UI项目library」。
``account_workspace``（`26` DBT-013）是旧技术 project 的目标映射，
``asset_library``（`26` DBT-031）才是素材库/界面项目，属 asset 模块。
所以 `POST /workspaces` **只建工作空间行**，不顺手建库、
更不把库当成「工作空间的可视别名」。建库是 `AS-04`/`AS-05` 的职责。

## 「停用不级联删」

`AC-08` 原文明确：停用只改 ``account_workspace.status``。
账单、账单归属、素材引用、通知里的 ``workspace_id`` 全部保留——
账本是不可变事实（`25` §2），删掉归属等于让历史账目失去解释。
"""

from __future__ import annotations

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.contracts.errors import (
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.modules.account.api.routes.billing import current_scope
from sparkrise.modules.account.api.routes.pagination import (
    Page,
    decode_cursor,
    filter_fingerprint,
    page_of,
)
from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
    WorkspaceRepository,
)

router = APIRouter(prefix="/api/v1/account", tags=["account"])


# ---------------------------------------------------------------------------
# DTO
# ---------------------------------------------------------------------------


class WorkspaceView(BaseModel):
    """工作空间视图。**不回显 ``tenant_id``**——范围来自认证上下文。"""

    model_config = ConfigDict(extra="forbid")

    workspace_id: str
    name: str
    description: str | None = None
    status: str
    revision: RevisionInt


class WorkspaceCreateRequest(BaseModel):
    """`AC-07` POST：名称 + 说明。

    **不接受 ``tenant_id``**（来自认证上下文）与 ``status``
    （新建只能是 ``active``；停用走 `AC-08` 的 PATCH，需要 CAS）。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    command_id: str | None = Field(default=None, max_length=150)


class WorkspacePatchRequest(BaseModel):
    """`AC-08` 请求体：名称和/或状态，**至少要给一个**。

    ``status`` 只允许 ``active`` / ``archived``（`26` DBT-013 的受控值）：
    - ``archived`` = 「停用」，历史业务与账本保留
    - 没有 ``deleted``：工作空间**不存在硬删语义**
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str | None = Field(default=None, min_length=1, max_length=255)
    status: str | None = Field(default=None, pattern="^(active|archived)$")


# ---------------------------------------------------------------------------
# AC-07 GET / POST
# ---------------------------------------------------------------------------


@router.get("/workspaces", response_model=Page[WorkspaceView])
async def list_workspaces(
    request: Request,
    status: str | None = Query(default=None, pattern="^(active|archived)$"),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None, max_length=512),
) -> Page[WorkspaceView]:
    """`AC-07` GET：本租户工作空间（游标分页）。

    ## 为什么读不需要 ``account_manage``

    `AC-07` 原文只说「**写**需本租户管理能力」。工作空间选择器是每个
    成员都要用的（选了空间才有 ``workspace_id`` 去列计划/素材），
    要求管理能力会让普通编辑者连工作空间都列不出来。
    但**「能看见」不等于「能选」**：能不能进某个空间由 `AC-05`
    的逐层核验决定，这里只是列表。

    ## 范围只来自认证上下文

    ``tenant_id`` 不接受 query——否则就能列别家的工作空间。
    """
    from sparkrise.common.db import session_scope, to_db_naive

    scope = current_scope(request)
    state = request.app.state.sr
    repo = WorkspaceRepository()

    filters = filter_fingerprint("workspaces", scope.tenant_id, status)
    pos = decode_cursor(cursor, filters=filters)
    after = None if pos is None else (to_db_naive(pos[0]), pos[1])

    async with session_scope(state.engine) as db:
        rows = await repo.list_page(
            db, tenant_id=scope.tenant_id, limit=limit + 1,
            after=after, status=status,
        )
        await db.commit()

    items, next_cursor = page_of(
        rows, limit=limit, filters=filters,
        key=lambda r: (r["created_at"], r["workspace_id"]),
    )
    return Page[WorkspaceView](
        items=[_view(r) for r in items], next_cursor=next_cursor
    )


@router.post(
    "/workspaces", response_model=WorkspaceView, status_code=201
)
async def create_workspace(
    body: WorkspaceCreateRequest, request: Request
) -> WorkspaceView:
    """`AC-07` POST：建本租户工作空间（需 ``account_manage``）。

    ## 只建工作空间，不建库

    `03` §2 原文：「workspace不是UI项目library」。在 account 模块里
    建 ``asset_library`` 既是跨模块 SQL（`AGENTS.md` 硬边界），
    也会让「库」这个概念出现两个来源。建库走 `AS-04`。

    ## 幂等

    ``account_workspace`` 对 ``(tenant, name)`` **没有唯一约束**
    （`26` DBT-013 只有 ``uk (legacy_project_id)``），所以这里按
    「同名 active 空间已存在」预检，命中就返回原行而不新建——
    重复点击/重试只该有一个空间，否则选择器里会出现两个同名项。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("account_manage")
    state = request.app.state.sr
    repo = WorkspaceRepository()

    async with session_scope(state.engine) as db:
        existing = await repo.list_page(
            db, tenant_id=scope.tenant_id, limit=200
        )
        for row in existing:
            if str(row["name"]) == body.name and row["status"] == "active":
                await db.commit()
                return _view(row)

        created = await repo.create(
            db,
            tenant_id=scope.tenant_id,
            name=body.name,
            description=body.description,
        )
        await db.commit()

    return WorkspaceView(
        workspace_id=str(created["workspace_id"]),
        name=str(created["name"]),
        description=body.description,
        status=str(created["status"]),
        revision=int(created["revision"]),
    )


# ---------------------------------------------------------------------------
# AC-08
# ---------------------------------------------------------------------------


@router.patch("/workspaces/{workspace_id}", response_model=WorkspaceView)
async def patch_workspace(
    workspace_id: str, body: WorkspacePatchRequest, request: Request
) -> WorkspaceView:
    """`AC-08`：改名 / 停用工作空间（CAS）。

    ## ``If-Match`` 必带

    `31` §15：更新必须有前置修订号，否则「我看到的版本」与「当前版本」
    无法区分，两个编辑者会互相覆盖。缺头返回 **428**（Precondition
    Required），不匹配由仓储 CAS 抛 409。

    ## 权限

    ``account_manage``：改工作空间是**组织结构的写操作**（影响全租户的
    工作空间选择器），不是内容编辑，所以不用 ``content_edit``。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("account_manage")
    expected_revision = _if_match_revision(request)

    if body.name is None and body.status is None:
        raise ValidationError(
            message="至少提供 name 或 status 之一",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    state = request.app.state.sr
    repo = WorkspaceRepository()

    async with session_scope(state.engine) as db:
        current = await repo.get(
            db, tenant_id=scope.tenant_id, workspace_id=workspace_id
        )
        if current is None:
            # **跨租户也 404**：不泄露「别家有这个 workspace_id」
            raise NotFoundError(message="工作空间不存在")

        await repo.patch(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_id,
            expected_revision=expected_revision,
            name=body.name,
            status=body.status,
        )
        updated = await repo.get(
            db, tenant_id=scope.tenant_id, workspace_id=workspace_id
        )
        await db.commit()

    if updated is None:  # pragma: no cover - CAS 成功后再读不到属于不一致
        raise NotFoundError(message="工作空间不存在")

    return WorkspaceView(
        workspace_id=str(updated["workspace_id"]),
        name=str(updated["name"]),
        description=updated.get("description"),
        status=str(updated["status"]),
        revision=int(updated["revision"]),
    )


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _view(row: dict) -> WorkspaceView:
    """仓储行 → 响应模型（**字段白名单**，不序列化整行）。"""
    return WorkspaceView(
        workspace_id=str(row["workspace_id"]),
        name=str(row["name"]),
        description=row.get("description"),
        status=str(row["status"]),
        revision=int(row["revision"]),
    )


def _if_match_revision(request: Request) -> int:
    """``If-Match: <revision>`` → int。**缺失直接拒 428**。

    允许 ``If-Match: "3"``（标准 ETag 写法）——客户端按 ETag 传也能用。
    """
    raw = request.headers.get("if-match")
    if raw is None:
        raise ValidationError(
            message="缺少 If-Match: <revision> 请求头",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=428,
        )
    text = raw.strip().strip('"')
    try:
        value = int(text)
    except ValueError:
        raise ValidationError(
            message="If-Match 必须是整数修订号",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=428,
        ) from None
    if value < 1:
        raise ValidationError(
            message="If-Match 修订号必须 >= 1",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=428,
        )
    return value
