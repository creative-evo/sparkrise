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
        # 禁止的模块表一张都不能有
        for mod in forbidden:
            leaked = [t for t in tables if t.startswith(f"{mod}_") and mod != allowed]
            assert not leaked, f"{account} 不应访问 {mod}_ 表: {leaked[:3]}"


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
    def test_control_only_infra_tables(self) -> None:
        """`24` §16：control 只轮询基础设施表，不碰业务表。"""
        tables = _granted_tables(_read("sr_control"))
        infra_suffixes = (
            "_outbox_event", "_inbox_receipt", "_idempotency_record",
            "_dead_letter", "_alert_record",
            "_configuration_version", "_configuration_binding",
        )
        for t in tables:
            assert any(t.endswith(s) for s in infra_suffixes), (
                f"control 不应访问业务表 {t}"
            )

    def test_control_has_no_business_module_prefix(self) -> None:
        tables = _granted_tables(_read("sr_control"))
        # account_account 是业务表，不应出现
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
