"""Workbench 聚合用到的跨模块计数端口。

首页任务工作台四卡（53 §3.2 区块 2）：待确认规划 / 生成中任务 / 待发布内容 /
数据报告。account 聚合口只认这个只读计数协议，不跨模块查表。
"""

from __future__ import annotations

from typing import Protocol


class Counter(Protocol):
    """单模块的待办计数（只读）。"""

    async def count(self, *, tenant_id: str, library_id: str) -> int:
        """按租户/库数出待办数量。"""
        ...


__all__ = ["Counter"]
