"""解析终态回写素材主档 + BrandVault 前置阻断进入明确失败态。

覆盖两类缺陷（见 47 CODE-187）：
1. ``blocked_license`` / ``waiting_brand`` 等**确定性前置阻断**此前只写 degrade、
   继续返回 ``parsing``，run 被 ``defer_external(reconcile=True)`` 落成 ``unknown``
   后不再重试——任务永远停在「解析中」。现在必须明确失败、给出可读原因并可重试。
2. 解析 ``ready`` / ``failed`` 从不回写 ``asset_asset.status``，素材主档永远 ``pending``。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from sparkrise.common.contracts.envelopes import ModuleName, Scope
from sparkrise.modules.asset.application import tasks
from tests.unit._sqlite_session import SqliteDB

TID = "t1"
WS = "w1"
LIB = "lib1"
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


def _seed_parse(
    db: SqliteDB,
    *,
    parse_id: str = "par_1",
    status: str = "parsing",
    workflow_run_id: str = "wf1",
    points_reservation_id: str | None = None,
    points_reserved: int | None = None,
) -> None:
    db.seed(
        "asset_parse_task",
        tenant_id=TID,
        workspace_id=WS,
        parse_id=parse_id,
        library_id=LIB,
        asset_id="as1",
        status=status,
        stage="queued",
        progress=0,
        retry_count=0,
        error_code="",
        retryable=1,
        degrade="{}",
        created_at=NOW,
        updated_at=NOW,
        revision=1,
        workflow_run_id=workflow_run_id,
        last_run_version=1,
        index_status="pending",
        asset_version_id="asv1",
        business_node_id="n1",
        points_reservation_id=points_reservation_id,
        points_reserved=points_reserved,
    )


def _seed_asset(
    db: SqliteDB,
    *,
    asset_id: str = "as1",
    current_version_id: str | None = "asv1",
    status: str = "pending",
    error_code: str = "",
    deleted_at: datetime | None = None,
    revision: int = 1,
) -> None:
    db.seed(
        "asset_asset",
        tenant_id=TID,
        workspace_id=WS,
        asset_id=asset_id,
        library_id=LIB,
        category_id=None,
        asset_type="video",
        file_key="k",
        sha256=b"\x00" * 32,
        size_bytes=1,
        duration_sec=0,
        tags="[]",
        ai_tags="[]",
        status=status,
        version=1,
        uploader="a",
        license="{}",
        auth_expire=None,
        channels="[]",
        commercial=1,
        angles_3d="[]",
        project_tags="[]",
        degraded=0,
        error_code=error_code,
        deleted_at=deleted_at,
        created_at=NOW,
        updated_at=NOW,
        revision=revision,
        current_version_id=current_version_id,
        rights_status="unknown",
        business_node_id="n1",
    )


def _envelope(parse_id: str = "par_1") -> Any:
    return SimpleNamespace(scope=SimpleNamespace(tenant_id=TID), payload={"parse_id": parse_id})


def _degrade(row: dict[str, Any]) -> dict[str, Any]:
    raw = row.get("degrade")
    return json.loads(raw) if isinstance(raw, str) else (raw or {})


async def _run_parse(db: SqliteDB, *, parse_id: str = "par_1") -> dict[str, Any]:
    async with db.session_factory()() as session:
        out = await tasks.handle_parse(session, _envelope(parse_id))
        await session.commit()
    return out


@pytest.mark.parametrize(
    ("reason", "code", "retryable", "brandvault_status"),
    [
        ("blocked_license", "bv_license_blocked", True, "blocked"),
        ("waiting_brand", "bv_brand_unbound", True, "pending"),
        ("skipped:no_brand_profile", "bv_no_brand_profile", True, "skipped"),
        ("skipped:object_missing", "bv_object_missing", False, "skipped"),
    ],
)
async def test_precondition_block_fails_parse_and_asset_with_reason(
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
    code: str,
    retryable: bool,
    brandvault_status: str,
) -> None:
    db = SqliteDB(("asset_parse_task", "asset_asset"))
    _seed_parse(db)
    _seed_asset(db)
    monkeypatch.setattr(tasks, "_sync_to_brandvault", AsyncMock(return_value={"brandvault": reason}))

    out = await _run_parse(db)

    assert out == {"parse_id": "par_1", "status": "failed", "error_code": code}
    task = db.fetch("asset_parse_task", parse_id="par_1")
    assert task["status"] == "failed"
    assert task["error_code"] == code
    assert int(task["retryable"]) == int(retryable)
    degrade = _degrade(task)
    assert degrade["brandvault"] == reason
    assert degrade["brandvault_status"] == brandvault_status
    assert isinstance(degrade.get("message"), str) and degrade["message"]

    asset = db.fetch("asset_asset", asset_id="as1")
    assert asset["status"] == "failed"
    assert asset["error_code"] == code
    assert int(asset["revision"]) == 2
    db.close()


async def test_other_version_asset_is_not_overwritten(monkeypatch: pytest.MonkeyPatch) -> None:
    db = SqliteDB(("asset_parse_task", "asset_asset"))
    _seed_parse(db)
    # 素材已切到新版本：旧版本解析失败不得改写主档状态
    _seed_asset(db, current_version_id="asv_other")
    monkeypatch.setattr(
        tasks, "_sync_to_brandvault", AsyncMock(return_value={"brandvault": "blocked_license"})
    )

    out = await _run_parse(db)

    assert out["status"] == "failed"
    asset = db.fetch("asset_asset", asset_id="as1")
    assert asset["status"] == "pending"
    assert asset["error_code"] == ""
    assert int(asset["revision"]) == 1
    db.close()


async def test_deleted_asset_is_not_overwritten(monkeypatch: pytest.MonkeyPatch) -> None:
    db = SqliteDB(("asset_parse_task", "asset_asset"))
    _seed_parse(db)
    _seed_asset(db, status="deleted", deleted_at=NOW)
    monkeypatch.setattr(
        tasks, "_sync_to_brandvault", AsyncMock(return_value={"brandvault": "blocked_license"})
    )

    await _run_parse(db)

    asset = db.fetch("asset_asset", asset_id="as1")
    assert asset["status"] == "deleted"
    assert int(asset["revision"]) == 1
    db.close()


async def test_ready_writeback_is_idempotent_and_clears_error() -> None:
    db = SqliteDB(("asset_parse_task", "asset_asset"))
    _seed_parse(db, status="ready")
    _seed_asset(db, status="pending")

    first = await _run_parse(db)
    second = await _run_parse(db)

    assert first["unchanged"] is True and second["unchanged"] is True
    asset = db.fetch("asset_asset", asset_id="as1")
    assert asset["status"] == "ready"
    assert asset["error_code"] is None
    # 第一次 pending→ready 改行；第二次已是目标态，不得再涨 revision
    assert int(asset["revision"]) == 2
    db.close()


async def test_blocked_license_finishes_run_failed_and_releases_points(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sparkrise.common.run_dispatch import handle_run_dispatch, reset_run_executors
    from sparkrise.common.workflow import WorkflowRunRepository
    from sparkrise.runtime.task_handlers import install_handlers

    tables = (
        "asset_workflow_run",
        "asset_workflow_attempt",
        "asset_workflow_event",
        "asset_outbox_event",
        "asset_parse_task",
        "asset_asset",
    )
    db = SqliteDB(tables)
    reset_run_executors()
    try:
        async with db.session_factory()() as session:
            run = await WorkflowRunRepository("asset").start(
                session,
                tenant_id=TID,
                run_type="asset.parse",
                aggregate_type="asset",
                aggregate_id="as1",
                aggregate_revision=1,
                command_id="cmd-blocked",
                input_payload={"asset_id": "as1"},
                max_steps=8,
                max_tokens=1,
                max_cost=Decimal("0"),
                workspace_id=WS,
                library_id=LIB,
                business_node_id="n1",
            )
            await session.commit()
        run_id = str(run["run_id"])
        _seed_parse(db, workflow_run_id=run_id, points_reservation_id="resv_1", points_reserved=1)
        _seed_asset(db)
        monkeypatch.setattr(
            tasks, "_sync_to_brandvault", AsyncMock(return_value={"brandvault": "blocked_license"})
        )
        install_handlers()

        points = SimpleNamespace(
            release_points=AsyncMock(), settle_points=AsyncMock()
        )
        ctx = SimpleNamespace(ports=SimpleNamespace(points=points))
        envelope = SimpleNamespace(
            task_id="a" * 32,
            owner=ModuleName.ASSET,
            role="run",
            lane="media",
            scope=Scope(tenant_id=TID, workspace_id=WS, library_id=LIB),
            run_id=run_id,
            payload={
                "run_type": "asset.parse",
                "run_status": "queued",
                "previous_status": "created",
                "aggregate_type": "asset",
                "aggregate_id": "as1",
                "aggregate_revision": 1,
            },
        )
        async with db.session_factory()() as session:
            result = await handle_run_dispatch(session, envelope, ctx=ctx)
            await session.commit()

        assert result["result"]["run_status"] == "failed"
        run_row = db.fetch("asset_workflow_run", run_id=run_id)
        assert run_row["status"] == "failed"
        assert run_row["error_code"] == "bv_license_blocked"
        assert db.fetch("asset_parse_task", parse_id="par_1")["status"] == "failed"
        assert db.fetch("asset_asset", asset_id="as1")["status"] == "failed"

        points.settle_points.assert_not_awaited()
        points.release_points.assert_awaited_once()
        kwargs = points.release_points.await_args.kwargs
        assert kwargs["reservation_id"] == "resv_1"
        assert kwargs["reason"] == "ASSET_PARSE_NOT_CHARGED"
    finally:
        reset_run_executors()
        db.close()
