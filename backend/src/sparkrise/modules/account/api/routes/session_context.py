"""account 会话与上下文路由（`AC-02` / `AC-03` / `AC-04` / `AC-05` / `AC-06`）。

依据 `03` §2 与 `31` §54-58：

| ID | 方法/路径 | 契约要求 |
| --- | --- | --- |
| AC-02 | ``GET /sessions/current`` | 会话/账号**公开字段**；无 JWT/API key/口令 hash |
| AC-03 | ``DELETE /sessions/current`` | 注销会话与下游能力；**幂等** |
| AC-04 | ``GET /context`` | 返回**已核验**范围 + ``capabilities`` + ``permission_version`` |
| AC-05 | ``POST /context-selections`` | 逐层授权；**只是选择，不是授予权限** |
| AC-06 | ``GET /tenants`` | 当前客户成员租户；**客户不能在此建租户** |

## 与 ``auth.py`` 的关系（重要）

`auth.py` 里已有等价语义的两个接口，但**路径与 DTO 形状都不是合同要求的**：

| 合同 | auth.py 现状 | 本次处理 |
| --- | --- | --- |
| `AC-02` ``GET /api/v1/account/sessions/current`` | ``GET /api/v1/account/auth/session``，返回扁平 ``SessionView`` | 按合同路径新增；``auth.py`` 不动 |
| `AC-03` ``DELETE /api/v1/account/sessions/current`` | ``POST /api/v1/account/auth/logout``（204，无响应体） | 按合同路径新增；``auth.py`` 不动 |

`deliverables/50` 已把这条差异登记为**真实契约缺口**（不是可忽略的命名差异）：
前端按合同生成的调用会 404。所以这里补齐路径，语义与 `auth.py` 一致。

## 路径对齐说明

AC-02/03 的合同路径是 ``/sessions/current``，而 ``auth.py`` 的历史实现是
``/api/v1/account/auth/session``、``/api/v1/account/auth/logout``。
两者语义重叠但路径不同（`deliverables/50` 已登记为真实契约缺口）。

本文件按**合同路径**新增，``auth.py`` **保持不动**——因为登录流程已联调，
贸然改路径会打挂前端。**当前两套路径并存**：旧的仍在服务（
``GET /api/v1/account/auth/session``、``POST /api/v1/account/auth/logout``），
新的按合同提供；清理旧路径是**独立任务**，不在本文件范围内。

## 三条贯穿约束

1. **范围一律取自 ``request.state.auth``**（`AC-04`「不信客户端自报角色」）
2. **``capabilities`` 读网关注入值**，不按 UI 或角色名推断
3. **不返回内部字段**：``credential_version`` 只作为「凭据已轮换」的版本号
   给前端比对，**不回显** ``password_hash`` / 会话 token / JWT
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Generic, TypeVar

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ForbiddenError,
    ReasonCode,
    UnauthenticatedError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.modules.account.api.routes.billing import current_scope
from sparkrise.modules.account.application.session_service import (
    CUSTOMER_COOKIE,
    IDLE_TIMEOUT,
)
from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
    WorkspaceRepository,
)
from sparkrise.modules.account.infrastructure.persistence.repositories import (
    AccountRepository,
)

router = APIRouter(prefix="/api/v1/account", tags=["account"])

T = TypeVar("T")


# ---------------------------------------------------------------------------
# 响应模型（**显式白名单，不序列化 ORM/dict**）
# ---------------------------------------------------------------------------


class PageView(BaseModel, Generic[T]):
    """列表分页（`31` §1：``{items, next_cursor}``）。

    **不给 ``total``**：`03` §2「不把当前页长度当总数」。
    """

    model_config = ConfigDict(extra="forbid")

    items: list[T]
    next_cursor: str | None = None


class SessionAccountView(BaseModel):
    """`AC-02`：账号公开字段。**只有 id、账号名与显示名**。"""

    model_config = ConfigDict(extra="forbid")

    account_id: str
    account_name: str | None = None
    display_name: str | None = None


class CurrentSessionView(BaseModel):
    """`31` §276 ``SessionView`` 的 customer / anonymous 两个分支。

    - ``kind="customer"``：已登录，带账号公开字段与会话到期时间
    - ``kind="anonymous"``：未登录 / 刚注销，只剩 ``authenticated=false``

    ## ``csrf_token`` 从哪里来

    `31` §275 的 customer 分支要求返回 ``csrf_token``，而 `26` §3.3 要求
    服务端不落明文。两者靠「**加密存储、按需解密**」同时满足：
    签发时明文也以加密形式写进会话（``SessionData.csrf_sealed``），
    本接口在服务端解密后回给前端——前端刷新页面后不必重新登录。

    **旧会话降级**：本字段上线前签发的会话没有 ``csrf_sealed``（或密文
    解不开），此时返回 ``null``，前端提示「重新登录后再提交」。这是可接受
    的降级：旧会话最多再活 8 小时，且不会因此 500。

    ## ``notice``

    契约未列该字段。它只用于**诚实表达部分成功**——`AC-18` 出现
    「口令已改、旧会话未能撤销」时，必须让前端能提示用户重新登录，
    而不能回一个「一切正常」的空 200（详见 `credentials.py`）。

    两条使用约束：
    - **只在部分成功路径赋值**（成功与纯读路径恒为 ``None``）
    - **不得承载内部错误详情**：它是给用户看的一句话，不含 Redis 连接、
      堆栈、主机名——那些只进日志（``error_type``）
    """

    model_config = ConfigDict(extra="forbid")

    kind: str
    authenticated: bool
    account: SessionAccountView | None = None
    session_expires_at: str | None = None
    csrf_token: str | None = None
    notice: str | None = None


class TenantSummaryView(BaseModel):
    """`31` §277 ``TenantSummary``：``{tenant_id,name,status,revision}``。"""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    name: str
    status: str
    revision: RevisionInt


class WorkspaceBriefView(BaseModel):
    """工作空间最小投影（`AC-05` 的可选项列表用）。"""

    model_config = ConfigDict(extra="forbid")

    workspace_id: str
    name: str
    status: str
    revision: RevisionInt


class AuthorizedContextView(BaseModel):
    """`31` §276 ``AuthorizedContext``：**已核验**范围 + 能力 + 版本号。

    ``permission_version`` 来自 ``account_membership``（不是会话快照）：
    中间件比对的就是它，前端据此判断「权限是否变了、要不要重新登录」。
    ``credential_version`` 同理用于判断「口令是否被改过」。

    ``library_id`` 只给 ID 不给名称：库的名字在 asset 模块的表里，
    `25` §2 禁止跨模块 SQL（见 `AC-05` 注释）。
    """

    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    tenant_name: str | None = None
    workspace_id: str | None = None
    workspace_name: str | None = None
    library_id: str | None = None
    capabilities: list[str]
    permission_version: int
    credential_version: int


class AvailableContexts(BaseModel):
    """``AC-05`` 的「可选上下文」：我能进哪些租户 / 租户下有哪些可用工作空间。"""

    model_config = ConfigDict(extra="forbid")

    tenants: list[TenantSummaryView]
    workspaces: list[WorkspaceBriefView]


class ContextSelectionResult(AuthorizedContextView):
    """`AC-05` 响应 = ``AuthorizedContext`` **加** 可选上下文。

    契约只写「返回 AuthorizedContext」，`03` §2 又要求「返回可选上下文」。
    用继承保持 AuthorizedContext 的字段与语义完全一致，只**追加**
    ``available``；不新增嵌套层，前端读 ``tenant_id`` 的路径不变。
    """

    available: AvailableContexts


class ContextSelectionRequest(BaseModel):
    """`AC-05` 请求体（`31` §57）。

    ``tenant_id`` **在这里是合法的客户端输入**——这正是本接口的用途
    （选择进入哪个租户）。它**不授予任何权限**：服务端要重新核验
    「你本来就有这个租户的 active 成员关系」。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: str = Field(min_length=1, max_length=150)
    workspace_id: str | None = Field(default=None, max_length=150)
    library_id: str | None = Field(default=None, max_length=150)
    business_node_id: str | None = Field(default=None, max_length=150)


