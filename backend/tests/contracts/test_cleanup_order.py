"""``tools/db/cleanup_order.py`` 契约测试。

真实库验证（造多层数据 → 生成 SQL → 执行 → 零错误清空）已在 WL-135 完成。
本文件把关键规则固化，防止后续改动破坏顺序正确性。

**为什么这类测试重要**：清理脚本漏表或顺序错，
会导致测试数据残留，后续开发反复踩到「脏数据」类诡异 bug。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[3] / "tools" / "db"
sys.path.insert(0, str(TOOLS))

from cleanup_order import (  # noqa: E402
    ForeignKey,
    TableInfo,
    build_cleanup_order,
    parse_ddl,
    render_sql,
)


@pytest.fixture(scope="module")
def tables() -> dict[str, TableInfo]:
    return parse_ddl()


@pytest.fixture(scope="module")
def steps(tables) -> list:
    s, _ = build_cleanup_order(tables)
    return s


class TestForeignKeyGraph:
    def test_parses_all_227_fks(self, tables) -> None:
        """与真实 DDL 精确一致（CHG-013 后 227 个物理 FK：223 + call→query、query→budget、evidence→query、evidence→call）。"""
        total = sum(len(i.foreign_keys) for i in tables.values())
        assert total == 227, f"解析到 {total} 个 FK"

    def test_parses_185_tables(self, tables) -> None:
        # CHG-013 新增 4 张 insight_market_* 表：185 + 4 = 189
        assert len(tables) == 189

    def test_includes_finalize_fks(self, tables) -> None:
        """跨批 FK 在 ddl-99-finalize.sql 里（动态 SQL 格式），必须解析到。"""
        names = {fk.name for i in tables.values() for fk in i.foreign_keys}
        assert "fk_asset_parse_task_rel025" in names

    def test_includes_deferred_cycle_fks(self, tables) -> None:
        """循环后置 FK 在批次文件末尾的 ALTER TABLE 段，必须解析到。"""
        names = {fk.name for i in tables.values() for fk in i.foreign_keys}
        assert "fk_account_cash_entry_rel429" in names

    def test_detects_self_references(self, tables) -> None:
        self_ref = {t for t, i in tables.items() if i.has_self_reference}
        assert "asset_category" in self_ref
        assert "asset_business_node" in self_ref
        assert "account_cash_entry" in self_ref

    def test_detects_generated_columns(self, tables) -> None:
        """``root_slot`` 是生成列，不能显式写。"""
        assert "root_slot" in tables["asset_business_node"].generated_columns


class TestCoverage:
    def test_all_tables_covered(self, tables, steps) -> None:
        """**关键**：漏表会导致数据残留。"""
        covered = {st.table for st in steps}
        missing = set(tables) - covered
        assert not missing, f"漏了 {sorted(missing)[:5]}"

    def test_no_warnings(self, tables) -> None:
        _, warnings = build_cleanup_order(tables)
        assert not warnings, f"有警告: {warnings}"

    def test_no_duplicate_delete_steps(self, steps) -> None:
        """删除步骤每表只出现一次。

        **断环表会有两步**：先 ``null_pointer`` 再 ``delete``——
        这是预期设计（先断链再删），不算重复。
        """
        delete_names = [st.table for st in steps if st.kind != "null_pointer"]
        assert len(delete_names) == len(set(delete_names)), "有重复删除步骤"

    def test_cut_tables_have_two_steps(self, steps) -> None:
        """断环表应有 null_pointer + delete 两步，且 null 在前。"""
        cut = [st for st in steps if st.kind == "null_pointer"]
        assert cut, "应至少有一个断环步骤"
        for st in cut:
            idx_null = steps.index(st)
            idx_del = next(
                i for i, s in enumerate(steps)
                if s.table == st.table and s.kind != "null_pointer"
            )
            assert idx_null < idx_del, f"{st.table} 的 null_pointer 应先于 delete"


class TestTopology:
    def test_children_deleted_before_parents(self, tables, steps) -> None:
        """子表（有外键指向父）必须排在父表之前。

        **断环的表跳过**——循环依赖的固有性质是无法同时满足两侧顺序，
        它们由 ``null_pointer`` 步骤保证。
        """
        order_index: dict[str, int] = {}
        for i, st in enumerate(steps):
            order_index.setdefault(st.table, i)
        cut = {st.table for st in steps if st.kind == "null_pointer"}

        violations = []
        for tname, info in tables.items():
            if tname in cut:
                continue
            for fk in info.foreign_keys:
                if fk.is_self_reference:
                    continue
                p = fk.parent_table
                if p not in order_index or p in cut:
                    continue
                if order_index[tname] > order_index[p]:
                    violations.append(f"{tname} → {p}")
        assert not violations, f"顺序倒置: {violations[:5]}"

    def test_cycles_broken_with_null_pointer(self, tables, steps) -> None:
        """循环外键必须有断环步骤。"""
        cut = {st.table for st in steps if st.kind == "null_pointer"}
        assert len(cut) > 0, "应至少有一个断环步骤"


class TestSelfReference:
    def test_all_self_ref_use_delete_leaves(self, tables, steps) -> None:
        """自引用表**必须**用 ``delete_leaves``（不能一次批量删）。"""
        self_ref = {t for t, i in tables.items() if i.has_self_reference}
        leaf = {st.table for st in steps if st.kind == "delete_leaves"}
        assert self_ref <= leaf, f"缺: {sorted(self_ref - leaf)}"

    def test_uses_last_column_of_composite_fk(self, tables, steps) -> None:
        """**踩过的坑**：复合外键的第一列是 ``tenant_id``，
        真正的父指针在**最后一列**。

        例：``FOREIGN KEY (tenant_id, library_id, parent_node_id)
        REFERENCES asset_business_node (tenant_id, library_id, node_id)``
        """
        by_table = {st.table: st for st in steps if st.kind == "delete_leaves"}
        assert by_table["asset_category"].self_ref_column == "parent_id"
        assert by_table["asset_business_node"].self_ref_column == "parent_node_id"
        # 这几张表的自引用列**不是** tenant_id
        for t in ("asset_category", "asset_business_node", "account_cash_entry"):
            assert by_table[t].self_ref_column != "tenant_id", (
                f"{t} 自引用列识别错了"
            )

    def test_parent_column_resolved(self, steps) -> None:
        by_table = {st.table: st for st in steps if st.kind == "delete_leaves"}
        assert by_table["asset_category"].self_ref_parent_column == "category_id"
        assert by_table["asset_business_node"].self_ref_parent_column == "node_id"


class TestRenderSql:
    def test_skips_tables_without_tenant_id(self, tables, steps) -> None:
        """**踩过的坑**：9 张全局表无 ``tenant_id``（账号/平台操作员/
        AI 版本定义等），按 tenant_id 过滤会报 1054。"""
        sql = render_sql(steps, tenant_id="t1", tables=tables)
        # account_account 无 tenant_id，不应出现在 DELETE 里
        assert "DELETE FROM `account_account`" not in sql
        # 但要在跳过清单里提到
        assert "account_account" in sql

    def test_all_deletes_filtered_by_tenant(self, tables, steps) -> None:
        """**安全要求**：不允许无条件 DELETE。"""
        sql = render_sql(steps, tenant_id="t1", tables=tables)
        for line in sql.splitlines():
            stripped = line.strip()
            if stripped.upper().startswith("DELETE FROM"):
                assert "WHERE tenant_id = @tid" in stripped, stripped

    def test_uses_literal_tenant_parameter(self, tables, steps) -> None:
        sql = render_sql(steps, tenant_id="abc123", tables=tables)
        assert "SET @tid := 'abc123';" in sql

    def test_no_hardcoded_parent_node_id(self, tables, steps) -> None:
        """**踩过的坑**：``delete_leaves`` 模板曾硬编码 ``parent_node_id``，
        对 ``account_cash_entry``（用 ``origin_entry_id``）会报 1054。"""
        sql = render_sql(steps, tenant_id="t1", tables=tables)
        # account_cash_entry 的 delete_leaves 应引用 origin_entry_id
        m = re.search(
            r"delete_leaves: account_cash_entry.*?(?=-- \[|\Z)", sql, re.S
        )
        if m:
            block = m.group(0)
            assert "origin_entry_id" in block, "应使用真实列名"
            assert "parent_node_id" not in block, "不应硬编码"


class TestGeneratedColumnSafety:
    def test_generated_columns_not_set_null(self, tables, steps) -> None:
        """不能对生成列执行 SET NULL（会报 3105）。"""
        sql = render_sql(steps, tenant_id="t1", tables=tables)
        for t, info in tables.items():
            for col in info.generated_columns:
                # 该表的 null_pointer 步骤不应命中生成列
                for st in steps:
                    if st.kind == "null_pointer" and st.table == t:
                        assert st.column != col, (
                            f"{t}.{col} 是生成列，不能 SET NULL"
                        )


class TestNullablePointerGuard:
    """**断环指针必须是可空列**（WL-155 修正的真实缺陷）。"""

    def test_not_null_column_excluded(self) -> None:
        """``NOT NULL`` 列不能当断环指针——置 NULL 会报 1048。

        原实现漏了这条校验，把 ``account_cash_entry.order_id``
        （NOT NULL）当成可断指针，断环后删除仍失败。
        """

        # 构造一个「有外键但列不可空」的表
        info = TableInfo(name="t")
        info.columns = {"id", "order_id"}
        info.nullable_columns = {"id"}  # order_id 不在其中

        info.foreign_keys.append(
            ForeignKey(
                name="fk1",
                child_table="t",
                parent_table="order",
                child_columns=("order_id",),
                parent_columns=("id",),
            )
        )
        assert info.nullable_pointer_columns == []

    def test_nullable_column_included(self) -> None:

        info = TableInfo(name="t")
        info.columns = {"id", "ref_id"}
        info.nullable_columns = {"id", "ref_id"}
        info.foreign_keys.append(
            ForeignKey(
                name="fk1",
                child_table="t",
                parent_table="other",
                child_columns=("ref_id",),
                parent_columns=("id",),
            )
        )
        assert info.nullable_pointer_columns == ["ref_id"]

    def test_generated_column_excluded(self) -> None:

        info = TableInfo(name="t")
        info.columns = {"id", "gen_ref"}
        info.nullable_columns = {"id", "gen_ref"}
        info.generated_columns = {"gen_ref"}
        info.foreign_keys.append(
            ForeignKey(
                name="fk1", child_table="t", parent_table="other",
                child_columns=("gen_ref",), parent_columns=("id",),
            )
        )
        assert info.nullable_pointer_columns == []


class TestMultiCycleBreaking:
    """**每个环都要断**，不能只断一个就 break。"""

    def test_script_has_no_early_break_after_one_cycle(self) -> None:
        """``account`` 有两个环，只断一个会让 9 张表连环删除失败。"""
        from pathlib import Path

        src = (
            Path(__file__).resolve().parents[3] / "tools" / "db" / "cleanup_order.py"
        ).read_text(encoding="utf-8")
        # 旧实现有 `if cut: break`（断一个环就跳出）
        # 新实现用 `broke` 逐环处理，不再提前 break
        assert "if cut:/n                break" not in src
        assert "broke = True" in src

    def test_breaks_all_nullable_edges_in_cycle(self) -> None:
        """环内每张表的可空外键都要断，不只一个。

        ``cash_entry ⇄ recharge_order``：``cash_entry.order_id`` 是 NOT NULL，
        只能断 ``recharge_order.receipt_entry_id`` 那一侧。
        """
        from pathlib import Path

        src = (
            Path(__file__).resolve().parents[3] / "tools" / "db" / "cleanup_order.py"
        ).read_text(encoding="utf-8")
        assert "fk.parent_table not in comp_set" in src


class TestPrintAllFlag:
    def test_print_all_exists(self) -> None:
        """``--print-all`` 供端到端验证取完整步骤列表。"""
        from pathlib import Path

        src = (
            Path(__file__).resolve().parents[3] / "tools" / "db" / "cleanup_order.py"
        ).read_text(encoding="utf-8")
        assert "--print-all" in src
