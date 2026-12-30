"""素材路由（`AS-10` / `AS-11` / `AS-13` / `AS-14` / `AS-39` / `AS-40`）。

| ID | 方法/路径 | 实现 |
| --- | --- | --- |
| AS-10 | ``GET /api/v1/asset/assets/{asset_id}`` | ✅ |
| AS-10 | ``PATCH /api/v1/asset/assets/{asset_id}`` | ⚠️ 503（仓储缺 ``update_metadata``） |
| AS-11 | ``GET /api/v1/asset/assets`` | ✅ |
| AS-12 | ``POST /api/v1/asset/assets/{asset_id}/versions`` | ⚠️ 503（缺 upload-intent 就绪校验） |
| AS-13 | ``POST /api/v1/asset/assets/{asset_id}/deletion-requests`` | ✅ |
| AS-14 | ``GET /api/v1/asset/recycle-bin`` | ✅ |
| AS-14 | ``POST /api/v1/asset/recycle-bin/clear-requests``（清空回收站批量接口） | ✅ |
| AS-39 | ``GET /api/v1/asset/assets/{asset_id}/versions`` | ✅ |
| AS-40 | ``POST /api/v1/asset/assets`` | ✅ |

## 为什么还要一条「清空回收站」批量接口

`AS-13` 的 ``mode=purge`` 只能一条一条删。回收站弹窗左下角有「清空回收站」
（原型 ``renderRecycleModalHTML`` 的 ``data-action="emptyRecycle"``），
没有批量接口时前端只能循环打 N 次单条接口——每次一份幂等键、每命中一条
活跃引用就整次失败，用户看到的是「点了没反应 / 清了一半」。
批量接口把这件事放回服务端：语义与单条 ``purge`` **完全一致**（对象清单
标 ``deleting``），只是在被引用时跳过而不是整体 409（理由见端点 docstring）。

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

import hashlib
import json
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.auth.capabilities import Capability
from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    ForbiddenError,
    IdempotencyKeyReusedError,
    NotFoundError,
    ReasonCode,
    ReviewRejectedError,
    RevisionMismatchError,
    ValidationError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.common.db import session_scope
from sparkrise.common.db_cas import lock_row
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.outbox import IdempotencyRepository
from sparkrise.modules.asset.api.routes.shared import (
    Page,
    current_scope,
    engine_of,
    idempotency_key,
    if_match_revision,
    resolve_library,
    workspace_of,
)
from sparkrise.modules.asset.domain.entities import AssetStatus
from sparkrise.modules.asset.infrastructure.persistence.artifact_repository import (
    AssetLicenseRepository,
    AssetReferenceRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.audit_repository import (
    AssetAuditRepository,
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

#: 清空回收站时「因活跃引用被跳过」的原因码。**稳定字符串**：
#: 前端按它分组/上色/决定文案，人话改了不该影响判断（同 ``ReasonCode`` 的原则）。
SKIP_REASON_ACTIVE_REFERENCE = "active_reference"

#: 清空回收站单页条数（= 分页硬上限 ``MAX_PAGE_SIZE``，取满不越界）
_CLEAR_PAGE_SIZE = 200

#: 一次清空最多翻多少页（200 × 200 = 2 万条）。
#: 只为防「游标异常导致死循环」；真超过时**报错回滚**而不是静默截断
#: （同 ``clamp_limit`` 不悄悄改写调用方意图）。
_CLEAR_MAX_PAGES = 100

log = get_logger("asset.routes.assets")

#: 许可审核确定性规则版本（对应 31「实际合规由确定性规则」）。
_LICENSE_REVIEW_RULE_VERSION = "asset-license-review.v1"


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
    revision: RevisionInt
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
    source_revision: RevisionInt
    revision: RevisionInt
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


class LicenseCreateRequest(BaseModel):
    """`AS-41` POST：给素材版本登记商业许可（自服务，证据必填）。

    许可**版本化**（26 DBT-017）：每提交一次建一条新许可版本，不覆盖旧许可，
    历史产物按旧许可发布的「当时是否有权用」仍可查。

    ``status`` 由服务端写 ``valid``，客户端不自报（31：状态是服务端字段）。
    受控审核流（``pending`` → 规则/人工确认 → ``valid``）为后置项，本次自服务
    直接落 ``valid`` 是有意裁剪，风险已登记。
    """

    model_config = ConfigDict(extra="forbid")

    rights_holder: str = Field(min_length=1, max_length=255)
    commercial: bool = True
    channels: list[str] = Field(default_factory=list)
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    #: 商业使用时必填；给值必须指向已就绪对象（REL-205 是 FK）
    evidence_object_id: str | None = Field(default=None, max_length=150)
    #: 幂等键（也接受 ``Idempotency-Key`` 头）
    command_id: str | None = Field(default=None, max_length=150)


class LicenseView(BaseModel):
    """`AS-41`：版本许可安全元数据。"""

    model_config = ConfigDict(extra="forbid")

    license_id: str
    asset_version_id: str
    license_version: int
    commercial: bool
    valid_from: datetime | None
    valid_until: datetime | None
    channels: list[str]
    rights_holder: str
    evidence_object_id: str | None
    status: str
    revision: RevisionInt


class LicenseReviewRequest(BaseModel):
    """`AS-41` 审核：把 ``pending`` 许可经确定性规则转为 ``valid`` 或 ``revoked``。

    ``decision`` 最终由服务端规则裁决：``approve`` 仅在证据/权利规则全过时
    才落 ``valid``（规则不过返回 422）；``reject`` 直接把许可置为 ``revoked``。
    """

    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]
    reason: str | None = Field(default=None, max_length=1024)
    command_id: str | None = Field(default=None, max_length=150)


def _authorization_of(request: Request) -> Any:
    """取 ``app/ports.py`` 装配的授权复核端口；未装配返回 None（跳过逐节点校验）。

    逐节点授权是增强校验，端口未装配（含测试替身 request 无 ``app``）时跳过，
    主流程的 ``scope.require`` 能力校验仍在。
    """
    try:
        state = getattr(request.app.state, "sr", None)
    except (KeyError, AttributeError):
        return None
    ports = getattr(state, "ports", None)
    return getattr(ports, "authorization", None) if ports is not None else None


async def _consume_registration(db: Any, manifest: dict, body: BaseModel, key: str, *,
                                version_id: str, asset_id: str, first: bool) -> None:
    from sparkrise.common.outbox import IdempotencyRepository

    operation = "asset.first" if first else "asset.version"
    payload = body.model_dump(mode="json", exclude={"command_id"})
    payload.update({"operation": operation, "asset_id": asset_id})
    digest = hashlib.sha256(json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()).digest()
    idem = IdempotencyRepository("asset")
    claim = await idem.begin(
        db, tenant_id=manifest["tenant_id"], workspace_id=manifest["workspace_id"],
        library_id=manifest["library_id"], caller_service="asset", operation=operation,
        idempotency_key=key, request_payload=payload,
    )
    if claim["state"] == "mismatch":
        raise IdempotencyKeyReusedError(message="登记请求与原始输入不一致")
    if claim["state"] == "in_flight":
        raise ConflictError(message="登记请求正在处理")
    await ObjectManifestRepository().consume_seal(
        db, manifest=manifest, version_id=version_id, binding_hash=digest,
    )
    receipt = {"version_id": version_id, "asset_id": asset_id}
    if claim["state"] == "replay":
        if claim.get("response") != receipt:
            raise ConflictError(message="原登记回执不匹配")
        return
    await idem.commit_result(
        db, record_id=claim["record_id"], owner_token=claim["owner_token"],
        http_status=201, response=receipt,
    )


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
    expected_revision: RevisionInt | None = Field(default=None, ge=1)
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


class RecycleSkippedItem(BaseModel):
    """清空回收站时被跳过的素材及原因。"""

    model_config = ConfigDict(extra="forbid")

    asset_id: str
    #: 稳定字符串（如 ``active_reference``），不是人话文案
    reason: str


class RecycleClearRequest(BaseModel):
    """清空回收站（批量 purge）。

    ``confirm`` 必须为 true：一次清空没法逐条撤销（对象清单全部进
    ``deleting``），与 `AS-13` ``mode=purge`` 同一道闸。

    ``library_id`` 不在 body 里：它是**定位范围**，与 `AS-14` 列表同一个
    query 参数（前端清空后要刷新的就是那一页列表，两者必须同源）。
    """

    model_config = ConfigDict(extra="forbid")

    confirm: bool = False
    command_id: str | None = Field(default=None, max_length=150)


class RecycleClearedView(BaseModel):
    """清空回收站的**真实**结果：清了几条、跳过哪几条、标记了多少对象。

    不给 ``skipped_count``：它与 ``len(skipped)`` 表达同一件事，
    两个字段迟早对不上（同 ``Page`` 不另给 ``has_more`` 的理由）。
    """

    model_config = ConfigDict(extra="forbid")

    status: str
    processed: int
    skipped: list[RecycleSkippedItem]
    cleanup_objects: int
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
    key = idempotency_key(request, body.command_id)

    manifests = ObjectManifestRepository()
    repo = AssetRepository()
    nodes = BusinessNodeRepository()
    categories = CategoryRepository()

    async with session_scope(engine_of(request)) as db:
        await lock_row(db, table="asset_object_manifest",
                       scope={"tenant_id": scope.tenant_id, "object_id": body.upload_intent_id})
        manifest = await manifests.get(
            db, tenant_id=scope.tenant_id, object_id=body.upload_intent_id
        )
        if manifest is None:
            await db.commit()
            raise NotFoundError(message="上传意图不存在")
        if manifest["purpose"] != "asset" or manifest["owner_service"] != "asset":
            raise ConflictError(message="上传意图用途不允许绑定素材")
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

        # BUG-06：目标范围必须与当前成员会话一致。会话里选了某个库/工作区时，
        # 意图所属库/工作区必须与它相同——否则同租户换库/换工作区重放就能
        # 把对象写进另一个库（跨库越权绑定）。
        if scope.library_id and str(scope.library_id) != library_id:
            from sparkrise.common.observability.signals import scope_reject

            scope_reject("cross_library")
            await db.commit()
            raise ForbiddenError(
                message="上传意图不属于当前会话选中的素材库",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )
        if scope.workspace_id and str(manifest["workspace_id"]) != str(scope.workspace_id):
            from sparkrise.common.observability.signals import scope_reject

            scope_reject("cross_workspace")
            await db.commit()
            raise ForbiddenError(
                message="上传意图不属于当前会话选中的工作区",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )

        # BUG-06：目标节点/分类校验必须在幂等返回**之前**——否则同一对象重放
        # 可以带着一个不存在的/别的节点的 business_node_id 走「幂等命中」分支
        # 绕过目标范围检查（同租户不同节点越权绑定）。
        node = await nodes.get(
            db,
            tenant_id=scope.tenant_id,
            library_id=library_id,
            node_id=body.business_node_id,
        )
        if node is None or node["deleted_at"] is not None:
            await db.commit()
            raise NotFoundError(message="业务节点不存在于该素材库")

        # 逐节点授权校验（BUG-06 完整落地）：成员必须被授权到该业务节点
        authorization = _authorization_of(request)
        if authorization is not None:
            decision = await authorization.assert_capability(
                tenant_id=scope.tenant_id,
                account_id=scope.account_id,
                workspace_id=scope.workspace_id,
                library_id=library_id,
                capability="asset_manage",
                business_node_id=body.business_node_id,
            )
            if not decision.allowed:
                await db.commit()
                raise ForbiddenError(
                    message="未授权操作该业务节点",
                    reason=ReasonCode.AUTH_SCOPE_MISSING,
                )

        if body.category_id is not None and await categories.get(
            db,
            tenant_id=scope.tenant_id,
            library_id=library_id,
            category_id=body.category_id,
        ) is None:
            await db.commit()
            raise NotFoundError(message="分类不存在于该素材库")

        media_type = str(manifest["mime"] or "").partition("/")[0]
        inferred = media_type if media_type in {"audio", "image", "video"} else "document"
        if body.asset_type != inferred:
            raise ValidationError(message="素材类型与验证记录不符", reason=ReasonCode.VALIDATION_FAILED)
        binding = await AssetVersionRepository().binding_for_intent(
            db, tenant_id=scope.tenant_id, object_id=body.upload_intent_id,
        )
        if manifest.get("business_node_id") not in (None, body.business_node_id):
            raise NotFoundError(message="上传意图不在当前节点")
        if binding:
            if (binding["first_intent_id"] != body.upload_intent_id or binding["version_no"] != 1
                    or binding["business_node_id"] != body.business_node_id
                    or binding["library_id"] != library_id or binding["workspace_id"] != scope.workspace_id
                    or binding["file_key"] != file_key or binding["sha256"] != sha256):
                raise ConflictError(message="上传意图已绑定不同版本或目标")
            original = await repo.get(db, tenant_id=scope.tenant_id, asset_id=binding["asset_id"])
            if (not original or original.deleted_at or original.library_id != library_id
                    or original.workspace_id != scope.workspace_id
                    or original.business_node_id != body.business_node_id):
                raise NotFoundError(message="原绑定已失效")
            if not original.current_version_id:
                raise ConflictError(message="历史素材缺少已核验的当前版本，请先对账")
            await _consume_registration(db, manifest, body, key, version_id=binding["version_id"],
                                        asset_id=original.asset_id, first=True)
            await db.commit()
            response.status_code = 200
            return _asset_view(original)
        existing = await repo.find_by_file_key(
            db, tenant_id=scope.tenant_id, library_id=library_id, file_key=file_key
        )
        if existing is not None:
            raise ConflictError(message="历史素材缺少首版绑定，请先对账")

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
        # D-5：唯一键 uk_asset_03613d0 对软删行同样生效。回收站里的同内容
        # 素材若被先查漏（deleted_at IS NULL 过滤掉），INSERT 会撞键冒 500。
        # 这里单独再查一次（含软删）给出可读 409，而不是把 IntegrityError 抛成 500。
        deleted_same = await repo.find_same_content(
            db,
            tenant_id=scope.tenant_id,
            library_id=library_id,
            business_node_id=body.business_node_id,
            sha256=sha256,
            include_deleted=True,
        )
        if deleted_same is not None:
            await db.commit()
            raise ConflictError(
                message="该节点下已有相同内容的素材（含回收站），请先恢复或彻底删除后再上传",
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
        # 元数据写入会让 revision +1；继续沿用 created.revision 去 CAS
        # set_current_version 必然失配 → 409（BUG-04 回归：带 tags/channels 的
        # AS-40 全部失败）。取仓储返回的新修订号续做。
        revision = created.revision
        if metadata:
            revision = await repo.update_metadata(
                db,
                tenant_id=scope.tenant_id,
                asset_id=created.asset_id,
                expected_revision=revision,
                fields=metadata,
            )

        # BUG-04（66 §27.3）：首次登记**同事务**建立 v1 并回填当前版本指针，
        # 否则主档 version=1 但 current_version_id 为空，AS-16 解析会 422。
        # AS-12 之后只追加后续版本（v2+），不再负责首版。
        versions = AssetVersionRepository()
        first = await versions.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=str(manifest["workspace_id"]),
            library_id=library_id,
            asset_id=created.asset_id,
            file_key=file_key,
            sha256=sha256,
            operator=scope.account_id,
            object_id=str(manifest["object_id"]),
            mime=str(manifest["mime"] or "application/octet-stream"),
            business_node_id=body.business_node_id,
            size_bytes=int(manifest["size_bytes"] or 0),
            first_intent_id=body.upload_intent_id,
            note="首版（AS-40 同事务登记）",
        )
        await _consume_registration(db, manifest, body, key, version_id=first.version_id,
                                    asset_id=created.asset_id, first=True)
        await repo.set_current_version(
            db,
            tenant_id=scope.tenant_id,
            asset_id=created.asset_id,
            version_id=first.version_id,
            expected_revision=revision,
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
    key = idempotency_key(request, body.command_id)

    manifests = ObjectManifestRepository()
    assets_repo = AssetRepository()
    versions = AssetVersionRepository()
    async with session_scope(engine_of(request)) as db:
        await lock_row(db, table="asset_asset", scope={"tenant_id": scope.tenant_id, "asset_id": asset_id})
        asset = await assets_repo.get(db, tenant_id=scope.tenant_id, asset_id=asset_id)
        if asset is None or asset.deleted_at is not None:
            raise NotFoundError(message="素材不存在")

        # 逐节点授权校验（BUG-06 完整落地）：成员必须被授权到素材所属节点
        authorization = _authorization_of(request)
        if authorization is not None:
            decision = await authorization.assert_capability(
                tenant_id=scope.tenant_id,
                account_id=scope.account_id,
                workspace_id=scope.workspace_id,
                library_id=str(asset.library_id),
                capability="asset_manage",
                business_node_id=str(asset.business_node_id),
            )
            if not decision.allowed:
                raise ForbiddenError(
                    message="未授权操作该业务节点",
                    reason=ReasonCode.AUTH_SCOPE_MISSING,
                )

        await lock_row(db, table="asset_object_manifest",
                       scope={"tenant_id": scope.tenant_id, "object_id": body.upload_intent_id})
        manifest = await manifests.get(
            db, tenant_id=scope.tenant_id, object_id=body.upload_intent_id
        )
        if manifest is None:
            await db.commit()
            raise NotFoundError(message="上传意图不存在")
        if manifest["purpose"] != "asset" or manifest["owner_service"] != "asset":
            raise ConflictError(message="上传意图用途不允许绑定素材")
        if manifest["status"] != "active":
            await db.commit()
            raise ValidationError(
                message=f"上传意图尚未完成（当前 {manifest['status']}）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        # BUG-06：意图必须属于该素材所在的库与工作区（同租户不同库/工作区
        # 重放拦截），否则跨库把对象挂到别的素材上。
        if not asset.current_version_id:
            raise ConflictError(message="缺少首版，不允许通过换版补建")
        if scope.library_id != asset.library_id or scope.workspace_id != asset.workspace_id:
            raise NotFoundError(message="素材不在当前范围")
        if str(manifest["library_id"]) != str(asset.library_id) or str(
            manifest["workspace_id"]
        ) != str(asset.workspace_id):
            from sparkrise.common.observability.signals import scope_reject

            scope_reject("cross_library")
            await db.commit()
            raise ForbiddenError(
                message="上传意图不属于该素材所在的素材库/工作区",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )

        node = await BusinessNodeRepository().get(
            db, tenant_id=scope.tenant_id, library_id=asset.library_id, node_id=asset.business_node_id,
        )
        if (not node or node.get("deleted_at") is not None
                or manifest.get("business_node_id") not in (None, asset.business_node_id)):
            raise NotFoundError(message="素材节点或意图已失效")
        bound = await versions.binding_for_intent(
            db, tenant_id=scope.tenant_id, object_id=body.upload_intent_id,
        )
        if bound:
            if (bound["asset_id"] != asset_id or bound["version_no"] <= 1 or bound["first_intent_id"]
                    or bound["business_node_id"] != asset.business_node_id
                    or bound["library_id"] != asset.library_id or bound["workspace_id"] != asset.workspace_id
                    or bound["file_key"] != manifest["object_key"] or bound["note"] != body.note
                    or bound["sha256"] != manifest["sha256"]):
                raise ConflictError(message="上传意图已有其他绑定或输入不一致")
            original = await versions.get_by_id(
                db, tenant_id=scope.tenant_id, asset_id=asset_id, version_id=bound["version_id"],
            )
            if not original:
                raise ConflictError(message="版本绑定已失效")
            await _consume_registration(db, manifest, body, key, version_id=original.version_id,
                                        asset_id=asset_id, first=False)
            await db.commit()
            response.status_code = 200
            return _version_view(original)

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
        await _consume_registration(db, manifest, body, key, version_id=created.version_id,
                                    asset_id=asset_id, first=False)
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
# AS-41 登记版本许可
# ---------------------------------------------------------------------------


@router.post(
    "/assets/{asset_id}/versions/{version_id}/licenses",
    response_model=LicenseView,
    status_code=201,
)
async def create_asset_license(
    asset_id: str,
    version_id: str,
    body: LicenseCreateRequest,
    request: Request,
) -> LicenseView:
    """`AS-41` POST：给素材版本登记商业许可（201；同键重放 201 原许可）。

    ## 为什么挂在「版本」上

    ``asset_asset_license`` 主键含 ``asset_version_id``，26 明确「许可版本化而非
    覆盖」：每个素材版本各自持许可，改条款建新许可版本而不是覆盖旧行。

    ## 证据必填（商业时）

    ``commercial=true`` 但无 ``evidence_object_id`` → 422。这是 31
    「用户声明不等于有效授权」的最小落地：至少要求一份证据对象，
    真正的受控审核流后置。

    ## status 由服务端写 pending，不自报

    客户端不能把许可状态写成 ``valid``（31：状态是服务端字段）。
    本次自服务落 ``pending``，``valid`` 须经审核端点（确定性规则）确认。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    key = idempotency_key(request, body.command_id)

    assets = AssetRepository()
    versions = AssetVersionRepository()
    licenses = AssetLicenseRepository()
    manifests = ObjectManifestRepository()
    idem = IdempotencyRepository("asset")

    async with session_scope(engine_of(request)) as db:
        # 串行化同一素材的许可建版：create 里 MAX(license_version)+1 非原子，
        # 不锁会并发撞 uk(tenant, asset_version_id, license_version)。
        await lock_row(db, table="asset_asset",
                       scope={"tenant_id": scope.tenant_id, "asset_id": asset_id})
        asset = await assets.get(db, tenant_id=scope.tenant_id, asset_id=asset_id)
        if asset is None or asset.deleted_at is not None:
            raise NotFoundError(message="素材不存在")

        # 先做目标范围校验，再走幂等判定——否则重放可绕过「版本是否属于该素材」
        version = await versions.get_by_id(
            db, tenant_id=scope.tenant_id, asset_id=asset_id, version_id=version_id
        )
        if version is None:
            raise NotFoundError(message="版本不存在")

        if body.commercial and not body.evidence_object_id:
            raise ValidationError(
                message="商业使用必须提供许可证据（evidence_object_id）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if body.evidence_object_id is not None:
            manifest = await manifests.get(
                db, tenant_id=scope.tenant_id, object_id=body.evidence_object_id
            )
            if manifest is None or manifest["status"] != "active":
                raise NotFoundError(message="许可证据对象不存在或尚未就绪")

        payload = body.model_dump(mode="json", exclude={"command_id"})
        claim = await idem.begin(
            db,
            caller_service="asset",
            operation="asset.license.create",
            idempotency_key=key,
            request_payload=payload,
            tenant_id=scope.tenant_id,
            workspace_id=str(asset.workspace_id),
            library_id=str(asset.library_id),
        )
        if claim["state"] == "mismatch":
            raise IdempotencyKeyReusedError(
                message="同一 Idempotency-Key 的许可参数不同（异 hash）"
            )
        if claim["state"] == "in_flight":
            raise ConflictError(message="同一请求正在处理中，请稍后重试")
        if claim["state"] == "replay":
            await db.commit()
            if not claim.get("response"):
                raise DependencyUnavailableError(
                    message="幂等回执缺失，请重新提交许可或查询素材版本许可"
                )
            return LicenseView.model_validate(claim["response"])

        lic_result = await licenses.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=str(asset.workspace_id),
            asset_version_id=version_id,
            rights_holder=body.rights_holder,
            commercial=body.commercial,
            valid_from=body.valid_from,
            valid_until=body.valid_until,
            channels=body.channels,
            evidence_object_id=body.evidence_object_id,
            status="pending",
        )
        row = await licenses.get_by_id(
            db,
            tenant_id=scope.tenant_id,
            asset_version_id=version_id,
            license_id=lic_result["license_id"],
        )
        if row is None:
            raise DependencyUnavailableError(
                message="许可登记后不可读，请联系运维核查"
            )
        view = _license_view(row)
        await idem.commit_result(
            db,
            record_id=claim["record_id"],
            owner_token=claim["owner_token"],
            http_status=201,
            response=view.model_dump(mode="json"),
        )
        await db.commit()
    return view