# ---------------------------------------------------------------------------
# AC-02 当前会话
# ---------------------------------------------------------------------------


@router.get("/sessions/current", response_model=CurrentSessionView)
async def get_current_session(request: Request) -> CurrentSessionView:
    """`AC-02`：当前会话的公开投影。

    **只返回白名单字段**：没有会话 token、没有 JWT、没有 ``password_hash``。
    ``display_name`` 从 DB 取（会话快照里没有），这样改显示名不必重登录。
    """
    from sparkrise.common.db import session_scope

    auth, actor = _authenticated_actor(request)
    session = getattr(auth, "session", None)
    if session is None:
        raise UnauthenticatedError(
            message="请先登录", reason=ReasonCode.AUTH_SESSION_EXPIRED
        )

    state = request.app.state.sr
    display_name: str | None = None
    async with session_scope(state.engine) as db:
        account = await AccountRepository().get_account(db, str(actor.actor_id))
        await db.commit()
    account_name: str | None = None
    if account is not None:
        display_name = account.display_name
        account_name = account.account_name

    # CSRF 明文：会话里存的是密文，这里解密回给前端（前端刷新后靠它继续写操作）
    csrf_token: str | None = None
    if state.sessions is not None:
        csrf_token = state.sessions.csrf_plaintext(session)

    return CurrentSessionView(
        kind="customer",
        authenticated=True,
        account=SessionAccountView(
            account_id=str(actor.actor_id),
            account_name=account_name,
            display_name=display_name,
        ),
        # 会话到期时间（空闲超时已取消：返回绝对到期时间，前端据此安排续期提示）
        session_expires_at=_idle_expires_at(session) or getattr(session, "absolute_expires_at", None),
        csrf_token=csrf_token,
    )


