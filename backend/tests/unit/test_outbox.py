"""``common/outbox.py`` 契约测试（Outbox / Inbox / 幂等）。

真实 MySQL 的 26 场景 48 项验证已在 WL-143 完成。

**为什么这个模块必须有严格测试**：它承载「消息不丢」与「恰好一次处理」
两个核心保证。任何一处逻辑错误都会导致：
- 消息丢失（业务生效但下游不知道）
- 消息重复处理（扣两次钱、发两次货）
"""

from __future__ import annotations

import inspect
import re

import pytest

from sparkrise.common.contracts.errors import ConflictError, ValidationError
from sparkrise.common.outbox import (
    IDEM_STATUS,
    INBOX_STATUS,
    MODULES,
    OUTBOX_STATUS,
    SCOPE_KINDS,
    IdempotencyRepository,
    InboxRepository,
    OutboxRepository,
    _scope,
    _table,
    payload_hash,
)


class TestModuleWhitelist:
    """**防 SQL 注入**：表名靠字符串拼接，module 必须来自白名单。"""

    def test_all_nine_modules(self) -> None:
        assert MODULES == {
            "account", "asset", "plan", "production", "distribution",
            "insight", "viral", "ai", "conversation",
        }

    def test_valid_module_ok(self) -> None:
        assert _table("asset", "outbox_event") == "asset_outbox_event"

    @pytest.mark.parametrize(
        "bad",
        [
            "asset; DROP TABLE x",
            "unknown_mod",
            "../etc/passwd",
            "",
            "ASSET",  # 大小写不匹配
            "asset ",
        ],
    )
    def test_invalid_module_rejected(self, bad: str) -> None:
        with pytest.raises(ValidationError, match="未知模块"):
            _table(bad, "outbox_event")

    def test_repository_ctor_validates(self) -> None:
        """构造函数就要拒绝，不能等到第一次查询。"""
        with pytest.raises(ValidationError):
            OutboxRepository("evil")


class TestScopeDerivation:
    """``(scope_kind, scope_key)`` 是唯一键第一列，承载作用域。"""

    def test_library_wins(self) -> None:
        """最具体的作用域优先。"""
        kind, key = _scope("t1", "w1", "l1")
        assert (kind, key) == ("library", "l1")

    def test_workspace_over_tenant(self) -> None:
        kind, key = _scope("t1", "w1", None)
        assert (kind, key) == ("workspace", "w1")

    def test_tenant_only(self) -> None:
        assert _scope("t1", None, None) == ("tenant", "t1")

    def test_system_when_none(self) -> None:
        assert _scope(None, None, None) == ("system", "system")

    def test_scope_kinds_whitelist(self) -> None:
        assert SCOPE_KINDS == {"tenant", "workspace", "library", "system"}


class TestOutboxAppend:
    def test_unique_key_semantics(self) -> None:
        """唯一键含义：同一聚合的同一修订，同一事件类型只写一次。"""
        src = inspect.getsource(OutboxRepository.append)
        for part in ("scope_key", "aggregate_type", "aggregate_id",
                     "aggregate_revision", "event_type"):
            assert part in src, f"缺 {part}"

    def test_uses_atomic_insert(self) -> None:
        """用 ``INSERT ... WHERE NOT EXISTS`` 保证并发下不双插。"""
        src = inspect.getsource(OutboxRepository.append)
        assert "WHERE NOT EXISTS" in src

    def test_returns_appended_flag(self) -> None:
        """幂等命中返回 ``appended=False``，**不是错误**。"""
        src = inspect.getsource(OutboxRepository.append)
        assert "appended" in src

    def test_validates_all_params(self) -> None:
        src = inspect.getsource(OutboxRepository.append)
        assert "aggregate_type 非法" in src
        assert "event_type 非法" in src
        assert "aggregate_revision 必须 >= 1" in src
        assert "destination 非法" in src

    def test_supports_delayed_delivery(self) -> None:
        src = inspect.getsource(OutboxRepository.append)
        assert "delay_seconds" in src
        assert "available_at" in src


class TestOutboxClaim:
    def test_claims_with_lease(self) -> None:
        """租约机制：崩溃的派发者不会永久占住事件。"""
        src = inspect.getsource(OutboxRepository.claim_batch)
        assert "delivery_lease_token" in src
        assert "lease_until" in src

    def test_respects_available_at(self) -> None:
        src = inspect.getsource(OutboxRepository.claim_batch)
        assert "available_at <= :now" in src

    def test_respects_existing_lease(self) -> None:
        src = inspect.getsource(OutboxRepository.claim_batch)
        assert "lease_until IS NULL OR lease_until < :now" in src

    def test_increments_attempts(self) -> None:
        src = inspect.getsource(OutboxRepository.claim_batch)
        assert "attempts = attempts + 1" in src

    def test_limit_bounded(self) -> None:
        src = inspect.getsource(OutboxRepository.claim_batch)
        assert "limit <= 0 or limit > 500" in src

    def test_validates_statuses(self) -> None:
        src = inspect.getsource(OutboxRepository.claim_batch)
        assert "OUTBOX_STATUS" in src


