"""Read support for owner-instantiated workflow templates (24 §4).

Each instance is bound by an owner factory, owns its short UoW, and only reads
that prefix. Authorization policy lives in current account/asset ports; this
technical template never joins another owner's table or returns source bodies.
"""

from __future__ import annotations

import re
from datetime import UTC
from typing import Awaitable, Callable

from sqlalchemy import text

from sparkrise.common.contracts.observations import ObservedRun, ReadScope, ResourceScope, ReplayUnavailable
from sparkrise.common.contracts.run_refs import RunSnapshot, is_terminal
from sparkrise.common.db import read_snapshot
from sparkrise.common.workflow import WorkflowEventRepository

WORKFLOW_READ_OWNERS = frozenset({"asset", "plan", "production", "distribution", "insight", "viral"})


def location(row: dict) -> ResourceScope:
    return ResourceScope(str(row["tenant_id"]), row.get("workspace_id"), row.get("library_id"),
                         row.get("business_node_id"), row.get("private_account_id"))


def snapshot(owner: str, run_id: str, row: dict, stage: str | None = None) -> RunSnapshot:
    status = str(row["status"])
    terminal = bool(row.get("terminal", is_terminal(status)))
    maximum = int(row.get("max_steps") or 0)
    consumed = int(row.get("consumed_steps") or 0)
    progress = int(row.get("progress", 100 if terminal else min(100, consumed * 100 // maximum) if maximum else 0))
    code = row.get("error_code")
    return RunSnapshot(owner_service=owner, run_id=run_id, status=status, stage=stage or row.get("stage"),
                       run_type=row.get("run_type"), terminal=terminal, progress=progress,
                       last_event_seq=int(row.get("last_event_seq") or 0), revision=int(row["revision"]),
                       error_code=code if isinstance(code, str) and re.fullmatch(r"E\d{4}", code) else None,
                       created_at=_utc(row.get("created_at")), updated_at=_utc(row.get("updated_at")))


def _utc(value):
    return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


def public_event(event: dict) -> dict:
    """Purpose-specific state projection, never the arbitrary source JSON."""
    source = event.get("payload")
    data = {}
    if isinstance(source, dict):
        for key in ("status", "previous_status"):
            if isinstance(source.get(key), str) and source[key] in {"created", "awaiting_reservation", "queued", "running", "retrying", "unknown",
                                   "waiting_approval", "finalizing", "cancel_requested", "succeeded", "failed", "cancelled"}:
                data[key] = source[key]
        if isinstance(source.get("progress"), int) and 0 <= source["progress"] <= 100:
            data["progress"] = source["progress"]
    name = str(event["event_type"])
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,127}", name):
        raise ReplayUnavailable("invalid event name")
    return {"seq": str(event["seq"]), "event_type": name, "schema_version": event["schema_version"],
            "aggregate_revision": str(event["aggregate_revision"]), "attempt_no": event["attempt_no"],
            "data": data, "occurred_at": event["occurred_at"], "trace_id": event.get("trace_id")}


class WorkflowObservationReader:
    def __init__(self, engine, owner: str, *, fallback: Callable[..., Awaitable[dict | None]] | None = None):
        if owner not in WORKFLOW_READ_OWNERS:
            raise ValueError("unregistered workflow owner")
        self._engine, self._owner, self._fallback = engine, owner, fallback

    async def read(self, scope: ReadScope, run_id: str, after_seq: int | None = None) -> ObservedRun | None:
        if not scope.is_current():
            return None
        if self._owner == "insight" and "data_view_export" not in scope.capabilities:
            return None
        async with read_snapshot(self._engine) as db:
            row = (await db.execute(text(
                f"SELECT tenant_id, workspace_id, library_id, business_node_id, access_scope, private_account_id,"
                f" status, run_type, last_event_seq, revision, max_steps, consumed_steps, error_code, created_at, updated_at"
                f" FROM {self._owner}_workflow_run WHERE tenant_id=:t AND run_id=:r"
            ), {"t": scope.tenant_id, "r": run_id})).mappings().first()
            workflow = row is not None
            if row is None and self._fallback is not None:
                row = await self._fallback(db, scope, run_id)
            if row is None:
                return None
            row = dict(row)
            resource = location(row)
            if row.get("access_scope", "workspace") != "workspace" or resource.private_account_id is not None or not scope.allows(resource):
                # D-3 兼容：历史 plan_workflow_run.plan 把 business_node_id 写成
                # library_id（不是真实节点，永远不在 node_ids 里）。若该 id 等于
                # 当前会话 library_id 且会话库与资源库一致，视为「库级运行」放行，
                # 否则维持原拒绝。
                legacy_library_node = (
                    resource.business_node_id == scope.library_id
                    and resource.library_id == scope.library_id
                    and resource.workspace_id == scope.workspace_id
                    and resource.tenant_id == scope.tenant_id
                    and scope.is_current()
                )
                # 库级运行：业务节点为空的 run（如 `asset.upload_verify` 上传验证）
                # 本就挂在库/工作区层，`allows()` 里 `business_node_id in node_ids`
                # 对 None 恒为 False。只要租户/工作区/库一致，就视为库级运行放行。
                library_level_run = (
                    resource.business_node_id is None
                    and resource.library_id == scope.library_id
                    and resource.workspace_id == scope.workspace_id
                    and resource.tenant_id == scope.tenant_id
                    and scope.is_current()
                )
                if not (legacy_library_node or library_level_run):
                    return None
            stage = None
            events = ()
            first_seq = 1
            if workflow:
                stage = (await db.execute(text(
                    f"SELECT step_key FROM {self._owner}_workflow_step WHERE tenant_id=:t AND run_id=:r"
                    " ORDER BY (status='running') DESC, created_at DESC, step_key DESC LIMIT 1"
                ), {"t": scope.tenant_id, "r": run_id})).scalar()
                if after_seq is not None:
                    first_seq = int((await db.execute(text(
                        f"SELECT MIN(seq) FROM {self._owner}_workflow_event WHERE tenant_id=:t AND run_id=:r"
                    ), {"t": scope.tenant_id, "r": run_id})).scalar() or int(row["last_event_seq"]) + 1)
                    raw = await WorkflowEventRepository(self._owner).replay_from(
                        db, tenant_id=scope.tenant_id, run_id=run_id, from_seq=after_seq + 1, limit=200,
                    )
                    events = tuple(public_event(e) for e in raw if int(e["seq"]) <= int(row["last_event_seq"]))
            return ObservedRun(resource, snapshot(self._owner, run_id, row, stage), events, first_event_seq=first_seq)
