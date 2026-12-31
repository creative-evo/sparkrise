"""insight 路由的公共依赖：范围解析 + 工作流 run 启动。

## 为什么单独抽出来

IN-01 / IN-03 / IN-05 都要「建 run + 建业务记录」，
范围解析更是每个路由都要用。抽一个 30 行的 deps，
比在四个文件里复制四份 `current_scope` 更省心——但**不再往上造框架**。

## 范围只从认证上下文取

`03` §2 表头与 `AC-04` 同一条铁律：``tenant_id`` / ``account_id``
来自中间件核验后的 actor，**不接受 query/body 里的 tenant_id**。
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


def command_id(body_command: str | None, idem_key: str | None) -> str:
    """幂等键：body 的 ``command_id`` 优先，其次 `Idempotency-Key` 头。

    两者都没有就拒——没有幂等键的写请求，重试会产生第二条批次。
    """
    cmd = body_command or idem_key
    if not cmd or not cmd.strip():
        raise ValidationError(
            message="缺少幂等键：请提供 command_id 或 Idempotency-Key 头",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return cmd.strip()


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
        """要求**同时**具备若干能力（`03` §17 矩阵，读网关注入值）。"""
        missing = [c for c in caps if c not in self.capabilities]
        if missing:
            raise ForbiddenError(
                message=f"需要能力 {', '.join(missing)}",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )

    def require_library(self) -> str:
        """指标/导入都挂在素材库下，未选库时不猜默认值。"""
        if not self.library_id:
            raise ValidationError(
                message="当前会话未选择素材库，无法写入指标数据",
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
        """业务节点 ID。

        会话里没有独立的节点上下文时**退化为素材库根节点**：
        `library` 与「库根节点」在单库场景一一对应。这里不做
        「按品牌名/层级推断」——那类推断会在多层素材树上分错归属。
        """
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


#: 非 LLM 任务的预算占位。start() 要求 max_tokens > 0，
#: 指标导入/同步不消耗 token，给最小正值而不是伪造大额度。
_NO_TOKEN = 1


async def start_run_with_created(
    db: Any,
    scope: Scope,
    *,
    run_type: str,
    aggregate_type: str,
    aggregate_id: str,
    command_id: str,
    payload: dict,
) -> dict[str, Any]:
    """为一次异步意图建本域工作流 run，返回 ``{"run_id", "created"}``。

    ``created=False`` 表示同一 ``command_id`` 已有 run（幂等命中，复用旧 run）。
    路由据此判断是否已有绑定报告行，避免重放再建重复报告。
    **run 与业务记录同一事务**，失败一起回滚。
    """
    repo = WorkflowRunRepository("insight")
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
    return {"run_id": str(run["run_id"]), "created": bool(run.get("created", False))}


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
    """为一次异步意图建本域工作流 run，返回 ``run_id``（兼容旧调用方）。

    `insight_data_import.workflow_run_id` 是非空外键——没有 run
    就写不进批次。**run 与业务记录同一事务**，失败一起回滚。
    """
    run = await start_run_with_created(
        db,
        scope,
        run_type=run_type,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        command_id=command_id,
        payload=payload,
    )
    return str(run["run_id"])
