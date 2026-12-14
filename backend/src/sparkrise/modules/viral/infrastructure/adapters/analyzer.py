"""``CAP_VIRAL_ANALYZE`` 的适配器（viral 模块唯一实现）。

## 契约

```python
produced = await await_result(port(viral_id=..., tenant_id=...,
                                   source_url=..., source_key=..., payload=...))
result = ViralResult.model_validate(produced)   # extra="forbid"
```

``ViralResult``：

| 字段 | 约束 |
| --- | --- |
| ``structure`` | ``dict``，``min_length=1``（**空结构等于没拆**） |
| ``hooks`` | ``list[dict]``，默认 ``[]`` |
| ``degrades`` | ``list[dict]`` 或 ``None`` |

## 为什么必须要求「可读文本」

爆款拆解 = 抓取视频 + ASR + LLM 拆结构。本仓**没有抓取与 ASR 实现**
（``CAP_ASSET_TRANSCRIBE`` 是另一条链，且它需要素材对象）。所以：

- 载荷里带 ``transcript`` / ``description`` / ``text`` → 用文本拆结构（真实可用）
- 只给 ``source_url`` → **抛** ``ValidationError``，说明「需要带字幕/文案文本」

绝不拿一个 URL 让模型「凭标题猜结构」：那是**编造**，而 ``structure``
会原样写进 ``viral_viral_video`` 并被下游改编使用——错的结构比没有结构更糟。

> 已知边界：抓取/转写不在本端口内。要端到端可用，需要上游把
> transcript 放进任务载荷（或先跑 ``asset.transcribe``）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sparkrise.common.contracts.errors import ReasonCode, ValidationError
from sparkrise.common.external_ports import CAP_VIRAL_ANALYZE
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

#: 与 ``viral/application/tasks.py:TASK_NAME_VIRAL`` 一致
TASK_NAME = "sr.viral.viral.batch"

#: 载荷里可当作「可拆解文本」的键（按优先级）
TEXT_KEYS: tuple[str, ...] = ("transcript", "description", "text", "content")

SYSTEM_PROMPT = (
    "你是短视频爆款结构分析师。给定一条视频的字幕/文案文本，拆解它的爆款结构。\n"
    "只输出一个 JSON 对象，不要解释或 Markdown。格式：\n"
    '{"structure": {"hook": "…", "rhythm": "…", "turn": "…", "cta": "…", '
    '"narrative": "…"}, "hooks": [{"type": "…", "span": "…", "why": "…"}], '
    '"degrades": [{"type": "…", "note": "…"}]}\n'
    "structure 至少要有 hook 与 rhythm 两项，且必须来自给定文本；"
    "不要引入文本里没有出现的人物、数字或品牌。"
)


class ViralAnalyzeAdapter:
    """``CAP_VIRAL_ANALYZE``：字幕/文案 → 爆款结构。"""

    CAPABILITY = CAP_VIRAL_ANALYZE

    def __init__(
        self,
        settings: Settings,
        *,
        client: OpenAICompatibleClient | None = None,
        transport: Any | None = None,
    ) -> None:
        self._client = client or build_client(
            settings,
            capability=CAP_VIRAL_ANALYZE,
            task_name=TASK_NAME,
            transport=transport,
        )

    async def __call__(
        self,
        *,
        viral_id: str,
        tenant_id: str,
        source_url: str | None = None,
        source_key: str | None = None,
        payload: dict[str, Any] | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        text = _extract_text(payload)
        context = render_json_context(
            {"transcript_or_copy": text, "source_url": source_url}
        )
        response = await self._client.chat(
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": f"待拆解文本与来源：\n{context}"},
            ]
        )
        return map_viral_output(extract_message_text(response))


def _extract_text(payload: dict[str, Any] | None) -> str:
    data = payload if isinstance(payload, dict) else {}
    for key in TEXT_KEYS:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value
    raise ValidationError(
        message=(
            "爆款拆解载荷缺可读文本（transcript/description/text）："
            "本仓不做视频抓取与转写，只给 source_url 无法拆解"
        ),
        reason=ReasonCode.VALIDATION_FAILED,
    )


def map_viral_output(content: str) -> dict[str, Any]:
    """模型文本 → ``ViralResult`` 的字典形状。"""
    data = parse_json_object(content)

    structure = data.get("structure")
    if not isinstance(structure, dict) or not structure:
        raise ProviderResponseError("模型输出的 structure 为空：拒绝写入空结构")

    hooks = data.get("hooks", [])
    if not isinstance(hooks, list) or not all(
        isinstance(hook, dict) for hook in hooks
    ):
        raise ProviderResponseError("模型输出的 hooks 必须是对象数组")

    degrades = data.get("degrades")
    if degrades is not None and (
        not isinstance(degrades, list)
        or not all(isinstance(item, dict) for item in degrades)
    ):
        raise ProviderResponseError("模型输出的 degrades 必须是对象数组或 null")

    return {"structure": structure, "hooks": hooks, "degrades": degrades}


__all__ = [
    "SYSTEM_PROMPT",
    "TASK_NAME",
    "TEXT_KEYS",
    "ViralAnalyzeAdapter",
    "map_viral_output",
]
