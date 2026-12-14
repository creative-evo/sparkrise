#!/usr/bin/env bash
# Alembic 便捷入口（避免每次敲 -c db/alembic.ini）
#
# 用法：
#   ./tools/schema/alembic.sh history
#   ./tools/schema/alembic.sh upgrade head
#   ./tools/schema/alembic.sh stamp 0001_baseline
#   ./tools/schema/alembic.sh revision --autogenerate -m "加字段xxx"
#
# 认证：从环境变量读 SPARKRISE_DB_*（不写进配置，部署 §12.3）
# 身份：生产必须是 sr_migrate（25 §6 唯一有 DDL 权限）

set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

VENV_PY="$ROOT/backend/.venv/Scripts/python.exe"
[ -x "$VENV_PY" ] || VENV_PY="$ROOT/backend/.venv/bin/python"
[ -x "$VENV_PY" ] || { echo "未找到 venv，先跑 tools/README-offline-install.md"; exit 1; }

exec "$VENV_PY" -m alembic -c "$ROOT/db/alembic.ini" "$@"
