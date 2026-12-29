#!/usr/bin/env python
"""在 E2E 独立库里种「最小可登录闭环」。

设计（对标 `e2e/ROUTES-REPORT.md` 里「与已登录场景的差距」那一节）：

1.  **只写 `sparkrise_e2e`**——目标库**硬编码**在本文件里，不从环境变量取，
    杜绝「本想跑 E2E 结果连到 `sparkrise` 业务库」的事故。
2.  **幂等**——主键/唯一键固定，重复执行只会更新到同一状态，不会重复插入。
3.  **口令只从环境变量读**，默认值仅用于本地 E2E，**测试专用，禁止复用到任何真实环境**。

插入的四组行（缺一不可）：

| 表 | 作用 | 缺了会怎样 |
|---|---|---|
| `account_tenant` | 租户 | 登录 401「租户不可用」 |
| `account_account` | 登录账号（Argon2id PHC 口令） | 登录 401「账号或口令错误」 |
| `account_membership` | account ↔ tenant，`status='active'` 且带 `role_code` | 登录成功但 `tenant_id=None`，前端进不了工作台 |
| `account_role_capability` | 角色 → 八项能力（`03` §17 矩阵） | **登录成功但所有业务页被守卫重定向到 `/home?denied=...`**——前端 `NAV_ITEMS` 与路由 `meta.capability` 只看这张表 |

最后一行是这次实测才确认的关键点：`capabilities` 空等于「能登录、但哪儿都去不了」，
所以种子必须把 admin 的八项能力显式写进去。

用法：

    cd backend
    PYTHONPATH=src ./.venv/Scripts/python.exe ../e2e/scripts/seed-e2e.py

    # 换账号/口令
    E2E_USER_NAME=demo E2E_USER_PASSWORD='...' ./.venv/Scripts/python.exe ../e2e/scripts/seed-e2e.py

口令哈希：走 `sparkrise.modules.account.application.password_service.hash_password`，
不自己拼 PHC 串（参数变了、算法升级时脚本自动跟上）。
"""

from __future__ import annotations

from datetime import UTC, datetime
import os
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# 1. 连接参数：库名**硬编码**，只允许从环境变量覆盖账号口令（不覆盖库名）
# ---------------------------------------------------------------------------
DB_HOST = os.environ.get("SPARKRISE_DB_HOST", "127.0.0.1")
DB_PORT = int(os.environ.get("SPARKRISE_DB_PORT", "3306"))
DB_NAME = "sparkrise_e2e"  # ← 硬编码：绝不从环境变量取，防止误连业务库
DB_USER = os.environ.get("SPARKRISE_DB_USER", "sr_migrate")
DB_PASSWORD = os.environ.get("SPARKRISE_DB_PASSWORD", "")

# ---------------------------------------------------------------------------
# 2. 固定主键（幂等的锚点）
# ---------------------------------------------------------------------------
TENANT_ID = "e2e-tenant-0001"
TENANT_NAME = "E2E 演示租户"
ACCOUNT_ID = "e2e-account-0001"
MEMBERSHIP_ID = "e2e-membership-0001"
ROLE_CODE = "admin"
# 工作空间 + 素材库：/assets 等页面要求 library_id，缺库时接口直接 400
# 「缺少 library_id（且会话未选中素材库）」，页面只能停在「没有可选素材库」
WORKSPACE_ID = "e2e-workspace-0001"
WORKSPACE_NAME = "E2E 工作空间"
LIBRARY_ID = "e2e-library-0001"
LIBRARY_NAME = "E2E 素材库"

ACCOUNT_NAME = os.environ.get("E2E_USER_NAME", "e2e-admin")
# ⚠️ 测试专用口令，仅用于本地 sparkrise_e2e 库，禁止在任何真实环境复用
ACCOUNT_PASSWORD = os.environ.get("E2E_USER_PASSWORD", "E2e_Test#2026aQ")
DISPLAY_NAME = os.environ.get("E2E_USER_DISPLAY_NAME", "E2E 管理员")

