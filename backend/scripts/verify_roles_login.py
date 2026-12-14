#!/usr/bin/env python
"""四角色登录验证：真实 HTTP 走 AC-01 → AC-04，逐角色对照契约矩阵。

## 流程（与前端一致）

1. ``GET /api/v1/account/sessions`` → ``{nonce, csrf_token}``（preauth 挑战）
2. ``POST /api/v1/account/auth/login`` + ``X-CSRF-Token`` → 会话 Cookie
3. ``GET /api/v1/account/context`` → ``capabilities[]``（服务端从
   ``account_role_capability`` 展开，不信客户端自报）

## 为什么必须比对契约矩阵

任务 1 写矩阵的唯一判据是 `deliverables/03` §1.1 的 4×8 表。
这里把「登录后服务端真的给出什么」与「契约说应该给什么」逐格对上，
不一致就打印差异并以非零码退出——不把「看起来都 200」当成功。

用法：

```bash
cd backend
set -a; . ./.env.e2e; set +a
PYTHONPATH=src ./.venv/Scripts/python.exe scripts/verify_roles_login.py
```
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

BASE = "http://127.0.0.1:18000"
PASSWORD = "E2e_Test#2026aQ"

#: `03` §1.1 契约矩阵（True = 应具备该能力）
CONTRACT: dict[str, dict[str, bool]] = {
    "admin": {
        "brand_profile": True, "asset_manage": True, "plan_manage": True,
        "content_edit": True, "publish": True, "data_view_export": True,
        "account_manage": True, "conversation_use": True,
    },
    "planner": {
        "brand_profile": True, "asset_manage": True, "plan_manage": True,
        "content_edit": True, "publish": True, "data_view_export": True,
        "account_manage": False, "conversation_use": True,
    },
    "editor": {
        "brand_profile": False, "asset_manage": True, "plan_manage": False,
        "content_edit": True, "publish": False, "data_view_export": False,
        "account_manage": False, "conversation_use": True,
    },
    "viewer": {
        "brand_profile": False, "asset_manage": False, "plan_manage": False,
        "content_edit": False, "publish": False, "data_view_export": True,
        "account_manage": False, "conversation_use": False,
    },
}

ACCOUNTS: tuple[tuple[str, str], ...] = (
    ("e2e-admin", "admin"),
    ("e2e-planner", "planner"),
    ("e2e-editor", "editor"),
    ("e2e-viewer", "viewer"),
)


def _session_cookie(client) -> dict[str, str]:
    """把会话 Cookie 显式放进请求头。

    会话 Cookie 名是 ``__Host-sr_customer``，DDL/契约要求带 ``Secure``；
    而 E2E 后端是 ``http://127.0.0.1:18000``（无 TLS），HTTP 客户端
    按 RFC 6265 不会在明文 HTTP 上回传 Secure Cookie。浏览器在
    ``localhost`` 上有特例，脚本没有——所以这里手动回填，
    避免把「Cookie 没带上」误判成「会话失效」。
    """
    if not client.cookies:
        return {}
    return {"Cookie": "; ".join(f"{k}={v}" for k, v in client.cookies.items())}


def main() -> int:
    import httpx

    results: list[dict[str, object]] = []
    mismatches: list[str] = []
    with httpx.Client(base_url=BASE, timeout=20.0) as client:
        for account_name, role in ACCOUNTS:
            row: dict[str, object] = {"account_name": account_name, "role": role}
            challenge = client.get("/api/v1/account/sessions")
            row["challenge_status"] = challenge.status_code
            if challenge.status_code != 200:
                row["error"] = f"GET /sessions {challenge.status_code} {challenge.text[:200]}"
                results.append(row)
                mismatches.append(f"{role}: 拿不到 preauth 挑战")
                continue
            ch = challenge.json()
            login = client.post(
                "/api/v1/account/auth/login",
                json={
                    "account_name": account_name,
                    "password": PASSWORD,
                    "nonce": ch["nonce"],
                    "tenant_id": "e2e-tenant-0001",
                },
                headers={"X-CSRF-Token": ch["csrf_token"]},
            )
            row["login_status"] = login.status_code
            if login.status_code != 200:
                row["error"] = f"POST /login {login.status_code} {login.text[:300]}"
                results.append(row)
                mismatches.append(f"{role}: 登录 {login.status_code}")
                continue

            current = client.get(
                "/api/v1/account/sessions/current", headers=_session_cookie(client)
            )
            row["current_session_status"] = current.status_code
            ctx = client.get("/api/v1/account/context", headers=_session_cookie(client))
            row["context_status"] = ctx.status_code
            if ctx.status_code != 200:
                row["error"] = f"GET /context {ctx.status_code} {ctx.text[:300]}"
                results.append(row)
                mismatches.append(f"{role}: /context {ctx.status_code}")
                continue
            data = ctx.json()["data"] if "data" in ctx.json() else ctx.json()
            caps = sorted(data.get("capabilities") or [])
            row["capabilities"] = caps
            login_body = login.json()
            if "data" in login_body:  # 统一的 {code,message,data} 信封
                login_body = login_body["data"]
            row["login_roles"] = login_body.get("roles")
            row["login_capabilities"] = sorted(login_body.get("capabilities") or [])
            row["permission_version"] = data.get("permission_version")
            row["tenant_id"] = data.get("tenant_id")

            expected = {c for c, v in CONTRACT[role].items() if v}
            got = set(caps)
            row["missing"] = sorted(expected - got)
            row["extra"] = sorted(got - expected)
            if expected != got:
                mismatches.append(
                    f"{role}: 缺 {sorted(expected - got)} 多 {sorted(got - expected)}"
                )
            results.append(row)
            client.cookies.clear()

    print(json.dumps(results, ensure_ascii=False, indent=2))
    print("\n=== 8×4 对照表（行=能力，列=角色；期望/实际/判定）===")
    by_role = {str(r["role"]): r for r in results}
    header = f"{'capability':<20}" + "".join(f"{r:<26}" for r in ("admin", "planner", "editor", "viewer"))
    print(header)
    for cap, _ in CONTRACT["admin"].items():
        cells = []
        for role in ("admin", "planner", "editor", "viewer"):
            want = CONTRACT[role][cap]
            row = by_role.get(role, {})
            got = cap in set(row.get("capabilities") or [])  # type: ignore[arg-type]
            cells.append(
                f"{'是' if want else '否'}/{'是' if got else '否'}/{'OK' if want == got else '差异'}"
            )
        print(f"{cap:<20}" + "".join(f"{c:<26}" for c in cells))
    print("（每格 = 期望/实际/判定）")

    print("\n=== 逐项对照（契约 vs 实际）===")
    for row in results:
        if "capabilities" not in row:
            continue
        role = str(row["role"])
        got = set(row["capabilities"])  # type: ignore[arg-type]
        print(f"\n[{role}] 登录 {row['login_status']} / context {row['context_status']}")
        for cap, should in CONTRACT[role].items():
            have = cap in got
            flag = "OK " if have == should else "差异"
            print(f"  {flag} {cap:<20} 契约={'是' if should else '否'} 实际={'是' if have else '否'}")

    print("\n=== 结论 ===")
    if mismatches:
        print("不一致：")
        for m in mismatches:
            print("  -", m)
        return 1
    print("四账号全部 200，capabilities 与契约矩阵逐项一致（4 角色 × 8 能力 = 32 格）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
