"""用户自助注册（``POST /api/v1/account/registrations``）。

## 为什么要有这条接口

原先**只有**「租户管理员发邀请 → 新用户去 ``/invite`` 领取」一条开户路径
（`AC-16` / `AC-17`，见 ``routes/invitations.py``）。用户要求「邀请与自助注册
并存」：管理员仍可邀请成员加入**已有**团队，同时任何人不经邀请也能自己开一个
个人租户进来。两条路径互不影响，本文件只新增注册，不改邀请的任何语义。

``deliverables/`` 里的早期方案写的是「首期不做公开自助注册」——那是当时的范围；
本轮按用户要求新增，边界写在下面。

## 自助注册开出来的到底是什么（边界，别自己加戏）

| 建什么 | 结果 |
| --- | --- |
| 租户 / 默认工作空间 | 建。租户名由用户填，``tenant_id`` 由归一名称确定性派生 |
| 角色能力矩阵 | 建。**32 行**（4 角色 × 8 能力）；表空会让该租户所有业务接口 403 |
| 点数账户 | 建。**0 点，不赠送**——付费能力由平台受控流程开通（`03` §2 AC-06 同源原则） |
| 成员关系 | 建。**一条**：注册者自己，角色 ``admin``（``DEFAULT_ADMIN_ROLE``） |
| 首管理员邀请 | **不发**。账号由用户自己建，再直挂成员关系——``admin_login_name=None``；否则会多出一条永远没人领的 pending 邀请 |
| 默认素材库 | 建（asset 侧**独立事务**）。失败**不回滚**账号，如实 ``library_id=null`` + 写进 ``notes``（`25` §20.2 I6） |
| 会话 / Cookie | **不发**。统一 ``requires_login=true``，前端跳登录页用刚填的账号口令登录 |

## 为什么不自动下发会话

注册与登录的事务边界不同：登录要过 nonce 一次性挑战 + 限流 + 会话签发
（``auth.py``），注册成功即下发会话等于**绕过登录那一整套防护**把新账号直接
送上登录态。让用户用刚设的口令登录一次，代价是一次点击，换来注册接口不需要
碰 Cookie/CSRF/会话任何一件。

## 两条唯一性约束，第二条是安全边界

1. **登录名唯一**：``account_account.account_name`` 唯一键 + 先查一次。
   并发撞车（先查后插的窗口）由唯一键兜底，``IntegrityError`` 转 409。
2. **租户名唯一**：**这条不是可选的**。``tenant_id_for(tenant_name)`` 是
   **归一名称的确定性派生**（同一名称必然同一 ``tenant_id``）。
   若不拦，B 用与 A 相同的企业名注册，就会落进 **A 的租户** 并以 ``admin``
   角色成为成员——等于任何人填对名字就能接管别人的租户。所以自助注册
   撞到已有租户名直接 409，并提示「加入已有团队请让管理员发邀请」。
   并发撞车同样由租户主键/唯一键兜底转 409，**不会产生第二个租户**。

## 限流与失败语义（R2 fail-closed）

- **原子占位**：``RegistrationRateLimiter.reserve`` 在事务开始前用单个 Redis
  Lua 脚本完成「判断 + 计数 +1」，并发突发不会出现「全部先 check 通过再各自
  提交」而超发；开户事务失败（冲突/参数非法/内部异常）在 ``except`` 里
  ``release`` 归还一次配额再重抛。提交成功后计数已经生效，不再依赖后置 ``record``。
- **依赖缺失 fail-closed**：无 cache/settings（``_registration_limiter`` 返回
  ``None``）或限流器自身异常时**不跳过限流**，写一条
  ``account.registration.limiter_unavailable`` 审计（独立 UoW/commit）后抛
  ``DependencyUnavailableError``（503 ``E0007``），**一行业务表不写**。
- **审计脱敏**：限流拒绝写 ``account.registration.rate_limited``（保留）；
  注册失败写 ``account.registration.failed``；开户成功写 ``account.registered``
  （metadata 带 ``library_status``）；开户提交后建库失败另写
  ``account.registration.library_failed``。metadata 只放安全字段（账号名 hash、
  错误码/异常类型名、HTTP 状态、库状态），**不含口令原文、账号名原文、邮箱、堆栈**。
- **建库失败不回滚、不重开**：资产侧失败只影响 ``library_id`` 与 ``notes``；
  客户端用同账号重试仍 409，不会新建第二租户或重复开户。

## 已知未做（如实记录，不要以为做了）

- **不做账号维度限流**：注册时还没有账号，账号名本身就是输入。
- **不建幂等表**。``command_id``（``Idempotency-Key`` 头优先）只用来把审计
  关联到同一次提交的重试；注册的天然唯一键是登录名与租户名，重复提交必然 409，
  不需要第二张幂等表。
"""

