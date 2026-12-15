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

## 已知未做（如实记录，不要以为做了）

- **IP 维度限流**：已接入 ``RegistrationRateLimiter``（cache 空间
  ``KeyKind.RATE_LIMIT``，15 分钟窗口内同一客户端 IP 最多成功注册 5 个；
  只统计成功建户，命中时 429 ``E0008`` 且**一行不写**，并写一条
  ``account.registration.rate_limited`` 审计）。Redis 不可用 fail-closed。
  不做账号维度：注册时还没有账号，账号名本身就是输入。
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
    RateLimitedError,
    ReasonCode,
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
    - 登录名已被注册 → 409 ``UNIQUE_CONFLICT``
    - 租户名已被使用 → 409 ``UNIQUE_CONFLICT``（安全边界，见模块注释）
    - 口令不合格 → 422（``hash_password`` 抛，此时一行都还没写）
    - 依赖未就绪（无 engine）→ 503
    """
    from sparkrise.common.db import session_scope

    state = getattr(request.app.state, "sr", None)
    if state is None or state.engine is None:
        raise DependencyUnavailableError(
            message="认证服务未就绪",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )

    client_ip = _client_ip(request)
    limiter = _registration_limiter(request)
    if limiter is not None:
        limit = await limiter.check(client_ip)
        if not limit.allowed:
            # 被限流也留痕：与登录的 ``account.login.rate_limited`` 同口径。
            # 这条记录**独立 commit**（被拒不回滚）：否则只抛 429 的话审计形同没写。
            async with session_scope(state.engine) as audit_db:
                await AuditRepository().record_safely(
                    audit_db,
                    action=AuditAction.REGISTRATION_RATE_LIMITED,
                    decision=Decision.DENY,
                    reason_code=AuditReason.RATE_LIMITED,
                    trace_id=_trace_of(request),
                    actor_type=ActorType.ANONYMOUS,
                    actor_id="anonymous",
                    metadata={
                        "realm": "customer",
                        "client_ip": client_ip,
                        "attempt_count": 0,
                        "window_seconds": limit.retry_after,
                        "endpoint": "/api/v1/account/registrations",
                        "method": "POST",
                        "http_status": 429,
                    },
                )
                await audit_db.commit()
            raise RateLimitedError(
                message=f"注册过于频繁，请 {limit.retry_after} 秒后重试",
                reason=ReasonCode.RATE_LIMIT_EXCEEDED,
                retry_after_seconds=limit.retry_after,
            )

    workspace_name = (body.workspace_name or "").strip() or DEFAULT_WORKSPACE_NAME
    accounts = AccountRepository()
    invitations = InvitationRepository()
    provisioner = TenantProvisioner(library_port=_library_port(request))

    async with session_scope(state.engine) as db:
        # 1. 登录名唯一（先查一次：让绝大多数冲突拿到明确提示，而不是靠异常兜）
        if await accounts.get_account_by_name(db, body.account_name) is not None:
            raise ConflictError(
                message="账号名已被注册，请换一个",
                reason=ReasonCode.UNIQUE_CONFLICT,
            )

        # 2. 租户名唯一 = 安全边界：tenant_id 由归一名称确定性派生，
        #    不拦的话同名的第二个注册者会以 admin 落进别人的租户。
        if (
            await TenantRepository().get(db, tenant_id=tenant_id_for(body.tenant_name))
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

        await _audit_registered(
            db,
            request,
            tenant_id=provisioned.tenant_id,
            account_id=account_id,
            account_name=body.account_name,
            command_id=_command_id(request, body.command_id),
        )
        await db.commit()

    # 建户成功才计一次（失败/冲突/参数错不计数，避免正常笔误被锁在注册外）
    if limiter is not None:
        await limiter.record(client_ip)

    # asset 侧：独立 UoW（`25` §20.2 I6），account 事务已提交。
    # 建库失败不回滚账号，只写 notes——让前端看见真实状态而不是以为有库。
    provisioned = await provisioner.provision_library(
        provisioned, library_name=workspace_name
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
    没有 cache/settings 时返回 ``None``（不拦），只在装配缺失的测试环境出现。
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


async def _audit_registered(
    db: Any,
    request: Request,
    *,
    tenant_id: str,
    account_id: str,
    account_name: str,
    command_id: str | None,
) -> None:
    """写一条注册审计（**失败不阻断**：审计写不进不该让用户注册不了）。

    ``actor_type=customer`` + ``actor_id=新账号``：这条动作的主体就是这个刚
    建出来的账号自己（与 ``AC-17`` 领取邀请同口径），而不是匿名请求者——
    事后要能回答「这个租户是被谁注册出来的」。

    账号名只落 hash（审计表比业务表更容易被整体拿走）。
    """
    await AuditRepository().record_safely(
        db,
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
        },
        command_id=command_id,
    )
