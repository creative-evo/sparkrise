"""Read AC21 receipt state through the account owner, never generic app SQL."""

from sqlalchemy import text

from sparkrise.common.contracts.observations import ObservedRun, ReadScope, ResourceScope
from sparkrise.common.db import read_snapshot
from sparkrise.common.workflow_read import snapshot


class AccountRunObservation:
    def __init__(self, engine):
        self._engine = engine

    async def read(self, scope: ReadScope, run_id: str, after_seq: int | None = None) -> ObservedRun | None:
        if not scope.is_current() or "account_manage" not in scope.capabilities:
            return None
        async with read_snapshot(self._engine) as db:
            row = (await db.execute(text(
                "SELECT tenant_id,status,revision,created_at,updated_at FROM account_recharge_order"
                " WHERE tenant_id=:t AND order_id=:r"
            ), {"t": scope.tenant_id, "r": run_id})).mappings().first()
        if row is None:
            return None
        row = dict(row)
        row.update(run_type="account.refund", stage="refund", terminal=row["status"] in {"refunded", "cancelled", "closed", "failed"})
        return ObservedRun(ResourceScope(scope.tenant_id, None, None, None), snapshot("account", run_id, row))
