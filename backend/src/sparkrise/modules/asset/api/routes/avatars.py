"""数字人头像路由（`AS-19` / `AS-20`）。

| ID | 方法/路径 | 实现 |
| --- | --- | --- |
| AS-19 | ``GET /api/v1/asset/avatars`` | ✅（``Page<AvatarView>``，游标分页，可筛临期） |
| AS-19 | ``POST /api/v1/asset/avatars`` | ✅ |
| AS-19 | ``PATCH /api/v1/asset/avatars`` | ✅（原地改 + CAS，``params_hash`` 重算） |
| AS-20 | ``POST /api/v1/asset/avatars/{avatar_id}/retirement-requests`` | ✅ |

## 头像不混入 ``asset_type``

`AS-19` 原文「数字人独立资源，不混入 asset_type」。头像有肖像权时效、
参数 schema 版本、权利证据这三样素材没有的东西；塞进 ``asset_asset``
会让素材表长出一堆只对头像有意义的列。

## ``auth_expire`` 必填且必须带时区

`26` 的设计意图：肖像权是有时效的，**不允许「永久授权」的头像记录**。
素材的 ``auth_expire`` 可空，头像的不可以——这是两者的关键差异。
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
from sparkrise.common.jsoncol import json_dict, json_list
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
from sparkrise.modules.asset.infrastructure.persistence.profile_repository import (
    AvatarRepository,
)

router = APIRouter(prefix="/api/v1/asset", tags=["asset"])

#: 头像在引用表里的资源类型
RESOURCE_TYPE_AVATAR = "avatar"


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------


class AvatarView(BaseModel):
    """`AS-19`：头像档案白名单。

    ``params_hash`` 是参数指纹（hex）——前端用它判断「这份参数我是不是
    已经建过」（重复建会被仓储复用同一条记录）。
    """

    model_config = ConfigDict(extra="forbid")

    avatar_id: str
    library_id: str
    business_node_id: str
    avatar_name: str
    params: dict[str, Any]
    params_schema_version: str
    params_hash: str | None
    auth_expire: datetime
    channels: list[str]
    copyright: str | None
    status: str
    rights_status: str
    license_evidence_object_id: str | None
    revision: RevisionInt
    created_at: datetime
    updated_at: datetime


class AvatarCreateRequest(BaseModel):
    """`AS-19` POST：参数 schema / 权利证据。

    ``auth_expire`` 必须带时区——仓储会拒绝 naive 时间，
    避免「按本地时区算出的到期日」在 UTC 存储后偏移 8 小时。
    """

    model_config = ConfigDict(extra="forbid")

    business_node_id: str = Field(min_length=1, max_length=150)
    avatar_name: str = Field(min_length=1, max_length=255)
    params: dict[str, Any] = Field(default_factory=dict)
    auth_expire: datetime
    channels: list[str] = Field(default_factory=list)
    copyright: str | None = Field(default=None, max_length=255)
    params_schema_version: str = Field(default="v1", max_length=32)
    rights_status: str = Field(
        default="unknown", pattern="^(unknown|cleared|restricted|expired)$"
    )
    license_evidence_object_id: str | None = Field(default=None, max_length=150)
    command_id: str | None = Field(default=None, max_length=150)


class AvatarPatchRequest(BaseModel):
    """`AS-19` PATCH：改参数 / 授权期限（已消费的参数快照保留）。"""

    model_config = ConfigDict(extra="forbid")

    avatar_id: str = Field(min_length=1, max_length=150)
    avatar_name: str | None = Field(default=None, min_length=1, max_length=255)
    params: dict[str, Any] | None = None
    auth_expire: datetime | None = None
    channels: list[str] | None = None


class AvatarRetirementRequest(BaseModel):
    """`AS-20`：退役确认。"""

    model_config = ConfigDict(extra="forbid")

    confirm: bool = False
    command_id: str | None = Field(default=None, max_length=150)


class AvatarRetiredView(BaseModel):
    """`AS-20`：退役结果（已消费的参数快照保留）。"""

    model_config = ConfigDict(extra="forbid")

    avatar_id: str
    status: str
    accepted: bool
    note: str


# ---------------------------------------------------------------------------
# AS-19 头像列表 / 建头像 / 改头像
# ---------------------------------------------------------------------------


@router.get("/avatars", response_model=Page[AvatarView])
async def list_avatars(
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
    within_days: int | None = Query(
        default=None, ge=1, le=365, description="只列该天数内到期的头像"
    ),
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=50, ge=1, le=200),
) -> Page[AvatarView]:
    """`AS-19` GET：本库头像列表。

    ``within_days`` 非空时只列「该天数内到期」的头像——授权管理页要的是
    临期清单：肖像权到期后继续使用有法律风险，全量列表回答不了「谁快过期了」。

    退役（``deleted_at`` 非空）的头像不返回：`AS-20` 退役后档案保留是为了
    历史产物可追溯，不是为了继续出现在可选列表里。

    游标**不透明，前端不得解析或构造，只能原样回传**。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)

    repo = AvatarRepository()
    async with session_scope(engine_of(request)) as db:
        rows, next_cursor = await repo.list_by_library(
            db,
            tenant_id=scope.tenant_id,
            library_id=lib,
            within_days=within_days,
            cursor=cursor,
            limit=limit,
        )
        await db.commit()

    return Page[AvatarView](
        items=[_avatar_view(row) for row in rows],
        next_cursor=next_cursor,
    )