# ---------------------------------------------------------------------------
# AC-03 注销当前会话
# ---------------------------------------------------------------------------


@router.delete("/sessions/current", response_model=CurrentSessionView)
async def delete_current_session(
    request: Request, response: Response
) -> CurrentSessionView:
    """`AC-03`：注销**当前**会话（幂等）。

    ## 幂等

    没有 Cookie、token 已过期、Redis 里已不存在——都算「已注销」，
    照常清 Cookie 并返回 ``kind=anonymous``，**不报 404**：
    用户点两次退出不该看到错误。

    ## 「必要的下游能力」

    CSRF token 存**在会话里**（`csrf_token_hash`），会话一删就跟着失效，
    所以本接口不必再单独吊销什么。Cookie 也在这里删掉。

    ## 撤销失败不能装成功

    Redis 不可用时 ``revoke`` 会抛异常。此时若仍返回 200，用户会以为
    自己已退出，而会话在服务端仍然有效——这是安全假象，必须报 503。

    CSRF：``DELETE`` 属于不安全方法，`CsrfMiddleware` 已对带会话的写请求
    校验 ``X-CSRF-Token`` + Origin，本路由不再重复实现。
    """
    state = request.app.state.sr
    token = request.cookies.get(CUSTOMER_COOKIE)

    if state.sessions is not None and token:
        try:
            await state.sessions.revoke(token)
        except Exception as exc:  # noqa: BLE001
            raise DependencyUnavailableError(
                message="会话注销未完成，请稍后重试",
                reason=ReasonCode.DEPENDENCY_TIMEOUT,
            ) from exc

    response.delete_cookie(
        CUSTOMER_COOKIE, path="/", secure=True, httponly=True, samesite="lax"
    )
    return CurrentSessionView(kind="anonymous", authenticated=False)


# ---------------------------------------------------------------------------
# AC-04 已核验上下文
# ---------------------------------------------------------------------------


