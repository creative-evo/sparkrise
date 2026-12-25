"""console realm：认证 / 会话 / 平台只读目录（MG-01~08、13、19、20）。

依据 `03` §9.1 管理域资源族 + `31` §3 方法表 + `31` §18.3/§20.1 投影。

## 三个必须记住的边界

1. **路径不带 ``/api/v1/{owner}``**，而是 ``/admin-api/v1/...``；
   owner 由本文件固定为 account，**不接受客户端自报**。
2. **Cookie 是 ``__Host-sr_admin``**：客户 Cookie 送到这里一律
   ``AUTH_REALM_MISMATCH``（`27` §5「互不接受」）。
3. **不是「客户管理员的超集」**：租户管理员看自己租户，平台工作人员
   看平台摘要；两边的能力来源完全不同（`03` §9.1 原文）。

## MG-01/02 的接线状态

授权码 + PKCE S256 + nonce/state + MFA 校验已实现（`application/oidc_flow.py`
+ `common/auth/oidc_jwt.py`）。**受信 IdP 本身仍是外部依赖**（`33` EXT-09）：
`SPARKRISE_OIDC_*` 未配置时这两个入口照旧返回 503 `NOT_IMPLEMENTED`，
**绝不**退回共享口令/本地密码/跳过 MFA——`27:277`「IdP/JWKS 验签或 MFA
声明不可信时拒新登录/step-up/变更」。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, ConfigDict

from sparkrise.common.auth.oidc_jwt import IdTokenInvalid
from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ForbiddenError,
    NotFoundError,
    ReasonCode,
    UnauthenticatedError,
    ValidationError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.account.application.admin_session_service import (
    admin_cookie_attrs,
)
from sparkrise.modules.account.application.oidc_flow import (
    OidcClient,
    OidcConfig,
    OidcStateStore,
    require_config,
    require_fresh_auth,
    require_mfa,
    safe_return_to,
)
from sparkrise.modules.account.infrastructure.persistence import admin_queries as q
from sparkrise.modules.account.api.admin_catalog import (
    CAP_AUDIT,
    CAP_LEDGER,
    CAP_OPERATOR,
    CAP_POLICY,
    CAP_RUNTIME,
    CAP_SESSION,
    CAP_TENANT,
    audit_action_scope,
)
from sparkrise.modules.account.api.admin_deps import (
    ADMIN_COOKIE,
    AdminPrincipal,
    Page,
    _sessions,
    current_operator,
    db_session_factory,
    decode_cursor,
    encode_cursor,
    filter_fingerprint,
    require_admin_csrf,
)

router = APIRouter(prefix="/admin-api/v1", tags=["account-admin"])

#: MG-01/MG-02 的事件日志（`27:146` 要求拒绝/恢复可审）。
#: **只记事件名与分类码**，绝不把 code/state/nonce/token 写进日志（`03:307`）。
log = get_logger("account.admin_api")


# ---------------------------------------------------------------------------
# 响应模型（**显式白名单**，不序列化 ORM/仓储 dict）
# ---------------------------------------------------------------------------


class OperatorBrief(BaseModel):
    """会话里的操作者摘要（`31` §18.1）。

    ``permission_version`` 是**十进制字符串**——版本号只用于判断
    「会话是否过期」，不参与算术。不含 issuer/subject/token。
    """

    model_config = ConfigDict(extra="forbid")

    operator_id: str
    display_name: str
    role_codes: list[str]
    permission_version: str
    capabilities: list[str]


class AdminSessionView(BaseModel):
    """``MG-02``/``MG-03`` 返回。**只给岗位摘要**，不给 IdP 任何东西。"""

    model_config = ConfigDict(extra="forbid")

    realm: str
    operator: OperatorBrief
    authenticated_at: str
    idle_expires_at: str
    absolute_expires_at: str
    mfa_within_window: bool
    #: CSRF 明文（登录时下发一次；刷新页面后由 MG-03 补发）。
    #: 与客户域 ``SessionView.csrf_token`` 同名，前端的双提交逻辑不用分叉。
    #: 旧会话解不出 → ``None``，前端应引导重新登录（而不是让写操作一律 403）。
    csrf_token: str | None = None


class OIDCRedirect(BaseModel):
    """``MG-01`` 的 302 目标。当前未接线 IdP，此模型只为契约形状。"""

    model_config = ConfigDict(extra="forbid")

    location: str
    state: str
    nonce: str
    code_challenge: str
    code_challenge_method: str


class OperatorSummary(BaseModel):
    """``MG-04``：最小身份/岗位/状态摘要。**无 IdP token、无 issuer。**"""

    model_config = ConfigDict(extra="forbid")

    operator_id: str
    display_name: str
    role_codes: list[str]
    status: str
    permission_version: str
    last_login_at: str | None
    created_at: str
    #: 行乐观锁版本（`account_platform_operator.revision`）。
    #: `31:269` 的 `OperatorSummary` 字段清单里本来就有——漏了它，
    #: `operator.set_roles` 的必填 `expected_revision` 就没有合法来源
    #: （`UE-mg04-01`）。**与 `permission_version` 不是同一个值**：
    #: 后者是「岗位/停用变更版本」（会话复核用），前者是行 CAS 版本。
    revision: str


class TenantSummary(BaseModel):
    """``MG-05``：租户运行/开通摘要。**无客户正文、无平台 Token。**

    ``revision`` 是 ``account_tenant.revision``（行修订号），
    ``tenant.suspend``/``tenant.resume`` 的 ``expected_revision`` 由它直接取，
    客户端不得手填。与客户侧 ``TenantSummaryView``（`31` §277
    ``TenantSummary = {tenant_id,name,status,revision}``）同源同义。
    """

    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    name: str
    status: str
    revision: RevisionInt
    settings_version: str
    created_at: str
    updated_at: str


class PolicyAdminSummary(BaseModel):
    """``MG-06``：策略版本摘要。**只读；草稿/激活走 MG-09/11。**"""

    model_config = ConfigDict(extra="forbid")

    policy_id: str
    policy_key: str
    scope_key: str
    catalog_scope: str
    version_no: int
    schema_version: str
    status: str
    activated_at: str | None
    created_at: str
    revision: str


class AuditSummary(BaseModel):
    """``MG-07`` = ``AuditSummaryV1``（`31` §18.3）。

    刻意**不输出** ``actor_id``/IP/``target_id``/metadata 整包/正文。
    """

    model_config = ConfigDict(extra="forbid")

    audit_event_id: str
    #: ISO8601 字符串（`31` §18.3：time=occurred_at）。
    #:
    #: 仓储给的是 ``datetime``，而契约要求这个 DTO 输出字符串；
    #: 这里保持 ``str``，由 :func:`_audit_summary` 统一转换。
    #: （曾经直接 ``AuditSummary(**r)``，表非空就 pydantic ValidationError → 500。）
    time: str
    owner: str
    action: str
    decision: str
    #: `31` §18.3：safe_code=reason_code **可 null**、trace_id 同理。
    #: 声明成必填 ``str`` 会让「没有原因码/没有 trace」的历史行整页 500。
    safe_code: str | None
    trace_id: str | None
    target_tenant_id: str | None
    operation_id: str | None


class PointsAccountBrief(BaseModel):
    """点数账户摘要。**只读，不允许 PATCH 余额**（`27` §14.1 ledger.read）。"""

    model_config = ConfigDict(extra="forbid")

    points_account_id: str
    tenant_id: str
    workspace_id: str | None
    scope_kind: str
    total_points: int
    reserved_points: int
    available_points: int
    revision: str


class BillingSummary(BaseModel):
    """``MG-08``：账单摘要（``ledger.read``）。不含客户原文/私聊。"""

    model_config = ConfigDict(extra="forbid")

    bill_id: str
    points_account_id: str
    operation: str
    change_points: int
    balance_after: int
    owner_service: str
    refund_kind: str | None
    created_at: str


class RechargeOrderView(BaseModel):
    """``MG-19``（`31` §20.1）。金额是十进制字符串，CNY 精确到分。"""

    model_config = ConfigDict(extra="forbid")

    order_id: str
    tenant_id: str
    points_account_id: str
    offer_id: str
    pricing_policy_ref: str
    points: int
    cash_amount: str
    currency: str
    status: str
    refund_status: str
    expires_at: str
    paid_at: str | None
    revision: str
    created_at: str


class CashEntryView(BaseModel):
    """``MG-20``（`31` §20.1）：**不可变资金账最小投影**。

    ``evidence_status`` 只给状态，不给原 ``evidence_ref``/hash/URL。
    """

    model_config = ConfigDict(extra="forbid")

    entry_id: str
    order_id: str
    kind: str
    amount: str
    currency: str
    occurred_at: str
    confirmed_at: str
    origin_entry_id: str | None
    billing_record_id: str | None
    evidence_status: str


class PointsSummary(BaseModel):
    """``MG-21``：点数账户只读摘要（`31` §277 ``PointsSummary`` 同形状）。

    ``revision`` 是 ``account_points_account.revision`` 行修订号，是
    ``points.grant``/``points.adjustment`` 的 ``expected_revision`` 与
    ``payment.confirm_receipt``/``payment.authorize_refund`` 的
    ``expected_account_revision`` 的**唯一可信来源**：别的响应都拿不到它。
    """

    model_config = ConfigDict(extra="forbid")

    points_account_id: str
    total_points: int
    reserved_points: int
    available_points: int
    revision: str


class RuntimeSummary(BaseModel):
    """``MG-13``：安全摘要。**无任意 SQL、内部 URL、原文或密钥。**"""

    model_config = ConfigDict(extra="forbid")

    scope: str
    alerts_by_severity: dict[str, int]
    dead_letters_pending: int
    operations_by_status: dict[str, int]
    operations_expired_unreconciled: int
    runtime_guard: dict[str, object] | None
    observed_at: str


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value else None


def _refund_status(row: dict) -> str:
    """退款状态**三态**，优先级：已出款 > 申请中 > 未申请。

    ``refunded`` 只认 ``refund_entry_id``（真实资金分录落了才算）；
    订单在 ``refunding``（`AC-21` 只申请退款、未出款）时如实回报
    ``refunding``，**不能塌成 ``none``**——否则用户侧显示「退款申请中」、
    运营后台显示「未退款」，两边对不上，运营会以为用户没申请。
    """
    if row.get("refund_entry_id"):
        return "refunded"
    if row.get("status") == "refunding":
        return "refunding"
    return "none"


def _page_of(rows: list[dict], *, limit: int, filters: str, key) -> tuple[list, str | None]:
    """把 ``limit + 1`` 行切成 ``(items, next_cursor)``。"""
    has_more = len(rows) > limit
    page = rows[:limit]
    cursor = None
    if has_more and page:
        last = key(page[-1])
        cursor = encode_cursor(last[0], last[1], filters=filters)
    return page, cursor


def _session_view(principal: AdminPrincipal) -> AdminSessionView:
    return AdminSessionView(
        realm="platform_admin",
        operator=OperatorBrief(
            operator_id=principal.operator_id,
            display_name=principal.display_name,
            role_codes=list(principal.role_codes),
            permission_version=str(principal.permission_version),
            capabilities=sorted(principal.capabilities),
        ),
        authenticated_at=principal.auth_time.astimezone(UTC).isoformat(),
        idle_expires_at=principal.idle_expires_at.astimezone(UTC).isoformat(),
        absolute_expires_at=principal.absolute_expires_at.astimezone(UTC).isoformat(),
        mfa_within_window=principal.mfa_within(),
        csrf_token=principal.csrf_plaintext,
    )


# ---------------------------------------------------------------------------
# MG-01 / MG-02：OIDC 授权码 + PKCE S256 + MFA
# ---------------------------------------------------------------------------


def _runtime(request: Request | None):
    """取 ``app.state.sr``。

    ``request is None`` 只出现在**单元测试直接调用端点函数**时（真实请求
    一定带 request）。此时按「运行时未装配」处理，走的还是 503 那条路径，
    与「IdP 未配置」语义一致——不给测试开一条假成功的小门。
    """
    if request is None:
        return None
    return getattr(getattr(request.app, "state", None), "sr", None)


def _oidc_config(request: Request | None) -> OidcConfig:
    """取受控 OIDC 配置；不全 → 503 E0007（`33` EXT-09 外部依赖未验证）。"""
    state = _runtime(request)
    return require_config(getattr(state, "settings", None))


def _oidc_state_store(request: Request | None, config: OidcConfig) -> OidcStateStore:
    state = _runtime(request)
    cache = getattr(state, "cache", None)
    if cache is None:
        raise DependencyUnavailableError(
            message="认证服务未就绪", reason=ReasonCode.DEPENDENCY_TIMEOUT
        )
    settings = getattr(state, "settings", None)
    return OidcStateStore(
        cache,
        ttl_seconds=config.state_ttl_seconds,
        environment=getattr(settings, "environment", None),
    )


@router.get("/auth/oidc/start", response_model=OIDCRedirect)
async def oidc_start(
    request: Request = None,  # type: ignore[assignment]
    purpose: Annotated[str, Query(pattern="^(login|step_up)$")] = "login",
    return_to: Annotated[str | None, Query(max_length=512)] = None,
) -> OIDCRedirect:
    """``MG-01``：受信 issuer 授权码 + PKCE S256 的起点（`03:267`）。

    - **返回 JSON 而不是 302**：`31:292` 的 ``OIDCRedirect`` 形状就是
      ``location/state/nonce/code_challenge/code_challenge_method``；
      console 前端（`AdminLoginPage.vue:58`）按 JSON 解析并校验
      ``location`` 必须是 https，改 302 会让它拿不到这四个字段。
      「一次性 state/nonce/PKCE」是在服务端生成的，与响应形态无关。
    - **``step_up`` 绑定当前 operator**（`03:297`）：先过
      ``current_operator``（会查库核状态/权限版本），把 operator 与
      **当前 auth_time** 一起存进一次性 state，回调时要求新 token 的
      ``auth_time`` 严格更新——否则「拿旧 token 重放」就能冒充再认证。
    - **IdP 未配置 → 503**：不伪造 state/nonce 假装能换 token。
    """
    config = _oidc_config(request)
    store = _oidc_state_store(request, config)

    operator_id: str | None = None
    prev_auth_time: float | None = None
    if purpose == "step_up":
        # 拿普通客户会话/无会话都不可能走到这里：current_operator 只认
        # __Host-sr_admin，且逐请求复核岗位与状态（`27:73`）。
        principal = await current_operator(request)
        operator_id = principal.operator_id
        prev_auth_time = principal.auth_time.timestamp()

    pending = await store.begin(
        config,
        purpose=purpose,
        return_to=return_to,
        operator_id=operator_id,
        prev_auth_time=prev_auth_time,
    )
    return OIDCRedirect(
        location=pending.location,
        state=pending.state,
        nonce=pending.nonce,
        code_challenge=pending.code_challenge,
        code_challenge_method=pending.code_challenge_method,
    )


@router.get(
    "/auth/oidc/callback",
    response_model=AdminSessionView,
    responses={
        303: {
            "description": (
                "登录成功：签发 __Host-sr_admin 后 303 到 console 站内白名单路径"
                "（`31:174`；不返回 JSON 会话体）"
            )
        }
    },
)
async def oidc_callback(  # noqa: PLR0912, PLR0915
    request: Request = None,  # type: ignore[assignment]
    code: Annotated[str | None, Query(max_length=512)] = None,
    state: Annotated[str | None, Query(max_length=256)] = None,
    error: Annotated[str | None, Query(max_length=64)] = None,
) -> Response:
    """``MG-02``：服务端兑换 + 完整 OIDC/MFA 验证后签发后台 Cookie（`03:268`）。

    处理顺序（任何一步失败都不签发会话）：

    1. **state 一次性**：``getdel`` 取回即删，重放 → 401 ``AUTH_CSRF_INVALID``
    2. **服务端兑换**：``code`` + ``code_verifier``（PKCE S256）→ token 端点
    3. **ID Token**：签名（只认 RS256）+ ``iss``/``aud``/``exp``/``nonce``
    4. **MFA**：``amr`` 必须含已注册第二因子；``auth_time`` 必须新鲜
    5. **身份绑定**：``(issuer, subject)`` 精确匹配 operator，且 ``active``
    6. **签发**：``__Host-sr_admin`` 不透明 Cookie + 303 回站内白名单路径

    **不打印查询参数**：``code``/``state``/``nonce`` 属于凭据
    （`03:307`「认证/回调/邀请日志脱敏，不记录口令、原token、code/nonce或完整claim」）。
    本函数只记录事件名与失败分类。
    """
    config = _oidc_config(request)
    store = _oidc_state_store(request, config)

    # 1) state：一次性。**先消费再兑换**——即便后面兑换失败，这个 state 也作废，
    #    攻击者不能拿同一个 state 反复试 code。
    record = await store.consume(state)

    if error:
        # IdP 主动拒绝（access_denied/interaction_required …）。不回显 error 原文。
        log.warning(
            "IdP 拒绝授权",
            extra=log_extra(
                event_name="admin.oidc.idp_error", safe_code=record.purpose
            ),
        )
        raise UnauthenticatedError(
            message="登录未完成，请重新发起登录",
            reason=ReasonCode.AUTH_REALM_MISMATCH,
        )
    if not code:
        raise UnauthenticatedError(
            message="登录回调缺少授权码，请重新发起登录",
            reason=ReasonCode.AUTH_REALM_MISMATCH,
        )

    # 2)+3) 兑换与校验
    client = OidcClient(config)
    id_token = await client.exchange_code(
        code=code, code_verifier=record.code_verifier
    )
    try:
        claims = await client.verify_id_token(id_token, nonce=record.nonce)
    except IdTokenInvalid as exc:
        # 只记分类码（alg_not_allowed/nonce_mismatch/...），不记 token 内容
        log.warning(
            "ID Token 校验失败",
            extra=log_extra(
                event_name="admin.oidc.id_token_invalid", safe_code=exc.code
            ),
        )
        raise UnauthenticatedError(
            message="登录失败，请重新发起登录",
            reason=ReasonCode.AUTH_REALM_MISMATCH,
        ) from exc

    # 4) MFA + auth_time 新鲜度
    require_mfa(claims)
    require_fresh_auth(
        claims,
        max_age_seconds=config.max_auth_age_seconds,
        must_be_after=record.prev_auth_time if record.purpose == "step_up" else None,
    )

    from sparkrise.modules.account.application.admin_session_service import (
        _InvalidOperator as _SessionInvalidOperator,
    )
    from sparkrise.modules.account.application.admin_session_service import (
        _MfaRequired as _SessionMfaRequired,
    )
    from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
        PlatformOperatorRepository,
    )

    # 5) 身份绑定 + 签发（同一 UoW：绑定读取与会话签发之间不留窗口）
    async with db_session_factory(request) as db:
        repo = PlatformOperatorRepository()
        if record.purpose == "step_up":
            row = await repo.get(db, operator_id=str(record.operator_id or ""))
            # step_up 必须回到**同一个** operator 的同一个 IdP 主体
            if (
                row is None
                or str(row.get("oidc_issuer")) != claims.issuer
                or str(row.get("oidc_subject")) != claims.subject
            ):
                raise ForbiddenError(
                    message="当前身份与发起再认证的工作人员不一致",
                    reason=ReasonCode.AUTH_REALM_MISMATCH,
                )
        else:
            row = await repo.find_for_login(
                db, issuer=claims.issuer, subject=claims.subject
            )

        if row is None or str(row.get("status")) != "active":
            # 「不存在」与「已停用」同一条消息：不泄漏账号存在性（`03:307`）
            log.warning(
                "OIDC 身份无有效平台岗位",
                extra=log_extra(event_name="admin.oidc.operator_unavailable"),
            )
            raise ForbiddenError(
                message="该身份没有有效的管理端访问权限",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )

        try:
            issued = await _sessions(request).issue(
                operator_id=str(row["operator_id"]),
                role_codes=tuple(str(r) for r in (row.get("role_codes") or [])),
                permission_version=int(row["permission_version"]),
                oidc_issuer=claims.issuer,
                oidc_subject=claims.subject,
                acr=claims.acr,
                amr=claims.amr,
            )
        except _SessionMfaRequired as exc:  # pragma: no cover - require_mfa 已挡
            raise ForbiddenError(
                message="登录缺少多因子认证证据",
                reason=ReasonCode.AUTH_MFA_REQUIRED,
            ) from exc
        except _SessionInvalidOperator as exc:
            raise ForbiddenError(
                message="该身份的岗位不在平台注册范围",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            ) from exc

        await repo.mark_login(
            db, operator_id=str(row["operator_id"]), at=datetime.now(UTC)
        )

    # 6) 303 回站内白名单路径（`31:174`：callback 303 仅 console 白名单路径）
    target = safe_return_to(record.return_to, config.return_path)
    response = RedirectResponse(url=target, status_code=303)
    response.set_cookie(
        **admin_cookie_attrs(
            datetime.fromisoformat(issued.data.absolute_expires_at),
            value=issued.token,
        )
    )
    log.info(
        "平台登录成功",
        extra=log_extra(
            event_name="admin.oidc.login_succeeded", safe_code=record.purpose
        ),
    )
    return response


# ---------------------------------------------------------------------------
# MG-03：当前后台会话
# ---------------------------------------------------------------------------


@router.get("/sessions/current", response_model=AdminSessionView)
async def get_admin_session(
    principal: AdminPrincipal = Depends(current_operator),
) -> AdminSessionView:
    """``MG-03`` GET：只返回操作者岗位摘要（无 IdP token/claim）。"""
    principal.require(CAP_SESSION)
    return _session_view(principal)


@router.delete("/sessions/current", response_model=AdminSessionView)
async def end_admin_session(
    request: Request,
    principal: AdminPrincipal = Depends(current_operator),
    _csrf: None = Depends(require_admin_csrf),
) -> AdminSessionView:
    """``MG-03`` DELETE：注销后台会话（**幂等**，需 CSRF）。

    幂等：会话已不存在时仍返回 200 + 当前摘要，不报错——
    否则前端重试会看到「注销失败」，实际已经注销了。
    """
    principal.require(CAP_SESSION)
    token = request.cookies.get(ADMIN_COOKIE)
    if token:
        from sparkrise.modules.account.api.admin_deps import _sessions

        try:
            await _sessions(request).revoke(token)
        except Exception:  # noqa: BLE001
            # 会话存储不可用时也不能让「注销」变成 500：Cookie 会在前端清掉，
            # 服务端 TTL 到期后自然失效。
            pass
    return _session_view(principal)


# ---------------------------------------------------------------------------
# MG-04：operators
# ---------------------------------------------------------------------------


@router.get("/operators", response_model=Page[OperatorSummary])
async def list_operators(
    request: Request,
    principal: AdminPrincipal = Depends(current_operator),
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=512),
) -> Page[OperatorSummary]:
    """``MG-04``：受权平台岗位/游标。

    ``operator.read`` 只有 A/R（`27` §14.1）——O/F 只能从自己的会话里
    看自己，不能读人员目录。
    """
    principal.require(CAP_OPERATOR)
    filters = filter_fingerprint("operators", principal.operator_id)
    after = decode_cursor(cursor, filters=filters)

    async with db_session_factory(request) as db:
        rows = await q.page_operators(db, limit=limit, after=after)

    page, next_cursor = _page_of(
        rows, limit=limit, filters=filters,
        key=lambda r: (r["created_at"], r["operator_id"]),
    )
    return Page[OperatorSummary](
        items=[
            OperatorSummary(
                operator_id=r["operator_id"],
                display_name=r["display_name"],
                role_codes=r["role_codes"],
                status=r["status"],
                permission_version=str(r["permission_version"]),
                last_login_at=_iso(r.get("last_login_at")),
                created_at=_iso(r["created_at"]) or "",
                revision=str(r["revision"]),
            )
            for r in page
        ],
        next_cursor=next_cursor,
    )


# ---------------------------------------------------------------------------
# MG-05：tenants
# ---------------------------------------------------------------------------


@router.get("/tenants", response_model=Page[TenantSummary])
async def list_tenants(
    request: Request,
    principal: AdminPrincipal = Depends(current_operator),
    status: str | None = Query(default=None, max_length=16),
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=512),
) -> Page[TenantSummary]:
    """``MG-05``：平台范围租户摘要（运营必需标识/状态，无客户正文）。"""
    principal.require(CAP_TENANT)
    filters = filter_fingerprint("tenants", principal.operator_id, status)
    after = decode_cursor(cursor, filters=filters)

    async with db_session_factory(request) as db:
        rows = await q.page_tenants(db, status=status, limit=limit, after=after)

    page, next_cursor = _page_of(
        rows, limit=limit, filters=filters,
        key=lambda r: (r["created_at"], r["tenant_id"]),
    )
    return Page[TenantSummary](
        items=[
            TenantSummary(
                tenant_id=r["tenant_id"],
                name=r["name"],
                status=r["status"],
                revision=int(r["revision"]),
                settings_version=str(r["settings_version"]),
                created_at=_iso(r["created_at"]) or "",
                updated_at=_iso(r["updated_at"]) or "",
            )
            for r in page
        ],
        next_cursor=next_cursor,
    )


# ---------------------------------------------------------------------------
# MG-06：policy versions
# ---------------------------------------------------------------------------

#: 平台受控业务策略键（`28` §5 CFG-001~003）
POLICY_KEYS: tuple[str, ...] = ("feature_access", "pricing", "model_budget")


@router.get("/policy-versions", response_model=Page[PolicyAdminSummary])
async def list_policy_versions(
    request: Request,
    principal: AdminPrincipal = Depends(current_operator),
    policy_key: str | None = Query(default=None, max_length=64),
    scope_key: str | None = Query(default=None, max_length=191),
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=512),
) -> Page[PolicyAdminSummary]:
    """``MG-06``：pricing/feature_access 及受控模型预算状态。

    **只读**：`03` §9.1 原文「草稿/激活走操作目录和审批」——
    这里不提供任何写方法（写只有 MG-09/11）。
    """
    principal.require(CAP_POLICY)
    keys = POLICY_KEYS
    if policy_key:
        if policy_key not in POLICY_KEYS:
            raise ValidationError(
                message=f"未注册的策略键 {policy_key}",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
        keys = (policy_key,)

    filters = filter_fingerprint(
        "policy-versions", principal.operator_id, keys, scope_key
    )
    after = decode_cursor(cursor, filters=filters)

    async with db_session_factory(request) as db:
        rows = await q.page_policy_versions(
            db, policy_keys=keys, limit=limit, after=after, scope_key=scope_key
        )

    page, next_cursor = _page_of(
        rows, limit=limit, filters=filters,
        key=lambda r: (r["created_at"], r["policy_id"]),
    )
    return Page[PolicyAdminSummary](
        items=[
            PolicyAdminSummary(
                policy_id=r["policy_id"],
                policy_key=r["policy_key"],
                scope_key=r["scope_key"],
                catalog_scope=r["catalog_scope"],
                version_no=int(r["version_no"]),
                schema_version=r["schema_version"],
                status=r["status"],
                activated_at=_iso(r.get("activated_at")),
                created_at=_iso(r["created_at"]) or "",
                revision=str(r["revision"]),
            )
            for r in page
        ],
        next_cursor=next_cursor,
    )


# ---------------------------------------------------------------------------
# MG-07：audit events
# ---------------------------------------------------------------------------

#: 单次查询最大时间跨度（`31` §18.3：单次 ≤31 天）
MAX_AUDIT_WINDOW = timedelta(days=31)


@router.get("/audit-events", response_model=Page[AuditSummary])
async def list_audit_events(
    request: Request,
    principal: AdminPrincipal = Depends(current_operator),
    from_: datetime | None = Query(
        default=None, alias="from", description="UTC 闭区间起点"
    ),
    to: datetime | None = Query(default=None, description="UTC 开区间终点"),
    target_tenant_id: str | None = Query(default=None, max_length=150),
    action: str | None = Query(default=None, max_length=128),
    decision: str | None = Query(default=None, pattern="^(allow|deny|error)$"),
    trace_id: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=512),
) -> Page[AuditSummary]:
    """``MG-07``：最小脱敏审计。

    `31` §18.3：默认最近 24h、单次 ≤31 天；``target_tenant_id``
    **只是过滤条件，不是授权**——真正的行过滤是下面的动作白名单。
    """
    principal.require(CAP_AUDIT)
    now = datetime.now(UTC)
    end = to or now
    start = from_ or (end - timedelta(hours=24))
    if end <= start:
        raise ValidationError(
            message="时间区间必须 from < to", reason=ReasonCode.VALIDATION_FAILED
        )
    if end - start > MAX_AUDIT_WINDOW:
        raise ValidationError(
            message="单次审计查询不得超过 31 天",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )

    team_actions, self_actions = audit_action_scope(principal.role_codes)
    filters = filter_fingerprint(
        "audit", principal.operator_id, start, end, target_tenant_id, action,
        decision, trace_id,
    )
    after = decode_cursor(cursor, filters=filters)

    async with db_session_factory(request) as db:
        rows = await q.page_audit_events(
            db,
            team_actions=team_actions,
            self_actions=self_actions,
            operator_id=principal.operator_id,
            limit=limit,
            after=after,
            from_ts=start,
            to_ts=end,
            target_tenant_id=target_tenant_id,
            action=action,
            decision=decision,
            trace_id=trace_id,
        )

    page, next_cursor = _page_of(
        rows, limit=limit, filters=filters,
        key=lambda r: (r["time"], r["audit_event_id"]),
    )
    return Page[AuditSummary](
        items=[_audit_summary(r) for r in page],
        next_cursor=next_cursor,
    )


def _audit_summary(row: dict) -> AuditSummary:
    """仓储行 → ``AuditSummary``。

    **``time`` 必须转成 ISO 字符串**：仓储给的是 ``datetime``，
    契约（`31` §18.3）要求 DTO 输出字符串。不转换的话，
    ``account_security_audit`` 只要有一行就 ``ValidationError`` → 500。
    """
    return AuditSummary(
        audit_event_id=row["audit_event_id"],
        time=row["time"].isoformat() if hasattr(row["time"], "isoformat") else str(row["time"]),
        owner=row["owner"],
        action=row["action"],
        decision=row["decision"],
        safe_code=row["safe_code"],
        trace_id=row["trace_id"],
        target_tenant_id=row["target_tenant_id"],
        operation_id=row["operation_id"],
    )


# ---------------------------------------------------------------------------
# MG-08：points ledger（**只读，绝不允许 PATCH 余额**）
# ---------------------------------------------------------------------------


@router.get("/points-ledger", response_model=Page[BillingSummary])
async def list_points_ledger(
    request: Request,
    tenant_id: str = Query(min_length=1, max_length=150),
    points_account_id: str = Query(min_length=1, max_length=150),
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=512),
    principal: AdminPrincipal = Depends(current_operator),
) -> Page[BillingSummary]:
    """``MG-08``：finance/auditor 受权账单摘要。

    **只有 GET**：`03` §9.1 原文「不允许直接 PATCH 余额」。
    任何资金/点数变动都必须走 ``points.grant``/``points.adjustment``
    → 双人审批 → 执行（MG-09/11/12）。
    """
    principal.require(CAP_LEDGER)
    filters = filter_fingerprint(
        "points-ledger", principal.operator_id, tenant_id, points_account_id
    )
    after = decode_cursor(cursor, filters=filters)

    async with db_session_factory(request) as db:
        account = await q.fetch_points_account(
            db, tenant_id=tenant_id, points_account_id=points_account_id
        )
        if account is None:
            raise NotFoundError(message="点数账户不存在")
        rows = await q.page_billing_records(
            db,
            tenant_id=tenant_id,
            points_account_id=points_account_id,
            limit=limit,
            after=after,
        )

    page, next_cursor = _page_of(
        rows, limit=limit, filters=filters,
        key=lambda r: (r["created_at"], r["bill_id"]),
    )
    return Page[BillingSummary](
        items=[
            BillingSummary(
                bill_id=r["bill_id"],
                points_account_id=r["points_account_id"],
                operation=r["operation"],
                change_points=int(r["change_points"]),
                balance_after=int(r["balance_after"]),
                owner_service=r["owner_service"],
                refund_kind=r.get("refund_kind"),
                created_at=_iso(r["created_at"]) or "",
            )
            for r in page
        ],
        next_cursor=next_cursor,
    )


# ---------------------------------------------------------------------------
# MG-19：recharge orders
# ---------------------------------------------------------------------------


@router.get("/recharge-orders", response_model=Page[RechargeOrderView])
async def list_recharge_orders(
    request: Request,
    principal: AdminPrincipal = Depends(current_operator),
    tenant_id: str | None = Query(default=None, max_length=150),
    status: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=512),
) -> Page[RechargeOrderView]:
    """``MG-19``：``/admin-api/v1/recharge-orders``，F/R ``ledger.read`` 最小订单页。

    路径已含 ``/admin-api/v1``（见 ``router`` 的 prefix），**不重复拼**。
    不返回客户身份/银行原始凭证/他人付款信息（`31` §20.1）。
    """
    principal.require(CAP_LEDGER)
    filters = filter_fingerprint(
        "recharge-orders", principal.operator_id, tenant_id, status
    )
    after = decode_cursor(cursor, filters=filters)

    async with db_session_factory(request) as db:
        rows = await q.page_recharge_orders(
            db, limit=limit, after=after, tenant_id=tenant_id, status=status
        )

    page, next_cursor = _page_of(
        rows, limit=limit, filters=filters,
        key=lambda r: (r["created_at"], r["order_id"]),
    )
    return Page[RechargeOrderView](
        items=[
            RechargeOrderView(
                order_id=r["order_id"],
                tenant_id=r["tenant_id"],
                points_account_id=r["points_account_id"],
                offer_id=r["offer_id"],
                pricing_policy_ref=r["pricing_policy_id"],
                points=int(r["points"]),
                cash_amount=_money(r["cash_amount"]),
                currency=r["currency"],
                status=r["status"],
                # 退款状态三态（见 ``_refund_status``）：不把「已申请退款」当「已退款」，
                # 也不把「申请中」塌成「未申请」。
                refund_status=_refund_status(dict(r)),
                expires_at=_iso(r["expires_at"]) or "",
                paid_at=_iso(r.get("paid_at")),
                revision=str(r["revision"]),
                created_at=_iso(r["created_at"]) or "",
            )
            for r in page
        ],
        next_cursor=next_cursor,
    )


# ---------------------------------------------------------------------------
# MG-20：cash ledger
# ---------------------------------------------------------------------------


@router.get("/cash-ledger", response_model=Page[CashEntryView])
async def list_cash_ledger(
    request: Request,
    principal: AdminPrincipal = Depends(current_operator),
    tenant_id: str | None = Query(default=None, max_length=150),
    order_id: str | None = Query(default=None, max_length=150),
    kind: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=512),
) -> Page[CashEntryView]:
    """``MG-20``：``/admin-api/v1/cash-ledger``，F/R 最小**不可变**资金账。

    ``evidence_status`` 只表达「凭证已登记」，不给 ``evidence_ref``/hash
    （那是批准预检时才读的受权字段，`31` §20.1）。
    """
    principal.require(CAP_LEDGER)
    filters = filter_fingerprint(
        "cash-ledger", principal.operator_id, tenant_id, order_id, kind
    )
    after = decode_cursor(cursor, filters=filters)

    async with db_session_factory(request) as db:
        rows = await q.page_cash_entries(
            db, limit=limit, after=after, tenant_id=tenant_id,
            order_id=order_id, kind=kind,
        )

    page, next_cursor = _page_of(
        rows, limit=limit, filters=filters,
        key=lambda r: (r["created_at"], r["entry_id"]),
    )
    return Page[CashEntryView](
        items=[
            CashEntryView(
                entry_id=r["entry_id"],
                order_id=r["order_id"],
                kind=r["kind"],
                amount=_money(r["amount"]),
                currency=r["currency"],
                occurred_at=_iso(r["occurred_at"]) or "",
                confirmed_at=_iso(r["confirmed_at"]) or "",
                origin_entry_id=r.get("origin_entry_id"),
                billing_record_id=r.get("billing_record_id"),
                evidence_status="registered",
            )
            for r in page
        ],
        next_cursor=next_cursor,
    )


# ---------------------------------------------------------------------------
# MG-21：点数账户摘要（**只读**，点数/支付申请的 CAS 版本来源）
# ---------------------------------------------------------------------------


@router.get(
    "/points-accounts/{points_account_id}", response_model=PointsSummary
)
async def get_points_account(
    points_account_id: str,
    request: Request,
    tenant_id: str = Query(min_length=1, max_length=150),
    principal: AdminPrincipal = Depends(current_operator),
) -> PointsSummary:
    """``MG-21``：单账户只读摘要，供 ``points.*``/``payment.*`` 回填版本号。

    为什么不从 ``MG-08`` 取：那里一行是**流水**，新账户 0 流水时返回
    空数组，``revision`` 反而彻底拿不到——而「新客户第一次赠点」正是
    这个场景。这里直接读账户行，没有这个问题。
    """
    principal.require(CAP_LEDGER)

    async with db_session_factory(request) as db:
        account = await q.fetch_points_account(
            db, tenant_id=tenant_id, points_account_id=points_account_id
        )
    if account is None:
        raise NotFoundError(message="点数账户不存在")

    total = int(account["total_points"])
    reserved = int(account["reserved_points"])
    return PointsSummary(
        points_account_id=str(account["points_account_id"]),
        total_points=total,
        reserved_points=reserved,
        available_points=total - reserved,
        revision=str(account["revision"]),
    )


# ---------------------------------------------------------------------------
# MG-13：runtime summary
# ---------------------------------------------------------------------------


@router.get("/runtime-summary", response_model=Page[RuntimeSummary])
async def get_runtime_summary(
    request: Request,
    principal: AdminPrincipal = Depends(current_operator),
) -> Page[RuntimeSummary]:
    """``MG-13``：读取已注册 owner 的安全摘要。

    `27` §14.1：``runtime.read`` 是 A/O/R（**F 不默认读运维目录**），
    且「不改 guard/触发重启」——这里只有计数字段，没有任何变更入口。
    """
    principal.require(CAP_RUNTIME)
    async with db_session_factory(request) as db:
        counts = await q.runtime_counts(db)
        guard = await q.runtime_guard_state(db)

    return Page[RuntimeSummary](
        items=[
            RuntimeSummary(
                scope="platform",
                alerts_by_severity=counts["alerts_by_severity"],
                dead_letters_pending=counts["dead_letters_pending"],
                operations_by_status=counts["operations_by_status"],
                operations_expired_unreconciled=counts[
                    "operations_expired_unreconciled"
                ],
                runtime_guard=guard,
                observed_at=datetime.now(UTC).isoformat(),
            )
        ],
        next_cursor=None,
    )


def _money(value) -> str:
    """金额 → 规范十进制字符串（CNY 分精度）。**不用 float。**"""
    from decimal import Decimal

    d = Decimal(str(value)).quantize(Decimal("0.01"))
    return format(d, "f")


__all__ = [
    "AdminSessionView",
    "AuditSummary",
    "BillingSummary",
    "CashEntryView",
    "OIDCRedirect",
    "OperatorSummary",
    "Page",
    "PointsSummary",
    "PolicyAdminSummary",
    "RechargeOrderView",
    "RuntimeSummary",
    "TenantSummary",
    "router",
]
