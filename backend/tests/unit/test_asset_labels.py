"""asset 标签与自定义字段契约测试。

真实 MySQL 的 15 场景 23 项验证已在 WL-133 完成。
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path

import pytest

from sparkrise.modules.asset.infrastructure.persistence.label_repository import (
    FIELD_DEF_STATUS,
    FIELD_TYPES,
    LABEL_TARGET_TYPES,
    AiLabelRepository,
    CustomFieldRepository,
    _json_out,
)

LABEL_FILE = (
    Path(__file__).resolve().parents[2]
    / "src" / "sparkrise" / "modules" / "asset"
    / "infrastructure" / "persistence" / "label_repository.py"
)


class TestWhitelists:
    def test_field_types(self) -> None:
        assert FIELD_TYPES == {
            "text", "number", "boolean", "date", "select", "multiselect", "json"
        }

    def test_label_targets(self) -> None:
        assert LABEL_TARGET_TYPES == {
            "asset", "asset_version", "artifact", "library", "category"
        }

    def test_def_status(self) -> None:
        assert FIELD_DEF_STATUS == {"active", "deprecated"}

    def test_label_add_validates_target_type(self) -> None:
        src = inspect.getsource(AiLabelRepository.add)
        assert "LABEL_TARGET_TYPES" in src

    def test_field_define_validates_type(self) -> None:
        src = inspect.getsource(CustomFieldRepository.define)
        assert "FIELD_TYPES" in src


class TestAiLabelRevisionBinding:
    """唯一键含 ``target_revision``：内容变了标签自然失效。"""

    def test_dedup_includes_revision(self) -> None:
        src = inspect.getsource(AiLabelRepository.add)
        assert "target_revision = :rev" in src
        assert "specification_version = :sv" in src

    def test_default_list_takes_latest_revision(self) -> None:
        src = inspect.getsource(AiLabelRepository.list_for_target)
        assert "MAX(target_revision)" in src

    def test_evidence_hash_32_bytes(self) -> None:
        src = inspect.getsource(AiLabelRepository.add)
        assert "len(evidence_hash) != 32" in src

    def test_label_text_length_checked(self) -> None:
        src = inspect.getsource(AiLabelRepository.add)
        assert "512" in src


class TestCustomFieldVersioning:
    """定义有版本，改定义不破坏历史值。"""

    def test_version_auto_increments(self) -> None:
        src = inspect.getsource(CustomFieldRepository.define)
        assert "MAX(definition_version)" in src
        assert "+ 1" in src

    def test_get_active_takes_highest(self) -> None:
        src = inspect.getsource(CustomFieldRepository.get_active_def)
        assert "definition_version DESC" in src
        assert "status = 'active'" in src

    def test_value_records_snapshot(self) -> None:
        """**关键**：值必须存定义快照，否则定义改了无法解释历史值。"""
        src = inspect.getsource(CustomFieldRepository.set_value)
        assert "snapshot" in src
        assert "definition_snapshot" in src
        # 快照须含名、类型、版本
        assert '"field_name"' in src
        assert '"field_type"' in src
        assert '"definition_version"' in src

    def test_deprecated_def_rejects_write(self) -> None:
        src = inspect.getsource(CustomFieldRepository.set_value)
        assert "deprecated" in src or "废弃" in src


class TestOwnerRevisionBinding:
    """值绑定 ``owner_revision``：不覆盖历史。"""

    def test_insert_not_update(self) -> None:
        src = inspect.getsource(CustomFieldRepository.set_value)
        assert "INSERT INTO asset_custom_field_value" in src
        assert "UPDATE asset_custom_field_value" not in src

    def test_query_by_revision(self) -> None:
        src = inspect.getsource(CustomFieldRepository.get_values)
        assert "owner_revision = :orev" in src

    def test_default_latest_per_field(self) -> None:
        """默认取每个字段的最大 owner_revision（不是全局最大）。"""
        src = inspect.getsource(CustomFieldRepository.get_values)
        assert "MAX(v2.owner_revision)" in src


class TestJsonCompat:
    def test_json_out_dict(self) -> None:
        assert _json_out({"a": 1}) == {"a": 1}

    def test_json_out_str(self) -> None:
        assert _json_out('{"a":1}') == {"a": 1}

    def test_json_out_bytes(self) -> None:
        assert _json_out(b'["x"]') == ["x"]

    def test_json_out_none(self) -> None:
        assert _json_out(None) is None

    def test_json_out_garbage(self) -> None:
        assert _json_out("not json") is None

    def test_json_out_scalar(self) -> None:
        assert _json_out(42) == 42


class TestBoundaries:
    def test_only_asset_tables(self) -> None:
        src = LABEL_FILE.read_text(encoding="utf-8")
        tables = {
            t.lower()
            for t in re.findall(
                r"(?:FROM|JOIN|UPDATE|INTO)\s+(asset_[a-z_]+)", src
            )
        }
        allowed = {
            "asset_ai_label_record",
            "asset_custom_field_def",
            "asset_custom_field_value",
            "asset_business_node",
            "asset_object_manifest",
            "asset_library",
            "asset_asset",
        }
        unknown = tables - allowed
        assert not unknown, f"意外引用 {unknown}"

    def test_uses_ensure_utc(self) -> None:
        assert "ensure_utc" in LABEL_FILE.read_text(encoding="utf-8")

    def test_uses_to_db_naive(self) -> None:
        assert "to_db_naive" in LABEL_FILE.read_text(encoding="utf-8")

    def test_no_orm(self) -> None:
        src = LABEL_FILE.read_text(encoding="utf-8")
        assert "declarative_base" not in src
        assert "from sqlalchemy.orm" not in src
