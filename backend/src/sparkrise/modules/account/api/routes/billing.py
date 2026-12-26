"""account 业务路由（积分 / 流水 / 通知 / 策略 / 充值订单）。

依据 `03` §2 接口清单：

| ID | 方法/路径 | 本文件是否实现 |
| --- | --- | --- |
| AC-11 | ``GET /points-accounts`` | ✅ |
| AC-13 | ``GET /billing-records`` | ✅ |
| AC-14 | ``GET/PATCH /notifications`` | ✅ |
| AC-15 | ``GET /business-policies`` | ✅ |
| AC-19 | ``GET/POST /recharge-orders`` | ✅ |
| AC-20 | ``GET /recharge-orders/{id}`` | ✅ |
| AC-21 | ``POST /recharge-orders/{id}/refund-requests`` | ✅ |

## 三条贯穿全部接口的约束

### 1. 范围一律取自 ``request.state.auth``，不信客户端

`AC-04` 原文：「不信客户端自报角色」。所有 ``tenant_id`` / ``account_id``
从认证中间件注入的上下文读，**不接受 query/body 里的 tenant_id**。

### 2. 只返回本用途白名单字段

`03` §2 表头原文：「公共 DTO 只暴露本用途白名单字段，**不能直接序列化 ORM 行**」。

所以每个响应都用显式 Pydantic 模型，不用 ``dict`` 透传——
仓储返回的 ``dict`` 里可能含 ``idempotency_key``、``scope_snapshot``
这类不该给前端看的字段。

### 3. 分页用游标而非 offset

``03`` 多处提到「游标」。offset 分页在数据变动时会重复/漏行，
游标（按 ``created_at + id``）不会。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.contracts.errors import (
    ForbiddenError,
    NotFoundError,
    ReasonCode,
    UnauthenticatedError,
    ValidationError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.common.contracts.run_refs import run_refs
from sparkrise.modules.account.api.routes.pagination import (
    Page,
    after_clause,
    decode_cursor,
    filter_fingerprint,
    page_of,
)
from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
    BusinessPolicyRepository,
    NotificationRepository,
    PointsAccountRepository,
    RechargeOrderRepository,
)

router = APIRouter(prefix="/api/v1/account", tags=["account"])


# ---------------------------------------------------------------------------
# 依赖：从认证上下文取范围
# ---------------------------------------------------------------------------


class Scope:
    """当前请求的已核验范围。

    **全部来自 ``request.state.auth``**，不从 query/body 取——
    这是 `AC-04`「不信客户端自报角色」的落地。
    """

    __slots__ = ("tenant_id", "account_id", "workspace_id", "capabilities")

    def __init__(
        self,
        tenant_id: str,
        account_id: str,
        workspace_id: str | None,
        capabilities: frozenset[str],
    ) -> None:
        self.tenant_id = tenant_id
        self.account_id = account_id
        self.workspace_id = workspace_id
        self.capabilities = capabilities

    def require(self, cap: str) -> None:
        """能力校验。**读网关注入的 capabilities，不按 UI 推断。**"""
        if cap not in self.capabilities:
            raise ForbiddenError(
                message=f"需要能力 {cap}", reason=ReasonCode.AUTH_SCOPE_MISSING
            )

    def require_any(self, *caps: str) -> None:
        """需要其中**任意一个**能力；都没有则 403。

        用于「有 A 或 B 就能做」的场景（如财务读取：能发起消耗任务的人
        才该看余额）。提示里列出全部候选，便于运维对齐配置。
        """
        if not any(cap in self.capabilities for cap in caps):
            raise ForbiddenError(
                message=f"需要能力 {' 或 '.join(caps)}",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )


def current_scope(request: Request) -> Scope:
    """从中间件注入的 auth 上下文构造范围。

    ## 结构（`app/middleware/auth.py` 的 ``AuthState``）

    ```
    request.state.auth
      ├── session: SessionData | None
      ├── actor:   ActorContext | None     ← **范围和能力都在这里**
      │     ├── realm / actor_id
      │     ├── scope: Scope(tenant_id, workspace_id, library_id)
      │     └── capabilities: tuple[str, ...]
      ├── token:   str | None
      └── error:   tuple | None
    ```

    **``AuthState`` 本身没有 ``tenant_id``**——它在 ``actor.scope`` 里。

    初版我写成 ``getattr(auth, "tenant_id")``，取到 ``None`` 后
    直接抛「会话缺少租户上下文」——**所有业务路由真实请求都会 401**，
    而静态契约测试完全抓不到（它只检查源码里有没有 ``request.state.auth``）。
    这是 WL-159 由成员实测发现的。
    """
    auth = getattr(request.state, "auth", None)
    if auth is None:
        raise UnauthenticatedError(message="未登录")
    actor = getattr(auth, "actor", None)
    if actor is None:
        raise UnauthenticatedError(message="未登录")
    scope = getattr(actor, "scope", None)
    tenant_id = getattr(scope, "tenant_id", None)
    account_id = getattr(actor, "actor_id", None)
    if not tenant_id or not account_id:
        raise UnauthenticatedError(message="会话缺少租户上下文，请先选择租户")
    return Scope(
        tenant_id=str(tenant_id),
        account_id=str(account_id),
        workspace_id=getattr(scope, "workspace_id", None),
        capabilities=frozenset(getattr(actor, "capabilities", None) or ()),
    )


# ---------------------------------------------------------------------------
# 响应模型（**显式白名单，不序列化 ORM/dict**）
# ---------------------------------------------------------------------------


class PointsAccountView(BaseModel):
    """`AC-11`：``total / reserved / available``，单位点。"""

    model_config = ConfigDict(extra="forbid")

    points_account_id: str
    scope_kind: str
    scope_key: str
    total_points: int
    reserved_points: int
    available_points: int
    revision: RevisionInt


class BillingRecordView(BaseModel):
    """`AC-13`：不可变账单。**不让前端自行推余额**，所以带 ``balance_after``。"""

    model_config = ConfigDict(extra="forbid")

    bill_id: str
    operation: str
    change_points: int
    balance_after: int
    owner_service: str
    reservation_id: str | None
    origin_bill_id: str | None
    refund_kind: str | None
    created_at: datetime


class NotificationView(BaseModel):
    """`AC-14`：站内通知。``target_url`` 是唯一跳转入口。"""

    model_config = ConfigDict(extra="forbid")

    notification_id: str
    ntype: str
    title: str
    target_url: str
    body: str | None
    created_at: datetime


class NotificationListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[NotificationView]
    unread_count: int


class BusinessPolicyView(BaseModel):
    """`AC-15`：**只读安全摘要**。

    不返回供应商价格、策略内部参数——那些是平台机密，
    客户不能看到，更不能写。
    """

    model_config = ConfigDict(extra="forbid")

    policy_key: str
    version_no: int
    summary: dict[str, Any]
    activated_at: datetime | None


class RechargeOrderView(BaseModel):
    """`AC-19/20`：充值订单。

    ``offer_snapshot`` 给前端是为了显示「你买的是什么」，
    但它**只含价格快照**，不含内部政策参数。
    """

    model_config = ConfigDict(extra="forbid")

    order_id: str
    status: str
    cash_amount: str
    currency: str
    points: int
    offer_snapshot: dict[str, Any]
    expires_at: datetime | None
    paid_at: datetime | None
    created_at: datetime


class CreateOrderRequest(BaseModel):
    """`AC-19` POST：**只创建订单，不自行入点**。

    入点必须走支付渠道回调 → 现金分录 → 预算/积分结算，
    客户端不能直接声称「我付了」。
    """

    model_config = ConfigDict(extra="forbid")

    offer_id: str = Field(min_length=1, max_length=64)
    pricing_policy_id: str = Field(min_length=1, max_length=150)
    idempotency_key: str = Field(min_length=1, max_length=150)


class RefundRequest(BaseModel):
    """`AC-21`：**只申请退款，不表示银行已出款**。"""

    model_config = ConfigDict(extra="forbid")

    reason_code: str = Field(min_length=1, max_length=64)


class RefundResponse(BaseModel):
    """`AC-21` 退款申请已受理（202）。

    退款没有 workflow run（`account_workflow_run` 表不存在），``run_id``
    就是订单 id；``status_url`` 仍指向统一的 run 观测端点，由它读
    ``account_recharge_order.status``——前端不需要知道「这个 202 有没有 run」。
    """

    model_config = ConfigDict(extra="forbid")

    order_id: str
    status: str
    accepted: bool
    note: str
    owner_service: str
    run_id: str
    status_url: str
    events_url: str


# ---------------------------------------------------------------------------
# AC-11 积分账户
# ---------------------------------------------------------------------------


#: AC-11 的集合固定只有 tenant / workspace 两行，顺序按 scope_kind 名次（tenant 在前）。
#: 仓储快照不返回 ``created_at``，所以游标第一位用固定纪元占位，真正的稳定次序
#: 放在 ``f"{rank}:{points_account_id}"`` 里（名次消歧作用域，主键消歧同行）。
_POINTS_CURSOR_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_POINTS_SCOPE_RANK = {"tenant": 0, "workspace": 1}


def _is_legacy_points_request(request: Any) -> bool:
    """兼容期判据：HTTP 请求**未带** ``limit`` 且**未带** ``cursor`` 时走旧裸数组。

    直接函数调用（单测/内部）没有 ``query_params``，按新契约走 ``Page``。
    """
    params = getattr(request, "query_params", None)
    if params is None:
        return False
    return "limit" not in params and "cursor" not in params


@router.get("/points-accounts", response_model=Page[PointsAccountView])
async def list_points_accounts(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None, max_length=512),
) -> Page[PointsAccountView] | JSONResponse:
    """`AC-11`：返回当前授权范围的积分账户（**服务端分页**，`31:67`）。

    范围口径：``tenant`` 与（若已选）``workspace`` 两个作用域，固定
    **tenant 在前、workspace 在后**。**不返回其它租户的账户**——
    ``tenant_id`` 来自认证上下文。

    ## 游标为什么绑 ``tenant + workspace``

    `31` §1「变过滤重置 cursor」：会话换了 workspace 还拿旧游标，会按旧作用域的
    位置继续翻。指纹（``filter_fingerprint("points-accounts", ...)``）绑进游标，
    换过滤或损坏/伪造游标一律 422 ``CURSOR_EXPIRED``，且校验先于任何写入。

    ## 兼容期双形状（handoff H3；旧客户端归零后删除裸数组分支）

    旧客户前端不带任何分页参数且按裸数组解析。仅当请求**未带** ``limit`` 且
    **未带** ``cursor`` 时用显式 ``JSONResponse`` 返回旧数组（绕过
    ``response_model=Page``）；带任一参数即返回 ``Page{items,next_cursor}``，
    新前端始终带 ``limit``。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    # `03:311` 原文：「AC-11/12 用于**有权执行相应任务**的余额/报价，……
    # viewer 不能仅凭 data_view_export 读取全租户财务/平台审批细节」。
    # 只要求 data_view_export 不够（viewer 恰好有它），必须再具备一个
    # 「能发起消耗任务」的写能力。viewer 两项都没有 → 403，符合契约。
    scope.require("data_view_export")
    scope.require_any("content_edit", "plan_manage")

    # 游标校验先于建账户（get_or_create 会写行）：坏/过期游标不能留下副作用
    filters = filter_fingerprint(
        "points-accounts", scope.tenant_id, scope.workspace_id or ""
    )
    pos = decode_cursor(cursor, filters=filters)

    repo = PointsAccountRepository()
    state = request.app.state.sr

    rows: list[dict[str, Any]] = []
    async with session_scope(state.engine) as db:
        for kind, key in (
            ("tenant", scope.tenant_id),
            ("workspace", scope.workspace_id) if scope.workspace_id else (None, None),
        ):
            if kind is None or key is None:
                continue
            acct = await repo.get_or_create(
                db,
                tenant_id=scope.tenant_id,
                scope_kind=kind,
                scope_key=key,
                # ``scope_kind`` 决定这一列的口径（仓储两头都校验，见
                # ``PointsAccountRepository.get_or_create``）：
                # - tenant：``workspace_id`` 必须为空，非空直接 E0001；
                # - workspace：``workspace_id`` 必填，为空直接 E0001。
                # 漏传这一个参数会让「会话里选了工作空间」的每一次请求都 400，
                # 也就是这个接口在正常配置下**永远不可用**。
                workspace_id=scope.workspace_id if kind == "workspace" else None,
            )
            snap = await repo.snapshot(
                db, tenant_id=scope.tenant_id,
                points_account_id=acct["points_account_id"],
            )
            if snap is None:
                continue
            rows.append(
                {
                    "created_at": _POINTS_CURSOR_EPOCH,
                    "position": (
                        f"{_POINTS_SCOPE_RANK.get(kind, 9)}:"
                        f"{snap['points_account_id']}"
                    ),
                    "view": PointsAccountView(
                        points_account_id=str(snap["points_account_id"]),
                        scope_kind=str(snap["scope_kind"]),
                        scope_key=str(snap["scope_key"]),
                        total_points=int(snap["total_points"]),
                        reserved_points=int(snap["reserved_points"]),
                        available_points=int(snap["available_points"]),
                        revision=int(snap["revision"]),
                    ),
                }
            )
        await db.commit()

    rows.sort(key=lambda r: (r["created_at"], r["position"]))
    if pos is not None:
        rows = [r for r in rows if (r["created_at"], r["position"]) > pos]

    # 兼容期双形状：旧客户端继续拿裸数组；显式 JSONResponse 绕过
    # response_model=Page 的校验，新客户端只可能出现 Page 一种形状。
    if _is_legacy_points_request(request):
        return JSONResponse(
            content=[r["view"].model_dump(mode="json") for r in rows]
        )

    items, next_cursor = page_of(
        rows, limit=limit, filters=filters,
        key=lambda r: (r["created_at"], r["position"]),
    )
    return Page[PointsAccountView](
        items=[r["view"] for r in items], next_cursor=next_cursor
    )


