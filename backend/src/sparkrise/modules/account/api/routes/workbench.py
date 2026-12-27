"""首页任务工作台聚合路由（account 聚合口，54 §P0-4）。

四卡（53 §3.2 区块 2）：待确认规划 / 生成中任务 / 待发布内容 / 数据报告。
各模块只提供只读计数，account 汇总，不跨模块查表。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict

from sparkrise.common.contracts.errors import DependencyUnavailableError, ReasonCode

from .billing import current_scope

router = APIRouter(prefix="/api/v1/account", tags=["account"])


class WorkbenchSummaryView(BaseModel):
    """四卡计数 + 快照时刻 + 范围版本。"""

    model_config = ConfigDict(extra="forbid")

    pending_confirmations: int
    generating_tasks: int
    pending_publishes: int
    reports_available: int
    as_of: str
    #: 范围版本：前端据以判断「范围变了要刷新缓存」；当前后端无持久 epoch，
    #: 用 library_id 的空值态与 as_of 联合表达，先给 0（待对齐前端 epoch）。
    scope_version: int = 0


def _counter_of(request: Request, name: str) -> Any:
    """取 ``app/ports.py`` 装配的某个 workbench 计数端口。"""
    state = getattr(request.app.state, "sr", None)
    ports = getattr(state, "ports", None)
    port = getattr(ports, name, None) if ports is not None else None
    if port is None:
        raise DependencyUnavailableError(
            message="跨模块工作台计数端口未装配（DB 未就绪或装配失败）",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )
    return port


@router.get("/workbench-summary", response_model=WorkbenchSummaryView)
async def workbench_summary(request: Request) -> WorkbenchSummaryView:
    """四卡聚合：各模块计数，account 汇总。"""
    scope = current_scope(request)
    lib = scope.library_id or ""
    pending_confirmations = await _counter_of(
        request, "pending_confirmation_counter"
    ).count(tenant_id=scope.tenant_id, library_id=lib)
    generating_tasks = await _counter_of(
        request, "generating_task_counter"
    ).count(tenant_id=scope.tenant_id, library_id=lib)
    pending_publishes = await _counter_of(
        request, "pending_publish_counter"
    ).count(tenant_id=scope.tenant_id, library_id=lib)
    reports_available = await _counter_of(
        request, "report_counter"
    ).count(tenant_id=scope.tenant_id, library_id=lib)
    return WorkbenchSummaryView(
        pending_confirmations=pending_confirmations,
        generating_tasks=generating_tasks,
        pending_publishes=pending_publishes,
        reports_available=reports_available,
        as_of=datetime.now(UTC).isoformat(),
        scope_version=0,
    )
