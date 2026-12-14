import copy
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location("sparkrise_baseline_validation", ROOT / "db/migrations/env.py")
baseline = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(baseline)


class Inspector:
    def __init__(self, schema):
        self.schema = schema

    def get_table_names(self):
        return [*self.schema, "alembic_version"]

    def get_columns(self, t):
        return [dict(name=n, type=v[0], nullable=v[1]) for n, v in self.schema[t]["columns"].items()]

    def get_pk_constraint(self, t):
        return {"constrained_columns": self.schema[t]["pk"]}

    def get_indexes(self, t):
        return [dict(name=n, column_names=v[0], unique=v[1]) for n, v in self.schema[t]["indexes"].items()]

    def get_foreign_keys(self, t):
        return [
            dict(name=n, constrained_columns=v[0], referred_table=v[1], referred_columns=v[2])
            for n, v in self.schema[t]["fks"].items()
        ]


def test_real_frozen_inventory_is_complete():
    expected = baseline.expected_schema(ROOT / "db")
    assert len(expected) == 185
    assert "distribution_credential_version" in expected
    assert sum(len(v["fks"]) for v in expected.values()) == 223
    baseline.verify_schema(Inspector(expected), expected)


@pytest.mark.parametrize(
    "defect", ["empty", "missing_table", "extra_table", "column", "type", "nullable", "pk", "index", "fk"]
)
def test_incomplete_schema_refuses_marker(defect):
    expected = {
        "example": dict(
            columns={"id": ("BIGINT UNSIGNED", False)},
            pk=("id",),
            indexes={"uk_id": (("id",), True)},
            fks={"fk_id": (("id",), "example", ("id",))},
        )
    }
    broken = copy.deepcopy(expected)
    if defect in {"empty", "missing_table"}:
        broken.clear()
    if defect == "extra_table":
        broken["extra"] = copy.deepcopy(expected["example"])
    if defect == "column":
        broken["example"]["columns"].clear()
    if defect == "type":
        broken["example"]["columns"]["id"] = ("VARCHAR(150)", False)
    if defect == "nullable":
        broken["example"]["columns"]["id"] = ("BIGINT UNSIGNED", True)
    if defect == "pk":
        broken["example"]["pk"] = ()
    if defect == "index":
        broken["example"]["indexes"].clear()
    if defect == "fk":
        broken["example"]["fks"].clear()
    with pytest.raises(RuntimeError):
        baseline.verify_schema(Inspector(broken), expected)


def test_migration_identity_is_not_warning_only(monkeypatch):
    monkeypatch.setenv("SPARKRISE_DB_USER", "root")
    with pytest.raises(RuntimeError, match="sr_migrate"):
        baseline._build_url()


def test_cascade_fk_is_not_equivalent_to_restrict():
    expected = {
        "example": dict(
            columns={"id": ("BIGINT", False)}, pk=("id",), indexes={}, fks={"fk_id": (("id",), "example", ("id",))}
        )
    }
    inspector = Inspector(expected)
    inspector.get_foreign_keys = lambda _: [
        dict(
            name="fk_id",
            constrained_columns=["id"],
            referred_table="example",
            referred_columns=["id"],
            options={"ondelete": "CASCADE"},
        )
    ]
    with pytest.raises(RuntimeError, match="action"):
        baseline.verify_schema(inspector, expected)


def test_real_mysql_type_objects_keep_unsigned_precision_and_boolean_alias():
    from sqlalchemy.dialects.mysql import BIGINT, DATETIME, TINYINT

    assert baseline.normalize_type(BIGINT(unsigned=True)) == "BIGINTUNSIGNED"
    assert baseline.normalize_type(DATETIME(fsp=6)) == "DATETIME(6)"
    assert baseline.normalize_type(TINYINT(display_width=1)) == baseline.normalize_type("BOOL")


def test_same_table_name_in_other_database_is_not_equivalent():
    expected = {
        "example": dict(
            columns={"id": ("BIGINT", False)}, pk=("id",), indexes={}, fks={"fk_id": (("id",), "example", ("id",))}
        )
    }
    inspector = Inspector(expected)
    inspector.get_foreign_keys = lambda _: [
        dict(
            name="fk_id",
            constrained_columns=["id"],
            referred_table="example",
            referred_schema="other_db",
            referred_columns=["id"],
        )
    ]
    with pytest.raises(RuntimeError, match="database boundary"):
        baseline.verify_schema(inspector, expected)