# ---------------------------------------------------------------------------
# AC-13 积分流水
# ---------------------------------------------------------------------------


@router.get("/billing-records", response_model=Page[BillingRecordView])
async def list_billing_records(
    request: Request,
    points_account_id: str = Query(min_length=1, max_length=150),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None, max_length=512),
) -> Page[BillingRecordView]:
    """`AC-13`：按时间倒序**分页**列流水。

    **返回不可变账单 + 预约/退款状态**。前端不应自己累加推余额——
    余额以 `AC-11` 的 ``available_points`` 为准，流水只用于展示明细。

    ## 为什么返回 ``Page`` 而不是裸数组

    `31:68` 明文 ``Page<BillingSummary> / 200``；`31` §1 要求
    ``data={items,next_cursor}``、``total`` 省略（本接口没有独立统计能力）。
    旧实现返回裸数组：超过 ``limit`` 的流水**静默消失**，而且没有任何
    「还有下一页」的信号——对账单少几行比报错难发现得多。

    ## 游标为什么绑 ``points_account_id``

    `31` §1「变过滤重置 cursor」：换一个积分账户还拿旧游标，会从上一账户的
    位置继续翻，静默错页。指纹放在游标里，不符直接 422 让前端重取第一页。
    """
    from sparkrise.common.db import session_scope, to_db_naive

    # **本函数内的局部导入**：`BillingRecordRepository` 只在
    # `list_points_accounts` 那里局部导入过，不在模块顶层——
    # 少了这一行，AC-13 一调就 NameError（WL-167 静态检查抓到）。
    from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
        BillingRecordRepository,
    )

    scope = current_scope(request)
    # 同 AC-11：账单同属「财务明细」。`03:311` 明确「viewer 不能仅凭
    # data_view_export 读取全租户财务」，且 AC-13 限定「本人相关 run 或租户
    # admin 的授权范围」。这里先收紧到「能发起消耗任务」的写能力；
    # 「限本人 run」的逐行范围收敛见台账 UE-accept-13（需 production 侧数据）。
    scope.require("data_view_export")
    scope.require_any("content_edit", "plan_manage")
    repo = BillingRecordRepository()
    state = request.app.state.sr

    filters = filter_fingerprint("billing-records", scope.tenant_id, points_account_id)
    pos = decode_cursor(cursor, filters=filters)
    # MySQL DATETIME 不接收带时区的值（common.db:to_db_naive）
    after = None if pos is None else (to_db_naive(pos[0]), pos[1])

    async with session_scope(state.engine) as db:
        rows = await repo.list_for_account(
            db, tenant_id=scope.tenant_id,
            points_account_id=points_account_id, limit=limit + 1, after=after,
        )
        await db.commit()

    items, next_cursor = page_of(
        rows, limit=limit, filters=filters,
        # 排序键必须与 SQL 的 ORDER BY 一致，否则游标位置对不上
        key=lambda r: (r["created_at"], r["bill_id"]),
    )
    return Page[BillingRecordView](
        items=[
            BillingRecordView(
                bill_id=str(r["bill_id"]),
                operation=str(r["operation"]),
                change_points=int(r["change_points"]),
                balance_after=int(r["balance_after"]),
                owner_service=str(r["owner_service"]),
                reservation_id=r["reservation_id"],
                origin_bill_id=r["origin_bill_id"],
                refund_kind=r["refund_kind"],
                created_at=r["created_at"],
            )
            for r in items
        ],
        next_cursor=next_cursor,
    )


