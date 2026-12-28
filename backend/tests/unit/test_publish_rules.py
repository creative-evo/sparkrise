"""``distribution/application/publish_rules.py`` 纯规则单测（63 号 P-W1）。

覆盖：
1. ``derive_target_key`` / ``target_key_for``（与既有 ``pair_command`` 一致）；
2. ``compute_batch_input_hash`` 确定性、排序无关、字段变化即变、64 hex；
3. ``validate_batch_hash`` 不一致 → 422「批准摘要不一致」，未给/一致通过；
4. ``validate_no_duplicate_targets`` 重复账号、同（账号,版本）、重复键 → 422；
5. ``derive_publish_view`` 各状态分支（D3：按证据派生，unknown 禁重发、
   未确认前绝不显示 public、旧 published 无证据不追溯公开）；
6. ``capability_matrix``（抖音/小红书/其它平台、授权过期/撤销）。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from sparkrise.common.contracts.errors import ValidationError
from sparkrise.modules.distribution.application import publish_rules as rules
from sparkrise.modules.distribution.application.publish_rules import (
    PublishCaption,
    PublishTargetV2,
    capability_matrix,
    compute_batch_input_hash,
    derive_publish_view,
    derive_target_key,
    parse_artifact_ref,
    target_key_for,
    validate_batch_hash,
    validate_no_duplicate_targets,
    validate_platform_fields,
)


def _target(
    account: str = "pa_1",
    *,
    artifact_ref: str = "art_1:1",
    target_key: str | None = "tk_1",
    title: str = "标题",
    description: str = "正文",
    tags: list[str] | None = None,
    cover_ref: str | None = "covers/a.png",
    ratio: str | None = "9:16",
    schedule_time: datetime | None = None,
    schedule_tz: str = "Asia/Shanghai",
    approval_hash: str = "hash_v1",
    visibility: str | None = None,
    platform_options: dict | None = None,
) -> PublishTargetV2:
    return PublishTargetV2(
        target_key=target_key,
        platform_account_id=account,
        artifact_ref=artifact_ref,
        caption=PublishCaption(
            title=title, description=description, tags=tags or ["tag1"]
        ),
        cover_ref=cover_ref,
        ratio=ratio,
        schedule_time=schedule_time,
        schedule_tz=schedule_tz,
        approval_input_hash=approval_hash,
        visibility=visibility,
        platform_options=platform_options,
    )


# ---------------------------------------------------------------------------
# target key / artifact_ref
# ---------------------------------------------------------------------------


class TestTargetKey:
    def test_derive_matches_legacy_pair_command(self) -> None:
        assert derive_target_key("cmd_1", 0) == "cmd_1:0"
        assert derive_target_key("cmd_1", 19) == "cmd_1:19"

    def test_target_key_prefers_explicit(self) -> None:
        t = _target(target_key="tk_explicit")
        assert target_key_for(t, 3, "cmd_9") == "tk_explicit"

    def test_target_key_falls_back_to_command_index(self) -> None:
        t = _target(target_key=None)
        assert target_key_for(t, 3, "cmd_9") == "cmd_9:3"
        assert target_key_for({"target_key": None}, 0) == "target:0"

    def test_parse_artifact_ref_with_revision(self) -> None:
        assert parse_artifact_ref("art_1:3") == ("art_1", 3, False)

    def test_parse_artifact_ref_without_revision_defaults_to_one(self) -> None:
        assert parse_artifact_ref("art_1") == ("art_1", 1, True)

    @pytest.mark.parametrize("bad", ["", " :1", "art_1:0", "art_1:-1", "art_1:01", "art_1:abc", "a" * 160 + ":1"])
    def test_parse_artifact_ref_rejects_bad(self, bad: str) -> None:
        with pytest.raises(ValueError):
            parse_artifact_ref(bad)

    def test_target_model_rejects_bad_artifact_ref(self) -> None:
        from pydantic import ValidationError as PydanticValidationError

        with pytest.raises(PydanticValidationError):
            _target(artifact_ref="art_1:abc")


# ---------------------------------------------------------------------------
# batch_input_hash
# ---------------------------------------------------------------------------


class TestBatchInputHash:
    def test_hash_is_64_lower_hex(self) -> None:
        h = compute_batch_input_hash([_target()])
        assert len(h) == 64
        assert all(c in "0123456789abcdef" for c in h)

    def test_hash_is_order_independent(self) -> None:
        a = _target("pa_1", target_key="a")
        b = _target("pa_2", target_key="b", artifact_ref="art_2:1")
        c = _target("pa_3", target_key="c", artifact_ref="art_3:1")
        assert compute_batch_input_hash([a, b, c]) == compute_batch_input_hash([c, a, b])
        assert compute_batch_input_hash([b, c, a]) == compute_batch_input_hash([a, b, c])

    def test_hash_is_deterministic_across_calls(self) -> None:
        targets = [_target("pa_1", target_key="a"), _target("pa_2", target_key="b", artifact_ref="art_2:1")]
        assert compute_batch_input_hash(targets) == compute_batch_input_hash(targets)

    def test_schedule_time_normalized_to_utc(self) -> None:
        """同一时刻不同时区表示 → 摘要必须一致（UTC 规范串）。"""
        from datetime import timezone

        tz8 = timezone(timedelta(hours=8))
        t_utc = _target(schedule_time=datetime(2026, 12, 23, 1, 0, tzinfo=UTC))
        t_cn = _target(schedule_time=datetime(2026, 12, 23, 9, 0, tzinfo=tz8))
        assert compute_batch_input_hash([t_utc]) == compute_batch_input_hash([t_cn])

    @pytest.mark.parametrize(
        "mutate",
        [
            {"title": "改标题"},
            {"description": "改正文"},
            {"tags": ["改tag"]},
            {"cover_ref": "covers/b.png"},
            {"ratio": "16:9"},
            {"schedule_tz": "UTC"},
            {"approval_hash": "hash_v2"},
            {"artifact_ref": "art_1:2"},
            {"account": "pa_2"},
            {"visibility": "public"},
            {"platform_options": {"tid": "123"}},
        ],
    )
    def test_any_approved_field_change_changes_hash(self, mutate: dict) -> None:
        base = _target()
        kwargs = dict(mutate)
        account = kwargs.pop("account", "pa_1")
        changed = _target(account, **kwargs)
        assert compute_batch_input_hash([base]) != compute_batch_input_hash([changed])

    def test_schedule_time_change_changes_hash(self) -> None:
        base = _target(schedule_time=datetime(2026, 12, 23, 1, 0, tzinfo=UTC))
        later = _target(schedule_time=datetime(2026, 12, 23, 2, 0, tzinfo=UTC))
        assert compute_batch_input_hash([base]) != compute_batch_input_hash([later])

    def test_validate_accepts_missing_hash_and_returns_computed(self) -> None:
        targets = [_target()]
        body = {"batch_input_hash": None, "targets": targets}
        assert validate_batch_hash(body) == compute_batch_input_hash(targets)

    def test_validate_accepts_matching_hash(self) -> None:
        targets = [_target()]
        body = {"batch_input_hash": compute_batch_input_hash(targets), "targets": targets}
        assert validate_batch_hash(body) == body["batch_input_hash"]

    def test_validate_rejects_mismatch_with_422(self) -> None:
        body = {"batch_input_hash": "0" * 64, "targets": [_target()]}
        with pytest.raises(ValidationError) as caught:
            validate_batch_hash(body)
        assert caught.value.http_status == 422
        assert "批准摘要不一致" in caught.value.message

    def test_validate_rejects_hash_of_different_set(self) -> None:
        """摘要绑定整个排序后的集合：目标集合变了旧摘要必须失效。"""
        one = [_target("pa_1", target_key="a")]
        two = one + [_target("pa_2", target_key="b", artifact_ref="art_2:1")]
        body = {"batch_input_hash": compute_batch_input_hash(one), "targets": two}
        with pytest.raises(ValidationError):
            validate_batch_hash(body)

    def test_validate_explicit_targets_override(self) -> None:
        """路由补齐 target_key 后传入 resolved targets 复算。"""
        raw = _target(target_key=None)
        resolved = raw.model_copy(update={"target_key": "cmd_1:0"})
        computed = compute_batch_input_hash([resolved])
        body = {"batch_input_hash": computed, "targets": [raw]}
        # 用显式 targets 复算：raw 的 target_key 是 None，与 computed 不同
        with pytest.raises(ValidationError):
            validate_batch_hash(body, targets=[raw])
        assert validate_batch_hash(body, targets=[resolved]) == computed


# ---------------------------------------------------------------------------
# 平台特有发布字段（visibility / platform_options）
# ---------------------------------------------------------------------------


class TestValidatePlatformFields:
    def test_visibility_none_is_ok(self) -> None:
        validate_platform_fields("douyin")  # 不抛

    def test_visibility_valid_is_ok(self) -> None:
        validate_platform_fields("douyin", visibility="public")
        validate_platform_fields("weibo", visibility="fans")
        # youtube 有必填 category_id，测 visibility 需同时满足必填
        validate_platform_fields(
            "youtube", visibility="unlisted", platform_options={"category_id": "22"}
        )

    def test_visibility_bad_enum_rejected_422(self) -> None:
        with pytest.raises(ValidationError) as caught:
            validate_platform_fields("douyin", visibility="unlisted")
        assert caught.value.http_status == 422
        assert "可见性" in caught.value.message

    def test_visibility_unknown_platform_rejected(self) -> None:
        """未配置 visibility 枚举的平台，给了 visibility 一律拒绝。"""
        with pytest.raises(ValidationError):
            validate_platform_fields("nope", visibility="public")

    def test_platform_options_valid_key_ok(self) -> None:
        validate_platform_fields("bilibili", platform_options={"tid": "123"})
        validate_platform_fields("douyin", platform_options={"poi_name": "外滩"})

    def test_platform_options_unknown_key_rejected(self) -> None:
        with pytest.raises(ValidationError) as caught:
            validate_platform_fields("douyin", platform_options={"tid": "123"})
        assert caught.value.http_status == 422

    def test_platform_options_rejected_for_platform_without_keys(self) -> None:
        """白名单里没有该平台时，任何键都拒绝。"""
        with pytest.raises(ValidationError):
            validate_platform_fields("weibo", platform_options={"x": "1"})

    def test_required_key_missing_rejected(self) -> None:
        with pytest.raises(ValidationError) as caught:
            validate_platform_fields("bilibili")
        assert "tid" in caught.value.message

    def test_required_key_empty_rejected(self) -> None:
        with pytest.raises(ValidationError):
            validate_platform_fields("youtube", platform_options={"category_id": ""})

    def test_required_key_satisfied(self) -> None:
        validate_platform_fields("youtube", platform_options={"category_id": "22"})

    def test_value_coerced_to_str_for_check(self) -> None:
        """数字分区/分类（客户端可能传数字）按字符串口径校验非空。"""
        validate_platform_fields("bilibili", platform_options={"tid": 123})


# ---------------------------------------------------------------------------
# 重复目标
# ---------------------------------------------------------------------------


class TestNoDuplicateTargets:
    def test_unique_targets_pass(self) -> None:
        validate_no_duplicate_targets(
            [
                _target("pa_1", target_key="a"),
                _target("pa_2", target_key="b", artifact_ref="art_2:1"),
            ]
        )

    def test_same_account_same_artifact_rejected(self) -> None:
        with pytest.raises(ValidationError) as caught:
            validate_no_duplicate_targets(
                [_target("pa_1", target_key="a"), _target("pa_1", target_key="b")]
            )
        assert caught.value.http_status == 422
        assert "重复" in caught.value.message

    def test_same_account_different_artifact_rejected(self) -> None:
        """31 原文：拒绝重复账号（即使产物版本不同）。"""
        with pytest.raises(ValidationError) as caught:
            validate_no_duplicate_targets(
                [
                    _target("pa_1", target_key="a", artifact_ref="art_1:1"),
                    _target("pa_1", target_key="b", artifact_ref="art_1:2"),
                ]
            )
        assert caught.value.http_status == 422
        assert "重复的平台账号" in caught.value.message

    def test_duplicate_target_key_rejected(self) -> None:
        with pytest.raises(ValidationError) as caught:
            validate_no_duplicate_targets(
                [
                    _target("pa_1", target_key="dup"),
                    _target("pa_2", target_key="dup", artifact_ref="art_2:1"),
                ]
            )
        assert caught.value.http_status == 422
        assert "target_key 重复" in caught.value.message


# ---------------------------------------------------------------------------
# derive_publish_view（D3：按证据派生）
# ---------------------------------------------------------------------------


def _row(**overrides) -> dict:
    base = {
        "status": "queued",
        "outcome_state": "unknown",
        "published_url": None,
        "external_publish_id": None,
        "error_code": None,
        "platform": "douyin",
        "schedule_time": None,
        "source_snapshot": {"target_key": "cmd_1:0"},
    }
    base.update(overrides)
    return base


class TestDerivePublishView:
    def test_queued_without_schedule_is_accepted_not_called(self) -> None:
        v = derive_publish_view(_row())
        assert v["progress_stage"] == "accepted"
        assert v["outbound_state"] == "not_called"
        assert v["platform_state"] == "unverified"
        assert v["next_action"] == "wait"
        assert v["resend_allowed"] is False
        assert v["target_key"] == "cmd_1:0"

    def test_queued_with_schedule_is_scheduled(self) -> None:
        v = derive_publish_view(
            _row(schedule_time=datetime(2026, 12, 23, 1, 0, tzinfo=UTC))
        )
        assert v["progress_stage"] == "scheduled"
        assert v["outbound_state"] == "not_called"

    def test_pending_approval(self) -> None:
        v = derive_publish_view(_row(status="pending_approval"))
        assert v["progress_stage"] == "pending_approval"
        assert v["outbound_state"] == "not_called"

    def test_pending_review_maps_to_pending_approval(self) -> None:
        v = derive_publish_view(_row(status="pending_review"))
        assert v["progress_stage"] == "pending_approval"

    def test_publishing_defaults_to_uploading(self) -> None:
        v = derive_publish_view(_row(status="publishing", outcome_state="unknown"))
        assert v["progress_stage"] == "uploading"
        assert v["outbound_state"] == "unknown"
        assert v["next_action"] == "reconcile"
        assert v["resend_allowed"] is False

    def test_publishing_stage_submitting_from_snapshot(self) -> None:
        v = derive_publish_view(
            _row(
                status="publishing",
                outcome_state="unknown",
                source_snapshot={"stage": "submitting", "target_key": "k"},
            )
        )
        assert v["progress_stage"] == "submitting"

    def test_confirmed_with_external_id_is_submitted_unverified(self) -> None:
        v = derive_publish_view(
            _row(
                status="published",
                outcome_state="confirmed",
                external_publish_id="dy_item_1",
            )
        )
        assert v["progress_stage"] == "finished"
        assert v["outbound_state"] == "submitted"
        # 已确认只代表平台接收；公开状态未核验 → 不是 public
        assert v["platform_state"] == "unverified"
        assert v["next_action"] == "check_receipt"
        assert v["resend_allowed"] is False

    def test_confirmed_with_published_url_is_submitted(self) -> None:
        v = derive_publish_view(
            _row(
                status="published",
                outcome_state="confirmed",
                published_url="https://www.douyin.com/video/1",
            )
        )
        assert v["outbound_state"] == "submitted"
        assert v["platform_state"] == "unverified"

    def test_old_published_without_evidence_not_retroactive_public(self) -> None:
        """旧 status=published 但没有作品 id / 链接证据 → 不追溯公开。"""
        v = derive_publish_view(
            _row(
                status="published",
                outcome_state="confirmed",
                source_snapshot={"target_key": "k", "audit_state": "public"},
            )
        )
        assert v["platform_state"] == "unverified"
        assert v["next_action"] == "check_receipt"

    @pytest.mark.parametrize("audit", ["under_review", "rejected", "public"])
    def test_confirmed_with_audit_evidence(self, audit: str) -> None:
        v = derive_publish_view(
            _row(
                status="published",
                outcome_state="confirmed",
                external_publish_id="dy_item_1",
                source_snapshot={"target_key": "k", "audit_state": audit},
            )
        )
        assert v["platform_state"] == audit
        assert v["outbound_state"] == "submitted"
        if audit == "public":
            assert v["next_action"] == "none"
        elif audit == "under_review":
            assert v["next_action"] == "wait"
        else:
            assert v["next_action"] == "retry_single_or_export"

    def test_unconfirmed_audit_public_not_trusted(self) -> None:
        """未 confirmed 前即使快照写了 public 也绝不显示 public。"""
        v = derive_publish_view(
            _row(
                status="failed",
                outcome_state="unknown",
                external_publish_id="dy_item_1",
                source_snapshot={"target_key": "k", "audit_state": "public"},
            )
        )
        assert v["platform_state"] == "unverified"
        assert v["outbound_state"] == "unknown"
        assert v["resend_allowed"] is False

    def test_unknown_outcome_never_resend(self) -> None:
        v = derive_publish_view(
            _row(status="failed", outcome_state="unknown", error_code="timeout")
        )
        assert v["outbound_state"] == "unknown"
        assert v["progress_stage"] == "stopped"
        assert v["next_action"] == "reconcile"
        assert v["resend_allowed"] is False

    def test_failed_outcome_is_failed_allows_single_retry(self) -> None:
        v = derive_publish_view(
            _row(status="failed", outcome_state="failed", error_code="platform_unauthorized:401")
        )
        assert v["outbound_state"] == "failed"
        assert v["next_action"] == "retry_single_or_export"
        assert v["resend_allowed"] is True
        assert v["platform_state"] == "unverified"

    def test_rejected_outcome_is_rejected_allows_single_retry(self) -> None:
        v = derive_publish_view(
            _row(status="failed", outcome_state="rejected", error_code="rejected:400")
        )
        assert v["outbound_state"] == "rejected"
        assert v["next_action"] == "retry_single_or_export"
        assert v["resend_allowed"] is True

    def test_failed_outcome_on_queued_not_resendable(self) -> None:
        """resend_allowed 还要求 status ∈ {failed, dead}。"""
        v = derive_publish_view(_row(status="queued", outcome_state="failed"))
        assert v["outbound_state"] == "not_called"
        assert v["resend_allowed"] is False

    def test_cancelled(self) -> None:
        v = derive_publish_view(_row(status="cancelled"))
        assert v["progress_stage"] == "cancelled"
        assert v["outbound_state"] == "not_called"
        assert v["next_action"] == "none"
        assert v["resend_allowed"] is False

    def test_manual_export_snapshot_next_action(self) -> None:
        v = derive_publish_view(
            _row(
                status="queued",
                source_snapshot={"target_key": "k", "delivery_mode": "manual_export"},
            )
        )
        assert v["outbound_state"] == "not_called"
        assert v["next_action"] == "download_or_verify"

    def test_xiaohongshu_not_called_goes_to_download_or_verify(self) -> None:
        v = derive_publish_view(_row(platform="xiaohongshu"))
        assert v["next_action"] == "download_or_verify"

    def test_snapshot_as_json_string_supported(self) -> None:
        v = derive_publish_view(
            _row(
                status="published",
                outcome_state="confirmed",
                external_publish_id="dy_1",
                source_snapshot='{"target_key": "tk_json", "audit_state": "public"}',
            )
        )
        assert v["target_key"] == "tk_json"
        assert v["platform_state"] == "public"

    def test_missing_snapshot_is_safe(self) -> None:
        v = derive_publish_view({"status": "queued", "outcome_state": "unknown"})
        assert v["target_key"] is None
        assert v["outbound_state"] == "not_called"


# ---------------------------------------------------------------------------
# capability_matrix
# ---------------------------------------------------------------------------


NOW = datetime(2026, 12, 22, 0, 0, tzinfo=UTC)


def _account(**overrides) -> dict:
    base = {
        "platform": "douyin",
        "auth_status": "authorized",
        "auth_expire": NOW + timedelta(days=30),
        "revoked_at": None,
    }
    base.update(overrides)
    return base


class TestCapabilityMatrix:
    def test_douyin_authorized_can_auto_publish(self) -> None:
        m = capability_matrix(_account(), now=NOW)
        assert m["can_auto_publish"] is True
        assert m["can_export"] is True
        assert m["can_mobile_share"] is False

    def test_douyin_no_expire_is_ok(self) -> None:
        m = capability_matrix(_account(auth_expire=None), now=NOW)
        assert m["can_auto_publish"] is True

    def test_douyin_expired_cannot_auto_publish(self) -> None:
        m = capability_matrix(_account(auth_expire=NOW - timedelta(seconds=1)), now=NOW)
        assert m["can_auto_publish"] is False
        assert m["can_export"] is True
        assert any("过期" in r for r in m["reasons"])

    def test_douyin_revoked_cannot_auto_publish(self) -> None:
        m = capability_matrix(
            _account(auth_status="revoked", revoked_at=NOW - timedelta(days=1)), now=NOW
        )
        assert m["can_auto_publish"] is False
        assert m["can_export"] is True
        assert any("撤销" in r for r in m["reasons"])

    def test_douyin_unauthorized(self) -> None:
        m = capability_matrix(_account(auth_status="unauthorized"), now=NOW)
        assert m["can_auto_publish"] is False
        assert any("授权状态" in r for r in m["reasons"])

    def test_xiaohongshu_default_sdk_not_approved(self) -> None:
        m = capability_matrix(_account(platform="xiaohongshu"), now=NOW)
        assert m["can_auto_publish"] is False
        assert m["can_mobile_share"] is False
        assert m["can_export"] is True
        assert any("SDK" in r for r in m["reasons"])

    def test_xiaohongshu_sdk_approved_and_authorized(self) -> None:
        m = capability_matrix(
            _account(platform="xiaohongshu"), now=NOW, xhs_sdk_approved=True
        )
        assert m["can_mobile_share"] is True
        assert m["can_auto_publish"] is False
        assert m["can_export"] is True

    def test_other_platform_export_only(self) -> None:
        m = capability_matrix(_account(platform="shipinhao"), now=NOW)
        assert m["can_auto_publish"] is False
        assert m["can_mobile_share"] is False
        assert m["can_export"] is True
        assert m["reasons"]

    def test_naive_auth_expire_treated_as_utc(self) -> None:
        m = capability_matrix(
            _account(auth_expire=(NOW + timedelta(days=1)).replace(tzinfo=None)), now=NOW
        )
        assert m["can_auto_publish"] is True


def test_publish_rules_has_no_io_imports() -> None:
    """纯函数模块：不得 import sqlalchemy / httpx / repositories（无 IO）。"""
    import inspect

    src = inspect.getsource(rules)
    for banned in ("sqlalchemy", "httpx", "repositories", "session_scope"):
        assert banned not in src, f"publish_rules 不应依赖 {banned}"
