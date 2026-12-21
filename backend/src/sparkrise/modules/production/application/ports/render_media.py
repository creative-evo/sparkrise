"""production → asset 的出片素材 typed port（brandvault 出片专用）。

出片要知道「用哪个品牌、哪些素材」，而这两样**不能信客户端快照**：PR-01 的
``source_snapshot`` / ``asset_refs`` 是客户端原文，填别家品牌 ID 或任意 sha256 就能让
brandvault 在别人的素材库里挑镜头。所以由 asset 模块按**本租户**解析：

- ``resolve``：任务所选素材 → 当前版本 sha256 派生的 brandvault UID + 所属品牌（必须同一品牌）；
  没选素材时取任务业务节点最近的品牌祖先；
- ``unusable``：成片实际用到的素材，在本系统里是否仍存在且许可可用（结算前复核；
  brandvault 只知道同步那一刻的许可）。

`AGENTS.md`：跨模块不共享 Session —— 实现方自带 engine、自开 UoW。
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class RenderMediaPort(Protocol):
    async def resolve(
        self,
        *,
        tenant_id: str,
        library_id: str | None,
        business_node_id: str | None,
        asset_ids: list[str],
    ) -> dict[str, Any]:
        """返回 ``{"brand_id": str, "asset_uids": [str]}``；不合格抛 ``ValidationError``（422）。"""
        ...

    async def unusable(self, *, tenant_id: str, asset_uids: list[str]) -> list[str]:
        """返回在本系统已删除或许可不可用的 uid（空列表 = 全部可用）。"""
        ...


__all__ = ["RenderMediaPort"]
