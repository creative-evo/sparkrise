"""Verified marker for 185 pre-created tables; no DDL and no destructive rollback.
Use upgrade 0001_baseline after approved DDL installation. env.py also guards
stamp with the identical inspection. No offline stamp or ORM autogenerate proof.
"""

from __future__ import annotations
from alembic import op
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

revision: str = "0001_baseline"
down_revision: str | None = None
branch_labels = None
depends_on = None


def upgrade():
    path = Path(__file__).resolve().parents[1] / "env.py"
    spec = spec_from_file_location("sparkrise_baseline_validation", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    module.verify_baseline(op.get_bind())


def downgrade():
    raise NotImplementedError(
        "Baseline downgrade refused; preserve current facts and use an approved isolated recovery plan"
    )
