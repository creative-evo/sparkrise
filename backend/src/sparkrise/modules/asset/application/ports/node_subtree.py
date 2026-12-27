"""NodeSubtreePort：节点子树判断的跨模块端口（只读，用 asset 闭包表）。

account 的 ``AuthorizationPort`` 逐节点校验时，对 ``include_descendants`` 的
节点授权需要判断「目标节点是否在授权节点的子树里」——本端口提供这个判断，
避免 account 直接查 ``asset_business_node_closure``。
"""

from __future__ import annotations

from typing import Protocol


class NodeSubtreePort(Protocol):
    """判断节点是否在某个祖先节点的子树里（含自身）。"""

    async def is_in_subtree(
        self,
        *,
        tenant_id: str,
        library_id: str,
        node_id: str,
        ancestor_node_id: str,
    ) -> bool:
        """``node_id`` 是否为 ``ancestor_node_id`` 自身或其后代。"""
        ...


__all__ = ["NodeSubtreePort"]
