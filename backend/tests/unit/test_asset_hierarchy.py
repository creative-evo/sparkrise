"""asset 层级与闭包表契约测试。

真实 MySQL 的 15 场景 35 项验证已在 WL-134 完成。

**重点锁定闭包表的三条铁律**：
1. 每个节点必须有自引用行 (X,X,0)
2. 移动时**只删跨子树边**，保留子树内部边（否则孙节点断链）
3. 防环：新父不能是子树内任何节点
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path

import pytest

from sparkrise.modules.asset.infrastructure.persistence.hierarchy_repository import (
    OPERATIONS,
    ClosureRepository,
    HierarchyChangeRepository,
    HierarchyRepository,
    HierarchySchemaRepository,
)

HIR_FILE = (
    Path(__file__).resolve().parents[2]
    / "src" / "sparkrise" / "modules" / "asset"
    / "infrastructure" / "persistence" / "hierarchy_repository.py"
)


class TestOperations:
    def test_operation_whitelist(self) -> None:
        """白名单以 `26` DBT-081 的枚举为准（`03` §244 的四个结构动作 + 内部动作）。

        历史拼法 ``delete_node`` / ``schema_activate`` 保留在集合里，只为读得懂
        存量审计行；新代码写的是 ``retire_node`` / ``activate_schema``。
        """
        assert {
            "create_node",
            "rename_node",
            "move_node",
            "retire_node",
            "restore_node",
            "activate_schema",
            "update_profile",
        } <= OPERATIONS
        assert {"retire_node", "restore_node", "activate_schema"} <= OPERATIONS

    def test_record_validates_operation(self) -> None:
        src = inspect.getsource(HierarchyChangeRepository.record)
        assert "OPERATIONS" in src


class TestSelfReference:
    """铁律 1：每个节点必须有 ``(X,X,0)``。"""

    def test_add_node_inserts_self_row(self) -> None:
        src = inspect.getsource(ClosureRepository.add_node)
        # 必须插入 depth=0 的自引用
        assert "VALUES (:t, :w, :lib, :nid, :nid, 0, :now)" in src

    def test_has_self_row_helper(self) -> None:
        src = inspect.getsource(ClosureRepository.has_self_row)
        assert "ancestor_node_id = :nid AND descendant_node_id = :nid" in src
        assert "depth = 0" in src

    def test_add_node_inherits_parent_ancestors(self) -> None:
        """新节点必须继承父的全部祖先，深度 +1。"""
        src = inspect.getsource(ClosureRepository.add_node)
        assert "descendant_node_id = :pid" in src
        assert "int(r[\"depth\"]) + 1" in src


class TestSubtreeMove:
    """铁律 2：只删跨子树边，保留内部边。"""

    def test_only_deletes_cross_subtree_edges(self) -> None:
        """**关键**：DELETE 必须同时限定 descendant IN 子树
        且 ancestor NOT IN 子树。

        若把子树内部边也删了，重建时只补自引用会导致
        孙节点与父节点的边丢失（WL-134 实测到的 bug）。
        """
        src = inspect.getsource(ClosureRepository.move_subtree)
        assert "descendant_node_id IN (" in src
        assert "ancestor_node_id NOT IN (" in src

    def test_upsert_new_ancestor_edges(self) -> None:
        """补新祖先边用 ON DUPLICATE 幂等。"""
        src = inspect.getsource(ClosureRepository.move_subtree)
        assert "ON DUPLICATE KEY UPDATE" in src

    def test_preserves_relative_depth(self) -> None:
        """深度 = 新祖先深度 + 子树内相对深度。"""
        src = inspect.getsource(ClosureRepository.move_subtree)
        assert "anc_depth + sid_rel" in src

    def test_move_syncs_parent_pointer(self) -> None:
        """闭包是派生数据、节点行才是真值：移动必须同时改 ``parent_node_id``。

        只改闭包会得到「路径查询说新父、列子节点说旧父」的自相矛盾库。
        """
        src = inspect.getsource(ClosureRepository.move_subtree)
        assert "parent_node_id = :pid" in src
        assert "UPDATE asset_business_node" in src

    def test_returns_affected_count(self) -> None:
        src = inspect.getsource(ClosureRepository.move_subtree)
        assert "return started" in src
        assert "len(subtree_ids)" in src


class TestCyclePrevention:
    """铁律 3：防环。"""

    def test_reject_sibling_within_subtree(self) -> None:
        src = inspect.getsource(ClosureRepository.move_subtree)
        assert "new_parent_id in subtree_ids" in src
        assert "环" in src

    def test_depth_limit_checked(self) -> None:
        src = inspect.getsource(ClosureRepository.move_subtree)
        assert "max_depth" in src
        assert "超过上限" in src

    def test_missing_node_raises(self) -> None:
        src = inspect.getsource(ClosureRepository.move_subtree)
        assert "NotFoundError" in src


class TestIntegrityCheck:
    def test_validate_checks_depth0(self) -> None:
        src = inspect.getsource(ClosureRepository.validate_integrity)
        assert "depth = 0 AND ancestor_node_id <> descendant_node_id" in src

    def test_validate_checks_cycles(self) -> None:
        src = inspect.getsource(ClosureRepository.validate_integrity)
        assert "bidirectional" in src or "cycles" in src

    def test_returns_ok_flag(self) -> None:
        src = inspect.getsource(ClosureRepository.validate_integrity)
        assert '"ok"' in src


class TestHierarchyContainer:
    def test_get_or_create_idempotent(self) -> None:
        """``uk (tenant, library)`` 保证一库一树。"""
        src = inspect.getsource(HierarchyRepository.get_or_create)
        assert "tenant_id = :t AND library_id = :lib" in src
        # 先查后插
        assert src.index("SELECT") < src.index("INSERT")

    def test_bump_is_cas(self) -> None:
        src = inspect.getsource(HierarchyRepository.bump_tree_revision)
        assert "revision = :rev" in src

    def test_two_revisions_independent(self) -> None:
        """``tree_revision`` 与 ``authz_revision`` 是独立字段。"""
        src = inspect.getsource(HierarchyRepository.bump_tree_revision)
        # 只递增 tree_revision，不动 authz_revision
        assert "tree_revision = tree_revision + 1" in src
        assert "authz_revision" not in src


class TestSchema:
    def test_hash_is_sha256(self) -> None:
        src = inspect.getsource(HierarchySchemaRepository.create)
        assert "sha256" in src
        assert "sort_keys=True" in src  # 保证同内容同 hash

    def test_seal_locks(self) -> None:
        src = inspect.getsource(HierarchySchemaRepository.seal)
        assert "sealed_at IS NULL" in src  # 只能封一次

    def test_activate_is_cas(self) -> None:
        src = inspect.getsource(HierarchySchemaRepository.activate)
        assert "revision = :rev" in src


class TestChangeLog:
    def test_schema_ids_required(self) -> None:
        """**真实 DDL**：``before_schema_id``/``after_schema_id`` 是 NOT NULL。

        文档摘要未体现，实测插入时才报 1048。
        """
        # 注解是字符串（`from __future__ import annotations`），且
        # `get_type_hints` 需要解析 TYPE_CHECKING 里的 AsyncSession，
        # 会 NameError。所以直接查源码签名文本。
        src = inspect.getsource(HierarchyChangeRepository.record)
        assert "before_schema_id: str," in src
        assert "after_schema_id: str," in src
        # 不能是可空类型
        assert "before_schema_id: str | None" not in src
        assert "after_schema_id: str | None" not in src

    def test_command_id_unique(self) -> None:
        """``command_id`` 唯一 —— 命令幂等。"""
        src = inspect.getsource(HierarchyChangeRepository.find_by_command)
        assert "command_id = :cmd" in src


class TestBoundaries:
    def test_only_asset_tables(self) -> None:
        src = HIR_FILE.read_text(encoding="utf-8")
        tables = {
            t.lower()
            for t in re.findall(
                r"(?:FROM|JOIN|UPDATE|INTO)\s+(asset_[a-z_]+)", src
            )
        }
        allowed = {
            "asset_business_hierarchy",
            "asset_business_node_closure",
            "asset_business_node",
            "asset_hierarchy_schema",
            "asset_hierarchy_change",
        }
        unknown = tables - allowed
        assert not unknown, f"意外引用 {unknown}"

    def test_uses_timezone_helpers(self) -> None:
        src = HIR_FILE.read_text(encoding="utf-8")
        assert "ensure_utc" in src
        assert "to_db_naive" in src
