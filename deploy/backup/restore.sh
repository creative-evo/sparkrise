#!/usr/bin/env bash
# Safety containment: never stops a container, executes in stopped Redis, or imports SQL.
set -euo pipefail
if [[ $# -eq 0 || "${1:-}" == --plan ]]; then
    [[ $# -le 1 ]] || { echo "Unexpected arguments" >&2; exit 2; }
    printf '%s\n' 'PLAN ONLY: no data changed.' 'Validate exact backup_id/hash and explicit isolated target allowlist before D2 restoration. No production or latest-package fallback.'
    exit 0
fi
[[ "${1:-}" == --validate && $# -eq 6 ]] || { echo "Usage: restore.sh --validate <package-dir> <backup-id> <trusted-manifest-sha256> <target-id> <target-allowlist-file>" >&2; exit 2; }
target="$5"
allowlist="$6"
[[ "$target" =~ ^isolated-[a-zA-Z0-9_-]+$ ]] || { echo "Isolated target ID required" >&2; exit 2; }
[[ -f "$allowlist" && ! -L "$allowlist" ]] || { echo "Regular approved target allowlist required" >&2; exit 2; }
grep -Fxq -- "$target" "$allowlist" || { echo "Target not explicitly allowed" >&2; exit 2; }
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
bash "$script_dir/backup.sh" --validate "$2" "$3" "$4"
printf '%s\n' 'Validation only. Live restoration/PITR disabled pending D2; restore_verified=false.'
