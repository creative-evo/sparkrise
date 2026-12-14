"""素材路由（`AS-10` / `AS-11` / `AS-13` / `AS-14` / `AS-39` / `AS-40`）。

| ID | 方法/路径 | 实现 |
| --- | --- | --- |
| AS-10 | ``GET /api/v1/asset/assets/{asset_id}`` | ✅ |
| AS-10 | ``PATCH /api/v1/asset/assets/{asset_id}`` | ⚠️ 503（仓储缺 ``update_metadata``） |
| AS-11 | ``GET /api/v1/asset/assets`` | ✅ |
| AS-12 | ``POST /api/v1/asset/assets/{asset_id}/versions`` | ⚠️ 503（缺 upload-intent 就绪校验） |
| AS-13 | ``POST /api/v1/asset/assets/{asset_id}/deletion-requests`` | ✅ |
| AS-14 | ``GET /api/v1/asset/recycle-bin`` | ✅ |
| AS-39 | ``GET /api/v1/asset/assets/{asset_id}/versions`` | ✅ |
| AS-40 | ``POST /api/v1/asset/assets`` | ✅ |

## 为什么还要一条 `AS-40`（创建主档）

`AS-12` 只给**已存在**的素材登记版本，`asset_id` 的诞生点原本没有接口：
`AS-08` 建 intent → 直传 → `AS-09` 转 active 之后就断了，素材库永远是空的。
`AS-40` 补的就是这一环，文件事实全部取自 `AS-09` 落下的清单。

## 列表为什么都返回 ``Page{items, next_cursor}``

`31` §1 统一形状：``data={items, next_cursor}``，``total`` 只在有独立真实
统计时才给（没有就省略，不填当前页长度）。**不另给 ``has_more``**：
``next_cursor is None`` 就是「没有下一页」，两个字段表达同一件事迟早对不上
（论证见 `shared.Page` 的 docstring）。游标不透明，前端只能原样回传。

## 软删为什么不直接删版本

`26` §2.3：版本是不可变载荷，可能被产物引用持有。
主档一删就把版本也清了，产物详情里引用的版本会凭空消失。
所以只置主档 ``deleted_at``，版本留在库里等保留期结束。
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
    ValidationError,
)
from sparkrise.common.db import session_scope
from sparkrise.modules.asset.api.routes.shared import (
    Page,
    current_scope,
    engine_of,
    idempotency_key,
    if_match_revision,
    resolve_library,
)
from sparkrise.modules.asset.infrastructure.persistence.artifact_repository import (
    AssetReferenceRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.category_repository import (
    CategoryRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.hierarchy_repository import (
    ClosureRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    AssetRepository,
    AssetVersionRepository,
    BusinessNodeRepository,
    ObjectManifestRepository,
)

router = APIRouter(prefix="/api/v1/asset", tags=["asset"])

#: 素材在引用表里的资源类型
RESOURCE_TYPE_ASSET = "asset"


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------


class AssetView(BaseModel):
    """`AS-10`：素材逻辑元数据白名单。

    ``sha256`` 以 hex 暴露：原始值是 ``BINARY(32)``，
    直接序列化会变成不可读的二进制，前端也拿不到可比对的字符串。
    不含 ``deleted_at``——回收站走 `AS-14`，详情里出现已删对象只会困惑。
    """

    model_config = ConfigDict(extra="forbid")

    asset_id: str
    library_id: str
    business_node_id: str
    category_id: str | None
    asset_type: str
    file_key: str
    sha256_hex: str
    size_bytes: int
    duration_sec: float
    status: str
    version: int
    uploader: str
    rights_status: str
    tags: list[str]
    ai_tags: list[str]
    license: str | None
    auth_expire: datetime | None
    channels: list[str]
    commercial: bool
    angles_3d: list[str]
    project_tags: list[str]
    degraded: bool
    error_code: str | None
    current_version_id: str | None
    revision: int
    created_at: datetime
    updated_at: datetime


class AssetVersionView(BaseModel):
    """`AS-39`：不可变版本的安全元数据（预览仍需 `AS-27` 重新授权）。"""

    model_config = ConfigDict(extra="forbid")

    version_id: str
    asset_id: str
    version_no: int
    file_key: str
    sha256_hex: str
    size_bytes: int
    mime: str
    operator: str
    note: str | None
    source_revision: int
    revision: int
    created_at: datetime


class AssetPatchRequest(BaseModel):
    """`AS-10` PATCH：标签 / 项目标签 / 分类 / 授权到期。

    ``project_tags`` 是**项目标签分类ID列表**（`db/ddl-DB-02.sql:637`
    ``JSON NOT NULL``，与 ``tags``/``channels`` 一样是「字符串数组」列）。
    原实现漏了这一列，导致 `/assets` 的标签勾选发上来直接 422
    （台账 `UE-asset-02`）——前端已按最终契约发送，这里补上。

    清空只能写 ``[]`` 不能写 ``NULL``（``JSON NOT NULL``）；仓储
    ``update_metadata`` 对 JSON 列统一做 ``json.dumps([] if None else v)``。
    """

    model_config = ConfigDict(extra="forbid")

    category_id: str | None = Field(default=None, max_length=150)
    tags: list[str] | None = None
    license: str | None = Field(default=None, max_length=255)
    auth_expire: datetime | None = None
    channels: list[str] | None = None
    project_tags: list[str] | None = None


class AssetVersionCreateRequest(BaseModel):
    """`AS-12` POST：登记不可变版本。

    ``upload_intent_id`` 必须是**已由服务端校验 ready** 的上传意图——
    不信客户端报的 sha256/长度，那等于让客户端自己说「我传好了」。
    """

    model_config = ConfigDict(extra="forbid")

    upload_intent_id: str = Field(min_length=1, max_length=150)
    note: str | None = Field(default=None, max_length=1000)
    command_id: str | None = Field(default=None, max_length=150)


class AssetCreateRequest(BaseModel):
    """`AS-40` POST：首次登记素材主档（``asset_id`` 的诞生点）。

    ## 为什么没有 ``file_key`` / ``sha256`` / ``size_bytes``

    这三件事 `AS-08`/`AS-09` 已经由服务端写进清单了（大小与 hash 还经过
    对象元数据比对）。让客户端在建主档时再报一遍，等于把「我传了什么」
    的裁定权交回上传方——填个别的 hash 就能让指纹去重与审计全部失效。
    这里只给 ``upload_intent_id``，其余一律从清单取。

    ## 为什么没有 ``tenant_id`` / ``library_id``

    范围取自 ``request.state.auth``；库取自清单（intent 是在哪个库申请的，
    素材就落在哪个库）。两者都不能由 body 指定。

    ``license`` 与 `AS-10` PATCH 同一个列、同一种写法（文本投影，不是对象）。
    """

    model_config = ConfigDict(extra="forbid")

    #: **已完成 `AS-09` 的 upload intent**（服务端校验 ``status='active'``）
    upload_intent_id: str = Field(min_length=1, max_length=150)
    #: 素材类型
    asset_type: str = Field(min_length=1, max_length=64)
    #: 业务节点（素材挂在哪；必须属于同一个库）
    business_node_id: str = Field(min_length=1, max_length=150)
    category_id: str | None = Field(default=None, max_length=150)
    tags: list[str] = Field(default_factory=list)
    license: str | None = Field(default=None, max_length=255)
    auth_expire: datetime | None = None
    channels: list[str] = Field(default_factory=list)
    #: 幂等键（也接受 ``Idempotency-Key`` 头）
    command_id: str = Field(min_length=1, max_length=150)


class AssetDeletionRequest(BaseModel):
    """`AS-13`：软删 / 彻底删除（清理意图） / 恢复。

    ``confirm`` 是高风险动作的**显式确认**：彻底删除不可恢复，
    不能因为客户端调错了 mode 就被执行。

    ``restore`` 是 `03` §2 AS-13 原文「软删/恢复/物理清理意图」里的
    「恢复」——回收站里没有它，删掉的素材就只能等 GC。
    """

    model_config = ConfigDict(extra="forbid")

    mode: str = Field(default="soft", pattern="^(soft|purge|restore)$")
    confirm: bool = False
    expected_revision: int | None = Field(default=None, ge=1)
    command_id: str | None = Field(default=None, max_length=150)
    #: **仅** ``mode='restore'`` 有意义：恢复后归属的 ``project`` 节点。
    #: 其余 mode 忽略。软删不冻结原归属，恢复回库根会让「项目素材数」对不上，
    #: 所以恢复必须重新指定（见 ``request_asset_deletion`` 的说明）。
    business_node_id: str | None = Field(default=None, max_length=150)


class AssetDeletedView(BaseModel):
    """`AS-13`：软删结果。"""

    model_config = ConfigDict(extra="forbid")

    asset_id: str
    status: str
    accepted: bool
    note: str


# ---------------------------------------------------------------------------
# AS-40 创建素材主档
# ---------------------------------------------------------------------------


@router.post("/assets", response_model=AssetView, status_code=201)
async def create_asset(
    body: AssetCreateRequest, request: Request, response: Response
) -> AssetView:
    """`AS-40` POST：首次登记素材主档（201；同 intent 重放 **200 原档**）。

    ## 幂等：同一个 ``upload_intent_id`` 只诞生一个 ``asset_id``

    按清单里的 ``file_key`` 查重（一个 intent 一个对象键，见
    ``AssetRepository.find_by_file_key`` 的说明）。客户端超时重发很常见，
    每次重发都建一条会让一个文件凭空多出几条素材记录，
    列表里出现 N 份同名副本，删起来还得逐条判断。

    ## 文件事实全部取自清单

    ``file_key`` / ``sha256`` / ``size_bytes`` 来自 `AS-09` 写下的清单行，
    请求体里**根本没有**这三个字段（客户端不能自报，见 ``AssetCreateRequest``）。

    ## 清单必须已 ready

    前置条件与 `AS-12` 一致：``status='active'``。拿 pending 清单建主档会产出
    「素材指向还没传完的对象」，之后所有读都会 404，且很难判断哪一环坏的。

    ## 不隐式解析

    `03` AS-40 原文「不隐式解析」：建主档**不触发**解析任务。解析必须由
    客户端显式走 `AS-16`（``POST /ai/assets/ingest``）接单——否则每次上传
    都自动烧一次模型调用，而用户可能只是想先把文件放进来。
    版本也同理，由 `AS-12` 显式登记，这里不顺手建 v1。

    ## 状态是 ``pending``

    ``asset_asset.status`` 的 DDL 默认值就是 ``pending``：传上来了 ≠ 可用。
    要等解析/合规走完才有资格变 ``ready``。

    ## 为什么新建素材的 ``revision`` 可能是 2 而不是 1

    ``AssetRepository.create()`` 只写必填列，可选的 tags/license/channels 走
    ``update_metadata`` 白名单通道（避免为可选字段改既有签名）。
    因此「带可选元数据的新建」会经历 创建 → 更新 两次修订，``revision`` 从 1 变 2。

    **这不影响前端**：响应返回的是库里那一行，``revision`` 即当前真实值，
    拿它做 ``If-Match`` 是正确的。不要「为了 revision=1」去猜初始值。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    idempotency_key(request, body.command_id)

    manifests = ObjectManifestRepository()
    repo = AssetRepository()
    nodes = BusinessNodeRepository()
    categories = CategoryRepository()

    async with session_scope(engine_of(request)) as db:
        manifest = await manifests.get(
            db, tenant_id=scope.tenant_id, object_id=body.upload_intent_id
        )
        if manifest is None:
            await db.commit()
            raise NotFoundError(message="上传意图不存在")
        if manifest["status"] != "active":
            await db.commit()
            raise ValidationError(
                message=f"上传意图尚未完成（AS-09 未通过，当前 {manifest['status']}）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        # 库与工作区都跟清单走：intent 在哪申请，素材就落在哪，
        # 不让「会话中途切了工作区/素材库」把同一个对象挂到第二个地方。
        library_id = str(manifest["library_id"])
        file_key = str(manifest["object_key"])
        sha256 = bytes.fromhex(str(manifest["sha256_hex"]))

        existing = await repo.find_by_file_key(
            db, tenant_id=scope.tenant_id, library_id=library_id, file_key=file_key
        )
        if existing is not None:
            await db.commit()
            response.status_code = 200  # 幂等命中：原档，不是新建
            return _asset_view(existing)

        node = await nodes.get(
            db,
            tenant_id=scope.tenant_id,
            library_id=library_id,
            node_id=body.business_node_id,
        )
        if node is None or node["deleted_at"] is not None:
            await db.commit()
            raise NotFoundError(message="业务节点不存在于该素材库")

        if body.category_id is not None and await categories.get(
            db,
            tenant_id=scope.tenant_id,
            library_id=library_id,
            category_id=body.category_id,
        ) is None:
            await db.commit()
            raise NotFoundError(message="分类不存在于该素材库")

        same = await repo.find_same_content(
            db,
            tenant_id=scope.tenant_id,
            library_id=library_id,
            business_node_id=body.business_node_id,
            sha256=sha256,
        )
        if same is not None:
            await db.commit()
            raise ConflictError(
                message="该节点下已存在相同内容的素材",
                reason=ReasonCode.UNIQUE_CONFLICT,
            )

        created = await repo.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=str(manifest["workspace_id"]),
            library_id=library_id,
            asset_type=body.asset_type,
            file_key=file_key,
            sha256=sha256,
            uploader=scope.account_id,
            business_node_id=body.business_node_id,
            size_bytes=int(manifest["size_bytes"] or 0),
            category_id=body.category_id,
        )

        # 可选的元数据复用 `AS-10` 的白名单通道（不重写 INSERT）：
        # 空值不写，免得刚建好的行白涨一次 revision。
        metadata = {
            "tags": body.tags,
            "license": body.license,
            "auth_expire": body.auth_expire,
            "channels": body.channels,
        }
        metadata = {k: v for k, v in metadata.items() if v not in (None, [], "")}
        if metadata:
            await repo.update_metadata(
                db,
                tenant_id=scope.tenant_id,
                asset_id=created.asset_id,
                expected_revision=created.revision,
                fields=metadata,
            )

        stored = await repo.get(db, tenant_id=scope.tenant_id, asset_id=created.asset_id)
        await db.commit()

    if stored is None:  # 同事务内刚插入又查不到：只可能是被并发删了
        raise NotFoundError(message="素材不存在")
    return _asset_view(stored)


