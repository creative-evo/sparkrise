#!/usr/bin/env python
"""积分定价策略受控种子的本地入口。

实现全在 ``tools/bootstrap/seed_points_policy.py``（契约指定的交付位置），
本文件只补 ``sys.path`` 以便直接 ``python scripts/seed_points_policy.py`` 运行。

用法::

    cd backend
    set -a; . ./.env.e2e; set +a
    PYTHONPATH=src ./.venv/Scripts/python.exe scripts/seed_points_policy.py validate
    PYTHONPATH=src ./.venv/Scripts/python.exe scripts/seed_points_policy.py plan
    PYTHONPATH=src ./.venv/Scripts/python.exe scripts/seed_points_policy.py apply --dry-run
    PYTHONPATH=src ./.venv/Scripts/python.exe scripts/seed_points_policy.py apply
    PYTHONPATH=src ./.venv/Scripts/python.exe scripts/seed_points_policy.py verify
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
for _path in (str(BACKEND), str(BACKEND / "src")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from tools.bootstrap.seed_points_policy import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
