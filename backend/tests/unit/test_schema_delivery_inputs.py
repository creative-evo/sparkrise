import copy
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location(
    "principals_validation", ROOT / "backend/tools/bootstrap/runtime_principals.py"
)
principals = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(principals)


def test_generator_uses_deliverable_input_and_inventory():
    source = (ROOT / "tools/schema/gen_ddl.py").read_text(encoding="utf-8")
    assert 'FK_JSON = ROOT / "db" / "schema" / "expanded_foreign_keys.json"' in source
    frozen = ROOT / "db/schema/expanded_foreign_keys.json"
    assert json.loads(frozen.read_text(encoding="utf-8"))
    historical = ROOT / "archive/process-docs/run-audits/wl096-modular-monolith/expanded_foreign_keys.json"
    if historical.exists():
        assert frozen.read_bytes() == historical.read_bytes()
    # CHG-013：W0 DBT-095~098 新增 4 张 insight_market_* 表（185 + 4 = 189）。
    assert len(principals.inventory(ROOT / "db")) == 189


def plan():
    tables = {"asset_example": {"asset_id", "revision"}}
    digest = hashlib.sha256(b'{"asset_example":["asset_id","revision"]}').hexdigest()
    m = dict(
        schema_version="db-permission.v1",
        environment="production",
        release_id="test",
        target_db="sparkrise",
        table_inventory_hash=digest,
        schema_heads=["0001_baseline"],
        approved_plan_ref="approval-test",
        principals=[],
    )
    for w, account in principals.ACCOUNTS.items():
        m["principals"].append(
            dict(
                workload=w,
                mysql_account=account,
                host_constraint="10.0.0.1",
                secret_ref="db/test",
                version="v1",
                table_grants=[
                    dict(
                        table="asset_example",
                        select_columns=["asset_id"],
                        insert_columns=[],
                        update_columns=[],
                        delete_allowed=False,
                        reason_operation_keys=["test-operation"],
                    )
                ],
            )
        )
    return m, tables


def test_principal_plan_does_not_apply():
    m, tables = plan()
    result = principals.validate(json.dumps(m).encode(), tables)
    assert result["applied"] is False and result["tls_required"] is True


@pytest.mark.parametrize("case", ["password", "host", "host_type", "column", "table", "account", "extra", "duplicate"])
def test_principal_plan_rejects_unsafe_scope(case):
    m, tables = plan()
    p = m["principals"][0]
    if case == "password":
        p["password"] = "forbidden-value"
    if case == "host":
        p["host_constraint"] = "%"
    if case == "host_type":
        p["host_constraint"] = 1
    if case == "column":
        p["table_grants"][0]["select_columns"] = ["*"]
    if case == "table":
        p["table_grants"][0]["table"] = "asset_%"
    if case == "account":
        p["mysql_account"] = "root"
    if case == "extra":
        m["unrecognized"] = True
    if case == "duplicate":
        m["principals"][1] = copy.deepcopy(p)
    with pytest.raises(ValueError):
        principals.validate(json.dumps(m).encode(), tables)
