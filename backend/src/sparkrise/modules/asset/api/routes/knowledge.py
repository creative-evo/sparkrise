"""知识库路由（`AS-17` / `AS-18`）。

| ID | 方法/路径 | 实现 |
| --- | --- | --- |
| AS-17 | ``GET /api/v1/asset/knowledge`` | ✅（``Page<KnowledgeView>``，游标分页，列表不含正文） |
| AS-17 | ``POST /api/v1/asset/knowledge`` | ✅ |
| AS-17 | ``PATCH /api/v1/asset/knowledge`` | ✅（改内容 = 新 source_revision） |
| AS-18 | ``POST /api/v1/asset/knowledge/{knowledge_id}/retirement-requests`` | ✅ |

## 版权声明必须带证据

`AS-17` 原文「版权声明需验证」。``rights_status='cleared'`` 表示
「我确认有权使用」，这是个法律声明——没有证据对象就是空口声明。
所以声明 cleared 时必须同时给 ``license_evidence_object_id``。

## 退役为什么不能清空历史脚本输入

`AS-18` 原文「不能清空历史脚本输入」。知识条目被脚本引用过之后，
退役只是「阻断新检索/引用」，历史脚本输入快照必须留着——
否则重现旧脚本时会发现「当时的输入没了」，无法复盘。
所以是软删（``deleted_at``），不是物理删。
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
    RevisionMismatchError,
    ValidationError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.common.db import session_scope
from sparkrise.common.jsoncol import json_list
from sparkrise.modules.asset.api.routes.shared import (
    Page,
    current_scope,
    engine_of,
    idempotency_key,
    if_match_revision,
    resolve_library,
    workspace_of,
)
from sparkrise.modules.asset.infrastructure.persistence.artifact_repository import (
    AssetReferenceRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.knowledge_repository import (
    KnowledgeRepository,
)

router = APIRouter(prefix="/api/v1/asset", tags=["asset"])

#: 知识条目在引用表里的资源类型
RESOURCE_TYPE_KNOWLEDGE = "knowledge"


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------


class KnowledgeView(BaseModel):
    """`AS-17`：知识条目白名单。

    ``source_hash`` 是内容指纹（hex）：前端改完内容可以立刻比对
    「服务端存的和我发的是不是同一份」，不用拉全文。
    """

    model_config = ConfigDict(extra="forbid")

    knowledge_id: str
    library_id: str
    business_node_id: str
    title: str
    source_type: str
    content: str
    source_revision: RevisionInt
    source_hash: str | None
    parse_status: str
    index_status: str
    rights_status: str
    license_evidence_object_id: str | None
    tags: list[str]
    error_code: str | None
    revision: RevisionInt
    created_at: datetime
    updated_at: datetime


class KnowledgeCreateRequest(BaseModel):
    """`AS-17` POST：来源文本 / 已验证对象 / 许可。"""

    model_config = ConfigDict(extra="forbid")

    business_node_id: str = Field(min_length=1, max_length=150)
    title: str = Field(min_length=1, max_length=255)
    content: str = Field(min_length=1)
    source_type: str = Field(default="text", max_length=32)
    content_key: str | None = Field(default=None, max_length=255)
    tags: list[str] = Field(default_factory=list)
    object_id: str | None = Field(default=None, max_length=150)
    license_evidence_object_id: str | None = Field(default=None, max_length=150)
    license_snapshot: dict[str, Any] = Field(default_factory=dict)
    rights_status: str = Field(
        default="unknown", pattern="^(unknown|cleared|restricted|expired)$"
    )
    workflow_run_id: str | None = Field(default=None, max_length=150)
    command_id: str | None = Field(default=None, max_length=150)


class KnowledgePatchRequest(BaseModel):
    """`AS-17` PATCH：改内容（体内带 id）。

    ``source_revision`` 由服务端递增，**不接受客户端指定**——
    版本号若能被客户端写，历史快照就失去可信度。
    """

    model_config = ConfigDict(extra="forbid")

    knowledge_id: str = Field(min_length=1, max_length=150)
    content: str = Field(min_length=1)


class KnowledgeRetirementRequest(BaseModel):
    """`AS-18`：退役确认。"""

    model_config = ConfigDict(extra="forbid")

    confirm: bool = False
    command_id: str | None = Field(default=None, max_length=150)


class KnowledgeRetiredView(BaseModel):
    """`AS-18`：退役结果（阻止新检索/引用，历史输入保留）。"""

    model_config = ConfigDict(extra="forbid")

    knowledge_id: str
    status: str
    accepted: bool
    note: str


# ---------------------------------------------------------------------------
# AS-17 知识列表 / 建条目 / 改内容
# ---------------------------------------------------------------------------


@router.get("/knowledge", response_model=Page[KnowledgeView])
async def list_knowledge(
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=50, ge=1, le=200),
) -> Page[KnowledgeView]:
    """`AS-17` GET：本库知识条目。

    **列表不返回正文**：``content`` 是 ``LONGTEXT``，一页 50 条整篇正文
    可能几十 MB，而列表页只显示标题/状态/标签。正文改动走 `AS-17` PATCH 前的
    单条读取（详情由 ``knowledge_id`` 定位），列表里的 ``content`` 为空串——
    这是「这一页没查它」，不是内容被清空。

    退役（``deleted_at`` 非空）的条目不再返回（`AS-18` 阻断新检索/引用）。

    游标**不透明，前端不得解析或构造，只能原样回传**。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)

    repo = KnowledgeRepository()
    async with session_scope(engine_of(request)) as db:
        rows, next_cursor = await repo.list_by_library(
            db,
            tenant_id=scope.tenant_id,
            library_id=lib,
            cursor=cursor,
            limit=limit,
        )
        await db.commit()

    return Page[KnowledgeView](
        items=[_knowledge_view(row) for row in rows],
        next_cursor=next_cursor,
    )