@router.post(
    "/assets/{asset_id}/versions/{version_id}/licenses/{license_id}/review",
    response_model=LicenseView,
)
async def review_asset_license(
    asset_id: str,
    version_id: str,
    license_id: str,
    body: LicenseReviewRequest,
    request: Request,
) -> LicenseView:
    """`AS-41` 审核：确定性规则把 ``pending`` 许可转 ``valid``/``revoked``。

    ## 为什么是「确定性规则」而非「人工」

    31：「用户声明不等于有效许可或审核通过……实际合规由确定性规则/受控审核流程」。
    本端点先落地**确定性规则**（证据已就绪/权利人在/期限合法），人工审批
    （``asset_workflow_approval``）留作后置缝。

    ## 状态机

    - ``pending`` → ``valid``：``decision=approve`` 且规则全过。
    - ``pending`` → ``revoked``：``decision=reject``；approve 但规则不过则 422（不回退状态）。
    - 非 ``pending`` 拒绝审核（409）。

    ``If-Match`` = 许可 revision，防并发审核覆盖。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    key = idempotency_key(request, body.command_id)

    assets = AssetRepository()
    versions = AssetVersionRepository()
    licenses = AssetLicenseRepository()
    manifests = ObjectManifestRepository()
    idem = IdempotencyRepository("asset")
    audits = AssetAuditRepository()

    async with session_scope(engine_of(request)) as db:
        await lock_row(
            db,
            table="asset_asset",
            scope={"tenant_id": scope.tenant_id, "asset_id": asset_id},
        )
        asset = await assets.get(db, tenant_id=scope.tenant_id, asset_id=asset_id)
        if asset is None or asset.deleted_at is not None:
            raise NotFoundError(message="素材不存在")
        version = await versions.get_by_id(
            db, tenant_id=scope.tenant_id, asset_id=asset_id, version_id=version_id
        )
        if version is None:
            raise NotFoundError(message="版本不存在")

        lic = await licenses.get_by_id(
            db,
            tenant_id=scope.tenant_id,
            asset_version_id=version_id,
            license_id=license_id,
        )
        if lic is None:
            raise NotFoundError(message="许可不存在")

        # 幂等先于状态/修订校验：重放返回原结果，不因对象已推进重新做状态预检
        # （31 §15「仅新意图再检查当前 If-Match」）。
        payload = body.model_dump(mode="json", exclude={"command_id"})
        claim = await idem.begin(
            db,
            caller_service="asset",
            operation="asset.license.review",
            idempotency_key=key,
            request_payload=payload,
            tenant_id=scope.tenant_id,
            workspace_id=str(asset.workspace_id),
            library_id=str(asset.library_id),
        )
        if claim["state"] == "mismatch":
            raise IdempotencyKeyReusedError(
                message="同一 Idempotency-Key 的审核参数不同（异 hash）"
            )
        if claim["state"] == "in_flight":
            raise ConflictError(message="同一请求正在处理中，请稍后重试")
        if claim["state"] == "replay":
            await db.commit()
            if not claim.get("response"):
                raise DependencyUnavailableError(
                    message="幂等回执缺失，请重新提交审核"
                )
            return LicenseView.model_validate(claim["response"])

        # 仅新意图校验当前状态与修订号
        if lic["status"] != "pending":
            raise ConflictError(message="仅 pending 许可可审核")
        expected_revision = if_match_revision(request)
        if expected_revision != lic["revision"]:
            raise RevisionMismatchError(message="许可 revision 已变，请重取后重试")

        # 确定性规则：证据已就绪 / 权利人在 / 期限合法（均为建版时已校验项，
        # 审核时再验一次，防建版后证据被撤或对象失活）。
        violations: list[str] = []
        if lic["commercial"]:
            if not lic["evidence_object_id"]:
                violations.append("commercial_license_requires_evidence")
            else:
                manifest = await manifests.get(
                    db,
                    tenant_id=scope.tenant_id,
                    object_id=lic["evidence_object_id"],
                )
                if manifest is None or manifest["status"] != "active":
                    violations.append("evidence_object_not_ready")
        if not (lic["rights_holder"] or "").strip():
            violations.append("rights_holder_required")
        if (
            lic["valid_from"]
            and lic["valid_until"]
            and lic["valid_until"] <= lic["valid_from"]
        ):
            violations.append("valid_until_must_follow_valid_from")

        if body.decision == "approve":
            if violations:
                log.info(
                    "许可审核未通过",
                    extra=log_extra(
                        event_name="asset.license.reviewed",
                        operation_id=license_id,
                        safe_code=_LICENSE_REVIEW_RULE_VERSION,
                        safe_reason="reject:" + "；".join(violations),
                    ),
                )
                raise ReviewRejectedError(
                    message="许可证据未通过确定性规则：" + "；".join(violations)
                )
            to_status = "valid"
        else:
            to_status = "revoked"

        updated = await licenses.transition_status(
            db,
            tenant_id=scope.tenant_id,
            asset_version_id=version_id,
            license_id=license_id,
            from_status="pending",
            to_status=to_status,
            expected_revision=expected_revision,
        )
        if updated is None:
            raise RevisionMismatchError(message="许可已被并发修改，请重试")

        await audits.record_license_review(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=str(asset.workspace_id),
            library_id=str(asset.library_id),
            business_node_id=str(asset.business_node_id),
            license_id=license_id,
            target_revision=int(updated["revision"]),
            result="pass" if to_status == "valid" else "reject",
            violations=[],
            evidence_ref=lic.get("evidence_object_id"),
            decision_note=body.reason,
        )

        log.info(
            "许可审核完成",
            extra=log_extra(
                event_name="asset.license.reviewed",
                operation_id=license_id,
                safe_code=_LICENSE_REVIEW_RULE_VERSION,
                safe_reason=f"{body.decision}:{to_status}",
            ),
        )

        view = _license_view(updated)
        await idem.commit_result(
            db,
            record_id=claim["record_id"],
            owner_token=claim["owner_token"],
            http_status=200,
            response=view.model_dump(mode="json"),
        )
        await db.commit()
    return view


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
        scope_lib = getattr(scope, "library_id", None)
        if scope_lib and asset.library_id != scope_lib:
            raise NotFoundError(message="素材不存在")

        # 统一锁顺序第一环：asset_library -> asset_asset -> asset_object_manifest
        # -> asset_asset_reference。清空、恢复、引用登记都先拿同一把库根锁，
        # 否则「清空读候选/查引用」与「并发恢复/登记引用」之间存在写窗口。
        library_row = await lock_row(
            db,
            table="asset_library",
            scope={"tenant_id": scope.tenant_id, "library_id": asset.library_id},
        )
        if library_row is None:
            raise NotFoundError(message="素材库不存在或不在当前范围")
        scope_ws = getattr(scope, "workspace_id", None)
        if scope_ws and str(library_row.get("workspace_id") or "") != str(scope_ws):
            raise NotFoundError(message="素材库不存在或不在当前范围")

        # 持锁后重读主档：读与校验都必须在锁内，否则别人在「读→写」之间
        # 恢复或修改，下面的 stale 判断会基于旧值通过。
        asset = await repo.get(db, tenant_id=scope.tenant_id, asset_id=asset_id)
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
            if asset.status.value == AssetStatus.DELETING.value:
                # 已标记清理（对象清单已进 deleting，GC 随时会删对象）：
                # 恢复回来只会得到一条指向空对象的素材。SQL 层没有拦它
                # （restore 只判 deleted_at IS NOT NULL），所以在这里挡住 409。
                raise ConflictError(
                    message="素材已标记彻底删除，无法恢复",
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
            # 已软删 → 直接标清理；未软删 → 刚 soft_delete 把 status 置 deleted
            # 且 revision+1，所以主档条件更新要带新的 revision。
            cleanup_revision = expected + 1 if not already_deleted else expected
            cleanup_count = await repo.mark_objects_for_cleanup(
                db,
                tenant_id=scope.tenant_id,
                asset_id=asset_id,
                expected_revision=cleanup_revision,
            )
            if cleanup_count:
                # 66 §17.3 产物回收：标记 deleting 后投递 GC 任务（同事务，回滚则无事件）
                from sparkrise.common.observability.logging import get_logger as _get_logger
                from sparkrise.common.outbox import OutboxRepository
                from sparkrise.common.workflow import task_envelope

                await OutboxRepository("asset").append(
                    db,
                    aggregate_type="asset_object_manifest",
                    aggregate_id=asset_id,
                    aggregate_revision=cleanup_revision,
                    event_type="asset.cleanup.requested",
                    payload=task_envelope(
                        owner="asset",
                        role="parse",
                        lane="media",
                        tenant_id=scope.tenant_id,
                        run_id=f"cleanup:{asset_id}:{cleanup_revision}",
                        workspace_id=workspace_of(scope),
                        library_id=asset.library_id,
                        payload={"tenant_id": scope.tenant_id, "asset_id": asset_id},
                    ),
                    destination="sr.asset.cleanup.media",
                    tenant_id=scope.tenant_id,
                    workspace_id=workspace_of(scope),
                    library_id=asset.library_id,
                    business_node_id=asset.business_node_id or asset.library_id,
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

    ``purge``（`AS-13`）与「清空回收站」会把对象清单标成 ``status='deleting'``
    作为清理意图，并把素材主档置成 ``status='deleting'``；**已标记清理的行
    不再出现在本列表里**（``exclude_cleaning=True``，否则「清空回收站」之后
    刷新列表它还在，看起来像没生效）。但**本仓还没有消费它的清理 job**
    （`UE-asset-04`）：物理删除要等运维侧接通，别把「列表里没了」当成
    「对象已经删干净了」。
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
            exclude_cleaning=True,
        )
        await db.commit()
    return Page[AssetView](
        items=[_asset_view(a) for a in items], next_cursor=next_cursor
    )


# ---------------------------------------------------------------------------
# 清空回收站（批量 purge）
# ---------------------------------------------------------------------------


@router.post("/recycle-bin/clear-requests", response_model=RecycleClearedView)
async def clear_recycle_bin(
    body: RecycleClearRequest,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
) -> RecycleClearedView:
    """清空回收站：对回收站里**所有**素材逐个施加 `AS-13` ``purge`` 语义。

    ## 范围与 `AS-14` 同源

    ``library_id`` 是这个端点的 **query 参数**（不是 body）：它和
    ``GET /recycle-bin`` 用的是同一个参数，不传就用会话选中的库。
    清空后前端要刷新的就是那一页列表，两者必须指向同一个范围。

    ## 为什么复用 ``purge`` 语义（不另立一套删除）

    `03` §2 里「回收站 → 彻底删除」只有一种落地方式：把版本指向的
    ``asset_object_manifest`` 标成 ``status='deleting'``，运维 GC 按该状态
    捞对象（见 ``mark_objects_for_cleanup`` 与 ``request_asset_deletion``）。
    批量接口若自创第二套清理标记，GC 就要认两种口径，迟早有一边没人消费
    ——标记写了等于没写。所以这里对每条素材调的**就是同一个仓储方法**。

    **不发 outbox 事件**：与单条 ``purge`` 同一原因——``CeleryTransport``
    只接受 ``all_task_names()`` 里的任务名，asset 模块没有清理任务，
    发 ``sr.asset.cleanup`` 就是 ``UnroutableDestination`` → dead letter
    （空转的假受理，项目已踩过的坑）。

    ## 不再软删，也不碰 ``deleted_at``

    ``AS-14`` 只列 ``deleted_at IS NOT NULL`` 的行，回收站里的素材**已经**
    是 ``deleted_at IS NOT NULL`` / ``status='deleted'``，再软删一次只会
    白涨 ``revision``。更要紧的是：本循环边翻页边写库，游标键是
    ``(created_at, asset_id)``，范围条件是 ``deleted_at IS NOT NULL``；
    动 ``deleted_at`` 会让后面几页的读集漂移（漏行或重复）。
    只动对象清单与 ``status`` 则稳定：被改的行 ``status='deleting'`` 后退出
    读集，但它们都在游标**之后**（已经翻过去了），后续页不会回头读到。

    ## 清空后 `AS-14` 列表真的变空

    ``mark_objects_for_cleanup`` 除了标对象清单，还把素材主档置成
    ``status='deleting'``；`AS-14` 的查询带 ``exclude_cleaning=True``
    （``status <> 'deleting'``），所以清空（以及单条 ``purge``）之后刷新
    列表就看不到它们了。**行还在库里**（``deleted_at`` 未变，物理删除归
    运维 GC），只是不再作为「可恢复项」列出来——已下清理指令的素材不该
    再被当成能恢复的东西展示。
    清空的翻页同样传 ``exclude_cleaning=True``：重放/重点一次时已处理的
    行不再被算进 ``processed``，也不会因为自己刚改的状态而扰动游标读集。

    ## 活跃引用：跳过 + 如实上报，不让整次清空失败

    单条 `AS-13` 命中活跃引用是 409——只有那一个素材，拒了才诚实。
    批量清空里若也整体 409，回收站里只要有一条被产物引用的素材，
    其余几十条就永远清不掉，用户唯一的出路变成「逐条点、靠猜哪条有引用」。
    所以这里跳过它、记进 ``skipped``（``reason='active_reference'``），
    其余照常清空，``note`` 里说清有几条没清。
    **被跳过的素材留在回收站、对象保持 ``active``**——它还是被引用的活对象。

    ## 翻页上限：到顶报错回滚，不静默截断

    ``_CLEAR_MAX_PAGES`` 页（200 条/页 → 2 万条）只为防游标异常导致死循环。
    真超过时抛 ``ValidationError``，``session_scope`` 会把整批回滚，
    **一条都不会被标成 deleting**——不做「清到两万条就返回成功」，
    那会让用户以为清空了其实还剩一半（同 ``clamp_limit`` 不悄悄改写
    调用方意图的原则）。

    ## 幂等回执与锁（`AS-14` / R1）

    先经 ``db_cas.lock_row`` 锁 ``asset_library`` 库根，再在
    ``asset_idempotency_record`` 占位（``operation='asset.recycle.clear'``）：
    同键同摘要重放原 ``RecycleClearedView``（不再扫描后来新增的回收站成员），
    异摘要 409 ``E0010``；回执与业务标记同 UoW 提交，抛错整批回滚（含占位）。
    每条素材在锁内重读主档复核状态/revision，标记前再查活跃引用。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    key = idempotency_key(request, body.command_id)
    lib = resolve_library(library_id, scope)

    repo = AssetRepository()
    references = AssetReferenceRepository()
    idem = IdempotencyRepository("asset")
    processed = 0
    cleanup_objects = 0
    skipped: list[RecycleSkippedItem] = []

    async with session_scope(engine_of(request)) as db:
        # 统一锁顺序第一环：锁库根，再占幂等位、读候选、查引用、标清理。
        # 同库并发同键第二个请求会等这把锁，拿到锁后看到第一条已 succeeded
        # 的幂等回执，按 replay 原样返回。
        library_row = await lock_row(
            db,
            table="asset_library",
            scope={"tenant_id": scope.tenant_id, "library_id": lib},
        )
        if library_row is None:
            raise NotFoundError(message="素材库不存在或不在当前范围")
        scope_ws = getattr(scope, "workspace_id", None)
        if scope_ws and str(library_row.get("workspace_id") or "") != str(scope_ws):
            raise NotFoundError(message="素材库不存在或不在当前范围")

        # AS-14 幂等回执：request_payload 绑定操作者/库/确认/命令。幂等作用域
        # 用当前授权范围（tenant/workspace）而不带 library_id：若把库放进
        # scope_key，同一个 key 换库会被当成另一条新请求而不是异摘要 409 E0010；
        # 库仍写进请求摘要与 columns，换库必 mismatch。
        claim = await idem.begin(
            db,
            caller_service="asset",
            operation="asset.recycle.clear",
            idempotency_key=key,
            request_payload={
                "actor_id": scope.account_id,
                "library_id": lib,
                "confirm": bool(body.confirm),
                "command_id": body.command_id,
            },
            tenant_id=scope.tenant_id,
            workspace_id=scope_ws or library_row.get("workspace_id"),
            library_id=None,
        )
        if claim["state"] == "mismatch":
            raise IdempotencyKeyReusedError(
                message="同一 Idempotency-Key 的请求参数不同（异 hash）"
            )
        if claim["state"] == "in_flight":
            raise ConflictError(message="同一请求正在处理中，请稍后重试")
        if claim["state"] == "replay":
            cached = claim.get("response") or {}
            await db.commit()
            if not cached:
                raise DependencyUnavailableError(
                    message="幂等回执缺失，请重新发起清空或查询回收站状态"
                )
            # 原样返回保存的回执（含原 processed/skipped/cleanup_objects/note），
            # 不再扫描首次提交后新进入回收站的素材。
            return RecycleClearedView.model_validate(cached)

        # 确认闸放在幂等判定之后：同键异 confirm 属于异摘要，先命中 409 E0010；
        # 新键 confirm=false 才报参数错误，且未写业务行（占位随异常回滚）。
        if not body.confirm:
            raise ValidationError(
                message="清空回收站需要显式确认（confirm=true）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        cursor: str | None = None
        for _ in range(_CLEAR_MAX_PAGES):
            items, next_cursor = await repo.list_by_library_filtered_page(
                db,
                tenant_id=scope.tenant_id,
                library_id=lib,
                cursor=cursor,
                limit=_CLEAR_PAGE_SIZE,
                deleted_only=True,
                exclude_cleaning=True,
            )
            for asset in items:
                # 持库根锁后逐条重读主档：候选页里的 revision/status 可能已
                # 过期（例如另一条已提交的恢复把 deleted_at 清空）。不符就
                # 抛冲突整批回滚，绝不把已恢复素材的对象标成 deleting。
                fresh = await repo.get(
                    db, tenant_id=scope.tenant_id, asset_id=asset.asset_id
                )
                if (
                    fresh is None
                    or fresh.deleted_at is None
                    or fresh.status.value != AssetStatus.DELETED.value
                    or fresh.revision != asset.revision
                ):
                    raise ConflictError(
                        message="回收站素材状态已变化，本次清空已取消，请刷新后重试",
                        reason=ReasonCode.REVISION_CONFLICT,
                    )
                if await references.has_active_references(
                    db,
                    tenant_id=scope.tenant_id,
                    resource_type=RESOURCE_TYPE_ASSET,
                    resource_id=asset.asset_id,
                ):
                    skipped.append(
                        RecycleSkippedItem(
                            asset_id=asset.asset_id,
                            reason=SKIP_REASON_ACTIVE_REFERENCE,
                        )
                    )
                    continue
                marked = await repo.mark_objects_for_cleanup(
                    db,
                    tenant_id=scope.tenant_id,
                    asset_id=asset.asset_id,
                    expected_revision=fresh.revision,
                )
                cleanup_objects += marked
                if marked:
                    from sparkrise.common.outbox import OutboxRepository
                    from sparkrise.common.workflow import task_envelope

                    await OutboxRepository("asset").append(
                        db,
                        aggregate_type="asset_object_manifest",
                        aggregate_id=asset.asset_id,
                        aggregate_revision=fresh.revision,
                        event_type="asset.cleanup.requested",
                        payload=task_envelope(
                            owner="asset",
                            role="parse",
                            lane="media",
                            tenant_id=scope.tenant_id,
                            run_id=f"cleanup:{asset.asset_id}:{fresh.revision}",
                            workspace_id=workspace_of(scope),
                            library_id=asset.library_id,
                            payload={"tenant_id": scope.tenant_id, "asset_id": asset.asset_id},
                        ),
                        destination="sr.asset.cleanup.media",
                        tenant_id=scope.tenant_id,
                        workspace_id=workspace_of(scope),
                        library_id=asset.library_id,
                        business_node_id=asset.business_node_id or asset.library_id,
                    )
                processed += 1
            if next_cursor is None:
                break
            cursor = next_cursor
        else:
            # for/else：跑满上限仍未到底 → 回滚整批，不做部分清空
            raise ValidationError(
                message=(
                    f"回收站素材超过单次清空上限（{_CLEAR_MAX_PAGES} 页 × "
                    f"{_CLEAR_PAGE_SIZE} 条），本次未做任何修改"
                ),
                reason=ReasonCode.VALIDATION_FAILED,
            )

        detail = (
            f"已清空 {processed} 条回收站素材，"
            f"{cleanup_objects} 个对象进入待清理（status=deleting）"
        )
        if skipped:
            detail += f"；{len(skipped)} 条因仍被活跃引用被跳过（留在回收站）"
        view = RecycleClearedView(
            status="cleared",
            processed=processed,
            skipped=skipped,
            cleanup_objects=cleanup_objects,
            note=f"{detail}；对象清理由运维 GC 按保留期执行",
        )
        # 回执与业务标记同一 UoW 提交：提交前抛错（冲突/超限）整批回滚，
        # 幂等占位也一并回滚，同键可重试。
        await idem.commit_result(
            db,
            record_id=claim["record_id"],
            owner_token=claim["owner_token"],
            http_status=200,
            response=view.model_dump(),
        )
        await db.commit()
    return view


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


async def _ensure_first_version(
    db: Any, tenant_id: str, asset: Any, file_key: str, sha256: bytes
) -> Any:
    """BUG-04 历史兼容：给缺 ``current_version_id`` 的旧主档补首版指针，返回最新主档行。

    只在该素材**一个版本都没有**时建 v1 并回填；已有版本则取最早版本回填，
    绝不用「最大版本」或主档旧键猜测（66 §27.3 第 4 条）。
    """
    versions = AssetVersionRepository()
    rows = await versions.list_for_asset(db, tenant_id=tenant_id, asset_id=asset.asset_id)
    if rows:
        first = min(rows, key=lambda v: int(v.version_no))
        vid = first.version_id
    else:
        created = await versions.create(
            db,
            tenant_id=tenant_id,
            workspace_id=asset.workspace_id,
            library_id=asset.library_id,
            asset_id=asset.asset_id,
            file_key=file_key,
            sha256=sha256,
            operator=asset.uploader,
            object_id=str(getattr(asset, "object_id", "") or file_key),
            mime="application/octet-stream",
            business_node_id=asset.business_node_id or "",
            size_bytes=int(asset.size_bytes or 0),
            note="首版（BUG-04 补登记）",
        )
        vid = created.version_id
    await AssetRepository().set_current_version(
        db,
        tenant_id=tenant_id,
        asset_id=asset.asset_id,
        version_id=vid,
        expected_revision=asset.revision,
    )
    return await AssetRepository().get(db, tenant_id=tenant_id, asset_id=asset.asset_id)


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


def _license_view(row: dict[str, Any]) -> LicenseView:
    return LicenseView(
        license_id=str(row["license_id"]),
        asset_version_id=str(row["asset_version_id"]),
        license_version=int(row["license_version"]),
        commercial=bool(row["commercial"]),
        valid_from=row["valid_from"],
        valid_until=row["valid_until"],
        channels=list(row["channels"] or []),
        rights_holder=str(row["rights_holder"]),
        evidence_object_id=row["evidence_object_id"],
        status=str(row["status"]),
        revision=row["revision"],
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
