"""insight 的 run 执行器：把「领到的 run」交给对应的业务处理器。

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

## ``insight.suggestion.apply`` 的收敛（C6）

``{module}_workflow_run`` 没有业务载荷列（只有 ``input_hash``/``input_ref``），
路由把冻结载荷 JSON 写进 ``input_ref``；本执行器按严格模型校验后构造
``SuggestionApplyCommand``，经 worker 端口 ``ctx.ports.suggestion_apply``
调用 plan 的 ``apply_suggestion``（**唯一写入口**）。

- 只有收到 plan 的 ``applied``/``replayed`` 回执，才在本域 UoW 把建议
  CAS 置 ``applied=1`` 并收尾 run ``succeeded``；重放已 applied 幂等不改。
- ``conflict``/``forbidden``/``not_found`` 等拒绝回执：建议不置 applied
  （``status='failed'``，见 ``mark_apply_failed``），run ``failed`` + 安全
  ``error_code``——不空转、不无限重试。
- 端口未装配 → 抛 ``SuggestionApplyPortMissing``（503 语义，显式失败），
  由 ``handle_run_dispatch`` 走既有 retry/dead，不假装成功。

## 为什么要给一个「最小信封」

依赖方向 **runtime → modules**，模块不许反向 import runtime（``AGENTS.md``，
架构测试 ``TestRuntimeIndependence``）。``handle_*`` 只用到信封的
``scope`` 与 ``payload``，所以这里给最小替身（与
``production/application/run_executor.py`` 同一做法）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic import ValidationError as PydanticValidationError

from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.insight.application.tasks import (
    handle_import,
    handle_report,
    handle_sync,
)
from sparkrise.modules.insight.infrastructure.persistence.repositories import (
    DataImportRepository,
    IterationSuggestionRepository,
    ReportRepository,
    SyncTaskRepository,
)
from sparkrise.modules.plan.application.ports.suggestion_apply import (
    SUCCESS_OUTCOMES,
    SuggestionApplyCommand,
    SuggestionApplyPort,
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
    error_code: str | None = None,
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
    resolved_error_code = result.get("error_code") or error_code
    await WorkflowRunRepository("insight").finish(
        session,
        tenant_id=tenant_id,
        run_id=run_id,
        lease_epoch=int(lease["lease_epoch"]),
        status=target,
        from_status="running",
        error_code=(str(resolved_error_code)[:32] if resolved_error_code else None),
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
_REPORT_STATUS_TO_RUN: dict[str, str] = {
    "completed": "succeeded",
    # 复算失败（快照外数字）→ run failed + 安全 error_code，不写模型文字
    "invalid": "failed",
}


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
    invalid_error_code = (
        "REPORT_NUMERIC_MISMATCH" if result.get("status") == "invalid" else None
    )
    return await _finish_if_done(
        session,
        tenant_id=tenant_id,
        run_id=run_id,
        lease=lease,
        status_map=_REPORT_STATUS_TO_RUN,
        result=result,
        error_code=invalid_error_code,
    )


class SuggestionApplyPortMissing(DependencyUnavailableError):
    """worker 没有装配 ``suggestion_apply`` 端口 → 应用建议无法执行（503 语义）。

    不静默跳过：跳过的后果是建议永远停在 ``applying``，而用户以为在排队。
    """

    def __init__(self) -> None:
        super().__init__(
            message=(
                "建议应用端口未装配：worker 启动须调用 runtime.tasks.set_ports_factory，"
                "否则无法调用 plan 的 apply_suggestion"
            ),
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )


class SuggestionApplyRunPayload(BaseModel):
    """路由冻结进 run ``input_ref`` 的应用载荷（严格：多键/缺键都拒绝）。"""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str = Field(min_length=1, max_length=150)
    workspace_id: str = Field(min_length=1, max_length=150)
    library_id: str = Field(min_length=1, max_length=150)
    business_node_id: str = Field(min_length=1, max_length=150)
    suggestion_id: str = Field(min_length=1, max_length=150)
    report_id: str = Field(min_length=1, max_length=150)
    report_revision: int = Field(ge=1)
    source_report_hash: str | None = Field(default=None, max_length=128)
    suggestion_revision: int = Field(ge=1)
    target_plan_id: str = Field(min_length=1, max_length=150)
    target_plan_revision: int = Field(ge=1)
    command_id: str = Field(min_length=1, max_length=150)
    actor_account_id: str = Field(min_length=1, max_length=150)


#: 非成功 outcome → 安全 error_code（与 C3 适配器 wire 码一致，不编造）
_APPLY_ERROR_CODE_BY_OUTCOME: dict[str, str] = {
    "forbidden": "E0003",
    "plan_not_found": "E0004",
    "plan_state_conflict": "E0005",
    "plan_revision_conflict": "E0009",
    "duplicate_conflict": "E0010",
}


def _parse_apply_payload(run: dict[str, Any]) -> SuggestionApplyRunPayload:
    """从 run ``input_ref`` 解析冻结载荷；缺失/损坏 → ``ValidationError``（不猜）。"""
    raw = run.get("input_ref")
    if not isinstance(raw, str) or not raw.strip():
        raise ValidationError(
            message="应用建议 run 缺少冻结载荷（input_ref 为空）",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        raise ValidationError(
            message="应用建议 run 的冻结载荷不是合法 JSON",
            reason=ReasonCode.VALIDATION_FAILED,
        ) from None
    if not isinstance(data, dict):
        raise ValidationError(
            message="应用建议 run 的冻结载荷必须是对象",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    try:
        return SuggestionApplyRunPayload.model_validate(data)
    except PydanticValidationError:
        raise ValidationError(
            message="应用建议 run 的冻结载荷不符合契约",
            reason=ReasonCode.VALIDATION_FAILED,
        ) from None


def _suggestion_apply_port(ctx: Any) -> SuggestionApplyPort:
    """取 worker 的 plan 端口 ``ctx.ports.suggestion_apply``；未装配就显式失败。"""
    ports = getattr(ctx, "ports", None)
    port = getattr(ports, "suggestion_apply", None)
    if port is None:
        raise SuggestionApplyPortMissing()
    return port


async def execute_suggestion_apply_run(
    session: Any,
    run: dict[str, Any],
    envelope: Any,
    ctx: Any = None,
    *,
    lease: dict[str, Any],
) -> dict[str, Any]:
    """``insight.suggestion.apply``：调 plan ``apply_suggestion`` → 回执到了才置 applied。

    同一业务 ``command_id`` 的重复投递由 plan Inbox 去重（返回 ``replayed``），
    本域这边「已 applied 就跳过 CAS」保持幂等；``handle_run_dispatch`` 的
    ``acquire_lease`` CAS 也会让第二条派发事件直接 ``not_claimable``。
    """
    tenant_id = str(run["tenant_id"])
    run_id = str(run["run_id"])
    payload = _parse_apply_payload(run)
    if payload.tenant_id != tenant_id:
        raise ValidationError(
            message="应用建议 run 的租户与冻结载荷不一致，拒绝执行",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    port = _suggestion_apply_port(ctx)
    trace_id = getattr(envelope, "trace_id", None)
    command = SuggestionApplyCommand(
        tenant_id=tenant_id,
        workspace_id=payload.workspace_id,
        library_id=payload.library_id,
        business_node_id=payload.business_node_id,
        actor_account_id=payload.actor_account_id,
        suggestion_id=payload.suggestion_id,
        suggestion_revision=payload.suggestion_revision,
        report_id=payload.report_id,
        report_revision=payload.report_revision,
        source_report_hash=payload.source_report_hash,
        target_plan_id=payload.target_plan_id,
        target_plan_revision=payload.target_plan_revision,
        command_id=payload.command_id,
        run_id=run_id,
        trace_id=str(trace_id) if trace_id else None,
    )

    # 事务外调用 plan（plan 自开 UoW）；依赖异常向上抛走既有 retry/dead
    receipt = await port.apply_suggestion(command)

    suggestions = IterationSuggestionRepository()
    suggestion = await suggestions.get_for_apply(
        session, tenant_id=tenant_id, suggestion_id=payload.suggestion_id
    )
    if suggestion is None:
        raise NotFoundError(
            message=f"应用建议 run {run_id} 对应的建议不存在"
        )

    if receipt.outcome in SUCCESS_OUTCOMES:
        # 只有 plan 回执成功才置 applied；重放已 applied 时幂等不改
        if int(suggestion["applied"]) == 0:
            await suggestions.mark_applied(
                session,
                tenant_id=tenant_id,
                suggestion_id=payload.suggestion_id,
                expected_revision=int(suggestion["revision"]),
                applied_plan_id=(
                    receipt.applied_plan_id
                    or receipt.plan_id
                    or command.target_plan_id
                ),
                target_plan_revision=command.target_plan_revision,
                apply_command_id=command.command_id,
            )
        await WorkflowRunRepository("insight").finish(
            session,
            tenant_id=tenant_id,
            run_id=run_id,
            lease_epoch=int(lease["lease_epoch"]),
            status="succeeded",
            from_status="running",
        )
        log.info(
            "建议应用 run 已收尾（成功）",
            extra=log_extra(
                event_name="insight.run.suggestion_apply.succeeded",
                operation_id=run_id,
                safe_code=str(receipt.outcome),
            ),
        )
        return {
            "status": "succeeded",
            "run_status": "succeeded",
            "outcome": receipt.outcome,
            "plan_id": receipt.plan_id,
            "plan_revision_after": receipt.plan_revision_after,
        }

    # 非成功回执：建议不置 applied（置 failed，applied 保持 0）；run 直接 failed，
    # 不进入空转重试（同一命令重投由 plan Inbox 返回原拒绝/原回执，不重复生效）
    error_code = str(
        receipt.error_code
        or _APPLY_ERROR_CODE_BY_OUTCOME.get(receipt.outcome, "E0005")
    )[:32]
    if int(suggestion["applied"]) == 0 and str(suggestion["status"]) == "applying":
        await suggestions.mark_apply_failed(
            session,
            tenant_id=tenant_id,
            suggestion_id=payload.suggestion_id,
            expected_revision=int(suggestion["revision"]),
        )
    await WorkflowRunRepository("insight").finish(
        session,
        tenant_id=tenant_id,
        run_id=run_id,
        lease_epoch=int(lease["lease_epoch"]),
        status="failed",
        from_status="running",
        error_code=error_code,
    )
    log.info(
        "建议应用 run 已收尾（被拒）",
        extra=log_extra(
            event_name="insight.run.suggestion_apply.failed",
            operation_id=run_id,
            safe_code=error_code[:16],
        ),
    )
    return {
        "status": "failed",
        "run_status": "failed",
        "outcome": receipt.outcome,
        "error_code": error_code,
    }


__all__ = [
    "SuggestionApplyPortMissing",
    "SuggestionApplyRunPayload",
    "execute_insight_report_run",
    "execute_metric_import_run",
    "execute_metric_sync_run",
    "execute_suggestion_apply_run",
]
