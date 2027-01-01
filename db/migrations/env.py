"""Checked baseline for pre-created DDL. No ORM autogenerate contract.
Both upgrade and stamp run the same online preflight before version writes.
Offline baseline stamping cannot prove a schema and is rejected.
"""

from __future__ import annotations
import os
import re
import stat
from pathlib import Path
from alembic import context
from sqlalchemy import URL, create_engine, inspect, pool
from sqlalchemy.dialects import mysql

ROOT = Path(__file__).resolve().parents[2]


def _build_url():
    if (
        os.environ.get("SPARKRISE_DB_USER") != "sr_migrate"
        or os.environ.get("SPARKRISE_DB_NAME", "sparkrise") != "sparkrise"
    ):
        raise RuntimeError("Migration requires sr_migrate and sparkrise")
    path = Path(os.environ.get("SPARKRISE_DB_PASSWORD_FILE", ""))
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 4096:
        raise RuntimeError("A bounded, external read-only password file is required")
    if ROOT == path.resolve() or ROOT in path.resolve().parents:
        raise RuntimeError("Credential file must be outside repository")
    if os.name != "nt" and path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise RuntimeError("Credential file must be owner-only")
    password = path.read_text(encoding="utf-8").removesuffix("\n").removesuffix("\r")
    if not password or "\n" in password or "\r" in password:
        raise RuntimeError("Invalid password file shape")
    ca = Path(os.environ.get("SPARKRISE_DB_SSL_CA_FILE", ""))
    if not ca.is_file():
        raise RuntimeError("Verified MySQL TLS CA file required")
    return URL.create(
        "mysql+pymysql",
        username="sr_migrate",
        password=password,
        host=os.environ.get("SPARKRISE_DB_HOST", "127.0.0.1"),
        port=int(os.environ.get("SPARKRISE_DB_PORT", "3306")),
        database="sparkrise",
        query=_tls_query(ca),
    )


def _tls_query(ca):
    """MySQL TLS 参数。**默认强制校验证书链与主机名**，不得静默放宽。

    为什么留一个显式放宽口：MySQL 8.4 官方镜像的自签证书由 entrypoint 用随机
    序列生成，CN 自动生成且**不含 SAN**（compose.infra.yml 也没给 mysqld 传
    --ssl-ca/--ssl-cert/--ssl-key），所以「CA 已锁但仍按主机名校验」在隔离
    环境必然失败。放宽必须同时满足两个条件：
      1) `SPARKRISE_DB_SSL_CHECK_HOSTNAME=false` 显式给出（默认 true）；
      2) `SPARKRISE_ENVIRONMENT` 显式为 dev/staging —— 生产迁移必须校验主机名。
    放宽只去掉主机名比对，`ssl_ca` 仍然必填且始终校验证书链，不是退回明文。
    """
    flag = os.environ.get("SPARKRISE_DB_SSL_CHECK_HOSTNAME", "true").strip().lower()
    if flag not in {"true", "false"}:
        raise RuntimeError("SPARKRISE_DB_SSL_CHECK_HOSTNAME must be true or false")
    if flag == "false" and os.environ.get("SPARKRISE_ENVIRONMENT", "") not in {"dev", "staging"}:
        raise RuntimeError(
            "ssl_check_hostname=false 仅允许显式 SPARKRISE_ENVIRONMENT=dev/staging；"
            "生产迁移必须校验主机名"
        )
    return {"charset": "utf8mb4", "ssl_ca": str(ca), "ssl_check_hostname": flag}


def expected_schema(db, *, expanded=False):
    result = {}
    sql = "\n".join(p.read_text(encoding="utf-8") for p in sorted(db.glob("ddl-*.sql")))
    extension = ""
    if expanded:
        extension = (db / "migrations" / "66-expand.sql").read_text(encoding="utf-8")
        sql += "\n" + extension
    columns_pattern = r"^  `([^`]+)` ([A-Z]+(?:\([^)]*\))?(?: UNSIGNED)?)([^\n]*)"
    for table, body in re.findall(
        r"CREATE TABLE IF NOT EXISTS `([^`]+)` \((.*?)\) ENGINE=", sql, re.S
    ):
        if table in result:
            raise RuntimeError("Duplicate DDL table")
        cols = {
            n: (t, "NOT NULL" not in tail)
            for n, t, tail in re.findall(columns_pattern, body, re.M)
        }
        pk = re.search(r"PRIMARY KEY \(([^)]+)\)", body)
        indexes = {
            n: (tuple(col.strip().strip("`") for col in c.split(",")), bool(u))
            for u, n, c in re.findall(r"(UNIQUE )?KEY `([^`]+)` \(([^)]+)\)", body)
        }
        result[table] = {
            "columns": cols,
            "pk": tuple(re.findall(r"`([^`]+)`", pk[1])) if pk else (),
            "indexes": indexes,
            "fks": {},
        }
        for n, c, rt, rc in re.findall(
            r"CONSTRAINT `([^`]+)` FOREIGN KEY \(([^)]+)\) REFERENCES `([^`]+)` \(([^)]+)\)",
            body,
        ):
            result[table]["fks"][n] = (
                tuple(re.findall(r"`([^`]+)`", c)),
                rt,
                tuple(re.findall(r"`([^`]+)`", rc)),
            )
    for t, n, c, rt, rc in re.findall(
        r"ALTER TABLE `([^`]+)` ADD CONSTRAINT `([^`]+)` FOREIGN KEY \(([^)]+)\) REFERENCES `([^`]+)` \(([^)]+)\)",
        sql,
    ):
        result[t]["fks"][n] = (
            tuple(re.findall(r"`([^`]+)`", c)),
            rt,
            tuple(re.findall(r"`([^`]+)`", rc)),
        )
    # CHG-013：W0 DBT-095~098 新增 4 张 insight_market_* 表（185 + 4 = 189）。
    if expanded:
        changed = set()
        for table, changes in re.findall(r"ALTER TABLE \x60(\w+)\x60 ([^;]+);", extension):
            spec = result[table]
            for col, dtype in re.findall(r"ADD COLUMN \x60(\w+)\x60 ([A-Z]+\(\d+\))", changes):
                spec["columns"][col] = (dtype, True)
                changed.add((table, col))
            for unique, idx, cols in re.findall(r"ADD (UNIQUE )?KEY (\w+) \(([^)]+)\)", changes):
                spec["indexes"][idx] = (tuple(c.strip() for c in cols.split(",")), bool(unique))
        # 66-expand 的 ADD COLUMN 清单：first_intent_id、bv_source_id、bv_chunk_id、
        # active_location_id、brandvault_edit_id 共 5 列（asset_parse_task 的
        # points_reservation_id/points_reserved 已进 DB-03 基线，不再由 66-expand 添加）。
        if len(changed) != 5:
            raise RuntimeError("Incomplete 66 column inventory")
    if len(result) != (195 if expanded else 189) or any(not v["columns"] for v in result.values()):
        raise RuntimeError("Invalid activated baseline inventory")
    return result