from __future__ import annotations

import secrets
import unicodedata
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import IntegrityError

from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    ErrorCode,
    RateLimitedError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.account.application.password_service import hash_password
from sparkrise.modules.account.application.registration_limiter import (
    RegistrationRateLimiter,
)
from sparkrise.modules.account.application.ports.library_provisioning import (
    LibraryProvisioningPort,
)
from sparkrise.modules.account.application.tenant_provisioning import (
    DEFAULT_ADMIN_ROLE,
    TenantProvisioner,
    TenantProvisionRequest,
    tenant_id_for,
)
from sparkrise.modules.account.infrastructure.persistence.audit_repository import (
    ActorType,
    AuditAction,
    AuditReason,
    AuditRepository,
    Decision,
    hash_identifier,
)
from sparkrise.modules.account.infrastructure.persistence.invitation_repository import (
    InvitationRepository,
)
from sparkrise.modules.account.infrastructure.persistence.repositories import (
    AccountRepository,
)
from sparkrise.modules.account.infrastructure.persistence.tenant_repository import (
    TenantRepository,
)

log = get_logger("account.registration")

router = APIRouter(prefix="/api/v1/account", tags=["account"])

#: 请求未给 ``workspace_name`` 时用这个常量，**不拼**「{租户名} 的工作空间」：
#: ``tenant_name`` 上限 255，再拼后缀会撞 ``workspace_name`` 的 255 上限，
#: 于是「租户名很长」这种完全合法的输入会以 422 失败。
DEFAULT_WORKSPACE_NAME = "默认工作空间"

_ENDPOINT = "/api/v1/account/registrations"


# ---------------------------------------------------------------------------
# DTO
# ---------------------------------------------------------------------------


