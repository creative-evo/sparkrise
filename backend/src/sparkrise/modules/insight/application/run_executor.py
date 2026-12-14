"""insight 的 run 执行器：把「领到的 run」交给已有的三个业务处理器。

## 为什么需要这一层

``common/run_dispatch.handle_run_dispatch`` 只做**与模块无关**的契约动作
（领租约、记 attempt、写 RunStateChanged）；「``metric_import`` 这个 run
具体要干什么」只有本模块知道。

本模块已有的业务入口是 ``application/tasks.py`` 里的 ``handle_import`` /
``handle_sync`` / ``handle_report``，载荷分别是 ``import_id`` / ``sync_id`` /
``report_id``；run 派发事件带的是 ``run_id``。差的是**一次 run → 业务对象的
解析**：

```
run_id → insight_data_import.workflow_run_id → import_id → handle_import
run_id → insight_sync_task.workflow_run_id   → sync_id   → handle_sync
run_id → insight_report.workflow_run_id      → report_id → handle_report
```

三张表的 ``workflow_run_id`` 都是路由建 run 的**同一事务**里写死的
（``IN-01`` / ``IN-03`` / ``IN-05``），一对一，不是猜。

## 只登记了三个 run_type

``insight.suggestion.apply`` 的 run 在 ``IN-08`` 里就把落地动作**交回 plan 域**
（``Outbox(insight.suggestion.apply.requested, destination=plan)``），
本模块没有「应用建议到计划」的处理器（``03`` §4 把该动作归 plan 的
``apply_suggestion``，本仓未实现）。所以这里**不给它造空执行器**——
空执行器只会把空转从 ``running`` 挪到 ``succeeded``，并让前端以为建议
真的改掉了计划。真正的收尾必须由 plan 侧回写（见 ``08`` 遗留问题）。

## 为什么要给一个「最小信封」

依赖方向 **runtime → modules**，模块不许反向 import runtime（``AGENTS.md``，
架构测试 ``TestRuntimeIndependence``）。``handle_*`` 只用到信封的
``scope`` 与 ``payload``，所以这里给最小替身（与
``production/application/run_executor.py`` 同一做法）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sparkrise.common.contracts.errors import NotFoundError
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.insight.application.tasks import (
    handle_import,
    handle_report,
    handle_sync,
)
from sparkrise.modules.insight.infrastructure.persistence.repositories import (
    DataImportRepository,
    ReportRepository,
    SyncTaskRepository,
)

log = get_logger("insight.run_executor")


@dataclass(frozen=True, slots=True)
class _InnerEnvelope:
    """``handle_*`` 需要的最小信封（``scope`` + ``payload``）。"""

    scope: Any
    payload: dict[str, Any]


async def _finish_if_done(
    session: Any,
    *,
    tenant_id: str,
    run_id: str,
    lease: dict[str, Any],
    status_map: dict[str, str],
    result: dict[str, Any],
) -> dict[str, Any]:
    """业务到终态时把 run 一起收尾（``running → succeeded/failed``）。

    ``status_map`` 由调用方给（三个处理器的业务状态字面值不同：
    ``succeeded`` / ``completed`` / ``ready``），**只映射终态**；
    不在表里的状态说明业务还没结束，run 保持 ``running``。

    ``error_code`` 一律取处理器给的（``03`` 的错误码表里只有
    ``E6001`` 是同步失败，导入/报告没有专属码），**不在这里编造**。
    """
    status = str(result.get("status") or "")
    target = status_map.get(status)
    if target is None:
        return result
    error_code = result.get("error_code")
    await WorkflowRunRepository("insight").finish(
        session,
        tenant_id=tenant_id,
        run_id=run_id,
        lease_epoch=int(lease["lease_epoch"]),
        status=target,
        from_status="running",
        error_code=(str(error_code)[:32] if error_code else None),
    )
    log.info(
        "run 已收尾",
        extra=log_extra(event_name=f"insight.run.{target}", operation_id=run_id),
    )
    return {**result, "run_status": target}


#: 三个业务的终态 → run 终态。``unchanged`` 的重复投递带的就是这些状态。
_IMPORT_STATUS_TO_RUN: dict[str, str] = {
    "succeeded": "succeeded",
    "failed": "failed",
    "cancelled": "cancelled",
}
_SYNC_STATUS_TO_RUN: dict[str, str] = {
    "succeeded": "succeeded",
    "failed": "failed",
    "cancelled": "cancelled",
}
_REPORT_STATUS_TO_RUN: dict[str, str] = {"completed": "succeeded"}


async def execute_metric_import_run(
    session: Any,
    run: dict[str, Any],
    envelope: Any,
    ctx: Any = None,
    *,
    lease: dict[str, Any],
) -> dict[str, Any]:
    """``metric_import``：写指标 → 记行错误 → 收尾批次。"""
    tenant_id = str(run["tenant_id"])
    run_id = str(run["run_id"])
    batch = await DataImportRepository().get_by_run_id(
        session, tenant_id=tenant_id, run_id=run_id
    )
    if batch is None:
        raise NotFoundError(message=f"run {run_id} 对应的导入批次不存在")
    result = await handle_import(
        session,
        _InnerEnvelope(scope=envelope.scope, payload={"import_id": str(batch["import_id"])}),
    )
    return await _finish_if_done(
        session,
        tenant_id=tenant_id,
        run_id=run_id,
        lease=lease,
        status_map=_IMPORT_STATUS_TO_RUN,
        result=result,
    )


async def execute_metric_sync_run(
    session: Any,
    run: dict[str, Any],
    envelope: Any,
    ctx: Any = None,
    *,
    lease: dict[str, Any],
) -> dict[str, Any]:
    """``metric_sync``：拉到的行写观测 → 保存 cursor → 收尾。"""
    tenant_id = str(run["tenant_id"])
    run_id = str(run["run_id"])
    task = await SyncTaskRepository().get_by_run_id(
        session, tenant_id=tenant_id, run_id=run_id
    )
    if task is None:
        raise NotFoundError(message=f"run {run_id} 对应的同步任务不存在")
    result = await handle_sync(
        session,
        _InnerEnvelope(scope=envelope.scope, payload={"sync_id": str(task["sync_id"])}),
    )
    return await _finish_if_done(
        session,
        tenant_id=tenant_id,
        run_id=run_id,
        lease=lease,
        status_map=_SYNC_STATUS_TO_RUN,
        result=result,
    )


async def execute_insight_report_run(
    session: Any,
    run: dict[str, Any],
    envelope: Any,
    ctx: Any = None,
    *,
    lease: dict[str, Any],
) -> dict[str, Any]:
    """``insight_report``：回填报告结论（CAS + 防陈旧回写）。"""
    tenant_id = str(run["tenant_id"])
    run_id = str(run["run_id"])
    report = await ReportRepository().get_by_run_id(
        session, tenant_id=tenant_id, run_id=run_id
    )
    if report is None:
        raise NotFoundError(message=f"run {run_id} 对应的报告不存在")
    result = await handle_report(
        session,
        _InnerEnvelope(scope=envelope.scope, payload={"report_id": str(report["report_id"])}),
    )
    # 重复投递时 ``handle_report`` 只回 ``{"unchanged": True}``（不带状态）：
    # 那意味着 ``conclusion`` 已经写过，run 的活已干完，按成功收尾——
    # 否则 run 会永远 running 等租约过期。
    if result.get("unchanged") and not result.get("status"):
        result = {**result, "status": "completed"}
    return await _finish_if_done(
        session,
        tenant_id=tenant_id,
        run_id=run_id,
        lease=lease,
        status_map=_REPORT_STATUS_TO_RUN,
        result=result,
    )


__all__ = [
    "execute_insight_report_run",
    "execute_metric_import_run",
    "execute_metric_sync_run",
]
