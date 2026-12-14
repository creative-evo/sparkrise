"""``CAP_AI_PROVIDER`` 的适配器（ai 模块唯一实现）。

## 它做什么

把一次「供应商模型调用」翻译成 OpenAI 兼容的 ``/chat/completions`` 请求，
再把响应映射成 :class:`sparkrise.modules.ai.application.tasks.ProviderOutcome`：

```
worker → port(...)  →  本适配器  →  common.providers.OpenAICompatibleClient → httpx
                              ↓
                        {"status","usage","estimated_cost","actual_cost",
                         "result_ref","external_task_id"}
```

**返回值必须是 dict（或等价对象）且只含上面 6 个键**：任务侧用
``ProviderOutcome.model_validate(produced)`` 校验，而 ``ProviderOutcome`` 是
``extra="forbid"``——多一个键就 ``ValidationError``。所以这里手工构造
**恰好**这 6 个键，不 ``return response``（供应商原始响应有几十个字段）。

## 三个需要说清楚的地方

### 1. 消息从哪来

端口签名里只有 ``call_id / model_version_id / prompt_version_id / provider_code``
等**标识**，没有 prompt 正文，而 ``ai_provider_call`` 也不存请求体（只有
``request_hash``）——即：**worker 无法从库里重建这次请求**。

所以消息只能随任务载荷下传，本适配器接受两种形状：

| payload 键 | 用法 |
| --- | --- |
| ``messages`` | 直接透传（``[{"role","content"}]``） |
| ``prompt`` | 包成单条 ``user`` 消息 |

两者都没有 → 抛 ``ValidationError``（明确「载荷缺 prompt」），**不猜**、
不拿 ``prompt_version_id`` 去拼一个空消息发出去。

> 已知边界：``ai/application/tasks.py`` 的 ``ProviderPayload`` 是
> ``extra="forbid"`` 且只有 ``call_id``/``outcome`` 两个字段，因此**派发侧
> 需要先允许 ``messages`` 进入载荷**，这条链路才算端到端可用。这是契约层的
> 缺口（不是本适配器能补的），已在交付报告中单独列出。

### 2. 模型输出落到对象存储（`result_ref`）

``ai_provider_call.result_ref`` 列是有的（VARCHAR(1024)）；缺的是**服务端写**
能力——预签名只能给客户端用。``ObjectStoragePort.put_object`` 补上后：

```
模型响应 JSON → put_object(artifact, artifacts/{tenant}/ai/provider-calls/{call_id}.json)
              → result_ref = 该 key → ProviderOutcome.result_ref → ai_provider_call.result_ref
```

**写失败不判任务失败**（见 ``_persist_result``）：模型调用已经产生费用，
为一次存储抖动重跑模型就是重复计费。选择「``succeeded`` + ``result_ref=None``
+ warning」。

### 3. 失败不吞

超时/不可达/429/5xx/4xx/空内容一律**向上抛**（见 ``common.providers`` 的
错误映射），由任务层记失败。**不返回 ``status="failed"`` 蒙混**：那会写掉
一个终态、清掉父槽位，而调用方会以为「供应商明确失败」——实际可能是
我方网络抖动，重试本来能成。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from sparkrise.common.contracts.errors import ReasonCode, ValidationError
from sparkrise.common.external_ports import CAP_AI_PROVIDER
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.providers.openai_compatible import (
    OpenAICompatibleClient,
    build_client,
    extract_usage,
)
from sparkrise.common.storage import (
    InMemoryObjectStorage,
    ObjectStoragePort,
    assert_safe_id_segment,
    build_object_storage,
)

if TYPE_CHECKING:
    from sparkrise.common.config.settings import Settings

log = get_logger("ai.provider_call")

#: 与本能力对应的任务名（与 ``ai/application/tasks.py`` 常量保持一致，
#: 由 ``tests/unit/test_llm_provider_adapters.py`` 断言）。这里不 import
#: application 层：infrastructure **不应**依赖「谁在调我」。
TASK_NAMES: tuple[str, ...] = ("sr.ai.provider.interactive", "sr.ai.provider.batch")
TASK_NAME = TASK_NAMES[0]

#: ``ProviderOutcome`` 允许的键（``extra="forbid"``，多一个就校验失败）
_OUTCOME_KEYS = frozenset(
    {"status", "usage", "estimated_cost", "actual_cost", "result_ref", "external_task_id"}
)

#: ``external_task_id`` 列宽（``VARCHAR(191)``）
_MAX_EXTERNAL_ID = 191

#: 模型输出落到哪个桶（``artifact`` = 产物类，``result_ref`` 指向它）
RESULT_BUCKET = "artifact"

#: 结果对象的内容类型（在 ``ALLOWED_CONTENT_TYPES`` 白名单内）
RESULT_CONTENT_TYPE = "application/json"


def build_result_key(*, tenant_id: str, call_id: str) -> str:
    """模型输出的对象键：``artifacts/{tenant}/ai/provider-calls/{call_id}.json``。

    ## 三条约束

    1. **以桶前缀开头**（``artifacts/``）：``assert_owns_key`` 靠这个前缀
       校验归属，否则将来给它签下载地址会一律 403
    2. **第二段是 tenant**：归属可从 key 自身推导，不必查库
    3. **两段都做净化校验**：``call_id`` / ``tenant_id`` 虽来自受信上下文，
       一旦混进 ``/`` 或 ``..`` 就能写到别的租户目录（路径穿越）
    """
    safe_tenant = assert_safe_id_segment(tenant_id, field="tenant_id")
    safe_call = assert_safe_id_segment(call_id, field="call_id")
    return f"artifacts/{safe_tenant}/ai/provider-calls/{safe_call}.json"


class AiProviderAdapter:
    """``CAP_AI_PROVIDER``：通用供应商模型调用。"""

    CAPABILITY = CAP_AI_PROVIDER

    def __init__(
        self,
        settings: Settings,
        *,
        client: OpenAICompatibleClient | None = None,
        transport: Any | None = None,
        storage: ObjectStoragePort | None = None,
    ) -> None:
        self._settings = settings
        self._client = client or build_client(
            settings,
            capability=CAP_AI_PROVIDER,
            task_name=TASK_NAME,
            transport=transport,
        )
        # 显式注入（测试/装配层给真实实现）优先；否则首次成功时才按配置构造
        self._storage: ObjectStoragePort | None = storage
        self._storage_persistent: bool = storage is not None
        #: 判定为「没有可用持久存储」后置位，避免每次调用都重复告警
        self._storage_disabled: bool = False

    # ---------------- 端口入口 ----------------

    async def __call__(
        self,
        *,
        call_id: str,
        tenant_id: str,
        model_version_id: str,
        prompt_version_id: str | None,
        provider_code: str,
        provider_account_ref: str,
        lane: str,
        payload: dict[str, Any] | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        messages = self._messages(payload)
        response = await self._client.chat(messages)
        result_ref = await self._persist_result(
            tenant_id=tenant_id, call_id=call_id, response=response
        )
        outcome = {
            "status": "succeeded",
            "usage": extract_usage(response),
            # 费用由调用方（AiCallOrchestrator.finish_call）按定价结算，
            # 适配器不知道定价，**不编造金额**。
            "estimated_cost": None,
            "actual_cost": None,
            "result_ref": result_ref,
            "external_task_id": _external_task_id(response),
        }
        assert set(outcome) == _OUTCOME_KEYS  # 防将来加字段破坏 extra=forbid 契约
        return outcome

    # ---------------- 内部 ----------------

    async def _persist_result(
        self, *, tenant_id: str, call_id: str, response: dict[str, Any]
    ) -> str | None:
        """把模型输出写进对象存储，返回 ``result_ref``（失败返回 None）。

        ## 写失败为什么**不让任务失败**（UE-port-22 缺口 2 的选择）

        模型调用**已经产生费用**了。若因为存储抖动把任务判失败：

        - 重试 = 再调一次模型 = **重复计费**（客户为一次抖动付两次钱）
        - 不重试 = 任务 failed，但钱已经花了，账面上像"白跑"

        所以我选 **(b)**：调用仍记 ``succeeded``，``result_ref=None``，
        并记一条 warning（含 call_id）。代价是这次结果只在日志里有痕迹，
        但**不会二次收费**，也不会把"供应商成功"谎报成"失败"。

        这条边界写在交付报告里：要彻底消除它，需要对象存储的可用性
        高于模型调用，或者给 ``ai_provider_call`` 加内容列（DDL 变更）。

        ## 内存实现不写

        ``build_object_storage`` 在未配置密钥时回落 ``InMemoryObjectStorage``
        ——那是**进程内字典**，worker 重启即丢。把 key 写进 ``result_ref``
        等于给数据库塞一个指向"另一个进程的内存"的引用：查询时 404，
        而且没人知道为什么。所以这种情况下**宁可留空 + warning**。
        """
        storage = self._resolve_storage()
        if storage is None:
            return None

        try:
            key = build_result_key(tenant_id=tenant_id, call_id=call_id)
        except ValidationError as exc:
            # tenant/call id 含非法字符 → 不是我方能修的，留空并告警
            log.warning(
                "无法构造结果对象键（ID 含非法字符）",
                extra=log_extra(
                    event_name="ai.provider.result.key_invalid",
                    operation_id=call_id,
                    safe_reason=type(exc).__name__,
                ),
            )
            return None

        body = json.dumps(
            {
                "call_id": call_id,
                "model": self.model,
                "provider_code": None,  # 由调用方按需补齐；不在这里编造
                "response": response,
            },
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        ).encode("utf-8")

        try:
            await storage.put_object(
                bucket=RESULT_BUCKET,
                object_key=key,
                body=body,
                content_type=RESULT_CONTENT_TYPE,
            )
        except Exception as exc:  # noqa: BLE001 - 见方法 docstring 的取舍
            log.warning(
                "模型输出写入对象存储失败（result_ref 留空，不重跑模型调用）",
                extra=log_extra(
                    event_name="ai.provider.result.persist_failed",
                    operation_id=call_id,
                    error_type=type(exc).__name__,
                ),
            )
            return None
        return key

    def _resolve_storage(self) -> ObjectStoragePort | None:
        """取对象存储实现；**内存实现视为"没有可用存储"**（见 docstring）。

        判定为不可用后 ``_storage_disabled`` 置位：每次调用都打一条同样的
        warning 会淹没真正有用的日志。
        """
        if self._storage_disabled:
            return None
        if self._storage is None:
            try:
                self._storage = build_object_storage(self._settings)
                self._storage_persistent = not isinstance(
                    self._storage, InMemoryObjectStorage
                )
            except Exception as exc:  # noqa: BLE001 - 生产未配密钥会抛
                log.warning(
                    "对象存储未就绪，模型输出不入库",
                    extra=log_extra(
                        event_name="ai.provider.result.no_storage",
                        error_type=type(exc).__name__,
                    ),
                )
                self._storage = None
                self._storage_disabled = True
                return None
        if not self._storage_persistent:
            log.warning(
                "对象存储是内存实现（未配置密钥），模型输出不入库："
                "内存对象跨进程不可见，写进 result_ref 等于指向不存在的对象",
                extra=log_extra(event_name="ai.provider.result.memory_storage"),
            )
            self._storage_disabled = True
            return None
        return self._storage


    @staticmethod
    def _messages(payload: dict[str, Any] | None) -> list[dict[str, Any]]:
        data = payload if isinstance(payload, dict) else {}
        messages = data.get("messages")
        if isinstance(messages, list) and messages:
            return messages
        prompt = data.get("prompt")
        if isinstance(prompt, str) and prompt.strip():
            return [{"role": "user", "content": prompt}]
        raise ValidationError(
            message=(
                "供应商调用载荷缺 messages/prompt：worker 无法重建本次请求"
                "（ai_provider_call 不存请求体），拒绝发送空消息"
            ),
            reason=ReasonCode.VALIDATION_FAILED,
        )

    @property
    def model(self) -> str:
        """本次调用使用的模型（供日志/自检，**不含密钥**）。"""
        return self._client.model


def _external_task_id(response: dict[str, Any]) -> str | None:
    """供应商侧任务/响应 ID（仅供对账）。超长不入库（列宽 191）。"""
    value = response.get("id")
    if isinstance(value, str) and 0 < len(value) <= _MAX_EXTERNAL_ID:
        return value
    return None


__all__ = [
    "AiProviderAdapter",
    "RESULT_BUCKET",
    "RESULT_CONTENT_TYPE",
    "TASK_NAME",
    "TASK_NAMES",
    "build_result_key",
]
