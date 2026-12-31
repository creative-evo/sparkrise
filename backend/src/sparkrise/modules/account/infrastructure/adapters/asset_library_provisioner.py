"""``LibraryProvisioningPort`` / ``LibraryLookupPort`` 的本地适配器。

账号模块只依赖 ``application/ports/library_provisioning.py`` 的 Protocol；
真实实现放在本文件，**只 import asset 的 application 层**（不碰它的
infrastructure / 不共享它的 Session），所以架构边界测试
（``tests/architecture/test_module_boundary.py``）依然成立。

每个调用在 asset 自己的 UoW 里提交——account 的事务已经结束，
两边各自可重试（`25` §20.1「多个owner不是一个事务」）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import IntegrityError

from sparkrise.common.contracts.errors import ConflictError
from sparkrise.modules.account.application.ports.library_provisioning import (
    LibraryProvisioned,
    LibraryScopeView,
)
from sparkrise.modules.asset.application.provisioning import (
    create_library_with_root,
    get_library_ownership,
    list_tenant_libraries,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine


class AssetLibraryProvisioner:
    """经 asset application 层建默认素材库 / 读库归属。

    同时实现 ``LibraryProvisioningPort``（写）与 ``LibraryLookupPort``（读）：
    两个 Protocol 的依赖声明是分开的（见端口文件注释），实现放一起是因为
    它们都只是「转调 asset application 层」，没有自己的逻辑。
    """

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def get_library_scope(
        self,
        *,
        tenant_id: str,
        library_id: str,
    ) -> LibraryScopeView | None:
        """`AC-05` 选库前校验归属：跨租户/不存在/已删 → ``None``。

        归属判定在 asset 的表里做（``tenant_id`` 条件在 SQL 里），
        account 侧不写跨模块 SQL。
        """
        ownership: Any = await get_library_ownership(
            self._engine, tenant_id=tenant_id, library_id=library_id
        )
        if ownership is None:
            return None
        return LibraryScopeView(
            library_id=ownership.library_id,
            workspace_id=ownership.workspace_id,
            status=ownership.status,
            revision=int(ownership.revision),
        )

    async def list_tenant_libraries(
        self, *, tenant_id: str
    ) -> list[LibraryScopeView]:
        """列出租户内所有未软删的库归属（跨模块只读）。"""
        rows: Any = await list_tenant_libraries(self._engine, tenant_id=tenant_id)
        return [
            LibraryScopeView(
                library_id=r.library_id,
                workspace_id=r.workspace_id,
                status=r.status,
                revision=int(r.revision),
            )
            for r in rows
        ]

    async def create_default_library(
        self,
        *,
        tenant_id: str,
        workspace_id: str,
        library_name: str,
        description: str | None = None,
    ) -> LibraryProvisioned:
        # 幂等键 = (tenant, workspace, 归一库名)：asset 侧先按名查，命中就返回原库。
        # 并发重试时两个请求可能同时查不到，后到的会被唯一键/预检拒绝——
        # 此时重查一次即可复用先提交的那一个，**不会建出第二个默认库**。
        try:
            result: Any = await create_library_with_root(
                self._engine,
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                library_name=library_name,
                description=description,
            )
        except (ConflictError, IntegrityError):
            result = await create_library_with_root(
                self._engine,
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                library_name=library_name,
                description=description,
            )
        return LibraryProvisioned(
            library_id=result.library_id,
            library_name=result.library_name,
            status=result.status,
            revision=int(result.revision),
            created=bool(result.created),
            root_node_id=result.root_node_id,
        )