# ---------------------------------------------------------------------------
# AS-11 素材列表
# ---------------------------------------------------------------------------


@router.get("/assets", response_model=Page[AssetView])
async def list_assets(
    request: Request,
    cursor: str | None = Query(default=None, max_length=512),
    library_id: str | None = Query(default=None, max_length=150),
    asset_type: str | None = Query(default=None, max_length=64),
    status: str | None = Query(default=None, max_length=32),
    tag: str | None = Query(default=None, max_length=128),
    category_id: str | None = Query(default=None, max_length=150),
    business_node_id: str | None = Query(default=None, max_length=150),
    limit: int = Query(default=50, ge=1, le=200),
) -> Page[AssetView]:
    """`AS-11` GET：按类型/状态/标签/分类/业务节点过滤素材。

    **过滤下推到 SQL**（``list_by_library_filtered_page``），不在内存做：
    先取一页再过滤时，某页恰好全被滤掉会返回「空数组 + 非空
    ``next_cursor``」，前端看到空数组就停止翻页，后面的匹配素材永远
    看不到——静默丢数据，且没有任何信号能察觉。

    ``business_node_id`` 覆盖**该节点及其子树**（点业务树的父节点要能看到
    整棵子树下的素材），子树由闭包表展开；闭包表缺行时至少含节点本身，
    不会因为派生数据不全就把结果过滤成空。

    排序 / 游标是 ``created_at DESC, asset_id DESC``，``next_cursor`` 取自
    **本页最后一行**（过滤已在 SQL 完成，页内每一行都匹配）；
    ``next_cursor is None`` 即到底（不另给 ``has_more``）。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)
    repo = AssetRepository()
    async with session_scope(engine_of(request)) as db:
        node_ids = await _subtree_node_ids(
            db, tenant_id=scope.tenant_id, library_id=lib, node_id=business_node_id
        )
        items, next_cursor = await repo.list_by_library_filtered_page(
            db,
            tenant_id=scope.tenant_id,
            library_id=lib,
            cursor=cursor,
            limit=limit,
            asset_type=asset_type,
            status=status,
            tag=tag,
            category_id=category_id,
            business_node_ids=node_ids,
        )
        await db.commit()
    return Page[AssetView](
        items=[_asset_view(a) for a in items], next_cursor=next_cursor
    )


# ---------------------------------------------------------------------------
# AS-10 素材详情 / 元数据更新
# ---------------------------------------------------------------------------


@router.get("/assets/{asset_id}", response_model=AssetView)
async def get_asset(asset_id: str, request: Request) -> AssetView:
    """`AS-10` GET：素材逻辑元数据。**不接受 analysis**。

    解析详情属于 AI 侧（原 `AI-05`），这里返回会让「素材权限」
    和「AI 结果权限」混在一起——两者的授权范围不同。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    repo = AssetRepository()
    async with session_scope(engine_of(request)) as db:
        asset = await repo.get(db, tenant_id=scope.tenant_id, asset_id=asset_id)
        await db.commit()
    if asset is None or asset.deleted_at is not None:
        raise NotFoundError(message="素材不存在")
    return _asset_view(asset)


