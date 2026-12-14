"""``CAP_PRODUCTION_GENERATE`` 的适配器（production 模块唯一实现）。

## 契约

```python
produced = await await_result(port(task_id=..., tenant_id=...,
                                   stage="generation", source_snapshot=..., payload=...))
step = StepResult.model_validate(produced)      # extra="forbid"
```

``StepResult`` = ``{"progress": 0..100, "settle": SettleInfo | None}``。
``SettleInfo`` 里的 ``actual_points`` / ``billing_command_id`` **是计费决策**，
不是模型能编的东西：点数由 ``PR-01`` 报价 + ``account`` 冻结，结算凭据由
计费链路生成。所以本适配器**永远不返回 settle**，只推进进度：

| 队列 | 谁推进 | 谁结算 |
| --- | --- | --- |
| ``production.generation``（本端口） | 本适配器 → ``progress=100`` | — |
| ``production.render``（``CAP_PRODUCTION_RENDER``，另一位同事） | 渲染端口 | 渲染端口末段 ``settle`` |

## 映射

| 模型输出 | 返回 |
| --- | --- |
| 合法 JSON，``shots`` 为非空对象数组 | ``{"progress": 100, "settle": None, "shots": [...]}`` |
| 合法 JSON，显式 ``error`` | **抛** ``ProviderResponseError`` |
| 缺 ``shots`` / 空数组 / 非 JSON | **抛** ``ProviderResponseError`` |

``shots`` 现在**随结果返回**（以前校验完就丢：任务标"生成完成"，库里却
没有分镜）。任务侧 ``StepResult.shots`` 会再校验形状，但**仍不落库**——
本仓没有分镜表（见 ``production/application/tasks.py:StepResult``）。

抛错而不返回 ``progress=0``：``progress=0`` 会被 ``advance_progress`` 当成
「推进了一步」，任务停在 ``generating`` 且没人知道发生了什么；抛错则走
``_handle`` 的失败分支——**退点 + 标 failed**，客户不会为失败付钱。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sparkrise.common.contracts.errors import ReasonCode, ValidationError
from sparkrise.common.external_ports import CAP_PRODUCTION_GENERATE
from sparkrise.common.providers.openai_compatible import (
    OpenAICompatibleClient,
    ProviderResponseError,
    build_client,
    extract_message_text,
    parse_json_object,
)
from sparkrise.common.providers.prompting import render_json_context

if TYPE_CHECKING:
    from sparkrise.common.config.settings import Settings

#: 与 ``production/application/tasks.py:TASK_NAME_GENERATION`` 一致
TASK_NAME = "sr.production.generation.batch"

#: 本端口只负责生成阶段；渲染阶段走 ``CAP_PRODUCTION_RENDER``
SUPPORTED_STAGE = "generation"

#: 生成阶段完成时的进度
DONE_PROGRESS = 100

SYSTEM_PROMPT = (
    "你是短视频分镜生成器。给定脚本与素材快照，产出可直接渲染的分镜。\n"
    "只输出一个 JSON 对象，不要解释或 Markdown。格式：\n"
    '{"shots": [{"index": 1, "duration_sec": 3.5, "visual": "…", '
    '"voiceover": "…", "asset_refs": ["…"]}], "total_duration_sec": 30}\n'
    "shots 至少 1 条；asset_refs 只能引用快照里出现过的素材，不要编造素材 ID。"
    '若快照不足以产出分镜，输出 {"error": "reason"}。'
)


class ProductionGenerationAdapter:
    """``CAP_PRODUCTION_GENERATE``：脚本 → 分镜（推进生成进度）。"""

    CAPABILITY = CAP_PRODUCTION_GENERATE

    def __init__(
        self,
        settings: Settings,
        *,
        client: OpenAICompatibleClient | None = None,
        transport: Any | None = None,
    ) -> None:
        self._client = client or build_client(
            settings,
            capability=CAP_PRODUCTION_GENERATE,
            task_name=TASK_NAME,
            transport=transport,
        )

    async def __call__(
        self,
        *,
        task_id: str,
        tenant_id: str,
        stage: str = SUPPORTED_STAGE,
        source_snapshot: Any = None,
        payload: dict[str, Any] | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        if stage != SUPPORTED_STAGE:
            # 防止有人把本端口当渲染端口注册：那会让渲染任务永远"生成完成"
            raise ValidationError(
                message=f"production.generate 不支持 stage={stage!r}",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        context = render_json_context(source_snapshot)
        response = await self._client.chat(
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": f"脚本与素材快照：\n{context}"},
            ]
        )
        return map_generation_output(extract_message_text(response))


def map_generation_output(content: str) -> dict[str, Any]:
    """模型文本 → ``StepResult`` 的字典形状（**不含 settle**）。"""
    data = parse_json_object(content)

    shots = data.get("shots")
    if isinstance(shots, list) and shots:
        if not all(isinstance(shot, dict) for shot in shots):
            raise ProviderResponseError("分镜条目必须是 JSON 对象数组")
        return {"progress": DONE_PROGRESS, "settle": None, "shots": list(shots)}

    if data.get("error"):
        # 模型明确表示输入不足：抛错 → 任务失败并退点（不能返回"半个进度"）
        raise ProviderResponseError("模型表示快照不足以产出分镜：拒绝标记生成完成")

    raise ProviderResponseError("模型输出缺少非空 shots：拒绝标记生成完成")


__all__ = [
    "DONE_PROGRESS",
    "ProductionGenerationAdapter",
    "SUPPORTED_STAGE",
    "SYSTEM_PROMPT",
    "TASK_NAME",
    "map_generation_output",
]