@router.get("/context", response_model=AuthorizedContextView)
async def get_context(request: Request) -> AuthorizedContextView:
    """`AC-04`：返回**已核验**的范围、能力与版本号。

    ## 为什么不读客户端自报的角色

    `AC-04` 原文：「不信客户端自报角色」。``capabilities`` 直接取
    ``actor.capabilities``（网关/中间件从 ``account_role_capability``
    展开的），不按 UI、不按 ``roles`` 字面推断——角色只是能力的载体。

    ## 为什么还要回 DB 查一遍

    ``permission_version`` / ``credential_version`` 用于前端判断
    「我的权限/凭据是不是变了」。它们必须取自**当前行**，
    不能取会话快照：快照变了之后中间件会直接 401，这里要的是
    「变了但还生效」的那一刻的准确值。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    auth, _actor = _authenticated_actor(request)
    session = getattr(auth, "session", None)
    library_id = getattr(session, "library_id", None) if session else None

    state = request.app.state.sr
    repo = AccountRepository()
    ws_repo = WorkspaceRepository()

    async with session_scope(state.engine) as db:
        membership = await repo.get_membership(
            db, scope.tenant_id, scope.account_id
        )
        tenant = await repo.get_tenant(db, scope.tenant_id)
        account = await repo.get_account(db, scope.account_id)
        workspace = None
        if scope.workspace_id:
            workspace = await ws_repo.get(
                db, tenant_id=scope.tenant_id, workspace_id=scope.workspace_id
            )
        await db.commit()

    if membership is None or membership.status.value != "active":
        raise ForbiddenError(
            message="成员状态不可用", reason=ReasonCode.AUTH_SCOPE_MISSING
        )

    return AuthorizedContextView(
        tenant_id=scope.tenant_id,
        tenant_name=tenant.name if tenant else None,
        workspace_id=scope.workspace_id,
        workspace_name=workspace["name"] if workspace else None,
        library_id=library_id,
        capabilities=sorted(scope.capabilities),
        permission_version=membership.permission_version,
        credential_version=account.credential_version if account else 0,
    )


# ---------------------------------------------------------------------------
# AC-05 上下文选择
# ---------------------------------------------------------------------------


@router.post("/context-selections", response_model=ContextSelectionResult)
async def select_context(
    body: ContextSelectionRequest, request: Request
) -> ContextSelectionResult:
    """`AC-05`：逐层核验后再「选择」上下文。

    ## 只是选择，不是授予权限

    `AC-05` 原文：「逐层授权并返回可选上下文；**只是选择，不是授予权限**」。

    所以本接口：
    - 核验「你**本来就有**这个租户的 active 成员关系」→ 没有就 403
    - 核验工作空间确实在该租户下且仍 ``active``
    - **不写任何权限表**、不改 ``account_membership_scope``、不发能力
    - 返回的 ``capabilities`` 仍是网关/中间件注入的那一份（当前会话的），
      不会因为「选了一个范围」而变大

    ## 选择必须落回会话（本接口的唯一写入动作）

    「选择」要生效，就必须写进**会话范围**（``SessionService.update_scope``）：
    登录时只定了 ``tenant_id``，``workspace_id`` / ``library_id`` 是空的；
    中间件构造 ``Scope`` 时读的正是会话里这两个字段。若不写回，
    前端 UI 显示已选中，但建计划（``scope.workspace_id`` 为空）、
    列素材（``library_id`` 为空）会继续报「未选中工作区/素材库」。

    写会话**不是**授予权限：``credential_version`` / ``csrf_*`` / ``account_id``
    / ``realm`` 一律不动，``capabilities`` 也不会因为「选了」而变大。
    ``permission_version`` **只在跨租户切换时**换成新租户的值——旧值是上一个
    租户的，留着会让下一次请求与中间件的比对必然失败（401）；同租户内一字不动，
    撤权保护照旧生效。

    ## 库归属怎么做校验（不写跨模块 SQL）

    库（``asset_library``）属于 asset 模块，`25` §2 / ``test_module_boundary``
    禁止 account 写跨模块 SQL。但「不校验就写会话」会让一个不存在 / 别家租户的
    ``library_id`` 长期污染会话，所以这里经 **typed port**
    （``LibraryLookupPort`` → ``AssetLibraryProvisioner``）让 asset 用自己表里的
    ``tenant_id`` 条件判定一次；不通过就 403（与工作空间不可选同一个错误码，
    不区分「不存在 / 别家」，避免探测他人资源）。

    这与「不是授予」不冲突：归属校验只决定**能不能选**，不决定**能看什么**。
    库内数据的可见性仍由 asset 各路由按认证上下文里的 ``tenant_id`` 每次核验。

    ## 与停用工作空间

    停用（``archived``）的空间不可选——但**不删它的业务与账本**（`AC-08`）。
    「不存在」和「已停用」返回同一个 403，避免用状态差异探测他人租户。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    state = request.app.state.sr
    repo = AccountRepository()
    ws_repo = WorkspaceRepository()

    async with session_scope(state.engine) as db:
        membership = await repo.get_membership(
            db, body.tenant_id, scope.account_id
        )
        if membership is None or membership.status.value != "active":
            raise ForbiddenError(
                message="无权进入该租户", reason=ReasonCode.AUTH_SCOPE_MISSING
            )

        tenant = await repo.get_tenant(db, body.tenant_id)
        if tenant is None or tenant.status.value != "active":
            raise ForbiddenError(
                message="租户不可用", reason=ReasonCode.AUTH_SCOPE_MISSING
            )

        workspace = None
        if body.workspace_id:
            workspace = await ws_repo.get(
                db, tenant_id=body.tenant_id, workspace_id=body.workspace_id
            )
            if workspace is None or workspace["status"] != "active":
                raise ForbiddenError(
                    message="工作空间不可选", reason=ReasonCode.AUTH_SCOPE_MISSING
                )

        account = await repo.get_account(db, scope.account_id)

        # ---- 可选上下文：我还能进哪些租户（只列 active 成员 + active 租户）----
        available_tenants: list[TenantSummaryView] = []
        for m in await repo.list_memberships(db, scope.account_id):
            if m.status.value != "active":
                continue
            t = await repo.get_tenant(db, m.tenant_id)
            if t is None or t.status.value != "active":
                continue
            available_tenants.append(
                TenantSummaryView(
                    tenant_id=t.tenant_id,
                    name=t.name,
                    status=t.status.value,
                    revision=t.revision,
                )
            )

        ws_rows = await ws_repo.list_for_tenant(
            db, tenant_id=body.tenant_id, status="active", limit=100
        )

        # ---- 能力必须来自**选中的那个租户** ----
        #
        # ``scope.capabilities`` 是**切换前**那个租户的能力（中间件按会话里的
        # 旧 tenant_id 展开）。跨租户切过去还回旧值，前端会把它写进 store
        # （``frontend/src/app/providers/session.ts``），于是切到一个没有某
        # 能力的租户后按钮仍然在，点了才 403——方向上是安全的，但体验是错的。
        #
        # 同租户不必再查：``scope.capabilities`` 就是同一个租户、同一个
        # role_code 展开的结果，语义等价且省一次查询。
        #
        # 展开规则与中间件**完全一致**（``auth.py``：allowed - denied，
        # 显式拒绝优先）——两处口径不同会让「界面显示的」和「服务端放行的」
        # 悄悄分叉。
        capabilities = sorted(scope.capabilities)
        if body.tenant_id != scope.tenant_id:
            cap_rows = await repo.list_capabilities(
                db, body.tenant_id, (membership.role_code,)
            )
            allowed_caps = {c.capability for c in cap_rows if c.allowed}
            denied_caps = {c.capability for c in cap_rows if not c.allowed}
            capabilities = sorted(allowed_caps - denied_caps)

        await db.commit()

    # ---- 写回会话：选择必须留在会话里，否则下一次请求的 scope 还是旧的 ----
    #
    # 顺序不可颠倒：到这里「成员关系 + 租户 active + 工作空间归属且 active」
    # 都已核验通过。先写后核验等于把未授权范围写进会话（越权）。
    #
    # 库（``asset_library``）的归属不在这里查 SQL（跨模块 SQL 被
    # ``test_module_boundary`` 禁止），但**也不是不查**：就在下面经
    # ``LibraryLookupPort`` 让 asset 用自己表里的 ``tenant_id`` 条件判定，
    # 不通过就 403，绝不把错值写进会话。
    auth, _actor = _authenticated_actor(request)
    token = getattr(auth, "token", None)
    sessions = getattr(state, "sessions", None)
    if not token or sessions is None:
        raise UnauthenticatedError(
            message="会话已过期，请重新登录", reason=ReasonCode.AUTH_SESSION_EXPIRED
        )

    previous_workspace_id = getattr(getattr(auth, "session", None), "workspace_id", None)
    previous_library_id = getattr(getattr(auth, "session", None), "library_id", None)
    # 只选租户（不传 workspace）= 回到租户层，工作区必须清空；
    # 否则会把上一个租户的工作区留在 scope 里（跨租户污染）。
    selected_workspace_id = body.workspace_id
    selected_library_id = body.library_id
    if (
        selected_library_id is None
        and selected_workspace_id is not None
        and selected_workspace_id == previous_workspace_id
    ):
        # 未传 library 且工作区没变：沿用会话里已选的库（不清空用户的选择）
        selected_library_id = previous_library_id

    # 跨租户切换：会话里的 ``permission_version`` 是**上一个租户**的值，
    # 中间件会拿它比新租户的 membership → 必然 401（切租户 = 被踢下线）。
    # 所以此时把新租户的值交下去（这里已经查过 membership，不重复查库）。
    # **同租户传 None**：让会话里的值原样保留，中间件的「权限被改过 → 重新
    # 登录」保护才不会被一次选择动作刷掉。
    tenant_changed = scope.tenant_id != body.tenant_id
    new_permission_version = (
        membership.permission_version if tenant_changed else None
    )

    # ---- 库归属校验（写入会话之前）----
    #
    # 选择会写进会话并影响之后所有请求。若不校验就写，一个不存在 / 别家租户
    # 的 ``library_id`` 会一直污染会话，直到用户重新选。
    # 归属判定必须由 asset 用自己表里的 ``tenant_id`` 条件做（account 写
    # 跨模块 SQL 被 ``test_module_boundary`` 禁止），所以走 typed port。
    #
    # 「与当前会话完全一致」时不查：这既省一次查询，也让
    # ``peekAvailableWorkspaces``（前端拿工作空间候选时原样回传当前选择）
    # 保持零额外成本——那个值本来就已经在写进会话时校验过了。
    # 注意条件里带 ``tenant_changed`` 判断：跨租户时即使 library_id 字面相同，
    # 也属于「上一个租户的 ID」，必须重新校验。
    already_validated = (
        not tenant_changed and selected_library_id == previous_library_id
    )
    if selected_library_id is not None and not already_validated:
        from sparkrise.modules.account.infrastructure.adapters.asset_library_provisioner import (
            AssetLibraryProvisioner,
        )

        library_scope = await AssetLibraryProvisioner(state.engine).get_library_scope(
            tenant_id=body.tenant_id, library_id=selected_library_id
        )
        # 不存在 / 别的租户 / 已删除 / 已停用 一律同一个 403：
        # 用状态或错误差异区分，等于给别人一个探测他人资源的接口。
        if library_scope is None or library_scope.status != "enabled":
            raise ForbiddenError(
                message="素材库不可选", reason=ReasonCode.AUTH_SCOPE_MISSING
            )
        # **库必须属于所选工作空间**。
        #
        # 只校验 tenant 是不够的：同一租户下 A 工作空间的库可以被配到
        # B 工作空间，于是会话里出现「ws-2 + 属于 ws-1 的库」这种不自洽组合。
        # 它不越权（库仍在本租户内），但后续按工作空间聚合的查询会算错，
        # 而且这类不一致极难从现象反推原因——所以在入口就挡掉。
        #
        # 前端 `onWorkspaceChange` 会清空库，所以正常路径走不到这里；
        # 这条守的是**直接调 API 的调用方**。
        if (
            selected_workspace_id is not None
            and library_scope.workspace_id != selected_workspace_id
        ):
            raise ForbiddenError(
                message="素材库不属于所选工作空间",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )

    updated = await sessions.update_scope(
        token,
        tenant_id=body.tenant_id,
        workspace_id=selected_workspace_id,
        library_id=selected_library_id,
        permission_version=new_permission_version,
    )
    if updated is None:
        raise UnauthenticatedError(
            message="会话已过期，请重新登录", reason=ReasonCode.AUTH_SESSION_EXPIRED
        )

    return ContextSelectionResult(
        tenant_id=body.tenant_id,
        tenant_name=tenant.name,
        # 回显**写回会话后的权威值**，而不是请求参数的副本
        workspace_id=updated.workspace_id,
        workspace_name=workspace["name"] if workspace else None,
        library_id=updated.library_id,
        # 能力：同租户 = 当前会话那一份；跨租户 = 新租户的（见上文说明）。
        # 两种情况都**不会**因为「选了一个范围」而变大——选择不是授予。
        capabilities=capabilities,
        permission_version=membership.permission_version,
        credential_version=account.credential_version if account else 0,
        available=AvailableContexts(
            tenants=available_tenants,
            workspaces=[
                WorkspaceBriefView(
                    workspace_id=str(r["workspace_id"]),
                    name=str(r["name"]),
                    status=str(r["status"]),
                    revision=int(r.get("revision") or 1),
                )
                for r in ws_rows
            ],
        ),
    )