#: `03` §17 八项能力全开（admin 角色）。逐项硬编码而非读 `DEFAULT_ROLE_CAPABILITIES`，
#: 是为了让脚本对后端重构免疫——能力码是跨表契约，不该随内部常量改名而静默漂移。
ADMIN_CAPABILITIES = (
    "brand_profile",
    "asset_manage",
    "plan_manage",
    "content_edit",
    "publish",
    "data_view_export",
    "account_manage",
    "conversation_use",
)


def _fail(msg: str) -> None:
    print(f"[seed] ✗ {msg}", file=sys.stderr)
    raise SystemExit(1)


def main() -> int:
    backend_src = Path(__file__).resolve().parents[2] / "backend" / "src"
    if not backend_src.is_dir():
        _fail(f"找不到后端源码目录：{backend_src}")
    sys.path.insert(0, str(backend_src))

    try:
        import pymysql
    except ModuleNotFoundError:
        _fail("缺少 pymysql——请用 backend/.venv/Scripts/python.exe 运行本脚本")

    try:
        # 唯一权威的口令哈希入口；内部会做强度校验，口令太弱会直接抛错
        from sparkrise.modules.account.application.password_service import (
            hash_password,
            verify_password,
        )
    except ModuleNotFoundError as exc:  # pragma: no cover - 环境问题
        _fail(f"无法导入 password_service（PYTHONPATH 未包含 backend/src？）：{exc}")

    if not DB_PASSWORD:
        _fail("缺少 SPARKRISE_DB_PASSWORD（从 backend/.env.e2e 导出后再跑）")

    now = datetime.now(UTC).replace(tzinfo=None)  # 表里的 datetime(6) 存 UTC naive
    password_hash = hash_password(ACCOUNT_PASSWORD)
    if not verify_password(password_hash, ACCOUNT_PASSWORD):
        _fail("哈希自检失败，hash_password/verify_password 行为异常")

    conn = pymysql.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        charset="utf8mb4",
        autocommit=False,
    )
    try:
        with conn.cursor() as cur:
            # 双保险：确认真的连到 E2E 库，连错立刻中止
            cur.execute("SELECT DATABASE()")
            actual = cur.fetchone()[0]
            if actual != DB_NAME:
                _fail(f"当前连接库是 {actual!r}，不是 {DB_NAME!r}，中止")

            # ---- 1. 租户 ----
            cur.execute(
                """
                INSERT INTO account_tenant
                       (tenant_id, name, status, settings_version, created_at, updated_at, revision)
                VALUES (%s, %s, 'active', 1, %s, %s, 1)
                ON DUPLICATE KEY UPDATE
                       name = VALUES(name),
                       status = 'active',
                       updated_at = VALUES(updated_at)
                """,
                (TENANT_ID, TENANT_NAME, now, now),
            )

            # ---- 2. 账号 ----
            # 口令变化时递增 credential_version，让此前签发的会话失效（与业务语义一致）
            cur.execute(
                """
                INSERT INTO account_account
                       (account_id, account_name, password_hash, status, created_at, updated_at,
                        revision, display_name, password_changed_at, credential_version)
                VALUES (%s, %s, %s, 'enabled', %s, %s, 1, %s, %s, 1)
                ON DUPLICATE KEY UPDATE
                       account_name = VALUES(account_name),
                       password_hash = VALUES(password_hash),
                       status = 'enabled',
                       display_name = VALUES(display_name),
                       updated_at = VALUES(updated_at),
                       credential_version = credential_version + 1
                """,
                (ACCOUNT_ID, ACCOUNT_NAME, password_hash, now, now, DISPLAY_NAME, now),
            )

            # ---- 3. 成员关系（active，带角色）----
            cur.execute(
                """
                INSERT INTO account_membership
                       (membership_id, tenant_id, account_id, role_code, status,
                        permission_version, created_at, updated_at, revision)
                VALUES (%s, %s, %s, %s, 'active', 1, %s, %s, 1)
                ON DUPLICATE KEY UPDATE
                       role_code = VALUES(role_code),
                       status = 'active',
                       updated_at = VALUES(updated_at),
                       permission_version = permission_version + 1
                """,
                (MEMBERSHIP_ID, TENANT_ID, ACCOUNT_ID, ROLE_CODE, now, now),
            )

            # ---- 4. 工作空间 + 素材库（让 /assets 有可取数的容器）----
            cur.execute(
                """
                INSERT INTO account_workspace
                       (workspace_id, tenant_id, name, status, created_at, updated_at, revision)
                VALUES (%s, %s, %s, 'active', %s, %s, 1)
                ON DUPLICATE KEY UPDATE
                       name = VALUES(name),
                       status = 'active',
                       updated_at = VALUES(updated_at)
                """,
                (WORKSPACE_ID, TENANT_ID, WORKSPACE_NAME, now, now),
            )
            cur.execute(
                """
                INSERT INTO asset_library
                       (tenant_id, workspace_id, library_id, library_name, status,
                        created_at, updated_at, revision, deleted_at, active_name)
                VALUES (%s, %s, %s, %s, 'enabled', %s, %s, 1, NULL, %s)
                ON DUPLICATE KEY UPDATE
                       library_name = VALUES(library_name),
                       status = 'enabled',
                       updated_at = VALUES(updated_at),
                       deleted_at = NULL,
                       active_name = VALUES(active_name)
                """,
                (TENANT_ID, WORKSPACE_ID, LIBRARY_ID, LIBRARY_NAME, now, now, LIBRARY_NAME),
            )

            # ---- 5. 角色 → 能力（缺这步登录后所有业务页都会被守卫打回 /home）----
            for cap in ADMIN_CAPABILITIES:
                cur.execute(
                    """
                    INSERT INTO account_role_capability
                           (role_capability_id, tenant_id, role, capability, allowed,
                            created_at, updated_at, revision)
                    VALUES (%s, %s, %s, %s, 1, %s, %s, 1)
                    ON DUPLICATE KEY UPDATE
                           allowed = 1,
                           updated_at = VALUES(updated_at)
                    """,
                    (f"e2e-rc-{ROLE_CODE}-{cap}", TENANT_ID, ROLE_CODE, cap, now, now),
                )

            conn.commit()

            # ---- 回读，打印实际落库值（断言用）----
            cur.execute(
                """
                SELECT a.account_id, a.account_name, a.status, a.display_name,
                       a.credential_version
                  FROM account_account a WHERE a.account_id = %s
                """,
                (ACCOUNT_ID,),
            )
            acct = cur.fetchone()
            cur.execute(
                "SELECT tenant_id, name, status FROM account_tenant WHERE tenant_id = %s",
                (TENANT_ID,),
            )
            tenant = cur.fetchone()
            cur.execute(
                """
                SELECT membership_id, role_code, status, permission_version
                  FROM account_membership WHERE membership_id = %s
                """,
                (MEMBERSHIP_ID,),
            )
            memb = cur.fetchone()
            cur.execute(
                """
                SELECT COUNT(*) FROM account_role_capability
                 WHERE tenant_id = %s AND role = %s AND allowed = 1
                """,
                (TENANT_ID, ROLE_CODE),
            )
            cap_count = cur.fetchone()[0]
            cur.execute(
                "SELECT library_id, library_name, workspace_id FROM asset_library WHERE library_id = %s",
                (LIBRARY_ID,),
            )
            lib = cur.fetchone()

        print(f"[seed] 库       : {DB_NAME} @ {DB_HOST}:{DB_PORT}")
        print(f"[seed] 租户     : id={tenant[0]} name={tenant[1]} status={tenant[2]}")
        print(
            f"[seed] 账号     : id={acct[0]} name={acct[1]} status={acct[2]} "
            f"display={acct[3]} credential_version={acct[4]}"
        )
        print(f"[seed] 口令     : {'*' * len(ACCOUNT_PASSWORD)}（长度 {len(ACCOUNT_PASSWORD)}，测试专用）")
        print(f"[seed] 成员     : id={memb[0]} role={memb[1]} status={memb[2]} perm_v={memb[3]}")
        print(f"[seed] 空间     : id={WORKSPACE_ID} name={WORKSPACE_NAME}")
        print(f"[seed] 素材库   : id={lib[0]} name={lib[1]} workspace={lib[2]}")
        print(f"[seed] 能力     : {cap_count} 条 allowed=1（role={ROLE_CODE}）")
        print("[seed] ✓ 完成（可重复执行）")
    finally:
        conn.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
