"""production 路由层共用依赖（9 个接口共享的四件事）。

1. **范围取自 ``request.state.auth``**，不接受 query/body 的 ``tenant_id``
2. **更新走 ``If-Match: <revision>``**，缺头 428，不匹配由 CAS 抛 409
3. **写操作走 ``Idempotency-Key``**（或 body 的 ``command_id``）
4. **列表用游标**而非 offset（`03`：``游标``；异步任务表在翻页时会新增行，
   offset 会重复/漏行）

抽在这里只因为这 9 个路由都用到；**不是框架**。
"""

from __future__ import annotations

import base64
import binascii
from datetime import datetime
from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncEngine

from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ForbiddenError,
    ReasonCode,
    UnauthenticatedError,
    ValidationError,
)


class Scope:
    """当前请求的已核验范围（**全部来自 ``request.state.auth``**）。"""

    __slots__ = (
        "tenant_id",
        "account_id",
        "workspace_id",
        "library_id",
        "capabilities",
    )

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
        """能力校验。**读中间件注入的 capabilities，不按 UI 推断角色。**"""
        if str(cap) not in self.capabilities:
            raise ForbiddenError(
                message=f"需要能力 {cap}", reason=ReasonCode.AUTH_SCOPE_MISSING
            )


def current_scope(request: Request) -> Scope:
    """从认证中间件注入的 ``AuthState.actor`` 构造范围。"""
    auth = getattr(request.state, "auth", None)
    actor = getattr(auth, "actor", None)
    if actor is None:
        raise UnauthenticatedError(message="未登录")
    inner = actor.scope
    if not inner.tenant_id:
        raise UnauthenticatedError(message="会话缺少租户上下文，请先选择租户")
    return Scope(
        tenant_id=str(inner.tenant_id),
        account_id=str(actor.actor_id),
        workspace_id=inner.workspace_id,
        library_id=inner.library_id,
        capabilities=frozenset(actor.capabilities or ()),
    )


def engine_of(request: Request) -> AsyncEngine:
    """取 lifespan 装配的 engine。"""
    state = getattr(request.app.state, "sr", None)
    engine = getattr(state, "engine", None)
    if engine is None:
        raise DependencyUnavailableError(
            message="数据库未就绪", reason=ReasonCode.DEPENDENCY_TIMEOUT
        )
    return engine


def ports_of(request: Request) -> Any:
    """取 ``app/ports.py`` 装配好的跨模块端口集合。

    ## 为什么未装配就**拒绝**而不是降级

    降级（跳过冻结、写个假 ID、发一条没人消费的事件）正是
    「点数预约空转」这个资损缺陷的成因。装配缺失是部署/启动问题，
    必须显性失败（503 ``E0007``），让运维看到，而不是让客户免费跑。
    """
    state = getattr(request.app.state, "sr", None)
    ports = getattr(state, "ports", None)
    if ports is None:
        raise DependencyUnavailableError(
            message="跨模块端口未装配（DB 未就绪或装配失败）",
            reason=ReasonCode.POLICY_MISSING,
        )
    return ports


def points_of(request: Request) -> Any:
    """取 account 的点数端口（``PointsPort``，只认 Protocol 不认实现）。"""
    return ports_of(request).points


def workspace_of(scope: Scope) -> str:
    """写路径需要 ``workspace_id``（``production_*`` 全部 NOT NULL）。"""
    if not scope.workspace_id:
        raise ValidationError(
            message="会话未选中工作区", reason=ReasonCode.VALIDATION_FAILED
        )
    return str(scope.workspace_id)


def if_match_revision(request: Request) -> int:
    """``If-Match: <revision>`` → int。**缺失直接拒**（428）。"""
    raw = request.headers.get("if-match")
    if raw is None:
        raise ValidationError(
            message="缺少 If-Match: <revision> 请求头",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=428,
        )
    return _parse_revision(raw)


def if_match_optional(request: Request) -> int | None:
    raw = request.headers.get("if-match")
    return None if raw is None else _parse_revision(raw)


def _parse_revision(raw: str) -> int:
    value = raw.strip().strip('"')
    try:
        return int(value)
    except ValueError:
        raise ValidationError(
            message="If-Match 必须是整数修订号",
            reason=ReasonCode.VALIDATION_FAILED,
        ) from None


def idempotency_key(request: Request, command_id: str | None = None) -> str:
    """幂等键：``Idempotency-Key`` 头优先，其次 body 的 ``command_id``。"""
    raw = request.headers.get("idempotency-key") or command_id
    if raw is None or not raw.strip():
        raise ValidationError(
            message="缺少 Idempotency-Key 请求头或 command_id",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return raw.strip()[:1024]


# ---------------------------------------------------------------------------
# 游标（`created_at + id` 键集分页）
# ---------------------------------------------------------------------------


def encode_cursor(created_at: Any, row_id: str) -> str:
    """``(created_at, id)`` → 不透明游标。

    客户端不解析它，只原样回传——这样以后换排序键不必改前端。
    """
    raw = f"{created_at.isoformat() if created_at else ''}|{row_id}"
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii")


def decode_cursor(cursor: str | None) -> tuple[datetime, str] | None:
    """游标 → ``(created_at, id)``。**非法游标明确拒绝**，不静默当第一页。"""
    if not cursor:
        return None
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
        stamp, row_id = raw.split("|", 1)
        return datetime.fromisoformat(stamp), row_id
    except (ValueError, binascii.Error, UnicodeDecodeError):
        raise ValidationError(
            message="游标无效，请从第一页重新开始",
            reason=ReasonCode.CURSOR_EXPIRED,
        ) from None


def as_int(value: Any, default: int = 0) -> int:
    """``BIGINT UNSIGNED`` 经驱动可能是 str/Decimal，统一转 int。"""
    if value is None:
        return default
    return int(value)
