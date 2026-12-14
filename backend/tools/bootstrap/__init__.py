"""受审离线 bootstrap（`25` §20.3）。

只有两件事属于这里：

1. ``manifest.py`` —— ``BootstrapManifestV1`` 的结构校验与规范化 hash；
2. ``cli.py`` —— ``validate → plan → apply → verify`` 的**本地**入口。

SQL 与事务不在这里：``account_platform_operator`` 的读写归
``sparkrise.modules.account``（契约「不能放跨域 ORM」）。
**没有任何 HTTP 入口**——`25` §24「不提供公网 bootstrap」。
"""

from __future__ import annotations

__all__ = ["cli", "manifest", "seed_model_catalog", "seed_points_policy"]
