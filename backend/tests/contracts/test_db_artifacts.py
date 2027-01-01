"""数据库迁移与 DDL 制品契约测试。

**不起容器、不连数据库**——只静态校验制品与文档的一致性。

覆盖：
- `db/` 下 5 个 DDL 文件存在且非空
- DDL 表数与 `26` §3.2 展开后的数量一致
- 外键约束命名遵循 `fk_{owner}_{table}_{rel_id}`
- 迁移链与 baseline 存在
- `alembic.ini` 不含凭据
"""

from __future__ import annotations

import importlib.util
import re
import typing
from pathlib import Path

import pytest

def _alter_lines(text: str) -> str:
    """提取所有真正执行的 ALTER TABLE 行（区分注释与语句）。"""
    return "\n".join(
        ln for ln in text.splitlines()
        if ln.strip().upper().startswith("ALTER TABLE")
    )


ROOT = Path(__file__).resolve().parents[2]  # backend/
REPO = ROOT.parent
DB = REPO / "db"


class TestDdlArtifacts:
    @pytest.fixture(scope="class")
    @classmethod
    def ddl_files(cls) -> dict[str, str]:
        names = ["DB-01", "DB-02", "DB-03", "DB-04", "99-finalize"]
        out = {}
        for n in names:
            p = DB / f"ddl-{n}.sql"
            assert p.is_file(), f"缺少 {p.name}"
            out[n] = p.read_text(encoding="utf-8")
        return out

    def test_all_five_files_present(self, ddl_files: dict[str, str]) -> None:
        assert len(ddl_files) == 5

    def test_table_count_is_185(self, ddl_files: dict[str, str]) -> None:
        """`26` §3.2 展开后 186 个位置，减去 1 张预留表 = 185。

        CHG-013（W0 DBT-095~098）新增 4 张 insight_market_* 表，计入 DDL
        总数：185 + 4 = 189（26 定义数 98 = 94 + 4）。
        """
        total = 0
        for n in ("DB-01", "DB-02", "DB-03", "DB-04"):
            total += len(
                re.findall(r"^CREATE TABLE IF NOT EXISTS", ddl_files[n], re.M)
            )
        assert total == 189, f"实际 {total}"

    def test_fk_constraint_naming(self, ddl_files: dict[str, str]) -> None:
        """`26` §5781：``fk_{owner}_{table}_{rel_id}``，全库唯一。"""
        pat = re.compile(r"CONSTRAINT `(fk_[^`]+)`")
        names = []
        for n in ("DB-01", "DB-02", "DB-03", "DB-04", "99-finalize"):
            names.extend(pat.findall(ddl_files[n]))

        # CHG-013：新增 insight_market_call→query(REL-444)、insight_market_query→budget(REL-439)、
        # insight_market_evidence→query/call(REL-449/450) 四条同模块 FK（223 + 4）。
        assert len(names) == 227, f"FK 总数 {len(names)}，应为 227"
        assert len(set(names)) == len(names), "存在重复约束名"

        bad = [
            x for x in names
            if not re.fullmatch(r"fk_[a-z]+_[a-z0-9_]+_rel\d+", x)
        ]
        assert not bad, f"命名违规: {bad[:5]}"

        long = [x for x in names if len(x) > 64]
        assert not long, f"超 64 字符: {long[:3]}"

    def test_fk_always_restrict(self, ddl_files: dict[str, str]) -> None:
        """`26` §2.2：物理外键默认 ON DELETE/UPDATE RESTRICT。"""
        joined = "\n".join(ddl_files.values())
        fk_lines = [
            ln for ln in joined.splitlines()
            if "FOREIGN KEY" in ln and "REFERENCES" in ln
        ]
        assert fk_lines, "未找到 FK 定义"
        for ln in fk_lines:
            assert "ON DELETE RESTRICT" in ln, f"缺 RESTRICT: {ln[:100]}"
            assert "ON UPDATE RESTRICT" in ln, f"缺 RESTRICT: {ln[:100]}"
            assert "SET NULL" not in ln, f"出现 SET NULL: {ln[:100]}"
            assert "CASCADE" not in ln, f"出现 CASCADE: {ln[:100]}"

    def test_no_cross_batch_fk_in_batch_files(self, ddl_files: dict[str, str]) -> None:
        """跨批 FK 只在 finalize 里真正 ALTER，批次文件只能**注释**提示。

        DB-03 里会出现 ``-- fk_asset_parse_task_rel025: ...`` 这样的注释
        （列出待补清单），但没有真正的 CONSTRAINT/ALTER。
        """
        fk = "fk_asset_parse_task_rel025"
        for n in ("DB-01", "DB-02", "DB-03", "DB-04"):
            body = ddl_files[n]
            assert f"CONSTRAINT `{fk}`" not in body, (
                f"{n} 不应在 CREATE TABLE 内声明跨批 FK {fk}"
            )
            assert fk not in _alter_lines(body), (
                f"{n} 不应真正 ALTER 跨批 FK {fk}"
            )
        assert "ALTER TABLE" in ddl_files["99-finalize"]
        assert fk in ddl_files["99-finalize"]

    def test_finalize_is_idempotent(self, ddl_files: dict[str, str]) -> None:
        """`ddl-99-finalize.sql` 必须用 information_schema 判断后再 ALTER。"""
        t = ddl_files["99-finalize"]
        assert "information_schema.table_constraints" in t
        assert "SET @exists" in t
        assert "PREPARE stmt" in t

    def test_no_credentials_in_ddl(self, ddl_files: dict[str, str]) -> None:
        """DDL 不得含凭据语句。

        ``password_hash``/``password_changed_at`` 是**列名**不是凭据，
        只检查 SQL 语句级关键字与已知明文口令样例。
        """
        joined = "\n".join(ddl_files.values())
        upper = joined.upper()
        for bad in ("IDENTIFIED BY", "CREATE USER", "GRANT ", "SET PASSWORD"):
            assert bad not in upper, f"DDL 不应含 {bad!r}"
        assert "SrRoot_2026" not in joined
        assert "Mig_S0i" not in joined


