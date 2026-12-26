"""run 派发消费者：把 ``queued`` 的 workflow run 真正领走。

## 补的是哪一段链

```
路由: runs.start()/transition() → status=queued + Outbox(RunStateChanged)   ← 已有（本文件配套）
control: OutboxPump → CeleryTransport.send                                  ← 已有
worker: 本文件 handle_run_dispatch → acquire_lease → queued→running        ← **原本没有**
```

补之前的事实（实测）：``runtime/scan_ports._scan_due`` 只把 ``running`` 的过期租约
放回 ``queued``，**从不领取**；``WorkflowRunRepository.acquire_lease`` 全仓**没有
调用方**。于是任何 202 异步受理都停在 ``queued``：worker 收不到任务、产物永不产生。

## 为什么「领取」和执行器分开

领取租约 + 记 attempt + 写事件是**契约规定的状态机动作**（`03` §3.1/§4），
与模块业务无关；而「这个 run_type 具体要做什么」只有模块知道
（生成要调 CAP_PRODUCTION_GENERATE，渲染要 CAP_PRODUCTION_RENDER...）。

所以：

| 层 | 位置 | 职责 |
| --- | --- | --- |
| 领取 / attempt / 事件 / 失败退避 | 本文件（只依赖 ``common/``） | 与模块无关的契约动作 |
| 具体执行 | 模块注册的 **run executor** | 业务本身 |

**没有执行器的 run_type 不会被假装成功**：租约已领（状态真的推进到
``running``），attempt 保持打开，并打 WARNING —— 「领到了但没实现」必须可见，
而不是把 run 悄悄留在 queued 让人以为调度没问题。

## 依赖方向

本文件只能 import ``common/``（`AGENTS.md`：runtime → modules，common 不反向）。
``runtime/task_handlers.py`` 是唯一知道「哪个任务名 → 哪个函数」的地方，
它把 :func:`handle_run_dispatch` 装到 ``sr.run.dispatch.<module>`` 上。
"""

from __future__ import annotations

import socket
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.workflow import (
    WorkflowAttemptRepository,
    WorkflowEventRepository,
    WorkflowRunRepository,
)

log = get_logger("common.run_dispatch")

#: 执行器签名：``(session, run, envelope, ctx, lease) -> dict``。
#:
#: ``run`` 是 run 行（``WorkflowRunRepository.get`` 的返回值），执行器据此
#: 定位自己的业务对象（production 用 ``run_id`` 找 ``generate_task``）。
RunExecutor = Callable[..., Awaitable[dict[str, Any]]]

#: ``(module, run_type) → 执行器``。**进程内注册**，由
#: ``runtime/task_handlers.install_handlers`` 装配（与业务处理器同一套路）。
_EXECUTORS: dict[tuple[str, str], RunExecutor] = {}

#: 租约时长：一次任务可能跑到分钟级（渲染/媒体）。取 10 分钟，
#: 由 worker 的处理器自己续租（未续则过期后 control 回收）。
RUN_LEASE_SECONDS = 600

#: 失败后退避（秒）。``retry_or_dead`` 落 ``retrying`` + ``next_attempt_at``，
#: 同时用同样延迟重投一条派发事件——否则 ``retrying`` 到期也没有人再领。
RETRY_DELAY_SECONDS = 30


def register_run_executor(
    module: str, run_type: str, executor: RunExecutor
) -> None:
    """装配一个 run 执行器。``run_type`` 是 run 行上的字面值（如 ``production.generate``）。"""
    if not callable(executor):
        raise TypeError(f"{module}/{run_type} 的执行器不可调用：{executor!r}")
    _EXECUTORS[(module, run_type)] = executor


def registered_run_executors() -> list[str]:
    """已装配的执行器（``module:run_type``，供测试与 metrics）。"""
    return sorted(f"{m}:{r}" for m, r in _EXECUTORS)


def reset_run_executors() -> None:
    """仅测试用：清空执行器（避免用例间互相污染）。"""
    _EXECUTORS.clear()


