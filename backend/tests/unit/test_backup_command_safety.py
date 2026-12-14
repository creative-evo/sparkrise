"""Execute only plan/validation against synthetic files, never Docker or a DB."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
BASH = "D:/Program Files/Git/bin/bash.exe" if os.name == "nt" else shutil.which("bash")


def run(script, *args):
    env = dict(os.environ, SR_PYTHON=sys.executable)
    return subprocess.run(
        [BASH, f"deploy/backup/{script}.sh", *map(str, args)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )


def package(tmp_path):
    root = tmp_path / "package"
    root.mkdir()
    data = b"synthetic-only"
    (root / "data.bin").write_bytes(data)
    manifest = dict(
        backup_id="test-001",
        artifacts=[dict(alias="data.bin", bytes=len(data), sha256=hashlib.sha256(data).hexdigest())],
    )
    raw = json.dumps(manifest).encode()
    (root / "manifest.json").write_bytes(raw)
    return root, hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize("script", ["backup", "restore"])
def test_default_plan_and_refuses_execute(script):
    result = run(script)
    assert result.returncode == 0, result.stderr
    assert "PLAN ONLY" in result.stdout
    assert run(script, "--execute").returncode != 0


def test_integrity_is_not_restore_success(tmp_path):
    root, digest = package(tmp_path)
    result = run("backup", "--validate", root, "test-001", digest)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["restore_verified"] is False
    (root / "data.bin").write_bytes(b"corrupt")
    assert run("backup", "--validate", root, "test-001", digest).returncode != 0


@pytest.mark.parametrize("defect", ["hash", "id", "extra", "missing", "escape"])
def test_invalid_package_rejected(tmp_path, defect):
    root, digest = package(tmp_path)
    bid = "test-001"
    if defect == "hash":
        digest = "0" * 64
    if defect == "id":
        bid = "different"
    if defect == "extra":
        (root / "extra.bin").write_bytes(b"extra")
    if defect == "missing":
        (root / "data.bin").unlink()
    if defect == "escape":
        m = json.loads((root / "manifest.json").read_text())
        m["artifacts"][0]["alias"] = "../escape"
        raw = json.dumps(m).encode()
        (root / "manifest.json").write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
    assert run("backup", "--validate", root, bid, digest).returncode != 0


def test_restore_target_must_be_explicit_and_isolated(tmp_path):
    root, digest = package(tmp_path)
    allow = tmp_path / "targets.txt"
    allow.write_text("isolated-test\n", encoding="utf-8")
    assert run("restore", "--validate", root, "test-001", digest, "production", allow).returncode != 0
    assert run("restore", "--validate", root, "test-001", digest, "isolated-other", allow).returncode != 0
    result = run("restore", "--validate", root, "test-001", digest, "isolated-test", allow)
    assert result.returncode == 0, result.stderr
    assert "restore_verified=false" in result.stdout
