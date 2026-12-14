"""提示词上下文渲染（**只做序列化与截断，不懂业务**）。

四个「生成类」能力（plan / production / viral / insight）都要把一份
快照（``input_snapshot`` / ``source_snapshot`` / ``data_snapshot``）塞进
prompt。这段逻辑若各写一遍，必然出现「某处忘了截断 → 一个超大快照把
token 打满」这类问题，所以集中一处。

## 为什么必须截断

LLM 端点是按 token 计费与限流的：一个没截断的 ``data_snapshot``
（例如把明细行全量塞进去）会让请求直接 413/400，而错误信息看起来像
「供应商拒绝」，排查方向完全错。截断时**明确标记被截断**，
让模型知道上下文不完整——比静默给出半截数据更安全。
"""

from __future__ import annotations

import json
from typing import Any, Final

#: 单个快照进 prompt 的字符上限（≈3k token，留足输出空间）
MAX_CONTEXT_CHARS: Final[int] = 12000

#: 截断标记（模型能读懂，且人能 grep 到）
TRUNCATION_MARK: Final[str] = "\n…（上下文超过 {limit} 字符已截断）"


def render_json_context(value: Any, *, max_chars: int = MAX_CONTEXT_CHARS) -> str:
    """把任意快照渲染成 JSON 文本（稳定键序、UTC 时间、超限截断）。

    - ``None`` → ``"{}"``（调用方据此判断「没有输入」，而不是让 prompt 里出现 "null"）
    - 非 JSON 类型（``datetime``/``Decimal``/ORM 行）→ ``str()`` 兜底，
      **不允许**因为序列化失败就把整段上下文丢掉
    """
    payload: Any = {} if value is None else value
    try:
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):  # pragma: no cover - default=str 已覆盖绝大多数
        text = json.dumps(str(payload), ensure_ascii=False)
    if len(text) > max_chars:
        return text[:max_chars] + TRUNCATION_MARK.format(limit=max_chars)
    return text


__all__ = ["MAX_CONTEXT_CHARS", "TRUNCATION_MARK", "render_json_context"]
