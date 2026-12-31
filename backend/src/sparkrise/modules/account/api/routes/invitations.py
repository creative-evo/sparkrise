"""account 团队邀请：签发（`AC-16`）与领取（`AC-17`）。

依据 `03` §2、`27` §5、`31` §171/§280：

| ID | 方法/路径 | 请求 | 契约要求 |
| --- | --- | --- | --- |
| AC-16 | ``GET /membership-invitations`` | 游标 | 本租户受权管理员；**后续查询无原 token** |
| AC-16 | ``POST /membership-invitations`` | 角色/资源grant/目标账号/幂等键 | **一次返回邀请链接**；领取前重新授权 |
| AC-17 | ``POST /invitation-claims`` | ``token``、``proof_kind``、``password?`` | 新账号**同事务**建 account/membership/grant；既有账号**先登录且匹配**；**不自动开付费权益** |

## `AC-16` 的三条硬约束

1. **原 token 只出现一次**
   `AC-16` 原文：「一次返回邀请链接，后续查询无原token」。
   库里只存 ``token_hash``（`BINARY(32)`），服务端**根本无法**再现原 token。
   GET 与 POST 的幂等重放都只回 ``invitation_id`` + ``claim_url=None``，
   并用 ``token_issued=False`` 明说「这条链接已经交付过，找不回来了」。

2. **必须是本租户受权管理员**
   签发邀请是**授予他人权限**的动作，走 ``account_manage``。

3. **领取前重新授权**
   签发时只做基本校验；真正的复核在 `AC-17` 领取那一刻
   （``recheck_inviter_authorization``）——签发到领取可能隔 72 小时。


## `AC-17` 三条硬约束

1. **新账号同事务**
   account / membership / 资源授权 必须在**同一个事务**里建，
   任一失败整体回滚——否则会留下「有账号没成员关系」或
   「有成员关系但邀请没被消费」的半成品，重试时状态就乱了。

2. **既有账号必须先登录且匹配**
   `27` §5 原文：「不出链接把他人账号自动绑入团队」。
   没登录时**不能**返回 403 了事——前端需要知道「去登录再回来」，
   所以返回 200 + ``requires_login=true``（这是契约里的字段）。

3. **不自动开付费权益**
   领取只建成员关系与**邀请里明写的**资源授权。积分账户、试用额度、
   付费权益一律不动：付费能力开通是平台受控流程（`AC-06` 同源原则）。

## 为什么这是 pre-auth 路径

`app/middleware/public_paths.py` 的 ``PUBLIC_PREFIXES`` 里有本路径
（`AuthGuardMiddleware` 与 `CsrfMiddleware` 都从该模块导入，是**唯一事实来源**）：
新用户**还没有会话**，拿邀请链接来领账号是登录之前的事。已有会话时中间件
照常注入 actor，本路由据此走「既有账号」分支。

注意本路径**只在** ``PUBLIC_PREFIXES``，**不在** ``CSRF_EXEMPT``——这是有意为之：
未登录时 `CsrfMiddleware` 读不到 session 本就放行；已登录领取则要求
``X-CSRF-Token``，对应 `31` §3「preauth 或已登录邀请证明/CSRF」的两半。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.contracts.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.common.db import ensure_utc
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.account.api.routes.billing import current_scope
from sparkrise.modules.account.api.routes.pagination import (
    Page,
    decode_cursor,
    filter_fingerprint,
    page_of,
)
from sparkrise.modules.account.application.password_service import hash_password
from sparkrise.modules.account.infrastructure.persistence.audit_repository import (
    ActorType,
    AuditAction,
    AuditReason,
    AuditRepository,
    Decision,
)
from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
    MembershipScopeRepository,
)
from sparkrise.modules.account.infrastructure.persistence.invitation_repository import (
    AcceptOutcome,
    InvitationRepository,
    InvitationStatus,
    accept_invitation,
    recheck_inviter_authorization,
)
from sparkrise.modules.account.infrastructure.persistence.repositories import (
    AccountRepository,
)
from sparkrise.modules.account.infrastructure.persistence.role_capability_repository import (
    ROLE_CODES,
)

log = get_logger("account.invitation.claim")

router = APIRouter(prefix="/api/v1/account", tags=["account"])


# ---------------------------------------------------------------------------
# DTO
# ---------------------------------------------------------------------------


class InvitationClaimRequest(BaseModel):
    """`31` §171：``token!``、``proof_kind!``、``password?``。

    ``proof_kind``：
    - ``password``：新账号领取，必须带新口令（同事务建账号）
    - ``session``：既有账号领取，用当前会话证明身份（必须已登录且名字匹配）

    **不接受** ``account_id`` / ``role_code`` / ``tenant_id``：
    邀请对象、角色、租户全部以邀请行里的记录为准，客户端说什么都不算。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    token: str = Field(min_length=16, max_length=200)
    proof_kind: str = Field(pattern="^(password|session)$")
    password: str | None = Field(default=None, max_length=128)