@router.post("/avatars", response_model=AvatarView, status_code=201)
async def create_avatar(
    body: AvatarCreateRequest,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> AvatarView:
    """`AS-19` POST：建头像档案（201）。

    幂等由 ``params_hash`` 保证：同库同节点下相同参数会**复用已有记录**
    （仓储按 hash 预检），所以重复提交不会堆出一堆同参头像。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)
    idempotency_key(request, body.command_id)

    repo = AvatarRepository()
    async with session_scope(engine_of(request)) as db:
        created = await repo.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_of(scope),
            library_id=lib,
            business_node_id=body.business_node_id,
            avatar_name=body.avatar_name,
            params=body.params,
            auth_expire=body.auth_expire,
            channels=body.channels,
            copyright=body.copyright,
            params_schema_version=body.params_schema_version,
            rights_status=body.rights_status,
            license_evidence_object_id=body.license_evidence_object_id,
        )
        row = await repo.get(
            db, tenant_id=scope.tenant_id, avatar_id=str(created["avatar_id"])
        )
        await db.commit()
    if row is None:
        raise NotFoundError(message="头像档案不存在")
    return _avatar_view(row)


@router.patch("/avatars", response_model=AvatarView)
async def patch_avatar(
    body: AvatarPatchRequest, request: Request
) -> AvatarView:
    """`AS-19` PATCH：改参数 / 授权期限（``If-Match`` 必带）。

    ## 原地改，不新建档案

    仓储有 ``update_params``（原地 ``UPDATE`` + CAS）与 ``create``
    （按 ``params_hash`` 复用或新建）。PATCH 只走前者：用 ``create`` 顶替会
    新建一条档案，已消费的参数快照与 ``avatar_id`` 的对应关系就断链了。

    ## 「没传」和「传了 null」不是一回事

    只有真正出现在请求体里的键才进 UPDATE（``body.model_fields_set``）；
    ``avatar_id`` 是定位键，永远出现在请求体里，必须排除在外——
    把它写进 SET 子句等于允许改主键。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    expected_revision = if_match_revision(request)

    # avatar_id 只用于定位（本接口路径里没有 id，`AS-19` 是 PATCH /avatars）
    changes = {
        name: getattr(body, name)
        for name in body.model_fields_set
        if name != "avatar_id"
    }
    if not changes:
        raise ValidationError(
            message="没有要更新的字段", reason=ReasonCode.VALIDATION_FAILED
        )

    repo = AvatarRepository()
    async with session_scope(engine_of(request)) as db:
        existing = await repo.get(
            db, tenant_id=scope.tenant_id, avatar_id=body.avatar_id
        )
        if existing is None or existing["deleted_at"] is not None:
            await db.commit()
            raise NotFoundError(message="头像档案不存在")

        await repo.update_params(
            db,
            tenant_id=scope.tenant_id,
            avatar_id=body.avatar_id,
            expected_revision=expected_revision,
            fields=changes,
        )
        row = await repo.get(
            db, tenant_id=scope.tenant_id, avatar_id=body.avatar_id
        )
        await db.commit()
    if row is None:
        raise NotFoundError(message="头像档案不存在")
    return _avatar_view(row)


# ---------------------------------------------------------------------------
# AS-20 头像退役
# ---------------------------------------------------------------------------


@router.post(
    "/avatars/{avatar_id}/retirement-requests",
    response_model=AvatarRetiredView,
    status_code=202,
)
async def request_avatar_retirement(
    avatar_id: str, body: AvatarRetirementRequest, request: Request
) -> AvatarRetiredView:
    """`AS-20`：有活跃引用拒删或受控退役，**已消费参数快照保留**。

    产物里出镜过的头像不能直接抹掉：产物要能回答「这个人的肖像是谁、
    当时授权到什么时候」。所以只 ``soft_delete``，参数快照留在档案里。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    idempotency_key(request, body.command_id)

    repo = AvatarRepository()
    references = AssetReferenceRepository()
    async with session_scope(engine_of(request)) as db:
        row = await repo.get(db, tenant_id=scope.tenant_id, avatar_id=avatar_id)
        if row is None or row["deleted_at"] is not None:
            await db.commit()
            raise NotFoundError(message="头像档案不存在")

        if await references.has_active_references(
            db,
            tenant_id=scope.tenant_id,
            resource_type=RESOURCE_TYPE_AVATAR,
            resource_id=avatar_id,
        ) and not body.confirm:
            raise ConflictError(
                message="头像仍被活跃引用；如需受控退役请显式确认",
                reason=ReasonCode.HIER_ACTIVE_REFERENCE,
            )

        try:
            await repo.soft_delete(
                db,
                tenant_id=scope.tenant_id,
                avatar_id=avatar_id,
                expected_revision=int(row["revision"]),
            )
        except ConflictError as exc:
            raise RevisionMismatchError(
                message=exc.message, reason=ReasonCode.REVISION_CONFLICT
            ) from exc
        await db.commit()

    return AvatarRetiredView(
        avatar_id=avatar_id,
        status="retiring",
        accepted=True,
        note="数字人已标记退役（沿用既有不出现在选用列表的行为）；"
        "已消费的参数快照保留，历史产物仍可追溯",
    )


def _avatar_view(row: dict[str, Any]) -> AvatarView:
    """行 → 视图。``params`` / ``channels`` 是 ``JSON`` 列，裸 SQL 下是字符串。"""
    return AvatarView(
        avatar_id=str(row["avatar_id"]),
        library_id=str(row["library_id"]),
        business_node_id=str(row["business_node_id"]),
        avatar_name=str(row["avatar_name"]),
        params=json_dict(row.get("params"), column="asset_avatar.params"),
        params_schema_version=str(row["params_schema_version"]),
        params_hash=row.get("params_hash"),
        auth_expire=row["auth_expire"],
        channels=[
            str(c)
            for c in json_list(
                row.get("channels"), column="asset_avatar.channels"
            )
        ],
        copyright=row.get("copyright"),
        status=str(row["status"]),
        rights_status=str(row["rights_status"]),
        license_evidence_object_id=row.get("license_evidence_object_id"),
        revision=int(row["revision"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )
