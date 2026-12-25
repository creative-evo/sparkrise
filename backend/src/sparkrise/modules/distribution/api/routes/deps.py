"""distribution 路由的公共依赖：范围解析 + 本域工作流 run。

**故意与 insight 的 deps 重复而不是共用**：跨模块 import 会破坏
「模块只依赖 common + 自身」的边界（`24` §3），几十行的解析函数
不值当为它开一个跨模块通道。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from fastapi import Request

from sparkrise.common.contracts.errors import (
    ForbiddenError,
    ReasonCode,
    UnauthenticatedError,
    ValidationError,
)
from sparkrise.common.workflow import WorkflowRunRepository


class Scope:
    """当前请求的已核验范围（**全部来自 `request.state.auth`**）。"""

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

    def require(self, *caps: str) -> None:
        """要求**同时**具备若干能力（DS-07 就是三能力交集）。"""
        missing = [c for c in caps if c not in self.capabilities]
        if missing:
            raise ForbiddenError(
                message=f"需要能力 {', '.join(missing)}",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )

    def require_library(self) -> str:
        if not self.library_id:
            raise ValidationError(
                message="当前会话未选择素材库",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )
        return self.library_id

    def require_workspace(self) -> str:
        if not self.workspace_id:
            raise ValidationError(
                message="当前会话未选择工作空间",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )
        return self.workspace_id

    @property
    def node_id(self) -> str:
        """业务节点：没有独立节点上下文时退化为素材库根节点。"""
        return self.require_library()


def current_scope(request: Request) -> Scope:
    """从中间件注入的 ``request.state.auth.actor`` 取范围。"""
    auth = getattr(request.state, "auth", None)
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
        library_id=getattr(scope, "library_id", None),
        capabilities=frozenset(getattr(actor, "capabilities", None) or ()),
    )


#: 发布/导出不消耗 token，预算给最小正值（start() 要求 > 0）
_NO_TOKEN = 1


async def start_run(
    db: Any,
    scope: Scope,
    *,
    run_type: str,
    aggregate_type: str,
    aggregate_id: str,
    command_id: str,
    payload: dict,
) -> str:
    """起本域 run。``publish_task.workflow_run_id`` 非空外键，必须有 run。"""
    run = await start_run_record(
        db,
        scope,
        run_type=run_type,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        command_id=command_id,
        payload=payload,
    )
    return str(run["run_id"])


async def start_run_record(
    db: Any,
    scope: Scope,
    *,
    run_type: str,
    aggregate_type: str,
    aggregate_id: str,
    command_id: str,
    payload: dict,
) -> dict[str, Any]:
    """同 :func:`start_run`，但返回 ``{run_id, status, revision}``。

    DS-03 的 ``RunAcceptedSet`` 每个目标要回一个 ``RunAccepted``
    （``run_id/command_id/status/revision/status_url/events_url``），
    只拿 ``run_id`` 拼不出准确的 run 状态与修订号，所以在这里把仓储
    返回的三列原样带回（幂等重放时也是**原 run** 的状态/修订号）。
    """
    repo = WorkflowRunRepository("distribution")
    run = await repo.start(
        db,
        tenant_id=scope.tenant_id,
        run_type=run_type,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        aggregate_revision=1,
        command_id=f"run:{command_id}",
        input_payload=payload,
        max_steps=20,
        max_tokens=_NO_TOKEN,
        max_cost=Decimal("0"),
        workspace_id=scope.workspace_id,
        library_id=scope.library_id,
        business_node_id=scope.node_id,
        scope_snapshot={
            "tenant_id": scope.tenant_id,
            "workspace_id": scope.workspace_id,
            "library_id": scope.library_id,
        },
    )
    return {
        "run_id": str(run["run_id"]),
        "status": str(run.get("status") or "queued"),
        "revision": int(run.get("revision") or 1),
    }
