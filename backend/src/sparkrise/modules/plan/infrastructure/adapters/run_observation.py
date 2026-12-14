"""Plan-owned observation and legacy synchronous reversion receipt."""

from sqlalchemy import text

from sparkrise.common.workflow_read import WorkflowObservationReader


async def _reversion(db, scope, run_id):
    row = (await db.execute(text(
        "SELECT tenant_id,workspace_id,library_id,business_node_id,status,revision,created_at,updated_at"
        " FROM plan_script_revision WHERE tenant_id=:t AND script_revision_id=:r"
    ), {"t": scope.tenant_id, "r": run_id})).mappings().first()
    return {**row, "run_type": "plan.revert", "stage": "revert", "terminal": True} if row else None


def build_run_observation(engine):
    return WorkflowObservationReader(engine, "plan", fallback=_reversion)
