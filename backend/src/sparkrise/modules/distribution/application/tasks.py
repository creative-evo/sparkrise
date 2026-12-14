"""distribution 队列的业务处理器（``distribution.publish``）。

## 发布是「不可撤销」的动作，所以状态机是最严的

```
queued ──mark_publishing──► publishing ──set_outcome──► published / failed
                                │
                                └─ outcome_state=unknown（超时/网络断）
                                   本地失败，平台可能已发出去 → **禁止重发**
```

两件不能混的事：

| 字段 | 谁看 | 含义 |
| --- | --- | --- |
| ``status`` | 本系统状态机 | 流程走到哪一步 |
| ``outcome_state`` | 对账/客服 | 平台侧**真实**结果 |

``status=failed`` + ``outcome_state=unknown`` 是最容易被误处理的状态：
它表示「我们不确定平台有没有发出去」。此时重试会造成**同一内容发两次**，
平台上删不掉。所以代码里 unknown 一律映射为 ``status=failed``，
让 ``confirm_outcome``（查平台或人工核对）成为唯一出路。

## 没有外部实现时**不动库**

调用端口之前先判端口是否存在：不可撤销动作的执行者缺席时，
正确的做法是**什么都不做**并把错误抛出去，而不是先把状态推到 publishing
再失败——那会让对账看到一个"正在发布"的僵尸任务。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.contracts.errors import ConflictError, NotFoundError
from sparkrise.common.external_ports import (
    CAP_DISTRIBUTION_PUBLISH,
    PortNotConfiguredError,
    await_result,
    get_port,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.distribution.infrastructure.persistence.repositories import (
    PublishTaskRepository,
)

log = get_logger("distribution.tasks")

TASK_NAME_PUBLISH = "sr.distribution.publish.integration"

#: 终态（重复投递直接返回）
_TERMINAL = frozenset({"published", "failed", "cancelled"})

#: ``outcome_state`` → ``status``（单向映射，见模块注释）
_OUTCOME_TO_STATUS: dict[str, str] = {
    "confirmed": "published",
    "failed": "failed",
    "rejected": "failed",
    "unknown": "failed",
}


class PublishOutcome(BaseModel):
    """平台侧结果。``unknown`` 表示"不知道发没发出去"。"""

    model_config = ConfigDict(extra="forbid")

    outcome_state: Literal["unknown", "confirmed", "failed", "rejected"]
    external_publish_id: str | None = Field(default=None, max_length=191)
    published_url: str | None = Field(default=None, max_length=1024)
    error_code: str | None = Field(default=None, max_length=512)


class PublishPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    publish_id: str
    outcome: PublishOutcome | None = None


async def handle_publish(session: Any, envelope: Any) -> dict[str, Any]:
    """发布一次（幂等：已终态直接返回）。"""
    tenant_id = envelope.scope.tenant_id
    payload = PublishPayload.model_validate(envelope.payload)

    repo = PublishTaskRepository()
    task = await repo.get(session, tenant_id=tenant_id, publish_id=payload.publish_id)
    if task is None:
        raise NotFoundError(message="发布任务不存在")
    if str(task["status"]) in _TERMINAL:
        return {
            "publish_id": payload.publish_id,
            "status": str(task["status"]),
            "outcome_state": str(task["outcome_state"]),
            "unchanged": True,
        }

    outcome = payload.outcome
    port = None
    if outcome is None:
        # **先判端口**：不可撤销动作不能"先置 publishing 再说"
        port = get_port(CAP_DISTRIBUTION_PUBLISH)
        if port is None:
            raise PortNotConfiguredError(CAP_DISTRIBUTION_PUBLISH, task_name=TASK_NAME_PUBLISH)

    revision = int(task["revision"])
    run_version = int(task["last_run_version"])

    if str(task["status"]) == "queued":
        await repo.mark_publishing(
            session,
            tenant_id=tenant_id,
            publish_id=payload.publish_id,
            expected_revision=revision,
            expected_run_version=run_version,
        )
        revision += 1
    elif str(task["status"]) != "publishing":
        raise ConflictError(message=f"任务状态 {task['status']} 不允许发布")

    if outcome is None:
        produced = await await_result(
            port(
                publish_id=payload.publish_id,
                tenant_id=tenant_id,
                platform=task["platform"],
                platform_account_id=task["platform_account_id"],
                artifact_id=task["artifact_id"],
                title=task.get("title"),
                source_snapshot=task.get("source_snapshot"),
                payload=envelope.payload,
            )
        )
        outcome = PublishOutcome.model_validate(produced)

    status = _OUTCOME_TO_STATUS[outcome.outcome_state]
    if outcome.outcome_state == "unknown":
        # 只记状态不改 conclusion：确认由 confirm_outcome 完成（单向收敛）
        log.warning(
            "发布结果未知（禁止重发，需确认）",
            extra=log_extra(
                event_name="distribution.publish.unknown",
                operation_id=payload.publish_id,
            ),
        )

    await repo.set_outcome(
        session,
        tenant_id=tenant_id,
        publish_id=payload.publish_id,
        expected_revision=revision,
        expected_run_version=run_version,
        outcome_state=outcome.outcome_state,
        status=status,
        external_publish_id=outcome.external_publish_id,
        published_url=outcome.published_url,
        error_code=outcome.error_code,
    )

    log.info(
        "发布结果已记录",
        extra=log_extra(event_name="distribution.publish.outcome", operation_id=payload.publish_id),
    )
    return {
        "publish_id": payload.publish_id,
        "status": status,
        "outcome_state": outcome.outcome_state,
    }


__all__ = ["TASK_NAME_PUBLISH", "PublishPayload", "PublishOutcome", "handle_publish"]
