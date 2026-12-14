"""MG-07 审计摘要的 DTO 转换（`31` §18.3）。

## 这条测的是什么

`account_security_audit` 只要有一行，`GET /admin-api/v1/audit-events` 就 500。
根因：仓储返回 `time` 是 `datetime`、`safe_code`/`trace_id` 可能为 `None`，
而 `AuditSummary` 原先声明 `time: str` + 两个必填 `str` →
pydantic `ValidationError` → E0006。

契约（`31` §18.3）原文：
> AuditSummaryV1={audit_event_id,time,owner,action,decision,safe_code,trace_id,
> target_tenant_id,operation_id}全部必填；owner=service_code、time=occurred_at、
> safe_code=reason_code、target_tenant_id=tenant_id**可null**，
> operation_id仅从已验证safe_metadata.admin_operation_id取，**可null**。

即：字段都在，但 `safe_code`/`trace_id`/`target_tenant_id`/`operation_id` 的值可以为空。

## 为什么用「真 datetime + None」造数据

替身如果把 `time` 造得已经是字符串、把 `safe_code` 造得非空，
这个缺陷**永远测不出来**——正是「替身把被测行为改写成安全值」那个坑。
"""

from __future__ import annotations

import datetime

from sparkrise.modules.account.api.admin_routes import AuditSummary, _audit_summary


def _row(**kw):
    base = {
        "audit_event_id": "aud_1",
        "time": datetime.datetime(2026, 12, 12, 5, 0, 0, tzinfo=datetime.timezone.utc),
        "owner": "account",
        "action": "auth.login",
        "decision": "allow",
        "safe_code": None,
        "trace_id": None,
        "target_tenant_id": None,
        "operation_id": None,
    }
    base.update(kw)
    return base


def test_datetime_time_becomes_iso_string() -> None:
    """仓储给的 `datetime` 必须转成 ISO 字符串，否则校验失败。"""
    view = _audit_summary(_row())
    assert isinstance(view.time, str)
    assert view.time.startswith("2026-12-12T05:00:00")
    # 能 round-trip 回同一个时刻
    parsed = datetime.datetime.fromisoformat(view.time)
    assert parsed.utcoffset() is not None


def test_nullable_fields_accept_none() -> None:
    """`safe_code`/`trace_id`/`target_tenant_id`/`operation_id` 四者可空（契约明写）。"""
    view = _audit_summary(_row())
    assert view.safe_code is None
    assert view.trace_id is None
    assert view.target_tenant_id is None
    assert view.operation_id is None


def test_all_fields_populated_still_works() -> None:
    """非空路径，确认转换没有把有值的字段弄丢。"""
    view = _audit_summary(
        _row(
            safe_code="POLICY_MISSING",
            trace_id="a" * 32,
            target_tenant_id="ten_1",
            operation_id="op_1",
        )
    )
    assert view.safe_code == "POLICY_MISSING"
    assert view.trace_id == "a" * 32
    assert view.target_tenant_id == "ten_1"
    assert view.operation_id == "op_1"


def test_extra_field_is_rejected() -> None:
    """`extra="forbid"` 不能被放松——仓储若多给字段要炸，而不是静默忽略。"""
    import pytest

    with pytest.raises(Exception):
        AuditSummary(
            audit_event_id="a", time="t", owner="o", action="a",
            decision="d", safe_code=None, trace_id=None,
            target_tenant_id=None, operation_id=None,
            unexpected_field="boom",
        )
