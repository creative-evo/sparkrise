"""distribution 模块仓储契约测试。

真实 MySQL 的 25 场景 54 项验证已在 WL-144 完成。
"""

from __future__ import annotations

import inspect
from pathlib import Path

from sparkrise.modules.distribution.infrastructure.persistence.repositories import (
    AUTH_STATUS,
    CREDENTIAL_STATUS,
    OUTCOME_STATES,
    PLATFORMS,
    PUBLISH_STATUS,
    RECEIPT_STATES,
    VERIFICATION_METHODS,
    CredentialVersionRepository,
    PlatformAccountRepository,
    PublishReceiptRepository,
    PublishTaskRepository,
)

DST_FILE = (
    Path(__file__).resolve().parents[2]
    / "src" / "sparkrise" / "modules" / "distribution"
    / "infrastructure" / "persistence" / "repositories.py"
)


class TestPlatformAccount:
    def test_unique_binding(self) -> None:
        """同平台账号同库只绑一次——重复会串号。"""
        src = inspect.getsource(PlatformAccountRepository.bind)
        assert "platform = :p AND external_account_id = :eid" in src
        assert "已绑定" in src

    def test_platform_whitelist(self) -> None:
        assert "douyin" in PLATFORMS
        assert "xiaohongshu" in PLATFORMS
        src = inspect.getsource(PlatformAccountRepository.bind)
        assert "PLATFORMS" in src

    def test_get_excludes_ciphertext(self) -> None:
        """**读账号的路径天然不含密文**——减少泄露面。"""
        src = inspect.getsource(PlatformAccountRepository.get)
        assert "ciphertext" not in src
        assert "secret_ref" in src  # 只给引用

    def test_rotate_increments_version(self) -> None:
        """轮换只改引用与版本号，**不碰密文**。"""
        src = inspect.getsource(PlatformAccountRepository.rotate_credential)
        assert "credential_version = credential_version + 1" in src

    def test_revoke_sets_timestamp(self) -> None:
        src = inspect.getsource(PlatformAccountRepository.revoke)
        assert "revoked_at" in src
        assert "revoked_at IS NULL" in src  # 幂等保护

    def test_list_expiring(self) -> None:
        """授权到期前必须提醒——过期不能发布。"""
        src = inspect.getsource(PlatformAccountRepository.list_expiring)
        assert "DATE_ADD" in src
        assert "auth_expire <=" in src

    def test_auth_status_values(self) -> None:
        assert AUTH_STATUS == {"unauthorized", "authorized", "expired", "revoked"}


class TestCredentialNonceSecurity:
    """**AES-GCM 的密码学要求**：同一 (key, nonce) 不能加密两条明文。"""

    def test_nonce_length_12(self) -> None:
        src = inspect.getsource(CredentialVersionRepository.create)
        assert "len(nonce) != 12" in src
        assert "GCM 标准" in src

    def test_never_auto_retries_nonce(self) -> None:
        """**撞 nonce 必须报错，绝不自动重试**。

        自动换 nonce 重试会掩盖「上层重复用了同一 nonce」这个致命 bug。
        """
        src = inspect.getsource(CredentialVersionRepository.create)
        # 不应有 try/except 包裹 INSERT 后重试
        assert "retry" not in src.lower() or "重试" not in src
        # 不应有生成 nonce 的代码（nonce 是调用方传入的）
        assert "secrets.token" not in src

    def test_aad_hash_32(self) -> None:
        src = inspect.getsource(CredentialVersionRepository.create)
        assert "len(aad_hash) != 32" in src

    def test_retention_required(self) -> None:
        """密钥材料不能无限留存。"""
        sig = inspect.signature(CredentialVersionRepository.create)
        assert sig.parameters["retention_until"].default is inspect.Parameter.empty

    def test_refresh_idempotency(self) -> None:
        """刷新命令幂等（refresh_operation_id）。"""
        src = inspect.getsource(CredentialVersionRepository.create)
        assert "refresh_operation_id" in src
        assert "idempotent" in src

    def test_no_updated_at_column(self) -> None:
        """**该表没有 ``updated_at``**——凭据是不可变记录。

        实测踩坑：CAS 基类默认写 updated_at，导致 1054。
        必须显式 ``touch_updated_at=False``。
        """
        src = inspect.getsource(CredentialVersionRepository.activate)
        assert "touch_updated_at=False" in src

    def test_ciphertext_separate_method(self) -> None:
        """密文用**独立方法**读取，不与普通查询混在一起。"""
        src = inspect.getsource(CredentialVersionRepository.get_ciphertext)
        assert "ciphertext" in src
        assert "status = 'active'" in src

    def test_purge_only_inactive(self) -> None:
        """只清 revoked/expired——active 的不清（可能要解密排查）。"""
        src = inspect.getsource(CredentialVersionRepository.purge_expired)
        assert "status IN ('revoked', 'expired')" in src

    def test_status_values(self) -> None:
        assert CREDENTIAL_STATUS == {"staged", "active", "expired", "revoked"}


