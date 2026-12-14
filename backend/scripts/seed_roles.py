#!/usr/bin/env python
"""E2E 四角色账号与角色能力矩阵种子（幂等；可重复执行）。

## 为什么有它

真浏览器全局验收要同时以 admin / planner / editor / viewer 四个角色登录，
而 `sparkrise_e2e` 库里初始只有 ``e2e-admin`` 与 admin 一个角色的 8 行能力，
``account_role_capability`` 缺 planner/editor/viewer 的 24 行 ——
中间件读表判权（表缺行 = 没有该能力），缺角色的账号登录后所有业务接口 403。

## 做什么

1. **角色能力矩阵 32 行**（`03` §1.1 四角色 × 八能力）。
   复用 `RoleCapabilityRepository.seed_defaults()`（开通事务同一份实现），
   幂等：``WHERE NOT EXISTS`` 只补缺行，**不覆盖**已有行。
2. **三个账号 + 三行成员关系**（planner / editor / viewer）。
   口令哈希走 `account.application.password_service.hash_password`（Argon2id），
   不手写哈希；账号用 `AccountRepository.create_account`，
   成员关系用 `InvitationRepository.create_membership`（AC-17 同一份实现）。

## 幂等

- 能力行：唯一键 ``uk (tenant, role, capability)`` + ``WHERE NOT EXISTS``
- 账号：按 ``account_name`` 先查，存在即跳过
- 成员：``create_membership`` 自身按 ``(tenant, account, active)`` 查重

## 用法

```bash
cd backend
set -a; . ./.env.e2e; set +a
PYTHONPATH=src ./.venv/Scripts/python.exe scripts/seed_roles.py            # dry-run：只打印计划
PYTHONPATH=src ./.venv/Scripts/python.exe scripts/seed_roles.py --apply    # 真写
```
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

#: 验收租户（`sparkrise_e2e` 里已由开通流程建好）
TENANT_ID = "e2e-tenant-0001"
#: 与现有 ``e2e-admin`` 同一口令，便于验收脚本复用
PASSWORD = "E2e_Test#2026aQ"

#: 要补的账号（登录名 → 角色）。admin 已存在，不在本脚本范围内。
ACCOUNTS: tuple[tuple[str, str, str], ...] = (
    ("e2e-planner", "planner", "E2E 规划员"),
    ("e2e-editor", "editor", "E2E 编辑"),
    ("e2e-viewer", "viewer", "E2E 只读"),
)


async def _run(apply: bool) -> int:
    from sparkrise.common.config.settings import get_settings
    from sparkrise.common.db import build_engine, dispose, session_scope
    from sparkrise.modules.account.application.password_service import hash_password
    from sparkrise.modules.account.infrastructure.persistence.invitation_repository import (
        InvitationRepository,
    )
    from sparkrise.modules.account.infrastructure.persistence.repositories import (
        AccountRepository,
    )
    from sparkrise.modules.account.infrastructure.persistence.role_capability_repository import (
        RoleCapabilityRepository,
        default_matrix_rows,
    )

    engine = build_engine(get_settings())
    report: dict[str, object] = {"apply": apply, "tenant_id": TENANT_ID}
    try:
        # ---------------- 1. 角色能力矩阵 ----------------
        planned = [r for r in default_matrix_rows(TENANT_ID) if r["role"] != "admin"]
        async with session_scope(engine) as db:
            existing = await RoleCapabilityRepository().list_matrix(db, tenant_id=TENANT_ID)
            await db.commit()
        have = {(r["role"], r["capability"]) for r in existing}
        missing = [r for r in planned if (r["role"], r["capability"]) not in have]

        print(f"[matrix] 计划 {len(planned)} 行（planner/editor/viewer × 8 能力）：")
        for r in planned:
            mark = "已存在" if (r["role"], r["capability"]) in have else "待写"
            print(f"  {r['role']:<8} {r['capability']:<20} allowed={r['allowed']}  {mark}")
        print(f"[matrix] 已存在 {len(planned) - len(missing)} 行，待写 {len(missing)} 行")
        report["matrix_planned"] = planned
        report["matrix_missing"] = len(missing)

        # ---------------- 2. 账号 + 成员 ----------------
        account_rows: list[dict[str, object]] = []
        async with session_scope(engine) as db:
            accounts = AccountRepository()
            invitations = InvitationRepository()
            for account_name, role_code, display_name in ACCOUNTS:
                existing_acc = await accounts.get_account_by_name(db, account_name=account_name)
                if existing_acc is not None:
                    account_id = str(existing_acc.account_id)
                    action = "跳过（已存在）"
                elif apply:
                    account_id = await accounts.create_account(
                        db,
                        account_name=account_name,
                        password_hash=hash_password(PASSWORD),
                        display_name=display_name,
                    )
                    action = "新建"
                else:
                    account_id = "<dry-run>"
                    action = "待建"

                membership_id = None
                if existing_acc is not None:
                    memberships = await accounts.list_memberships(db, account_id=account_id)
                    for m in memberships:
                        if str(m.tenant_id) == TENANT_ID and str(m.status) == "active":
                            membership_id = str(m.membership_id)
                    action += "，成员已存在" if membership_id else "，成员待补"

                if apply and existing_acc is not None and membership_id is None:
                    membership_id = await invitations.create_membership(
                        db, tenant_id=TENANT_ID, account_id=account_id, role_code=role_code
                    )
                elif apply and existing_acc is None:
                    membership_id = await invitations.create_membership(
                        db, tenant_id=TENANT_ID, account_id=account_id, role_code=role_code
                    )

                account_rows.append(
                    {
                        "account_name": account_name,
                        "role_code": role_code,
                        "account_id": account_id,
                        "membership_id": membership_id,
                        "action": action,
                    }
                )
            if apply:
                await db.commit()
            else:
                await db.rollback()

        print("\n[accounts]")
        for row in account_rows:
            print(f"  {row['account_name']:<14} role={row['role_code']:<8} {row['action']}")
        report["accounts"] = account_rows

        # ---------------- 3. 真写矩阵（最后做，账号先建好便于回滚观察） ----------------
        if apply and missing:
            async with session_scope(engine) as db:
                written = await RoleCapabilityRepository().seed_defaults(db, tenant_id=TENANT_ID)
                await db.commit()
            print(f"\n[matrix] seed_defaults 尝试 {written} 行（幂等，已存在行跳过）")
            report["matrix_seed_attempted"] = written

        # ---------------- 4. 回读真库最终状态 ----------------
        async with session_scope(engine) as db:
            final_rows = await RoleCapabilityRepository().list_matrix(db, tenant_id=TENANT_ID)
            await db.commit()
        per_role: dict[str, dict[str, int]] = {}
        for r in final_rows:
            bucket = per_role.setdefault(str(r["role"]), {"allowed": 0, "denied": 0})
            bucket["allowed" if r["allowed"] else "denied"] += 1
        print("\n[final] 矩阵按角色统计：", json.dumps(per_role, ensure_ascii=False))
        report["matrix_final"] = per_role
        report["matrix_total_rows"] = len(final_rows)
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    finally:
        await dispose(engine)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E2E 四角色账号与能力矩阵种子（幂等）")
    parser.add_argument("--apply", action="store_true", help="真写；不加则只 dry-run 打印计划")
    args = parser.parse_args(argv)
    try:
        return asyncio.run(_run(args.apply))
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
