#!/usr/bin/env bash
# 启动 E2E 后端：绑定独立库 sparkrise_e2e，端口 18000。
#
# 口令只从 backend/.env.e2e 读（该文件已在 .gitignore 排除），本脚本不含任何口令。
# 依赖：SSH 隧道已把远端 3306/6390/6391 映射到本地同号端口。
set -euo pipefail

cd "$(dirname "$0")/../../backend"

if [ ! -f ./.env.e2e ]; then
  echo "[e2e] 缺少 backend/.env.e2e，先按 docs 说明创建（参考 .env.example）" >&2
  exit 1
fi

set -a
# shellcheck disable=SC1091
. ./.env.e2e
set +a

export PYTHONPATH=src

exec ./.venv/Scripts/python.exe -m uvicorn sparkrise.app.main:app \
  --host "${SPARKRISE_HTTP_HOST:-127.0.0.1}" \
  --port "${SPARKRISE_HTTP_PORT:-18000}"
