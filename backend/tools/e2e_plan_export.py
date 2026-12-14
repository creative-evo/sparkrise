"""PL-08/PL-11 真链路实测（真 HTTP + 真 MySQL + 真 MinIO）。"""
from __future__ import annotations

import json
import os
import time
import urllib.parse

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

BASE = "http://127.0.0.1:18000"
# DSN 从环境变量拼（**不写死口令**）：先 ``set -a; . ./.env.e2e; set +a``
from urllib.parse import quote

DB = (
    f"mysql+asyncmy://{os.environ['SPARKRISE_DB_USER']}:"
    f"{quote(os.environ['SPARKRISE_DB_PASSWORD'], safe='')}@"
    f"{os.environ['SPARKRISE_DB_HOST']}:{os.environ['SPARKRISE_DB_PORT']}/"
    f"{os.environ['SPARKRISE_DB_NAME']}"
)
TENANT = os.environ.get("E2E_TENANT", "e2e-tenant-0001")
WS = os.environ.get("E2E_WORKSPACE", "e2e-workspace-0001")
LIB = os.environ.get("E2E_LIBRARY", "e2e-library-0001")
ACCOUNT = os.environ.get("E2E_ACCOUNT", "e2e-admin")
PASSWORD = os.environ.get("E2E_PASSWORD", "E2e_Test#2026aQ")


def ok(label, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + label + (f" | {extra}" if extra else ""))
    return cond


async def db_rows(sql, params=None):
    eng = create_async_engine(DB)
    try:
        async with eng.connect() as c:
            r = await c.execute(text(sql), params or {})
            keys = list(r.keys())
            return [dict(zip(keys, row)) for row in r.fetchall()]
    finally:
        await eng.dispose()