class TestAlembic:
    @pytest.fixture(scope="class")
    @classmethod
    def ini(cls) -> str:
        p = DB / "alembic.ini"
        assert p.is_file()
        return p.read_text(encoding="utf-8")

    def test_ini_is_ascii_only(self, ini: str) -> None:
        """configparser 按系统 locale 读 ini，非 ASCII 在 Windows(GBK) 下会崩。"""
        bad = [(i + 1, ln) for i, ln in enumerate(ini.splitlines())
               if any(ord(c) > 127 for c in ln)]
        assert not bad, f"非 ASCII 行: {bad[:3]}"

    def test_ini_has_no_credentials(self, ini: str) -> None:
        """部署 §12.3：口令不进配置文件。"""
        assert "sqlalchemy.url =" in ini
        # 该行必须是空的
        for ln in ini.splitlines():
            if ln.strip().startswith("sqlalchemy.url"):
                assert ln.split("=", 1)[1].strip() == "", "url 行必须为空"

    def test_baseline_migration_exists(self) -> None:
        p = DB / "migrations" / "versions" / "0001_baseline.py"
        assert p.is_file()
        t = p.read_text(encoding="utf-8")
        assert 'revision: str = "0001_baseline"' in t
        assert "down_revision: str | None = None" in t

    def test_baseline_has_no_ddl(self) -> None:
        """baseline 只做版本标记，不重放 DDL（避免与 ddl-*.sql 双写）。"""
        t = (DB / "migrations" / "versions" / "0001_baseline.py").read_text(encoding="utf-8")
        # upgrade 体内不应有 op.create_table / op.execute("CREATE
        up = t.split("def upgrade()", 1)[1].split("def downgrade()", 1)[0]
        assert "op.create_table" not in up
        assert "CREATE TABLE" not in up

    def test_env_reads_from_environment(self) -> None:
        """`db/migrations/env.py` 必须从环境变量读连接信息。"""
        t = (DB / "migrations" / "env.py").read_text(encoding="utf-8")
        assert "SPARKRISE_DB_USER" in t
        assert "SPARKRISE_DB_PASSWORD" in t
        assert "sr_migrate" in t  # 25 §6 的身份要求

    def test_baseline_downgrade_refuses(self) -> None:
        """不提供破坏性 downgrade（`25` §6：回退用备份恢复）。

        只要求抛 ``NotImplementedError`` 且无可执行的 drop 语句；
        注释里提到 DROP 是允许的（说明为何不做）。
        """
        t = (DB / "migrations" / "versions" / "0001_baseline.py").read_text(encoding="utf-8")
        dn = t.split("def downgrade()", 1)[1]
        assert "NotImplementedError" in dn
        code_lines = [
            ln for ln in dn.splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        code = "\n".join(code_lines)
        assert "op.drop_table" not in code
        assert 'op.execute("DROP' not in code

    def test_baseline_module_metadata_and_downgrade(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """真实加载基线模块：元数据带类型注解，downgrade 抛 NotImplementedError 且无 DDL 副作用。

        回归：旧实现缺注解且抛 RuntimeError（非 NotImplementedError），
        导致 alembic 调用方无法区分「拒绝回退」与普通运行时错误。
        """
        p = DB / "migrations" / "versions" / "0001_baseline.py"
        spec = importlib.util.spec_from_file_location(
            "sparkrise_baseline_contract_under_test", p
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        assert module.revision == "0001_baseline"
        assert module.down_revision is None
        hints = typing.get_type_hints(module)
        assert hints.get("revision") is str
        assert hints.get("down_revision") == (str | None)

        with pytest.raises(NotImplementedError):
            module.downgrade()

        class _BombOp:
            """任何 op 访问都视为发生了 DDL 副作用。"""

            def __getattr__(self, name: str):
                raise AssertionError(f"downgrade 不应触碰 op.{name}")

        monkeypatch.setattr(module, "op", _BombOp())
        with pytest.raises(NotImplementedError):
            module.downgrade()
