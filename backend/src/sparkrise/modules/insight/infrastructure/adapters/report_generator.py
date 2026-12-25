"""``CAP_INSIGHT_REPORT`` 的适配器（insight 模块唯一实现）。

## 契约（没有 Pydantic 模型，只有断言）

```python
result = await await_result(port(report_type=..., target_id=...,
                                 data_snapshot=..., payload=...))
if not isinstance(result, dict) or not result.get("conclusion"):   # 任务侧
    raise ValidationError("报告生成结果缺少 conclusion：拒绝写入空结论")
```

也就是说：**返回值必须是 dict，且 ``conclusion`` 非空**。随后
``ReportRepository.complete`` 还要求：

| 键 | 约束 |
| --- | --- |
| ``conclusion`` | 非空字符串（写进 ``insight_report.conclusion``） |
| ``evidence`` | ``list`` 或 ``None``（落 JSON 列，必须可序列化） |
| ``evidence_status`` | ``{"sufficient","insufficient","invalid","partial"}`` 之一 |

## 为什么 evidence_status 要按白名单校验

它是**前端与审计的判断依据**（「这份结论的证据够不够」）。模型若返回
``"enough"``、``"Sufficient"`` 这类自由文本，落库时会被仓储层
``ValidationError`` 拒——但那已经是「报告生成成功、回填失败」的半途状态。
所以在适配器里先校验：**非法值直接抛**，让任务失败并可重试，
不把一个非法枚举写进库。

## 为什么 conclusion 空就抛，而不是返回空串

任务侧已经拦了空结论；这里再拦一次是**为了错误信息准确**：
``"模型返回空 conclusion"`` 比 ``"报告生成结果缺少 conclusion"``
更接近事实，能直接指向「模型这次没说人话」而不是「端口坏了」。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sparkrise.common.external_ports import CAP_INSIGHT_REPORT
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

#: 与 ``insight/application/tasks.py:TASK_NAME_REPORT`` 一致
TASK_NAME = "sr.insight.report.batch"

#: 与 ``insight/.../repositories.py:EVIDENCE_STATUS`` 一致（测试断言）
EVIDENCE_STATUS: frozenset[str] = frozenset(
    {"sufficient", "insufficient", "invalid", "partial"}
)

#: 模型没给 evidence_status 时的默认值（与 ``ReportRepository.complete`` 一致）：
#: **不得默认 sufficient**（缺省/非法一律 insufficient）。
DEFAULT_EVIDENCE_STATUS = "insufficient"

SYSTEM_PROMPT = (
    "你是短视频运营数据分析师。给定报表的数据快照，写一条有依据的结论。\n"
    "只输出一个 JSON 对象，不要解释或 Markdown。格式：\n"
    '{"conclusion": "…", "evidence": [{"metric": "…", "value": "…", '
    '"comparison": "…"}], "evidence_status": "sufficient|partial|insufficient"}\n'
    "conclusion 必须能被 evidence 里的数字支撑；数据不足时把 evidence_status "
    "标为 insufficient 并在 conclusion 里说明缺什么，不许编造指标。"
)

#: 仅用于 ``industry_benchmark`` 的附加指令（旧类型 prompt 前缀不变）。
#: 数字白名单复算在 worker 里做（不通过就判 invalid），这里先约束措辞与来源。
BENCHMARK_PROMPT_SUFFIX = (
    "\n本报告为行业对标快照：你只能解释快照里已给出的数字：不得出现快照之外的新数字；"
    "不得使用“行业排名/行业分位/领先同行 X%”等表述；"
    "样本标注为热门样本时只能称“热门样本参考”。"
)


class InsightReportAdapter:
    """``CAP_INSIGHT_REPORT``：数据快照 → 报告结论。"""

    CAPABILITY = CAP_INSIGHT_REPORT

    def __init__(
        self,
        settings: Settings,
        *,
        client: OpenAICompatibleClient | None = None,
        transport: Any | None = None,
    ) -> None:
        self._client = client or build_client(
            settings,
            capability=CAP_INSIGHT_REPORT,
            task_name=TASK_NAME,
            transport=transport,
        )

    async def __call__(
        self,
        *,
        report_type: str,
        target_id: str,
        data_snapshot: Any,
        payload: dict[str, Any] | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        context = render_json_context(data_snapshot)
        prompt = SYSTEM_PROMPT
        if report_type == "industry_benchmark":
            prompt = SYSTEM_PROMPT + BENCHMARK_PROMPT_SUFFIX
        response = await self._client.chat(
            [
                {"role": "system", "content": prompt},
                {
                    "role": "user",
                    "content": (
                        f"报告类型：{report_type}\n"
                        f"统计对象：{target_id}\n"
                        f"数据快照：\n{context}"
                    ),
                },
            ]
        )
        return map_report_output(extract_message_text(response))


def map_report_output(content: str) -> dict[str, Any]:
    """模型文本 → 报告结论字典（**只含 conclusion/evidence/evidence_status**）。"""
    data = parse_json_object(content)

    conclusion = data.get("conclusion")
    if not isinstance(conclusion, str) or not conclusion.strip():
        raise ProviderResponseError("模型返回的 conclusion 为空：拒绝写入空结论")

    evidence = data.get("evidence")
    if evidence is not None and not isinstance(evidence, list):
        raise ProviderResponseError("模型返回的 evidence 必须是数组或 null")

    status = data.get("evidence_status")
    if status is None:
        status = DEFAULT_EVIDENCE_STATUS
    if not isinstance(status, str) or status not in EVIDENCE_STATUS:
        raise ProviderResponseError(
            f"模型返回的 evidence_status 不在白名单 {sorted(EVIDENCE_STATUS)} 内"
        )

    return {
        "conclusion": conclusion.strip(),
        "evidence": evidence,
        "evidence_status": status,
    }


__all__ = [
    "BENCHMARK_PROMPT_SUFFIX",
    "DEFAULT_EVIDENCE_STATUS",
    "EVIDENCE_STATUS",
    "InsightReportAdapter",
    "SYSTEM_PROMPT",
    "TASK_NAME",
    "map_report_output",
]
