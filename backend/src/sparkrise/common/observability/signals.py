"""66 §14.1 监控信号打点（进程内计数，不查业务表、不碰 DB）。

所有函数**永不抛异常**：监控打点失败不能影响业务路径（同 logging 的原则）。
label 只允许登记表里声明的有限枚举（environment / workload / operation /
outcome / reason），禁止 tenant/user/run 等无限基数键（`37` §13.3）。
"""

from __future__ import annotations

import os

from sparkrise.common.observability import metrics

#: 有限枚举：BV 操作（B00~B12 动作用名字，不含 ID）
_BV_OPERATIONS: frozenset[str] = frozenset(
    {
        "health", "upsert_brand", "ingest", "get_task", "get_asset",
        "get_shotcards", "search", "check_compliance", "submit_edit", "get_edit",
        "download_video", "download_subtitles", "submit_batch", "get_batch",
        "submit_studio", "get_studio", "resume_studio", "download_keyframes",
        "submit_plan", "get_plan",
    }
)


def _base_labels() -> dict[str, str]:
    env = (os.environ.get("SPARKRISE_ENVIRONMENT") or "unknown").strip().lower() or "unknown"
    workload = (os.environ.get("SPARKRISE_WORKLOAD") or "unknown").strip() or "unknown"
    return {"environment": env, "workload": workload}


def brandvault_request(operation: str, outcome: str) -> None:
    """BV 外呼计数。operation 非枚举 → 归入 ``other``；outcome 限 {ok,error,unknown}。"""
    try:
        op = operation if operation in _BV_OPERATIONS else "other"
        oc = outcome if outcome in {"ok", "error", "unknown"} else "unknown"
        metrics.get_registry().inc(
            "sr_brandvault_requests_total",
            1.0,
            {**_base_labels(), "operation": op, "outcome": oc},
        )
    except Exception:  # noqa: BLE001 - 打点失败不影响业务
        pass


def brandvault_adoption(outcome: str) -> None:
    """BV 采纳结果。outcome 限 {adopted, permission_rejected, unknown}。"""
    try:
        oc = outcome if outcome in {"adopted", "permission_rejected", "unknown"} else "unknown"
        metrics.get_registry().inc(
            "sr_brandvault_adoption_total", 1.0, {**_base_labels(), "outcome": oc}
        )
    except Exception:  # noqa: BLE001
        pass


def run_no_executor() -> None:
    """run 被领取但没有执行器（66 §14.1「无执行器」）。"""
    try:
        metrics.get_registry().inc("sr_run_no_executor_total", 1.0, _base_labels())
    except Exception:  # noqa: BLE001
        pass


def scope_reject(reason: str) -> None:
    """跨范围/越权拒绝计数（66 §14.1「跨范围返回」）。"""
    try:
        r = reason if reason in {
            "cross_library", "cross_workspace", "cross_tenant", "version_not_owned", "forbidden"
        } else "other"
        metrics.get_registry().inc(
            "sr_scope_reject_total", 1.0, {**_base_labels(), "reason": r}
        )
    except Exception:  # noqa: BLE001
        pass


def upload_unverified(reason: str) -> None:
    """未核验对象激活被拦截（66 §14.1「未核验对象激活」）。"""
    try:
        r = reason if reason in {"unknown_head", "unknown_content", "size_mismatch", "sha_mismatch"} else "other"
        metrics.get_registry().inc(
            "sr_upload_unverified_total", 1.0, {**_base_labels(), "reason": r}
        )
    except Exception:  # noqa: BLE001
        pass


def set_brandvault_unknown_pending(count: int) -> None:
    """未核对象积压 gauges（asset.parse degrade 汇总，由 control 扫描写）。"""
    try:
        metrics.get_registry().set(
            "sr_brandvault_unknown_pending", float(max(0, int(count))), _base_labels()
        )
    except Exception:  # noqa: BLE001
        pass


__all__ = [
    "brandvault_request",
    "brandvault_adoption",
    "run_no_executor",
    "scope_reject",
    "upload_unverified",
    "set_brandvault_unknown_pending",
]