class InvitationClaimResult(BaseModel):
    """`31` §280：``{membership_id,tenant_id,account_name,status,requires_login}``。

    **不返回新口令**（`31` §280 原文）：口令是用户自己给的，
    服务端只存哈希，回显等于把它写进日志与浏览器历史。
    """

    model_config = ConfigDict(extra="forbid")

    membership_id: str | None = None
    tenant_id: str
    account_name: str
    status: str
    requires_login: bool


# ---------------------------------------------------------------------------
# AC-16
# ---------------------------------------------------------------------------


class InvitationView(BaseModel):
    """`31:281`：``{invitation_id, role, status, expires_at, revision, scope_grants安全摘要}``。

    **没有 token / token_hash**——`AC-16`「后续查询无原token」。
    """

    model_config = ConfigDict(extra="forbid")

    invitation_id: str
    role: str
    status: str
    expires_at: datetime
    revision: RevisionInt
    scope_grants: dict[str, Any]
    invitee_login_name: str
    accepted_membership_id: str | None = None


class InvitationIssuedView(InvitationView):
    """`AC-16` POST 的返回：**这一次**带 ``claim_url``。

    ``token_issued=False`` 时 ``claim_url`` 为 ``None``——那代表
    「这条邀请的链接此前已经交付过，服务端无从再现」。
    字段显式存在，是为了让调用方**不必靠 ``None`` 去猜**语义。
    """

    model_config = ConfigDict(extra="forbid")

    claim_url: str | None = None
    token_issued: bool = False