def normalize_type(value):
    # Generic str(TypeEngine) drops MySQL UNSIGNED/fsp. Compile with its dialect.
    rendered = (
        value.compile(dialect=mysql.dialect())
        if hasattr(value, "compile")
        else str(value)
    )
    rendered = rendered.upper().replace("INTEGER", "INT").replace(" ", "")
    return "TINYINT(1)" if rendered in {"BOOL", "BOOLEAN"} else rendered


def verify_schema(inspector, expected):
    actual = set(inspector.get_table_names()) - {"alembic_version"}
    if actual != set(expected):
        raise RuntimeError("Baseline table inventory differs; refusing version write")
    for table, spec in expected.items():
        columns = {
            c["name"]: (normalize_type(c["type"]), c["nullable"])
            for c in inspector.get_columns(table)
        }
        required = {
            n: (normalize_type(t), nullable)
            for n, (t, nullable) in spec["columns"].items()
        }
        if columns != required:
            raise RuntimeError("Baseline column/type/nullability differs: " + table)
        if (
            tuple(inspector.get_pk_constraint(table)["constrained_columns"])
            != spec["pk"]
        ):
            raise RuntimeError("Baseline primary key differs: " + table)
        indexes = {
            i["name"]: (tuple(i["column_names"]), bool(i["unique"]))
            for i in inspector.get_indexes(table)
        }
        if any(indexes.get(n) != v for n, v in spec["indexes"].items()):
            raise RuntimeError("Baseline required index differs: " + table)
        actual_fks = inspector.get_foreign_keys(table)
        for fk in actual_fks:
            if fk.get("referred_schema") not in {None, "sparkrise"}:
                raise RuntimeError("Baseline FK crosses database boundary: " + table)
            options = fk.get("options", {})
            if any(
                (options.get(action) or "RESTRICT").upper()
                not in {"RESTRICT", "NO ACTION"}
                for action in ("ondelete", "onupdate")
            ):
                raise RuntimeError("Baseline FK action differs: " + table)
        fks = {
            f["name"]: (
                tuple(f["constrained_columns"]),
                f["referred_table"],
                tuple(f["referred_columns"]),
            )
            for f in actual_fks
        }
        if fks != spec["fks"]:
            raise RuntimeError("Baseline FK inventory differs: " + table)


def verify_baseline(connection, *, expanded=False):
    if connection.dialect.name != "mysql":
        raise RuntimeError("Baseline requires MySQL")
    inspector = inspect(connection)
    verify_schema(inspector, expected_schema(ROOT / "db", expanded=expanded))
    if expanded:
        for table, rule in (
            ("asset_bv_brand_binding", "confirmed_revisionisnullorconfirmed_revision<=desired_revision"),
            ("asset_chunk", "bv_source_idisnull=bv_chunk_idisnull"),
        ):
            checks = inspector.get_check_constraints(table)
            if not any(re.sub(r"[\s()`]", "", c["sqltext"].lower()) == rule for c in checks):
                raise RuntimeError("Missing 66 check constraint: " + table)


def run():
    if context.is_offline_mode():
        raise RuntimeError("Offline baseline cannot verify existing schema; refused")
    engine = create_engine(_build_url(), poolclass=pool.NullPool, hide_parameters=True)
    try:
        with engine.connect() as connection:
            # Both upgrade and stamp must verify the requested inventory before version writes.
            try:
                target = context.get_revision_argument()
            except KeyError:
                # Read-only Alembic commands (current/history) have no destination.
                target = ("0002_66_expand" if inspect(connection).has_table("asset_object_location")
                          else "0001_baseline")
            if isinstance(target, (list, tuple)):
                if len(target) != 1:
                    raise RuntimeError("Require one schema target")
                target = target[0]
            if target not in {"0001_baseline", "0002_66_expand"}:
                raise RuntimeError("Unsupported schema target")
            verify_baseline(connection, expanded=target == "0002_66_expand")
            connection.rollback()  # end inspection's implicit read transaction
            context.configure(connection=connection, target_metadata=None)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if "config" in vars(context) and __name__ != "sparkrise_baseline_validation":
    run()