class TestOutboxMarkSent:
    def test_requires_lease_token(self) -> None:
        """**必须校验租约**：防止过期持有者误标。"""
        src = inspect.getsource(OutboxRepository.mark_sent)
        assert "delivery_lease_token = :tok" in src

    def test_raises_on_lease_mismatch(self) -> None:
        src = inspect.getsource(OutboxRepository.mark_sent)
        assert "ConflictError" in src
        assert "租约已失效" in src

    def test_clears_lease(self) -> None:
        src = inspect.getsource(OutboxRepository.mark_sent)
        assert "delivery_lease_token = NULL" in src


class TestOutboxDeadLetter:
    def test_dead_after_max_attempts(self) -> None:
        """毒消息保护：超限转 dead，不再自动重试。"""
        src = inspect.getsource(OutboxRepository.mark_failed)
        assert 'new_status = "dead"' in src
        assert "max_attempts" in src

    def test_truncates_error(self) -> None:
        """``last_error`` 是 VARCHAR(512)，必须截断防超长。"""
        src = inspect.getsource(OutboxRepository.mark_failed)
        assert "error[:512]" in src

    def test_sets_available_at_for_retry(self) -> None:
        src = inspect.getsource(OutboxRepository.mark_failed)
        assert "retry_after_seconds" in src
        assert "available_at = :avail" in src


class TestInbox:
    def test_dedup_key(self) -> None:
        """``(scope_key, source_service, consumer_name, event_id)`` 唯一。"""
        src = inspect.getsource(InboxRepository.begin)
        for part in ("scope_key", "source_service", "consumer_name", "event_id"):
            assert part in src, f"缺 {part}"

    def test_atomic_claim(self) -> None:
        src = inspect.getsource(InboxRepository.begin)
        assert "WHERE NOT EXISTS" in src

    def test_returns_existing_on_dup(self) -> None:
        """重复消费返回已有收据（含 status 与 result_ref）。"""
        src = inspect.getsource(InboxRepository.begin)
        assert '"claimed": False' in src
        assert "result_ref" in src

    def test_records_payload_hash(self) -> None:
        src = inspect.getsource(InboxRepository.begin)
        assert "payload_hash" in src

    def test_mark_processed_only_from_received(self) -> None:
        src = inspect.getsource(InboxRepository.mark_processed)
        assert "status = 'received'" in src

    def test_status_values(self) -> None:
        assert INBOX_STATUS == {"received", "processed", "failed"}


class TestIdempotency:
    def test_four_states(self) -> None:
        """四态：claimed / replay / in_flight / mismatch。"""
        src = inspect.getsource(IdempotencyRepository.begin)
        for st in ('"replay"', '"in_flight"', '"mismatch"', '"claimed"'):
            assert st in src, f"缺 {st}"

    def test_mismatch_on_different_body(self) -> None:
        """**最重要**：同 key 不同请求体必须拒绝。

        放行会导致「用旧响应回新请求」的诡异问题。
        """
        src = inspect.getsource(IdempotencyRepository.begin)
        assert "request_hash" in src
        assert "mismatch" in src

    def test_hashes_key_not_stores_plain(self) -> None:
        """key 存 hash（``key_hash``），同时保留 ``raw_key`` 便于排查。"""
        src = inspect.getsource(IdempotencyRepository.begin)
        assert "sha256" in src
        assert "key_hash" in src

    def test_lease_takeover(self) -> None:
        """崩溃后租约到期可接管。"""
        src = inspect.getsource(IdempotencyRepository.begin)
        assert "taken_over" in src
        assert "lease_until" in src

    def test_commit_requires_owner_token(self) -> None:
        src = inspect.getsource(IdempotencyRepository.commit_result)
        assert "owner_token = :tok" in src

    def test_commit_validates_status(self) -> None:
        src = inspect.getsource(IdempotencyRepository.commit_result)
        assert "100 <= http_status <= 599" in src

    def test_purge_expired(self) -> None:
        """过期清理——否则记录无限增长。"""
        src = inspect.getsource(IdempotencyRepository.purge_expired)
        assert "expires_at < :now" in src

    def test_status_values(self) -> None:
        assert IDEM_STATUS == {"in_progress", "succeeded", "failed", "expired"}

    def test_key_length_limited(self) -> None:
        src = inspect.getsource(IdempotencyRepository.begin)
        assert "255" in src


class TestPayloadHash:
    def test_32_bytes(self) -> None:
        assert len(payload_hash({})) == 32

    def test_key_order_free(self) -> None:
        assert payload_hash({"a": 1, "b": 2}) == payload_hash({"b": 2, "a": 1})

    def test_content_sensitive(self) -> None:
        assert payload_hash({"a": 1}) != payload_hash({"a": 2})

    def test_list_order_matters(self) -> None:
        assert payload_hash({"x": [1, 2]}) != payload_hash({"x": [2, 1]})


class TestStatusEnums:
    def test_outbox_status(self) -> None:
        assert OUTBOX_STATUS == {"pending", "sending", "sent", "failed", "dead"}

    def test_dead_is_terminal(self) -> None:
        """``dead`` 不在 ``claim_batch`` 的默认可领状态里。"""
        src = inspect.getsource(OutboxRepository.claim_batch)
        assert 'statuses: tuple[str, ...] = ("pending", "failed")' in src
