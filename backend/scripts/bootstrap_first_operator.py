#!/usr/bin/env python
"""首个平台操作员的离线 bootstrap 入口（`25` §20.2 I2 / §20.3）。

## 为什么需要它

**全新部署**的库里 ``account_platform_operator`` 是空的，而
``scripts/provision_tenant.py`` 的首管理员邀请要写
``account_customer_invitation.created_by_operator_id``（外键指向该表）——
没有操作员就只能拿到一个 ``IntegrityError (1452)``。生产库因为是历史手工
建的 3 个操作员，掩盖了这个洞。

管理端 ``operator.bind`` 是**双人审批**动作，前提是已经有人能登录管理端；
鸡生蛋的问题必须用「仅部署身份开放的本地 CLI」破（`25` §20.3「不暴露网络」）。

## 用法

```bash
cd backend
set -a; . ./.env; set +a
PYTHONPATH=src ./.venv/Scripts/python.exe scripts/bootstrap_first_operator.py \
    validate --manifest /secure/bootstrap.json
# 之后依次 plan → apply --expect-hash <hash> → verify
```

四个子命令、退出码、manifest 字段与「不能伪造 IdP/MFA」的边界，
见 ``tools/bootstrap/cli.py`` 与 ``tools/bootstrap/manifest.py`` 的模块文档。

本文件只是启动器：实现全在 ``tools/bootstrap/``（契约指定的交付位置），
这里只补 ``sys.path`` 以便直接 ``python scripts/...`` 运行。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
for _path in (str(BACKEND), str(BACKEND / "src")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from tools.bootstrap.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
