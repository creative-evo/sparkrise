"""plan → asset 的 typed port：**导出记录**（`PL-08` / `PL-11`）。

## 这条 port 补的是哪一段

`03` §2 PL-08 原文「生成导出命令**交asset所有者**」——导出记录的权威行是
``asset_export_record`` / ``asset_export_file``，属 asset 域。plan 只能通过
本 Protocol 说话，**一行 ``asset_*`` 表的 SQL 都不许出现在 plan 模块里**
（`AGENTS.md` 硬边界 + ``tests/architecture/test_module_boundary.py``）。

```
plan 路由（PL-08）  --create_record-->  asset 适配器 → asset_export_record(pending)
plan run 执行器     --complete-->       asset 适配器 → asset_export_file + completed
plan 路由（PL-11）  --describe-->       asset 适配器 → 状态 + 现签下载 URL
```

## 为什么三个方法都在这里，而不是让 plan 自己拼

| 动作 | 为什么必须归 asset |
| --- | --- |
| ``create_record`` | ``command_id`` 唯一键、``library``/``business_node`` 外键、授权快照字段全在 asset 表上 |
| ``complete`` | 「登记文件 + CAS 推进到 completed」是一个原子的状态机动作（`UE-export-01`） |
| ``describe`` | 签名必须按 ``assert_owns_key`` 校验归属，且 URL 不许写业务表（`AS-27`） |

## 为什么端口方法收 ``tenant_id`` 而不是收 ``Session``

`AGENTS.md`：模块 Repository/Session/事务私有，**禁止共享 Session**。
所以适配器自己开 UoW（``engine`` 由装配层注入），plan 不把 worker/web 的
session 递过去。代价是「建记录」与「建 run」不在同一个事务里（见
``plans.request_plan_export`` 的说明），换来的是两个模块的事务边界不会互相污染。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class ExportRecordView:
    """导出记录的安全投影（`PL-11` 响应体的来源）。

    ``download_url`` **只在 ``status == "completed"`` 且确实挂着文件时**才有值：
    未完成时给一个 URL 等于承诺一个可能永远不存在的对象，前端会显示「可下载」
    而点开是 404。``download_url`` 带签名，**不可落日志**（`37` §13.1）。
    """

    record_id: str
    status: str
    formats: tuple[str, ...]
    export_file_id: str | None = None
    object_key: str | None = None
    size_bytes: int | None = None
    download_url: str | None = None
    download_expires_at: datetime | None = None
    revision: int = 1
    updated_at: datetime | None = None
    #: 申请时冻结的来源快照（PL-11 用它校验「这条记录属于这个 plan」）
    source_snapshot: dict | None = None


@runtime_checkable
class ExportRecordPort(Protocol):
    """asset 域发布的导出记录能力。"""

    async def create_record(
        self,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        command_id: str,
        operator: str,
        formats: list[str],
        source_snapshot: dict,
        authorization_snapshot: dict,
        business_node_id: str | None = None,
    ) -> str:
        """建（或按 ``command_id`` 复用）一条 ``pending`` 导出记录，返回 ``record_id``。

        ``business_node_id`` 允许为 ``None``：asset 表里的 ``business_node_id``
        有复合外键指向 ``asset_business_node(tenant, library, node_id)``，
        而 plan 的 ``business_node_id`` 是**库级逻辑引用**（不保证是真实节点）。
        节点解析属 asset 域知识（缺根节点是库开通问题，不该让 plan 猜），
        所以调用方留空、由适配器解析库根节点。
        """

    async def complete(
        self,
        *,
        tenant_id: str,
        record_id: str,
        file_key: str,
        size_bytes: int,
        mime: str | None = None,
    ) -> ExportRecordView:
        """把 ``pending`` 记录推进到 ``completed`` 并登记文件（幂等）。

        ``file_key`` 必须是**已经在对象存储里的键**；本方法不生成文件。
        ``completed`` 重复调用走幂等出口；``failed`` 不允许被自动「救活」。

        ``mime`` 只用于对象清单的可读元数据，不参与校验：内容类型由写入方
        （plan 的渲染器）决定，接收方**不重新猜**。
        """

    async def describe(self, *, tenant_id: str, record_id: str) -> ExportRecordView | None:
        """读一条记录（含 ``completed`` 时的现签下载 URL）；不存在/别租户返 ``None``。"""

    async def find_by_command_id(
        self, *, tenant_id: str, command_id: str
    ) -> ExportRecordView | None:
        """按幂等命令号找记录（`PL-08` 的 run 靠它回到自己的导出记录）。

        ## 为什么执行器需要这条

        ``{module}_workflow_run`` **没有业务载荷列**（只有 ``input_hash`` 与
        ``input_ref``，见 DB-03 的 ``plan_workflow_run`` 定义），所以 run 行本身
        拿不到 ``record_id``。而 ``command_id`` 在两边是**同一个幂等键**：
        路由用它建记录、也用它建 run，``asset_export_record`` 上有
        ``uk (tenant_id, command_id)``。用它反查是把两个聚合重新对上的
        最短路径，也不需要往共享表里塞一张「run→记录」对照表。
        """


__all__ = ["ExportRecordPort", "ExportRecordView"]
