"""MG-12 执行失败落库的行为测试（`UE-op-exec-01`）。

## 为什么真调路由

旧缺口：executor 抛错时异常直接上抛，操作永停 ``approved``，
``error_code`` 恒 NULL。仓储层 ``mark_executed(ok=False)`` 早就能写失败态，
缺的是**路由里那一次调用**。所以这里真调 ``request_execution``，
只替换「执行器抛错」与「DB 会话」，断言失败确实落了库、异常仍上抛。

把路由里 ``mark_executed(ok=False...)`` 那段删掉，本文件的用例会红——
这是它与"只看仓储能写"的旧测试的根本区别。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.common.contracts.errors import (
    ErrorCode,
    ForbiddenError,
    ReasonCode,
)
from sparkrise.modules.account.api import admin_operations as ops
from sparkrise.modules.account.api.admin_deps import AdminPrincipal
from sparkrise.modules.account.application import operation_executors

from ._sqlite_session import SqliteDB

OP_NOT_NULL: dict[str, Any] = {
    "target_service": "account",
    "target_resource_type": "tenant",
    "requester_operator_id": "opr_a",
    "approval_required": 1,
    "request_body": "{}",
    "request_hash": b"0" * 32,
    "idempotency_key": "idem_1",
    "command_id": "cmd_1",
    "authentication_context": "{}",
    "expires_at": (datetime.now(UTC) + timedelta(minutes=15)).isoformat(),
    "created_at": "2026-12-13T00:00:00",
    "updated_at": "2026-12-13T00:00:00",
}


def _principal() -> AdminPrincipal:
    now = datetime.now(UTC)
    return AdminPrincipal(
        operator_id="opr_a",
        display_name="测试运营",
        role_codes=("platform_admin",),
        permission_version=1,
        status="active",
        auth_time=now,
        idle_expires_at=now + timedelta(minutes=15),
        absolute_expires_at=now + timedelta(hours=4),
        csrf_token_hash="0" * 64,
        acr="urn:mfa",
        amr=("mfa", "otp"),
        mfa_verified=True,
    )


def _request(db: SqliteDB) -> SimpleNamespace:
    request = SimpleNamespace()
    request.state = SimpleNamespace(trace_id="trace-1")
    request.app = SimpleNamespace(state=SimpleNamespace(sr=SimpleNamespace(engine=db)))
    return request


class TestExecutionFailurePersists:
    @pytest.mark.asyncio
    async def test_executor_failure_writes_failed_status_and_error_code(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """执行器抛 AppError → 落 failed + 契约错误码，且异常原样上抛。"""
        db = SqliteDB(("account_admin_operation",))
        db.seed(
            "account_admin_operation",
            operation_id="op1",
            action_key="tenant.create",
            target_tenant_id="t1",
            status="approved",
            revision=1,
            executed_at=None,
            error_code=None,
            result_summary=None,
            **OP_NOT_NULL,
        )
        factory = db.session_factory()
        monkeypatch.setattr(ops, "db_session_factory", lambda _request: factory())

        async def _row(session: Any, *, operation_id: str) -> dict[str, Any]:
            raw = db.fetch("account_admin_operation", operation_id=operation_id)
            assert raw is not None
            return {
                **raw,
                "request_body": {},
                "result_summary": None,
                "expires_at": datetime.fromisoformat(raw["expires_at"]),
            }

        monkeypatch.setattr(ops.q, "fetch_operation", _row)

        async def _boom(request: Any) -> Any:
            raise ForbiddenError(
                message="owner 执行失败", reason=ReasonCode.AUTH_SCOPE_MISSING
            )

        monkeypatch.setattr(operation_executors, "executor_for", lambda _key: _boom)

        with pytest.raises(ForbiddenError) as caught:
            await ops.request_execution(
                operation_id="op1", request=_request(db), principal=_principal(), _csrf=None
            )
        assert caught.value.data.reason == ReasonCode.AUTH_SCOPE_MISSING

        row = db.fetch("account_admin_operation", operation_id="op1")
        assert row is not None
        assert row["status"] == "failed", "执行失败必须落 failed，不能永停 approved"
        assert row["error_code"] == ErrorCode.FORBIDDEN.value
        assert row["executed_at"] is not None
        assert int(row["revision"]) == 2
