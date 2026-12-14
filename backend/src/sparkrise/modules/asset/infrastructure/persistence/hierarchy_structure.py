"""`AS-34`/`AS-35` 影响集所需的查询与结构写操作（**只这里碰 SQL**）。

路由层一行 SQL 都没有（`AGENTS.md` 硬边界），影响集的「算」在
``application/hierarchy_impact.py``，「查」和「写」在这里。

## 为什么活跃引用只看三张表

``asset_asset`` / ``asset_knowledge`` / ``asset_avatar`` 的 ``business_node_id``
是**外键挂到节点**的：节点退役后它们失去归属，必须人工迁走，所以是阻断项。

``asset_product_profile`` 不在此列：它与节点一对一，是节点自己的资料而不是
外部引用——把它算成引用会让**每个产品节点永远无法退役**。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Sequence

from sqlalchemy import text

from sparkrise.common.contracts.errors import ConflictError
from sparkrise.common.db import to_db_naive

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


class HierarchyStructureRepository:
    """节点结构查询 + 退役/恢复/版本递增（`AS-34`/`AS-35` 专用）。"""

    async def node_row(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        node_id: str,
    ) -> dict[str, Any] | None:
        """读节点的结构字段（类型/状态/父/软删）。

        不带 ``profile_kind`` 那三个 EXISTS：预览只需要结构事实，多查三张档案表
        等于给 dry-run 加上没必要的成本。
        """
        row = (
            await session.execute(
                text(
                    """
                    SELECT node_id, parent_node_id, node_type_code, status,
                           display_name, deleted_at
                      FROM asset_business_node
                     WHERE tenant_id = :t AND library_id = :lib AND node_id = :nid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "lib": library_id, "nid": node_id},
            )
        ).mappings().first()
        return dict(row) if row else None

    async def subtree_ids(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        node_id: str,
    ) -> list[str]:
        """目标 + 全部后代（闭包表一次查完，**按深度升序**，目标在首位）。

        闭包表就是为这种「一次拿整棵子树」存在的；逐层递归会变成 N 次往返。
        """
        rows = (
            await session.execute(
                text(
                    """
                    SELECT descendant_node_id AS nid
                      FROM asset_business_node_closure
                     WHERE tenant_id = :t AND library_id = :lib
                       AND ancestor_node_id = :nid
                     ORDER BY depth
                    """
                ),
                {"t": tenant_id, "lib": library_id, "nid": node_id},
            )
        ).scalars().all()
        return [str(r) for r in rows]

    async def ancestor_types(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        node_id: str,
    ) -> list[str]:
        """祖先链的类型编码（含自身，按距离升序）。给 ``required_ancestor_roles`` 用。"""
        rows = (
            await session.execute(
                text(
                    """
                    SELECT n.node_type_code AS type_code
                      FROM asset_business_node_closure c
                      JOIN asset_business_node n
                        ON n.tenant_id = c.tenant_id
                       AND n.library_id = c.library_id
                       AND n.node_id = c.ancestor_node_id
                     WHERE c.tenant_id = :t AND c.library_id = :lib
                       AND c.descendant_node_id = :nid
                     ORDER BY c.depth
                    """
                ),
                {"t": tenant_id, "lib": library_id, "nid": node_id},
            )
        ).scalars().all()
        return [str(r) for r in rows]

    async def active_references(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        node_ids: Sequence[str],
    ) -> list[dict[str, Any]]:
        """这些节点上还挂着哪些素材/知识/数字人（**未软删**的才算）。"""
        ids = [str(n) for n in node_ids]
        if not ids:
            return []
        placeholders = ", ".join(f":n{i}" for i in range(len(ids)))
        params: dict[str, Any] = {"t": tenant_id, "lib": library_id}
        params.update({f"n{i}": v for i, v in enumerate(ids)})
        sql = f"""
            SELECT 'asset' AS ref_kind, asset_id AS ref_id,
                   business_node_id AS node_id, status AS ref_status
              FROM asset_asset
             WHERE tenant_id = :t AND library_id = :lib AND deleted_at IS NULL
               AND business_node_id IN ({placeholders})
            UNION ALL
            SELECT 'knowledge', knowledge_id, business_node_id, index_status
              FROM asset_knowledge
             WHERE tenant_id = :t AND library_id = :lib AND deleted_at IS NULL
               AND business_node_id IN ({placeholders})
            UNION ALL
            SELECT 'avatar', avatar_id, business_node_id, status
              FROM asset_avatar
             WHERE tenant_id = :t AND library_id = :lib AND deleted_at IS NULL
               AND business_node_id IN ({placeholders})
        """
        rows = (await session.execute(text(sql), params)).mappings().all()
        return [dict(r) for r in rows]

    async def root_node_id(
        self, session: AsyncSession, *, tenant_id: str, library_id: str
    ) -> str | None:
        """本库的根节点（``parent_node_id IS NULL``）。

        一库一树只有一根（``uk (tenant, library, root_slot)``）。「移到根」如果
        已经有别的根，闭包能算通但唯一键会炸——预览阶段就该拦住。
        """
        row = (
            await session.execute(
                text(
                    """
                    SELECT node_id FROM asset_business_node
                     WHERE tenant_id = :t AND library_id = :lib
                       AND parent_node_id IS NULL
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "lib": library_id},
            )
        ).scalar_one_or_none()
        return None if row is None else str(row)

    async def library_types(

        self, session: AsyncSession, *, tenant_id: str, library_id: str
    ) -> list[str]:
        """本库现存节点的类型编码（激活 schema 时要逐个核对）。"""
        rows = (
            await session.execute(
                text(
                    """
                    SELECT DISTINCT node_type_code
                      FROM asset_business_node
                     WHERE tenant_id = :t AND library_id = :lib
                       AND deleted_at IS NULL
                    """
                ),
                {"t": tenant_id, "lib": library_id},
            )
        ).scalars().all()
        return [str(r) for r in rows]

    async def library_edges(
        self, session: AsyncSession, *, tenant_id: str, library_id: str
    ) -> list[tuple[str, str]]:
        """本库现存父子边的类型对 ``(父类型, 子类型)``。"""
        rows = (
            await session.execute(
                text(
                    """
                    SELECT DISTINCT p.node_type_code AS parent_type,
                                    c.node_type_code AS child_type
                      FROM asset_business_node c
                      JOIN asset_business_node p
                        ON p.tenant_id = c.tenant_id
                       AND p.library_id = c.library_id
                       AND p.node_id = c.parent_node_id
                     WHERE c.tenant_id = :t AND c.library_id = :lib
                       AND c.deleted_at IS NULL
                    """
                ),
                {"t": tenant_id, "lib": library_id},
            )
        ).mappings().all()
        return [(str(r["parent_type"]), str(r["child_type"])) for r in rows]

    async def set_subtree_status(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        node_ids: Sequence[str],
        status: str,
    ) -> int:
        """批量改状态（退役/恢复），返回实际改变的行数。

        **只改状态不写 ``deleted_at``**：DDL 原文「停用阻断新使用，历史不删除」。
        历史一旦软删，恢复就变成「重建」，与契约里的 restore 不是一件事。
        """
        ids = [str(n) for n in node_ids]
        if not ids:
            return 0
        placeholders = ", ".join(f":n{i}" for i in range(len(ids)))
        params: dict[str, Any] = {
            "t": tenant_id,
            "lib": library_id,
            "status": status,
            "now": to_db_naive(datetime.now(UTC)),
        }
        params.update({f"n{i}": v for i, v in enumerate(ids)})
        result = await session.execute(
            text(
                f"""
                UPDATE asset_business_node
                   SET status = :status,
                       updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND library_id = :lib
                   AND node_id IN ({placeholders})
                   AND status <> :status
                """
            ),
            params,
        )
        return int(result.rowcount or 0)

    async def bump_revisions(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        expected_revision: int,
        bump_tree: bool = True,
    ) -> tuple[int, int]:
        """递增 ``tree_revision`` / ``authz_revision``（CAS on ``revision``）。

        `03` §244：「结构/上下文变更增加 tree/authz 版本」。移动与退役/恢复
        两者都改，所以两个版本一起走；激活 schema 只改配置解释，``bump_tree=False``
        只推 ``authz_revision``（授权投影要重算，树形没变）。

        返回 ``(tree_revision, authz_revision)``。
        """
        tree_expr = "tree_revision + 1" if bump_tree else "tree_revision"
        result = await session.execute(
            text(
                f"""
                UPDATE asset_business_hierarchy
                   SET tree_revision = {tree_expr},
                       authz_revision = authz_revision + 1,
                       updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND library_id = :lib AND revision = :rev
                """
            ),
            {
                "t": tenant_id,
                "lib": library_id,
                "rev": expected_revision,
                "now": to_db_naive(datetime.now(UTC)),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="层级已被修改，请刷新后重试")
        row = (
            await session.execute(
                text(
                    """
                    SELECT tree_revision, authz_revision
                      FROM asset_business_hierarchy
                     WHERE tenant_id = :t AND library_id = :lib
                    """
                ),
                {"t": tenant_id, "lib": library_id},
            )
        ).one()
        return int(row[0]), int(row[1])
