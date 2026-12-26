"""asset 仓储契约测试（静态 + 假 session）。

真实 MySQL 的 35 项验证已在 WL-131 完成；本文件锁定关键规则。
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path

import pytest

from sparkrise.modules.asset.domain.entities import (
    Asset,
    AssetStatus,
    AssetVersion,
    Library,
    LibraryStatus,
    RightsStatus,
)
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    ALLOWED_TABLES,
    AssetRepository,
    AssetVersionRepository,
    BusinessNodeRepository,
    LibraryRepository,
    ObjectManifestRepository,
    _json_list,
    normalize_name,
)

REPO_FILE = (
    Path(__file__).resolve().parents[2]
    / "src" / "sparkrise" / "modules" / "asset"
    / "infrastructure" / "persistence" / "repositories.py"
)


class TestBoundaries:
    def test_all_asset_prefix(self) -> None:
        for t in ALLOWED_TABLES:
            assert t.startswith("asset_"), f"{t} 不是 asset_ 前缀"

    def test_no_account_tables(self) -> None:
        """asset 模块不能碰 account 表（`25` §2 禁止跨模块）。"""
        for t in ALLOWED_TABLES:
            assert not t.startswith("account_")

    def test_sql_only_own_tables(self) -> None:
        src = REPO_FILE.read_text(encoding="utf-8")
        tables = {
            t.lower()
            for t in re.findall(
                r"(?:FROM|JOIN|UPDATE|INTO)\s+(asset_[a-z_]+)", src, re.I
            )
        }
        unknown = tables - ALLOWED_TABLES
        assert not unknown, f"引用了未声明的表: {unknown}"

    def test_no_orm(self) -> None:
        src = REPO_FILE.read_text(encoding="utf-8")
        assert "declarative_base" not in src
        assert "from sqlalchemy.orm" not in src


class TestPointerPostponed:
    """`26` §2.3：指针后置——先插主档、插版本、再回填指针。"""

    def test_create_asset_leaves_pointer_null(self) -> None:
        src = inspect.getsource(AssetRepository.create)
        # INSERT 里 current_version_id 必须是 NULL
        assert "current_version_id" in src
        assert re.search(r"1,\s*NULL,\s*:rights", src) or "NULL" in src

    def test_set_current_version_is_cas(self) -> None:
        src = inspect.getsource(AssetRepository.set_current_version)
        assert "revision = :rev" in src
        assert "expected_revision" in src

    def test_has_version_property(self) -> None:
        """实体暴露 has_version 便于调用方判断"是否完成首次上传"。"""
        assert hasattr(Asset, "has_version")


class TestVersionImmutability:
    """`26` §2.1：不可变记录的载荷不更新。"""

    def test_no_update_of_version_payload(self) -> None:
        """版本仓储**不应有**更新载荷的方法。"""
        src = inspect.getsource(AssetVersionRepository)
        # 只允许 next_version_no / create / 只读查询（AS-39 游标分页 + BUG-05 按 file_key 定位版本）
        methods = re.findall(r"async def (\w+)\(", src)
        assert set(methods) == {
            "binding_for_intent",
            "next_version_no",
            "create",
            "list_for_asset",
            "list_for_asset_page",
            "find_by_file_key",
            "get_by_id",
        }, f"版本仓储不应有额外方法: {methods}"

    def test_version_no_is_max_plus_one(self) -> None:
        src = inspect.getsource(AssetVersionRepository.next_version_no)
        assert "MAX(version_no)" in src

    def test_source_revision_recorded(self) -> None:
        """`26`：版本记录基于哪次主档修订。"""
        src = inspect.getsource(AssetVersionRepository.create)
        assert "source_revision" in src


class TestSoftDelete:
    def test_library_delete_frees_active_name(self) -> None:
        """**关键**：软删除必须置 NULL 释放唯一键，否则同名库建不回来。"""
        src = inspect.getsource(LibraryRepository.soft_delete)
        assert "active_name = NULL" in src

    def test_asset_delete_sets_status(self) -> None:
        src = inspect.getsource(AssetRepository.soft_delete)
        assert "deleted_at = :now" in src
        assert "status = :del" in src

    def test_soft_delete_is_cas(self) -> None:
        for fn in (LibraryRepository.soft_delete, AssetRepository.soft_delete):
            src = inspect.getsource(fn)
            assert "revision = :rev" in src


class TestNameNormalization:
    def test_nfkc_strip_casefold(self) -> None:
        """`26` §2.1：NFKC + 去首尾空白 + casefold。"""
        assert normalize_name("  Test LIB  ") == "test lib"

    def test_fullwidth_normalized(self) -> None:
        # 全角转半角
        assert normalize_name("ＡＢＣ") == "abc"

    def test_too_long_rejected_not_truncated(self) -> None:
        """`26` §2.1：超长**拒绝，不截断**。"""
        with pytest.raises(Exception, match="255"):
            normalize_name("x" * 300)


class TestJsonColumns:
    def test_list_from_python_list(self) -> None:
        assert _json_list(["a", "b"]) == ("a", "b")

    def test_list_from_json_str(self) -> None:
        assert _json_list('["a","b"]') == ("a", "b")

    def test_list_from_bytes(self) -> None:
        assert _json_list(b'["x"]') == ("x",)

    def test_none_gives_empty(self) -> None:
        assert _json_list(None) == ()

    def test_garbage_gives_empty(self) -> None:
        assert _json_list("not json") == ()


class TestStatusEnums:
    def test_unknown_status_degrades(self) -> None:
        """未知状态降级为 UNKNOWN 而不是抛错（历史数据可能有新状态）。"""
        assert AssetStatus("some_new_status") is AssetStatus.UNKNOWN

    def test_known_statuses(self) -> None:
        assert AssetStatus("pending") is AssetStatus.PENDING
        assert AssetStatus("ready") is AssetStatus.READY

    def test_rights_status_values(self) -> None:
        assert {r.value for r in RightsStatus} == {
            "unknown", "cleared", "restricted", "expired"
        }

    def test_library_status_default(self) -> None:
        assert LibraryStatus.ENABLED.value == "enabled"


class TestGeneratedColumn:
    """`root_slot` 是生成列，**不可显式写入**（WL-131 实测 3105 错误）。"""

    def test_business_node_insert_omits_root_slot(self) -> None:
        src = inspect.getsource(BusinessNodeRepository.create)
        insert_part = src.split("INSERT INTO asset_business_node", 1)[1]
        insert_part = insert_part.split('"""', 1)[0]
        # 列清单里不能有 root_slot
        first_paren = insert_part.split(") VALUES")[0]
        assert "root_slot" not in first_paren, (
            "root_slot 是生成列，不能出现在 INSERT 列清单"
        )


