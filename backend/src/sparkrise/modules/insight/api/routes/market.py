"""市场数据路由：IN-09（POST /market-queries）/ IN-10（GET /market-queries/{id}）
/ IN-11（GET /market-capabilities）。

`31` §3/§4 CHG-013 精确合同：

| ID | 方法/路径 | 状态码 |
| --- | --- | --- |
| IN-09_post | ``POST /api/v1/insight/market-queries`` | 202 ``MarketQueryAccepted``（**无 run/SSE**） |
| IN-10_get | ``GET /api/v1/insight/market-queries/{id}`` | 200 ``MarketQueryView``（**纯读**） |
| IN-11_get | ``GET /api/v1/insight/market-capabilities`` | 200 ``MarketCapabilitiesView``（纯读） |

## 三条硬规则

1. **范围只来自认证上下文**（``request.state.auth.actor``）；body/query 不得
   自报 ``tenant_id``/``account_id``，也不得让客户端指定供应商/端点/URL。
2. **IN-09 先校验开关/白名单/能力/确认/幂等，再写意图**；请求内**不外呼**。
3. **IN-10/IN-11 纯读**：不推进状态、不外呼；重试由客户端按 03 §19 处理。
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Header, Query, Request, Response
from pydantic import ValidationError as PydanticValidationError

from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ForbiddenError,
    IdempotencyKeyReusedError,
    NotFoundError,
    PolicyNotConfiguredError,
    ReasonCode,
    UnauthenticatedError,
    ValidationError,
)
from sparkrise.modules.insight.application.market import capabilities as caps_mod
from sparkrise.modules.insight.application.market.router import (
    MARKET_QUOTE_ACTION,
    MarketDataService,
    validate_market_quote,
)
from sparkrise.modules.insight.contracts.market.queries import (
    MarketCapabilitiesView,
    MarketQueryAccepted,
    MarketQueryRequest,
    MarketQueryView,
)

router = APIRouter(prefix="/api/v1/insight", tags=["insight-market"])


class _Scope:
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

    def require(self, *caps: str) -> None:
        missing = [c for c in caps if c not in self.capabilities]
        if missing:
            raise ForbiddenError(message=f"需要能力 {', '.join(missing)}", reason=ReasonCode.AUTH_SCOPE_MISSING)

    def require_workspace(self) -> str:
        if not self.workspace_id:
            raise ValidationError(message="当前会话未选择工作空间", reason=ReasonCode.AUTH_SCOPE_MISSING)
        return self.workspace_id

    def require_library(self) -> str:
        if not self.library_id:
            raise ValidationError(message="当前会话未选择素材库", reason=ReasonCode.AUTH_SCOPE_MISSING)
        return self.library_id


def _scope(request: Request) -> _Scope:
    auth = getattr(request.state, "auth", None)
    actor = getattr(auth, "actor", None)
    if actor is None:
        raise UnauthenticatedError(message="未登录")
    scope = getattr(actor, "scope", None)
    tenant_id = getattr(scope, "tenant_id", None)
    account_id = getattr(actor, "actor_id", None)
    if not tenant_id or not account_id:
        raise UnauthenticatedError(message="会话缺少租户上下文，请先选择租户")
    return _Scope(
        tenant_id=str(tenant_id),
        account_id=str(account_id),
        workspace_id=getattr(scope, "workspace_id", None),
        library_id=getattr(scope, "library_id", None),
        capabilities=frozenset(getattr(actor, "capabilities", None) or ()),
    )


def _policy(request: Request) -> caps_mod.MarketPolicy:
    state = getattr(request.app.state, "sr", None)
    settings = getattr(state, "settings", None)
    if settings is None:
        return caps_mod.MarketPolicy()
    return caps_mod.MarketPolicy.from_settings(settings)


def _command_id(body_command: str | None, idem_key: str | None) -> str:
    raw = (idem_key or body_command or "").strip()
    if not raw:
        raise ValidationError(
            message="市场查询缺少 Idempotency-Key 请求头",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if len(raw) > 255:
        raise ValidationError(message="Idempotency-Key 超过 255 字符", reason=ReasonCode.VALIDATION_FAILED)
    return raw


# ---------------------------------------------------------------------------
# IN-11 市场能力（纯读）
# ---------------------------------------------------------------------------


@router.get("/market-capabilities", response_model=MarketCapabilitiesView)
async def get_market_capabilities(
    request: Request,
    purpose: str = Query(default="discovery", max_length=32),
) -> MarketCapabilitiesView:
    """IN-11：当前 scope/purpose 下的可用能力（只读配置/授权，不外呼）。"""
    scope = _scope(request)
    if purpose not in ("discovery", "benchmark", "assistant"):
        raise ValidationError(message="purpose 不在注册枚举内", reason=ReasonCode.VALIDATION_FAILED)
    policy = _policy(request)
    service = MarketDataService(policy)
    return service.capabilities_view(
        tenant_id=scope.tenant_id, purpose=purpose, capabilities=scope.capabilities
    )


# ---------------------------------------------------------------------------
# IN-09 受理（写意图，不外呼）
# ---------------------------------------------------------------------------


@router.post("/market-queries", response_model=MarketQueryAccepted, status_code=202)
async def create_market_query(
    body: MarketQueryRequest,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> MarketQueryAccepted:
    """IN-09：受理一次市场查询（202 资源型回执；实际外呼由 worker 完成）。"""
    from sparkrise.common.db import session_scope

    scope = _scope(request)
    scope.require("data_view_export", "plan_manage")
    workspace_id = scope.require_workspace()
    scope.require_library()
    command_id = _command_id(None, idempotency_key)
    validate_market_quote(body.quote)

    policy = _policy(request)
    # 开关/白名单/角色能力/确认闸的**前置**校验在 service.accept 里（先于写）
    state = request.app.state.sr
    if getattr(state, "engine", None) is None:
        raise DependencyUnavailableError(message="服务未就绪", reason=ReasonCode.DEPENDENCY_TIMEOUT)
    service = MarketDataService(policy)
    async with session_scope(state.engine) as db:
        accepted = await service.accept(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_id,
            library_id=scope.library_id,
            business_node_id=scope.library_id,
            actor_account_id=scope.account_id,
            capabilities=scope.capabilities,
            body=body,
            idempotency_key=command_id,
        )
        await db.commit()
    response.status_code = 202
    return accepted


# ---------------------------------------------------------------------------
# IN-10 查询详情（纯读）
# ---------------------------------------------------------------------------


@router.get("/market-queries/{query_id}", response_model=MarketQueryView)
async def get_market_query(query_id: str, request: Request) -> MarketQueryView:
    """IN-10：读取一次市场查询的状态与安全结果投影（纯读，不外呼）。"""
    from sparkrise.common.db import session_scope

    scope = _scope(request)
    scope.require("data_view_export")
    state = request.app.state.sr
    if getattr(state, "engine", None) is None:
        raise DependencyUnavailableError(message="服务未就绪", reason=ReasonCode.DEPENDENCY_TIMEOUT)
    service = MarketDataService(_policy(request))
    async with session_scope(state.engine) as db:
        view = await service.get_view(
            db, tenant_id=scope.tenant_id, query_id=query_id,
            actor_account_id=scope.account_id, workspace_id=scope.workspace_id,
        )
    return view


__all__ = [
    "MARKET_QUOTE_ACTION",
    "create_market_query",
    "get_market_capabilities",
    "get_market_query",
    "router",
]