@router.patch("/assets/{asset_id}", response_model=AssetView)
async def patch_asset(
    asset_id: str, body: AssetPatchRequest, request: Request
) -> AssetView:
    """`AS-10` PATCH：改标签/分类/授权到期（``If-Match`` 必带）。

    ## 「没传」和「传了 null」不是一回事

    ``category_id=None`` 既可能是「不动分类」，也可能是「把分类清掉」。
    两者靠 ``body.model_fields_set`` 区分：只有真正出现在请求体里的键
    才进 UPDATE。把没传的字段也一起写，会把用户只想改标签的一次操作
    变成「顺带清空分类和授权到期」。

    ## 分类必须属于同一素材库

    ``asset_asset.category_id`` 的外键是 ``(tenant, library, category_id)``：
    传别家库的分类会撞外键报 500，那种错对调用方毫无意义。
    先按本库查一次，不匹配就 400。

    ## 不重插主档

    仓储只做原地 ``UPDATE``（``update_metadata``）。已登记版本的
    ``source_revision`` 指向主档修订历史，重插会让这些版本全部变孤儿。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    expected_revision = if_match_revision(request)

    changes = {name: getattr(body, name) for name in body.model_fields_set}
    if not changes:
        raise ValidationError(
            message="没有要更新的字段", reason=ReasonCode.VALIDATION_FAILED
        )

    repo = AssetRepository()
    categories = CategoryRepository()
    async with session_scope(engine_of(request)) as db:
        asset = await repo.get(db, tenant_id=scope.tenant_id, asset_id=asset_id)
        if asset is None or asset.deleted_at is not None:
            await db.commit()
            raise NotFoundError(message="素材不存在")

        new_category = changes.get("category_id")
        if new_category is not None and await categories.get(
            db,
            tenant_id=scope.tenant_id,
            library_id=asset.library_id,
            category_id=str(new_category),
        ) is None:
            await db.commit()
            raise NotFoundError(message="分类不存在于该素材库")

        await repo.update_metadata(
            db,
            tenant_id=scope.tenant_id,
            asset_id=asset_id,
            expected_revision=expected_revision,
            fields=changes,
        )
        updated = await repo.get(db, tenant_id=scope.tenant_id, asset_id=asset_id)
        await db.commit()

    if updated is None:
        raise NotFoundError(message="素材不存在")
    return _asset_view(updated)


# ---------------------------------------------------------------------------
# AS-12 登记新版本
# ---------------------------------------------------------------------------


@router.post(
    "/assets/{asset_id}/versions", response_model=AssetVersionView, status_code=201
)
async def create_asset_version(
    asset_id: str,
    body: AssetVersionCreateRequest,
    request: Request,
    response: Response,
) -> AssetVersionView:
    """`AS-12` POST：登记不可变版本（201；幂等命中 **200 原绑定**）。

    ## 前置条件：上传意图必须已 ready

    ``upload_intent_id`` 是 `AS-08`/`AS-09` 走完的 ``object_id``，清单状态必须是
    ``active``。跳过这一步直接建版本会产出「版本指向不存在/未传完的对象」的脏数据——
    之后所有读取都会 404，且很难判断是哪一环坏的。

    ## 幂等：同一对象重复登记返回原绑定

    客户端超时重发很常见。若每次重发都建一个新版本，
    一个素材会凭空多出几个内容完全相同的版本，版本号还都不可回收。
    所以先按 ``object_id`` 找已有版本：找到就返回它（200），不新建。

    ## 不覆盖旧对象

    `26` §2.3：版本是不可变载荷。这里只插一行新版本 + 回填
    ``current_version_id`` 指针，旧版本行一个字节都不改。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    idempotency_key(request, body.command_id)

    manifests = ObjectManifestRepository()
    assets_repo = AssetRepository()
    versions = AssetVersionRepository()
    async with session_scope(engine_of(request)) as db:
        asset = await assets_repo.get(
            db, tenant_id=scope.tenant_id, asset_id=asset_id
        )
        if asset is None or asset.deleted_at is not None:
            await db.commit()
            raise NotFoundError(message="素材不存在")

        manifest = await manifests.get(
            db, tenant_id=scope.tenant_id, object_id=body.upload_intent_id
        )
        if manifest is None:
            await db.commit()
            raise NotFoundError(message="上传意图不存在")
        if manifest["status"] != "active":
            await db.commit()
            raise ValidationError(
                message=f"上传意图尚未完成（当前 {manifest['status']}）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        existing = await versions.list_for_asset(
            db, tenant_id=scope.tenant_id, asset_id=asset_id
        )
        bound = next(
            (v for v in existing if v.object_id == body.upload_intent_id), None
        )
        if bound is not None:
            await db.commit()
            response.status_code = 200  # 幂等命中：原绑定，不是新建
            return _version_view(bound)

        created = await versions.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=asset.workspace_id,
            library_id=asset.library_id,
            asset_id=asset_id,
            file_key=str(manifest["object_key"]),
            sha256=bytes.fromhex(str(manifest["sha256_hex"])),
            operator=scope.account_id,
            object_id=body.upload_intent_id,
            mime=str(manifest["mime"]),
            business_node_id=asset.business_node_id,
            size_bytes=int(manifest["size_bytes"] or 0),
            note=body.note,
        )
        # 指针后置（26 §2.3）：版本行插好再回填当前版本
        await assets_repo.set_current_version(
            db,
            tenant_id=scope.tenant_id,
            asset_id=asset_id,
            version_id=created.version_id,
            expected_revision=asset.revision,
        )
        await db.commit()

    return _version_view(created)


