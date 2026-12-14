"""Viral-owned legacy receipts, including their current resource node."""

from sqlalchemy import text

from sparkrise.common.workflow_read import WorkflowObservationReader


async def _receipt(db, scope, run_id):
    table, column = ("viral_viral_video", "vv_id") if run_id.startswith("vv_") else ("viral_viral", "viral_id")
    row = (await db.execute(text(
        f"SELECT tenant_id,workspace_id,library_id,business_node_id,status,error_code,revision,created_at,updated_at"
        f" FROM {table} WHERE tenant_id=:t AND {column}=:r"
    ), {"t": scope.tenant_id, "r": run_id})).mappings().first()
    if row is None:
        return None
    return {**row, "run_type": "viral.handoff" if column == "vv_id" else "viral.rewrite",
            "terminal": row["status"] in {"handed_off", "succeeded", "adapted", "failed", "cancelled"}}


def build_run_observation(engine):
    return WorkflowObservationReader(engine, "viral", fallback=_receipt)
