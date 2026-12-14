"""``ai.provider`` 任务的**派发信封**（UE-port-24）。

## 为什么需要这一层

一次模型调用的生命周期是：

```
begin_call（报价 + 冻结 + 建调用行）   ← 调用方服务 / HTTP
        ↓  ← **这里曾整段缺失**：没人把任务投出去
worker 外呼（sr.ai.provider.*）
        ↓
finish_call（终态 + 分录 + 结算 + Outbox）
```

本仓以前只写了「上下两端」，中间那一段（把 ``sr.ai.provider.*`` 投进 Celery）
**全仓零实现**：配好 key 也永远不会有人调用模型。本文件补的是「投什么」，
「怎么投」由 ``runtime/outbox_dispatch.py`` 的 ``CeleryTransport`` 负责。

## 三条硬约束

1. **信封就是 Celery 的 kwargs**：``OutboxDispatcher`` 把 outbox 行的
   ``payload`` 原样当 ``kwargs`` 传给 ``send_task``。worker 侧
   ``TaskEnvelopeV3(**kwargs)`` 是 ``extra="forbid"``，所以信封里
   **不能多一个字段**（多一个字段 = 任务收到就被拒）。
2. **``destination`` 必须是已注册的队列任务名**：``sr.ai.provider.interactive``
   / ``sr.ai.provider.batch``（见 ``runtime/celery_app.py`` 的
   ``QUEUE_REGISTRY``）。写错名字 Celery 不会报错，只会丢消息。
3. **prompt 必须在信封里**：``ai_provider_call`` 只存 ``request_hash``，
   worker 无法从库里重建请求（UE-port-22 缺口 1 的结论）。

本文件只造字典，**不 import runtime**（避免 application 反向依赖执行层）；
「信封能被 ``TaskEnvelopeV3`` 校验通过」由单测保证。
"""

from __future__ import annotations

import hashlib
from typing import Any

from sparkrise.common.contracts.errors import ReasonCode, ValidationError

#: lane → 已注册的队列任务名（与 ``runtime/celery_app.py`` 的 QUEUE_REGISTRY 一致）
DESTINATION_BY_LANE: dict[str, str] = {
    "interactive": "sr.ai.provider.interactive",
    "batch": "sr.ai.provider.batch",
}

#: 允许的 lane
PROVIDER_LANES: frozenset[str] = frozenset(DESTINATION_BY_LANE)

#: Outbox 事件类型（**请求**方向，与 finish_call 的 ``ai.call.succeeded`` 相对）
EVENT_CALL_REQUESTED = "ai.call.requested"

#: 信封的 schema 版本（``TaskEnvelopeV3`` 的默认值）
ENVELOPE_SCHEMA_VERSION = "task.v3"

#: ``task_id`` 需要 32 位十六进制（``TaskEnvelopeV3`` 校验）
_TASK_ID_LEN = 32


def destination_for_lane(lane: str) -> str:
    """lane → 队列任务名。**未知 lane 直接拒**（不能猜一个队列丢进去）。"""
    try:
        return DESTINATION_BY_LANE[lane]
    except KeyError:
        raise ValidationError(
            message=f"未知 lane {lane!r}；允许 {sorted(PROVIDER_LANES)}",
            reason=ReasonCode.VALIDATION_FAILED,
        ) from None


