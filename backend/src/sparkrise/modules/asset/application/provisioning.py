"""asset 侧的开通用例：为一个新租户建**默认素材库**（含唯一根节点）。

依据：

- `03` §2 `AS-04`：「原子建立库/默认schema/状态/唯一root」
- `25` §20.2 I6：「asset库（客户开通显式需要时）」
- `AGENTS.md` 硬边界：「模块 Repository/ORM/Session/事务私有，
  跨模块只本地 typed port/安全DTO/本地 Outbox-Inbox，禁止跨模块 SQL」

## 为什么这段代码在 asset 模块，而不是 account 的开通事务里

`25` §20.2「I6 …**跨域不伪成account事务**」。素材库连带层级容器、
根节点、闭包行都属于 asset 的账（`asset_library` /
`asset_business_hierarchy` / `asset_business_node` /
`asset_business_node_closure`）。把它们塞进 account 的事务里写，
既是跨模块 SQL，也破坏了「一库一树必须同事务成立」的完整性。

所以 account 的开通流程通过一个**本地 typed port** 调到这里，
在 asset 自己的 UoW 里完成——两个模块各自提交，各自可重试。

## 幂等

重复执行不该再建一个同名库（那会让「默认库」变成两个）。
先按归一名称查（``uk (tenant, workspace, active_name)``），
查到就原样返回，不动任何行。

## 没有根节点的库是不可用的

``asset_business_node`` 有唯一键 ``uk (tenant, library, root_slot)``，
``root_slot`` 是「父为空则 1」的生成列——一个库永远只能有一个根。
若允许「先建库、稍后建根」，中间态下任何树操作都无根可挂。
所以建库与建根必须**同一个事务**（与 `AS-04` POST 完全一致）。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from sparkrise.common.db import session_scope
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.asset.infrastructure.persistence.hierarchy_repository import (
    ClosureRepository,
    HierarchyRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    BusinessNodeRepository,
    LibraryRepository,
)

log = get_logger("asset.provisioning")

#: 库根节点的类型编码（与 ``api/routes/libraries.py`` 的 ``ROOT_NODE_TYPE`` 同值）
ROOT_NODE_TYPE = "library_root"


@dataclass(frozen=True)
class ProvisionedLibrary:
    """开通结果（**安全 DTO**：不含 Session/ORM，可跨模块传递）。"""

    library_id: str
    library_name: str
    workspace_id: str
    status: str
    revision: int
    created: bool
    root_node_id: str | None = None
    tree_revision: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


async def create_library_with_root(
    engine: AsyncEngine,
    *,
    tenant_id: str,
    workspace_id: str,
    library_name: str,
    description: str | None = None,
) -> ProvisionedLibrary:
    """建库 + 层级容器 + 唯一根节点 + 根自引用闭包（**同事务**）。

    已存在同名库时原样返回（``created=False``），不再写任何行。
    """
    libraries = LibraryRepository()
    nodes = BusinessNodeRepository()
    hierarchy = HierarchyRepository()
    closure = ClosureRepository()

    async with session_scope(engine) as db:
        existing = await libraries.find_by_name(
            db,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            library_name=library_name,
        )
        if existing is not None:
            await db.commit()
            return ProvisionedLibrary(
                library_id=existing.library_id,
                library_name=existing.library_name,
                workspace_id=existing.workspace_id,
                status=existing.status.value,
                revision=existing.revision,
                created=False,
            )

        lib = await libraries.create(
            db,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            library_name=library_name,
            description=description,
        )
        container = await hierarchy.get_or_create(
            db,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            library_id=lib.library_id,
        )
        root_id = await nodes.create(
            db,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            library_id=lib.library_id,
            node_type_code=ROOT_NODE_TYPE,
            display_name=None,  # 根显示库名，此列为 NULL（DDL 原文）
        )
        await closure.add_node(
            db,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            library_id=lib.library_id,
            node_id=root_id,
            parent_node_id=None,
        )
        await db.commit()

    log.info(
        "开通默认素材库完成",
        extra=log_extra(event_name="asset.library.provisioned"),
    )
    return ProvisionedLibrary(
        library_id=lib.library_id,
        library_name=lib.library_name,
        workspace_id=lib.workspace_id,
        status=lib.status.value,
        revision=lib.revision,
        created=True,
        root_node_id=root_id,
        tree_revision=int(container["tree_revision"]),
    )


@dataclass(frozen=True)
class LibraryOwnership:
    """库归属（**安全 DTO**：无库名/描述/ORM/Session）。

    只够回答「这个 library_id 是否属于该租户、是否还能用」。
    """

    library_id: str
    workspace_id: str
    status: str
    revision: int


async def get_library_ownership(
    engine: AsyncEngine,
    *,
    tenant_id: str,
    library_id: str,
) -> LibraryOwnership | None:
    """按租户读一个库的归属（供跨模块校验「这个库是不是我的」）。

    ## 为什么这个函数必须存在

    `AC-05` 选库会把 ``library_id`` **写进会话**，影响之后所有请求。
    若允许写入「不存在 / 别家租户 / 已软删」的 ID，错值会一路带着走，
    直到用户重新选一次。account 模块不能自己查 ``asset_library``
    （`25` §2 / ``test_module_boundary`` 禁止跨模块 SQL），
    所以由 asset 在自己的 UoW 里做这次判定，只回一个安全 DTO。

    ``tenant_id`` 条件写在 SQL 里（``LibraryRepository.get``），
    所以**跨租户永远查不到行**，调用方无法用它探测他人库是否存在。
    软删（``deleted_at`` 非空）同样返回 ``None``——已删的库不可再选。
    """
    async with session_scope(engine) as db:
        row = await LibraryRepository().get(
            db, tenant_id=tenant_id, library_id=library_id
        )
        await db.commit()
        if row is None or row.deleted_at is not None:
            return None
        return LibraryOwnership(
            library_id=row.library_id,
            workspace_id=row.workspace_id,
            status=row.status.value,
            revision=int(row.revision),
        )


async def list_tenant_libraries(
    engine: AsyncEngine,
    *,
    tenant_id: str,
) -> list[LibraryOwnership]:
    """列出租户内所有未软删的库归属（供跨模块补种库级授权用）。

    只回安全 DTO（无库名/描述/ORM）；跨租户永远查不到行。
    """
    async with session_scope(engine) as db:
        rows = await LibraryRepository().list_by_tenant(db, tenant_id=tenant_id)
        await db.commit()
    return [
        LibraryOwnership(
            library_id=row.library_id,
            workspace_id=row.workspace_id,
            status=row.status.value,
            revision=int(row.revision),
        )
        for row in rows
        if row.deleted_at is None
    ]
