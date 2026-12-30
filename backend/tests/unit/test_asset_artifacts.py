"""asset 产物分组契约测试（产物/导出/引用/许可/准入）。

真实 MySQL 的 18 场景 47 项验证已在 WL-137 完成。
"""

from __future__ import annotations

import inspect
from pathlib import Path

from sparkrise.modules.asset.infrastructure.persistence.artifact_repository import (
    ARTIFACT_STATUS,
    LICENSE_STATUS,
    REFERENCE_STATUS,
    ArtifactRepository,
    AssetLicenseRepository,
    AssetReferenceRepository,
    ExportRepository,
    ModelAccessPolicyRepository,
)

ART_FILE = (
    Path(__file__).resolve().parents[2]
    / "src" / "sparkrise" / "modules" / "asset"
    / "infrastructure" / "persistence" / "artifact_repository.py"
)


class TestArtifact:
    def test_producer_idempotency(self) -> None:
        """**幂等键**：``(producer_service, registration_command_id)``。

        不是去重优化，而是正确性要求——worker 重试不能产生两份产物。
        """
        src = inspect.getsource(ArtifactRepository.register)
        assert "producer_service = :svc" in src
        assert "registration_command_id = :cmd" in src
        assert "idempotent" in src

    def test_producer_traceability(self) -> None:
        """完整生产溯源：service/run/attempt/lease_epoch。"""
        src = inspect.getsource(ArtifactRepository.register)
        for field in (
            "producer_service", "producer_run_id",
            "producer_attempt_id", "producer_lease_epoch",
        ):
            assert field in src, f"缺 {field}"

    def test_lease_epoch_non_negative(self) -> None:
        src = inspect.getsource(ArtifactRepository.register)
        assert "producer_lease_epoch < 0" in src

    def test_dual_snapshots(self) -> None:
        """``source_snapshot``（输入）+ ``scope_snapshot``（范围）。"""
        src = inspect.getsource(ArtifactRepository.register)
        assert "source_snapshot" in src
        assert "scope_snapshot" in src

    def test_status_whitelist(self) -> None:
        assert ARTIFACT_STATUS == {"pending", "ready", "failed", "archived"}

    def test_soft_delete_sets_archived(self) -> None:
        src = inspect.getsource(ArtifactRepository.soft_delete)
        assert "status = 'archived'" in src


class TestExport:
    def test_command_idempotency(self) -> None:
        """``command_id`` 唯一——双击不会重复导出/计费。"""
        src = inspect.getsource(ExportRepository.create_record)
        assert "command_id = :cmd" in src
        assert "idempotent" in src

    def test_authorization_snapshot(self) -> None:
        """导出时快照授权状态——事后可验证"当时是否有权导出"。"""
        src = inspect.getsource(ExportRepository.create_record)
        assert "authorization_snapshot" in src

    def test_negative_size_rejected(self) -> None:
        src = inspect.getsource(ExportRepository.create_file)
        assert "size_bytes < 0" in src


class TestAssetReference:
    def test_dual_revision_binding(self) -> None:
        """唯一键含**两侧修订**：资源侧 + 消费者侧。"""
        src = inspect.getsource(AssetReferenceRepository.create)
        assert "resource_revision" in src
        assert "consumer_revision" in src

    def test_snapshot_hash(self) -> None:
        """``resource_snapshot_hash`` 验证引用时资源状态。"""
        src = inspect.getsource(AssetReferenceRepository.create)
        assert "sha256" in src
        assert "resource_snapshot_hash" in src

    def test_idempotent_on_same_tuple(self) -> None:
        src = inspect.getsource(AssetReferenceRepository.create)
        assert "idempotent" in src

    def test_has_active_references(self) -> None:
        """**删除前检查**：有活跃引用则不能删。"""
        src = inspect.getsource(AssetReferenceRepository.has_active_references)
        assert "status = 'active'" in src

    def test_release_is_cas(self) -> None:
        src = inspect.getsource(AssetReferenceRepository.release)
        assert "revision = :rev" in src
        assert "status = 'active'" in src

    def test_status_whitelist(self) -> None:
        assert REFERENCE_STATUS == {"active", "released", "orphaned"}

    def test_create_locks_library_root_before_insert(self) -> None:
        """C1：引用登记与清空/恢复共用库根锁，锁在写之前。"""
        src = inspect.getsource(AssetReferenceRepository.create)
        assert "lock_row(" in src
        assert 'table="asset_library"' in src
        assert "FOR UPDATE" not in src.upper()
        assert src.index("lock_row(") < src.index("INSERT INTO asset_asset_reference")

    def test_create_rejects_deleted_or_deleting_asset(self) -> None:
        """C1：不能给已删/清理中的素材新建 active 引用（GC 删对象会变悬空引用）。"""
        src = inspect.getsource(AssetReferenceRepository.create)
        assert "asset_asset" in src
        assert "deleted_at" in src
        assert "deleting" in src
        assert "ConflictError" in src


