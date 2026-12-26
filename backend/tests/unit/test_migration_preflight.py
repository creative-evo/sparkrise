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
    # CHG-013：185 + 4 张 insight_market_* = 189；FK 223 + 1 = 224。
    assert len(expected) == 189
    assert "distribution_credential_version" in expected
    assert sum(len(v["fks"]) for v in expected.values()) == 225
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


def _credential_env(monkeypatch, tmp_path, ca=True):
    """仓库外 owner-only 口令文件 + CA 文件的最小可用迁移环境。"""
    pwd = tmp_path / "sr_migrate.pwd"
    pwd.write_text("synthetic-pwd\n", encoding="utf-8")
    pwd.chmod(0o600)  # Linux 上 0644 会触发 owner-only 拒绝
    for k in ("SPARKRISE_DB_USER", "SPARKRISE_DB_PASSWORD_FILE", "SPARKRISE_DB_SSL_CA_FILE",
              "SPARKRISE_DB_SSL_CHECK_HOSTNAME", "SPARKRISE_ENVIRONMENT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SPARKRISE_DB_USER", "sr_migrate")
    monkeypatch.setenv("SPARKRISE_DB_PASSWORD_FILE", str(pwd))
    if ca:
        ca_file = tmp_path / "ca.pem"
        ca_file.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
        monkeypatch.setenv("SPARKRISE_DB_SSL_CA_FILE", str(ca_file))
    return tmp_path


def test_hostname_check_is_on_by_default(monkeypatch, tmp_path):
    """默认必须校验证书链与主机名，不因隔离环境自动放宽。"""
    _credential_env(monkeypatch, tmp_path)
    query = baseline._build_url().query
    assert query["ssl_check_hostname"] == "true"
    assert query["ssl_ca"]


def test_hostname_check_relaxable_only_in_declared_dev_staging(monkeypatch, tmp_path):
    """官方镜像自签证书无 SAN：显式 dev/staging 才允许放宽，且 CA 仍必填。"""
    _credential_env(monkeypatch, tmp_path)
    monkeypatch.setenv("SPARKRISE_DB_SSL_CHECK_HOSTNAME", "false")
    monkeypatch.setenv("SPARKRISE_ENVIRONMENT", "dev")
    assert baseline._build_url().query["ssl_check_hostname"] == "false"
    monkeypatch.setenv("SPARKRISE_ENVIRONMENT", "staging")
    assert baseline._build_url().query["ssl_check_hostname"] == "false"


@pytest.mark.parametrize("env", ["production", ""])
def test_hostname_check_relaxation_refused_in_production_or_unlabeled(monkeypatch, tmp_path, env):
    """生产（以及未声明环境）不许关主机名校验：不能靠漏设变量降级。"""
    _credential_env(monkeypatch, tmp_path)
    monkeypatch.setenv("SPARKRISE_DB_SSL_CHECK_HOSTNAME", "false")
    if env:
        monkeypatch.setenv("SPARKRISE_ENVIRONMENT", env)
    with pytest.raises(RuntimeError, match="主机名"):
        baseline._build_url()


def test_hostname_check_flag_must_be_boolean_text(monkeypatch, tmp_path):
    _credential_env(monkeypatch, tmp_path)
    monkeypatch.setenv("SPARKRISE_DB_SSL_CHECK_HOSTNAME", "0")
    with pytest.raises(RuntimeError, match="true or false"):
        baseline._build_url()


def test_relaxed_hostname_check_still_requires_ca(monkeypatch, tmp_path):
    """放宽只去主机名比对，不是退回明文：缺 CA 文件必须拒绝。"""
    _credential_env(monkeypatch, tmp_path, ca=False)
    monkeypatch.setenv("SPARKRISE_DB_SSL_CHECK_HOSTNAME", "false")
    monkeypatch.setenv("SPARKRISE_ENVIRONMENT", "dev")
    with pytest.raises(RuntimeError, match="CA"):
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


def test_66_expansion_is_a_separate_verified_inventory():
    expected = baseline.expected_schema(ROOT / "db", expanded=True)
    assert len(expected) == 195
    assert expected["asset_bv_source"]["indexes"]["idx_bv02_0"] == (
        ("tenant_id", "parse_id", "namespace_id"), True
    )
    assert expected["asset_asset_version"]["indexes"]["uk_asset_first_intent"] == (
        ("tenant_id", "first_intent_id"), True
    )
    assert expected["asset_object_manifest"]["columns"]["active_location_id"] == ("VARCHAR(150)", True)
    baseline.verify_schema(Inspector(expected), expected)
    broken = copy.deepcopy(expected)
    del broken["asset_chunk"]["columns"]["bv_source_id"]
    with pytest.raises(RuntimeError, match="column"):
        baseline.verify_schema(Inspector(broken), expected)
