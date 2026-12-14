#!/usr/bin/env bash
# 58-A safety gate. Local plan/artifact validation only; not a PITR producer.
# Requires bash + python3. Never sources .env, reads credential values or runs Docker.
set -euo pipefail
mode="${1:---plan}"
case "$mode" in
  --plan)
    [[ $# -le 1 ]] || { echo "Unexpected arguments" >&2; exit 2; }
    printf '%s\n' 'PLAN ONLY: no backup created.' 'D2 execution requires approved source UUID/scope, read-only MySQL option file (never -p/ENV), authenticated Redis checkpoint, stopped-volume helper, consistent Nacos export, object/key/tombstone watermarks, encrypted offsite sealing and isolated recovery evidence.'
    ;;
  --validate)
    [[ $# -eq 4 ]] || { echo "Usage: backup.sh --validate <package-dir> <backup-id> <trusted-manifest-sha256>" >&2; exit 2; }
    "${SR_PYTHON:-python3}" - "$2" "$3" "$4" <<'PY'
import hashlib, json, re, sys
from pathlib import Path

def verify():
    source, backup_id, trusted_hash = sys.argv[1:]
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", backup_id) or not re.fullmatch(r"[a-f0-9]{64}", trusted_hash):
        raise ValueError("Exact backup ID and independently approved SHA256 required")
    root = Path(source)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Real package directory required")
    root = root.resolve()
    path = root / "manifest.json"
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1048576:
        raise ValueError("Bounded regular manifest required")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != trusted_hash:
        raise ValueError("Manifest hash mismatch")
    def unique(pairs):
        result = {}
        for k,v in pairs:
            if k in result:
                raise ValueError("Duplicate manifest keys")
            result[k] = v
        return result
    manifest = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    if manifest.get("backup_id") != backup_id:
        raise ValueError("Backup ID mismatch")
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, list) or not 1 <= len(artifacts) <= 10000:
        raise ValueError("Explicit artifact list required")
    expected = {"manifest.json"}
    for item in artifacts:
        alias, size, digest = item["alias"], item["bytes"], item["sha256"]
        if not isinstance(alias,str) or not re.fullmatch(r"[A-Za-z0-9_-]+(?:[./-][A-Za-z0-9_-]+)*",alias):
            raise ValueError("Unsafe artifact alias")
        if alias in expected or type(size) is not int or size < 1 or not re.fullmatch(r"[a-f0-9]{64}",digest):
            raise ValueError("Duplicate/invalid artifact")
        expected.add(alias)
        file = root / alias
        if any(p.is_symlink() for p in [file,*file.parents] if p != root.parent) or not file.is_file() or not file.resolve().is_relative_to(root):
            raise ValueError("Artifact path escapes package or is not regular")
        if file.stat().st_size != size:
            raise ValueError("Artifact size mismatch")
        h = hashlib.sha256()
        with file.open("rb") as stream:
            for block in iter(lambda:stream.read(1048576), b""):
                h.update(block)
        if h.hexdigest() != digest:
            raise ValueError("Artifact hash mismatch")
    actual = set()
    for file in root.rglob("*"):
        if file.is_symlink():
            raise ValueError("Symlink in package")
        if not file.is_dir():
            if not file.is_file():
                raise ValueError("Nonregular package entry")
            actual.add(file.relative_to(root).as_posix())
    if actual != expected:
        raise ValueError("Unlisted or missing package files")
    print(json.dumps({"backup_id":backup_id, "artifact_integrity":"verified", "restore_verified":False, "production_ready":False}))
try:
    verify()
except (ValueError, TypeError, KeyError, OSError):
    sys.exit("Package validation rejected; no restore attempted")
PY
    ;;
  *) echo "Execution disabled until approved D2 implementation; only --plan/--validate supported" >&2; exit 2 ;;
esac
