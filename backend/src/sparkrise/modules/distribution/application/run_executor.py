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

from sparkrise.common.contracts.errors import NotFoundError
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.distribution.application.tasks import handle_publish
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


__all__ = ["execute_publish_run"]
