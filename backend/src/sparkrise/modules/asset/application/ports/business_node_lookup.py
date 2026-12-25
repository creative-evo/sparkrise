"""asset → 其它模块的 typed port：**业务节点存在性复核**（`D-2` CH-01 建会话）。

## 为什么需要这条 port

`CH-01` 新建会话要校验 `business_node_id` 属于当前库且未删除。
但 `tests/architecture/test_module_boundary.py` 禁止 conversation 模块
直接出现 `asset_business_node` 表的 SQL（模块表隔离 + 不共享 Session）。

所以由 asset 域发布这条只读查询端口：调用方只认 Protocol，不认表。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class BusinessNodeLookupPort(Protocol):
    """asset 域发布的业务节点只读查询能力。"""

    async def node_exists(
        self,
        *,
        tenant_id: str,
        library_id: str,
        node_id: str,
        workspace_id: str | None = None,
    ) -> bool:
        """节点是否存在（属于该租户/库/工作区，且未删除）。"""