# ---------------------------------------------------------------------------
# AS-13 删除申请
# ---------------------------------------------------------------------------


@router.post("/assets/{asset_id}/deletion-requests", response_model=AssetDeletedView)
async def request_asset_deletion(
    asset_id: str, body: AssetDeletionRequest, request: Request
) -> AssetDeletedView:
    """`AS-13`：软删 / 彻底删除（清理意图） / 从回收站恢复。

    ## 三种 mode 各自的前置状态（`UE-asset-04`）

    | mode | 未软删（``deleted_at IS NULL``） | 已软删（在回收站里） |
    | --- | --- | --- |
    | ``soft`` | 软删 200 | 409（已在回收站） |
    | ``purge`` | **先软删，再标清理** 200 | **直接标清理** 200 |
    | ``restore`` | 409（不在回收站） | 恢复 200 |

    ``purge`` 必须能吃下「已软删」的行：回收站（`AS-14`）列出的**全是**
    ``deleted_at IS NOT NULL`` 的素材，如果 purge 一律对它们回
    「素材不存在」，「回收站 → 彻底删除」这条唯一合理的使用路径就 100% 失败。

    ## 活跃引用 409

    素材被产物/计划引用时删掉，产物里那张图就变成裂图。
    先查 ``asset_asset_reference`` 的 active 记录，有就直接拒。

    ## ``purge`` 是「清理意图」，不是同步物理删除

    `03` §2 的 AS-13 原文是「软删/恢复/**物理清理意图**」，AS-14 是
    「恢复窗口与物理 GC **分别配置**」——所以 purge 不做同步物理删除
    （对象存储与向量索引的删除要走运维 GC）。但它必须**落地成可观察的
    状态变化**，不能只换个 response 文案：

    把该素材所有版本指向的 ``asset_object_manifest`` 行改成
    ``status='deleting'``，GC 按这个状态就能捞到待清理对象。
    ``status`` 列是 ``VARCHAR(24)``（`db/ddl-DB-02.sql:444`）不是 ENUM，
    所以 ``deleting`` 是**本接口新引入的取值约定**——不是既有枚举里的
    值。选它是因为语义直白（正在删），且 ``status`` 已是受控业务状态列，
    新增取值不需要改 DDL。**下游 GC 必须认这个值**，否则标记无人消费。

    不发 outbox 事件——``CeleryTransport`` 只接受
    ``all_task_names()`` 里的任务名，asset 没有清理任务，发了就是
    ``UnroutableDestination`` → dead letter（项目已踩过的坑）。

    ## ``purge`` / ``restore`` 都需要显式确认

    ``purge`` 不可恢复、``restore`` 会把素材放回在用列表。
    ``confirm=true`` 只对 ``purge`` 强制（保持既有契约，避免把
    「危险意图」写进普通删除请求），``restore`` 由前端二次确认 + CAS 兜底。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    idempotency_key(request, body.command_id)

    repo = AssetRepository()
    references = AssetReferenceRepository()
    nodes = BusinessNodeRepository()
    cleanup_count = 0
    async with session_scope(engine_of(request)) as db:
        asset = await repo.get(db, tenant_id=scope.tenant_id, asset_id=asset_id)
        # 只判「不存在」。已软删的行**必须**能走到下面三种分支：
        # 否则回收站的 purge/restore 全部 404（`UE-asset-04` 的根因）
        if asset is None:
            raise NotFoundError(message="素材不存在")

        already_deleted = asset.deleted_at is not None

        if body.expected_revision is not None and body.expected_revision != asset.revision:
            raise RevisionMismatchError(
                message="素材已被修改，请刷新后重试",
                reason=ReasonCode.REVISION_CONFLICT,
            )
        expected = (
            body.expected_revision
            if body.expected_revision is not None
            else asset.revision
        )

        # ---- restore：只能作用在回收站里的行 ----
        if body.mode == "restore":
            if not already_deleted:
                # 静默成功会顺手把 status 从 pending 改成 ready（见仓储 docstring），
                # 等于用恢复接口篡改在用素材
                raise ConflictError(
                    message="素材不在回收站，无需恢复",
                    reason=ReasonCode.REVISION_CONFLICT,
                )
            # 恢复**必须**重新指定归属项目：软删不冻结原归属，恢复是原地 UPDATE，
            # 不指定就会回到软删前的位置（挂在库根上的就永远回库根），于是
            # 「项目里素材数」又对不上——这正是本卡要根除的现象。
            if body.business_node_id is None:
                raise ValidationError(
                    message="恢复素材需要指定归属项目（business_node_id）",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            node = await nodes.get(
                db,
                tenant_id=scope.tenant_id,
                library_id=asset.library_id,
                node_id=body.business_node_id,
            )
            # 与上传（AS-10）同一口径：不存在与已删都算「不在这个库里」，
            # 否则会往一个用户已经看不见的节点里塞素材。
            if node is None or node["deleted_at"] is not None:
                raise NotFoundError(message="归属项目不存在于该素材库")
            if str(node["node_type_code"]) != "project":
                raise ValidationError(
                    message=(
                        "只能恢复到 project 节点"
                        f"（当前是 {node['node_type_code']}）"
                    ),
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            duplicates = await repo.count_live_duplicates_on_restore(
                db,
                tenant_id=scope.tenant_id,
                library_id=asset.library_id,
                business_node_id=body.business_node_id,
                sha256=asset.sha256,
                asset_id=asset_id,
            )
            if duplicates:
                # 唯一键已挡住新的重复写入，这里命中说明是历史/手工数据。
                # 给 409 + 人话，不让用户面对两条一样的素材却拿不到解释
                raise ConflictError(
                    message="该项目下已存在相同内容的素材，恢复会重复，请先处理那条记录",
                    reason=ReasonCode.UNIQUE_CONFLICT,
                )
            await repo.restore(
                db,
                tenant_id=scope.tenant_id,
                asset_id=asset_id,
                expected_revision=expected,
                business_node_id=body.business_node_id,
            )
            await db.commit()
            return AssetDeletedView(
                asset_id=asset_id,
                status="restored",
                accepted=False,
                note="已恢复到素材列表（状态重置为 ready）",
            )

        # ---- soft / purge：先查活跃引用（清理已删素材同样要查） ----
        if await references.has_active_references(
            db,
            tenant_id=scope.tenant_id,
            resource_type=RESOURCE_TYPE_ASSET,
            resource_id=asset_id,
        ):
            raise ConflictError(
                message="素材仍被活跃引用，不能删除",
                reason=ReasonCode.HIER_ACTIVE_REFERENCE,
            )

        if body.mode == "purge" and not body.confirm:
            raise ValidationError(
                message="彻底删除需要显式确认（confirm=true）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        if body.mode == "soft" and already_deleted:
            # 已在回收站：再次 soft 是客户端状态过期，不是「删成功了」
            raise ConflictError(
                message="素材已在回收站，无需重复删除",
                reason=ReasonCode.REVISION_CONFLICT,
            )

        if not already_deleted:
            await repo.soft_delete(
                db,
                tenant_id=scope.tenant_id,
                asset_id=asset_id,
                expected_revision=expected,
            )

        if body.mode == "purge":
            # 已软删 → 直接标清理；未软删 → 上面刚软删完也标清理
            cleanup_count = await repo.mark_objects_for_cleanup(
                db, tenant_id=scope.tenant_id, asset_id=asset_id
            )
        await db.commit()

    if body.mode == "purge":
        # 如实说清楚「做了什么、还剩什么」：不承诺没有代码兑现的异步物理删除
        detail = (
            f"已标记为彻底删除，{cleanup_count} 个对象进入待清理（status=deleting）"
            if cleanup_count
            else "已标记为彻底删除；该素材没有已登记的对象版本，无需清理对象"
        )
        return AssetDeletedView(
            asset_id=asset_id,
            status="cleanup_requested",
            accepted=True,
            note=f"{detail}；对象清理由运维 GC 按保留期执行",
        )
    return AssetDeletedView(
        asset_id=asset_id,
        status="deleted",
        accepted=False,
        note="已软删，可在回收站恢复或彻底删除",
    )


# ---------------------------------------------------------------------------
# AS-14 回收站
# ---------------------------------------------------------------------------


@router.get("/recycle-bin", response_model=Page[AssetView])
async def list_recycle_bin(
    request: Request,
    cursor: str | None = Query(default=None, max_length=512),
    library_id: str | None = Query(default=None, max_length=150),
    asset_type: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=50, ge=1, le=200),
) -> Page[AssetView]:
    """`AS-14` GET：软删资源（恢复窗口与物理 GC 分别配置）。

    ``asset_type`` 与列表页同样**下推到 SQL**（``deleted_only=True``）：
    回收站里也可以只看某一类，内存过滤仍会「空页 + 有游标 → 前端停翻页」。

    ``next_cursor is None`` 即到底：回收站里「取满一页」不等于「到底了」，
    否则用户会以为删掉的东西只有这些。

    **恢复窗口与物理 GC 是两套配置**（`03` §2）：这里只列软删的行，
    过期未恢复的对象清理由运维按保留期执行——不在这个接口里做，
    否则「打开回收站」会变成删除操作。

    ``purge``（`AS-13`）会把对象清单标成 ``status='deleting'`` 作为清理意图，
    但**本仓还没有消费它的清理 job**（`UE-asset-04`）：物理删除要等运维侧
    接通，别把这里当成「回收站里已经删干净了」。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)
    repo = AssetRepository()
    async with session_scope(engine_of(request)) as db:
        items, next_cursor = await repo.list_by_library_filtered_page(
            db,
            tenant_id=scope.tenant_id,
            library_id=lib,
            cursor=cursor,
            limit=limit,
            asset_type=asset_type,
            deleted_only=True,
        )
        await db.commit()
    return Page[AssetView](
        items=[_asset_view(a) for a in items], next_cursor=next_cursor
    )