# ---------------------------------------------------------------------------
# AC-14 通知
# ---------------------------------------------------------------------------


@router.get("/notifications", response_model=NotificationListResponse)
async def list_notifications(
    request: Request, limit: int = Query(default=50, ge=1, le=200)
) -> NotificationListResponse:
    """`AC-14`：**只返回本人的未读通知**。

    ``account_id`` 来自认证上下文，不接受 query——否则能看到别人的通知。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    repo = NotificationRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        rows = await repo.list_unread(
            db, tenant_id=scope.tenant_id, account_id=scope.account_id, limit=limit
        )
        unread = await repo.unread_count(
            db, tenant_id=scope.tenant_id, account_id=scope.account_id
        )
        await db.commit()

    return NotificationListResponse(
        items=[
            NotificationView(
                notification_id=str(r["notification_id"]),
                ntype=str(r["ntype"]),
                title=str(r["title"]),
                target_url=str(r["target_url"]),
                body=r["body"],
                created_at=r["created_at"],
            )
            for r in rows
        ],
        unread_count=unread,
    )


class NotificationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    notification_ids: list[str] = Field(min_length=1, max_length=100)
    read: bool


@router.patch("/notifications", response_model=NotificationView)
async def update_notifications(body: NotificationUpdate, request: Request) -> NotificationView:
    """Lock in a stable order and commit the whole selection or none."""
    from sqlalchemy import text
    from sparkrise.common.db import session_scope
    from datetime import datetime, UTC

    scope = current_scope(request)
    library = request.state.auth.actor.scope.library_id
    views = {}
    async with session_scope(request.app.state.sr.engine) as db:
        for nid in sorted(set(body.notification_ids)):
            params = {"t": scope.tenant_id, "a": scope.account_id, "n": nid,
                      "w": scope.workspace_id, "l": library}
            row = (await db.execute(text("""
                SELECT notification_id, ntype, title, target_url, body, created_at, is_read
                  FROM account_notification WHERE tenant_id=:t AND account_id=:a
                   AND notification_id=:n AND (workspace_id IS NULL OR workspace_id=:w)
                   AND (library_id IS NULL OR library_id=:l) FOR UPDATE
            """), params)).mappings().first()
            if not row:
                raise NotFoundError(message="通知不存在")
            if bool(row["is_read"]) != body.read:
                now = datetime.now(UTC).replace(tzinfo=None)
                await db.execute(text("""
                    UPDATE account_notification SET is_read=:flag, read_at=:at,
                           updated_at=:now, revision=revision+1
                     WHERE tenant_id=:t AND account_id=:a AND notification_id=:n
                """), {**params, "flag": int(body.read), "at": now if body.read else None, "now": now})
            views[nid] = NotificationView(**{k: row[k] for k in NotificationView.model_fields})
        await db.commit()
    return views[body.notification_ids[0]]


@router.patch("/notifications/{notification_id}", response_model=NotificationView, deprecated=True)
async def mark_notification_read(
    notification_id: str, request: Request
) -> NotificationView:
    """`AC-14`：标记已读。

    **只能标记本人的**：先按 ``(tenant, account, id)`` 查存在性，
    再标记。直接按 id 标记会允许跨用户操作。
    """
    from sqlalchemy import text

    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    repo = NotificationRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        row = (
            await db.execute(
                text(
                    "SELECT notification_id, ntype, title, target_url, body,"
                    " is_read, created_at, revision"
                    "  FROM account_notification"
                    " WHERE tenant_id = :t AND account_id = :a"
                    "   AND notification_id = :n"
                ),
                {
                    "t": scope.tenant_id,
                    "a": scope.account_id,
                    "n": notification_id,
                },
            )
        ).mappings().first()
        if not row:
            # **跨用户也返回 404，不泄露存在性**
            raise NotFoundError(message="通知不存在")
        if int(row["is_read"]) == 0:
            await repo.mark_read(
                db, tenant_id=scope.tenant_id, notification_id=notification_id,
                expected_revision=int(row["revision"]),
            )
        await db.commit()
        return NotificationView(
            notification_id=str(row["notification_id"]),
            ntype=str(row["ntype"]),
            title=str(row["title"]),
            target_url=str(row["target_url"]),
            body=row["body"],
            created_at=row["created_at"],
        )


# ---------------------------------------------------------------------------
# AC-15 业务策略摘要
# ---------------------------------------------------------------------------


@router.get("/business-policies", response_model=Page[BusinessPolicyView])
async def list_business_policies(
    request: Request,
    policy_key: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None, max_length=512),
) -> Page[BusinessPolicyView]:
    """`AC-15`：当前租户的公开点数/权益摘要（**只读**、**分页**）。

    **不返回供应商价格与策略内部参数**——只挑 ``summary`` 里
    明确标记为「可公开」的字段。

    ## 为什么 ``policy_key`` 从必填变成可选过滤

    `31:71` 的 `AC-15` 是 ``Page<PolicyPublicSummary>`` + 「ListQuery/注册过滤」，
    即 ``policy_key`` 是**过滤条件**而不是「必填的单个键」。旧实现强制传 key
    且最多返回 1 行，本质是伪装成列表的详情接口，**没有任何可分页的集合**。

    ## 租户优先、平台兜底，且同一 ``policy_key`` 只出现一次

    去重放在 SQL 里（`NOT EXISTS`）：列表页出现同一 key 的两行，
    前端就无法判断哪行生效了。行为与 ``get_active`` 的逐键回落等价。

    ## 游标绑 ``policy_key``

    `31` §1「变过滤重置 cursor」：换 key 还拿旧游标会从错误位置继续翻。
    """
    from sparkrise.common.db import session_scope, to_db_naive

    scope = current_scope(request)
    repo = BusinessPolicyRepository()
    state = request.app.state.sr

    filters = filter_fingerprint("business-policies", scope.tenant_id, policy_key)
    pos = decode_cursor(cursor, filters=filters)
    after = None if pos is None else (to_db_naive(pos[0]), pos[1])

    async with session_scope(state.engine) as db:
        rows = await repo.list_active(
            db, tenant_id=scope.tenant_id, policy_key=policy_key,
            limit=limit + 1, after=after,
        )
        await db.commit()

    items, next_cursor = page_of(
        rows, limit=limit, filters=filters,
        key=lambda r: (r["created_at"], r["policy_id"]),
    )

    # **白名单挑字段**：只暴露点数/权益相关的公开项
    public_keys = {"points_per_action", "entitlements", "limits", "public_note"}
    out: list[BusinessPolicyView] = []
    for act in items:
        body = act.get("policy_body") or {}
        summary = {k: v for k, v in body.items() if k in public_keys}
        out.append(
            BusinessPolicyView(
                policy_key=str(act["policy_key"]),
                version_no=int(act["version_no"]),
                summary=summary,
                activated_at=act.get("activated_at"),
            )
        )
    return Page[BusinessPolicyView](items=out, next_cursor=next_cursor)


# ---------------------------------------------------------------------------
# AC-19/20/21 充值订单
# ---------------------------------------------------------------------------


@router.post("/recharge-orders", response_model=RechargeOrderView, status_code=201)
async def create_recharge_order(
    body: CreateOrderRequest, request: Request
) -> RechargeOrderView:
    """`AC-19` POST：创建充值订单。

    ## **不自行入点**

    创建订单只是「登记意图」，积分必须等支付成功回调后才增加。
    这是资金安全的基本要求——客户端不能凭自己的一句话就获得积分。

    ## 幂等

    ``idempotency_key`` 由客户端给，同 key 重复提交返回原订单
    （防连点开两个订单）。
    """
    from decimal import Decimal

    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("account_manage")
    order_repo = RechargeOrderRepository()
    points_repo = PointsAccountRepository()
    policy_repo = BusinessPolicyRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        act = await policy_repo.get_active(
            db, policy_key=body.pricing_policy_id, tenant_id=scope.tenant_id
        )
        if act is None:
            raise ValidationError(
                message=f"定价策略 {body.pricing_policy_id} 未配置",
                reason=ReasonCode.POLICY_MISSING,
            )
        offers = (act.get("policy_body") or {}).get("offers") or []
        offer = next((o for o in offers if o.get("id") == body.offer_id), None)
        if offer is None:
            raise ValidationError(
                message=f"商品 {body.offer_id} 不存在于当前定价策略",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        acct = await points_repo.get_or_create(
            db, tenant_id=scope.tenant_id, scope_kind="tenant",
            scope_key=scope.tenant_id,
        )
        created = await order_repo.create(
            db,
            tenant_id=scope.tenant_id,
            points_account_id=acct["points_account_id"],
            buyer_account_id=scope.account_id,
            pricing_policy_id=str(act["policy_id"]),
            offer_id=body.offer_id,
            # **快照下单时的价格**：政策会变，订单必须记录当时的条件
            offer_snapshot=offer,
            cash_amount=Decimal(str(offer.get("cash", "0"))),
            points=int(offer.get("points", 0)),
            creation_command_id=body.idempotency_key,
            request_payload=body.model_dump(),
        )
        if not created["created"]:
            # 幂等命中：返回原订单
            row = await order_repo.get(
                db, tenant_id=scope.tenant_id, order_id=created["order_id"]
            )
            await db.commit()
            if row is None:
                raise NotFoundError(message="订单不存在")
            return _order_view(row)

        row = await order_repo.get(
            db, tenant_id=scope.tenant_id, order_id=created["order_id"]
        )
        await db.commit()

    if row is None:
        raise NotFoundError(message="订单不存在")
    return _order_view(row)


@router.get("/recharge-orders", response_model=Page[RechargeOrderView])
async def list_recharge_orders(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=512),
) -> Page[RechargeOrderView]:
    """`AC-19` GET：本租户的订单列表（``account_manage`` 权限）。

    ## 为什么这条不是 50/200

    `31:742` 对 `AC-19` 单独写了「GET列表**默认20/最大100**」，与 `31` §1
    的通用 ListQuery（50/200，WL-173）不同。**按通用口径改它会超出合同上限**——
    这条曾实现成 50/200，是本轮扫描发现的唯一一处客户域真偏离。

    理由是财务单据：单页 50 条订单，按订单逐笔核对的人会失去页码感；
    而超 100 条单页会让 JSON 响应逼近字节硬界。

    ## 为什么返回 ``Page`` 而不是裸数组

    `31:226` 明文 ``Page<RechargeOrderView> / 200``。旧实现返回裸数组，
    ``limit`` 之外的订单前端根本取不到（也没有任何「还有下一页」的信号）。

    排序是 ``created_at DESC, order_id DESC``：只按 ``created_at`` 时同一秒
    下单的两笔订单顺序不定，翻页会重复或漏单。
    """
    from sqlalchemy import text

    from sparkrise.common.db import ensure_utc, session_scope, to_db_naive

    scope = current_scope(request)
    scope.require("account_manage")
    state = request.app.state.sr

    filters = filter_fingerprint("recharge-orders", scope.tenant_id)
    pos = decode_cursor(cursor, filters=filters)
    # MySQL DATETIME 不接收带时区的值（common.db:to_db_naive）
    after = None if pos is None else (to_db_naive(pos[0]), pos[1])
    keyset, after_params = after_clause(after, id_col="order_id")

    async with session_scope(state.engine) as db:
        rows = (
            await db.execute(
                text(
                    "SELECT order_id, status, cash_amount, currency, points,"
                    " offer_snapshot, expires_at, paid_at, created_at"
                    "  FROM account_recharge_order"
                    " WHERE tenant_id = :t" + keyset +
                    " ORDER BY created_at DESC, order_id DESC LIMIT :lim"
                ),
                {"t": scope.tenant_id, "lim": limit + 1, **after_params},
            )
        ).mappings().all()
        await db.commit()

    import json

    data: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        try:
            d["offer_snapshot"] = json.loads(d["offer_snapshot"] or "{}")
        except Exception:  # noqa: BLE001
            d["offer_snapshot"] = {}
        d["created_at"] = ensure_utc(d["created_at"])
        data.append(d)

    items, next_cursor = page_of(
        data, limit=limit, filters=filters,
        key=lambda r: (r["created_at"], r["order_id"]),
    )
    return Page[RechargeOrderView](
        items=[_order_view(r) for r in items], next_cursor=next_cursor
    )


@router.get("/recharge-orders/{order_id}", response_model=RechargeOrderView)
async def get_recharge_order(
    order_id: str, request: Request
) -> RechargeOrderView:
    """`AC-20`：查看本租户原订单。"""
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("account_manage")
    repo = RechargeOrderRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        row = await repo.get(db, tenant_id=scope.tenant_id, order_id=order_id)
        await db.commit()
    if row is None:
        raise NotFoundError(message="订单不存在")
    return _order_view(row)


@router.post(
    "/recharge-orders/{order_id}/refund-requests",
    response_model=RefundResponse,
    status_code=202,
)
async def request_refund(
    order_id: str, body: RefundRequest, request: Request
) -> RefundResponse:
    """`AC-21`：**只申请退款，不表示银行已出款**。

    ## 为什么不直接 `refunded`

    退款要经过支付渠道，可能有失败、延迟、部分退。这里只把订单
    标成 ``refunding``（申请中），真实出款由渠道回调驱动。

    返回 202（Accepted）而非 200，语义就是「已受理，未完成」。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("account_manage")
    repo = RechargeOrderRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        row = await repo.get(db, tenant_id=scope.tenant_id, order_id=order_id)
        if row is None:
            raise NotFoundError(message="订单不存在")
        if row["status"] != "paid":
            raise ValidationError(
                message=f"只有已支付订单可申请退款（当前 {row['status']}）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        await repo.mark_refund_requested(
            db, tenant_id=scope.tenant_id, order_id=order_id,
            expected_revision=int(row["revision"]), reason_code=body.reason_code,
        )
        # `UE-audit-02`：退款申请是**资金相关的幂等写**，审计必须挂到那条命令上。
        # 原先这里一条审计都不写——「谁在什么时候为哪笔订单申请了退款」在审计表里
        # 根本查不到，只能从订单 `refunding` 状态反推。补上，并带上幂等键。
        from sparkrise.modules.account.infrastructure.persistence.audit_repository import (
            ActorType,
            AuditAction,
            AuditReason,
            AuditRepository,
            Decision,
        )

        await AuditRepository().record_safely(
            db,
            action=AuditAction.REFUND_REQUESTED,
            decision=Decision.ALLOW,
            reason_code=AuditReason.OK,
            trace_id=getattr(request.state, "trace_id", None),
            tenant_id=scope.tenant_id,
            actor_type=ActorType.CUSTOMER,
            actor_id=scope.account_id,
            target_type="recharge_order",
            target_id=order_id,
            metadata={
                "realm": "customer",
                "reason_code": body.reason_code,
                "cash_amount": str(row.get("cash_amount") or "0"),
            },
            command_id=request.headers.get("X-Idempotency-Key"),
        )
        await db.commit()

    return RefundResponse(
        order_id=order_id,
        status="refunding",
        accepted=True,
        note="退款申请已受理，实际出款以支付渠道回调为准",
        **run_refs("account", order_id),
    )


def _order_view(row: dict[str, Any]) -> RechargeOrderView:
    """统一把仓储行转成响应模型（**字段白名单**）。"""
    amt = row.get("cash_amount")
    return RechargeOrderView(
        order_id=str(row["order_id"]),
        status=str(row["status"]),
        cash_amount=str(amt) if amt is not None else "0",
        currency=str(row.get("currency") or "CNY"),
        points=int(row.get("points") or 0),
        offer_snapshot=row.get("offer_snapshot") or {},
        expires_at=row.get("expires_at"),
        paid_at=row.get("paid_at"),
        created_at=row["created_at"],
    )
