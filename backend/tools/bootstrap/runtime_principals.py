"""25 sec.25 plan-only runtime identity validation. No connections or SQL apply."""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import re
from pathlib import Path

ACCOUNTS = dict(
    zip(
        (
            "web",
            "control",
            "worker-interactive-coordinator",
            "worker-interactive-provider",
            "worker-batch-coordinator",
            "worker-batch-provider",
            "worker-media",
            "worker-integration",
        ),
        ("sr_web", "sr_control", "sr_w_ic", "sr_w_ip", "sr_w_bc", "sr_w_bp", "sr_w_media", "sr_w_integration"),
        strict=True,
    )
)


def exact(obj, keys):
    if not isinstance(obj, dict) or set(obj) != set(keys.split()):
        raise ValueError("unexpected keys")
    return obj


def unique(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate JSON key")
        result[k] = v
    return result


def token(v):
    return isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_.:/-]{1,160}", v) is not None


def inventory(db):
    result = {}
    for path in sorted(db.glob("ddl-DB-*.sql")):
        for table, body in re.findall(
            r"CREATE TABLE IF NOT EXISTS `([^`]+)` \((.*?)\) ENGINE=", path.read_text(encoding="utf-8"), re.S
        ):
            if table in result:
                raise ValueError("duplicate table")
            result[table] = set(re.findall(r"^  `([^`]+)` ", body, re.M))
    # CHG-013：W0 DBT-095~098 新增 4 张 insight_market_* 表（185 + 4 = 189）。
    if len(result) != 189 or any(not c for c in result.values()):
        raise ValueError("expected 189 activated tables")
    return result


def validate(raw, tables):
    if len(raw) > 1024 * 1024:
        raise ValueError("manifest exceeds 1 MiB")
    m = exact(
        json.loads(raw.decode("utf-8"), object_pairs_hook=unique),
        "schema_version environment release_id target_db table_inventory_hash schema_heads principals approved_plan_ref",
    )
    canonical = json.dumps({k: sorted(v) for k, v in sorted(tables.items())}, separators=(",", ":"))
    if (
        m["schema_version"] != "db-permission.v1"
        or m["target_db"] != "sparkrise"
        or m["table_inventory_hash"] != hashlib.sha256(canonical.encode()).hexdigest()
    ):
        raise ValueError("wrong schema/database/inventory")
    if m["environment"] not in {"dev", "test", "staging", "production"} or not all(
        token(m[k]) for k in ("release_id", "approved_plan_ref")
    ):
        raise ValueError("invalid deployment metadata")
    if not isinstance(m["schema_heads"], list) or not m["schema_heads"] or not all(token(v) for v in m["schema_heads"]):
        raise ValueError("schema heads required")
    if not isinstance(m["principals"], list) or len(m["principals"]) != 8:
        raise ValueError("eight workloads required")
    seen = set()
    for p in m["principals"]:
        exact(p, "workload mysql_account host_constraint secret_ref version table_grants")
        w = p["workload"]
        if w not in ACCOUNTS or w in seen or p["mysql_account"] != ACCOUNTS[w]:
            raise ValueError("wrong or duplicate principal")
        seen.add(w)
        if not isinstance(p["host_constraint"], str):
            raise ValueError("Host constraint must be a string")
        a = ipaddress.ip_address(p["host_constraint"])
        if not (a.is_private or a.is_loopback) or a.is_unspecified or a.is_multicast:
            raise ValueError("exact private host required; no wildcard")
        if not all(token(p[k]) for k in ("secret_ref", "version")):
            raise ValueError("Secret reference/version required")
        if not isinstance(p["table_grants"], list) or len(p["table_grants"]) > len(tables):
            raise ValueError("invalid grants")
        used = set()
        for g in p["table_grants"]:
            exact(g, "table select_columns insert_columns update_columns delete_allowed reason_operation_keys")
            t = g["table"]
            if t not in tables or t in used:
                raise ValueError("unknown or duplicate table")
            used.add(t)
            for key in ("select_columns", "insert_columns", "update_columns"):
                cols = g[key]
                if (
                    not isinstance(cols, list)
                    or not all(isinstance(c, str) for c in cols)
                    or len(cols) != len(set(cols))
                    or not set(cols) <= tables[t]
                ):
                    raise ValueError("invalid column scope")
            reasons = g["reason_operation_keys"]
            if (
                type(g["delete_allowed"]) is not bool
                or not isinstance(reasons, list)
                or not 1 <= len(reasons) <= 128
                or not all(token(v) for v in reasons)
            ):
                raise ValueError("invalid delete/operation scope")
    return {
        "mode": "plan-only",
        "applied": False,
        "tls_required": True,
        "manifest_sha256": hashlib.sha256(raw).hexdigest(),
        "workloads": sorted(seen),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    try:
        with args.manifest.open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
        report = validate(raw, inventory(Path(__file__).resolve().parents[3] / "db"))
    except (ValueError, TypeError, KeyError, OSError):
        parser.exit(2, "Invalid principal plan; no credentials logged.\n")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
