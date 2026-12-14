"""ai 队列的业务处理器（``ai.provider`` interactive / batch）。

## 这一队的边界（读之前先看这里）

一次模型调用的完整生命周期在 ``AiCallOrchestrator``：

```
begin_call（报价 + 冻结额度 + 建调用行）  ← 调用方服务（同步，已有）
        ↓  worker 外呼
finish_call（终态 + 费用分录 + 结算 + Outbox）
```

**worker 这一格只做两件事**：

1. 真正外呼（``CAP_AI_PROVIDER``）
2. 写终态并**清 ``active_parent_slot``**（``ProviderCallRepository.complete``）

### 为什么不在这里重建冻结句柄去调 ``finish_call``

``finish_call`` 需要一个完整的 ``CallHandle``（``budget_account_id``/
``reserved_amount``/``pricing`` 等），这些只有 ``begin_call`` 的返回值里有。
worker 端若靠查库重建：

- 调用方没冻结额度（免费调用/内部调用）时查不到预算账户 → ``finish_call``
  直接 ``NotFoundError``，于是**终态永远写不进去、槽位永远不清**；
- 重建出来的 ``reserved_amount`` 可能是旧值，结算会把账户 ``reserved`` 扣成负数。

所以结算与 Outbox 留给持有句柄的调用方；worker 只保证
「外呼有结果 → 终态落库 → 槽位释放」。这是一条**已知边界**，
不是"假装做完了"：``complete`` 写的是真实终态，槽位是真的释放了。

### 没有外部实现时

不写任何状态（``pending``/``running`` 保持），抛
:class:`PortNotConfiguredError`——因为外呼没发生，
写 ``failed`` 会让调用方以为供应商出错，写 ``succeeded`` 更荒谬。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from sparkrise.common.contracts.errors import ConflictError, NotFoundError
from sparkrise.common.external_ports import (
    CAP_AI_PROVIDER,
    PortNotConfiguredError,
    await_result,
    get_port,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.ai.infrastructure.persistence.repositories import (
    ProviderCallRepository,
)

log = get_logger("ai.tasks")

TASK_NAME_PROVIDER_INTERACTIVE = "sr.ai.provider.interactive"
TASK_NAME_PROVIDER_BATCH = "sr.ai.provider.batch"

#: 已终结（重复投递直接返回）
_TERMINAL = frozenset({"succeeded", "failed", "timeout", "cancelled"})


class ProviderOutcome(BaseModel):
    """外呼结果。``usage`` 是 token 用量（原样记，不解读）。"""

    model_config = ConfigDict(extra="forbid")

    status: Literal["succeeded", "failed", "timeout", "cancelled"]
    usage: dict[str, Any] | None = None
    estimated_cost: Decimal | None = Field(default=None, ge=0)
    actual_cost: Decimal | None = Field(default=None, ge=0)
    result_ref: str | None = Field(default=None, max_length=1024)
    external_task_id: str | None = Field(default=None, max_length=191)


class ProviderPayload(BaseModel):
    """``ai.provider`` 的任务载荷。

    ## 为什么载荷里必须能装 prompt（UE-port-22 缺口 1）

    ``ai_provider_call`` 只存 ``request_hash``，**不存请求体**；端口签名里
    也只有 ``call_id`` / ``model_version_id`` 这类标识。也就是说 worker
    无法从库里重建这一次请求——prompt 只能随载荷下传。

    以前这里 ``extra="forbid"`` 且只声明了 ``call_id``/``outcome``，
    于是适配器拿到的载荷里永远没有正文，只能抛
    ``ValidationError("载荷缺 prompt")``：**配好 key 也跑不通**。

    现在开放两个通道（二选一）：

    | 字段 | 用途 |
    | --- | --- |
    | ``messages`` | 直接透传 OpenAI 兼容 messages（多轮/多模态/工具调用） |
    | ``prompt`` | 纯文本，适配器包成单条 ``user`` 消息 |

    **仍然 ``extra="forbid"``**：放开会让拼错的字段（``promt``）静默通过、
    然后在适配器里报一个毫无线索的"缺 prompt"。两者都缺时适配器照样抛错
    （见 ``infrastructure/adapters/provider_call.py``），行为不变。

    > 边界：本仓**没有任何生产代码派发** ``sr.ai.provider.*``
    > （``AiCallOrchestrator.begin_call`` 只返回租约，没有对应的 Outbox 目的地），
    > 所以这里补的是"载荷装得下"，不是"链路已通"。
    """

    model_config = ConfigDict(extra="forbid")

    call_id: str
    outcome: ProviderOutcome | None = None

    #: OpenAI 兼容 messages（原样透传给供应商）
    messages: list[dict[str, Any]] | None = None
    #: 纯文本 prompt（适配器包成一条 ``user`` 消息）
    prompt: str | None = Field(default=None, max_length=200_000)

    @field_validator("messages")
    @classmethod
    def _check_messages(cls, value: list[dict[str, Any]] | None) -> Any:
        """空数组等于没给——拒绝，让"缺 prompt"在解析期就暴露。"""
        if value is None:
            return None
        if not value:
            raise ValueError("messages 不能是空数组；没有正文请留 null")
        for index, message in enumerate(value):
            if not isinstance(message, dict):
                raise ValueError(f"messages[{index}] 必须是对象")
            role = message.get("role")
            if not isinstance(role, str) or not role.strip():
                raise ValueError(f"messages[{index}] 缺少非空 role")
        return value

    @field_validator("prompt")
    @classmethod
    def _check_prompt(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("prompt 不能是空白串；没有正文请留 null")
        return value


async def _handle(
    session: Any,
    envelope: Any,
    *,
    task_name: str,
    lane: str,
) -> dict[str, Any]:
    tenant_id = envelope.scope.tenant_id
    payload = ProviderPayload.model_validate(envelope.payload)

    repo = ProviderCallRepository()
    call = await repo.get(session, tenant_id=tenant_id, call_id=payload.call_id)
    if call is None:
        raise NotFoundError(message="供应商调用记录不存在")
    if str(call["status"]) in _TERMINAL:
        return {"call_id": payload.call_id, "status": str(call["status"]), "unchanged": True}
    if str(call["status"]) not in {"pending", "running"}:
        raise ConflictError(message=f"调用状态 {call['status']} 不允许结束")

    outcome = payload.outcome
    if outcome is None:
        port = get_port(CAP_AI_PROVIDER)
        if port is None:
            raise PortNotConfiguredError(CAP_AI_PROVIDER, task_name=task_name)
        produced = await await_result(
            port(
                call_id=payload.call_id,
                tenant_id=tenant_id,
                model_version_id=call["model_version_id"],
                prompt_version_id=call["prompt_version_id"],
                provider_code=call["provider_code"],
                provider_account_ref=call["provider_account_ref"],
                lane=lane,
                # 只传**已校验**的字段（messages / prompt / call_id），
                # 不把整个信封载荷原样丢给适配器：拼错的键在校验期就已被拒，
                # 适配器不会看到任何未声明字段。
                payload=payload.model_dump(mode="json", exclude_none=True),
            )
        )
        outcome = ProviderOutcome.model_validate(produced)

    # **关键**：complete 会清 active_parent_slot，父步骤才能重试
    await repo.complete(
        session,
        tenant_id=tenant_id,
        call_id=payload.call_id,
        expected_revision=int(call["revision"]),
        status=outcome.status,
        usage=outcome.usage,
        estimated_cost=outcome.estimated_cost,
        actual_cost=outcome.actual_cost,
        result_ref=outcome.result_ref,
        external_task_id=outcome.external_task_id,
    )

    log.info(
        "供应商调用结束",
        extra=log_extra(
            event_name="ai.call.completed",
            operation_id=payload.call_id,
            safe_reason=outcome.status,
        ),
    )
    return {
        "call_id": payload.call_id,
        "status": outcome.status,
        "slot_released": True,
    }


async def handle_provider_interactive(session: Any, envelope: Any) -> dict[str, Any]:
    """``ai.provider``（interactive lane）。"""
    return await _handle(
        session, envelope, task_name=TASK_NAME_PROVIDER_INTERACTIVE, lane="interactive"
    )


async def handle_provider_batch(session: Any, envelope: Any) -> dict[str, Any]:
    """``ai.provider``（batch lane）。"""
    return await _handle(session, envelope, task_name=TASK_NAME_PROVIDER_BATCH, lane="batch")


__all__ = [
    "TASK_NAME_PROVIDER_INTERACTIVE",
    "TASK_NAME_PROVIDER_BATCH",
    "ProviderPayload",
    "ProviderOutcome",
    "handle_provider_interactive",
    "handle_provider_batch",
]