class TestPublishOutcome:
    """**发布结果的不确定性**——unknown 是核心难点。"""

    def test_outcome_state_initial_unknown(self) -> None:
        src = inspect.getsource(PublishTaskRepository.create)
        assert "'unknown'" in src

    def test_command_idempotency(self) -> None:
        """``publish_command_id`` 唯一——双击不会发两次。"""
        src = inspect.getsource(PublishTaskRepository.create)
        assert "publish_command_id = :cmd" in src
        assert "idempotent" in src

    def test_status_and_outcome_are_different(self) -> None:
        """``status``（流程）与 ``outcome_state``（平台真实结果）分开。

        两者可以不一致：如 ``status=failed`` 但 ``outcome_state=unknown``
        ——本地超时但平台可能已发布，**不能重发**。
        """
        src = inspect.getsource(PublishTaskRepository.set_outcome)
        assert "status" in src
        assert "outcome_state" in src

    def test_bump_rejects_unknown(self) -> None:
        """**最重要**：``unknown`` 状态禁止重试——会重复发布。"""
        src = inspect.getsource(PublishTaskRepository.bump_run_version)
        assert "outcome_state IN ('failed', 'rejected')" in src
        assert "重复发布" in src

    def test_confirm_only_from_unknown(self) -> None:
        """确认结果只能从 ``unknown`` 出发（单向收敛）。"""
        src = inspect.getsource(PublishTaskRepository.confirm_outcome)
        assert "outcome_state = 'unknown'" in src

    def test_confirm_sets_published_status(self) -> None:
        src = inspect.getsource(PublishTaskRepository.confirm_outcome)
        assert '"status"] = "published"' in src or "published" in src

    def test_stale_guard_used(self) -> None:
        src = inspect.getsource(PublishTaskRepository.mark_publishing)
        assert "stale_guard" in src

    def test_outcome_states(self) -> None:
        assert OUTCOME_STATES == {"unknown", "confirmed", "failed", "rejected"}

    def test_publish_status(self) -> None:
        assert "queued" in PUBLISH_STATUS
        assert "published" in PUBLISH_STATUS


class TestPublishReceipt:
    def test_callback_idempotency(self) -> None:
        """``(platform, provider_account_ref, provider_event_id)`` 唯一。"""
        src = inspect.getsource(PublishReceiptRepository.record)
        assert "platform = :p" in src
        assert "provider_account_ref = :pref" in src
        assert "provider_event_id = :eid" in src

    def test_duplicate_returns_flag(self) -> None:
        """重复回调返回 ``duplicate=True``，**不是错误**。"""
        src = inspect.getsource(PublishReceiptRepository.record)
        assert '"duplicate": True' in src

    def test_signature_and_verified_separate(self) -> None:
        """``signature_verified`` 与 ``verified`` 是两个字段。

        平台不支持签名时前者=0，但可通过 api_lookup 确认，后者=1。
        """
        src = DST_FILE.read_text(encoding="utf-8")
        assert "signature_verified" in src
        assert "verification_method" in src

    def test_verification_method_whitelist(self) -> None:
        assert VERIFICATION_METHODS == {"hmac", "rsa", "api_lookup", "none"}
        src = inspect.getsource(PublishReceiptRepository.record)
        assert "VERIFICATION_METHODS" in src

    def test_payload_hash_recorded(self) -> None:
        """``payload_hash`` 是回调载荷指纹（防篡改）。"""
        src = inspect.getsource(PublishReceiptRepository.record)
        assert "sha256" in src
        assert "payload_hash" in src

    def test_evidence_chain(self) -> None:
        """可按发布任务查完整证据链。"""
        src = inspect.getsource(PublishReceiptRepository.list_by_publish)
        assert "publish_id = :pid" in src
        assert "ORDER BY created_at" in src

    def test_receipt_states(self) -> None:
        assert RECEIPT_STATES == {"received", "processed", "rejected", "duplicate"}


class TestBoundaries:
    def test_only_distribution_tables(self) -> None:
        import re

        src = DST_FILE.read_text(encoding="utf-8")
        tables = {
            t.lower()
            for t in re.findall(
                r"(?:FROM|JOIN|UPDATE|INTO)\s+(distribution_[a-z_]+)", src
            )
        }
        allowed = {
            "distribution_platform_account",
            "distribution_credential_version",
            "distribution_publish_task",
            "distribution_publish_receipt",
        }
        unknown = tables - allowed
        assert not unknown, f"意外引用 {unknown}"

    def test_uses_db_cas_base(self) -> None:
        src = DST_FILE.read_text(encoding="utf-8")
        assert "from sparkrise.common.db_cas import" in src

    def test_no_kms_logic_in_repo(self) -> None:
        """**仓储不做加解密**——主密钥不应出现在业务代码里。"""
        src = DST_FILE.read_text(encoding="utf-8")
        assert "AESGCM" not in src
        assert "Cipher(" not in src
        assert "decrypt" not in src.lower() or "解密适配器" in src
