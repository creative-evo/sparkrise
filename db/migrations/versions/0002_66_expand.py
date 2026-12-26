"""Verify the separately installed 66 expansion without executing DDL."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from alembic import op

revision = "0002_66_expand"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade():
    path = Path(__file__).resolve().parents[1] / "env.py"
    spec = spec_from_file_location("sparkrise_baseline_validation", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    module.verify_baseline(op.get_bind(), expanded=True)


def downgrade():
    raise NotImplementedError("Preserve verified locations and bindings during rollback")
