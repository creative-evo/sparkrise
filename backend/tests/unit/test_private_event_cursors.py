"""31 §19/25: synthetic keys only, no external services or production secrets."""

import base64
import copy
import json
from datetime import UTC, datetime, timedelta

import pytest

from sparkrise.common.auth.private_events import CursorBinding, PrivateEventCursors
from sparkrise.common.contracts.errors import ForbiddenError, PolicyNotConfiguredError

NOW = datetime(2026, 12, 14, tzinfo=UTC)


def ring():
    return {
        "schema_version": "private-events-keyring.v1", "purpose": "private-events.v1", "environment": "dev",
        "active_kid": "a", "keys": [{
            "kid": "a", "status": "active", "key_b64": base64.urlsafe_b64encode(b"a" * 32).decode().rstrip("="),
            "valid_from": (NOW - timedelta(days=1)).isoformat(), "valid_until": (NOW + timedelta(days=1)).isoformat(),
        }],
    }


def binding(**over):
    return CursorBinding(**{
        "tenant_id": "tenant-a", "account_id": "account-a", "conversation_id": "conv-a",
        "turn_id": "turn-a", "run_id": "run-a", "privacy_epoch": 1, **over,
    })


def setup():
    source, clock = ring(), [NOW]
    cursors = PrivateEventCursors(lambda: json.dumps(source), "dev", now=lambda: clock[0])
    return source, clock, cursors


def test_cursor_roundtrip_preserves_large_integer_and_session_deadline():
    _, clock, c = setup()
    expires = NOW + timedelta(seconds=40)
    token = c.issue(binding(), 2**63 + 13, expires)
    assert c.verify(token, binding(), expires).seq == 2**63 + 13
    clock[0] += timedelta(seconds=40)
    assert c.verify(token, binding(), expires).expired


@pytest.mark.parametrize("over", [
    {"tenant_id": "other"}, {"account_id": "other"}, {"conversation_id": "other"},
    {"turn_id": "other"}, {"run_id": "other"}, {"privacy_epoch": 2},
])
def test_binding_mismatch_never_becomes_expired_reset(over):
    _, clock, c = setup()
    expiry = NOW + timedelta(hours=8)
    token = c.issue(binding(), 0, expiry)
    clock[0] += timedelta(minutes=11)
    assert c.verify(token, binding(), expiry).expired
    with pytest.raises(ForbiddenError):
        c.verify(token, binding(**over), expiry)


@pytest.mark.parametrize("bad", ["3", "-1", "pe1.a.not-json.bad", "x" * 2049, "pe1.a.AA==.AA"])
def test_malformed_numeric_or_oversize_cursors_rejected(bad):
    _, _, c = setup()
    with pytest.raises(ForbiddenError):
        c.verify(bad, binding(), NOW + timedelta(hours=1))


def test_valid_signature_modified_in_one_byte_is_rejected():
    _, _, c = setup()
    expiry = NOW + timedelta(hours=1)
    token = c.issue(binding(), 1, expiry)
    parts = token.split(".")
    parts[2] = ("A" if parts[2][0] != "A" else "B") + parts[2][1:]
    with pytest.raises(ForbiddenError):
        c.verify(".".join(parts), binding(), expiry)


def test_rotation_verifies_old_but_issues_new_and_revocation_is_immediate():
    source, _, c = setup()
    expiry = NOW + timedelta(hours=1)
    old = c.issue(binding(), 1, expiry)
    new = copy.deepcopy(source["keys"][0])
    new.update(kid="b", key_b64=base64.urlsafe_b64encode(b"b" * 32).decode().rstrip("="))
    source["keys"][0]["status"] = "verify_only"
    source["keys"].append(new)
    source["active_kid"] = "b"
    assert c.verify(old, binding(), expiry).seq == 1
    assert c.issue(binding(), 2, expiry).startswith("pe1.b.")
    source["keys"][0]["status"] = "revoked"
    with pytest.raises(ForbiddenError):
        c.verify(old, binding(), expiry)


def test_invalid_ring_fails_closed_without_echoing_key():
    source, _, c = setup()
    source["keys"][0]["key_b64"] = "AUDIT_SECRET_MARKER"
    with pytest.raises(PolicyNotConfiguredError) as error:
        c.issue(binding(), 0, NOW + timedelta(hours=1))
    assert "AUDIT_SECRET_MARKER" not in str(error.value)
    source["environment"] = "production"
    with pytest.raises(PolicyNotConfiguredError):
        c.issue(binding(), 0, NOW + timedelta(hours=1))


def test_file_manifest_rotation_and_workload_binding(tmp_path):
    from sparkrise.common.config.settings import Settings
    from sparkrise.common.secrets.file_ports import FileKeyPort, FileSecretPort, KeyPurpose

    settings = Settings(release_id="test", db_user="test", db_password="test", redis_cache_password="test",
                        redis_work_password="test", secret_root=str(tmp_path))
    root = tmp_path / "dev" / "web"
    (root / "private_events").mkdir(parents=True)
    manifest = {"environment": "dev", "workload": "web", "private_events_keyring_ref": {
        "alias": "private_events", "version": "v1",
    }, "entries": [{"alias": "private_events", "version": "v1", "purpose": "private-events.v1"}]}
    (root / "private_events" / "v1").write_text(json.dumps(ring()))
    (root / "manifest.json").write_text(json.dumps(manifest))
    port = FileKeyPort(FileSecretPort(settings))
    assert json.loads(port.load_key(KeyPurpose.PRIVATE_EVENTS))["active_kid"] == "a"
    changed = ring()
    changed["active_kid"] = changed["keys"][0]["kid"] = "b"
    (root / "private_events" / "v2").write_text(json.dumps(changed))
    manifest["entries"].append({"alias": "private_events", "version": "v2", "purpose": "private-events.v1"})
    manifest["private_events_keyring_ref"]["version"] = "v2"
    (root / "manifest.json").write_text(json.dumps(manifest))
    assert json.loads(port.load_key(KeyPurpose.PRIVATE_EVENTS))["active_kid"] == "b"
    with pytest.raises(ForbiddenError):
        port.public_key_pem(KeyPurpose.PRIVATE_EVENTS)
