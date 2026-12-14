"""plan 的 run 执行器：把「领到的 run」交给已有的 ``handle_plan``。

## 为什么需要这一层

``common/run_dispatch.handle_run_dispatch`` 只做**与模块无关**的契约动作
（领租约、记 attempt、写 RunStateChanged / attempt）；「``plan.generate``
这个 run 具体要干什么」只有本模块知道。

本模块已有的业务入口是 ``application/tasks.py::handle_plan``，载荷是
``{"plan_id": ...}``；run 派发事件带的是 ``run_id``。两者之间差**一次
run → 计划的解析**：

```
run_id → plan_plan.workflow_run_id → plan_id → handle_plan
```

``workflow_run_id`` 是 ``PL-02`` 建 run 的**同一事务**里写死的
（``UPDATE plan_plan SET workflow_run_id = :rid ... AND status <> 'generating'``），
所以这个解析是确定的一对一，不是猜。

## 为什么要给一个「最小信封」

依赖方向 **runtime → modules**，模块不许反向 import runtime（``AGENTS.md``，
架构测试 ``TestRuntimeIndependence``）。``handle_*`` 只用到信封的
``scope`` 与 ``payload`` 两个字段，所以这里给一个最小替身，而不是把
``TaskEnvelopeV3`` 拉进模块层（与 ``production/application/run_executor.py``
同一做法）。

## 登记了两条 run_type

| run_type | 执行器 | 收尾条件 |
| --- | --- | --- |
| ``plan.generate`` | ``execute_plan_generate_run`` | 计划进 ``ready``/``confirmed`` |
| ``plan.export`` | ``execute_export_run`` | 产物落对象存储 + asset 记录 ``completed`` |

``plan.export`` 以前被**显式延后**（理由：导出产物归 asset 域、本仓没有
消费 ``plan.export.requested`` 的 asset 侧处理器）。延后的后果是
`PL-08` 的 202 之后 run 永远停在 ``queued``/``running``、客户端拿到的
``record_id`` 永远 ``pending``——「受理即静默丢失」。现在导出动作落在
**本模块的执行器**里（生成字节 → 落对象存储），登记的权威动作仍归 asset
域，通过 ``ExportRecordPort`` 完成，所以归属边界没有被打破。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sparkrise.common.config.settings import get_settings
from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    NotFoundError,
    ReasonCode,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.storage import (
    EXPORT_FILE_BUCKET,
    ObjectStoragePort,
    build_object_key,
    build_object_storage,
)
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.plan.application.export_render import render_export
from sparkrise.modules.plan.application.ports.export_records import ExportRecordPort
from sparkrise.modules.plan.application.tasks import handle_plan
from sparkrise.modules.plan.infrastructure.persistence.repositories import (
    ContentItemRepository,
    PlanRepository,
)

log = get_logger("plan.run_executor")

#: 业务状态 → run 终态。**只列终态**：不在表里的状态一律「还没结束」
#: （run 保持 ``running``，等下一次派发接着推进），绝不在这里猜成功。
_STATUS_TO_RUN: dict[str, str] = {
    "ready": "succeeded",
    # 用户已确认的计划说明生成早已完成（重复投递走到这条）：
    # run 已经没有可推进的步骤，必须收尾而不是继续 running。
    "confirmed": "succeeded",
    "failed": "failed",
}


@dataclass(frozen=True, slots=True)
class _InnerEnvelope:
    """``handle_*`` 需要的最小信封（``scope`` + ``payload``）。"""

    scope: Any
    payload: dict[str, Any]


async def _plan_id_for_run(session: Any, *, tenant_id: str, run_id: str) -> str:
    plan = await PlanRepository().get_by_run_id(
        session, tenant_id=tenant_id, run_id=run_id
    )
    if plan is None:
        raise NotFoundError(message=f"run {run_id} 对应的计划不存在")
    return str(plan["plan_id"])


async def _finish_if_done(
    session: Any,
    *,
    tenant_id: str,
    run_id: str,
    lease: dict[str, Any],
    result: dict[str, Any],
) -> dict[str, Any]:
    """业务到终态时把 run 一起收尾（``running → succeeded/failed``）。

    计划还在 ``generating`` 时**不收尾**：run 继续 ``running``，等重投/下一段
    接着推进——「plan 状态没变，run 却 succeeded」会让前端把一份空日历
    显示成已完成。
    """
    status = str(result.get("status") or "")
    target = _STATUS_TO_RUN.get(status)
    if target is None:
        return result
    # **不编造错误码**：`03` 的错误码表里没有 plan 专属的「生成失败」码，
    # 处理器对「已终态」的重复投递也只回 status 不带原因。此时留空，
    # 失败原因以 ``plan_plan.error_code``（业务真值）为准，不在这里猜一个。
    error_code = result.get("error_code")
    await WorkflowRunRepository("plan").finish(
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
        extra=log_extra(event_name=f"plan.run.{target}", operation_id=run_id),
    )
    return {**result, "run_status": target}


async def execute_plan_generate_run(
    session: Any,
    run: dict[str, Any],
    envelope: Any,
    ctx: Any = None,
    *,
    lease: dict[str, Any],
) -> dict[str, Any]:
    """``plan.generate``：生成日历内容项 + 剧本版本，再推进计划状态。"""
    tenant_id = str(run["tenant_id"])
    run_id = str(run["run_id"])
    plan_id = await _plan_id_for_run(session, tenant_id=tenant_id, run_id=run_id)
    result = await handle_plan(
        session, _InnerEnvelope(scope=envelope.scope, payload={"plan_id": plan_id})
    )
    return await _finish_if_done(
        session, tenant_id=tenant_id, run_id=run_id, lease=lease, result=result
    )


# ---------------------------------------------------------------------------
# plan.export
# ---------------------------------------------------------------------------

#: 对象存储注入点（与 ``production.application.tasks.set_storage_factory`` 同构）。
#: 单测注入 ``InMemoryObjectStorage``；生产缺省按 settings 构造。
_STORAGE_FACTORY: Any = None
_STORAGE: ObjectStoragePort | None = None
_STORAGE_RESOLVED = False


def set_storage_factory(factory: Any) -> None:
    """注入对象存储工厂（**测试用**，必须在 reset 之后调用）。"""
    global _STORAGE_FACTORY, _STORAGE, _STORAGE_RESOLVED
    _STORAGE_FACTORY = factory
    _STORAGE = None
    _STORAGE_RESOLVED = False


def reset_storage_factory() -> None:
    global _STORAGE_FACTORY, _STORAGE, _STORAGE_RESOLVED
    _STORAGE_FACTORY = None
    _STORAGE = None
    _STORAGE_RESOLVED = False


def _storage() -> ObjectStoragePort:
    """取对象存储。**拿不到就显式失败**（导出必须真产出文件）。

    与 ``production`` 的分镜落库不同：那里「存储抖动不判任务失败」因为模型
    调用已经花了钱；导出的全部价值就是那个文件，没有存储等于没导出——
    静默成功会让用户拿到一条 ``completed`` 但打不开的记录。
    """
    global _STORAGE, _STORAGE_RESOLVED
    if _STORAGE_RESOLVED and _STORAGE is not None:
        return _STORAGE
    _STORAGE_RESOLVED = True
    if _STORAGE_FACTORY is not None:
        _STORAGE = _STORAGE_FACTORY()
    else:
        _STORAGE = build_object_storage(get_settings())
    if _STORAGE is None:
        raise DependencyUnavailableError(
            message="对象存储不可用：导出无法产出文件（不写假产物）",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )
    return _STORAGE


class ExportPortMissing(DependencyUnavailableError):
    """worker 没有装配跨模块端口 → 导出记录无法登记。

    单独一个类只为让日志/测试能点名这条依赖；语义仍是 503
    ``DEPENDENCY_TIMEOUT``（进程装配问题，不是业务拒绝）。
    """

    def __init__(self) -> None:
        super().__init__(
            message=(
                "导出端口未装配：worker 启动须调用 runtime.tasks.set_ports_factory，"
                "否则产物无法登记为 asset 导出记录"
            ),
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )


async def execute_export_run(
    session: Any,
    run: dict[str, Any],
    envelope: Any,
    ctx: Any = None,
    *,
    lease: dict[str, Any],
) -> dict[str, Any]:
    """``plan.export``：渲染 → 落对象存储 → 由 asset 登记并完成导出记录。

    ## 记录是怎么找到的

    ``{module}_workflow_run`` **没有业务载荷列**（DB-03：只有 ``input_hash``
    与 ``input_ref``），所以计划/格式/记录都从导出记录本身读回：
    ``command_id`` 在两边是同一个幂等键，``find_by_command_id`` 命中
    ``uk (tenant_id, command_id)``。这也顺带保证「导出的是**当时冻结的**
    版本」——记录里的 ``source_snapshot`` 是建记录时写死的。

    ## 五步各自失败意味着什么

    | 步骤 | 失败原因 | 结果 |
    | --- | --- | --- |
    | 找导出记录 | 记录不存在/别租户 | 抛异常 → ``retry_or_dead``（试尽 ``dead``） |
    | 读计划 | 计划被删/不存在 | 同上（**不导出别人的计划**） |
    | 渲染 | 该格式还没有渲染器 | 同上（**不产出空文件**） |
    | 写对象存储 | 存储不可用 | 同上（**不标 completed**） |
    | asset 登记 | 记录状态/外键异常 | 同上 |
    | 收尾 run | 租约过期 | 抛 ``ConflictError``（陈旧 worker 不许覆盖别人的结果） |

    本函数**不吞任何异常**：``common/run_dispatch.handle_run_dispatch``
    统一把异常转成 attempt ``failed`` + ``retry_or_dead``，并重投派发事件。
    在这里 try/except 成 ``succeeded`` 就是「受理即成功」的假象。

    ## 幂等

    重复投递不会二次渲染：``handle_run_dispatch`` 用 ``acquire_lease`` 做 CAS，
    第二个事件拿到 ``not_claimable`` 直接返回。即使两个执行器并发跑到
    ``complete``，asset 侧 ``mark_completed`` 也是 CAS（`UE-export-01`）。
    """
    tenant_id = str(run["tenant_id"])
    run_id = str(run["run_id"])
    command_id = str(run.get("command_id") or "")
    if not command_id:
        raise NotFoundError(
            message=f"导出 run {run_id} 没有 command_id，无法定位导出记录"
        )

    port = _export_port(ctx)
    record = await port.find_by_command_id(
        tenant_id=tenant_id, command_id=command_id
    )
    if record is None:
        raise NotFoundError(
            message=(
                f"导出 run {run_id} 找不到对应的导出记录"
                f"（command_id={command_id}）；不产出无人认领的文件"
            )
        )

    source = dict(record.source_snapshot or {})
    plan_id = str(source.get("plan_id") or "")
    export_format = (
        record.formats[0]
        if record.formats
        else str(source.get("export_format") or "")
    )
    if not plan_id or not export_format:
        raise NotFoundError(
            message=(
                f"导出记录 {record.record_id} 的 source_snapshot 不完整"
                f"（plan_id={plan_id!r}, export_format={export_format!r}）"
            )
        )

    plan = await PlanRepository().get(session, tenant_id=tenant_id, plan_id=plan_id)
    if plan is None or plan["deleted_at"] is not None:
        raise NotFoundError(message=f"计划 {plan_id} 不存在，无法导出")

    items = await ContentItemRepository().list_by_plan(
        session, tenant_id=tenant_id, plan_id=plan_id
    )
    title = f"营销计划导出 · {plan_id}"
    body, content_type, ext = render_export(
        export_format=export_format,
        plan=plan,
        items=items,
        title=title,
    )

    storage = _storage()
    object_key = build_object_key(
        bucket=EXPORT_FILE_BUCKET, tenant_id=tenant_id, ext=ext
    )
    await storage.put_object(
        bucket=EXPORT_FILE_BUCKET,
        object_key=object_key,
        body=body,
        content_type=content_type,
    )
    size_bytes = len(body)
    log.info(
        "导出文件已写入对象存储",
        extra=log_extra(
            event_name="plan.export.stored",
            operation_id=run_id,
            safe_reason=f"{ext},{size_bytes}",
        ),
    )

    await port.complete(
        tenant_id=tenant_id,
        record_id=record.record_id,
        file_key=object_key,
        size_bytes=size_bytes,
        mime=content_type,
    )

    await WorkflowRunRepository("plan").finish(
        session,
        tenant_id=tenant_id,
        run_id=run_id,
        lease_epoch=int(lease["lease_epoch"]),
        status="succeeded",
        from_status="running",
        # ``result_ref`` 是「已提交产物的受控引用」——导出文件的对象键正好是它
        result_ref=object_key,
    )
    log.info(
        "导出 run 已收尾",
        extra=log_extra(event_name="plan.run.succeeded", operation_id=run_id),
    )
    return {
        "status": "succeeded",
        "run_status": "succeeded",
        "record_id": record.record_id,
        "object_key": object_key,
        "size_bytes": size_bytes,
        "export_format": export_format,
    }


def _export_port(ctx: Any) -> ExportRecordPort:
    """取 asset 的导出记录端口。**未装配就 503**，不静默跳过。

    静默跳过的后果很具体：文件写进了对象存储，但没有任何 ``asset_export_record``
    指向它——用户拿到的 ``record_id`` 永远是 ``pending``，而对象桶里多出一个
    没人认领的文件（永远不会被 retention 清掉）。
    """
    ports = getattr(ctx, "ports", None)
    port = getattr(ports, "export_records", None)
    if port is None:
        raise ExportPortMissing()
    return port


__all__ = [
    "ExportPortMissing",
    "execute_export_run",
    "execute_plan_generate_run",
    "reset_storage_factory",
    "set_storage_factory",
]
