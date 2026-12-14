#!/usr/bin/env python
"""模型目录示例种子的本地入口。

实现全在 ``tools/bootstrap/seed_model_catalog.py``（与 ``seed_points_policy.py``
同一交付位置），本文件只补 ``sys.path`` 以便直接
``python scripts/seed_model_catalog.py`` 运行。

用法::

    cd backend
    set -a; . ./.env.e2e; set +a
    PYTHONPATH=src ./.venv/Scripts/python.exe scripts/seed_model_catalog.py \
        validate --tenant e2e-tenant-0001 --stage production
    PYTHONPATH=src ./.venv/Scripts/python.exe scripts/seed_model_catalog.py \
        plan    --tenant e2e-tenant-0001 --stage production
    PYTHONPATH=src ./.venv/Scripts/python.exe scripts/seed_model_catalog.py \
        apply   --tenant e2e-tenant-0001 --stage production --dry-run
    PYTHONPATH=src ./.venv/Scripts/python.exe scripts/seed_model_catalog.py \
        apply   --tenant e2e-tenant-0001 --stage production
    PYTHONPATH=src ./.venv/Scripts/python.exe scripts/seed_model_catalog.py \
        verify  --tenant e2e-tenant-0001 --stage production
    PYTHONPATH=src ./.venv/Scripts/python.exe scripts/seed_model_catalog.py \
        purge   --tenant e2e-tenant-0001 --stage production

退出码：0=成功 / 2=错误或冲突 / 3=核对不通过。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
for _path in (str(BACKEND), str(BACKEND / "src")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from tools.bootstrap.seed_model_catalog import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