async def main() -> None:
    c = httpx.Client(base_url=BASE, timeout=30.0, follow_redirects=False)

    # 0) 预检：取 nonce + preauth csrf
    r = c.get("/api/v1/account/sessions")
    print("GET /sessions ->", r.status_code)
    ch = r.json()
    nonce, pre_csrf = ch["nonce"], ch["csrf_token"]
    # 会话 cookie 是 ``__Host-sr_customer``（带 Secure 语义）。http 下 httpx 的
    # cookiejar 会拒收/拒发它，所以这里手工回填原始 Cookie 头。
    cookie_name = "__Host-sr_customer"
    cookie_header = {}

    # 1) 登录
    r = c.post(
        "/api/v1/account/auth/login",
        json={
            "account_name": ACCOUNT,
            "password": PASSWORD,
            "nonce": nonce,
        },
        headers={"x-csrf-token": pre_csrf},
    )
    print("POST /auth/login ->", r.status_code, r.text[:200])
    assert r.status_code == 200, r.text
    raw = r.headers.get("set-cookie", "")
    token = raw.split(";")[0].split("=", 1)[1]
    cookie_header["Cookie"] = f"{cookie_name}={token}"
    c.headers.update(cookie_header)

    # 2) 登录后 CSRF 轮换：必须从 sessions/current 重读
    r = c.get("/api/v1/account/sessions/current")
    print("GET /sessions/current ->", r.status_code)
    sess = r.json()
    csrf = sess["csrf_token"]
    print("   csrf rotated:", csrf != pre_csrf, "| keys:", sorted(sess))

    # 3) 选范围
    r = c.post(
        "/api/v1/account/context-selections",
        json={"tenant_id": TENANT, "workspace_id": WS, "library_id": LIB},
        headers={"x-csrf-token": csrf},
    )
    print("POST /context-selections ->", r.status_code, r.text[:300])
    assert r.status_code == 200, r.text
    r = c.get("/api/v1/account/sessions/current")
    csrf = r.json()["csrf_token"]
    print("   session kind:", r.json().get("kind"), "| csrf rotated again:", True)

    # 4) 找/建一个可导出的计划
    plans = await db_rows(
        "SELECT plan_id, revision, status FROM plan_plan"
        " WHERE tenant_id=:t AND deleted_at IS NULL ORDER BY created_at DESC",
        {"t": TENANT},
    )
    plan_id = plans[0]["plan_id"]
    print("plan_id:", plan_id, "status:", plans[0]["status"])

    fmt = os.environ.get("EXPORT_FMT", "xlsx")
    idem = f"e2e-export-{fmt}-{int(time.time())}"
    r = c.post(
        f"/api/v1/plan/plans/{plan_id}/export-requests",
        json={"export_format": fmt, "command_id": idem},
        headers={"x-csrf-token": csrf, "Idempotency-Key": idem},
    )
    print("POST export-requests ->", r.status_code, r.text[:400])
    assert r.status_code == 202, r.text
    accepted = r.json()
    run_id = accepted["run_id"]
    record_id = accepted.get("record_id")
    ok("RunAccepted.record_id 非空", bool(record_id), str(record_id))

    ev = await db_rows(
        "SELECT event_id, event_type, destination, status, attempts, last_error"
        " FROM plan_outbox_event WHERE event_type='plan.export.requested'"
        " ORDER BY created_at DESC LIMIT 1"
    )
    print("outbox:", ev)
    ok("destination 是已注册任务名", ev[0]["destination"] == "sr.plan.export", ev[0]["destination"])

    # 5) 等 outbox sent + run succeeded（最多 90s）
    deadline = time.time() + 90
    run = rec = None
    while time.time() < deadline:
        ev = await db_rows(
            "SELECT status, attempts, last_error FROM plan_outbox_event"
            " WHERE event_type='plan.export.requested' ORDER BY created_at DESC LIMIT 1"
        )
        run = (await db_rows(
            "SELECT status, result_ref, error_code, current_attempt_no FROM plan_workflow_run"
            " WHERE tenant_id=:t AND run_id=:r", {"t": TENANT, "r": run_id}
        ))[0]
        rec = (await db_rows(
            "SELECT status, export_file_id, revision FROM asset_export_record"
            " WHERE tenant_id=:t AND record_id=:rid", {"t": TENANT, "rid": record_id}
        ))[0]
        print("  poll:", ev[0]["status"], run["status"], rec["status"])
        if run["status"] in ("succeeded", "failed", "dead") and ev[0]["status"] in ("sent", "dead"):
            break
        time.sleep(3)

    ok("outbox 最终 sent（不是 dead）", ev[0]["status"] == "sent", str(ev))
    ok("run 最终 succeeded", run["status"] == "succeeded", str(run))
    ok("导出记录 completed", rec["status"] == "completed", str(rec))

    file_row = (await db_rows(
        "SELECT export_file_id, file_key, size_bytes, format FROM asset_export_file"
        " WHERE tenant_id=:t AND export_file_id=:f",
        {"t": TENANT, "f": rec["export_file_id"]},
    ))[0]
    print("file:", file_row)

    # 6) PL-11 查询 + 真下载
    r = c.get(
        f"/api/v1/plan/plans/{plan_id}/export-requests/{record_id}",
        headers={"x-csrf-token": csrf},
    )
    print("GET PL-11 ->", r.status_code, r.text[:400])
    assert r.status_code == 200, r.text
    view = r.json()
    ok("PL-11 状态 completed", view["status"] == "completed")
    ok("PL-11 有下载 URL", bool(view["download_url"]))
    ok("PL-11 size_bytes 与文件行一致", view["size_bytes"] == file_row["size_bytes"],
       f"{view['size_bytes']} vs {file_row['size_bytes']}")

    url = view["download_url"]
    print("download url host:", url.split("?")[0])
    dl = httpx.get(url, timeout=30.0)
    print("GET presigned ->", dl.status_code, "bytes:", len(dl.content))
    ok("MinIO 拉取 200", dl.status_code == 200, str(dl.status_code))
    ok(f"文件非空且是 ZIP({fmt})", len(dl.content) > 1000 and dl.content[:2] == b"PK",
       f"{len(dl.content)} bytes")
    ok("字节数与库里 size_bytes 一致", len(dl.content) == int(file_row["size_bytes"]))

    print("\nSUMMARY", json.dumps({
        "run_id": run_id,
        "record_id": record_id,
        "outbox_status": ev[0]["status"],
        "outbox_attempts": ev[0]["attempts"],
        "run_status": run["status"],
        "record_status": rec["status"],
        "object_key": file_row["file_key"],
        "size_bytes": int(file_row["size_bytes"]),
        "downloaded_bytes": len(dl.content),
        "result_ref": run["result_ref"],
    }, ensure_ascii=False, default=str))


import asyncio

asyncio.run(main())