class RegistrationRequest(BaseModel):
    """自助注册请求体。

    ``password`` 的强度由 ``hash_password`` 校验（长度 + 重复字符，见
    ``password_service``）；这里只挡掉明显不合法的长度，省一次 argon2 计算。

    **不接受** ``tenant_id`` / ``role_code`` / ``account_id``：这些都是
    服务端决定的东西，客户端说什么都不算。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    account_name: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=12, max_length=128)
    tenant_name: str = Field(min_length=1, max_length=255)
    workspace_name: str | None = Field(default=None, max_length=255)
    display_name: str | None = Field(default=None, max_length=255)
    #: 可选幂等键；``Idempotency-Key`` 请求头优先（头不进业务表）。
    command_id: str | None = Field(default=None, max_length=150)

    @field_validator("account_name")
    @classmethod
    def _normalize_name(cls, v: str) -> str:
        """与 ``LoginRequest`` 同口径的归一：NFKC + 去首尾空白 + casefold。

        必须与登录一致，否则「注册时能用、登录时查不到」——登录按归一后的
        名字查 ``account_account``。

        额外的两条限制（比登录**更严**，只作用于新注册，不会让任何既有账号
        登不进去）：归一后仍须 ≥3 字符、且不含空白。登录名会进 URL、日志与
        命令行，含空白的名字在那些地方只会被截断或拼接错。
        """
        name = unicodedata.normalize("NFKC", v).strip().casefold()
        if len(name) < 3:
            raise ValueError("账号名去掉首尾空白后至少 3 个字符")
        if any(ch.isspace() for ch in name):
            raise ValueError("账号名不能包含空白字符")
        return name

    @field_validator("tenant_name")
    @classmethod
    def _normalize_tenant_name(cls, v: str) -> str:
        """租户名去首尾空白（不做 casefold：它是显示名，不是比对键）。"""
        name = unicodedata.normalize("NFKC", v).strip()
        if not name:
            raise ValueError("tenant_name 不能为空")
        return name


class RegistrationResult(BaseModel):
    """注册结果。**不含口令、不发会话**。

    ``requires_login`` 恒为 ``true``：前端据此跳登录页用刚填的账号口令登录
    （见模块注释「为什么不自动下发会话」）。

    ``library_id`` 可能为 ``null``：建库失败不回滚账号，原因在 ``notes`` 里。
    """

    model_config = ConfigDict(extra="forbid")

    account_name: str
    tenant_id: str
    workspace_id: str
    library_id: str | None = None
    requires_login: bool = True
    notes: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------


@router.post("/registrations", response_model=RegistrationResult, status_code=201)
async def register_account(
    body: RegistrationRequest, request: Request
) -> RegistrationResult:
    """自助注册：建「个人租户 + 默认工作空间 + 32 能力 + 0 点 + 自己这条 admin 成员」。

    失败语义：
    - 同一 IP 注册过于频繁 → 429 ``E0008``（限流，不写任何行）
    - 限流依赖缺失/故障 → 503 ``E0007``（fail-closed，不写任何行，写审计）
    - 登录名已被注册 → 409 ``UNIQUE_CONFLICT``
    - 租户名已被使用 → 409 ``UNIQUE_CONFLICT``（安全边界，见模块注释）
    - 口令不合格 → 参数错误（``hash_password`` 抛，此时一行都还没写）
    - 依赖未就绪（无 engine）→ 503
    """
    from sparkrise.common.db import session_scope

    state = getattr(request.app.state, "sr", None)
    if state is None or state.engine is None:
        raise DependencyUnavailableError(
            message="认证服务未就绪",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )
    engine = state.engine

    client_ip = _client_ip(request)
    limiter = _registration_limiter(request)
    if limiter is None:
        # fail-closed：装配缺失（无 cache/settings）不得跳过限流直接开户。
        await _audit_limiter_unavailable(engine, request, client_ip)
        raise DependencyUnavailableError(
            message="注册限流服务未就绪，请稍后重试",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )

    # 检查与占位是一个原子操作（事务前完成），并发突发不会超发。
    try:
        limit = await limiter.reserve(client_ip)
    except Exception:  # noqa: BLE001 — 限流器自身异常同样按不可用处理（fail-closed）
        await _audit_limiter_unavailable(engine, request, client_ip)
        raise DependencyUnavailableError(
            message="注册限流服务未就绪，请稍后重试",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        ) from None

    if not limit.allowed:
        await _audit_rate_limited(engine, request, client_ip, limit.retry_after)
        raise RateLimitedError(
            message=f"注册过于频繁，请 {limit.retry_after} 秒后重试",
            reason=ReasonCode.RATE_LIMIT_EXCEEDED,
            retry_after_seconds=limit.retry_after,
        )

    workspace_name = (body.workspace_name or "").strip() or DEFAULT_WORKSPACE_NAME
    accounts = AccountRepository()
    invitations = InvitationRepository()
    provisioner = TenantProvisioner(library_port=_library_port(request))
    command_id = _command_id(request, body.command_id)

    try:
        async with session_scope(engine) as db:
            # 1. 登录名唯一（先查一次：让绝大多数冲突拿到明确提示，而不是靠异常兜）
            if await accounts.get_account_by_name(db, body.account_name) is not None:
                raise ConflictError(
                    message="账号名已被注册，请换一个",
                    reason=ReasonCode.UNIQUE_CONFLICT,
                )

            # 2. 租户名唯一 = 安全边界：tenant_id 由归一名称确定性派生，
            #    不拦的话同名的第二个注册者会以 admin 落进别人的租户。
            if (
                await TenantRepository().get(
                    db, tenant_id=tenant_id_for(body.tenant_name)
                )
                is not None
            ):
                raise ConflictError(
                    message="该团队/企业名称已被使用，请换一个名称；"
                    "要加入已有团队，请让管理员发邀请链接",
                    reason=ReasonCode.UNIQUE_CONFLICT,
                )

            # 3. 口令强度（不合格直接抛，此时还没写任何行）
            password_hash = hash_password(body.password)

            try:
                provisioned = await provisioner.provision_account(
                    db,
                    TenantProvisionRequest(
                        tenant_name=body.tenant_name,
                        workspace_name=workspace_name,
                        # 不发首管理员邀请：账号由用户自己建，再直挂成员关系
                        admin_login_name=None,
                        admin_role_code=DEFAULT_ADMIN_ROLE,
                        library_name=None,
                    ),
                )
                account_id = await accounts.create_account(
                    db,
                    account_name=body.account_name,
                    password_hash=password_hash,
                    display_name=body.display_name,
                )
            except IntegrityError as exc:
                # 并发兜底：两个请求同时注册同一登录名/租户名时，先查后插之间有空窗，
                # 唯一键在这里拦住第二个（抛错即整事务回滚，不留孤儿租户）。
                raise ConflictError(
                    message="账号名或团队名称已被占用，请更换后重试",
                    reason=ReasonCode.UNIQUE_CONFLICT,
                ) from exc

            await invitations.create_membership(
                db,
                tenant_id=provisioned.tenant_id,
                account_id=account_id,
                role_code=DEFAULT_ADMIN_ROLE,
            )
            await db.commit()
    except ConflictError as exc:
        # 冲突/失败不消耗配额：先归还占位再留痕，避免正常用户改个名字被锁在注册外
        await _release_quota(limiter, client_ip)
        await _audit_failed(
            engine,
            request,
            body=body,
            command_id=command_id,
            reason=AuditReason.UNIQUE_CONFLICT,
            error_code=exc.code.value,
            http_status=exc.http_status,
        )
        raise
    except ValidationError as exc:
        await _release_quota(limiter, client_ip)
        await _audit_failed(
            engine,
            request,
            body=body,
            command_id=command_id,
            reason=AuditReason.VALIDATION_FAILED,
            error_code=exc.code.value,
            http_status=exc.http_status,
        )
        raise
    except Exception:
        await _release_quota(limiter, client_ip)
        await _audit_failed(
            engine,
            request,
            body=body,
            command_id=command_id,
            reason=AuditReason.INTERNAL_ERROR,
            error_code=ErrorCode.INTERNAL.value,
            http_status=500,
        )
        raise

    # asset 侧：独立 UoW（`25` §20.2 I6），account 事务已提交。
    # 建库失败不回滚账号，只写 notes——让前端看见真实状态而不是以为有库。
    # 失败也不会重开账户（provision_library 只碰 asset 侧）。
    provisioned = await provisioner.provision_library(
        provisioned, library_name=workspace_name, engine=engine
    )
    library_status = provisioned.library_status

    await _audit_registered(
        engine,
        request,
        tenant_id=provisioned.tenant_id,
        account_id=account_id,
        account_name=body.account_name,
        command_id=command_id,
        library_status=library_status,
    )
    if library_status == "failed":
        await _audit_library_failed(
            engine,
            request,
            tenant_id=provisioned.tenant_id,
            account_id=account_id,
            account_name=body.account_name,
            error_type=provisioned.library_error_type,
        )

    log.info(
        "自助注册已开户",
        extra=log_extra(
            event_name="account.registered",
            operation_id=hash_identifier(body.account_name),
        ),
    )

    return RegistrationResult(
        account_name=body.account_name,
        tenant_id=provisioned.tenant_id,
        workspace_id=provisioned.workspace_id,
        library_id=(
            provisioned.library.library_id if provisioned.library is not None else None
        ),
        requires_login=True,
        notes=list(provisioned.notes),
    )


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _library_port(request: Request) -> LibraryProvisioningPort | None:
    """素材库端口（延迟 import，测试可替换：见 ``test_account_registration``）。

    装配点在这里而不是 ``app/ports.py``：``Ports`` 里还没有素材库开通端口
    （现有 ``operation_executors._library_port`` 也是按需构造适配器的）。
    """
    engine = request.app.state.sr.engine
    if engine is None:
        return None
    from sparkrise.modules.account.infrastructure.adapters.asset_library_provisioner import (
        AssetLibraryProvisioner,
    )

    return AssetLibraryProvisioner(engine)


def _client_ip(request: Request) -> str:
    """取客户端 IP（`21` §3：只信任最后一跳，不取最左项——那是客户端可伪造的）。"""
    real = request.headers.get("x-real-ip")
    if real:
        return real.strip()
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        parts = [p.strip() for p in fwd.split(",") if p.strip()]
        if parts:
            return parts[-1]
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client is not None else None
    return host or "0.0.0.0"


def _trace_of(request: Request) -> str:
    """请求 trace id（优先中间件写入的 ``request.state.trace_id``）。"""
    trace_id = getattr(getattr(request, "state", None), "trace_id", None)
    if isinstance(trace_id, str) and trace_id:
        return trace_id
    return secrets.token_hex(16)


def _registration_limiter(request: Request) -> RegistrationRateLimiter | None:
    """注册限流器（测试可替换：见 ``test_account_registration``）。

    优先直接用 ``state.limiter``（登录那套）的 cache/settings 另建一个
    ``RegistrationRateLimiter``——两者共享 cache 实例但 key 空间独立
    （``rl:register:ip``），不会与登录的 ``rl:login:ip`` 互相计数。
    没有 cache/settings 时返回 ``None``，由路由按 **fail-closed** 处理
    （写限流不可用审计后 503），**不得**据此跳过限流。
    """
    state = getattr(request.app.state, "sr", None)
    cache = getattr(state, "cache", None)
    settings = getattr(state, "settings", None)
    if cache is None or settings is None:
        return None
    return RegistrationRateLimiter(cache, settings)


def _command_id(request: Request, body_command_id: str | None) -> str | None:
    """幂等键：``Idempotency-Key`` 头优先，其次 body 的 ``command_id``。

    都没有就返回 ``None``——**不编造**。编出来的 id 会把两次不同提交伪装成
    一次重试，比留空更误导排查。
    """
    raw = request.headers.get("idempotency-key") or body_command_id
    if raw is None or not raw.strip():
        return None
    return raw.strip()[:150]


async def _release_quota(limiter: Any, client_ip: str) -> None:
    """归还一次占位；释放失败只记日志，不得掩盖原始业务异常。"""
    try:
        await limiter.release(client_ip)
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "注册配额释放失败（不放宽限流）",
            extra=log_extra(
                event_name="account.registration.release_failed",
                error_type=type(exc).__name__,
                error_site="account.registration",
            ),
        )


async def _record_audit(engine: Any, request: Request, **kwargs: Any) -> None:
    """独立 UoW 写一条注册审计并提交（失败只记日志，不阻断/不掩盖主流程）。"""
    from sparkrise.common.db import session_scope

    try:
        async with session_scope(engine) as audit_db:
            await AuditRepository().record_safely(audit_db, **kwargs)
            await audit_db.commit()
    except Exception as exc:  # noqa: BLE001
        log.error(
            "注册审计写入失败（主流程继续）",
            extra=log_extra(
                event_name="account.registration.audit_failed",
                error_type=type(exc).__name__,
                error_site="account.registration",
            ),
        )


async def _audit_limiter_unavailable(
    engine: Any, request: Request, client_ip: str
) -> None:
    """限流依赖缺失/故障留痕（独立 commit：503 抛出后仍可查）。"""
    await _record_audit(
        engine,
        request,
        action=AuditAction.REGISTRATION_LIMITER_UNAVAILABLE,
        decision=Decision.DENY,
        reason_code=AuditReason.DEPENDENCY_UNAVAILABLE,
        trace_id=_trace_of(request),
        actor_type=ActorType.ANONYMOUS,
        actor_id="anonymous",
        target_type="account",
        metadata={
            "realm": "customer",
            "client_ip": client_ip,
            "error_code": ErrorCode.DEPENDENCY_UNAVAILABLE.value,
            "endpoint": _ENDPOINT,
            "method": "POST",
            "http_status": 503,
        },
    )


async def _audit_rate_limited(
    engine: Any, request: Request, client_ip: str, retry_after: int
) -> None:
    """被限流也留痕：与登录的 ``account.login.rate_limited`` 同口径。

    这条记录**独立 commit**（被拒不回滚）：否则只抛 429 的话审计形同没写。
    """
    await _record_audit(
        engine,
        request,
        action=AuditAction.REGISTRATION_RATE_LIMITED,
        decision=Decision.DENY,
        reason_code=AuditReason.RATE_LIMITED,
        trace_id=_trace_of(request),
        actor_type=ActorType.ANONYMOUS,
        actor_id="anonymous",
        target_type="account",
        metadata={
            "realm": "customer",
            "client_ip": client_ip,
            "attempt_count": 0,
            "window_seconds": retry_after,
            "endpoint": _ENDPOINT,
            "method": "POST",
            "http_status": 429,
        },
    )


async def _audit_failed(
    engine: Any,
    request: Request,
    *,
    body: RegistrationRequest,
    command_id: str | None,
    reason: AuditReason,
    error_code: str,
    http_status: int,
) -> None:
    """注册失败审计：只落账号名 hash 与安全错误码，不含口令/原文/邮箱。"""
    await _record_audit(
        engine,
        request,
        action=AuditAction.REGISTRATION_FAILED,
        decision=Decision.DENY,
        reason_code=reason,
        trace_id=_trace_of(request),
        actor_type=ActorType.ANONYMOUS,
        actor_id="anonymous",
        target_type="account",
        metadata={
            "realm": "customer",
            "account_name_hash": hash_identifier(body.account_name),
            "error_code": error_code,
            "endpoint": _ENDPOINT,
            "method": "POST",
            "http_status": http_status,
        },
        command_id=command_id,
    )


async def _audit_registered(
    engine: Any,
    request: Request,
    *,
    tenant_id: str,
    account_id: str,
    account_name: str,
    command_id: str | None,
    library_status: str,
) -> None:
    """写一条注册成功审计（**失败不阻断**：审计写不进不该让用户注册不了）。

    ``actor_type=customer`` + ``actor_id=新账号``：这条动作的主体就是这个刚
    建出来的账号自己（与 ``AC-17`` 领取邀请同口径），而不是匿名请求者——
    事后要能回答「这个租户是被谁注册出来的」。

    账号名只落 hash（审计表比业务表更容易被整体拿走）。
    ``library_status`` 记录建库阶段结果（``created``/``not_configured``/``failed``），
    供 ``registration_health`` 聚合「开户成功但未建库数量与最早年龄」。
    """
    await _record_audit(
        engine,
        request,
        action=AuditAction.ACCOUNT_REGISTERED,
        decision=Decision.ALLOW,
        reason_code=AuditReason.OK,
        trace_id=_trace_of(request),
        tenant_id=tenant_id,
        actor_type=ActorType.CUSTOMER,
        actor_id=account_id,
        target_id=account_id,
        metadata={
            "realm": "customer",
            "account_name_hash": hash_identifier(account_name),
            "role_code": DEFAULT_ADMIN_ROLE,
            "library_status": library_status,
        },
        command_id=command_id,
    )


async def _audit_library_failed(
    engine: Any,
    request: Request,
    *,
    tenant_id: str,
    account_id: str,
    account_name: str,
    error_type: str | None,
) -> None:
    """开户提交后建库失败留痕（独立 UoW；只记异常类型名，不写堆栈/消息）。"""
    await _record_audit(
        engine,
        request,
        action=AuditAction.REGISTRATION_LIBRARY_FAILED,
        decision=Decision.DENY,
        reason_code=AuditReason.INTERNAL_ERROR,
        trace_id=_trace_of(request),
        tenant_id=tenant_id,
        actor_type=ActorType.CUSTOMER,
        actor_id=account_id,
        target_id=account_id,
        metadata={
            "realm": "customer",
            "account_name_hash": hash_identifier(account_name),
            "error_type": error_type or "UNKNOWN",
            "library_status": "failed",
            "endpoint": _ENDPOINT,
            "method": "POST",
        },
    )
