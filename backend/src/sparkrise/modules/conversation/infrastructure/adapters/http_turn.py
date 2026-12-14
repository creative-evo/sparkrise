"""``conversation.turn`` 的 LLM 对话适配器（骨架：需模型网关）。

## 契约来自哪里（不是猜的）

调用点在 ``modules/conversation/application/tasks.py:100``：

```python
generated = await await_result(
    port(tenant_id=..., conversation_id=..., turn_id=...,
         context_message_ids=turn["context_message_ids"], payload=envelope.payload)
)
status = generated.get("status") or "succeeded"
message = TurnMessage.model_validate(generated["message"])
```

``TurnMessage``：``{role, content_text, citations}``，``content_text`` ≤ 200000。

## 要跑起来需要什么

| 配置 | 说明 |
| --- | --- |
| ``SPARKRISE_CONVERSATION_BASE_URL`` | OpenAI 兼容网关基址（自动拼 ``/chat/completions``） |
| ``SPARKRISE_CONVERSATION_API_KEY`` | 网关凭据；**不进日志** |
| ``SPARKRISE_CONVERSATION_MODEL`` | 模型名 |
| ``history_resolver``（注入） | ``context_message_ids → [{role, content}]`` |

## 为什么必须注入 ``history_resolver``

端口拿到的只有 ``context_message_ids``（`msg_xxx` 的 ID 数组），**没有正文**。
正文在 ``conversation_message`` 表里，而适配器不持有 Session（也不该持有：
`24` 的设计是 conversation-worker 不能自己拿模型 Key，模型调用走网关）。
没有 resolver 就**拼不出上下文**——此时若「就当没有历史」去问模型，
回答会凭空捏造上一轮的内容，用户看到的是一条自信的错答案。
所以这里是 :class:`PortNotConfiguredError`，不是空历史。

## 失败怎么表达

- 网关 5xx / 超时 → 抛 :class:`DependencyUnavailableError`：
  轮次保持 ``running``（``tasks.py`` 的 docstring 说明：不 finish 才是准确状态，
  标 failed 会让用户以为模型答错了）；
- 模型确实拒答（内容策略）→ 返回 ``{"status": "failed", "message": None}``，
  这是**业务结论**，不是依赖故障。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any
from urllib.parse import urljoin

import httpx

from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ReasonCode,
)
from sparkrise.common.external_ports import CAP_CONVERSATION_TURN, PortNotConfiguredError
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("conversation.adapters.turn")

TASK_NAME_TURN = "sr.conversation.turn.interactive"

#: ``context_message_ids -> [{"role": ..., "content": ...}]``
HistoryResolver = Callable[[Sequence[str]], Awaitable[list[dict[str, str]]]]

#: 系统提示：限定回答范围（项目里对话是「内容创作助手」，不是通用闲聊）
DEFAULT_SYSTEM_PROMPT = (
    "你是 SparkRise 的内容创作助手。只根据给定上下文回答，"
    "缺少依据时明确说明「上下文不足」，不要编造数据或链接。"
)

#: 单轮回答的字符上限（与 ``TurnMessage.content_text`` 的 200000 对齐，留余量）
MAX_REPLY_CHARS = 100_000


class HttpConversationTurnAdapter:
    """调 OpenAI 兼容 ``/chat/completions`` 生成一轮回答。

    :raises PortNotConfiguredError: 缺 base_url / api_key / model
    """

    def __init__(
        self,
        settings: Settings,
        *,
        history_resolver: HistoryResolver | None = None,
        client: httpx.AsyncClient | None = None,
        system_prompt: str | None = None,
    ) -> None:
        base_url = (settings.conversation_base_url or "").strip()
        api_key = _secret(settings.conversation_api_key)
        model = (settings.conversation_model or "").strip()
        if not base_url or not api_key or not model:
            raise PortNotConfiguredError(CAP_CONVERSATION_TURN, task_name=TASK_NAME_TURN)
        self._base_url = base_url.rstrip("/") + "/"
        self._api_key = api_key
        self._model = model
        self._timeout = float(settings.adapter_http_timeout_seconds)
        self._resolver = history_resolver
        self._client = client
        self._system_prompt = system_prompt or DEFAULT_SYSTEM_PROMPT

    async def __call__(
        self,
        *,
        tenant_id: str,
        conversation_id: str,
        turn_id: str,
        context_message_ids: Sequence[str] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self._resolver is None:
            raise PortNotConfiguredError(CAP_CONVERSATION_TURN, task_name=TASK_NAME_TURN)

        history = await self._resolver(list(context_message_ids or []))
        messages = [{"role": "system", "content": self._system_prompt}]
        messages += [
            {"role": str(m.get("role") or "user"), "content": str(m.get("content") or "")}
            for m in history
            if str(m.get("content") or "").strip()
        ]
        if len(messages) == 1:
            # 一条有效历史都没有：没有用户问题时「生成回答」没有意义
            raise DependencyUnavailableError(
                message="对话上下文为空（context_message_ids 全部查不到正文）",
                reason=ReasonCode.POLICY_MISSING,
            )

        payload_out = await self._post(messages)
        reply = self._extract(payload_out)
        log.info(
            "对话轮次生成完成",
            extra=log_extra(
                event_name="conversation.turn.generated",
                operation_id=turn_id,
                safe_reason=f"chars={len(reply)}",
            ),
        )
        return {
            "status": "succeeded",
            "message": {"role": "assistant", "content_text": reply, "citations": None},
        }

    async def _post(self, messages: list[dict[str, str]]) -> Any:
        client = self._client or httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout), follow_redirects=False
        )
        owns = self._client is None
        try:
            response = await client.post(
                urljoin(self._base_url, "chat/completions"),
                headers={"Authorization": f"Bearer {self._api_key}"},
                json={"model": self._model, "messages": messages, "stream": False},
            )
        except httpx.HTTPError as exc:
            raise DependencyUnavailableError(
                message=f"模型网关不可用（{type(exc).__name__}）",
                reason=ReasonCode.DEPENDENCY_TIMEOUT,
            ) from exc
        finally:
            if owns:
                await client.aclose()

        if response.status_code >= 400:
            raise DependencyUnavailableError(
                message=f"模型网关返回 {response.status_code}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        try:
            return response.json()
        except ValueError as exc:
            raise DependencyUnavailableError(
                message="模型网关返回的不是 JSON",
                reason=ReasonCode.VALIDATION_FAILED,
            ) from exc

    @staticmethod
    def _extract(payload: Any) -> str:
        if not isinstance(payload, dict):
            raise DependencyUnavailableError(
                message="模型网关返回结构不合法", reason=ReasonCode.VALIDATION_FAILED
            )
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise DependencyUnavailableError(
                message="模型网关返回没有 choices", reason=ReasonCode.VALIDATION_FAILED
            )
        first = choices[0] if isinstance(choices[0], dict) else {}
        message = first.get("message") or {}
        text = message.get("content") if isinstance(message, dict) else None
        reply = str(text or "").strip()
        if not reply:
            # 空回答：不写一条空 assistant 消息（用户会以为「点了没反应」）
            raise DependencyUnavailableError(
                message="模型返回空回答（拒绝写入空消息）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        return reply[:MAX_REPLY_CHARS]


def _secret(value: Any) -> str:
    if value is None:
        return ""
    getter = getattr(value, "get_secret_value", None)
    return str(getter() if getter is not None else value).strip()


__all__ = ["HttpConversationTurnAdapter", "HistoryResolver", "TASK_NAME_TURN"]
