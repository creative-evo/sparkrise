"""conversation 模块客户路由（本人私有对话）。

依据 `03` **§2.1 R-CHAT-01 私有对话资源族（WL-065）**（line 137-150）：

| ID | 方法/路径 | 状态码 | 本文件 |
| --- | --- | --- | --- |
| CH-01 | ``GET/POST /conversations`` | 200 / 201 | ✅ |
| CH-02 | ``GET/PATCH/DELETE /conversations/{id}`` | 200 ×3 | ✅ |
| CH-03 | ``GET /conversations/{id}/messages`` | 200 | ✅ |
| CH-04 | ``POST /conversations/{id}/turns`` | 202 | ✅ |
| CH-05 | ``GET /conversations/{id}/turns/{turn_id}`` | 200 | ✅ |
| CH-06 | ``POST /conversations/{id}/turns/{turn_id}/cancel`` | 202 | ✅ |
| CH-07 | ``GET /conversations/{id}/turns/{turn_id}/events`` | SSE | ✅ |
| CH-08 | ``POST /conversations/{id}/quotes`` | **503** | ✅ |
| CH-09 | ``POST /conversations/{id}/copy-previews`` | 201 | ✅ |
| CH-10 | ``GET /conversations/{id}/deletion-status`` | 200 | ✅ |

## CH-07 源事件与恢复

共用受管source observation stream：当前节点/本人授权、签名cursor、已提交事件、
严格8KiB批次、墓碑/epoch复核及有界配额。缺持久run的历史轮次不能流式重放。
SQL只读轮询是当前实现，容量和代理行为仍需真实验收；不向Redis复制私聊正文。

## 三条贯穿全部接口的约束

### 1. 本人私有：所有查询带 ``owner_account_id``，且取自认证上下文

`03` §11：「每个读写/子资源先按可信 tenant + 当前 account + conversation
限定，**owner 字段不接受客户端赋值**」「所有权永不转让」。
所以请求模型里没有 ``owner_account_id``，仓储层 ``get_for_owner`` /
``list_for_owner`` 在 SQL 里过滤。

### 2. 越权与不存在统一 404

`03` §11：「不可访问与不存在统一 404」。若越权回 403，攻击者就能用
状态码差异枚举「别人有没有这个会话」。

### 3. 能力校验只用于「发起」类动作

`03` §11 原文：「新对话/发送/报价/复制预览需要此能力；**历史读/改标题/
归档/删除和停止本人的已接受轮次不因该能力撤回而拒绝**，仍需当前身份/
节点与所有权」。所以只有 CH-01 创建、CH-04、CH-08、CH-09 校验
``conversation_use``，其余只做所有权守卫。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    ForbiddenError,
    NotFoundError,
    PolicyNotConfiguredError,
    ReasonCode,
    UnauthenticatedError,
    ValidationError,
)
from sparkrise.common.auth.observations import read_scope, ensure_private_root
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.common.contracts.run_refs import run_refs
from sparkrise.modules.conversation.infrastructure.persistence.repositories import (
    ConversationMessageRepository,
    ConversationRepository,
    ConversationTurnRepository,
)

router = APIRouter(prefix="/api/v1/conversation", tags=["conversation"])

#: 单条会话输入的字符/字节上限（`03` §11：「≤8000字符且UTF-8≤32768字节」）
MAX_CONTENT_CHARS = 8000
MAX_CONTENT_BYTES = 32768

#: 复制预览有效期（`03` §11：「≤10分钟到期」）
COPY_PREVIEW_TTL_SECONDS = 600

#: 删除后带出的保留说明。**原文措辞，不要软化**——
#: `03` §11 明确「非删除所有备份承诺」，前端不得理解成「已彻底删除」。
RETENTION_NOTE = (
    "删除已受理：正文立即不可读，在线消息与事件由清理任务按 purge_after 异步清理；"
    "备份副本按其保留期到期，本操作不承诺已同步删除所有备份"
)

#: SSE 轮询间隔（秒）。生产换 Redis pub/sub 后此常量不再需要。
SSE_POLL_INTERVAL_SECONDS = 0.5

#: 单批 SSE 载荷上限（`03` §11：「每批上限 8KiB」）
SSE_BATCH_MAX_BYTES = 8192

#: 脱敏后的占位文本。**不用仓储里的 ``[REDACTED]`` 原文透传**——
#: 路由层再兜一次，避免别处脱敏时漏清 content_text 就把原文回给前端。
REDACTED_PLACEHOLDER = "[该条消息已脱敏]"


# ---------------------------------------------------------------------------
# 依赖：从认证上下文取范围
# ---------------------------------------------------------------------------


class Scope:
    """当前请求的已核验范围。**全部来自 ``request.state.auth``。**"""

    __slots__ = ("tenant_id", "account_id", "workspace_id", "library_id", "capabilities")

    def __init__(
        self,
        tenant_id: str,
        account_id: str,
        workspace_id: str | None,
        library_id: str | None,
        capabilities: frozenset[str],
    ) -> None:
        self.tenant_id = tenant_id
        self.account_id = account_id
        self.workspace_id = workspace_id
        self.library_id = library_id
        self.capabilities = capabilities

    def require(self, cap: str) -> None:
        """能力校验。**读网关注入的 capabilities，不按 UI 推断。**"""
        if cap not in self.capabilities:
            raise ForbiddenError(
                message=f"需要能力 {cap}", reason=ReasonCode.AUTH_SCOPE_MISSING
            )

    def location(self) -> tuple[str, str]:
        """``(workspace_id, library_id)``：会话表两列 NOT NULL，是范围不是资源。

        `03` §11：「创建固定授权库/节点」——由当前会话范围决定，
        不能让客户端在 body 里指定，否则可以把会话建进别人的库。
        """
        if not self.workspace_id or not self.library_id:
            raise ValidationError(
                message="当前会话未选定工作空间/素材库，请先在页头切换",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )
        return self.workspace_id, self.library_id


def current_scope(request: Request) -> Scope:
    """从中间件注入的 auth 上下文构造范围。"""
    auth = getattr(request.state, "auth", None)
    if auth is None:
        raise UnauthenticatedError(message="未登录")
    actor = getattr(auth, "actor", None)
    if actor is None:
        raise UnauthenticatedError(message="会话缺少执行者上下文，请先登录")
    sc = getattr(actor, "scope", None)
    tenant_id = getattr(sc, "tenant_id", None)
    account_id = getattr(actor, "actor_id", None)
    if not tenant_id or not account_id:
        raise UnauthenticatedError(message="会话缺少租户上下文，请先选择租户")
    return Scope(
        tenant_id=str(tenant_id),
        account_id=str(account_id),
        workspace_id=getattr(sc, "workspace_id", None),
        library_id=getattr(sc, "library_id", None),
        capabilities=frozenset(getattr(actor, "capabilities", None) or ()),
    )


def _revision_header(request: Request) -> int | None:
    """解析 ``If-Match: "<revision>"``，缺失返回 ``None`` 由调用方决定是否必需。"""
    raw = request.headers.get("if-match")
    if raw is None:
        return None
    try:
        return int(raw.strip().strip('"'))
    except ValueError as exc:
        raise ValidationError(
            message="If-Match 必须是整数 revision",
            reason=ReasonCode.REVISION_CONFLICT,
        ) from exc


def _require_revision(request: Request) -> int:
    rev = _revision_header(request)
    if rev is None:
        raise ValidationError(
            message="缺少 If-Match 头（需携带当前 revision）",
            reason=ReasonCode.REVISION_CONFLICT,
            http_status=428,
        )
    return rev


# ---------------------------------------------------------------------------
# 响应模型（**显式白名单**）
# ---------------------------------------------------------------------------


class ConversationView(BaseModel):
    """`CH-01` / `CH-02`：会话。

    **不含 ``scope_snapshot``**：那是创建时的授权范围存证（内部取证用），
    前端只需要 ``workspace_id`` / ``library_id`` 就够渲染面包屑。
    也不含 ``owner_account_id``——会话永远是本人的，回传它没有意义。
    """

    model_config = ConfigDict(extra="forbid")

    conversation_id: str
    title: str
    status: str
    workspace_id: str
    library_id: str
    business_node_id: str
    created_at: datetime
    revision: RevisionInt


class ConversationPage(BaseModel):
    """`CH-01` GET：本人会话列表（游标分页）。"""

    model_config = ConfigDict(extra="forbid")

    items: list[ConversationView]
    next_cursor: str | None


class MessageView(BaseModel):
    """`CH-03`：已提交消息。

    `03` §2.1 CH-03 原文：「只读本人**已提交**消息；**无 system/tool/思维链**」——
    所以 ``role`` 只可能是 ``user`` / ``assistant``，``system``/``tool`` 在
    仓储查询就被挡掉（见 ``_list_messages``）。
    """

    model_config = ConfigDict(extra="forbid")

    message_id: str
    turn_id: str
    seq: str
    revision: RevisionInt
    conversation_id: str
    role: str
    status: str
    content_text: str
    citations: list[Any]
    redacted_at: datetime | None
    created_at: datetime


class MessagePage(BaseModel):
    """`CH-03`：消息页。``next_cursor`` 就是本批最后一行的 ``seq``，前端直接续拉。"""

    model_config = ConfigDict(extra="forbid")

    items: list[MessageView]
    next_cursor: str | None
    has_more: bool


class TurnView(BaseModel):
    """`CH-05`：轮次安全状态。**不返回工具栈/上下文 hash/内部运行引用。**"""

    model_config = ConfigDict(extra="forbid")

    turn_id: str
    conversation_id: str
    turn_no: int
    status: str
    failure_code: str | None
    created_at: datetime
    revision: RevisionInt


class TurnAcceptedResponse(BaseModel):
    """`CH-04`：私有 turn 已受理（202）。

    前端拿 ``events_url`` 去订阅，或拿 ``status_url`` 轮询。
    **202 不等于模型已回答**。``run_id`` 是轮次 id（轮次与 run 一一对应）。
    """

    model_config = ConfigDict(extra="forbid")

    turn_id: str
    conversation_id: str
    turn_no: int
    status: str
    turn_url: str
    owner_service: str
    run_id: str
    status_url: str
    events_url: str


class CancelResponse(BaseModel):
    """`CH-06`：停止回执。

    ``status`` 为 ``cancelled`` 时表示**本域已停止写**；供应商侧是否已计费
    由对账决定，所以带 ``note`` 明确「不伪报退款」。
    """

    model_config = ConfigDict(extra="forbid")

    turn_id: str
    status: str
    note: str


class CopyPreviewResponse(BaseModel):
    """`CH-09`：10 分钟内有效的复制预览凭据。

    **原文不上 URL/token**（`03` §11）：``copy_token`` 是随机不透明串，
    所选文本只存在服务端缓存里，凭 token 去目标域兑换。
    """

    model_config = ConfigDict(extra="forbid")

    copy_token: str
    conversation_id: str
    message_id: str
    selected_text_hash: str
    target_business_node_id: str
    expires_at: datetime
    expires_in_seconds: int


class DeletionStatusView(BaseModel):
    """`CH-10`：删除进度。**只有进度与保留说明，没有已删正文。**"""

    model_config = ConfigDict(extra="forbid")

    conversation_id: str
    status: str
    deleted_at: datetime | None
    purge_after: datetime | None
    purged_at: datetime | None
    body_readable: bool
    retention_note: str


class DeleteConversationResponse(BaseModel):
    """`CH-02` DELETE：**删除已受理（202）**。

    `03` §11 原文：「删即拒读正文，**异步清理，非删除所有备份承诺**」。
    所以这里是「受理」而不是「已完成」，且必须把保留说明原话带给前端——
    否则用户会理解成「已经彻底删干净了」，那是合规表述问题，不是技术细节。
    """

    model_config = ConfigDict(extra="forbid")

    conversation_id: str
    status: str
    deleted_at: datetime
    purge_after: datetime | None
    revision: RevisionInt
    retention_note: str
    owner_service: str
    run_id: str
    status_url: str
    events_url: str


class QuotationView(BaseModel):
    """`CH-08`：对话报价。

    **当前恒不返回**——见 ``request_conversation_quote`` 的 503 说明。
    保留模型是为了 OpenAPI 契约完整（`03` §2.1 CH-08 是有报价返回的）。
    """

    model_config = ConfigDict(extra="forbid")

    action_key: str
    model_version_id: str
    points: str
    currency: str
    expires_at: datetime


# ---------------------------------------------------------------------------
# 请求模型（**没有 owner_account_id / tenant_id 字段**）
# ---------------------------------------------------------------------------


class CreateConversationRequest(BaseModel):
    """`CH-01` POST：新建会话。

    `03` §2.1：「新建不接受 owner」——所以只有标题，库/节点来自会话范围。
    """

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    business_node_id: str = Field(min_length=1, max_length=150)


class PatchConversationRequest(BaseModel):
    """`CH-02` PATCH：只改标题/归档。

    `31` §15：PATCH 字段缺省 = 不改；空 PATCH 拒绝。
    """

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=200)
    archived: bool | None = None


class TurnCreateRequest(BaseModel):
    """`CH-04` POST：发起一轮对话。

    `03` §2.1 原文：「不收 owner/history 数组」——历史由服务端按固定前缀
    构造。``quote`` 是有效报价（`§11`：没有有效策略拒真付费）。
    """

    model_config = ConfigDict(extra="forbid")

    content_text: str = Field(min_length=1)
    quote: dict[str, Any] = Field(description="有效报价；无有效策略时拒绝")


class CopyPreviewRequest(BaseModel):
    """`CH-09` POST：复制所选文本到目标节点（生成预览，不直接写业务）。"""

    model_config = ConfigDict(extra="forbid")

    message_id: str = Field(min_length=1, max_length=150)
    selected_text_offset: int = Field(default=0, ge=0)
    selected_text_length: int = Field(gt=0)
    target_business_node_id: str = Field(min_length=1, max_length=150)


# ---------------------------------------------------------------------------
# 内部小工具
# ---------------------------------------------------------------------------


def _conversation_view(row: dict[str, Any]) -> ConversationView:
    return ConversationView(
        conversation_id=str(row["conversation_id"]),
        title=str(row["title"]),
        status=str(row["status"]),
        workspace_id=str(row.get("workspace_id") or ""),
        library_id=str(row.get("library_id") or ""),
        business_node_id=str(row.get("business_node_id") or ""),
        created_at=row["created_at"],
        revision=int(row["revision"]),
    )


def _encode_cursor(created_at: datetime, conversation_id: str) -> str:
    return f"{created_at.isoformat()}|{conversation_id}"


def _decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        ts, cid = cursor.rsplit("|", 1)
        return datetime.fromisoformat(ts), cid
    except Exception as exc:  # noqa: BLE001
        raise ValidationError(
            message="游标格式非法，请重新拉取列表",
            reason=ReasonCode.CURSOR_EXPIRED,
        ) from exc


async def _load_conversation(
    db, scope: Scope, conversation_id: str, *, allow_deleted: bool = False
) -> dict[str, Any]:
    """取本人会话；不存在/越权/已删统一 404。"""
    repo = ConversationRepository()
    row = await repo.get_for_owner(
        db,
        tenant_id=scope.tenant_id,
        owner_account_id=scope.account_id,
        conversation_id=conversation_id,
    )
    if row is None:
        raise NotFoundError(message="会话不存在")
    if row["deleted_at"] is not None and not allow_deleted:
        # `03` §11：「删即拒读正文」——删除后连会话壳都不再可读
        raise NotFoundError(message="会话不存在")
    return row


def _check_content(content_text: str) -> None:
    """会话输入边界：≤8000 字符且 UTF-8 ≤32768 字节（`03` §11）。"""
    if len(content_text) > MAX_CONTENT_CHARS:
        raise ValidationError(
            message=f"内容超长：最多 {MAX_CONTENT_CHARS} 字符",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if len(content_text.encode("utf-8")) > MAX_CONTENT_BYTES:
        raise ValidationError(
            message=f"内容超长：UTF-8 最多 {MAX_CONTENT_BYTES} 字节",
            reason=ReasonCode.VALIDATION_FAILED,
        )


# ---------------------------------------------------------------------------
# CH-01 会话列表 / 新建
# ---------------------------------------------------------------------------


@router.get("/conversations", response_model=ConversationPage)
async def list_conversations(
    request: Request,
    after_seq: str | None = Query(default=None, max_length=256),
    limit: int = Query(default=50, ge=1, le=200),
) -> ConversationPage:
    """`CH-01` GET：本人会话列表。

    **不校验 ``conversation_use``**——能力被撤回后历史仍可读（`03` §11）。
    但 ``owner_account_id`` 过滤是硬性的，撤回能力的人也只能看到自己的。

    ## 为什么 ``after_seq`` 是字符串而不是整数

    消息表有真正的 ``seq`` 序号列（`CH-03` 的 ``after_seq`` 是 int），
    但**会话表没有 seq 列**（PK 是不透明 ``conversation_id``，只有
    ``next_message_seq`` 这种计数器，不能当排序键）。硬把 ``after_seq``
    定义成整数就只能靠 ``created_at`` 截断，同一微秒建的两条会**静默漏行**。
    所以这里沿用同一参数名保持前端一致，值是「排序键编码」
    ``<created_at ISO>|<conversation_id>``。

    **``after_seq`` 对 CH-01 是不透明游标，前端不得解析或构造，只能把
    ``next_cursor`` 原样回传。** 格式属服务端实现细节，后续可能演进
    （例如随 DDL 补上真实序号列）；一旦前端开始拼这个字符串，服务端就改不动了。
    """
    from sparkrise.common.db import session_scope

    allowed = await read_scope(request)
    scope = current_scope(request)
    repo = ConversationRepository()
    state = request.app.state.sr

    after_ts, after_id = (None, None)
    if after_seq:
        after_ts, after_id = _decode_cursor(after_seq)

    async with session_scope(state.engine) as db:
        rows = await repo.list_for_owner(
            db,
            tenant_id=scope.tenant_id,
            owner_account_id=scope.account_id,
            workspace_id=allowed.workspace_id,
            library_id=allowed.library_id,
            allowed_node_ids=allowed.node_ids,
            after_created_at=after_ts,
            after_conversation_id=after_id,
            limit=limit + 1,
        )
        await db.commit()

    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = (
        _encode_cursor(page[-1]["created_at"], str(page[-1]["conversation_id"]))
        if has_more and page
        else None
    )
    return ConversationPage(
        items=[_conversation_view(r) for r in page], next_cursor=next_cursor
    )


async def _node_in_library(
    request: Request, tenant_id: str, library_id: str, workspace_id: str | None, node_id: str
) -> bool:
    """D-2：节点是否属于当前库（未删除）。经 asset 发布的 typed port 查询，
    不直接碰 asset_business_node 表（模块表隔离）。"""
    ports = getattr(getattr(request.app.state, "sr", None), "ports", None)
    lookup = getattr(ports, "business_node_lookup", None) if ports is not None else None
    if lookup is None:
        raise DependencyUnavailableError(
            message="业务节点查询不可用", reason=ReasonCode.DEPENDENCY_TIMEOUT
        )
    return await lookup.node_exists(
        tenant_id=tenant_id,
        library_id=library_id,
        node_id=node_id,
        workspace_id=workspace_id,
    )


@router.post("/conversations", response_model=ConversationView, status_code=201)
async def create_conversation(
    body: CreateConversationRequest, request: Request
) -> ConversationView:
    """`CH-01` POST：新建会话。

    库/节点由服务端按当前会话范围固定（`03` §2.1：「创建固定授权库/节点」）。
    ``scope_snapshot`` 落一份创建时的范围存证：之后用户切库，历史会话
    仍能证明「当时是在哪个范围里建的」。
    """
    from sparkrise.common.db import session_scope

    allowed = await read_scope(request)
    scope = current_scope(request)
    scope.require("conversation_use")
    workspace_id, library_id = scope.location()
    repo = ConversationRepository()
    state = request.app.state.sr

    # D-2：`allowed.node_ids` 来自 account_membership_scope 的 business_node
    # grant；但自助注册/开通流程只种了 library 级 grant（见
    # authorization_port.py「已知边界」），导致「库内正常节点」永远不在集合里 →
    # 新建会话 100% 404。这里改用 asset 模块自己的 read 端口（不跨表查
    # asset_business_node）：有节点级授权时仍以授权集合为准，否则按「节点在
    # 本库存在、未删除、属于当前租户/库/工作区」复核——与 AS-32 同口径。
    node_exists = False
    if allowed.node_ids and body.business_node_id not in allowed.node_ids:
        node_exists = False
    elif allowed.node_ids:
        node_exists = True
    else:
        node_exists = await _node_in_library(request, scope.tenant_id, library_id, workspace_id, body.business_node_id)
    if not node_exists:
        raise NotFoundError(message="节点不存在")

    async with session_scope(state.engine) as db:
        created = await repo.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_id,
            library_id=library_id,
            business_node_id=body.business_node_id,
            owner_account_id=scope.account_id,
            title=body.title,
            scope_snapshot={
                "tenant_id": scope.tenant_id,
                "account_id": scope.account_id,
                "workspace_id": workspace_id,
                "library_id": library_id,
                "business_node_id": body.business_node_id,
            },
        )
        row = await repo.get_for_owner(
            db,
            tenant_id=scope.tenant_id,
            owner_account_id=scope.account_id,
            conversation_id=str(created["conversation_id"]),
        )
        await db.commit()

    if row is None:
        raise NotFoundError(message="会话不存在")
    return _conversation_view(row)


# ---------------------------------------------------------------------------
# CH-02 会话详情 / 改名归档 / 删除
# ---------------------------------------------------------------------------


@router.get("/conversations/{conversation_id}", response_model=ConversationView)
async def get_conversation(
    conversation_id: str, request: Request
) -> ConversationView:
    """`CH-02` GET。**不校验能力**：能力撤回不影响读本人历史。"""
    from sparkrise.common.db import session_scope

    await ensure_private_root(request, conversation_id)
    scope = current_scope(request)
    state = request.app.state.sr
    async with session_scope(state.engine) as db:
        row = await _load_conversation(db, scope, conversation_id)
        await db.commit()
    return _conversation_view(row)


@router.patch("/conversations/{conversation_id}", response_model=ConversationView)
async def patch_conversation(
    conversation_id: str, body: PatchConversationRequest, request: Request
) -> ConversationView:
    """`CH-02` PATCH：改标题 / 归档。

    `If-Match` 必填：并发改名（多标签页）时后到者必须看到 409 而不是
    静默覆盖。
    """
    from sparkrise.common.db import session_scope

    await ensure_private_root(request, conversation_id)
    scope = current_scope(request)
    expected = _require_revision(request)
    repo = ConversationRepository()
    state = request.app.state.sr

    assignments: dict[str, Any] = {}
    if body.title is not None:
        assignments["title"] = body.title
    if body.archived is not None:
        assignments["status"] = "archived" if body.archived else "active"
    if not assignments:
        # `31` §15：空 PATCH 拒绝——否则调用方会以为「改成功了」
        raise ValidationError(
            message="没有要修改的字段（title / archived 至少给一个）",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    async with session_scope(state.engine) as db:
        await _load_conversation(db, scope, conversation_id)
        await repo.patch_fields(
            db,
            tenant_id=scope.tenant_id,
            conversation_id=conversation_id,
            expected_revision=expected,
            assignments=assignments,
        )
        fresh = await _load_conversation(db, scope, conversation_id)
        await db.commit()
    return _conversation_view(fresh)


@router.delete(
    "/conversations/{conversation_id}",
    response_model=DeleteConversationResponse,
    status_code=202,
)
async def delete_conversation(
    conversation_id: str, request: Request
) -> DeleteConversationResponse:
    """`CH-02` DELETE：**异步清理已受理（202）**。

    ## 为什么是 202 而不是 200/204

    `03` §11：「删即拒读正文，**异步清理，非删除所有备份承诺**」。
    正文的不可读是**立即**的，但清理是异步的，备份删除更不在本操作承诺内。
    202 精确表达「已受理、未完成」，配合 ``retention_note`` 把保留边界
    原话传给用户。用 200/204 会让前端提示「已删除」，属于过度承诺。
    """
    from sparkrise.common.db import session_scope

    await ensure_private_root(request, conversation_id)
    scope = current_scope(request)
    expected = _require_revision(request)
    repo = ConversationRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        row = await _load_conversation(db, scope, conversation_id)
        if row["deleted_at"] is not None:
            # 已删：幂等回原删除时间，重试不该看到不同结果
            await db.commit()
            return DeleteConversationResponse(
                conversation_id=conversation_id,
                status=str(row["status"]),
                deleted_at=row["deleted_at"],
                purge_after=row.get("purge_after"),
                revision=int(row["revision"]),
                retention_note=RETENTION_NOTE,
                # 清理没有 run：run_id 用会话 id，观测端点读会话的
                # purged_at/status（「已受理删除」≠「已清完」）。
                **run_refs("conversation", conversation_id),
            )
        await repo.soft_delete(
            db,
            tenant_id=scope.tenant_id,
            conversation_id=conversation_id,
            expected_revision=expected,
        )
        fresh = await repo.get_for_owner(
            db,
            tenant_id=scope.tenant_id,
            owner_account_id=scope.account_id,
            conversation_id=conversation_id,
        )
        await db.commit()

    if fresh is None or fresh["deleted_at"] is None:
        raise ConflictError(
            message="删除未生效，请刷新后重试",
            reason=ReasonCode.REVISION_CONFLICT,
        )
    return DeleteConversationResponse(
        conversation_id=conversation_id,
        status=str(fresh["status"]),
        deleted_at=fresh["deleted_at"],
        purge_after=fresh.get("purge_after"),
        revision=int(fresh["revision"]),
        retention_note=RETENTION_NOTE,
        **run_refs("conversation", conversation_id),
    )


# ---------------------------------------------------------------------------
# CH-03 消息列表（游标 after_seq）
# ---------------------------------------------------------------------------


@router.get(
    "/conversations/{conversation_id}/messages", response_model=MessagePage
)
async def list_messages(
    conversation_id: str,
    request: Request,
    after_seq: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
) -> MessagePage:
    """`CH-03`：本人已提交消息，游标 ``after_seq`` 递增拉取。

    ## 三类消息不出去

    - ``role`` 为 ``system`` / ``tool``：`03` §2.1 原文「无 system/tool/思维链」
    - ``status='streaming'``：还没提交的中间态，读出会看到半句话
    - 已脱敏（``status='redacted'``）：**回占位文本而非原文**

    脱敏在路由层再判一次而不是只信仓储：仓储的 ``redact`` 会同时改
    ``content_text`` 和 ``status``，但如果将来有别的脱敏路径只改其一会漏。
    """
    from sqlalchemy import text

    from sparkrise.common.db import session_scope

    await ensure_private_root(request, conversation_id)
    scope = current_scope(request)
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        await _load_conversation(db, scope, conversation_id)
        rows = (
            await db.execute(
                text(
                    "SELECT message_id, turn_id, seq, role, status,"
                    " content_text, citations, redacted_at, created_at, revision"
                    "  FROM conversation_conversation_message"
                    " WHERE tenant_id = :t AND owner_account_id = :o"
                    "   AND conversation_id = :c AND seq > :after"
                    "   AND role IN ('user', 'assistant')"
                    "   AND status <> 'streaming'"
                    " ORDER BY seq LIMIT :lim"
                ),
                {
                    "t": scope.tenant_id,
                    "o": scope.account_id,
                    "c": conversation_id,
                    "after": after_seq,
                    "lim": limit + 1,
                },
            )
        ).mappings().all()
        await db.commit()

    has_more = len(rows) > limit
    page = rows[:limit]
    items = [
        MessageView(
            message_id=str(r["message_id"]),
            turn_id=str(r["turn_id"]),
            seq=str(r["seq"]),
            revision=int(r["revision"]),
            conversation_id=conversation_id,
            role=str(r["role"]),
            status=str(r["status"]),
            content_text=(
                REDACTED_PLACEHOLDER
                if str(r["status"]) == "redacted"
                else str(r["content_text"] or "")
            ),
            citations=_json_list(r["citations"]),
            redacted_at=r["redacted_at"],
            created_at=r["created_at"],
        )
        for r in page
    ]
    return MessagePage(
        items=items,
        next_cursor=str(page[-1]["seq"]) if page else None,
        has_more=has_more,
    )


def _json_list(raw: Any) -> list[Any]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except Exception:  # noqa: BLE001
            return []
        return parsed if isinstance(parsed, list) else []
    return []


# ---------------------------------------------------------------------------
# CH-04 发起一轮对话（唯一活动槽）
# ---------------------------------------------------------------------------


@router.post(
    "/conversations/{conversation_id}/turns",
    response_model=TurnAcceptedResponse,
    status_code=202,
)
async def create_turn(
    conversation_id: str, body: TurnCreateRequest, request: Request
) -> TurnAcceptedResponse:
    """CH-04: refuse new paid turns until server quotes and AI governance are wired.

    Ownership and revision remain checked before disclosing capability status.
    B in report 55 owns durable dispatch, frozen inputs and the original-call
    budget/settlement path; accepting a client quote cannot enable that path.
    """
    from sparkrise.common.db import session_scope

    await ensure_private_root(request, conversation_id)
    scope = current_scope(request)
    scope.require("conversation_use")
    _check_content(body.content_text)
    expected = _require_revision(request)
    async with session_scope(request.app.state.sr.engine) as db:
        conv = await _load_conversation(db, scope, conversation_id)
        if str(conv["status"]) != "active":
            raise ConflictError(message="会话当前不可发送新问题", reason=ReasonCode.VALIDATION_FAILED)
        if int(conv["revision"]) != expected:
            raise ConflictError(message="会话已被修改，请刷新后重试", reason=ReasonCode.REVISION_CONFLICT)
    raise PolicyNotConfiguredError(
        message="对话功能尚未开通（有效报价及统一AI执行链未接通），未受理本轮问题",
        reason=ReasonCode.POLICY_MISSING,
    )


# ---------------------------------------------------------------------------
# CH-05 轮次详情
# ---------------------------------------------------------------------------


@router.get(
    "/conversations/{conversation_id}/turns/{turn_id}",
    response_model=TurnView,
)
async def get_turn(conversation_id: str, turn_id: str, request: Request, response: Response) -> TurnView:
    from sparkrise.common.auth.observations import read_observation, cursor_header
    observed, _ = await read_observation(request, "conversation", turn_id,
                                          conversation_id=conversation_id, turn_id=turn_id)
    cursor_header(request, response, observed)
    return TurnView.model_validate(observed.turn_view)


# ---------------------------------------------------------------------------
# CH-06 停止轮次
# ---------------------------------------------------------------------------


@router.post(
    "/conversations/{conversation_id}/turns/{turn_id}/cancel",
    response_model=CancelResponse,
    status_code=202,
)
async def cancel_turn(
    conversation_id: str, turn_id: str, request: Request
) -> CancelResponse:
    """`CH-06`：请求停止本人的已接受轮次。

    ## 两件事不能做

    1. **不伪报退款/未计费**——`03` §2.1 CH-06 原文「外部 unknown 保留对账，
       不伪报退款」。这里只改本域状态，一句钱的话都不说。
    2. **不校验 ``conversation_use``**——`03` §11 明确「停止本人的已接受
       轮次不因该能力撤回而拒绝」，否则撤权后用户无法止损。

    ## 幂等

    已终态再点取消 → 回当前状态（202），不再改状态。
    """
    from sparkrise.common.db import session_scope

    await ensure_private_root(request, conversation_id)
    scope = current_scope(request)
    turn_repo = ConversationTurnRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        await _load_conversation(db, scope, conversation_id)
        row = await turn_repo.get(
            db, tenant_id=scope.tenant_id, turn_id=turn_id
        )
        if row is None or str(row["conversation_id"]) != conversation_id:
            raise NotFoundError(message="轮次不存在")

        status = str(row["status"])
        if status in {"succeeded", "failed", "cancelled"}:
            await db.commit()
            return CancelResponse(
                turn_id=turn_id,
                status=status,
                note="轮次已终结，未做改动",
            )

        await turn_repo.finish(
            db,
            tenant_id=scope.tenant_id,
            turn_id=turn_id,
            status="cancelled",
            expected_revision=int(row["revision"]),
        )
        await db.commit()

    return CancelResponse(
        turn_id=turn_id,
        status="cancelled",
        note="已停止本域写入；供应商侧是否计费以对账结果为准",
    )


# ---------------------------------------------------------------------------
# CH-07 轮次事件流（SSE）
# ---------------------------------------------------------------------------


@router.get("/conversations/{conversation_id}/turns/{turn_id}/events")
async def stream_turn_events(conversation_id: str, turn_id: str, request: Request):
    from sparkrise.common.transport.observation_stream import stream_observation
    return await stream_observation(request, "conversation", turn_id,
                                    conversation_id=conversation_id, turn_id=turn_id)


# ---------------------------------------------------------------------------
# CH-08 对话报价
# ---------------------------------------------------------------------------


@router.post(
    "/conversations/{conversation_id}/quotes",
    response_model=QuotationView,
)
async def request_conversation_quote(
    conversation_id: str, request: Request
) -> QuotationView:
    """`CH-08`：对话报价——**尚未定价，一律 503 ``E0011``**。

    ## 为什么这里必须拒绝而不是返回一个价

    `03` §11 原文：「conversation.reply 是新已注册动作，但价格/开通/供应商
    合同未验证；**没有有效策略拒真付费，不能套视频价格/猜 0 点**」。

    返回 0 点会让对话免费跑而预算账户一分不扣；套视频价格是错价。
    两种都是「算错钱」，属于宁可不可用也不能错。

    ## 前端怎么区分「暂不可用」和「系统故障」

    靠错误码，不靠新增字段：``code == "E0011"`` 就是「功能未开通」，
    ``E0006/E0007`` 才是故障。错误信封是 `03` §1 / `31` §17 冻结的四字段
    （``code``/``message``/``data``/``trace_id``），`ErrorEnvelope` 又是
    ``extra="forbid"``，所以**不能**在这里塞 ``retryable`` 之类的自定义字段——
    要加得先改 `common/contracts/errors.py` 的全局信封，属跨模块契约变更。
    ``data.reason == "POLICY_MISSING"`` 也把原因精确到了「策略未配置」。

    策略在

    （`03` §15 业务 CFG031）配好并有已激活的 ``conversation.reply``
    定价后，本接口改为读策略返回真实报价——届时不需要改路径与 DTO。
    """
    from sparkrise.common.db import session_scope

    await ensure_private_root(request, conversation_id)
    scope = current_scope(request)
    scope.require("conversation_use")
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        # 仍先做所有权与存在性校验：无权用户不该知道「这里缺策略」
        await _load_conversation(db, scope, conversation_id)
        await db.commit()

    raise PolicyNotConfiguredError(
        message="对话功能尚未开通（计费策略未配置），暂不接受付费对话请求",
        reason=ReasonCode.POLICY_MISSING,
    )


# ---------------------------------------------------------------------------
# CH-09 复制预览
# ---------------------------------------------------------------------------


@router.post(
    "/conversations/{conversation_id}/copy-previews",
    response_model=CopyPreviewResponse,
    status_code=201,
)
async def create_copy_preview(
    conversation_id: str, body: CopyPreviewRequest, request: Request
) -> CopyPreviewResponse:
    """`CH-09`：把所选文本做成 10 分钟有效的一次性预览凭据。

    ## 为什么存缓存而不是签一个自包含 token

    `03` §11：「原文不放可外传 URL/token」。自包含签名 token 一旦泄露，
    原文就等于随 token 外泄；改成「随机不透明串 + 服务端缓存里的 payload」，
    拿到 token 也只是个引用，且能按 TTL 自然失效、可按需撤销。

    ## 这里不做的事

    「显式确认后复用目标业务命令复制独立共享副本」属于目标域（plan /
    production）的命令，本接口只产出预览凭据，不写任何业务对象。
    """
    from sqlalchemy import text

    from sparkrise.common.db import session_scope

    await ensure_private_root(request, conversation_id)
    scope = current_scope(request)
    scope.require("conversation_use")
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        await _load_conversation(db, scope, conversation_id)
        row = (
            await db.execute(
                text(
                    "SELECT message_id, owner_account_id, role, status,"
                    " content_text, revision"
                    "  FROM conversation_conversation_message"
                    " WHERE tenant_id = :t AND conversation_id = :c"
                    "   AND message_id = :m"
                ),
                {
                    "t": scope.tenant_id,
                    "c": conversation_id,
                    "m": body.message_id,
                },
            )
        ).mappings().first()
        await db.commit()

    if row is None or str(row["owner_account_id"]) != scope.account_id:
        raise NotFoundError(message="消息不存在")
    if str(row["role"]) != "assistant":
        # 只能复制本人 assistant 回答（`03` §2.1 CH-09 原文）
        raise ValidationError(
            message="只能复制 assistant 回答中的文本",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if str(row["status"]) == "redacted":
        raise ConflictError(
            message="该条消息已脱敏，不能再复制",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    text_body = str(row["content_text"] or "")
    start = body.selected_text_offset
    end = start + body.selected_text_length
    if start >= len(text_body) or end > len(text_body):
        raise ValidationError(
            message="所选文本区间超出消息长度",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    selected = text_body[start:end]
    if not selected.strip():
        raise ValidationError(
            message="所选文本为空", reason=ReasonCode.VALIDATION_FAILED
        )

    cache = getattr(state, "cache", None)
    if cache is None:
        raise DependencyUnavailableError(
            message="预览缓存不可用，请稍后重试",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )

    token = secrets.token_urlsafe(32)
    expires_at = datetime.now(UTC) + timedelta(seconds=COPY_PREVIEW_TTL_SECONDS)
    payload = {
        "tenant_id": scope.tenant_id,
        "owner_account_id": scope.account_id,
        "conversation_id": conversation_id,
        "message_id": body.message_id,
        "message_revision": int(row["revision"]),
        "selected_text": selected,
        "selected_text_hash": hashlib.sha256(
            selected.encode("utf-8")
        ).hexdigest(),
        "target_business_node_id": body.target_business_node_id,
        "expires_at": expires_at.isoformat(),
    }
    import json

    await cache.set(
        f"conv:copy-preview:{scope.tenant_id}:{token}",
        json.dumps(payload, ensure_ascii=False),
        ex=COPY_PREVIEW_TTL_SECONDS,
    )

    return CopyPreviewResponse(
        copy_token=token,
        conversation_id=conversation_id,
        message_id=body.message_id,
        selected_text_hash=payload["selected_text_hash"],
        target_business_node_id=body.target_business_node_id,
        expires_at=expires_at,
        expires_in_seconds=COPY_PREVIEW_TTL_SECONDS,
    )


# ---------------------------------------------------------------------------
# CH-10 删除进度
# ---------------------------------------------------------------------------


@router.get(
    "/conversations/{conversation_id}/deletion-status",
    response_model=DeletionStatusView,
)
async def get_deletion_status(
    conversation_id: str, request: Request
) -> DeletionStatusView:
    """`CH-10`：清理进度与保留说明，**无已删正文**。

    注意这里要 ``allow_deleted=True``：删除后其它接口都 404 了，
    唯独本接口还得能查——否则用户没法知道清理到哪一步。
    """
    from sparkrise.common.db import session_scope

    await ensure_private_root(request, conversation_id, allow_deleted=True)
    scope = current_scope(request)
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        row = await _load_conversation(
            db, scope, conversation_id, allow_deleted=True
        )
        await db.commit()

    deleted_at = row.get("deleted_at")
    return DeletionStatusView(
        conversation_id=conversation_id,
        status=str(row["status"]),
        deleted_at=deleted_at,
        purge_after=row.get("purge_after"),
        purged_at=row.get("purged_at"),
        body_readable=deleted_at is None,
        retention_note=(
            "已删除：正文不再可读，在线消息与事件由清理任务按 purge_after 处理；"
            "备份副本按其保留期到期，不承诺已同步删除所有备份"
        )
        if deleted_at is not None
        else "未删除",
    )
