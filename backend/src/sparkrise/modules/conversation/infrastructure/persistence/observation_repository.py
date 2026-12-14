"""Conversation-owned snapshot/turn/event reads. No account or asset SQL."""

from sqlalchemy import text

from sparkrise.common.workflow import WorkflowEventRepository


class PrivateObservationRepository:
    async def root(self, db, tenant_id: str, account_id: str, conversation_id: str):
        row = (await db.execute(text(
            "SELECT tenant_id,workspace_id,library_id,business_node_id,conversation_id,owner_account_id,"
            " privacy_epoch,status,deleted_at,purged_at,revision,created_at,updated_at"
            " FROM conversation_conversation WHERE tenant_id=:t AND owner_account_id=:a AND conversation_id=:c"
        ), {"t": tenant_id, "a": account_id, "c": conversation_id})).mappings().first()
        return dict(row) if row is not None else None

    async def turn(self, db, tenant_id: str, account_id: str, identifier: str):
        rows = (await db.execute(text(
            "SELECT tenant_id,workspace_id,library_id,business_node_id,turn_id,conversation_id,run_id,turn_no,"
            " owner_account_id,accepted_privacy_epoch,status,failure_code,revision,created_at,updated_at"
            " FROM conversation_conversation_turn WHERE tenant_id=:t AND owner_account_id=:a"
            " AND (turn_id=:id OR run_id=:id) LIMIT 2"
        ), {"t": tenant_id, "a": account_id, "id": identifier})).mappings().all()
        return dict(rows[0]) if len(rows) == 1 else None

    async def run(self, db, tenant_id: str, run_id: str):
        row = (await db.execute(text(
            "SELECT tenant_id,workspace_id,library_id,business_node_id,run_id,access_scope,private_account_id,conversation_id,"
            " aggregate_type,aggregate_id,status,run_type,last_event_seq,revision,max_steps,consumed_steps,error_code,created_at,updated_at"
            " FROM conversation_workflow_run WHERE tenant_id=:t AND run_id=:r"
        ), {"t": tenant_id, "r": run_id})).mappings().first()
        return dict(row) if row is not None else None

    async def events(self, db, tenant_id: str, run_id: str, after_seq: int, watermark: int):
        first = (await db.execute(text(
            "SELECT MIN(seq) FROM conversation_workflow_event WHERE tenant_id=:t AND run_id=:r"
        ), {"t": tenant_id, "r": run_id})).scalar()
        events = await WorkflowEventRepository("conversation").replay_from(
            db, tenant_id=tenant_id, run_id=run_id, from_seq=after_seq + 1, limit=16,
        )
        return int(first or watermark + 1), tuple(e for e in events if int(e["seq"]) <= watermark)
