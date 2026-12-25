"""注册健康度只读查询 ``registration_health`` 的测试（sqlite 真表）。

## 固定的统计口径（实现与测试共同约定）

| 字段 | 口径 |
| --- | --- |
| ``registered_count`` | ``action='account.registered'`` 的行数 |
| ``library_failed_count`` | ``account.registered`` 中 ``safe_metadata.library_status in {'failed','not_configured'}`` 的行数（未建库） |
| ``library_pending_oldest_age_seconds`` | 上述未建库行里最早 ``occurred_at`` 到 ``now`` 的秒数（无则 ``None``，未来时间按 0） |
| ``rate_limited_count`` | ``action='account.registration.rate_limited'`` 的行数 |
| ``limiter_unavailable_count`` | ``action='account.registration.limiter_unavailable'`` 的行数 |
| ``failed_count`` | ``action='account.registration.failed'`` 的行数 |

``tenant_id`` 过滤：给了就只统计 ``tenant_id`` 完全相等的行（匿名限流/失败行
``tenant_id IS NULL`` 不会被算进单个租户）；不给则全局统计（含匿名行）。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from sparkrise.modules.account.application.queries.registration_health import (
    RegistrationHealthView,
    registration_health,
)
from tests.unit._sqlite_session import SqliteDB, SqliteSession

TABLES = ("account_security_audit",)
NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
TENANT_A = "ten_aaaaaaaaaaaaaaaaaaaaaaaa"
TENANT_B = "ten_bbbbbbbbbbbbbbbbbbbbbbbb"

REGISTERED = "account.registered"
RATE_LIMITED = "account.registration.rate_limited"
LIMITER_UNAVAILABLE = "account.registration.limiter_unavailable"
FAILED = "account.registration.failed"
LIBRARY_FAILED = "account.registration.library_failed"


@pytest.fixture()
def db() -> Any:
    d = SqliteDB(TABLES)
    try:
        yield d
    finally:
        d.close()


def _seed(
    db: SqliteDB,
    action: str,
    *,
    occurred_at: datetime,
    tenant_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    db.seed(
        "account_security_audit",
        audit_event_id="aud_" + uuid.uuid4().hex[:24],
        tenant_id=tenant_id,
        actor_type="anonymous" if tenant_id is None else "customer",
        actor_id="anonymous" if tenant_id is None else "acct_x",
        service_code="account",
        action=action,
        target_type="account",
        target_id=None,
        decision="allow" if action == REGISTERED else "deny",
        reason_code="OK" if action == REGISTERED else "INTERNAL_ERROR",
        trace_id="trace-health",
        command_id=None,
        evidence_hash=None,
        safe_metadata=json.dumps(metadata or {}, ensure_ascii=False),
        occurred_at=occurred_at,
        created_at=occurred_at,
        updated_at=occurred_at,
    )


def _registered(
    db: SqliteDB,
    *,
    tenant_id: str,
    status: str,
    occurred_at: datetime,
) -> None:
    _seed(
        db,
        REGISTERED,
        tenant_id=tenant_id,
        occurred_at=occurred_at,
        metadata={"realm": "customer", "library_status": status},
    )


def _health(db: SqliteDB, **kwargs: Any) -> RegistrationHealthView:
    return asyncio.run(
        registration_health(SqliteSession(db.conn), **kwargs)
    )


class TestRegistrationHealth:
    def test_empty_returns_zeros_and_none_age(self, db: SqliteDB) -> None:
        view = _health(db, now=NOW)
        assert view == RegistrationHealthView(
            registered_count=0,
            library_failed_count=0,
            library_pending_oldest_age_seconds=None,
            rate_limited_count=0,
            limiter_unavailable_count=0,
            failed_count=0,
        )

    def test_counts_and_oldest_age(self, db: SqliteDB) -> None:
        # 已建库（不算未建库）
        _registered(db, tenant_id=TENANT_A, status="created", occurred_at=NOW - timedelta(seconds=900))
        # 未建库 1：failed，120 秒前
        _registered(db, tenant_id=TENANT_B, status="failed", occurred_at=NOW - timedelta(seconds=120))
        # 未建库 2：not_configured，60 秒前
        _registered(db, tenant_id=TENANT_A, status="not_configured", occurred_at=NOW - timedelta(seconds=60))
        # 单独留痕的建库失败审计不应被重复计进 registered_count
        _seed(
            db,
            LIBRARY_FAILED,
            tenant_id=TENANT_B,
            occurred_at=NOW - timedelta(seconds=120),
            metadata={"error_type": "RuntimeError"},
        )
        for _ in range(2):
            _seed(db, RATE_LIMITED, occurred_at=NOW - timedelta(seconds=10))
        _seed(db, LIMITER_UNAVAILABLE, occurred_at=NOW - timedelta(seconds=5))
        for _ in range(3):
            _seed(db, FAILED, occurred_at=NOW - timedelta(seconds=20))

        view = _health(db, now=NOW)
        assert view.registered_count == 3
        assert view.library_failed_count == 2
        assert view.library_pending_oldest_age_seconds == 120
        assert view.rate_limited_count == 2
        assert view.limiter_unavailable_count == 1
        assert view.failed_count == 3

    def test_oldest_age_uses_oldest_unbuilt_library(self, db: SqliteDB) -> None:
        _registered(db, tenant_id=TENANT_A, status="created", occurred_at=NOW - timedelta(seconds=1000))
        _registered(db, tenant_id=TENANT_A, status="failed", occurred_at=NOW - timedelta(seconds=45))
        _registered(db, tenant_id=TENANT_A, status="failed", occurred_at=NOW - timedelta(seconds=300))

        view = _health(db, now=NOW)
        assert view.library_failed_count == 2
        assert view.library_pending_oldest_age_seconds == 300

    def test_future_timestamp_clamps_to_zero(self, db: SqliteDB) -> None:
        _registered(db, tenant_id=TENANT_A, status="failed", occurred_at=NOW + timedelta(seconds=30))
        view = _health(db, now=NOW)
        assert view.library_failed_count == 1
        assert view.library_pending_oldest_age_seconds == 0

    def test_all_created_means_no_pending_age(self, db: SqliteDB) -> None:
        _registered(db, tenant_id=TENANT_A, status="created", occurred_at=NOW - timedelta(seconds=500))
        view = _health(db, now=NOW)
        assert view.registered_count == 1
        assert view.library_failed_count == 0
        assert view.library_pending_oldest_age_seconds is None

    def test_missing_library_status_not_counted_as_failed(self, db: SqliteDB) -> None:
        """旧版本注册审计没有 ``library_status``：不能误判为未建库。"""
        _seed(
            db,
            REGISTERED,
            tenant_id=TENANT_A,
            occurred_at=NOW - timedelta(seconds=100),
            metadata={"realm": "customer"},
        )
        view = _health(db, now=NOW)
        assert view.registered_count == 1
        assert view.library_failed_count == 0
        assert view.library_pending_oldest_age_seconds is None

    def test_tenant_filter(self, db: SqliteDB) -> None:
        _registered(db, tenant_id=TENANT_A, status="failed", occurred_at=NOW - timedelta(seconds=80))
        _registered(db, tenant_id=TENANT_B, status="created", occurred_at=NOW - timedelta(seconds=200))
        _seed(db, RATE_LIMITED, occurred_at=NOW - timedelta(seconds=10))
        _seed(db, LIMITER_UNAVAILABLE, occurred_at=NOW - timedelta(seconds=10))
        _seed(db, FAILED, occurred_at=NOW - timedelta(seconds=10))

        only_a = _health(db, tenant_id=TENANT_A, now=NOW)
        assert only_a.registered_count == 1
        assert only_a.library_failed_count == 1
        assert only_a.library_pending_oldest_age_seconds == 80
        # 匿名限流/失败行没有 tenant_id，不计入单个租户
        assert only_a.rate_limited_count == 0
        assert only_a.limiter_unavailable_count == 0
        assert only_a.failed_count == 0

        only_b = _health(db, tenant_id=TENANT_B, now=NOW)
        assert only_b.registered_count == 1
        assert only_b.library_failed_count == 0
        assert only_b.library_pending_oldest_age_seconds is None

        global_view = _health(db, now=NOW)
        assert global_view.registered_count == 2
        assert global_view.library_failed_count == 1
        assert global_view.rate_limited_count == 1
        assert global_view.limiter_unavailable_count == 1
        assert global_view.failed_count == 1

    def test_default_now_uses_utc(self, db: SqliteDB) -> None:
        occurred = datetime.now(UTC) - timedelta(seconds=30)
        _registered(db, tenant_id=TENANT_A, status="failed", occurred_at=occurred)
        view = _health(db)
        assert view.library_pending_oldest_age_seconds is not None
        assert 29 <= view.library_pending_oldest_age_seconds <= 60

    def test_view_is_frozen_and_no_cross_module_join(self) -> None:
        import inspect

        view = RegistrationHealthView(
            registered_count=0,
            library_failed_count=0,
            library_pending_oldest_age_seconds=None,
            rate_limited_count=0,
            limiter_unavailable_count=0,
            failed_count=0,
        )
        with pytest.raises(Exception):
            view.registered_count = 1  # type: ignore[misc]

        src = inspect.getsource(registration_health)
        # 只读 account_security_audit，禁止跨模块 JOIN asset_*
        assert "account_security_audit" in src
        assert "JOIN" not in src.upper()
        assert "asset_" not in src
