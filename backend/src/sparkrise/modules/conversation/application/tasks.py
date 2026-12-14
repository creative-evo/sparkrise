"""conversation 队列的业务处理器（``conversation.turn``）。

## 这一轮真正要落的三件事

```
1. 生成回答      → 需要外部（CAP_CONVERSATION_TURN）
2. 追加 assistant 消息 → 本仓可做（seq 从会话计数器原子分配）
3. 结束轮次      → 本仓可做，且**必须清 active_conversation_id**
```

第 3 步最容易漏：``conversation_conversation_turn`` 有
``uk (tenant, owner, active_conversation_id)``，轮次进行中占用这个"活跃槽"。
**结束时不置 NULL，该用户就永远发不出下一轮**——而且不会报错，
只表现为"点了发送没反应"。所以 ``finish`` 里那句
``"active_conversation_id": None`` 不是可选项。

## 当前准入限制（55 A）

统一原call/报价/预算及回源尚未接通，未生成轮次拒绝发起模型调用，
抛 PolicyNotConfiguredError 并保留原turn供对账。注册原始模型端口不能
绕过此限制；后续B包完成治理链和真实验收后再开放。
"""

from __future__ import annotations

import secrets
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.contracts.errors import NotFoundError, PolicyNotConfiguredError, ReasonCode, ValidationError
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.conversation.infrastructure.persistence.repositories import (
    ConversationMessageRepository,
    ConversationRepository,
    ConversationTurnRepository,
)

log = get_logger("conversation.tasks")

TASK_NAME_TURN = "sr.conversation.turn.interactive"

_TERMINAL = frozenset({"succeeded", "failed", "cancelled"})


class TurnMessage(BaseModel):
    """要追加的消息（默认 assistant 回答）。"""

    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant", "system", "tool"] = "assistant"
    content_text: str = Field(min_length=0, max_length=200_000)
    citations: list[dict[str, Any]] | None = None


class TurnPayload(BaseModel):
    """``conversation.turn`` 载荷。

    ``status`` / ``message`` 由 payload 给（上游已生成），
    否则走端口生成。
    """

    model_config = ConfigDict(extra="forbid")

    turn_id: str
    status: Literal["succeeded", "failed", "cancelled"] | None = None
    failure_code: str | None = Field(default=None, max_length=64)
    message: TurnMessage | None = None


def _new_message_id() -> str:
    return f"msg_{secrets.token_hex(12)}"


async def handle_turn(session: Any, envelope: Any) -> dict[str, Any]:
    """推进一轮对话：追加消息 → 结束轮次（释放活跃槽）。"""
    tenant_id = envelope.scope.tenant_id
    payload = TurnPayload.model_validate(envelope.payload)

    turn_repo = ConversationTurnRepository()
    turn = await turn_repo.get(session, tenant_id=tenant_id, turn_id=payload.turn_id)
    if turn is None:
        raise NotFoundError(message="对话轮次不存在")
    if str(turn["status"]) in _TERMINAL:
        return {"turn_id": payload.turn_id, "status": str(turn["status"]), "unchanged": True}

    status = payload.status
    message = payload.message
    if status is None:
        # A registered raw adapter is not an original-call/budget authorization.
        # Keep the turn for reconciliation; do not retry a paid call here (55 B).
        raise PolicyNotConfiguredError(
            message="对话统一AI执行链未开通，未发起模型调用",
            reason=ReasonCode.POLICY_MISSING,
        )

    if status not in _TERMINAL:
        raise ValidationError(
            message=f"非法轮次终态 {status}",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    appended: int | None = None
    if message is not None and status == "succeeded":
        conversation = await ConversationRepository().get(
            session, tenant_id=tenant_id, conversation_id=turn["conversation_id"]
        )
        if conversation is None:
            raise NotFoundError(message="会话不存在")
        seq = await ConversationRepository().alloc_message_seq(
            session, tenant_id=tenant_id, conversation_id=turn["conversation_id"]
        )
        await ConversationMessageRepository().append(
            session,
            tenant_id=tenant_id,
            conversation_id=turn["conversation_id"],
            turn_id=payload.turn_id,
            message_id=_new_message_id(),
            seq=seq,
            role=message.role,
            content_text=message.content_text,
            owner_account_id=conversation["owner_account_id"],
            workspace_id=conversation["workspace_id"],
            library_id=conversation["library_id"],
            business_node_id=conversation["business_node_id"],
            citations=message.citations,
        )
        appended = seq

    # **关键**：finish 会清 active_conversation_id，释放"一人一轮"的槽
    await turn_repo.finish(
        session,
        tenant_id=tenant_id,
        turn_id=payload.turn_id,
        status=status,
        expected_revision=int(turn["revision"]),
        failure_code=payload.failure_code,
    )

    log.info(
        "对话轮次结束",
        extra=log_extra(event_name="conversation.turn.finished", operation_id=payload.turn_id),
    )
    return {"turn_id": payload.turn_id, "status": status, "message_seq": appended}


__all__ = ["TASK_NAME_TURN", "TurnPayload", "TurnMessage", "handle_turn"]