def extract_prompt(request_payload: dict[str, Any]) -> dict[str, Any]:
    """从 ``request_payload`` 取出 ``messages`` 或 ``prompt``（二者其一）。

    ## 为什么在派发前就校验

    适配器也会抛（``载荷缺 prompt``），但那是在**冻结了额度、投了消息、
    worker 跑起来之后**。在那之前拒绝，一分钱都不用冻。

    ## 为什么原样透传 ``messages``

    多轮/多模态/工具调用的形状由调用方决定，这一层只做「有没有」的检查，
    不重新拼装——拼装规则一旦分叉，两个地方就会不一致。
    """
    if not isinstance(request_payload, dict):
        raise ValidationError(
            message="request_payload 必须是对象",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    messages = request_payload.get("messages")
    if isinstance(messages, list) and messages:
        return {"messages": messages}
    prompt = request_payload.get("prompt")
    if isinstance(prompt, str) and prompt.strip():
        return {"prompt": prompt}
    raise ValidationError(
        message=(
            "request_payload 必须含非空 messages 或 prompt："
            "ai_provider_call 不存请求体，worker 无法重建这次调用"
        ),
        reason=ReasonCode.VALIDATION_FAILED,
    )


def derive_task_id(call_id: str) -> str:
    """由 ``call_id`` 派生稳定的 32 位 hex ``task_id``。

    **必须稳定**：同一次调用重复投递时 ``task_id`` 相同，日志/对账才能
    把多次投递串成一次业务意图（Celery 侧不据此去重，去重靠 handler 的
    终态短路）。
    """
    return hashlib.sha256(f"ai.provider:{call_id}".encode()).hexdigest()[:_TASK_ID_LEN]


def build_provider_task_envelope(
    *,
    tenant_id: str,
    call_id: str,
    lane: str,
    request_payload: dict[str, Any],
    run_id: str | None = None,
    step_id: str | None = None,
) -> dict[str, Any]:
    """构造 ``TaskEnvelopeV3`` 形状的信封（**恰好这些键，不多不少**）。"""
    destination_for_lane(lane)  # 未知 lane 在这里就抛，不留到投递时
    payload = {"call_id": call_id, **extract_prompt(request_payload)}
    envelope: dict[str, Any] = {
        "schema_version": ENVELOPE_SCHEMA_VERSION,
        "task_id": derive_task_id(call_id),
        "owner": "ai",
        "role": "provider",
        "lane": lane,
        "scope": {"tenant_id": tenant_id},
        "payload": payload,
    }
    if run_id:
        envelope["run_id"] = run_id
    if step_id:
        envelope["step_id"] = step_id
    return envelope


__all__ = [
    "DESTINATION_BY_LANE",
    "ENVELOPE_SCHEMA_VERSION",
    "EVENT_CALL_REQUESTED",
    "PROVIDER_LANES",
    "build_provider_task_envelope",
    "derive_task_id",
    "destination_for_lane",
    "extract_prompt",
]


# ---------------------------------------------------------------------------
# 下行通知：ai.call.finished
# ---------------------------------------------------------------------------

#: 下行通知的任务名（= outbox 的 destination）。**不是** 13 个队列任务名之一：
#: 它在 ``runtime/celery_app.EXTRA_TASK_SPECS`` 里复用 ``ai.provider.batch`` 队列。
DESTINATION_CALL_FINISHED = "ai.call.finished"


def build_call_finished_envelope(
    *,
    tenant_id: str,
    call_id: str,
    payload: Any,
    run_id: str | None = None,
    step_id: str | None = None,
) -> dict[str, Any]:
    """把 ``CallFinishedPayload`` 包成 ``TaskEnvelopeV3`` 形状的信封。

    ## 为什么不能直接把业务 dict 当 payload

    ``OutboxDispatcher`` 把 outbox 的 ``payload`` **原样当 Celery kwargs**，
    worker 侧 ``TaskEnvelopeV3(**kwargs)`` 是 ``extra="forbid"``：
    直接塞业务 dict 会在"缺 task_id/owner/role/lane + 多出业务字段"
    两头同时失败，消息一收到就被拒。

    ## owner/role/lane 只是校验用

    真正的任务名由 ``EXTRA_TASK_SPECS`` 单独指定（``ai.call.finished``），
    这里给 ``ai`` / ``call`` / ``batch`` 是为了过 ``TaskEnvelopeV3`` 的校验
    并在日志里能看出"这是 ai 模块的调用完成通知，走 batch 通道"。
    """
    return {
        "schema_version": ENVELOPE_SCHEMA_VERSION,
        "task_id": derive_task_id(f"finished:{call_id}"),
        "owner": "ai",
        "role": "call",
        "lane": "batch",
        "scope": {"tenant_id": tenant_id},
        "payload": payload.model_dump(mode="json"),
        **({"run_id": run_id} if run_id else {}),
        **({"step_id": step_id} if step_id else {}),
    }