# ---------------------------------------------------------------------------
# AC-06 我的租户
# ---------------------------------------------------------------------------


@router.get("/tenants", response_model=PageView[TenantSummaryView])
async def list_my_tenants(
    request: Request, limit: int = Query(default=50, ge=1, le=200)
) -> PageView[TenantSummaryView]:
    """`AC-06`：**只列当前账号是成员的租户**。

    ## 这里没有 POST

    `AC-06` 原文：「客户不能在此创建租户；开通走平台受控操作或离线
    首次初始化邀请」。所以本模块**不注册** ``POST /tenants``——
    不是「还没做」，而是客户域永远不该有这条路径（防止有人补接口时
    顺手加一个客户自助开租户）。

    ## 为什么 ``next_cursor`` 恒为 ``None``

    成员关系条数由组织规模决定（一个账号能进的租户是个位数到几十个），
    一次性返回并显式声明「没有下一页」，比给一个假游标更诚实。
    真出现大规模多租户账号时再按 ``(created_at, tenant_id)`` 加游标。
    """
    from sparkrise.common.db import session_scope

    _auth, actor = _authenticated_actor(request)
    state = request.app.state.sr
    repo = AccountRepository()

    items: list[TenantSummaryView] = []
    async with session_scope(state.engine) as db:
        for m in await repo.list_memberships(db, str(actor.actor_id)):
            if m.status.value != "active":
                continue
            tenant = await repo.get_tenant(db, m.tenant_id)
            # 租户被停用时不返回：客户侧看到「不存在」比看到「已停用」更少歧义
            if tenant is None or tenant.status.value != "active":
                continue
            if len(items) >= limit:
                break
            items.append(
                TenantSummaryView(
                    tenant_id=tenant.tenant_id,
                    name=tenant.name,
                    status=tenant.status.value,
                    revision=tenant.revision,
                )
            )
        await db.commit()

    return PageView[TenantSummaryView](items=items, next_cursor=None)


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _authenticated_actor(request: Request) -> tuple[Any, Any]:
    """取 ``(AuthState, ActorContext)``，未登录抛 401。

    **不要求已选租户**：``AC-06``（列可进租户）和 ``AC-05``（选租户）
    必须在「还没选租户」时也能调用，所以不能直接用 ``current_scope``
    （它要求 ``actor.scope.tenant_id``，未选即 401）。
    """
    auth = getattr(request.state, "auth", None)
    actor = getattr(auth, "actor", None) if auth is not None else None
    if auth is None or actor is None:
        raise UnauthenticatedError(
            message="请先登录", reason=ReasonCode.AUTH_SESSION_EXPIRED
        )
    return auth, actor


def _idle_expires_at(session: Any) -> str | None:
    """会话的空闲到期时间（``last_active_at + 30 分钟``）。

    空值或解析失败返回 ``None``——宁可少一个字段，也不要抛 500。
    """
    if IDLE_TIMEOUT is None:
        return None
    raw = getattr(session, "last_active_at", None)
    if not raw:
        return None
    try:
        return (datetime.fromisoformat(str(raw)) + IDLE_TIMEOUT).isoformat()
    except ValueError:
        return None
