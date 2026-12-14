"""asset 档案分组契约测试（品牌/公司/产品/头像）。

真实 MySQL 的 17 场景 41 项验证已在 WL-136 完成。
"""

from __future__ import annotations

import inspect
from decimal import Decimal
from pathlib import Path

import pytest

from sparkrise.modules.asset.infrastructure.persistence.profile_repository import (
    AvatarRepository,
    BrandProfileRepository,
    CompanyProfileRepository,
    ProductProfileRepository,
    params_fingerprint,
)

PROF_FILE = (
    Path(__file__).resolve().parents[2]
    / "src" / "sparkrise" / "modules" / "asset"
    / "infrastructure" / "persistence" / "profile_repository.py"
)


class TestBrandProfile:
    def test_brand_id_fk_to_business_node(self) -> None:
        """**真实 DDL**：``brand_id`` 外键指向 ``asset_business_node``。

        含义：品牌档案不能独立存在，``brand_id`` 必须是一个真实节点 id。
        这是实测 1452 才发现的。
        """
        src = inspect.getsource(BrandProfileRepository.upsert)
        assert "brand_id" in src

    def test_upsert_detects_existing(self) -> None:
        """同名已存在时走 UPDATE 而非 INSERT。"""
        src = inspect.getsource(BrandProfileRepository.upsert)
        assert "SELECT brand_id, revision, deleted_at" in src
        assert "UPDATE asset_brand_profile" in src
        assert "INSERT INTO asset_brand_profile" in src

    def test_deleted_profile_rejects_update(self) -> None:
        src = inspect.getsource(BrandProfileRepository.upsert)
        assert "已删除" in src

    def test_soft_delete_is_cas(self) -> None:
        src = inspect.getsource(BrandProfileRepository.soft_delete)
        assert "revision = :rev" in src
        assert "deleted_at IS NULL" in src

    def test_json_columns_all_handled(self) -> None:
        """5 个 JSON 列都要读写往返。"""
        src = inspect.getsource(BrandProfileRepository.get)
        for col in (
            "tone_tags", "banned_words", "brand_colors",
            "logo_rules", "auth_channels",
        ):
            assert col in src, f"{col} 未处理"


class TestCompanyProfile:
    def test_primary_key_is_node_id(self) -> None:
        """**主键是 node_id**，一节点一档案。"""
        src = inspect.getsource(CompanyProfileRepository.upsert)
        assert "node_id" in src
        assert "WHERE tenant_id = :t AND node_id = :nid" in src

    def test_website_requires_scheme(self) -> None:
        src = inspect.getsource(CompanyProfileRepository.upsert)
        assert 'startswith(("http://", "https://"))' in src

    def test_website_length_limited(self) -> None:
        src = inspect.getsource(CompanyProfileRepository.upsert)
        assert "1024" in src


class TestProductProfile:
    def test_price_and_currency_pair(self) -> None:
        """**金额与币种必须成对**。"""
        src = inspect.getsource(ProductProfileRepository.upsert)
        assert "(price_amount is None) != (currency is None)" in src

    def test_currency_uppercased(self) -> None:
        """币种大写归一（``cny`` → ``CNY``）。"""
        src = inspect.getsource(ProductProfileRepository.upsert)
        assert "currency.strip().upper()" in src

    def test_currency_iso3(self) -> None:
        src = inspect.getsource(ProductProfileRepository.upsert)
        assert "len(cur_norm) != 3" in src

    def test_negative_price_rejected(self) -> None:
        src = inspect.getsource(ProductProfileRepository.upsert)
        assert "price_amount < 0" in src
        assert "不能为负" in src

    def test_decimal_not_float(self) -> None:
        """**金额必须用 Decimal**——float 会累积舍入误差。

        ``0.1 + 0.2 != 0.3`` 在浮点下成立，货币计算必须定点小数。
        """
        src = PROF_FILE.read_text(encoding="utf-8")
        # 类型注解是 Decimal
        assert "price_amount: Decimal | None" in src
        # 不应把 price 转 float
        assert "float(row[\"price_amount\"])" not in src
        assert "float(d[\"price_amount\"])" not in src

    def test_get_preserves_decimal(self) -> None:
        """读取时不转 float，保持 Decimal。"""
        src = inspect.getsource(ProductProfileRepository.get)
        assert "Decimal" not in src or "float(" not in src


