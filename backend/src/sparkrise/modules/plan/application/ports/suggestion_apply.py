"""plan → 其它模块的 typed port：**应用 insight 建议**（`apply_suggestion`）。

依据：

- `03` §4：``apply_suggestion`` 归 plan（「不由 insight 写 plan 库」）。
- `31` §6：跨模块命令是本地 typed port；**当前授权先于幂等回执**，同键异 hash 拒绝。
- `31` §7.1：Inbox ``(source_service, event_id, consumer)`` 唯一且 payload_hash 一致；
  同 ID 异 hash 隔离，不宣称 exactly-once。
- `03` §2 line 110：「未确认不报已应用」——只有真的写了 plan 行才回 ``applied``。
- `AGENTS.md`：跨模块只走本地 typed port / 安全 DTO / Outbox-Inbox。

## 为什么 DTO 只带 ID / 版本 / 安全短句

``SuggestionApplyCommand`` 会跨模块（insight 路由预检、worker 执行器调用），
``SuggestionApplyReceipt`` 会进 Inbox ``result_ref`` 与 run 回执：
两者都不含建议正文、报告原文、手机号、SQL 或堆栈。

## 为什么 ``precheck_apply`` 成功也用 ``"applied"``

``outcome`` 的取值是冻结集合，其中**只有** ``applied`` / ``replayed`` 表示成功
（见 ``SUCCESS_OUTCOMES``）。预检是只读的：成功时 ``outcome="applied"`` 仅表示
「预检通过」，``plan_revision_after`` 与 ``applied_plan_id`` 保持 ``None``——
**调用方不得据此展示「已应用」**，也不要把它写进业务表。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Final, Literal, Protocol, runtime_checkable

#: 调用方（insight）在 Inbox 里的来源服务名
SOURCE_SERVICE: Final[str] = "insight"
#: 本消费者的稳定名称（`31` §7.1：consumer 是目标 Inbox 处理器键）
CONSUMER_NAME: Final[str] = "plan.suggestion.apply.v1"
#: 应用建议要求的当前写权（`03` §1.1 / `31` §149 IN-07）
REQUIRED_CAPABILITY: Final[str] = "plan_manage"

#: 允许应用建议的目标计划状态（`plan_plan.status`：不覆盖已确认/生成中/归档/失败）
APPLICABLE_PLAN_STATUS: frozenset[str] = frozenset({"draft", "ready"})

#: ``SuggestionApplyReceipt.outcome`` 的冻结取值
SUGGESTION_APPLY_OUTCOMES: frozenset[str] = frozenset(
    {
        "applied",
        "replayed",
        "plan_not_found",
        "plan_revision_conflict",
        "plan_state_conflict",
        "forbidden",
        "duplicate_conflict",
    }
)

#: 仅这两个 outcome 是成功（`precheck_apply` 成功也取 ``applied``，见模块说明）
SUCCESS_OUTCOMES: frozenset[str] = frozenset({"applied", "replayed"})

SuggestionApplyOutcome = Literal[
    "applied",
    "replayed",
    "plan_not_found",
    "plan_revision_conflict",
    "plan_state_conflict",
    "forbidden",
    "duplicate_conflict",
]


@dataclass(frozen=True)
class SuggestionApplyCommand:
    """一次「把建议应用到目标计划」的冻结命令（C6 按此构造）。"""

    tenant_id: str
    workspace_id: str
    library_id: str
    business_node_id: str
    actor_account_id: str
    suggestion_id: str
    suggestion_revision: int
    report_id: str | None
    report_revision: int
    source_report_hash: str | None
    target_plan_id: str
    target_plan_revision: int
    command_id: str
    run_id: str
    trace_id: str | None


@dataclass(frozen=True)
class SuggestionApplyReceipt:
    """安全回执（可进 Inbox ``result_ref`` / run 回执）。仅 ``applied/replayed`` 为成功。"""

    outcome: SuggestionApplyOutcome
    plan_id: str | None = None
    plan_revision_after: int | None = None
    applied_plan_id: str | None = None
    error_code: str | None = None
    detail: str = ""


def stable_event_id(command_id: str) -> str:
    """命令号 → Inbox ``event_id``（确定性、≤150 字符，只取决于 ``command_id``）。

    同一 ``command_id`` 的重投必须落到同一 ``event_id`` 上，Inbox 才能去重；
    超过列宽时用 sha256 截断保持确定性（不截前缀，避免两条长命令撞 ID）。
    """
    raw = f"suggestion-apply:{command_id}"
    if len(raw) <= 150:
        return raw
    return "suggestion-apply:" + hashlib.sha256(command_id.encode("utf-8")).hexdigest()


def canonical_payload(command: SuggestionApplyCommand) -> dict[str, Any]:
    """命令的规范载荷（决定 Inbox ``payload_hash`` 的稳定身份）。

    **不含 ``trace_id``**：追踪 ID 每次投递/重试都可能不同，纳入哈希会把
    「同一命令的重投」误判成异 hash 冲突。其余字段（含
    ``tenant_id/workspace_id/library_id``）都是命令身份的一部分：Inbox 去重键是
    租户级，换库/换空间的同 ``command_id`` 因此是**异 hash** → 冲突而非二次生效。
    """
    return {
        "tenant_id": command.tenant_id,
        "workspace_id": command.workspace_id,
        "library_id": command.library_id,
        "business_node_id": command.business_node_id,
        "actor_account_id": command.actor_account_id,
        "suggestion_id": command.suggestion_id,
        "suggestion_revision": command.suggestion_revision,
        "report_id": command.report_id,
        "report_revision": command.report_revision,
        "source_report_hash": command.source_report_hash,
        "target_plan_id": command.target_plan_id,
        "target_plan_revision": command.target_plan_revision,
        "command_id": command.command_id,
        "run_id": command.run_id,
    }


@runtime_checkable
class SuggestionApplyPort(Protocol):
    """plan 域发布的「应用建议」能力（IN-07 的唯一写入口）。"""

    async def precheck_apply(self, command: SuggestionApplyCommand) -> SuggestionApplyReceipt:
        """**只读**预检：目标 plan 可应用 + actor 当前有 ``plan_manage`` 且覆盖范围。

        plan 自开 UoW；经 ``AuthorizationPort`` 复核当前写权；不写任何表。
        成功时 ``outcome == "applied"`` 但 ``plan_revision_after is None``（见模块说明）。
        """
        ...

    async def apply_suggestion(self, command: SuggestionApplyCommand) -> SuggestionApplyReceipt:
        """**写**：当前写权 → Inbox 去重 → 锁 plan 行 → 复核 → 条件 UPDATE → 回执。

        plan 自开 UoW（不接收外部 Session）；被拒绝时不落业务行；
        同一 ``command_id``（**本租户内**，换库/换空间也算同键）重投：同 payload
        返回 ``replayed``（原回执），异 payload 返回 ``duplicate_conflict`` 且不覆盖。
        """
        ...


__all__ = [
    "APPLICABLE_PLAN_STATUS",
    "CONSUMER_NAME",
    "REQUIRED_CAPABILITY",
    "SOURCE_SERVICE",
    "SUCCESS_OUTCOMES",
    "SUGGESTION_APPLY_OUTCOMES",
    "SuggestionApplyCommand",
    "SuggestionApplyOutcome",
    "SuggestionApplyPort",
    "SuggestionApplyReceipt",
    "canonical_payload",
    "stable_event_id",
]
