"""console realm 的认证依赖、分页游标与**纯判定函数**。

## 为什么 console 单独一套

`03` §9.1 原文：「两入口共用 account 服务，**不能共用客户 session 或把
tenant admin 当平台工作人员**」。所以：

| 项 | 客户 realm | console realm |
| --- | --- | --- |
| Cookie | ``__Host-sr_customer`` | **``__Host-sr_admin``** |
| 身份 | ``account_account`` + membership | **``account_platform_operator``** |
| 能力来源 | ``account_role_capability`` 展开 | **`27` §14.1 岗位表（本模块）** |

客户 Cookie 送到管理端必须 401 ``AUTH_REALM_MISMATCH``——**不是**降级成
「未登录」，否则前端会把它当普通掉线去重新登录客户账号。

## 判定函数为什么抽成纯函数

``MG-11 不能自审``、``MG-12 执行前再核验``、``MG-17 未知影响必须阻断``
这三条错了**不会抛异常**，只会静静地放行一次越权/自批/假通过。
抽成不依赖 DB 的纯函数，才能用单测逐条钉住（见
``tests/unit/test_account_admin_routes.py``）。

## 同一个状态码，不同 reason，前端要提示不同的人

403/409 在这里有五种来源，**不能一律按「权限不足」提示**——那会让用户
去求错人，或者以为系统坏了：

| 场景 | HTTP / error | ``data.reason`` | 前端该提示 |
| --- | --- | --- | --- |
| MG-11 审批人 MFA 超 5 分钟 | 403 / E0003 | ``APPROVER_REAUTH_REQUIRED`` | 请**审批人**重新验证 |
| MG-09/12 申请人/执行人超 5 分钟 | 403 / E0003 | ``AUTH_MFA_REQUIRED`` | 请**你**重新验证 |
| MG-11 提交的 hash ≠ 原意图 | 409 / E0005 | ``OPERATION_CHANGED`` | 参数已变，请重新查看后审批 |
| MG-11 自己审批自己 | 409 / E0005 | ``AUTH_SELF_APPROVAL_DENIED`` | 需另一位审批人 |
| 行被并发修改（CAS 失败） | 409 / E0005 | ``REVISION_CONFLICT`` | 刷新后重试 |

所以 ``check_mfa_fresh`` 的 ``reason`` 是**参数**而不是写死：
同一个函数被申请人/审批人/执行人三种角色调用，一刀切会把「谁该重验」指错。
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from fastapi import Depends, Request
from pydantic import BaseModel, ConfigDict

from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    ForbiddenError,
    ReasonCode,
    UnauthenticatedError,
    ValidationError,
)
from sparkrise.common.jsoncol import json_dict
from sparkrise.modules.account.api.admin_catalog import (
    MFA_WINDOW_SECONDS,
    ActionSpec,
    capabilities_for,
)
from sparkrise.modules.account.application.admin_session_service import (
    ADMIN_COOKIE,
    ADMIN_IDLE_TIMEOUT,
    AdminSessionData,
    AdminSessionService,
)
from sparkrise.modules.account.application.session_service import CUSTOMER_COOKIE

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

T = TypeVar("T")


# ---------------------------------------------------------------------------
# 主体
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AdminPrincipal:
    """已认证的平台工作人员（**只有安全摘要**）。

    不含 ``oidc_issuer``/``oidc_subject``——`27` §14.4：人员标识只在
    ``operator.bind`` 的批准详情里可读，列表与普通审计不返回。
    """

    operator_id: str
    display_name: str
    role_codes: tuple[str, ...]
    permission_version: int
    status: str
    auth_time: datetime
    idle_expires_at: datetime
    absolute_expires_at: datetime
    csrf_token_hash: str
    #: 本次认证的 acr / amr（只记摘要，不存 token）
    acr: str
    amr: tuple[str, ...]
    #: 本会话是否真的做过 MFA（来自 amr 声明）
    mfa_verified: bool
    #: CSRF 明文（解密自会话里的 ``csrf_sealed``）。``MG-03`` 回给前端用；
    #: 旧会话解不出时为 ``None``。**只存在于本请求的内存对象里，不落库**。
    csrf_plaintext: str | None = None

    @property
    def capabilities(self) -> frozenset[str]:
        return capabilities_for(self.role_codes)

    def require(self, cap: str) -> None:
        """读取能力校验。**403 + AUTH_SCOPE_MISSING**（`27` §14.1）。"""
        if cap not in self.capabilities:
            raise ForbiddenError(
                message=f"当前岗位无 {cap} 能力",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )

    def has_any_role(self, roles: frozenset[str]) -> bool:
        return bool(set(self.role_codes) & roles)

    def mfa_within(self, seconds: int = MFA_WINDOW_SECONDS) -> bool:
        """最近一次 MFA 是否在窗口内。

        `27` §14.2：所有有状态写要求 ≤5 分钟 MFA；读取不反复 step-up。
        """
        return datetime.now(UTC) - self.auth_time <= timedelta(seconds=seconds)


def _to_principal(
    data: AdminSessionData,
    *,
    operator_row: dict[str, Any],
    csrf_plaintext: str | None = None,
) -> AdminPrincipal:
    return AdminPrincipal(
        operator_id=str(operator_row["operator_id"]),
        display_name=str(operator_row.get("display_name") or ""),
        role_codes=tuple(str(r) for r in (operator_row.get("role_codes") or [])),
        permission_version=int(operator_row["permission_version"]),
        status=str(operator_row.get("status") or ""),
        auth_time=datetime.fromisoformat(data.auth_time),
        idle_expires_at=datetime.fromisoformat(data.last_active_at)
        + ADMIN_IDLE_TIMEOUT,
        absolute_expires_at=datetime.fromisoformat(data.absolute_expires_at),
        csrf_token_hash=data.csrf_token_hash,
        acr=data.acr,
        amr=tuple(data.amr),
        mfa_verified=data.has_mfa(),
        csrf_plaintext=csrf_plaintext,
    )


# ---------------------------------------------------------------------------
# 依赖
# ---------------------------------------------------------------------------


def _app_state(request: Request):
    state = getattr(request.app.state, "sr", None)
    if state is None:
        raise DependencyUnavailableError(
            message="服务未就绪", reason=ReasonCode.DEPENDENCY_TIMEOUT
        )
    return state


def _sessions(request: Request) -> AdminSessionService:
    """后台会话服务。

    这里**惰性构造**（只包一个 Redis 客户端），不改 ``AppState`` 的
    ``__slots__``——少一处与别人的改动冲突。
    """
    state = _app_state(request)
    cache = getattr(state, "cache", None)
    if cache is None:
        raise DependencyUnavailableError(
            message="认证服务未就绪", reason=ReasonCode.DEPENDENCY_TIMEOUT
        )
    return AdminSessionService(cache, getattr(state, "settings", None))


async def current_operator(request: Request) -> AdminPrincipal:
    """取当前平台工作人员。**每个请求都复核库里的状态与版本**。

    复核三件事（`27` §5 + `24` §2）：

    1. operator 存在且 ``status='active'``
    2. ``permission_version`` 与会话一致（岗位被改过 → 会话作废）
    3. 会话本身未过期且做过 MFA（``AdminSessionService.load`` 已检）

    「工作人员撤权先本地生效，不只依赖 IdP 停用」——所以这里必须查库。
    """
    cached = getattr(request.state, "admin_principal", None)
    if isinstance(cached, AdminPrincipal):
        return cached

    # 先判 Cookie 用途，再碰会话存储：客户 Cookie 是**领域错误**，
    # 不该因为 Redis 暂时不可用被降级成 503（前端会以为「服务坏了」）。
    token = request.cookies.get(ADMIN_COOKIE)
    if not token:
        if request.cookies.get(CUSTOMER_COOKIE):
            raise UnauthenticatedError(
                message="客户会话不能访问管理端",
                reason=ReasonCode.AUTH_REALM_MISMATCH,
            )
        raise UnauthenticatedError(
            message="请先完成平台登录", reason=ReasonCode.AUTH_SESSION_EXPIRED
        )

    sessions = _sessions(request)
    data = await sessions.load(token)
    if data is None:
        raise UnauthenticatedError(
            message="后台会话已过期，请重新登录",
            reason=ReasonCode.AUTH_SESSION_EXPIRED,
        )

    state = _app_state(request)
    engine = getattr(state, "engine", None)
    if engine is None:
        raise DependencyUnavailableError(
            message="认证服务未就绪", reason=ReasonCode.DEPENDENCY_TIMEOUT
        )

    from sparkrise.common.db import session_scope
    from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
        PlatformOperatorRepository,
    )

    async with session_scope(engine) as db:
        row = await PlatformOperatorRepository().get(
            db, operator_id=data.operator_id
        )

    if row is None or row.get("status") != "active":
        # 撤权/停用：本地立即生效，不依赖 IdP 停用
        raise ForbiddenError(
            message="平台身份已停用", reason=ReasonCode.AUTH_SCOPE_MISSING
        )
    if int(row["permission_version"]) != int(data.permission_version):
        raise UnauthenticatedError(
            message="岗位已变更，请重新登录",
            reason=ReasonCode.AUTH_SESSION_EXPIRED,
        )

    principal = _to_principal(
        data,
        operator_row=row,
        # 与客户域同构：会话里存的是密封值，这里按需解出供 MG-03 回填。
        # 解不出（旧会话/换密钥）返回 None，不阻断认证。
        csrf_plaintext=sessions.csrf_plaintext(data),
    )
    request.state.admin_principal = principal
    # 刷新空闲时间（失败不影响本请求）
    try:
        await sessions.touch(token)
    except Exception:  # noqa: BLE001
        pass
    return principal


async def require_admin_csrf(
    request: Request,
    principal: AdminPrincipal = Depends(current_operator),
) -> None:
    """后台写请求的双提交 CSRF 校验。

    `27` §5：「任何一端不接受另一端 Cookie/CSRF」。客户 CSRF 中间件
    拿不到后台会话（``state.auth`` 为空），所以这里自己校验一次。
    """
    provided = request.headers.get("x-csrf-token")
    if not provided:
        raise ForbiddenError(
            message="缺少 CSRF token", reason=ReasonCode.AUTH_CSRF_INVALID
        )
    got = hashlib.sha256(provided.encode()).hexdigest()
    if not secrets.compare_digest(got, principal.csrf_token_hash):
        raise ForbiddenError(
            message="CSRF token 无效", reason=ReasonCode.AUTH_CSRF_INVALID
        )


def idempotency_key(request: Request) -> str:
    """``Idempotency-Key`` 头。写动作必需（`31` §1）。"""
    value = request.headers.get("idempotency-key")
    if not value or not value.strip():
        raise ValidationError(
            message="缺少 Idempotency-Key",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    return value.strip()[:128]


def db_session_factory(request: Request):
    """返回一个 ``async with`` 的 UoW 上下文。"""
    state = _app_state(request)
    engine = getattr(state, "engine", None)
    if engine is None:
        raise DependencyUnavailableError(
            message="数据库未就绪", reason=ReasonCode.DEPENDENCY_TIMEOUT
        )
    from sparkrise.common.db import session_scope

    return session_scope(engine)


# ---------------------------------------------------------------------------
# 分页
# ---------------------------------------------------------------------------


class Page(BaseModel, Generic[T]):
    """``{items, next_cursor}``（`31` §1）。

    **不给 total**：没有独立统计能力时省略，而不是填当前页长度或 0。
    """

    model_config = ConfigDict(extra="forbid")

    items: list[T]
    next_cursor: str | None = None


def _fingerprint(*parts: Any) -> str:
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def encode_cursor(created_at: datetime, row_id: str, *, filters: str) -> str:
    """``(created_at, id)`` + 过滤指纹 → 不透明游标。

    指纹让「换了过滤条件还拿旧游标」被拒（`31` §1：变过滤重置 cursor），
    而不是静默错页。
    """
    raw = json.dumps(
        {
            "t": created_at.astimezone(UTC).isoformat(),
            "i": row_id,
            "f": filters,
        },
        separators=(",", ":"),
    )
    return base64.urlsafe_b64encode(raw.encode()).decode("ascii")


def decode_cursor(
    cursor: str | None, *, filters: str
) -> tuple[datetime, str] | None:
    """解游标，并校验过滤指纹。不符 → 422 ``CURSOR_EXPIRED``。"""
    if not cursor:
        return None
    try:
        raw = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        if raw.get("f") != filters:
            raise ValueError("filter mismatch")
        return datetime.fromisoformat(raw["t"]), str(raw["i"])
    except Exception as exc:  # noqa: BLE001
        raise ValidationError(
            message="游标无效或过滤条件已变更，请从第一页重新取",
            reason=ReasonCode.CURSOR_EXPIRED,
            http_status=422,
        ) from exc


def filter_fingerprint(*parts: Any) -> str:
    return _fingerprint(*parts)


# ---------------------------------------------------------------------------
# 运维操作的纯判定（MG-09/10/11/12）
# ---------------------------------------------------------------------------


def canonical_hash(payload: dict[str, Any]) -> str:
    """规范 JSON 的 sha256（与仓储写入 ``request_hash`` 的口径一致）。"""
    raw = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def check_not_self_approval(op: dict[str, Any], principal: AdminPrincipal) -> None:
    """**不能自我审批**（职责分离）。

    仓储的 ``approve`` 有 ``requester_operator_id <> :approver`` 条件，
    但那条 SQL 只保证「写不进」，用户看到的是笼统的状态冲突。
    这里先判一次，给出精确的 ``AUTH_SELF_APPROVAL_DENIED``。

    为什么必须要「不同的人」：一个人既能发起又能批准，等于没有复核，
    租户停用/点数赠送/退款都能单点完成（`27` §14.2「不自批」）。
    """
    if str(op.get("requester_operator_id")) == principal.operator_id:
        raise ConflictError(
            message="不能审批自己发起的运维操作（职责分离）",
            reason=ReasonCode.AUTH_SELF_APPROVAL_DENIED,
        )


def check_approval_hash(op: dict[str, Any], client_hash: str) -> None:
    """``request_hash`` 必须与操作原意图一致。

    防的是「批准 A、执行 B」：审批人看到的 hash 与库里的不同，
    说明参数在审批前后被改过（`27` §14.2「不能改已批准参数」）。

    ## 契约缺口已闭合（WL-171 / UE-reason-01）

    严格语义是 ``data.reason = OPERATION_CHANGED``（`03` §9.3 原文），
    该值此前**不在** ``ReasonCode`` 枚举里，而 ``ErrorData`` 是
    ``extra="forbid"`` 且 ``AppError.__init__`` 不接受 ``data=``——
    带不了自定义键。经 team-lead 裁决（方案 A）把这两个**契约原文已有**
    的 reason 补进枚举（不是新发明），现在直接返回精确 reason。
    """
    expected = canonical_hash(
        json_dict(
            op.get("request_body"),
            # strict：request_body 决定 request_hash，「静默降级成 {}」会让
            # 审批 hash 恒等于空体的 hash，把「批准 A、执行 B」的防线悄悄拆掉
            strict=True,
            column="account_admin_operation.request_body",
        )
    )
    if client_hash != expected:
        raise ConflictError(
            message="审批参数与操作原意图不一致，请重新查看后审批",
            reason=ReasonCode.OPERATION_CHANGED,
        )


def check_mfa_fresh(
    principal: AdminPrincipal,
    *,
    action: str,
    reason: ReasonCode = ReasonCode.AUTH_MFA_REQUIRED,
) -> None:
    """高危动作要求 5 分钟内 MFA（`27` §14.2）。

    过期不是「降级为单人审批」，而是直接拒（`31` §18.2
    「不默默降为单人」）。

    ## 为什么 ``reason`` 可传

    `31` §18.2 只对**审批人**规定了 ``APPROVER_REAUTH_REQUIRED``；
    申请人/执行人超时仍是通用 ``AUTH_MFA_REQUIRED``。
    两者混用会让前端把「申请前要重验」误显示成「审批人重验」，
    所以由调用方显式传入，默认保持通用值。
    """
    if not principal.mfa_verified:
        raise ForbiddenError(
            message=f"{action} 需要已验 MFA 的后台会话",
            reason=ReasonCode.AUTH_MFA_REQUIRED,
        )
    if not principal.mfa_within():
        raise ForbiddenError(
            message="本次 MFA 已超过 5 分钟，请重新 step-up 后再操作",
            reason=reason,
        )


def operation_actions(
    op: dict[str, Any], principal: AdminPrincipal, spec: ActionSpec | None
) -> dict[str, bool]:
    """``actions = {can_approve, can_reject, can_execute, can_refresh_approval}``。

    `31` §18.1 明确：这些只是**按钮提示**，提交时仍逐项重验。
    """
    status = str(op.get("status"))
    is_requester = str(op.get("requester_operator_id")) == principal.operator_id
    can_approve_role = bool(spec and principal.has_any_role(spec.approve_roles))
    pending = status == "pending_approval"
    fresh = principal.mfa_within()
    return {
        "can_approve": bool(pending and can_approve_role and not is_requester and fresh),
        "can_reject": bool(pending and can_approve_role and not is_requester and fresh),
        "can_execute": bool(
            status == "approved" and is_requester and fresh
            and spec is not None
            and principal.has_any_role(spec.apply_roles)
        ),
        "can_refresh_approval": bool(
            status == "approved"
            and str(op.get("approver_operator_id")) == principal.operator_id
            and fresh
        ),
    }


#: 操作状态里**不等于完成**的那些（`31` §18.2 / AI-03 同原则）
NON_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {"pending_approval", "approved", "executing", "unknown"}
)

#: 状态白名单（26 八状态）
OPERATION_STATUSES: frozenset[str] = frozenset(
    {
        "pending_approval",
        "approved",
        "rejected",
        "expired",
        "executing",
        "executed",
        "failed",
        "unknown",
    }
)


def normalize_status(raw: str | None) -> str:
    """状态原样透出——**``approved`` 不是 ``executed``，``unknown`` 不猜**。"""
    status = str(raw or "").strip().lower()
    if status not in OPERATION_STATUSES:
        return "unknown"
    return status


def is_expired(row: dict[str, Any], *, now: datetime | None = None) -> bool:
    """读取当下已过期的操作**不得再审批/执行**（`27` §14.3）。"""
    raw = row.get("expires_at")
    if raw is None:
        return False
    if isinstance(raw, str):
        raw = datetime.fromisoformat(raw)
    if raw.tzinfo is None:
        raw = raw.replace(tzinfo=UTC)
    return (now or datetime.now(UTC)) >= raw


__all__ = [
    "ADMIN_COOKIE",
    "AdminPrincipal",
    "NON_TERMINAL_STATUSES",
    "OPERATION_STATUSES",
    "Page",
    "canonical_hash",
    "check_approval_hash",
    "check_mfa_fresh",
    "check_not_self_approval",
    "current_operator",
    "db_session_factory",
    "decode_cursor",
    "encode_cursor",
    "filter_fingerprint",
    "idempotency_key",
    "is_expired",
    "normalize_status",
    "operation_actions",
    "require_admin_csrf",
]


#: 供测试与路由共用的字段长度上限
MAX_FIELD_LEN = 255


def clamp(value: str | None, limit: int = MAX_FIELD_LEN) -> str | None:
    if value is None:
        return None
    return value[:limit]