class RunDispatchPayload(BaseModel):
    """派发事件的业务载荷（``envelope.payload``）。

    ``extra="forbid"`` 与其它信封一致：未声明字段说明生产者与消费者版本不一致，
    宁可让这条任务失败被看见，也不要带着误解的语义继续跑。
    """

    model_config = ConfigDict(extra="forbid")

    run_type: str
    run_status: str = "queued"
    previous_status: str | None = None
    aggregate_type: str | None = None
    aggregate_id: str | None = None
    aggregate_revision: int | None = None


def _worker_id() -> str:
    """租约持有者标识。``SPARKRISE_INSTANCE_ID`` 由部署注入，缺省退回主机名:pid。"""
    import os

    instance = os.environ.get("SPARKRISE_INSTANCE_ID")
    if instance:
        return f"{instance}:{socket.gethostname()}:{os.getpid()}"
    return f"{socket.gethostname()}:{os.getpid()}"


def _trace_id(envelope: Any) -> str:
    return str(getattr(envelope, "trace_id", None) or getattr(envelope, "task_id", "") or "-")


async def handle_run_dispatch(
    session: AsyncSession, envelope: Any, ctx: Any = None
) -> dict[str, Any]:
    """``sr.run.dispatch.<module>`` 的处理器：领取 run 并交给执行器。

    ## 至少一次投递 → 这里必须幂等

    Outbox 是「至少一次」语义（投递成功但 mark_sent 前崩溃会重投）。
    重复投递的第二条会在 :meth:`acquire_lease` 上拿到 0 行受影响
    （run 已是 ``running``）——那是**正常**，直接返回 ``claimed=False``，
    不能抛异常（抛了 Celery 会记一条假失败）。
    """
    module = str(envelope.owner.value)
    run_id = getattr(envelope, "run_id", None)
    tenant_id = getattr(envelope.scope, "tenant_id", None)
    if not run_id:
        raise ValidationError(
            message="run 派发信封必须带 run_id（否则无法领取任何 run）",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if not tenant_id:
        raise ValidationError(
            message="run 派发信封必须带 scope.tenant_id",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    payload = RunDispatchPayload.model_validate(envelope.payload or {})
    runs = WorkflowRunRepository(module)
    run = await runs.get(session, tenant_id=tenant_id, run_id=run_id)
    if run is None:
        raise NotFoundError(message=f"run 不存在：{run_id}")

    try:
        lease = await runs.acquire_lease(
            session,
            tenant_id=tenant_id,
            run_id=run_id,
            worker_id=_worker_id(),
            lease_seconds=RUN_LEASE_SECONDS,
        )
    except ConflictError:
        # 已被别的 worker 领走 / 还没到重试时间 / 状态已不是 queued
        log.info(
            "run 不可领取（重复投递或已被接管），跳过",
            extra=log_extra(
                event_name="run.dispatch.not_claimable",
                operation_id=run_id,
                safe_reason=f"status={run.get('status')}",
            ),
        )
        return {"run_id": run_id, "claimed": False, "reason": "not_claimable"}

    # 契约 `03` §4：run 状态变化要进事件流（SSE / 前端进度从这个流读）
    await WorkflowEventRepository(module).append(
        session,
        tenant_id=tenant_id,
        run_id=run_id,
        event_type="RunStateChanged",
        payload={
            "status": "running",
            "previous_status": "queued",
            "attempt_no": lease["attempt_no"],
            "run_type": run.get("run_type"),
        },
        aggregate_revision=max(int(run.get("aggregate_revision") or 1), 1),
        trace_id=_trace_id(envelope),
        attempt_no=lease["attempt_no"],
        workspace_id=run.get("workspace_id"),
        library_id=run.get("library_id"),
        business_node_id=run.get("business_node_id"),
    )
    attempt = await WorkflowAttemptRepository(module).begin(
        session,
        tenant_id=tenant_id,
        run_id=run_id,
        attempt_no=lease["attempt_no"],
        lease_epoch=lease["lease_epoch"],
        lease_token=lease["lease_token"],
        worker_id=_worker_id(),
        workspace_id=run.get("workspace_id"),
        library_id=run.get("library_id"),
        business_node_id=run.get("business_node_id"),
    )
    # 先提交「领到了」再执行：执行可能几分钟，期间别的进程（control 的租约回收、
    # 前端查进度）必须能看到 running/attempt，否则会被判成僵死任务重投。
    commit = getattr(session, "commit", None)
    if commit is not None:
        await commit()

    executor = _EXECUTORS.get((module, str(run.get("run_type"))))
    if executor is None:
        from sparkrise.common.observability.signals import run_no_executor

        run_no_executor()
        log.warning(
            "run 已领取但没有执行器（该 run_type 尚无人实现）",
            extra=log_extra(
                event_name="run.dispatch.no_executor",
                operation_id=run_id,
                safe_reason=str(run.get("run_type")),
            ),
        )
        return {
            "run_id": run_id,
            "claimed": True,
            "executed": False,
            "attempt_no": lease["attempt_no"],
            "reason": "no_executor",
        }

    attempts = WorkflowAttemptRepository(module)
    try:
        result = await executor(session, run, envelope, ctx, lease=lease)
    except Exception as exc:  # noqa: BLE001 - 必须先把 run 落成可重试再抛
        if run.get("run_type") == "asset.upload_verify":
            # Never commit half of a manifest/location CAS with the retry marker.
            await session.rollback()
        await _fail(
            session,
            module=module,
            tenant_id=tenant_id,
            run_id=run_id,
            lease=lease,
            attempt_id=str(attempt["attempt_id"]),
            error_code=_error_code(exc),
            run_type=str(run.get("run_type")),
        )
        raise

    await attempts.finish(
        session,
        tenant_id=tenant_id,
        attempt_id=str(attempt["attempt_id"]),
        status="succeeded",
    )
    return {
        "run_id": run_id,
        "claimed": True,
        "executed": True,
        "attempt_no": lease["attempt_no"],
        "result": result,
    }


def _error_code(exc: Exception) -> str:
    """失败码。**截断到 32 字符**（``error_code`` 列的宽度）。"""
    name = type(exc).__name__
    return name[:32]


async def _fail(
    session: AsyncSession,
    *,
    module: str,
    tenant_id: str,
    run_id: str,
    lease: dict[str, Any],
    attempt_id: str,
    error_code: str,
    run_type: str,
) -> None:
    """执行失败：attempt 落 failed，run 按契约进 ``retrying``/``dead``。

    ``retry_or_dead`` 到期**不会自己复活**（没人再投事件），所以这里同时用
    同样的延迟重投一条派发事件，把重试闭环补上；次数耗尽（``dead``）时不再重投。
    """
    await WorkflowAttemptRepository(module).finish(
        session,
        tenant_id=tenant_id,
        attempt_id=attempt_id,
        status="failed",
        error_code=error_code,
        safe_error=f"{error_code}（run_type={run_type}）",
    )
    runs = WorkflowRunRepository(module)
    outcome = await runs.retry_or_dead(
        session,
        tenant_id=tenant_id,
        run_id=run_id,
        lease_epoch=lease["lease_epoch"],
        error_code=error_code,
        delay_seconds=RETRY_DELAY_SECONDS,
    )
    if outcome["status"] == "retrying":
        await runs.enqueue_dispatch(
            session,
            tenant_id=tenant_id,
            run_id=run_id,
            previous_status="running",
            delay_seconds=RETRY_DELAY_SECONDS,
        )
    # **必须提交**：调用方随后会把异常抛给 Celery（任务失败是事实），
    # 失败任务的 session 不会再被提交——不在这里落库，「retrying + 重投事件」
    # 会随回滚一起消失，run 就停在 running 等租约过期（实测踩到过）。
    commit = getattr(session, "commit", None)
    if commit is not None:
        await commit()


__all__ = [
    "RETRY_DELAY_SECONDS",
    "RUN_LEASE_SECONDS",
    "RunDispatchPayload",
    "RunExecutor",
    "handle_run_dispatch",
    "register_run_executor",
    "registered_run_executors",
    "reset_run_executors",
]
