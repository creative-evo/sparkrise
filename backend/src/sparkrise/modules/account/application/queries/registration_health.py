"""自助注册健康度只读查询（观测口径，不改任何表）。

## 统计口径（与 ``tests/unit/test_registration_health.py`` 固定一致）

| 字段 | 口径 |
| --- | --- |
| ``registered_count`` | ``action='account.registered'`` 行数 |
| ``library_failed_count`` | ``account.registered`` 中 ``safe_metadata.library_status`` 为 ``failed``/``not_configured`` 的行数 |
| ``library_pending_oldest_age_seconds`` | 上述未建库行里最早 ``occurred_at`` 到 ``now`` 的秒数（无则 ``None``） |
| ``rate_limited_count`` | ``account.registration.rate_limited`` 行数 |
| ``limiter_unavailable_count`` | ``account.registration.limiter_unavailable`` 行数 |
| ``failed_count`` | ``account.registration.failed`` 行数 |

``tenant_id`` 给了就只统计该租户（匿名限流/失败行 ``tenant_id IS NULL`` 不计入）；
不给则全局统计。

## 为什么在 Python 侧解析 ``safe_metadata``

MySQL 的 JSON 函数与 sqlite 替身不一致；本查询只读 ``account_security_audit``
本表、不跨模块查询也不做表关联，把少量注册审计行取回后在 Python 侧聚合，
两种数据库语义一致，单元测试能直接固定口径。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from sparkrise.modules.account.infrastructure.persistence.audit_repository import (
    AuditAction,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

#: 注册审计里「默认素材库未建成」的状态值（created 以外的未完成态）
_UNBUILT_LIBRARY_STATUSES = frozenset({"failed", "not_configured"})

_REGISTERED = AuditAction.ACCOUNT_REGISTERED.value
_RATE_LIMITED = AuditAction.REGISTRATION_RATE_LIMITED.value
_LIMITER_UNAVAILABLE = AuditAction.REGISTRATION_LIMITER_UNAVAILABLE.value
_FAILED = AuditAction.REGISTRATION_FAILED.value


@dataclass(frozen=True, slots=True)
class RegistrationHealthView:
    """注册健康度安全 DTO（只含计数与秒数，不含账号/口令/堆栈）。"""

    registered_count: int
    library_failed_count: int
    library_pending_oldest_age_seconds: int | None
    rate_limited_count: int
    limiter_unavailable_count: int
    failed_count: int


async def registration_health(
    session: AsyncSession,
    *,
    tenant_id: str | None = None,
    now: datetime | None = None,
) -> RegistrationHealthView:
    """只读聚合注册相关审计（``account_security_audit`` 单表）。"""
    result = await session.execute(
        text(
            """
            SELECT action, tenant_id, safe_metadata, occurred_at
              FROM account_security_audit
             WHERE action IN (
                    :a_registered, :a_rate_limited, :a_limiter_unavailable,
                    :a_failed, :a_library_failed
                   )
               AND (:tenant_id IS NULL OR tenant_id = :tenant_id)
            """
        ),
        {
            "a_registered": _REGISTERED,
            "a_rate_limited": _RATE_LIMITED,
            "a_limiter_unavailable": _LIMITER_UNAVAILABLE,
            "a_failed": _FAILED,
            "a_library_failed": AuditAction.REGISTRATION_LIBRARY_FAILED.value,
            "tenant_id": tenant_id,
        },
    )

    registered_count = 0
    library_failed_count = 0
    rate_limited_count = 0
    limiter_unavailable_count = 0
    failed_count = 0
    earliest_unbuilt: datetime | None = None

    for row in result.mappings().all():
        action = row["action"]
        if action == _REGISTERED:
            registered_count += 1
            meta = _metadata_of(row["safe_metadata"])
            if meta.get("library_status") in _UNBUILT_LIBRARY_STATUSES:
                library_failed_count += 1
                occurred = _as_utc(row["occurred_at"])
                if occurred is not None and (
                    earliest_unbuilt is None or occurred < earliest_unbuilt
                ):
                    earliest_unbuilt = occurred
        elif action == _RATE_LIMITED:
            rate_limited_count += 1
        elif action == _LIMITER_UNAVAILABLE:
            limiter_unavailable_count += 1
        elif action == _FAILED:
            failed_count += 1

    oldest_age: int | None = None
    if earliest_unbuilt is not None:
        reference = _as_utc(now) if now is not None else datetime.now(UTC)
        if reference is None:  # pragma: no cover - _as_utc 对 aware/naive 都返回值
            reference = datetime.now(UTC)
        oldest_age = max(0, int((reference - earliest_unbuilt).total_seconds()))

    return RegistrationHealthView(
        registered_count=registered_count,
        library_failed_count=library_failed_count,
        library_pending_oldest_age_seconds=oldest_age,
        rate_limited_count=rate_limited_count,
        limiter_unavailable_count=limiter_unavailable_count,
        failed_count=failed_count,
    )


def _metadata_of(raw: Any) -> dict[str, Any]:
    """解析 ``safe_metadata``：sqlite 存文本，MySQL JSON 可能已反序列化。"""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, (str, bytes, bytearray)):
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _as_utc(value: Any) -> datetime | None:
    """统一成带 UTC 时区的 datetime（库里读出的 DATETIME 可能是 naive）。"""
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