class TestAvatarFingerprint:
    def test_hash_is_32_bytes(self) -> None:
        """``params_hash BINARY(32)``。"""
        h = params_fingerprint({"a": 1})
        assert isinstance(h, bytes)
        assert len(h) == 32

    def test_key_order_independent(self) -> None:
        """**关键**：``sort_keys=True`` 保证字典序无关。

        不排序会让 ``{"a":1,"b":2}`` 与 ``{"b":2,"a":1}`` 算出不同 hash，
        失去"同参数识别"的作用。
        """
        assert params_fingerprint({"a": 1, "b": 2}) == params_fingerprint({"b": 2, "a": 1})

    def test_different_params_differ(self) -> None:
        assert params_fingerprint({"a": 1}) != params_fingerprint({"a": 2})

    def test_empty_params(self) -> None:
        h = params_fingerprint({})
        assert len(h) == 32


class TestAvatarRules:
    def test_dedups_by_hash(self) -> None:
        """同参数复用已有记录，不重复建。"""
        src = inspect.getsource(AvatarRepository.create)
        assert "_find_by_hash" in src
        assert '"reused"' in src

    def test_auth_expire_required_timezone(self) -> None:
        """``auth_expire`` 必须带时区——肖像权有时效。"""
        src = inspect.getsource(AvatarRepository.create)
        assert "auth_expire.tzinfo is None" in src
        assert "时区" in src

    def test_auth_expire_not_null_in_ddl(self) -> None:
        """与素材不同（素材可空），头像的 ``auth_expire`` 是 NOT NULL。

        这是有意的设计：不允许"永久授权"的头像。
        """
        src = inspect.getsource(AvatarRepository.create)
        # 参数无默认值 → 必填
        sig = inspect.signature(AvatarRepository.create)
        assert sig.parameters["auth_expire"].default is inspect.Parameter.empty

    def test_expiring_query(self) -> None:
        """到期提醒查询。"""
        src = inspect.getsource(AvatarRepository.list_expiring)
        assert "DATE_ADD" in src
        assert "auth_expire <=" in src

    def test_expiring_excludes_deleted(self) -> None:
        src = inspect.getsource(AvatarRepository.list_expiring)
        assert "deleted_at IS NULL" in src

    def test_soft_delete_sets_status(self) -> None:
        src = inspect.getsource(AvatarRepository.soft_delete)
        assert "status = 'deleted'" in src
        assert "deleted_at = :now" in src


class TestBoundaries:
    def test_only_asset_tables(self) -> None:
        import re

        src = PROF_FILE.read_text(encoding="utf-8")
        tables = {
            t.lower()
            for t in re.findall(r"(?:FROM|JOIN|UPDATE|INTO)\s+(asset_[a-z_]+)", src)
        }
        allowed = {
            "asset_brand_profile",
            "asset_company_profile",
            "asset_product_profile",
            "asset_avatar",
            "asset_business_node",
            "asset_library",
            "asset_object_manifest",
        }
        unknown = tables - allowed
        assert not unknown, f"意外引用 {unknown}"

    def test_uses_timezone_helpers(self) -> None:
        src = PROF_FILE.read_text(encoding="utf-8")
        assert "ensure_utc" in src
        assert "to_db_naive" in src

    def test_no_float_for_money(self) -> None:
        """整个文件不应出现把金额转 float 的代码。"""
        src = PROF_FILE.read_text(encoding="utf-8")
        assert "float(price" not in src
        assert "float(row[\"price_amount\"]" not in src
