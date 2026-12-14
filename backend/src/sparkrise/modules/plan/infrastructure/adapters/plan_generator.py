"""``CAP_PLAN_GENERATE`` 的适配器（plan 模块唯一实现）。

## 契约

任务侧（``plan/application/tasks.py``）：

```python
generated = await await_result(port(plan_id=..., tenant_id=...,
                                    input_snapshot=..., payload=...))
result = PlanResult.model_validate(generated)   # extra="forbid"
```

``PlanResult`` = ``{"status", "error_code", "items"}``。``items`` 是**内容项本身**
（排期/标题/脚本/分镜）——任务侧拿它去写 ``plan_content_item`` +
``plan_script_revision``（UE-port-22 缺口 3）：

| 模型输出 | 映射 |
| --- | --- |
| 合法 JSON，``items`` 为非空数组且每条可归一 | ``{"status": "ready", "error_code": None, "items": [...]}`` |
| 合法 JSON，显式 ``error``/``error_code`` 字段 | ``{"status": "failed", "error_code": "E2001"}`` |
| ``items`` 里**任一条**缺日期/标题/脚本 | **抛** ``ProviderResponseError`` |
| 缺 ``items``（模型跑题/空数组） | **抛** ``ProviderResponseError`` |
| 不是 JSON | **抛** ``ProviderResponseError`` |

「模型没给出计划」绝不能映射成 ``ready``：那会把 ``plan`` 推到生成完成、
前端拿到一个空计划——**假成功**。同理也不能把「解析失败」映射成
``failed`` + 业务码：那是把「我方解析 bug」伪装成「用户输入不足」，
运维和用户都会被误导。所以解析失败一律抛，让任务重试/报错。

### 为什么「有条目但缺脚本」也抛，而不是只丢那一条

丢掉坏条目 = 用户看到「生成成功，日历少了三条」，且没有任何报错。
抛错让任务失败可见（celery 失败 + 日志），代价是一次重试；
**少给内容是静默的数据损失，报错是可见的失败**——后者可以修，前者查不到。

> 边界：适配器只负责**归一**成 ``PlanItem`` 的形状，真正的落库在
> ``application/tasks.py``（那里才拿得到 plan 行的 workspace/library/node
> 与事务边界）。
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Any

from sparkrise.common.external_ports import CAP_PLAN_GENERATE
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

#: 与 ``plan/application/tasks.py:TASK_NAME_PLAN`` 一致（测试断言，不 import application）
TASK_NAME = "sr.plan.plan.batch"

#: 模型没给出可用计划时的业务码：``E2001 PLAN_INCOMPLETE``（`03` §210）
ERROR_PLAN_INCOMPLETE = "E2001"

SYSTEM_PROMPT = (
    "你是短视频内容策划。给定计划输入快照（品牌、目标、日历范围、素材线索），"
    "产出一份可执行的内容计划，并为每条内容写好可直接开拍的脚本与分镜。\n"
    "只输出一个 JSON 对象，不要任何解释或 Markdown。格式：\n"
    '{"items": [{"schedule_date": "YYYY-MM-DD", '
    '"content_type": "video|image|article|audio|live|other", '
    '"title": "…", "script": "完整口播/文案脚本（非空）", '
    '"storyboard": [{"shot": 1, "visual": "…", "voiceover": "…"}], '
    '"angle": "…", "platform": "…"}], "notes": "…"}\n'
    "items 至少 1 条；播期必须落在快照给出的日历范围内；"
    "script 不能为空，storyboard 至少 1 个镜头。如果输入不足以产出任何条目，"
    '输出 {"error": "human_readable_reason"}，不要编造数据。'
)

#: 模型可能给的 ``content_type``/``format`` 别名 → DDL 受控枚举
#: （``plan_content_item.content_type``：video/image/article/audio/live/other）
_CONTENT_TYPE_ALIASES: dict[str, str] = {
    "video": "video",
    "short_video": "video",
    "image": "image",
    "image_text": "image",
    "images": "image",
    "article": "article",
    "text": "article",
    "audio": "audio",
    "voice": "audio",
    "live": "live",
    "livestream": "live",
    "other": "other",
}

#: 模型可能给的其他键名（兼容旧 prompt 的 ``scheduled_date``）
_DATE_KEYS = ("schedule_date", "scheduled_date", "date")
_SCRIPT_KEYS = ("script", "script_text", "content", "copy")
_BOARD_KEYS = ("storyboard", "shots", "scenes")


class PlanGeneratorAdapter:
    """``CAP_PLAN_GENERATE``：把计划输入快照交给模型，产出结构化计划。"""

    CAPABILITY = CAP_PLAN_GENERATE

    def __init__(
        self,
        settings: Settings,
        *,
        client: OpenAICompatibleClient | None = None,
        transport: Any | None = None,
    ) -> None:
        self._client = client or build_client(
            settings,
            capability=CAP_PLAN_GENERATE,
            task_name=TASK_NAME,
            transport=transport,
        )

    async def __call__(
        self,
        *,
        plan_id: str,
        tenant_id: str,
        input_snapshot: Any,
        payload: dict[str, Any] | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        context = render_json_context(input_snapshot)
        response = await self._client.chat(
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": f"计划输入快照：\n{context}"},
            ]
        )
        return map_plan_output(extract_message_text(response))


def _first(item: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = item.get(key)
        if value not in (None, ""):
            return value
    return None


def _normalize_item(item: Any, index: int) -> dict[str, Any]:
    """模型条目 → ``PlanItem`` 的字典形状。缺关键字段直接抛。"""
    if not isinstance(item, dict):
        raise ProviderResponseError(f"计划条目 [{index}] 不是 JSON 对象")

    schedule_date = _first(item, _DATE_KEYS)
    if not isinstance(schedule_date, str) or not schedule_date.strip():
        raise ProviderResponseError(f"计划条目 [{index}] 缺少 schedule_date")
    try:
        # 只取日期部分（模型常写 ISO 带时刻），并在这里就拒非法日期：
        # 让错误落在"模型输出不合规"，而不是下游 Pydantic 的堆栈里
        parsed_date = date.fromisoformat(schedule_date.strip()[:10])
    except ValueError as exc:
        raise ProviderResponseError(
            f"计划条目 [{index}] 的 schedule_date 不是合法日期：{schedule_date!r}"
        ) from exc

    title = item.get("title")
    if not isinstance(title, str) or not title.strip():
        raise ProviderResponseError(f"计划条目 [{index}] 缺少 title")

    script = _first(item, _SCRIPT_KEYS)
    if not isinstance(script, str) or not script.strip():
        # 没有脚本的内容项在详情页是空的、生产也跑不了：宁可不落库
        raise ProviderResponseError(f"计划条目 [{index}] 缺少非空 script")

    raw_board = _first(item, _BOARD_KEYS)
    if raw_board is None:
        storyboard: list[dict[str, Any]] = []
    elif isinstance(raw_board, list) and all(isinstance(s, dict) for s in raw_board):
        storyboard = list(raw_board)
    else:
        raise ProviderResponseError(
            f"计划条目 [{index}] 的 storyboard 必须是对象数组"
        )

    raw_type = item.get("content_type") or item.get("format") or "other"
    content_type = _CONTENT_TYPE_ALIASES.get(
        str(raw_type).strip().lower(), "other"
    )

    return {
        "schedule_date": parsed_date.isoformat(),
        "content_type": content_type,
        "title": title.strip()[:255],
        "script": script,
        "storyboard": storyboard,
    }


def map_plan_output(content: str) -> dict[str, Any]:
    """模型文本 → ``PlanResult`` 的字典形状（``status``/``error_code``/``items``）。

    单独拆成函数，便于单测直接喂「畸形模型输出」而不用起 HTTP。
    """
    data = parse_json_object(content)

    items = data.get("items")
    if isinstance(items, list) and items:
        return {
            "status": "ready",
            "error_code": None,
            "items": [_normalize_item(item, i) for i, item in enumerate(items)],
        }

    error = data.get("error") or data.get("error_code")
    if isinstance(error, str) and error.strip():
        # 模型明确说「输入不足」→ 这是**可判定**的业务失败，不是解析错误
        return {"status": "failed", "error_code": ERROR_PLAN_INCOMPLETE}

    raise ProviderResponseError(
        "模型输出既没有非空 items，也没有 error：拒绝把空计划标记为生成成功"
    )


__all__ = [
    "ERROR_PLAN_INCOMPLETE",
    "PlanGeneratorAdapter",
    "SYSTEM_PROMPT",
    "TASK_NAME",
    "map_plan_output",
]
