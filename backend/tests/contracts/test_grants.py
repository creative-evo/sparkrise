"""表级权限脚本契约测试（**静态**，不连库）。

真实 MySQL 上的权限隔离已在 WL-128 验证（7 项），本文件锁定生成规则，
防止后续改动导致越权。

**为什么这类测试重要**：权限问题在生产才暴露的代价极高——
给 worker 多了 ``account_account`` 就等于泄露全站口令哈希。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]  # backend/
REPO = ROOT.parent
GRANTS = REPO / "db" / "grants"

ACCOUNTS = [
    "sr_web", "sr_control", "sr_w_ic", "sr_w_ip",
    "sr_w_bc", "sr_w_bp", "sr_w_media", "sr_w_integration",
]


def _read(account: str) -> str:
    p = GRANTS / f"grants-{account}.sql"
    assert p.is_file(), f"缺 {p.name}"
    return p.read_text(encoding="utf-8")


def _granted_tables(sql: str) -> set[str]:
    return set(re.findall(r"ON `sparkrise`\.`([a-z0-9_]+)`", sql))


class TestGrantsGenerated:
    @pytest.mark.parametrize("account", ACCOUNTS)
    def test_file_exists(self, account: str) -> None:
        assert (GRANTS / f"grants-{account}.sql").is_file()

    def test_eight_accounts(self) -> None:
        assert len(ACCOUNTS) == 8, "24 §15.1：8 个应用服务各一个账号"


class TestNoDdlPrivileges:
    """**所有运行账号都不得有 DDL 权限**（属 sr_migrate 专属）。"""

    @pytest.mark.parametrize("account", ACCOUNTS)
    def test_no_create_alter_drop(self, account: str) -> None:
        sql = _read(account)
        for bad in ("GRANT CREATE", "GRANT ALTER", "GRANT DROP", "GRANT ALL"):
            assert bad not in sql.upper(), f"{account} 不应有 {bad}"

    @pytest.mark.parametrize("account", ACCOUNTS)
    def test_no_grant_option(self, account: str) -> None:
        """不得带 WITH GRANT OPTION（否则可转授）。"""
        assert "WITH GRANT OPTION" not in _read(account).upper()


class TestModuleIsolation:
    """每个 worker 只能碰自己的模块。"""

    @pytest.mark.parametrize(
        ("account", "allowed", "forbidden"),
        [
            ("sr_w_ic", "conversation", ["asset", "plan", "ai", "account"]),
            ("sr_w_ip", "ai", ["asset", "plan", "conversation", "account"]),
            ("sr_w_bp", "ai", ["asset", "plan", "conversation", "account"]),
            ("sr_w_media", "asset", ["plan", "viral", "conversation", "account"]),
            ("sr_w_integration", "distribution", ["asset", "plan", "viral", "account"]),
        ],
    )
    def test_only_own_module(
        self, account: str, allowed: str, forbidden: list[str]
    ) -> None:
        tables = _granted_tables(_read(account))
        # 允许的模块表至少有一张
        assert any(t.startswith(f"{allowed}_") for t in tables), (
            f"{account} 应能访问 {allowed}_ 表"
        )
        # 禁止的模块表一张都不能有。
        # 例外：各 worker 在任务收尾要调 AccountPointsPort 结算/退点，仅放行
        # 点数余额/冻结两张表（account_points_account / account_points_reservation），
        # 其余 account_* 表（口令、账本、充值、审计等）仍禁止——CONFIG 47 §445。
        points_tables = {"account_points_account", "account_points_reservation"}
        for mod in forbidden:
            leaked = [
                t for t in tables
                if t.startswith(f"{mod}_") and mod != allowed
                and not (account.startswith("sr_w_") and t in points_tables)
            ]
            assert not leaked, f"{account} 不应访问 {mod}_ 表: {leaked[:3]}"


class TestWorkerPointsTables:
    """worker 只能拿到点数结算/退点必需的两张 account 表（不得更多）。"""

    def test_workers_have_points_tables_only(self) -> None:
        for acc in ("sr_w_ic", "sr_w_ip", "sr_w_bc", "sr_w_bp", "sr_w_media", "sr_w_integration"):
            acct_tables = {t for t in _granted_tables(_read(acc)) if t.startswith("account_")}
            assert acct_tables == {"account_points_account", "account_points_reservation"}, (
                f"{acc} 的 account_* 表应只有点数余额/冻结两张，实际 {sorted(acct_tables)}"
            )


class TestSensitiveTables:
    """账号表与审计表的特殊限制。"""

    def test_workers_cannot_read_account_account(self) -> None:
        """**worker 绝不能读 account_account**（含口令哈希）。"""
        for acc in ("sr_w_ic", "sr_w_ip", "sr_w_bc", "sr_w_bp", "sr_w_media", "sr_w_integration"):
            tables = _granted_tables(_read(acc))
            assert "account_account" not in tables, f"{acc} 不应访问 account_account"

    def test_audit_is_append_only(self) -> None:
        """审计表只授 SELECT + INSERT，**不得** UPDATE/DELETE。"""
        for acc in ACCOUNTS:
            sql = _read(acc)
            for line in sql.splitlines():
                if "account_security_audit" in line and line.strip().upper().startswith("GRANT"):
                    assert "UPDATE" not in line.upper(), f"{acc} 不应能改审计"
                    assert "DELETE" not in line.upper(), f"{acc} 不应能删审计"

    def test_cash_entry_is_append_only(self) -> None:
        """现金账本只授 SELECT + INSERT（不可变分录）。"""
        sql = _read("sr_web")
        for line in sql.splitlines():
            if "account_cash_entry" in line and line.strip().upper().startswith("GRANT"):
                assert "UPDATE" not in line.upper()
                assert "DELETE" not in line.upper()


class TestControlAccount:
    #: `25` §145/§149：control 的 scan_ports 要 UPDATE 的业务状态表，与
    #: gen_grants.tables_for_account(sr_control) 的 control_scan_tables 保持一致。
    #: 原 `24` §16「只轮询基础设施表」已被此恢复需求取代（用户裁决）。
    _CONTROL_SCAN_TABLES = frozenset({
        "account_recharge_order", "account_points_account",
        "account_points_reservation", "ai_budget_account",
        "ai_budget_reservation", "ai_provider_call",
        "asset_index_sync_task", "conversation_conversation",
    })
    _CONTROL_WORKFLOW_SUFFIXES = ("_workflow_run", "_workflow_approval")

    def test_control_infra_and_scan_tables_only(self) -> None:
        """control 可访问 = 基础设施表 + 恢复所需业务状态表，其余业务表一律禁止。

        白名单外仍拒绝：放开的是「未终结 run/step/due 恢复」这几种具名表，
        不是把 control 变成第二个 web（口令表 asset_asset/account_account 仍不可碰）。
        """
        tables = _granted_tables(_read("sr_control"))
        infra_suffixes = (
            "_outbox_event", "_inbox_receipt", "_idempotency_record",
            "_dead_letter", "_alert_record",
            "_configuration_version", "_configuration_binding",
        )
        for t in tables:
            if any(t.endswith(s) for s in infra_suffixes):
                continue
            if t in self._CONTROL_SCAN_TABLES:
                continue
            if t.endswith(self._CONTROL_WORKFLOW_SUFFIXES):
                continue
            pytest.fail(f"control 不应访问白名单外的业务表 {t}")

    def test_control_has_all_recovery_scan_tables(self) -> None:
        """正向锁定恢复链路依赖的 8 张表，防生成规则回退到「仅基础设施」。"""
        tables = _granted_tables(_read("sr_control"))
        missing = sorted(self._CONTROL_SCAN_TABLES - tables)
        assert not missing, f"control 缺恢复所需表: {missing}"

    def test_control_has_no_business_module_prefix(self) -> None:
        tables = _granted_tables(_read("sr_control"))
        # account_account 是业务表（口令哈希），即使放开恢复也不应出现
        assert "account_account" not in tables


class TestWebAccount:
    def test_web_has_all_tables(self) -> None:
        """web 是唯一同步入口，需要全模块访问。"""
        tables = _granted_tables(_read("sr_web"))
        assert len(tables) >= 180, f"web 仅 {len(tables)} 张表"

    def test_web_covers_all_nine_modules(self) -> None:
        tables = _granted_tables(_read("sr_web"))
        modules = {"account", "asset", "plan", "production", "distribution",
                   "insight", "viral", "ai", "conversation"}
        for m in modules:
            assert any(t.startswith(f"{m}_") for t in tables), f"web 缺 {m} 模块"


class TestIdempotentRevoke:
    """REVOKE 必须条件化，否则首次执行会报 1141 中断。"""

    @pytest.mark.parametrize("account", ACCOUNTS)
    def test_revoke_is_conditional(self, account: str) -> None:
        sql = _read(account)
        # 不应有裸 REVOKE（会中断）
        for line in sql.splitlines():
            stripped = line.strip()
            if stripped.upper().startswith("REVOKE"):
                pytest.fail(
                    f"{account} 有裸 REVOKE（会报 1141 中断）: {stripped[:80]}"
                )
        # 应有 information_schema 判断
        assert "information_schema.table_privileges" in sql
        assert "SET @has" in sql
        assert "PREPARE stmt" in sql


class TestNoCredentialsInGrants:
    @pytest.mark.parametrize("account", ACCOUNTS)
    def test_no_password_in_file(self, account: str) -> None:
        """授权脚本不得含口令（口令在 01-create-domains.sql 里）。"""
        sql = _read(account).upper()
        assert "IDENTIFIED BY" not in sql
        assert "CREATE USER" not in sql
