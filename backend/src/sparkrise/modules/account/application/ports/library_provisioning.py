"""account → asset 的本地 typed port（开通 + 只读查询）。

依据 `AGENTS.md` 硬边界：「模块 Repository/ORM/Session/事务私有，
跨模块只本地 typed port/安全DTO/本地 Outbox-Inbox，禁止跨模块 SQL」。

## 本文件住着两个用途相反的 port

| port | 方向 | 调用方 |
| --- | --- | --- |
| ``LibraryProvisioningPort`` | **写**（建默认库 + 根） | 租户开通事务 |
| ``LibraryLookupPort`` | **读**（判某个库是否属于本租户） | `AC-05` 选库 |

它们**故意分开**：塞进同一个 Protocol 会让「只想读」的调用方被迫依赖
整条开通链路，测试替身也得同时实现读写，失败原因分不清。
一个 adapter 同时实现两者是正常的（adapter 按「外部系统」聚合，
port 按「用途」切分）。

## 为什么开通流程需要 ``LibraryProvisioningPort``

`asset_library` 是 asset 的表，`asset_*` 里的层级/根节点/闭包也要同事务成立
（`25` §20.2 I6「ready需同库根/closure/active schema同事务，
跨域不伪成account事务」）。account 的开通事务**不能**自己写这些表，
只能经 port 请求 asset 在自己 UoW 里建，拿到一个安全 DTO。

## 为什么 ``LibraryLookupPort`` 必须存在

`AC-05` 的选择会**写进会话**并影响之后所有请求。没有归属校验，
一个不存在/别家租户/已软删的 ``library_id`` 会被存下来并一路带着走。
判定必须由 asset 用它表里的 ``tenant_id`` 条件做，所以只能走 port。

## 为什么 DTO 只有这几个字段

它们要跨模块，且可能进 ``result_summary``（管理端可见）。
所以只带「库标识 + 状态 + 版本」这类枚举与 ID——
不带 description 原文（开通 DTO 例外，见 ``LibraryProvisioned``）、
不带 Session、不带 ORM 对象。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class LibraryProvisioned:
    """asset 侧建库结果（安全 DTO）。"""

    library_id: str
    library_name: str
    status: str
    revision: int
    created: bool
    root_node_id: str | None = None


@runtime_checkable
class LibraryProvisioningPort(Protocol):
    """建默认素材库的跨模块端口。"""

    async def create_default_library(
        self,
        *,
        tenant_id: str,
        workspace_id: str,
        library_name: str,
        description: str | None = None,
    ) -> LibraryProvisioned:
        ...


@dataclass(frozen=True)
class LibraryScopeView:
    """一个库的**归属**（跨模块安全 DTO）。

    只够回答「这个 library_id 在不在我的租户里、能不能选」：
    不带库名/描述/根节点/时间戳，也不带 Session 或 ORM 对象。

    ``status`` 是 ``asset_library.status`` 的原值（``enabled`` / ``disabled``）；
    account 侧不定义 asset 的状态枚举，避免把两个模块的领域词汇混在一起。
    """

    library_id: str
    workspace_id: str
    status: str
    revision: int


@runtime_checkable
class LibraryLookupPort(Protocol):
    """按租户读库归属的跨模块端口（`AC-05` 选库时用）。

    ## 为什么单独一个 Protocol，而不是加进 ``LibraryProvisioningPort``

    开通（**写**，租户开通事务里用）与选择（**读**，客户每次切范围用）
    是不同的用例。塞进同一个 Protocol 会让「只想读」的调用方被迫依赖
    整条开通链路（含 asset 的建库/建根/闭包），也让测试替身两种都要实现。
    实现类可以同时实现两者，但依赖声明分开。

    ## 为什么必须有这个校验

    `AC-05` 的选择会**写进会话**并影响后续所有请求。若把不存在/别家的
    ``library_id`` 存进去，错值会一直污染会话直到用户重新选。
    归属判定必须由 asset 用自己表里的 ``tenant_id`` 条件做（模块边界禁止
    account 写跨模块 SQL），所以只能走这个 port。
    """

    async def get_library_scope(
        self, *, tenant_id: str, library_id: str
    ) -> LibraryScopeView | None:
        """返回库归属；**跨租户/不存在/已删除一律 ``None``**（不区分原因）。"""
        ...

    async def list_tenant_libraries(
        self, *, tenant_id: str
    ) -> list[LibraryScopeView]:
        """列出租户内所有未软删的库（邀请领取补种库级授权用）。

        跨租户永远返回空；只回安全 DTO。
        """
        ...

