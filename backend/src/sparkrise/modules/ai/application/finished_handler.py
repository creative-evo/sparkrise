"""``ai.call.finished`` 的消费者（下行通知处理器）。

## 为什么需要这个文件

``AiCallOrchestrator.finish_call`` 在调用成功后往 outbox 写一条
``ai.call.finished``（常量 ``DESTINATION_CALL_FINISHED``，注释写明「调用完成后
通知下游模块做后续处理（asset 登记、production 推进等）」）。但：

1. 这个 destination 不在 13 个队列任务名里 → Celery 不认，消息被丢弃；
2. 也没有任何处理器认领它。

**换名字解决不了问题**（下游该做的事不会因为改名而消失，`orchestrator.py`
那句注释就是契约）。所以给它注册一个真任务名（宿主队列
``ai.provider.batch``，见 ``runtime/celery_app.EXTRA_TASK_SPECS``）+ 本处理器。

## 本处理器**不假装做业务**

现在没有真实的下游消费者：asset 登记、production 推进都还没接。所以这里只做
三件可验证的事：

| 步骤 | 做什么 | 为什么 |
| --- | --- | --- |
| 1 | 用 ``CallFinishedPayload``（``extra="forbid"``）校验载荷 | 载荷形状是契约，写歪了必须立刻可见 |
| 2 | 写 ``ai_inbox_receipt`` 回执（``(scope,source,consumer,event_id)`` 唯一） | 至少一次投递 → 恰好一次处理；重复投递不再重复通知下游 |
| 3 | 记 INFO 日志 ``ai.call.finished.received`` | 消息到没到，能在日志/指标里看见 |

**刻意不做的事**：不写 ``asset_*`` / ``production_*`` 任何一张表、不调端口。
「假装登记了素材」比「没登记」更糟——下游会以为已经有数据。

## TODO（明确欠账）

- 下游消费待接：调用成功 → asset 登记 / production 推进（需要各自的 typed port）
- **前置**：产端 ``begin_call`` / ``finish_call`` 当前**没有任何生产调用方**
  （台账 UE-port-24 / UE-port-26）；asset/production 的登记与推进已由各自
  run 执行器闭环，接线前必须先解决「一个 run 两个触发点」的双写问题
- 现在 ``downstream="todo"`` 是显式的：返回值与日志都带这个标记，
  不会让人误以为链路已经闭环
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.contracts.errors import ForbiddenError, ReasonCode
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.outbox import InboxRepository

log = get_logger("ai.call_finished")

#: 任务名（与 ``runtime/celery_app.EXTRA_TASK_SPECS`` 的键一致，测试断言）
TASK_NAME = "ai.call.finished"

#: 消费者名（写进 inbox 回执，用于「同一消费者只处理一次」）
CONSUMER_NAME = "ai.call.finished"

#: 来源服务（事件由 ai 自己产生→自己消费；跨模块后改这里）
SOURCE_SERVICE = "ai"

#: 结果状态（与 ``orchestrator.TERMINAL_STATUSES`` 同集合）
FinishedStatus = Literal["succeeded", "failed", "timeout", "cancelled"]


class CallFinishedPayload(BaseModel):
    """``ai.call.finished`` 的**业务载荷**契约（``extra="forbid"``）。

    这是 ``finish_call`` 写事件时构造、本处理器消费的同一个模型——
    **一个形状，两处引用**，改字段时两边一起编译期可见。

    ``actual_cost`` 是 ``Decimal`` 的字符串形式（JSON 里不放 float：
    金额用浮点会漂移，对账时差额永远查不出来）。
    """

    model_config = ConfigDict(extra="forbid")

    call_id: str = Field(min_length=1, max_length=150)
    tenant_id: str = Field(min_length=1, max_length=150)
    caller_service: str = Field(min_length=1, max_length=64)
    parent_run_id: str = Field(min_length=1, max_length=150)
    parent_step_key: str = Field(min_length=1, max_length=128)
    provider_code: str = Field(min_length=1, max_length=64)
    status: FinishedStatus
    actual_cost: str = Field(pattern=r"^\d+(\.\d+)?$")
    currency: str = Field(min_length=3, max_length=3)
    #: 结果对象键（模型输出落对象存储的 key）；没有就是 None
    result_ref: str | None = Field(default=None, max_length=1024)


async def handle_call_finished(session: Any, envelope: Any) -> dict[str, Any]:
    """消费一条「调用已结束」通知。

    ``envelope.payload`` 必须是 :class:`CallFinishedPayload` 的形状
    （由 ``dispatch.build_call_finished_envelope`` 生成）。
    """
    payload = CallFinishedPayload.model_validate(envelope.payload)

    if payload.tenant_id != envelope.scope.tenant_id:
        # 信封 scope 与载荷 tenant 不一致 = 有人伪造/串了租户，直接拒
        raise ForbiddenError(
            message="载荷 tenant 与信封 scope 不一致",
            reason=ReasonCode.AUTH_SCOPE_MISSING,
        )

    # ---- 幂等：同一事件的重复投递只处理一次 ----
    inbox = InboxRepository("ai")
    receipt = await inbox.begin(
        session,
        # 用信封的 task_id 当事件键：它由 call_id 稳定派生（重投不变），
        # 而 outbox 的 event_id 不在载荷里（也不该由载荷决定幂等）
        event_id=str(envelope.task_id),
        source_service=SOURCE_SERVICE,
        consumer_name=CONSUMER_NAME,
        payload=payload.model_dump(mode="json"),
        tenant_id=payload.tenant_id,
    )
    if not receipt["claimed"]:
        log.info(
            "重复的调用结束通知（已处理过，跳过）",
            extra=log_extra(
                event_name="ai.call.finished.duplicate",
                operation_id=payload.call_id,
            ),
        )
        return {
            "call_id": payload.call_id,
            "status": payload.status,
            "duplicate": True,
            "downstream": "todo",
        }

    # ---- TODO：下游消费（asset 登记 / production 推进）待接 ----
    # 前置：产端 begin_call/finish_call 无生产调用方（UE-port-24/26），
    # 且 asset/production 已有各自 run 执行器闭环——接线前先解决双写。
    # 现在**不写任何其它模块的表、不调端口**：假装登记比不登记更糟。
    log.info(
        "收到调用结束通知（下游消费待接）",
        extra=log_extra(
            event_name="ai.call.finished.received",
            operation_id=payload.call_id,
            safe_reason=payload.status,
        ),
    )

    await inbox.mark_processed(
        session, receipt_id=str(receipt["receipt_id"]), result_ref=None
    )
    return {
        "call_id": payload.call_id,
        "status": payload.status,
        "duplicate": False,
        "result_ref": payload.result_ref,
        "downstream": "todo",
    }


__all__ = [
    "CONSUMER_NAME",
    "CallFinishedPayload",
    "SOURCE_SERVICE",
    "TASK_NAME",
    "handle_call_finished",
]
