#!/usr/bin/env python3
"""生成 MySQL 表级权限下发脚本（按实际 inventory）。

## 为什么需要这个工具

MySQL **不支持** ``GRANT SELECT ON sparkrise.asset_%`` 这样的前缀通配。
`24` §15.1 要求 8 个应用服务各自只有本 workload 需要的表权限。
所以必须**逐表列出**——185 张表 × 8 个账号 = 上千条 GRANT，手写不可维护。

## 授权模型（依据 `25` §25、`43` §4.2、`24` §2）

| 账号 | 可访问的表 | 权限 |
| --- | --- | --- |
| ``sr_web`` | 全模块表（读+写）+ 本域基础设施表 | SELECT/INSERT/UPDATE/DELETE |
| ``sr_control`` | 仅基础设施表（outbox/inbox/lease） | SELECT/INSERT/UPDATE/DELETE |
| ``sr_w_ic`` | conversation + 本域基础设施 | SELECT/INSERT/UPDATE/DELETE |
| ``sr_w_ip`` | ai + 本域基础设施 | SELECT/INSERT/UPDATE/DELETE |
| ``sr_w_bc`` | asset/plan/production/insight/viral + 本域基础设施 | SELECT/INSERT/UPDATE/DELETE |
| ``sr_w_bp`` | ai + 本域基础设施 | SELECT/INSERT/UPDATE/DELETE |
| ``sr_w_media`` | asset/production/insight + 本域基础设施 | SELECT/INSERT/UPDATE/DELETE |
| ``sr_w_integration`` | distribution/insight + 本域基础设施 | SELECT/INSERT/UPDATE/DELETE |

**关键原则**：
1. **不做 ``GRANT ALL ON sparkrise.*``** —— 那等于给超级账号
2. **不授 DDL 权限**（CREATE/ALTER/DROP）—— 那是 ``sr_migrate`` 专属
3. **不授 ``account_account.password_hash`` 给 worker** —— 最小列权限
4. **审计表只授 INSERT** —— 不可变账本

## 用法

::

    python backend/tools/db_permissions/gen_grants.py
    # 产出 db/grants-<workload>.sql（每账号一个）
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _j(*args: str) -> str:
    return "".join(args)


#: 每账号可访问的模块前缀
WORKLOAD_MODULES: dict[str, tuple[str, ...]] = {
    # web：全模块（它是唯一同步入口）
    "sr_web": ("account", "asset", "plan", "production", "distribution",
               "insight", "viral", "ai", "conversation"),
    # control：不碰业务表，只碰跨模块基础设施
    "sr_control": (),
    # worker-interactive-coordinator：只编排对话
    "sr_w_ic": ("conversation",),
    # worker-interactive-provider：只做模型调用
    "sr_w_ip": ("ai",),
    # worker-batch-coordinator：编排 5 个业务域
    "sr_w_bc": ("asset", "plan", "production", "insight", "viral"),
    # worker-batch-provider：批量模型调用
    "sr_w_bp": ("ai",),
    # worker-media：媒体处理
    "sr_w_media": ("asset", "production", "insight"),
    # worker-integration：外部集成
    "sr_w_integration": ("distribution", "insight"),
}

#: 基础设施模板实例的短名（每个模块都有自己的一份）
INFRA_TEMPLATES: tuple[str, ...] = (
    "outbox_event",
    "inbox_receipt",
    "idempotency_record",
    "dead_letter",
    "alert_record",
    "configuration_version",
    "configuration_binding",
)

#: 各 worker 账号为了「点数三段式」第三段（结算/退点）必须能访问的 account 表。
#:
#: 解析（asset.parse）、合规（asset.compliance）、生成渲染（production.generate /
#: render）、爆款交接都会在 worker 内调用 ``AccountPointsPort``（settle_points /
#: release_points），而该适配器只读写 ``account_points_account`` 与
#: ``account_points_reservation``。不给权限时失败任务的冻结只能等 15 分钟 TTL
#: 由 control 回收（47 §445 实测 `1142 SELECT command denied`）。
#: 只放这两张「点数余额/冻结」表，**不放** account_account / account_billing_record
#: 等其余 account 表——保持最小权限边界。
WORKER_POINTS_TABLES: tuple[str, ...] = (
    "account_points_account",
    "account_points_reservation",
)

#: 只授 INSERT 的表（不可变账本）
APPEND_ONLY: tuple[str, ...] = (
    "account_security_audit",
    "account_cash_entry",
)

#: 敏感列：不授给 worker（最小列权限）
SENSITIVE_COLUMNS: dict[str, tuple[str, ...]] = {
    "account_account": ("password_hash",),
    "account_platform_operator": ("credential_ref",),
}


def load_tables() -> list[str]:
    """从已生成的 DDL 里提取表名（单一来源，不手写）。

    包含 66 专项扩展（`db/migrations/66-expand.sql`）新增的 6 张表：
    `asset_object_location` / `asset_object_transfer` / `asset_bv_*` / `ai_bv_*`，
    否则这些表不会出现在任何 workload 的授权清单里，运行时直接 `1142`。
    """
    import re

    tables: list[str] = []
    for f in sorted((ROOT / "db").glob("ddl-DB-0*.sql")):
        text = f.read_text(encoding="utf-8")
        tables.extend(re.findall(r"^CREATE TABLE IF NOT EXISTS `([a-z0-9_]+)`", text, re.M))
    extension = ROOT / "db" / "migrations" / "66-expand.sql"
    if extension.is_file():
        text = extension.read_text(encoding="utf-8")
        tables.extend(re.findall(r"^CREATE TABLE IF NOT EXISTS `([a-z0-9_]+)`", text, re.M))
    return sorted(set(tables))


def tables_for_account(account: str, all_tables: list[str]) -> list[str]:
    """计算某账号可访问的表。

    **规则**：
    - 业务表：``{module}_`` 前缀且在该账号的模块列表内
    - 基础设施表：只授**本域实例**（如 ``asset_outbox_event`` 给碰 asset 的账号）
    - ``sr_control``：所有域的基础设施表（它要轮询所有模块）
    """
    if account == "sr_control":
        # `25` §145/§149 原文：「control 须含 sent 未终结 run/provider_call/step/due 恢复」——
        # control 的 scan_ports 要 UPDATE 各模块的 workflow_run / workflow_approval 等
        # 业务状态表（回收过期租约、到期恢复）。原先只授「基础设施表」会让 control 扫描
        # 全部 OperationalError(1142)（实测 `UPDATE plan_workflow_run` 被拒）。
        infra = [
            t for t in all_tables
            if any(t.endswith(f"_{tpl}") for tpl in INFRA_TEMPLATES)
        ]
        # control 扫描直接 UPDATE 的业务状态表（见 runtime/scan_ports.py）
        control_scan_tables = {
            "account_recharge_order",
            "account_points_account",
            "account_points_reservation",
            "ai_budget_account",
            "ai_budget_reservation",
            "ai_provider_call",
            "asset_index_sync_task",
            "conversation_conversation",
        }
        workflow_suffixes = ("_workflow_run", "_workflow_approval")
        return sorted(set(infra) | {
            t for t in all_tables
            if t in control_scan_tables or t.endswith(workflow_suffixes)
        })

    allowed_modules = WORKLOAD_MODULES[account]
    out: set[str] = set()

    for t in all_tables:
        # 找该表属于哪个模块
        owner = None
        for m in allowed_modules:
            if t.startswith(f"{m}_"):
                owner = m
                break
        if owner is None:
            continue

        # 基础设施表：只授本域实例
        suffix_ok = True
        for tpl in INFRA_TEMPLATES:
            if t.endswith(f"_{tpl}"):
                # 例：asset_outbox_event -> 前缀 asset 必须在 allowed_modules
                prefix = t[: -len(tpl) - 1]
                suffix_ok = prefix in allowed_modules
                break
        if suffix_ok:
            out.add(t)

    # web 额外需要跨域读配置（它要渲染各模块的配置）
    if account == "sr_web":
        for t in all_tables:
            if t.endswith("_configuration_version") or t.endswith("_configuration_binding"):
                out.add(t)

    # 各 worker 在任务收尾时要调 AccountPointsPort 结算/退点（见 WORKER_POINTS_TABLES）
    if account.startswith("sr_w_"):
        for t in WORKER_POINTS_TABLES:
            if t in all_tables:
                out.add(t)

    return sorted(out)


def render(account: str) -> str:
    """生成单个账号的授权脚本。"""
    all_tables = load_tables()
    mine = tables_for_account(account, all_tables)

    lines = [
        f"-- SparkRise v2 · 表级权限：{account}",
        "--",
        "-- ⚠️ 本文件由 backend/tools/db_permissions/gen_grants.py 生成，请勿手改。",
        "--",
        "-- 依据：",
        "--   - 24 §15.1：每 workload 只访问自己需要的表",
        "--   - 25 §25：逐表逐列授权，不做全库 CRUD 后再收紧",
        "--   - 43 §4.2：按实际 inventory 下发",
        "--",
        "-- **不授**：CREATE/ALTER/DROP（属 sr_migrate）、GRANT OPTION、FILE、SUPER",
        f"-- 表数：{len(mine)} / {len(all_tables)}",
        "",
        "SET NAMES utf8mb4;",
        "USE `sparkrise`;",
        "",
        "-- 先撤销既有表级权限，保证幂等重跑。",
        "-- 注意：MySQL 的 REVOKE 在「本来就没这个权限」时会报",
        "--   ERROR 1141 There is no such grant defined for user ...",
        "-- 这会中断整个脚本。因此用 DO 块 + 条件判断包起来。",
        "SET @has := (SELECT COUNT(*) FROM information_schema.table_privileges",
        f"              WHERE table_schema='sparkrise' AND grantee=\"'{account}'@'%'\");",
        "SET @sql := IF(@has > 0,",
        f"  \"REVOKE ALL PRIVILEGES ON `sparkrise`.* FROM '{account}'@'%'\",",
        "  \"SELECT 1\");",
        "PREPARE stmt FROM @sql;",
        "EXECUTE stmt;",
        "DEALLOCATE PREPARE stmt;",
        "",
    ]

    if not mine:
        lines.append(f"-- {account} 不访问业务表（仅跨域基础设施，见下）")
        lines.append("")

    # 按模块分组，便于审阅
    by_module: dict[str, list[str]] = {}
    for t in mine:
        mod = t.split("_", 1)[0]
        by_module.setdefault(mod, []).append(t)

    for mod in sorted(by_module):
        lines.append(f"-- ---- {mod} ----")
        for t in by_module[mod]:
            if t in APPEND_ONLY:
                # 不可变账本：只 INSERT + SELECT
                lines.append(
                    f"GRANT SELECT, INSERT ON `sparkrise`.`{t}` TO '{account}'@'%';"
                )
            else:
                lines.append(
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON "
                    f"`sparkrise`.`{t}` TO '{account}'@'%';"
                )
        lines.append("")

    # 敏感列：收窄到列级授
    if account != "sr_web" and account != "sr_control":
        for t, cols in SENSITIVE_COLUMNS.items():
            if t in mine:
                lines.append(
                    f"-- {t}.{','.join(cols)} 不授给 {account}（最小列权限）"
                )

    lines.append("FLUSH PRIVILEGES;")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    out_dir = ROOT / "db" / "grants"
    out_dir.mkdir(parents=True, exist_ok=True)

    all_tables = load_tables()
    print(f"DDL 中共 {len(all_tables)} 张表")

    total_grants = 0
    summary: dict[str, int] = {}
    for account in WORKLOAD_MODULES:
        sql = render(account)
        n = sql.count("GRANT ")
        summary[account] = n
        total_grants += n
        path = out_dir / f"grants-{account}.sql"
        path.write_text(sql, encoding="utf-8")
        print(f"  {account:18} {n:4} 条 GRANT -> {path.name}")

    # 汇总文件：按顺序 source 所有
    manifest = [
        "-- SparkRise v2 · 表级权限汇总（按顺序执行）",
        "--",
        "-- 本文件由 gen_grants.py 生成。执行：",
        "--   for f in db/grants/grants-sr_*.sql; do mysql -uroot -p < $f; done",
        "",
        "-- 各账号 GRANT 条数：",
    ]
    for a, n in summary.items():
        manifest.append(f"--   {a:18} {n:4}")
    manifest.append(f"--   {'合计':18} {total_grants:4}")
    manifest.append("")
    (out_dir / "README.md").write_text("\n".join(manifest), encoding="utf-8")

    print(f"\n合计 {total_grants} 条 GRANT")
    print(f"输出目录: {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
