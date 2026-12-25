"""IN-07 应用建议 run 的积压观测（**只读**，仅本模块 ``insight_workflow_run``）。

`64` §3 R4「监测积压年龄」：应用建议的 run 如果长期停在
``queued`` / ``running`` / ``retrying``，说明 worker 没跟上或执行器卡住。
这里给一个可测试的只读快照（最老创建时长 + 积压数量）与安全日志入口。

边界：只查 insight 自己的 ``insight_workflow_run``，**不跨模块 SQL**；
返回/日志只含计数、时长与 run_id（不输出载荷、租户名、堆栈）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

from sparkrise.common.db import ensure_utc
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("insight.suggestion_apply.health")

#: 应用建议 run 的固定 run_type（与路由/执行器登记一致）
APPLY_RUN_TYPE = "insight.suggestion.apply"

#: 视为「积压中」的 run 状态（终态/死信不计）
APPLY_BACKLOG_STATUSES: tuple[str, ...] = ("queued", "running", "retrying")


@dataclass(frozen=True, slots=True)
class ApplyBacklogSnapshot:
    """积压快照：数量 + 最老一条的等待时长（无积压时 ``None``）。"""

    backlog_count: int
    oldest_age_seconds: float | None
    oldest_run_id: str | None


async def observe_suggestion_apply_backlog(
    session: Any,
    *,
    tenant_id: str | None = None,
    now: datetime | None = None,
) -> ApplyBacklogSnapshot:
    """统计 ``insight.suggestion.apply`` 的积压数量与最老创建时长。

    ``tenant_id=None`` 表示跨租户汇总（运维观测）；给定时只统计该租户。
    时间基准可注入（测试用固定时钟），实际 age 不会为负。
    """
    wheres = ["run_type = :rt", "status IN ('queued', 'running', 'retrying')"]
    params: dict[str, Any] = {"rt": APPLY_RUN_TYPE}
    if tenant_id is not None:
        wheres.append("tenant_id = :t")
        params["t"] = tenant_id
    row = (
        await session.execute(
            text(
                "SELECT COUNT(*) AS backlog_count, MIN(created_at) AS oldest_created_at"
                f"  FROM insight_workflow_run WHERE {' AND '.join(wheres)}"
            ),
            params,
        )
    ).mappings().first()
    count = int(row["backlog_count"] or 0) if row else 0
    if count == 0 or row is None or row["oldest_created_at"] is None:
        return ApplyBacklogSnapshot(
            backlog_count=count, oldest_age_seconds=None, oldest_run_id=None
        )

    oldest = (
        await session.execute(
            text(
                "SELECT run_id FROM insight_workflow_run"
                f" WHERE {' AND '.join(wheres)}"
                " ORDER BY created_at, run_id LIMIT 1"
            ),
            params,
        )
    ).scalar()
    reference = now or datetime.now(UTC)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=UTC)
    age = (reference - ensure_utc(row["oldest_created_at"])).total_seconds()
    return ApplyBacklogSnapshot(
        backlog_count=count,
        oldest_age_seconds=max(0.0, age),
        oldest_run_id=str(oldest) if oldest is not None else None,
    )


def log_suggestion_apply_backlog(
    snapshot: ApplyBacklogSnapshot, *, operation_id: str | None = None
) -> None:
    """打一条安全积压日志（只含数量/最长等待秒数/最老 run_id）。"""
    log.info(
        "应用建议 run 积压观测",
        extra=log_extra(
            event_name="insight.suggestion_apply.backlog",
            operation_id=operation_id or snapshot.oldest_run_id,
            safe_reason=(
                f"count={snapshot.backlog_count};"
                f"oldest_age_s={int(snapshot.oldest_age_seconds or 0)}"
            ),
        ),
    )


__all__ = [
    "APPLY_BACKLOG_STATUSES",
    "APPLY_RUN_TYPE",
    "ApplyBacklogSnapshot",
    "log_suggestion_apply_backlog",
    "observe_suggestion_apply_backlog",
]
