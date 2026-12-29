"""distribution 的 run 执行器：把「领到的 run」交给已有的 ``handle_publish``。

## 为什么需要这一层

``common/run_dispatch.handle_run_dispatch`` 只做**与模块无关**的契约动作；
「``publish`` 这个 run 具体要干什么」只有本模块知道。

``DS-03`` **逐平台建 run**：每个平台一条 run + 一条发布任务，``workflow_run_id``
在**同一事务**里写死（NOT NULL），所以解析是确定的一对一：

```
run_id → distribution_publish_task.workflow_run_id → publish_id → handle_publish
```

## 收尾口径（**不把 unknown 当成功**

``handle_publish`` 的业务状态：

| 业务状态 | run |
| --- | --- |
| ``published``（``outcome_state=confirmed``） | ``succeeded`` |
| ``failed``（含 ``unknown``：发没发不出去都不知道） | ``failed`` |
| ``cancelled`` | ``cancelled`` |

``unknown`` 被 ``_OUTCOME_TO_STATUS`` 映射成 ``failed``，run 也落 ``failed``——
**宁可让运维看到失败去找回执，也不要显示成功**（外发动作不可撤销）。

## 失败码

一律取处理器给的 ``error_code``（``E5002`` 平台明确拒绝 / ``E5003`` 接口不可用
都由平台回执填）。处理器对「已终态」的重复投递不带原因，此时留空，
不在这层编造不属于本域的错误码。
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
from sparkrise.modules.distribution.application.publish_export import (
    render_publish_export,
)
from sparkrise.modules.distribution.application.tasks import handle_publish
from sparkrise.modules.distribution.infrastructure.adapters.media_loader import (
    build_media_loader,
)
from sparkrise.modules.distribution.infrastructure.persistence.repositories import (
    PublishTaskRepository,
)

log = get_logger("distribution.run_executor")

#: 业务状态 → run 终态（``handle_publish`` 的 ``status`` 只有这三个终态）。
_STATUS_TO_RUN: dict[str, str] = {
    "published": "succeeded",
    "failed": "failed",
    "cancelled": "cancelled",
}


@dataclass(frozen=True, slots=True)
class _InnerEnvelope:
    """``handle_*`` 需要的最小信封（``scope`` + ``payload``）。"""

    scope: Any
    payload: dict[str, Any]


async def execute_publish_run(
    session: Any,
    run: dict[str, Any],
    envelope: Any,
    ctx: Any = None,
    *,
    lease: dict[str, Any],
) -> dict[str, Any]:
    """``publish``：先判端口 → ``publishing`` → 外发 → 记结果。"""
    tenant_id = str(run["tenant_id"])
    run_id = str(run["run_id"])
    task = await PublishTaskRepository().get_by_run_id(
        session, tenant_id=tenant_id, run_id=run_id
    )
    if task is None:
        raise NotFoundError(message=f"run {run_id} 对应的发布任务不存在")

    result = await handle_publish(
        session,
        _InnerEnvelope(scope=envelope.scope, payload={"publish_id": str(task["publish_id"])}),
    )

    target = _STATUS_TO_RUN.get(str(result.get("status") or ""))
    if target is not None:
        error_code = result.get("error_code")
        await WorkflowRunRepository("distribution").finish(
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
            extra=log_extra(
                event_name=f"distribution.run.{target}", operation_id=run_id
            ),
        )
        result = {**result, "run_status": target}
    return result


# ---------------------------------------------------------------------------
# distribution.export（DS-06 落地：读媒体 → 渲染 → 落对象存储 → asset 登记）
# ---------------------------------------------------------------------------

#: 对象存储注入点（与 plan ``execute_export_run`` / production ``tasks`` 同构）。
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
    """取对象存储。**拿不到就显式失败**（导出的全部价值就是那个文件）。"""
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


def _export_port(ctx: Any) -> Any:
    """取 asset 的导出记录端口（``ctx.ports.export_records``）。未装配就 503。"""
    ports = getattr(ctx, "ports", None)
    port = getattr(ports, "export_records", None) if ports is not None else None
    if port is None:
        raise ExportPortMissing()
    return port


async def execute_export_run(
    session: Any,
    run: dict[str, Any],
    envelope: Any,
    ctx: Any = None,
    *,
    lease: dict[str, Any],
) -> dict[str, Any]:
    """``distribution.export``：读媒体 → 渲染 → 落对象存储 → asset 登记完成。

    ## 记录怎么找到

    导出记录在 asset 域（``asset_export_record``），``command_id`` 是两边同一个
    幂等键（DS-06 建记录时写死），``find_by_command_id`` 命中
    ``uk (tenant_id, command_id)``——顺带保证「导出的是建记录时冻结的版本」
    （记录里的 ``source_snapshot`` 是建记录时写死的）。

    ## 失败语义

    本函数**不吞异常**：读媒体失败 / 渲染失败 / 存储不可用 / asset 登记失败
    都抛，由 ``handle_run_dispatch`` 转 attempt failed + ``retry_or_dead``，
    run 落 ``dead`` 可 grep。不产出空文件、不标 completed（与 plan
    ``execute_export_run`` 同口径）。
    """
    tenant_id = str(run["tenant_id"])
    run_id = str(run["run_id"])
    command_id = str(run.get("command_id") or "")
    if not command_id:
        raise NotFoundError(
            message=f"导出 run {run_id} 没有 command_id，无法定位导出记录"
        )

    port = _export_port(ctx)
    record = await port.find_by_command_id(tenant_id=tenant_id, command_id=command_id)
    if record is None:
        raise NotFoundError(
            message=(
                f"导出 run {run_id} 找不到对应的导出记录"
                f"（command_id={command_id}）；不产出无人认领的文件"
            )
        )

    source = dict(record.source_snapshot or {})
    artifact_id = str(source.get("artifact_id") or "")
    artifact_revision = int(source.get("artifact_revision") or 1)
    export_format = (
        record.formats[0] if record.formats else str(source.get("export_format") or "")
    )
    if not artifact_id or not export_format:
        raise NotFoundError(
            message=(
                f"导出记录 {record.record_id} 的 source_snapshot 不完整"
                f"（artifact_id={artifact_id!r}, export_format={export_format!r}）"
            )
        )

    loader = build_media_loader(get_settings())
    bundle = await loader(
        artifact_id=artifact_id,
        artifact_revision=artifact_revision,
        source_snapshot=source,
        tenant_id=tenant_id,
    )
    body, content_type, ext = render_publish_export(
        export_format=export_format,
        video=bundle.get("video"),
        cover=bundle.get("cover"),
        caption=source.get("caption"),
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
        "发布素材包已写入对象存储",
        extra=log_extra(
            event_name="distribution.export.stored",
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

    await WorkflowRunRepository("distribution").finish(
        session,
        tenant_id=tenant_id,
        run_id=run_id,
        lease_epoch=int(lease["lease_epoch"]),
        status="succeeded",
        from_status="running",
        result_ref=object_key,
    )
    log.info(
        "导出 run 已收尾",
        extra=log_extra(event_name="distribution.run.succeeded", operation_id=run_id),
    )
    return {
        "status": "succeeded",
        "run_status": "succeeded",
        "record_id": record.record_id,
        "object_key": object_key,
        "size_bytes": size_bytes,
        "export_format": export_format,
    }


__all__ = [
    "ExportPortMissing",
    "execute_export_run",
    "execute_publish_run",
    "reset_storage_factory",
    "set_storage_factory",
]