class InvitationIssueRequest(BaseModel):
    """`AC-16` POST：角色 / 资源 grant / 目标账号 / 幂等键。

    **不接受** ``tenant_id``（来自认证上下文）与 ``role``
    以外的角色体系（只 03 四角色）。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    invitee_login_name: str = Field(min_length=1, max_length=191)
    role_code: str = Field(min_length=1, max_length=32)
    scope_grants: dict[str, Any] | None = None
    command_id: str | None = Field(default=None, max_length=150)


@router.get("/membership-invitations", response_model=Page[InvitationView])
async def list_membership_invitations(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None, max_length=512),
) -> Page[InvitationView]:
    """`AC-16` GET：本租户邀请列表（**不含原 token**）。

    ## 为什么要列出「已领取的」

    撤销/排查需要看到全貌：一条邀请是 ``pending``（还能用）、
    ``accepted``（已被谁领取）、``revoked`` 还是 ``expired``，
    决定了「要不要重新发一张」。只列 pending 会让「这条链接怎么没用了」
    无处可查。
    """
    from sparkrise.common.db import session_scope, to_db_naive

    scope = current_scope(request)
    scope.require("account_manage")
    state = request.app.state.sr
    repo = InvitationRepository()

    filters = filter_fingerprint("membership-invitations", scope.tenant_id)
    pos = decode_cursor(cursor, filters=filters)
    after = None if pos is None else (to_db_naive(pos[0]), pos[1])

    async with session_scope(state.engine) as db:
        rows = await repo.list_page(
            db, tenant_id=scope.tenant_id, limit=limit + 1, after=after
        )
        await db.commit()

    items, next_cursor = page_of(
        rows, limit=limit, filters=filters,
        key=lambda r: (r["created_at"], r["invitation_id"]),
    )
    return Page[InvitationView](
        items=[_invitation_view(r) for r in items], next_cursor=next_cursor
    )


@router.post(
    "/membership-invitations",
    response_model=InvitationIssuedView,
    status_code=201,
)
async def issue_membership_invitation(
    body: InvitationIssueRequest, request: Request
) -> InvitationIssuedView:
    """`AC-16` POST：签发一次性邀请（**原链接只在这里返回一次**）。

    ## 幂等

    契约要求「幂等键」。这里用**自然键**去重：
    同 ``(租户, 登录名, 角色)`` 已有 ``pending`` 邀请时不再签发第二张，
    而是返回原邀请且 ``token_issued=false``。

    为什么不用 ``command_id`` 存一张幂等表：两张都有效的邀请意味着
    「撤销其中一张」并不能真的拦住那个人（另一张还能用），
    而原 token 反正也再现不了——重放的正确回答就是「这张，链接已交付」。

    ## 撤销/过期不阻塞重发

    只有 ``pending`` 才算「已有」。已撤销/已过期的邀请允许重新签发
    （那正是用户要的），历史行保留以便追溯。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("account_manage")

    if body.role_code not in ROLE_CODES:
        raise ValidationError(
            message=f"未知角色 {body.role_code!r}，只接受 {list(ROLE_CODES)}",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    grants = _validate_scope_grants(body.scope_grants)

    state = request.app.state.sr
    repo = InvitationRepository()

    async with session_scope(state.engine) as db:
        pending = await repo.find_pending_by_login(
            db,
            tenant_id=scope.tenant_id,
            invitee_login_name=body.invitee_login_name,
            role_code=body.role_code,
        )
        if pending is not None:
            await db.commit()
            return InvitationIssuedView(
                **_invitation_view(pending).model_dump(),
                claim_url=None,
                token_issued=False,
            )

        issued = await repo.create(
            db,
            tenant_id=scope.tenant_id,
            invitee_login_name=body.invitee_login_name,
            role_code=body.role_code,
            scope_grants=grants,
            invited_by_account_id=scope.account_id,
        )
        created = await repo.get(
            db, tenant_id=scope.tenant_id, invitation_id=issued.invitation_id
        )
        await db.commit()

    if created is None:  # pragma: no cover - 刚写入即读不到属真实故障
        raise NotFoundError(message="邀请不存在")

    return InvitationIssuedView(
        **_invitation_view(created).model_dump(),
        claim_url=_claim_url(request, issued.token),
        token_issued=True,
    )


# ---------------------------------------------------------------------------
# AC-17
# ---------------------------------------------------------------------------


@router.post("/invitation-claims", response_model=InvitationClaimResult)
async def claim_invitation(
    body: InvitationClaimRequest, request: Request
) -> InvitationClaimResult:
    """`AC-17`：领取邀请（幂等；一次使用后不可复用）。

    失败语义（与仓储层一致）：
    - token 不存在 → 404（不区分「不存在」与「已被撤销」，避免探测）
    - 已过期 → 400
    - 已被别人领取 → 409
    - 已撤销 / 邀请人已失权 / 账号名不匹配 → 403
    """
    from sparkrise.common.db import session_scope

    state = request.app.state.sr
    invitations = InvitationRepository()
    accounts = AccountRepository()

    auth = getattr(request.state, "auth", None)
    actor = getattr(auth, "actor", None) if auth is not None else None

    async with session_scope(state.engine) as db:
        inv = await invitations.get_by_token(db, body.token)
        if inv is None:
            raise NotFoundError(message="邀请不存在或已失效")

        existing = await accounts.get_account_by_name(db, inv.invitee_login_name)

        # ---------------- 既有账号：先登录且匹配 ----------------
        if existing is not None:
            if actor is None or str(actor.actor_id) != existing.account_id:
                # 不是「拒绝」，而是「这一步需要登录」：前端据此引导登录后重试。
                # **不建任何东西**，邀请保持 pending。
                await db.commit()
                return InvitationClaimResult(
                    membership_id=None,
                    tenant_id=inv.tenant_id,
                    account_name=existing.account_name,
                    status="requires_login",
                    requires_login=True,
                )

            outcome, membership_id = await accept_invitation(
                db,
                token=body.token,
                authenticated_account=existing,
                repo=invitations,
            )
            # 既有账号领取同样要落邀请里声明的 grants（此前漏调，声明被静默丢弃）
            await _apply_scope_grants(
                db,
                tenant_id=inv.tenant_id,
                membership_id=membership_id,
                scope_grants=inv.scope_grants,
            )
            # 领取后自动补该租户现有库的库级授权（与显式 business_node grant 并存）
            await _seed_library_grants_for_claim(
                db, state=state, tenant_id=inv.tenant_id, membership_id=membership_id
            )
            await _audit(
                db, request, inv.tenant_id, existing.account_id, Decision.ALLOW
            )
            await db.commit()
            return InvitationClaimResult(
                membership_id=membership_id or None,
                tenant_id=inv.tenant_id,
                account_name=existing.account_name,
                status=outcome.value,
                requires_login=False,
            )

        # ---------------- 新账号：同事务建 account/membership/grant ----------------
        if body.proof_kind != "password" or not body.password:
            raise ValidationError(
                message="新账号领取邀请必须提供新口令（proof_kind=password）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        _assert_claimable(inv.status)
        now = datetime.now(UTC)
        expires = ensure_utc(inv.expires_at)
        if expires is not None and expires <= now:
            raise ValidationError(
                message="邀请已过期", reason=ReasonCode.VALIDATION_FAILED
            )

        # 重验邀请人与租户（`27` §5：不信签发时快照）
        if not await recheck_inviter_authorization(db, inv):
            raise ForbiddenError(
                message="邀请人已无授权", reason=ReasonCode.AUTH_SCOPE_MISSING
            )

        # 口令强度校验在 hash_password 里（不合格直接抛，账号不会建出来）
        password_hash = hash_password(body.password)

        account_id = await accounts.create_account(
            db, account_name=inv.invitee_login_name, password_hash=password_hash
        )
        membership_id = await invitations.create_membership(
            db,
            tenant_id=inv.tenant_id,
            account_id=account_id,
            role_code=inv.role_code,
        )
        # 抢占邀请（CAS）：失败说明别人抢先，整体回滚（不留下孤儿账号/成员）
        ok = await invitations.consume(
            db,
            invitation_id=inv.invitation_id,
            expected_revision=inv.revision,
            accepted_account_id=account_id,
            accepted_membership_id=membership_id,
        )
        if not ok:
            raise ConflictError(message="邀请正在被处理，请重试")

        await _apply_scope_grants(
            db,
            tenant_id=inv.tenant_id,
            membership_id=membership_id,
            scope_grants=inv.scope_grants,
        )
        # 领取后自动补该租户现有库的库级授权（与显式 business_node grant 并存）
        await _seed_library_grants_for_claim(
            db, state=state, tenant_id=inv.tenant_id, membership_id=membership_id
        )

        # **不自动开付费权益**：不建积分账户、不发点、不开试用。
        # 付费能力由平台受控流程开通（`03` §2 AC-06 同源原则）。

        await _audit(db, request, inv.tenant_id, account_id, Decision.ALLOW)
        await db.commit()

        log.info("邀请已被新账号领取", extra=log_extra(event_name="invitation.claimed"))
        return InvitationClaimResult(
            membership_id=membership_id,
            tenant_id=inv.tenant_id,
            account_name=inv.invitee_login_name,
            status=AcceptOutcome.ACCEPTED.value,
            requires_login=False,
        )


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _invitation_view(row: dict[str, Any]) -> InvitationView:
    """仓储行 → `AC-16` 视图（**不含 token / token_hash**）。"""
    return InvitationView(
        invitation_id=str(row["invitation_id"]),
        role=str(row["role_code"]),
        status=str(row["status"]),
        expires_at=row["expires_at"],
        revision=int(row["revision"]),
        scope_grants=(
            row.get("scope_grants")
            if isinstance(row.get("scope_grants"), dict)
            else {}
        ),
        invitee_login_name=str(row.get("invitee_login_name") or ""),
        accepted_membership_id=row.get("accepted_membership_id"),
    )


def _claim_url(request: Request, token: str) -> str:
    """邀请链接：``<public_base_url>/invite#token=<token>``。

    ## 为什么 token 在 fragment 而不是 query

    `23` §12：「token 从 **fragment** 读入内存后立即 replaceState 清地址，
    禁止分析 SDK/日志/持久草稿收集」。fragment 不进 HTTP 请求行，
    因此不会落到服务器访问日志、Referer 或代理日志里。

    前端 `InvitePage` 读的就是 ``#token=``（见
    ``frontend/src/features/claim-invitation/invitation.ts``）。
    """
    settings = getattr(getattr(request.app.state, "sr", None), "settings", None)
    base = str(getattr(settings, "public_base_url", "") or "").rstrip("/")
    path = f"/invite#token={token}"
    return f"{base}{path}" if base else path


def _validate_scope_grants(raw: dict[str, Any] | None) -> dict[str, Any]:
    """校验 ``scope_grants`` 形状，**不合规直接拒**。

    `26` DBT-086 的登记形状是::

        {"grants": [{"resource_type": "library",
                     "resource_id": "lib_1",
                     "actions": ["read"]}]}

    为什么要在这里拒绝而不是领用时静默跳过：签发时接受一份**无法落地**的
    grant，管理端会以为「已经授权了这个库」，而领取后成员其实什么都看不到。
    宁可在签发这一步 422。
    """
    if raw is None:
        return {"grants": []}
    if not isinstance(raw, dict):
        raise ValidationError(
            message="scope_grants 必须是对象", reason=ReasonCode.VALIDATION_FAILED
        )
    grants = raw.get("grants", [])
    if not isinstance(grants, list):
        raise ValidationError(
            message="scope_grants.grants 必须是数组",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    for item in grants:
        if not isinstance(item, dict):
            raise ValidationError(
                message="scope_grants.grants 的每一项必须是对象",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        resource_type = item.get("resource_type")
        resource_id = item.get("resource_id")
        actions = item.get("actions")
        if not isinstance(resource_type, str) or not resource_type.strip():
            raise ValidationError(
                message="grant.resource_type 必须是非空字符串",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not isinstance(resource_id, str) or not resource_id.strip():
            raise ValidationError(
                message="grant.resource_id 必须是非空字符串",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if (
            not isinstance(actions, list)
            or not actions
            or any(not isinstance(a, str) or not a.strip() for a in actions)
        ):
            raise ValidationError(
                message="grant.actions 必须是非空的非空字符串数组",
                reason=ReasonCode.VALIDATION_FAILED,
            )
    return {"grants": grants}


def _assert_claimable(state_value: str) -> None:
    """非 ``pending`` 的邀请一律不可领取（已被认领的走既有账号分支）。

    错误码在这一处定义，避免两个分支各写一份而漂移。
    """
    if state_value == InvitationStatus.REVOKED.value:
        raise ForbiddenError(
            message="邀请已撤销", reason=ReasonCode.AUTH_SCOPE_MISSING
        )
    if state_value == InvitationStatus.EXPIRED.value:
        raise ValidationError(
            message="邀请已过期", reason=ReasonCode.VALIDATION_FAILED
        )
    if state_value == InvitationStatus.ACCEPTED.value:
        raise ConflictError(message="邀请已被领取")
    if state_value != InvitationStatus.PENDING.value:
        # 未知状态：保守拒绝，不猜「大概还能用」
        raise ConflictError(message="邀请当前状态不可领取")


async def _apply_scope_grants(
    db: Any, *, tenant_id: str, membership_id: str, scope_grants: dict[str, Any]
) -> None:
    """把邀请里的资源授权落到 ``account_membership_scope``。

    ``scope_grants`` 的登记形状（`26` DBT-086，JSON）::

        {"grants": [{"resource_type": "library",
                     "resource_id": "lib_1",
                     "actions": ["read"]}]}

    形状不认识时**不猜**：记日志并跳过。宁可不放大权限，
    也不能把「任意 dict」当成「全都放行」。
    """
    if not isinstance(scope_grants, dict):
        return
    raw = scope_grants.get("grants")
    if not isinstance(raw, list):
        return

    repo = MembershipScopeRepository()
    for item in raw:
        if not isinstance(item, dict):
            continue
        resource_type = item.get("resource_type")
        resource_id = item.get("resource_id")
        actions = item.get("actions")
        if (
            not isinstance(resource_type, str)
            or not isinstance(resource_id, str)
            or not isinstance(actions, list)
            or not actions
        ):
            log.warning(
                "邀请里的资源授权形状不认识，已跳过",
                extra=log_extra(event_name="invitation.grant.skipped"),
            )
            continue
        await repo.grant(
            db,
            tenant_id=tenant_id,
            membership_id=membership_id,
            resource_type=resource_type,
            resource_id=resource_id,
            actions=[str(a) for a in actions],
            include_descendants=bool(item.get("include_descendants")),
        )


async def _seed_library_grants_for_claim(
    db: Any, *, state: Any, tenant_id: str, membership_id: str
) -> None:
    """邀请领取后给新成员补种该租户现有库的库级 ``["read", "write"]`` grant。

    用户裁决（2026-12 批次 2 D1/D2/D3）：领取时**总是**自动补库级授权
    （即使邀请显式带了 ``business_node`` grant 也并存）；动作集合
    ``["read", "write"]``（read 供 observation_scope 可见性兜底）。

    best-effort：查库/补种失败只记 warning，不让领取本身失败
    （成员关系与邀请消费是主流程，库级授权可由管理员补授）。
    """
    if not membership_id or getattr(state, "engine", None) is None:
        return
    from sparkrise.modules.account.application.seed_scope_grants import (
        ensure_library_grants_for_membership,
    )
    from sparkrise.modules.account.infrastructure.adapters.asset_library_provisioner import (
        AssetLibraryProvisioner,
    )

    try:
        views = await AssetLibraryProvisioner(state.engine).list_tenant_libraries(
            tenant_id=tenant_id
        )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "邀请领取补种库级授权：查库失败（跳过）",
            extra=log_extra(
                event_name="invitation.library_grant.lookup_failed",
                error_type=type(exc).__name__,
            ),
        )
        return
    library_ids = [v.library_id for v in views if v.status == "enabled"]
    if not library_ids:
        return
    try:
        await ensure_library_grants_for_membership(
            db,
            tenant_id=tenant_id,
            membership_id=membership_id,
            library_ids=library_ids,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "邀请领取补种库级授权失败（跳过，可由管理员补授）",
            extra=log_extra(
                event_name="invitation.library_grant.failed",
                error_type=type(exc).__name__,
            ),
        )


async def _audit(
    db: Any, request: Request, tenant_id: str, account_id: str, decision: Decision
) -> None:
    """写一条领取审计（**失败不阻断**：审计写不进不该让用户领不了邀请）。"""
    import secrets

    await AuditRepository().record_safely(
        db,
        action=AuditAction.INVITATION_CLAIMED,
        decision=decision,
        reason_code=AuditReason.OK,
        trace_id=getattr(request.state, "trace_id", None) or secrets.token_hex(16),
        tenant_id=tenant_id,
        actor_type=ActorType.CUSTOMER,
        actor_id=account_id,
        target_id=account_id,
        metadata={"realm": "customer"},
        # `UE-audit-02`：领取邀请是幂等写（重复点击/重试会到这儿）。
        # 幂等键缺失时传 None——**不编造**，编出来的 id 会把两次不同请求
        # 伪装成一次重试，比留空更误导排查。
        command_id=request.headers.get("X-Idempotency-Key"),
    )