@router.post("/knowledge", response_model=KnowledgeView, status_code=201)
async def create_knowledge(
    body: KnowledgeCreateRequest,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> KnowledgeView:
    """`AS-17` POST：建知识条目（201）。

    幂等由 ``content_key`` + 内容指纹保证：同 ``content_key`` 重复提交时
    ``source_hash`` 相同即视为同一份内容（仓储按 source_hash 判「变没变」）。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)
    idempotency_key(request, body.command_id)
    _require_license_evidence(body.rights_status, body.license_evidence_object_id)

    repo = KnowledgeRepository()
    async with session_scope(engine_of(request)) as db:
        created = await repo.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_of(scope),
            library_id=lib,
            business_node_id=body.business_node_id,
            title=body.title,
            content=body.content,
            source_type=body.source_type,
            content_key=body.content_key,
            tags=body.tags,
            object_id=body.object_id,
            license_evidence_object_id=body.license_evidence_object_id,
            license_snapshot=body.license_snapshot,
            rights_status=body.rights_status,
            workflow_run_id=body.workflow_run_id,
        )
        row = await repo.get(
            db, tenant_id=scope.tenant_id, knowledge_id=str(created["knowledge_id"])
        )
        await db.commit()
    if row is None:
        raise NotFoundError(message="知识条目不存在")
    return _knowledge_view(row)


@router.patch("/knowledge", response_model=KnowledgeView)
async def patch_knowledge(
    body: KnowledgePatchRequest, request: Request
) -> KnowledgeView:
    """`AS-17` PATCH：改内容（``If-Match`` 必带）。

    仓储的 ``update_content`` 会**同时**做四件事：写新内容、
    重算 ``source_hash``、``source_revision + 1``、把 ``index_status``
    重置为 ``pending``。内容变了索引必然陈旧，这几步不能拆。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    expected_revision = if_match_revision(request)

    repo = KnowledgeRepository()
    async with session_scope(engine_of(request)) as db:
        current = await repo.get(
            db, tenant_id=scope.tenant_id, knowledge_id=body.knowledge_id
        )
        if current is None or current["deleted_at"] is not None:
            await db.commit()
            raise NotFoundError(message="知识条目不存在")
        await repo.update_content(
            db,
            tenant_id=scope.tenant_id,
            knowledge_id=body.knowledge_id,
            expected_revision=expected_revision,
            content=body.content,
        )
        row = await repo.get(
            db, tenant_id=scope.tenant_id, knowledge_id=body.knowledge_id
        )
        await db.commit()
    if row is None:
        raise NotFoundError(message="知识条目不存在")
    return _knowledge_view(row)


# ---------------------------------------------------------------------------
# AS-18 知识退役
# ---------------------------------------------------------------------------


@router.post(
    "/knowledge/{knowledge_id}/retirement-requests",
    response_model=KnowledgeRetiredView,
    status_code=202,
)
async def request_knowledge_retirement(
    knowledge_id: str, body: KnowledgeRetirementRequest, request: Request
) -> KnowledgeRetiredView:
    """`AS-18`：退役知识条目（阻断新检索/引用，历史输入保留）。

    活跃引用存在时必须 ``confirm=true``——被脚本/计划引用着的知识
    直接退役，会让这些产物下次重跑时找不到输入。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    idempotency_key(request, body.command_id)

    repo = KnowledgeRepository()
    references = AssetReferenceRepository()
    async with session_scope(engine_of(request)) as db:
        row = await repo.get(
            db, tenant_id=scope.tenant_id, knowledge_id=knowledge_id
        )
        if row is None or row["deleted_at"] is not None:
            await db.commit()
            raise NotFoundError(message="知识条目不存在")

        if await references.has_active_references(
            db,
            tenant_id=scope.tenant_id,
            resource_type=RESOURCE_TYPE_KNOWLEDGE,
            resource_id=knowledge_id,
        ) and not body.confirm:
            raise ConflictError(
                message="知识条目仍被活跃引用；如需强制退役请显式确认",
                reason=ReasonCode.HIER_ACTIVE_REFERENCE,
            )

        try:
            await repo.soft_delete(
                db,
                tenant_id=scope.tenant_id,
                knowledge_id=knowledge_id,
                expected_revision=int(row["revision"]),
            )
        except ConflictError as exc:
            raise RevisionMismatchError(
                message=exc.message, reason=ReasonCode.REVISION_CONFLICT
            ) from exc
        await db.commit()

    return KnowledgeRetiredView(
        knowledge_id=knowledge_id,
        status="retiring",
        accepted=True,
        note="知识已标记退役；检索索引清理将在检索服务开通后执行"
        "（当前检索服务未上线，索引未实际清理）",
    )


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------


def _require_license_evidence(rights_status: str, evidence: str | None) -> None:
    """声明「有权使用」必须有证据对象（`AS-17`「版权声明需验证」）。"""
    if rights_status == "cleared" and not evidence:
        raise ValidationError(
            message="rights_status=cleared 必须提供 license_evidence_object_id",
            reason=ReasonCode.VALIDATION_FAILED,
        )


def _knowledge_view(row: dict[str, Any]) -> KnowledgeView:
    return KnowledgeView(
        knowledge_id=str(row["knowledge_id"]),
        library_id=str(row["library_id"]),
        business_node_id=str(row["business_node_id"]),
        title=str(row["title"]),
        source_type=str(row["source_type"]),
        content=str(row["content"]),
        source_revision=int(row["source_revision"]),
        source_hash=row.get("source_hash"),
        parse_status=str(row["parse_status"]),
        index_status=str(row["index_status"]),
        rights_status=str(row["rights_status"]),
        license_evidence_object_id=row.get("license_evidence_object_id"),
        tags=[
            str(t)
            for t in json_list(row.get("tags"), column="asset_knowledge.tags")
        ],
        error_code=row.get("error_code"),
        revision=int(row["revision"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )
