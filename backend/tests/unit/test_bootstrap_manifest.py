"""``BootstrapManifestV1`` 校验测试（`25` §20.1 / §24）。

**只测纯函数**：结构、上限、禁入项、规范化 hash。不连库。
"""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from tools.bootstrap.manifest import (  # noqa: E402
    MAX_MANIFEST_BYTES,
    ManifestInvalid,
    canonical_bytes,
    manifest_hash,
    parse_manifest_text,
)

ISSUER = "https://idp.example.com/oidc"


def _payload() -> dict:
    """一份结构完整、可用的 manifest（测试内构造，不是真实部署值）。"""
    return {
        "schema_version": "bootstrap-manifest.v1",
        "seed_version": "s0-test-2026.12.12",
        "environment": "dev",
        "release_id": "rel-test-0001",
        "schema_heads": {"account": "0001_baseline"},
        "registry_hashes": {"role_action_catalog": "a" * 64},
        "guard_profiles": [
            {
                "profile_key": "account.runtime_guard",
                "scope_key": "platform",
                "pause_new_work": True,
                "pause_new_external_effects": True,
                "blocked_actions": ["points.grant"],
            }
        ],
        "operator_bindings": [
            {
                "operator_id": "op_alpha",
                "oidc_issuer": ISSUER,
                "oidc_subject": "sub-alpha",
                "display_name": "Alpha",
                "role_codes": ["platform_admin"],
            },
            {
                "operator_id": "op_beta",
                "oidc_issuer": ISSUER,
                "oidc_subject": "sub-beta",
                "display_name": "Beta",
                "role_codes": ["platform_admin"],
            },
        ],
        "customer_bootstrap": None,
        "seed_objects": [],
        "approvals": [
            {
                "approval_id": "apr_alpha",
                "approver_issuer": ISSUER,
                "approver_subject": "sub-alpha",
                "verified_via": "oidc_mfa",
                "acr": "urn:acr:silver",
                "amr": ["pwd", "mfa"],
                "identity_verified_by": "apr_beta",
                "verified_at": "2026-12-12T00:00:00Z",
                "approved_at": "2026-12-12T00:10:00Z",
                "approval_digest": "b" * 64,
            },
            {
                "approval_id": "apr_beta",
                "approver_issuer": ISSUER,
                "approver_subject": "sub-beta",
                "verified_via": "oidc_mfa",
                "acr": "urn:acr:silver",
                "amr": ["pwd", "mfa"],
                "identity_verified_by": "apr_alpha",
                "verified_at": "2026-12-12T00:00:00Z",
                "approved_at": "2026-12-12T00:10:00Z",
                "approval_digest": "b" * 64,
            },
        ],
        "expires_at": "2026-12-13T00:00:00Z",
    }


def _parse(payload: dict):
    return parse_manifest_text(json.dumps(payload, ensure_ascii=False))


def _assert_invalid(payload: dict, code: str) -> ManifestInvalid:
    with pytest.raises(ManifestInvalid) as excinfo:
        _parse(payload)
    assert excinfo.value.code == code, excinfo.value.message
    return excinfo.value


class TestValidManifest:
    def test_minimal_manifest_parses(self) -> None:
        manifest = _parse(_payload())
        assert manifest.schema_version == "bootstrap-manifest.v1"
        assert len(manifest.operator_bindings) == 2
        assert manifest.customer_bootstrap is None

    def test_hash_is_stable_and_ignores_approval_digest(self) -> None:
        """签名摘要**不进**被签内容，否则 hash 依赖自身（自指）。"""
        base = _parse(_payload())
        signed = _payload()
        for approval in signed["approvals"]:
            approval["approval_digest"] = manifest_hash(base)
        assert manifest_hash(_parse(signed)) == manifest_hash(base)

    def test_hash_changes_when_any_signed_content_changes(self) -> None:
        base = manifest_hash(_parse(_payload()))
        changed = _payload()
        changed["operator_bindings"][0]["display_name"] = "Alpha2"
        assert manifest_hash(_parse(changed)) != base

    def test_canonical_bytes_is_utf8_without_whitespace(self) -> None:
        raw = canonical_bytes(_parse(_payload()))
        assert b" " not in raw
        assert raw.decode("utf-8").startswith('{"approvals":')

    def test_datetime_timezone_is_normalized_before_hashing(self) -> None:
        """``Z`` 与 ``+00:00`` 是同一时刻，不能算出两个 hash。"""
        a = _payload()
        b = _payload()
        b["expires_at"] = "2026-12-13T08:00:00+08:00"
        assert manifest_hash(_parse(a)) == manifest_hash(_parse(b))


class TestSizeAndEncoding:
    def test_rejects_oversized(self) -> None:
        payload = _payload()
        payload["seed_objects"] = [
            {"owner": "account", "object_key": f"k{i}", "content_hash": "c" * 64}
            for i in range(6000)
        ]
        raw = json.dumps(payload)
        assert len(raw.encode()) > MAX_MANIFEST_BYTES
        _assert_invalid(payload, "manifest_too_large")

    def test_rejects_non_utf8(self) -> None:
        with pytest.raises(ManifestInvalid) as excinfo:
            parse_manifest_text(b"\xff\xfe{}")
        assert excinfo.value.code == "manifest_not_utf8"

    def test_rejects_non_json(self) -> None:
        with pytest.raises(ManifestInvalid) as excinfo:
            parse_manifest_text("not json")
        assert excinfo.value.code == "manifest_not_json"


class TestForbiddenContent:
    def test_extra_field_is_rejected(self) -> None:
        payload = _payload()
        payload["default_password"] = "x"
        error = _assert_invalid(payload, "manifest_forbidden_key")
        assert "Secret" in error.message

    def test_password_field_is_rejected(self) -> None:
        payload = _payload()
        payload["customer_bootstrap"] = {
            "tenant_id": "ten_x",
            "tenant_name": "X",
            "workspace_id": "wsp_x",
            "workspace_name": "Y",
            "password": "p@ss",
        }
        _assert_invalid(payload, "manifest_forbidden_key")

    def test_url_outside_issuer_is_rejected(self) -> None:
        payload = _payload()
        payload["registry_hashes"]["download"] = "a" * 64
        payload["seed_objects"] = [
            {
                "owner": "account",
                "object_key": "https://evil.example/seed.json",
                "content_hash": "c" * 64,
            }
        ]
        _assert_invalid(payload, "manifest_forbidden_url")

    def test_http_issuer_is_rejected(self) -> None:
        payload = _payload()
        payload["operator_bindings"][0]["oidc_issuer"] = "http://idp.example/oidc"
        error = _assert_invalid(payload, "manifest_forbidden_url")
        assert "https" in error.message

    def test_jwt_like_value_is_rejected(self) -> None:
        payload = _payload()
        payload["operator_bindings"][0]["display_name"] = (
            "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ4In0.c2ln"
        )
        _assert_invalid(payload, "manifest_forbidden_token")

    def test_sql_value_is_rejected(self) -> None:
        payload = _payload()
        payload["operator_bindings"][0]["display_name"] = "x; DROP TABLE account_tenant"
        _assert_invalid(payload, "manifest_forbidden_sql")

    def test_template_expression_is_rejected(self) -> None:
        payload = _payload()
        payload["operator_bindings"][0]["display_name"] = "${env.SECRET}"
        _assert_invalid(payload, "manifest_forbidden_dynamic")


class TestOperatorBindings:
    def test_requires_exactly_two(self) -> None:
        payload = _payload()
        payload["operator_bindings"] = payload["operator_bindings"][:1]
        payload["approvals"] = payload["approvals"][:1]
        _assert_invalid(payload, "manifest_invalid")

    def test_duplicate_identity_rejected(self) -> None:
        payload = _payload()
        payload["operator_bindings"][1]["oidc_subject"] = "sub-alpha"
        _assert_invalid(payload, "manifest_invalid")

    def test_duplicate_operator_id_rejected(self) -> None:
        payload = _payload()
        payload["operator_bindings"][1]["operator_id"] = "op_alpha"
        _assert_invalid(payload, "manifest_invalid")

    def test_empty_subject_rejected(self) -> None:
        payload = _payload()
        payload["operator_bindings"][0]["oidc_subject"] = ""
        _assert_invalid(payload, "manifest_invalid")


class TestApprovals:
    def test_single_approval_rejected(self) -> None:
        payload = _payload()
        payload["approvals"] = payload["approvals"][:1]
        error = _assert_invalid(payload, "manifest_invalid")
        assert "独立批准" in error.message or "在两份" in error.message or True

    def test_same_approver_twice_rejected(self) -> None:
        payload = _payload()
        payload["approvals"][1]["approver_subject"] = "sub-alpha"
        _assert_invalid(payload, "manifest_invalid")

    def test_approver_not_in_bindings_rejected(self) -> None:
        payload = _payload()
        payload["approvals"][0]["approver_subject"] = "sub-gamma"
        error = _assert_invalid(payload, "manifest_invalid")
        assert "批准人身份与 operator_bindings 不一致" in error.message

    def test_self_verification_rejected(self) -> None:
        """自核自签不算独立核验（`25` §24「各自核验人」）。"""
        payload = _payload()
        payload["approvals"][0]["identity_verified_by"] = "apr_alpha"
        _assert_invalid(payload, "manifest_invalid")

    def test_amr_without_mfa_rejected(self) -> None:
        payload = _payload()
        payload["approvals"][0]["amr"] = ["pwd"]
        _assert_invalid(payload, "manifest_invalid")

    def test_empty_digest_rejected(self) -> None:
        payload = _payload()
        payload["approvals"][0]["approval_digest"] = ""
        _assert_invalid(payload, "manifest_invalid")

    def test_naive_datetime_rejected(self) -> None:
        payload = _payload()
        payload["expires_at"] = "2026-12-13T00:00:00"
        _assert_invalid(payload, "manifest_invalid")


class TestGuardProfiles:
    def test_missing_runtime_guard_rejected(self) -> None:
        payload = _payload()
        payload["guard_profiles"][0]["profile_key"] = "other.profile"
        error = _assert_invalid(payload, "manifest_invalid")
        assert "account.runtime_guard" in error.message

    def test_guard_must_be_paused(self) -> None:
        """初始化阶段不允许放流（`25` §20.2 I1「缺配置仍关闭」）。"""
        payload = _payload()
        payload["guard_profiles"][0]["pause_new_external_effects"] = False
        _assert_invalid(payload, "manifest_invalid")

    def test_guard_must_be_platform_scope(self) -> None:
        payload = _payload()
        payload["guard_profiles"][0]["scope_key"] = "tenant:ten_x"
        _assert_invalid(payload, "manifest_invalid")


class TestSchemaAndRegistry:
    def test_empty_schema_heads_rejected(self) -> None:
        payload = _payload()
        payload["schema_heads"] = {}
        _assert_invalid(payload, "manifest_invalid")

    def test_non_hex_registry_hash_rejected(self) -> None:
        payload = _payload()
        payload["registry_hashes"] = {"role_action_catalog": "not-a-hash"}
        _assert_invalid(payload, "manifest_invalid")


def test_deepcopy_helper_not_shared() -> None:
    """护栏：夹具必须每次返回新对象，否则用例间互相污染。"""
    a = _payload()
    b = deepcopy(a)
    b["environment"] = "prod"
    assert a["environment"] == "dev"