class TestLicense:
    def test_versioned_not_overwritten(self) -> None:
        """**许可版本化**：改条款要新建版本，不覆盖。

        原因：历史产物可能已按旧许可发布，覆盖会让"当时是否有权用"
        变得不可查。
        """
        src = inspect.getsource(AssetLicenseRepository.create)
        assert "MAX(license_version)" in src
        assert "+ 1" in src

    def test_valid_until_optional(self) -> None:
        """与头像不同：素材许可可**无期限**。

        素材可以永久授权，肖像权不行（``asset_avatar.auth_expire`` 是 NOT NULL）。
        """
        sig = inspect.signature(AssetLicenseRepository.create)
        assert sig.parameters["valid_until"].default is None

    def test_time_range_checked(self) -> None:
        src = inspect.getsource(AssetLicenseRepository.create)
        assert "valid_until <= valid_from" in src

    def test_rights_holder_required(self) -> None:
        src = inspect.getsource(AssetLicenseRepository.create)
        assert "rights_holder" in src

    def test_check_usable_four_states(self) -> None:
        """可用性判定的四个失败态。"""
        src = inspect.getsource(AssetLicenseRepository.check_usable)
        assert "no_active_license" in src
        assert "not_yet_valid" in src
        assert "expired" in src
        assert "channel_not_allowed" in src

    def test_status_whitelist(self) -> None:
        assert LICENSE_STATUS == {"pending", "valid", "expired", "revoked"}


class TestModelAccessPolicy:
    def test_default_stage_is_stage_name_not_bool(self) -> None:
        """**我第一版写错的地方**：``default_stage`` 是 VARCHAR(32) 阶段名，
        不是布尔。

        「是否默认」由 ``is_default`` 表达，``default_stage`` 存的是
        「默认阶段叫哪个」（如 ``'production'``）。

        文档摘要里这两列相邻，极易混淆。
        """
        src = inspect.getsource(ModelAccessPolicyRepository.upsert)
        # default_stage 参与的是字符串长度校验，不是 bool 转换
        assert "len(default_stage) > 32" in src
        # is_default 才是布尔
        assert "1 if is_default else 0" in src

    def test_policy_version_not_null(self) -> None:
        """``policy_version`` 是 NOT NULL，第一版漏了导致 1364。"""
        src = inspect.getsource(ModelAccessPolicyRepository.upsert)
        assert "policy_version" in src
        assert "policy_version < 1" in src

    def test_resolve_default_stage(self) -> None:
        """**一个作用域只能有一个默认阶段**（由唯一键保证）。"""
        src = inspect.getsource(ModelAccessPolicyRepository.resolve_default_stage)
        assert "default_stage IS NOT NULL" in src
        assert "is_default = 1" in src

    def test_upsert_updates_policy_version(self) -> None:
        src = inspect.getsource(ModelAccessPolicyRepository.upsert)
        assert "policy_version = policy_version + 1" in src


class TestBoundaries:
    def test_only_asset_tables(self) -> None:
        import re

        src = ART_FILE.read_text(encoding="utf-8")
        tables = {
            t.lower()
            for t in re.findall(r"(?:FROM|JOIN|UPDATE|INTO)\s+(asset_[a-z_]+)", src)
        }
        allowed = {
            "asset_artifact",
            "asset_export_record",
            "asset_export_file",
            "asset_asset_reference",
            "asset_asset_license",
            "asset_model_access_policy",
            # C1：引用 create 复核素材仍可被引用（未删除/未清理）
            "asset_asset",
        }
        unknown = tables - allowed
        assert not unknown, f"意外引用 {unknown}"

    def test_uses_timezone_helpers(self) -> None:
        src = ART_FILE.read_text(encoding="utf-8")
        assert "ensure_utc" in src
        assert "to_db_naive" in src

    def test_no_orm(self) -> None:
        src = ART_FILE.read_text(encoding="utf-8")
        assert "declarative_base" not in src
        assert "from sqlalchemy.orm" not in src
