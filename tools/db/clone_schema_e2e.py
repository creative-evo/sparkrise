"""把业务库的**表结构**克隆到独立 E2E 库（不复制任何数据）。

为什么需要它：
- E2E 必须能自由读写，但**绝不允许碰 `sparkrise` 业务库**。
- 本机没有 `mysqldump`（Windows + 无 MySQL 客户端），所以用 pymysql 逐表
  `SHOW CREATE TABLE` + `CREATE` 的方式复制结构。

用法（口令从环境变量读，不落盘）::

    SR_DB_PASSWORD='...' python tools/db/clone_schema_e2e.py \
        --src sparkrise --dst sparkrise_e2e

默认 host/port/user 见下方 argparse 默认值；`--dst` 已存在时只补缺表，
已存在的表**不重建**（除非 `--drop`），避免误删 E2E 里的测试数据。
"""

from __future__ import annotations

import argparse
import os
import sys

import pymysql


def _conn(host: str, port: int, user: str, password: str, db: str | None = None):
    return pymysql.connect(
        host=host,
        port=port,
        user=user,
        password=password,
        database=db,
        charset="utf8mb4",
        autocommit=True,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default=os.environ.get("SR_DB_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("SR_DB_PORT", "3306")))
    ap.add_argument("--user", default=os.environ.get("SR_DB_USER", "sr_migrate"))
    ap.add_argument("--src", default="sparkrise")
    ap.add_argument("--dst", default="sparkrise_e2e")
    ap.add_argument(
        "--drop",
        action="store_true",
        help="先 DROP 目标库再重建（会丢 E2E 测试数据，谨慎）",
    )
    args = ap.parse_args(argv)

    password = os.environ.get("SR_DB_PASSWORD")
    if not password:
        print("ERROR: 环境变量 SR_DB_PASSWORD 未设置", file=sys.stderr)
        return 2

    # 1. 建库（utf8mb4 / utf8mb4_0900_ai_ci 与业务库保持一致）
    root = _conn(args.host, args.port, args.user, password)
    with root.cursor() as cur:
        if args.drop:
            cur.execute(f"DROP DATABASE IF EXISTS `{args.dst}`")
        cur.execute(
            f"CREATE DATABASE IF NOT EXISTS `{args.dst}` "
            "CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
        )
    root.close()

    # 2. 取源库表名
    src = _conn(args.host, args.port, args.user, password, args.src)
    with src.cursor() as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema=%s AND table_type='BASE TABLE' ORDER BY table_name",
            (args.src,),
        )
        src_tables = [r[0] for r in cur.fetchall()]
    src.close()

    # 3. 目标库已存在的表
    dst = _conn(args.host, args.port, args.user, password, args.dst)
    with dst.cursor() as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema=%s AND table_type='BASE TABLE'",
            (args.dst,),
        )
        dst_tables = {r[0] for r in cur.fetchall()}

    # 4. 逐表复制结构。外键先关掉，避免创建顺序问题。
    created, skipped, failed = 0, 0, []
    src = _conn(args.host, args.port, args.user, password, args.src)
    with src.cursor() as scur, dst.cursor() as dcur:
        dcur.execute("SET FOREIGN_KEY_CHECKS=0")
        for table in src_tables:
            if table in dst_tables:
                skipped += 1
                continue
            scur.execute(f"SHOW CREATE TABLE `{table}`")
            row = scur.fetchone()
            ddl = row[1]
            try:
                dcur.execute(ddl)
                created += 1
            except Exception as exc:  # noqa: BLE001
                failed.append((table, str(exc)[:200]))
        dcur.execute("SET FOREIGN_KEY_CHECKS=1")
    src.close()
    dst.close()

    # 5. 校验
    chk = _conn(args.host, args.port, args.user, password)
    with chk.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema=%s AND table_type='BASE TABLE'",
            (args.dst,),
        )
        dst_count = cur.fetchone()[0]
    chk.close()

    print(f"源库 {args.src}: {len(src_tables)} 表")
    print(f"新建 {created}，已存在跳过 {skipped}，失败 {len(failed)}")
    for t, e in failed:
        print(f"  FAILED {t}: {e}")
    print(f"目标库 {args.dst}: {dst_count} 表")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