class TestForeignDependencies:
    """asset 的外键依赖链：node → asset → manifest → version。"""

    def test_node_repo_exists(self) -> None:
        """`asset_asset.business_node_id` 复合外键指向 node，必须先建节点。"""
        assert hasattr(BusinessNodeRepository, "create")

    def test_manifest_repo_exists(self) -> None:
        """`asset_asset_version.object_id` 外键指向 manifest。"""
        assert hasattr(ObjectManifestRepository, "register")

    def test_manifest_key_hash(self) -> None:
        """key_hash 是 object_key 的 sha256（BINARY(32)）。"""
        src = inspect.getsource(ObjectManifestRepository.register)
        assert "sha256" in src
        assert "key_hash" in src


class TestTimezoneHandling:
    """WL-130 的教训：所有 DATETIME 读取必须补时区。"""

    def test_row_mappers_use_ensure_utc(self) -> None:
        src = REPO_FILE.read_text(encoding="utf-8")
        # 三个 row mapper 都要用
        assert src.count("ensure_utc(row[") >= 8, "行映射应普遍使用 ensure_utc"

    def test_writes_use_to_db_naive(self) -> None:
        src = REPO_FILE.read_text(encoding="utf-8")
        assert "to_db_naive" in src
        assert src.count("to_db_naive(") >= 4