# ---------------------------------------------------------------------------
# AS-39 版本列表
# ---------------------------------------------------------------------------


@router.get("/assets/{asset_id}/versions", response_model=Page[AssetVersionView])
async def list_asset_versions(
    asset_id: str,
    request: Request,
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=50, ge=1, le=200),
) -> Page[AssetVersionView]:
    """`AS-39` GET：不可变版本列表（**当前授权 asset** 才能看）。

    先按 ``tenant_id`` 查主档确认在范围内，再列版本——
    直接按 ``asset_id`` 列版本会泄露别家租户的版本元数据。

    返回 ``Page{items, next_cursor}`` 而不是裸数组：`03` §2 要求游标分页，
    裸数组让长版本链只能一次全取。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    assets = AssetRepository()
    versions = AssetVersionRepository()
    async with session_scope(engine_of(request)) as db:
        asset = await assets.get(db, tenant_id=scope.tenant_id, asset_id=asset_id)
        if asset is None:
            await db.commit()
            raise NotFoundError(message="素材不存在")
        rows, next_cursor = await versions.list_for_asset_page(
            db,
            tenant_id=scope.tenant_id,
            asset_id=asset_id,
            cursor=cursor,
            limit=limit,
        )
        await db.commit()
    return Page[AssetVersionView](
        items=[_version_view(v) for v in rows], next_cursor=next_cursor
    )


# ---------------------------------------------------------------------------
# 实体 → 视图
# ---------------------------------------------------------------------------


async def _subtree_node_ids(
    db: Any,
    *,
    tenant_id: str,
    library_id: str,
    node_id: str | None,
) -> list[str] | None:
    """``business_node_id`` → 「该节点 + 其子树节点」的 id 列表。

    ``None`` 表示不按节点过滤（连条件都不加）。

    ## 为什么总会把节点自己放进去

    ``asset_business_node_closure`` 是**派生数据**：历史节点可能没写
    ``(X,X,0)`` 自引用行，``descendants`` 就查不到 X 自己。只信闭包表会让
    「点了一个明明有素材的节点 → 空列表」，与这次要修的静默丢数据同一类。

    ## 已知上限（待补，不是已修好）

    ``ClosureRepository.descendants`` 默认只取 500 个节点（单库 ``max_nodes``
    上限 10000）。子树超过 500 个节点时这里会**少取后代**，等于按节点过滤时
    漏掉一部分素材——同一类静默丢数据。正确做法是把 ``IN (...)`` 换成
    「闭包表子查询 + UNION 节点自身」，让截断交给 MySQL 而不是 Python 列表；
    那要动 ``asset_business_node_closure`` 的查询归属方，本批不动。
    """
    if node_id is None:
        return None
    rows = await ClosureRepository().descendants(
        db, tenant_id=tenant_id, library_id=library_id, node_id=node_id
    )
    ids = {str(r["descendant_node_id"]) for r in rows}
    ids.add(node_id)
    return sorted(ids)


def _asset_view(a: Any) -> AssetView:
    return AssetView(
        asset_id=a.asset_id,
        library_id=a.library_id,
        business_node_id=a.business_node_id,
        category_id=a.category_id,
        asset_type=a.asset_type,
        file_key=a.file_key,
        sha256_hex=a.sha256.hex(),
        size_bytes=a.size_bytes,
        duration_sec=a.duration_sec,
        status=a.status.value,
        version=a.version,
        uploader=a.uploader,
        rights_status=a.rights_status.value,
        tags=list(a.tags),
        ai_tags=list(a.ai_tags),
        license=a.license,
        auth_expire=a.auth_expire,
        channels=list(a.channels),
        commercial=a.commercial,
        angles_3d=list(a.angles_3d),
        project_tags=list(a.project_tags),
        degraded=a.degraded,
        error_code=a.error_code,
        current_version_id=a.current_version_id,
        revision=a.revision,
        created_at=a.created_at,
        updated_at=a.updated_at,
    )


def _version_view(v: Any) -> AssetVersionView:
    return AssetVersionView(
        version_id=v.version_id,
        asset_id=v.asset_id,
        version_no=v.version_no,
        file_key=v.file_key,
        sha256_hex=v.sha256.hex(),
        size_bytes=v.size_bytes,
        mime=v.mime,
        operator=v.operator,
        note=v.note,
        source_revision=v.source_revision,
        revision=v.revision,
        created_at=v.created_at,
    )
