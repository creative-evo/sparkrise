"""品牌路由（`AS-01` / `AS-02` / `AS-03`）。

| ID | 方法/路径 | 实现 |
| --- | --- | --- |
| AS-01 | ``GET /api/v1/asset/brands`` | ✅（``Page<BrandView>``，游标分页） |
| AS-01 | ``POST /api/v1/ai/brands``（绝对路径） | ✅ |
| AS-02 | ``GET /api/v1/asset/brands/{brand_id}`` | ✅ |
| AS-03 | ``POST /api/v1/asset/brands/{brand_id}/retirement-requests`` | ✅ |

## 品牌为什么只有一条写入口

`03` §2 原文「asset 单一品牌写，AI 只读」。品牌档案 + 树版本必须在
**同一事务**里改，否则读端会拿到「新档案 + 旧树版本」，据此算出的
业务上下文（`AS-38`）是错的。所以写只留一个地方——

``POST /api/v1/ai/brands`` 用的是原始绝对路径（`03` §7「原六个/ai绝对路径」），
不是 ``/api/v1/asset/brands``：老前端已经在调 ``/ai/brands``，
换前缀等于破坏兼容。

## ``banned_words`` 是对象不是数组

DDL 原文：``品牌禁用词对象{zh:[],en:[]}；分别中文子串与英文词边界``。
中文按子串匹配、英文按词边界匹配——两种语言的匹配算法不同，
所以必须分开存。合并成一个数组会让下游无法区分该用哪种匹配。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.auth.capabilities import Capability
from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    RevisionMismatchError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.common.db import session_scope
from sparkrise.common.jsoncol import json_dict, json_list
from sparkrise.common.outbox import OutboxRepository
from sparkrise.common.workflow import task_envelope
from sparkrise.modules.asset.api.routes.shared import (
    Page,
    current_scope,
    engine_of,
    idempotency_key,
    if_match_optional,
    resolve_library,
    workspace_of,
)
from sparkrise.modules.asset.infrastructure.persistence.artifact_repository import (
    AssetReferenceRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.hierarchy_repository import (
    ClosureRepository,
    HierarchyRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.profile_repository import (
    BRAND_NODE_TYPE,
    BrandProfileRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    BusinessNodeRepository,
)

router = APIRouter(prefix="/api/v1/asset", tags=["asset"])
#: 原 `/ai/*` 绝对路径（`03` §7）。同一个模块两套前缀，注册时都要挂。
ai_router = APIRouter(prefix="/api/v1/ai", tags=["asset"])

#: 品牌档案在引用表里的资源类型
RESOURCE_TYPE_BRAND = "brand"


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------


class BrandView(BaseModel):
    """`AS-01/02`：品牌档案白名单。

    不含 ``workspace_id``/``library_id``/``deleted_at``——品牌是按
    ``brand_id`` 定位的单例资源，前端不需要也不该用这些做路由。
    """

    model_config = ConfigDict(extra="forbid")

    brand_id: str
    node_id: str
    name: str | None
    banned_words: dict[str, list[str]]
    colors: list[Any]
    slogan: str | None
    tone_tags: list[str]
    target_audience: str | None
    banned_words_zh: list[str]
    banned_words_en: list[str]
    brand_colors: list[Any]
    font_spec: str | None
    logo_rules: dict[str, Any]
    auth_channels: list[str]
    industry: str | None
    revision: RevisionInt
    tree_revision: RevisionInt | None
    created_at: datetime
    updated_at: datetime


class BrandUpsertRequest(BaseModel):
    """`AS-01` POST：品牌 upsert。

    ``brand_id`` 就是品牌语义节点的 ``node_id``（DDL 原文：
    「与 business_node.node_id 相同，profile 一对一，不是第二品牌身份」）。
    """

    model_config = ConfigDict(extra="forbid")

    brand_id: str | None = Field(default=None, min_length=1, max_length=150)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    parent_node_id: str | None = Field(default=None, max_length=150)
    expected_tree_revision: RevisionInt | None = None
    banned_words: dict[str, list[str]] | None = None
    colors: list[str] | None = Field(default=None, max_length=12)
    slogan: str | None = Field(default=None, max_length=512)
    tone_tags: list[str] = Field(default_factory=list)
    target_audience: str | None = Field(default=None, max_length=512)
    banned_words_zh: list[str] = Field(default_factory=list)
    banned_words_en: list[str] = Field(default_factory=list)
    brand_colors: list[Any] = Field(default_factory=list)
    font_spec: str | None = None
    logo_rules: dict[str, Any] = Field(default_factory=dict)
    auth_channels: list[str] = Field(default_factory=list)
    industry: str | None = Field(default=None, max_length=128)
    command_id: str | None = Field(default=None, max_length=150)


class BrandRetirementRequest(BaseModel):
    """`AS-03`：退役品牌节点。

    ``reference_disposition`` 是**引用处置确认**——`27` 的显式确认原则：
    有活跃引用时必须让调用方明确说「我要连带退役这些引用」，
    不能服务端替用户决定。
    """

    model_config = ConfigDict(extra="forbid")

    expected_tree_revision: RevisionInt = Field(ge=1)
    reference_disposition: str = Field(
        default="block", pattern="^(block|retire_references)$"
    )
    command_id: str | None = Field(default=None, max_length=150)


class RetirementAccepted(BaseModel):
    """`AS-03`：退役已受理（202），**不代表节点已彻底消失**。"""

    model_config = ConfigDict(extra="forbid")

    brand_id: str
    status: str
    accepted: bool
    note: str


# ---------------------------------------------------------------------------
# AS-01 品牌列表 / 品牌 upsert
# ---------------------------------------------------------------------------


@router.get("/brands", response_model=Page[BrandView])
async def list_brands(
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=50, ge=1, le=200),
) -> Page[BrandView]:
    """`AS-01` GET：本库的品牌列表。

    列表是「档案表 ∩ 品牌节点」：只有 ``asset_brand_profile`` 有行**且**
    ``brand_id`` 指向 ``node_type_code='brand'`` 的节点才算品牌。
    只看档案表会把库根 / 项目写成过档案的节点当成品牌返回（实测库根档案
    的 ``deleted_at`` 一置空就多出一个「库根品牌」），过滤放在
    ``BrandProfileRepository.list_by_library`` 里。

    ``next_cursor is None`` 即到底；游标**不透明，前端不得解析或构造，
    只能原样回传**。

    列表里的 ``tree_revision`` 是 ``None``：树版本属于层级容器（`AS-38`），
    一页品牌共用一个树版本，逐行返回会让人以为每个品牌各有一个版本。
    需要树版本的场景走 `AS-02`/`AS-38`。
    """
    scope = current_scope(request)
    scope.require(Capability.BRAND_PROFILE)
    lib = resolve_library(library_id, scope)

    profiles = BrandProfileRepository()
    async with session_scope(engine_of(request)) as db:
        rows, next_cursor = await profiles.list_by_library(
            db,
            tenant_id=scope.tenant_id,
            library_id=lib,
            cursor=cursor,
            limit=limit,
        )
        await db.commit()

    return Page[BrandView](
        items=[_brand_view(row, None) for row in rows],
        next_cursor=next_cursor,
    )


@ai_router.post("/brands", response_model=BrandView, status_code=201)
async def upsert_brand(
    body: BrandUpsertRequest,
    request: Request,
    response: Response,
    library_id: str | None = Query(default=None, max_length=150),
) -> BrandView:
    """Create node and profile atomically. Updates use the profile revision."""
    from sparkrise.common.db_cas import lock_row
    from sparkrise.common.contracts.errors import ValidationError
    import re
    import unicodedata

    scope = current_scope(request)
    scope.require(Capability.BRAND_PROFILE)
    lib = resolve_library(library_id, scope)
    expected_profile = if_match_optional(request)
    expected_tree = body.expected_tree_revision
    nodes = BusinessNodeRepository()
    name = (body.name or "").strip()
    if not body.brand_id and (not name or not body.parent_node_id or expected_tree is None):
        raise ValidationError(message="新品牌需要名称、父节点和树版本", reason=ReasonCode.VALIDATION_FAILED)
    if body.brand_id and body.parent_node_id:
        raise ValidationError(message="不可通过品牌更新移动节点", reason=ReasonCode.VALIDATION_FAILED)
    if body.colors is not None:
        if any(not re.fullmatch("#[a-fA-F0-9]{6}", c) for c in body.colors):
            raise ValidationError(message="品牌颜色格式无效", reason=ReasonCode.VALIDATION_FAILED)
        body.brand_colors = body.colors
    if body.banned_words is not None:
        if set(body.banned_words) != {"zh", "en"}:
            raise ValidationError(message="禁用词需要 zh 和 en 两组", reason=ReasonCode.VALIDATION_FAILED)
        for lang, values in body.banned_words.items():
            words = list(dict.fromkeys(unicodedata.normalize("NFC", w).strip() for w in values))
            if len(words) > 1000 or any(not w or len(w) > 128 for w in words):
                raise ValidationError(message="禁用词超限", reason=ReasonCode.VALIDATION_FAILED)
            setattr(body, "banned_words_" + lang, words)
    idempotency_key(request, body.command_id)

    profiles = BrandProfileRepository()
    hierarchy = HierarchyRepository()
    async with session_scope(engine_of(request)) as db:
        container = await hierarchy.get_or_create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_of(scope),
            library_id=lib,
        )
        if expected_tree is not None and expected_tree != int(
            container["tree_revision"]
        ):
            raise RevisionMismatchError(
                message="品牌树版本已变化，请刷新后重试",
                reason=ReasonCode.REVISION_CONFLICT,
            )

        selected = request.query_params.get("business_node_id")
        if selected and selected != (body.brand_id or body.parent_node_id):
            raise NotFoundError(message="品牌范围不一致")
        if not body.brand_id:
            parent = await nodes.get(db, tenant_id=scope.tenant_id, library_id=lib,
                                     node_id=body.parent_node_id)
            if not parent or parent["deleted_at"] or parent["node_type_code"] != "company":
                raise NotFoundError(message="品牌父公司不存在")
            body.brand_id = await nodes.create(
                db, tenant_id=scope.tenant_id, workspace_id=workspace_of(scope), library_id=lib,
                node_type_code=BRAND_NODE_TYPE, display_name=name, parent_node_id=body.parent_node_id,
            )
            await ClosureRepository().add_node(
                db, tenant_id=scope.tenant_id, workspace_id=workspace_of(scope), library_id=lib,
                node_id=body.brand_id, parent_node_id=body.parent_node_id, max_depth=int(container["max_depth"]),
            )
        else:
            node = await nodes.get(db, tenant_id=scope.tenant_id, library_id=lib, node_id=body.brand_id)
            if not node or node["deleted_at"]:
                raise NotFoundError(message="品牌节点不存在")
            if node["node_type_code"] != BRAND_NODE_TYPE:
                raise ValidationError(message="品牌档案只能挂在品牌节点上", reason=ReasonCode.VALIDATION_FAILED)
            current = await lock_row(db, table="asset_brand_profile",
                                     scope={"tenant_id": scope.tenant_id, "brand_id": body.brand_id})
            if current and current["library_id"] != lib:
                raise NotFoundError(message="品牌节点不存在")
            if current and current["deleted_at"]:
                raise ConflictError(message="品牌档案已退役，请先恢复")
            if current and int(current["revision"]) != expected_profile:
                raise RevisionMismatchError(message="品牌档案已变化，请刷新", reason=ReasonCode.REVISION_CONFLICT)
            if name and name != node["display_name"]:
                await nodes.update_meta(db, tenant_id=scope.tenant_id, library_id=lib, node_id=body.brand_id,
                                        display_name=name, sort_order=None, expected_revision=int(node["revision"]))
            name = name or str(node["display_name"])
        written = await profiles.upsert(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_of(scope),
            library_id=lib,
            brand_id=body.brand_id,
            slogan=body.slogan,
            tone_tags=body.tone_tags,
            target_audience=body.target_audience,
            # DDL 是对象 {zh:[],en:[]}：中文按子串、英文按词边界匹配，必须分开
            banned_words={
                "zh": body.banned_words_zh,
                "en": body.banned_words_en,
            },
            brand_colors=body.brand_colors,
            font_spec=body.font_spec,
            logo_rules=body.logo_rules,
            auth_channels=body.auth_channels,
            industry=body.industry,
        )
        tree_revision = await hierarchy.bump_tree_revision(
            db,
            tenant_id=scope.tenant_id,
            library_id=lib,
            expected_revision=int(container["revision"]),
        )
        row = await profiles.get(db, tenant_id=scope.tenant_id, brand_id=body.brand_id)
        # 66 §1.2（GAP-01）：品牌档案与「同步到 BrandVault」事件**同一事务**写入。
        # 事务回滚则事件不落（零推送）；提交后由 control 的 OutboxPump 投递
        # 到 sr.asset.brand.sync 任务，由后台串行 POST /ai/brands。
        from sparkrise.modules.asset.application.brand_sync_task import stage_brand_sync

        await stage_brand_sync(db, tenant_id=scope.tenant_id, library_id=lib, brand_id=body.brand_id)
        await OutboxRepository("asset").append(
            db,
            aggregate_type="asset_brand_profile",
            aggregate_id=body.brand_id,
            aggregate_revision=int(written["revision"]),
            event_type="asset.brand.sync",
            payload=task_envelope(
                owner="asset",
                role="parse",
                lane="media",
                tenant_id=scope.tenant_id,
                run_id=f"brand:{body.brand_id}:{int(written['revision'])}",
                workspace_id=workspace_of(scope),
                library_id=lib,
                payload={
                    "tenant_id": scope.tenant_id,
                    "brand_id": body.brand_id,
                    "revision": int(written["revision"]),
                    "library_id": lib,
                },
            ),
            destination="sr.asset.brand.sync",
            tenant_id=scope.tenant_id,
            workspace_id=workspace_of(scope),
            library_id=lib,
            business_node_id=body.brand_id,
        )
        await db.commit()

    if row is None:
        raise NotFoundError(message="品牌档案不存在")
    if not written["created"]:
        response.status_code = 200
    return _brand_view({**row, "display_name": name}, tree_revision)


# ---------------------------------------------------------------------------
# AS-02 品牌详情
# ---------------------------------------------------------------------------


@router.get("/brands/{brand_id}", response_model=BrandView)
async def get_brand(brand_id: str, request: Request) -> BrandView:
    """`AS-02`：读品牌节点 + 档案。

    **跨租户返回 404 不返回 403**：403 等于告诉对方「这个 brand_id 存在」。

    **节点不是 ``brand`` 类型也返回 404**：档案行存在不等于它是品牌。库根 /
    项目被写过档案后（历史缺陷留下脏数据）曾在这里返 200，前端于是把它们
    当成品牌展示。类型真值在 ``asset_business_node.node_type_code``。
    """
    scope = current_scope(request)
    scope.require(Capability.BRAND_PROFILE)
    profiles = BrandProfileRepository()
    nodes = BusinessNodeRepository()
    async with session_scope(engine_of(request)) as db:
        row = await profiles.get(db, tenant_id=scope.tenant_id, brand_id=brand_id)
        node = None
        if row is not None:
            node = await nodes.get(
                db,
                tenant_id=scope.tenant_id,
                library_id=str(row["library_id"]),
                node_id=brand_id,
            )
        await db.commit()
    if (
        row is None
        or row["deleted_at"] is not None
        or node is None
        or str(node["node_type_code"]) != BRAND_NODE_TYPE
    ):
        raise NotFoundError(message="品牌不存在")
    return _brand_view(row, None)


# ---------------------------------------------------------------------------
# AS-03 品牌退役
# ---------------------------------------------------------------------------


@router.post(
    "/brands/{brand_id}/retirement-requests",
    response_model=RetirementAccepted,
    status_code=202,
)
async def request_brand_retirement(
    brand_id: str,
    body: BrandRetirementRequest,
    request: Request,
) -> RetirementAccepted:
    """`AS-03`：退役品牌节点（**不执行旧「解绑素材库」语义**）。

    ## 活跃引用 409

    `03` §2 原文「活跃引用 409」。产物/计划引用着这个品牌时直接退役，
    会让下游出现悬空引用（产物详情里点不到品牌）。
    所以默认 ``reference_disposition=block`` 就是拒绝；
    调用方要连带退役引用，得显式传 ``retire_references``。

    ## 202 而不是 200

    退役要级联处理引用与索引，不在一个请求里做完，
    所以只受理。
    """
    scope = current_scope(request)
    scope.require(Capability.BRAND_PROFILE)
    idempotency_key(request, body.command_id)

    profiles = BrandProfileRepository()
    references = AssetReferenceRepository()
    hierarchy = HierarchyRepository()
    async with session_scope(engine_of(request)) as db:
        row = await profiles.get(db, tenant_id=scope.tenant_id, brand_id=brand_id)
        if row is None or row["deleted_at"] is not None:
            raise NotFoundError(message="品牌不存在")

        container = await hierarchy.get_or_create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_of(scope),
            library_id=str(row["library_id"]),
        )
        if body.expected_tree_revision != int(container["tree_revision"]):
            raise RevisionMismatchError(
                message="品牌树版本已变化，请刷新后重试",
                reason=ReasonCode.REVISION_CONFLICT,
            )

        if await references.has_active_references(
            db,
            tenant_id=scope.tenant_id,
            resource_type=RESOURCE_TYPE_BRAND,
            resource_id=brand_id,
        ) and body.reference_disposition != "retire_references":
            raise ConflictError(
                message="品牌仍被活跃引用；如需连带退役请显式确认",
                reason=ReasonCode.HIER_ACTIVE_REFERENCE,
            )

        await profiles.soft_delete(
            db,
            tenant_id=scope.tenant_id,
            brand_id=brand_id,
            expected_revision=int(row["revision"]),
        )
        await hierarchy.bump_tree_revision(
            db,
            tenant_id=scope.tenant_id,
            library_id=str(row["library_id"]),
            expected_revision=int(container["revision"]),
        )
        await db.commit()

    return RetirementAccepted(
        brand_id=brand_id,
        status="retiring",
        accepted=True,
        note="品牌退役已受理；检索索引清理将在检索服务开通后执行（当前未实际清理索引）",
    )


# ---------------------------------------------------------------------------
# 行 → 视图
# ---------------------------------------------------------------------------


def _brand_view(row: dict[str, Any], tree_revision: int | None) -> BrandView:
    """仓储行 → 白名单视图。``banned_words`` 是 ``{zh,en}`` 对象。

    五个字段在 DDL 里都是 ``JSON`` 列：裸 SQL 查询下驱动返回字符串，
    ``dict("...")`` 直接抛 ``ValueError``，``[str(x) for x in "..."]`` 会静默
    变成字符列表（``['{', '"', 'z'...]``）。所以一律经 ``json_dict`` /
    ``json_list`` 解码，**不能**靠 ``or {}`` / ``or []`` 兜底。
    """
    raw_banned = row.get("banned_words")
    banned = json_dict(raw_banned, column="asset_brand_profile.banned_words")
    if not banned:
        # 历史数据若写成数组，按中文处理，不让整个详情接口炸掉
        legacy = json_list(
            raw_banned, column="asset_brand_profile.banned_words"
        )
        if legacy:
            banned = {"zh": [str(x) for x in legacy], "en": []}
    return BrandView(
        brand_id=str(row["brand_id"]),
        node_id=str(row["brand_id"]),
        name=row.get("display_name"),
        banned_words={"zh": banned.get("zh", []), "en": banned.get("en", [])},
        colors=json_list(row.get("brand_colors"), column="asset_brand_profile.brand_colors"),
        slogan=row.get("slogan"),
        tone_tags=[
            str(t)
            for t in json_list(
                row.get("tone_tags"), column="asset_brand_profile.tone_tags"
            )
        ],
        target_audience=row.get("target_audience"),
        banned_words_zh=[
            str(w) for w in json_list(banned.get("zh") or [], column="banned_words.zh")
        ],
        banned_words_en=[
            str(w) for w in json_list(banned.get("en") or [], column="banned_words.en")
        ],
        brand_colors=json_list(
            row.get("brand_colors"), column="asset_brand_profile.brand_colors"
        ),
        font_spec=row.get("font_spec"),
        logo_rules=json_dict(
            row.get("logo_rules"), column="asset_brand_profile.logo_rules"
        ),
        auth_channels=[
            str(c)
            for c in json_list(
                row.get("auth_channels"), column="asset_brand_profile.auth_channels"
            )
        ],
        industry=row.get("industry"),
        revision=int(row["revision"]),
        tree_revision=tree_revision,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )
