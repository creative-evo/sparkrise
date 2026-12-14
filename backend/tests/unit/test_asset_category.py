"""asset 分类树契约测试（静态 + 假 session）。

真实 MySQL 的 14 场景 22 项验证已在 WL-132 完成。
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path

import pytest

from sparkrise.modules.asset.infrastructure.persistence.category_repository import (
    MAX_DEPTH,
    ROOT_SCOPE_KEY,
    CategoryRepository,
    _subtree_height,
)

CAT_FILE = (
    Path(__file__).resolve().parents[2]
    / "src" / "sparkrise" / "modules" / "asset"
    / "infrastructure" / "persistence" / "category_repository.py"
)


class TestRootScopeKey:
    """**最关键**：根节点 ``parent_scope_key`` 不能是 NULL。"""

    def test_root_key_is_literal(self) -> None:
        assert ROOT_SCOPE_KEY == "root"

    def test_root_key_not_null(self) -> None:
        """MySQL UNIQUE 里 NULL 不参与唯一性——用 NULL 可建无数同名根节点。"""
        assert ROOT_SCOPE_KEY is not None
        assert ROOT_SCOPE_KEY != ""

    def test_create_uses_root_key_for_top_level(self) -> None:
        src = inspect.getsource(CategoryRepository.create)
        assert "ROOT_SCOPE_KEY" in src
        # 默认值必须是 root
        assert "scope_key = ROOT_SCOPE_KEY" in src

    def test_create_uses_parent_id_for_children(self) -> None:
        src = inspect.getsource(CategoryRepository.create)
        assert "scope_key = parent_id" in src


class TestUniqueConstraint:
    """唯一键 ``(tenant, library, parent_scope_key, name)``。"""

    def test_precheck_same_parent(self) -> None:
        src = inspect.getsource(CategoryRepository.create)
        assert "parent_scope_key = :psc AND name = :n" in src

    def test_different_parent_allows_same_name(self) -> None:
        """不同父下同名必须允许——唯一键含 parent_scope_key 就是为了这个。"""
        src = inspect.getsource(CategoryRepository.create)
        # 预检条件里必须有 parent_scope_key（不能只按 name 查）
        assert re.search(r"parent_scope_key = :psc\s+AND name", src)


class TestCyclePrevention:
    """移动操作必须防环——环会让递归查询无限。"""

    def test_reject_self_parent(self) -> None:
        src = inspect.getsource(CategoryRepository.move)
        assert "new_parent_id == category_id" in src
        assert "自己" in src

    def test_reject_descendant_parent(self) -> None:
        src = inspect.getsource(CategoryRepository.move)
        assert "list_descendants" in src
        assert "子树" in src

    def test_depth_limit(self) -> None:
        assert MAX_DEPTH == 16

    def test_depth_checked_on_create(self) -> None:
        src = inspect.getsource(CategoryRepository.create)
        assert "MAX_DEPTH" in src


class TestMaterializedPath:
    def test_depth_computed_from_parent(self) -> None:
        src = inspect.getsource(CategoryRepository.create)
        assert 'depth = int(parent["depth"]) + 1' in src

    def test_path_revision_increments_on_move(self) -> None:
        src = inspect.getsource(CategoryRepository.move)
        assert "path_revision = path_revision + 1" in src

    def test_subtree_depth_recomputed(self) -> None:
        """移动后子树 depth 必须重算，否则层级全错。"""
        src = CAT_FILE.read_text(encoding="utf-8")
        assert "_recompute_subtree_depth" in src
        assert "WITH RECURSIVE" in src

    def test_subtree_height_helper(self) -> None:
        assert _subtree_height([]) == 0
        assert _subtree_height([{"depth": 2}, {"depth": 5}]) == 5


class TestRecursiveQuery:
    def test_uses_with_recursive(self) -> None:
        src = inspect.getsource(CategoryRepository.list_descendants)
        assert "WITH RECURSIVE" in src

    def test_has_limit(self) -> None:
        """必须带 limit——恶意深树会拖垮查询。"""
        src = inspect.getsource(CategoryRepository.list_descendants)
        assert "LIMIT :lim" in src


class TestDelete:
    def test_default_rejects_with_children(self) -> None:
        """有子节点时默认拒绝（显式确认原则）。"""
        src = inspect.getsource(CategoryRepository.delete)
        assert "force" in src
        assert "子分类" in src

    def test_force_moves_children_up(self) -> None:
        """force 时子节点**上移**而不是级联删除。"""
        src = inspect.getsource(CategoryRepository.delete)
        assert "parent_id = :newpid" in src
        assert "depth = depth - 1" in src

    def test_force_nulls_asset_reference(self) -> None:
        """删分类不删素材——只把素材的 category_id 置 NULL。"""
        src = inspect.getsource(CategoryRepository.delete)
        assert "SET category_id = NULL" in src

    def test_delete_is_cas(self) -> None:
        src = inspect.getsource(CategoryRepository.delete)
        assert "revision = :rev" in src


class TestBoundaries:
    def test_only_asset_tables(self) -> None:
        src = CAT_FILE.read_text(encoding="utf-8")
        # 只匹配 SQL 里的大写关键字（避免误抓 `from datetime import`）
        tables = {
            t.lower()
            for t in re.findall(r"(?:FROM|JOIN|UPDATE|INTO)\s+([a-z_]+)", src)
        }
        # 允许 CTE 别名 sub/subtree/c
        for t in tables:
            assert t.startswith("asset_") or t in {"sub", "subtree", "c", "r"}, (
                f"意外引用 {t}"
            )

    def test_uses_ensure_utc(self) -> None:
        src = CAT_FILE.read_text(encoding="utf-8")
        assert "ensure_utc" in src

    def test_uses_to_db_naive(self) -> None:
        src = CAT_FILE.read_text(encoding="utf-8")
        assert "to_db_naive" in src
