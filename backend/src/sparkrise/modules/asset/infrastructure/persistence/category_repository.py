"""asset 分类树仓储（``asset_category``）。

依据：
- `26` DBT-022：素材分类与标签树，17 字段
- 真实 DDL 约束（实测确认）：
  - 唯一键 ``uk_category_f4d7ef6 (tenant_id, library_id, parent_scope_key, name)``
  - 自引用外键 ``fk_asset_category_rel187 (tenant, library, parent_id) -> (tenant, library, category_id)``
  - 外键指向 ``asset_business_node (tenant, library, business_node_id)``

## 物化路径（materialized path）的三个字段

| 字段 | 含义 | 为什么需要 |
| --- | --- | --- |
| ``depth`` | 层级深度（根=1） | 限制树深、快速判断祖先关系 |
| ``path_revision`` | 路径修订号 | 移动子树时递增，便于缓存失效 |
| ``parent_scope_key`` | 父作用域键 | **唯一键的一部分**——同一父下名字唯一 |

## ``parent_scope_key`` 的设计

唯一键是 ``(tenant, library, parent_scope_key, name)``。
MySQL 的 UNIQUE 里 NULL 不参与唯一性（多个 NULL 算不同），
所以**根节点不能用 NULL**，否则可以建出无数同名根节点。

取值规则：
- 根节点：``"root"``（固定字面量）
- 子节点：父的 ``category_id``

这样「同父下同名」被正确拦截，「不同父下同名」允许。

## 为什么不维护闭包表

``asset_business_node_closure`` 是业务节点的闭包表；
分类树用物化路径（``parent_id`` 链）就够——分类树通常浅（<10 层），
递归查询代价低。闭包表是为业务节点那种深树准备的。
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import text

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.db import ensure_utc, to_db_naive
from sparkrise.modules.asset.infrastructure.persistence.pagination import (
    clamp_limit,
    cursor_where,
    decode_cursor,
    split_page,
)
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    normalize_name,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

#: 根节点的 parent_scope_key（**不能为 NULL**，否则唯一键失效）
ROOT_SCOPE_KEY = "root"

#: 最大树深（防御性限制，防递归失控）
MAX_DEPTH = 16


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


class CategoryRepository:
    """分类树读写。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        name: str,
        parent_id: str | None = None,
        type_hint: str | None = None,
        sort_order: int = 0,
    ) -> dict:
        """建分类节点。

        ``depth`` 与 ``parent_scope_key`` 由父节点推导；
        ``path_revision`` 新节点从 1 开始（移动时才递增）。
        """
        if not name.strip():
            raise ValidationError(
                message="分类名不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if len(name) > 255:
            raise ValidationError(
                message="分类名超过 255 字符", reason=ReasonCode.VALIDATION_FAILED
            )

        depth = 1
        scope_key = ROOT_SCOPE_KEY

        if parent_id is not None:
            parent = (
                await session.execute(
                    text(
                        """
                        SELECT category_id, depth, business_node_id
                          FROM asset_category
                         WHERE tenant_id = :t AND library_id = :lid
                           AND category_id = :cid
                         LIMIT 1
                        """
                    ),
                    {"t": tenant_id, "lid": library_id, "cid": parent_id},
                )
            ).mappings().first()
            if parent is None:
                raise NotFoundError(message="父分类不存在")
            depth = int(parent["depth"]) + 1
            if depth > MAX_DEPTH:
                raise ValidationError(
                    message=f"分类层级超过 {MAX_DEPTH}",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            # 父与子必须在同一业务节点下（否则树跨了业务边界）
            if parent["business_node_id"] != business_node_id:
                raise ValidationError(
                    message="子分类必须与父分类属于同一业务节点",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            scope_key = parent_id

        # 同父下重名预检（与 DDL 唯一键一致；预检只为给友好错误）
        dup = (
            await session.execute(
                text(
                    """
                    SELECT 1 FROM asset_category
                     WHERE tenant_id = :t AND library_id = :lid
                       AND parent_scope_key = :psc AND name = :n
                     LIMIT 1
                    """
                ),
                {
                    "t": tenant_id,
                    "lid": library_id,
                    "psc": scope_key,
                    "n": name,
                },
            )
        ).first()
        if dup:
            raise ConflictError(message="同级下已有同名分类")

        cid = _new_id("cat")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO asset_category (
                    tenant_id, workspace_id, category_id, library_id,
                    parent_id, name, type_hint, sort_order,
                    created_at, updated_at, revision,
                    depth, path_revision, parent_scope_key, business_node_id
                ) VALUES (
                    :t, :w, :cid, :lid,
                    :pid, :name, :hint, :sort,
                    :now, :now, 1,
                    :depth, 1, :psc, :node
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "cid": cid,
                "lid": library_id,
                "pid": parent_id,
                "name": name,
                "hint": type_hint,
                "sort": sort_order,
                "now": to_db_naive(now),
                "depth": depth,
                "psc": scope_key,
                "node": business_node_id,
            },
        )
        return {
            "category_id": cid,
            "depth": depth,
            "parent_id": parent_id,
            "parent_scope_key": scope_key,
            "name": name,
        }

    async def get(
        self, session: AsyncSession, *, tenant_id: str, library_id: str, category_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT category_id, parent_id, name, type_hint, sort_order,
                           depth, path_revision, parent_scope_key, business_node_id,
                           created_at, updated_at, revision
                      FROM asset_category
                     WHERE tenant_id = :t AND library_id = :lid AND category_id = :cid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "lid": library_id, "cid": category_id},
            )
        ).mappings().first()
        if not row:
            return None
        return {
            **dict(row),
            "created_at": ensure_utc(row["created_at"]),
            "updated_at": ensure_utc(row["updated_at"]),
        }

    async def list_children(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        parent_id: str | None,
        limit: int = 100,
    ) -> list[dict]:
        """列直接子节点（``parent_id=None`` 表示根层）。"""
        rows = (
            await session.execute(
                text(
                    """
                    SELECT category_id, parent_id, name, type_hint, sort_order,
                           depth, parent_scope_key
                      FROM asset_category
                     WHERE tenant_id = :t AND library_id = :lid
                       AND (parent_id = :pid OR (:pid IS NULL AND parent_id IS NULL))
                     ORDER BY sort_order, name
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "lid": library_id, "pid": parent_id, "lim": limit},
            )
        ).mappings().all()
        return [dict(r) for r in rows]

    async def list_children_page(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        parent_id: str | None,
        cursor: str | None = None,
        filters: str | None = None,
        limit: int = 50,
    ) -> tuple[list[dict], str | None]:
        """`AS-06` GET：列某层直接子分类，**游标分页**（`31:80` ``Page``）。

        ## 排序为什么是 ``created_at DESC, category_id DESC``

        排序键必须是**全序**：同一批分类常在同一秒建出来（初始化脚本、
        批量导入），只按 ``sort_order`` 或 ``name`` 排，两者都可能相等，
        翻页就会重复或漏行。``created_at`` 撞车时用主键消歧，符合 `31` §1
        的默认排序。

        **展示顺序仍由 ``sort_order`` 表达**：消费方拿到全量后自己按
        ``sort_order, name`` 排（与 `AS-32` 业务树的约定一致——
        后端只保证不重不漏，不替前端决定视觉顺序）。

        游标带租户 + 库 + ``parent_id`` 的指纹：换层却复用旧游标直接 422。
        """
        limit = clamp_limit(limit)
        where, params = cursor_where(
            "category_id", decode_cursor(cursor, filters=filters)
        )
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT category_id, parent_id, name, type_hint, sort_order,
                           depth, path_revision, business_node_id,
                           created_at, updated_at, revision
                      FROM asset_category
                     WHERE tenant_id = :t AND library_id = :lid
                       AND (parent_id = :pid OR (:pid IS NULL AND parent_id IS NULL))
                       {where}
                     ORDER BY created_at DESC, category_id DESC
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "lid": library_id, "pid": parent_id, "lim": limit + 1, **params},
            )
        ).mappings().all()
        page = [
            {
                **dict(r),
                "created_at": ensure_utc(r["created_at"]),
                "updated_at": ensure_utc(r["updated_at"]),
            }
            for r in rows
        ]
        return split_page(
            page,
            limit,
            id_of=lambda d: str(d["category_id"]),
            created_of=lambda d: d["created_at"],
            filters=filters,
        )

    async def list_descendants(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        category_id: str,
        limit: int = 500,
    ) -> list[dict]:
        """列全部后代（递归 CTE）。

        `26` 没要求闭包表，这里用 MySQL 8 的 ``WITH RECURSIVE``。
        **带 ``limit`` 防失控**：一棵被恶意构造的深树可能拖垮查询。
        """
        rows = (
            await session.execute(
                text(
                    """
                    WITH RECURSIVE subtree AS (
                        SELECT category_id, parent_id, name, depth, sort_order
                          FROM asset_category
                         WHERE tenant_id = :t AND library_id = :lid
                           AND category_id = :cid
                        UNION ALL
                        SELECT c.category_id, c.parent_id, c.name, c.depth, c.sort_order
                          FROM asset_category c
                          JOIN subtree s
                            ON c.tenant_id = :t AND c.library_id = :lid
                           AND c.parent_id = s.category_id
                    )
                    SELECT category_id, parent_id, name, depth, sort_order
                      FROM subtree
                     ORDER BY depth, sort_order
                     LIMIT :lim
                    """
                ),
                {
                    "t": tenant_id,
                    "lid": library_id,
                    "cid": category_id,
                    "lim": limit,
                },
            )
        ).mappings().all()
        return [dict(r) for r in rows]

    async def rename(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        category_id: str,
        new_name: str,
        expected_revision: int,
    ) -> None:
        """改名。同父下重名由预检 + 唯一键双重拦截。"""
        if not new_name.strip() or len(new_name) > 255:
            raise ValidationError(
                message="分类名非法", reason=ReasonCode.VALIDATION_FAILED
            )
        cur = await self.get(
            session, tenant_id=tenant_id, library_id=library_id, category_id=category_id
        )
        if cur is None:
            raise NotFoundError(message="分类不存在")

        dup = (
            await session.execute(
                text(
                    """
                    SELECT 1 FROM asset_category
                     WHERE tenant_id = :t AND library_id = :lid
                       AND parent_scope_key = :psc AND name = :n AND category_id <> :cid
                     LIMIT 1
                    """
                ),
                {
                    "t": tenant_id,
                    "lid": library_id,
                    "psc": cur["parent_scope_key"],
                    "n": new_name,
                    "cid": category_id,
                },
            )
        ).first()
        if dup:
            raise ConflictError(message="同级下已有同名分类")

        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_category
                   SET name = :n, updated_at = :now, revision = revision + 1
                 WHERE tenant_id = :t AND library_id = :lid AND category_id = :cid
                   AND revision = :rev
                """
            ),
            {
                "t": tenant_id,
                "lid": library_id,
                "cid": category_id,
                "n": new_name,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="分类已被修改，请刷新后重试")

    async def move(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        category_id: str,
        new_parent_id: str | None,
        expected_revision: int,
    ) -> None:
        """移动子树。

        **必须防止把自己移到自己子树下**（会形成环，后续递归查询无限）。
        检查方式：新父不能是自身，也不能是自己的后代。
        """
        cur = await self.get(
            session, tenant_id=tenant_id, library_id=library_id, category_id=category_id
        )
        if cur is None:
            raise NotFoundError(message="分类不存在")

        if new_parent_id == category_id:
            raise ValidationError(
                message="不能把分类移到自己之下",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        depth = 1
        scope_key = ROOT_SCOPE_KEY
        if new_parent_id is not None:
            # 新父不能是当前节点的后代
            descendants = await self.list_descendants(
                session,
                tenant_id=tenant_id,
                library_id=library_id,
                category_id=category_id,
            )
            if any(d["category_id"] == new_parent_id for d in descendants):
                raise ValidationError(
                    message="不能把分类移到自己的子树之下",
                    reason=ReasonCode.VALIDATION_FAILED,
                )

            parent = await self.get(
                session,
                tenant_id=tenant_id,
                library_id=library_id,
                category_id=new_parent_id,
            )
            if parent is None:
                raise NotFoundError(message="目标父分类不存在")
            depth = int(parent["depth"]) + 1
            scope_key = new_parent_id
            if depth + _subtree_height(descendants) > MAX_DEPTH:
                raise ValidationError(
                    message=f"移动后层级超过 {MAX_DEPTH}",
                    reason=ReasonCode.VALIDATION_FAILED,
                )

        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_category
                   SET parent_id = :pid,
                       parent_scope_key = :psc,
                       depth = :depth,
                       path_revision = path_revision + 1,
                       updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND library_id = :lid AND category_id = :cid
                   AND revision = :rev
                """
            ),
            {
                "t": tenant_id,
                "lid": library_id,
                "cid": category_id,
                "pid": new_parent_id,
                "psc": scope_key,
                "depth": depth,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="分类已被修改，请刷新后重试")

        # 子树的 depth 需要整体重算（这里只重算一层，深树由后续批次补）
        await _recompute_subtree_depth(
            session, tenant_id=tenant_id, library_id=library_id, root_id=category_id
        )

    async def delete(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        category_id: str,
        expected_revision: int,
        force: bool = False,
    ) -> None:
        """删除分类。

        ``force=False`` 时若有子节点或素材引用则拒绝（``27`` 的显式确认原则）。
        ``force=True`` 时先把子节点上移到父级（不删子树，避免误删大量数据）。
        """
        cur = await self.get(
            session, tenant_id=tenant_id, library_id=library_id, category_id=category_id
        )
        if cur is None:
            raise NotFoundError(message="分类不存在")

        children = await self.list_children(
            session, tenant_id=tenant_id, library_id=library_id, parent_id=category_id
        )
        assets = (
            await session.execute(
                text(
                    "SELECT COUNT(*) FROM asset_asset "
                    "WHERE tenant_id = :t AND library_id = :lid AND category_id = :cid"
                ),
                {"t": tenant_id, "lid": library_id, "cid": category_id},
            )
        ).scalar_one()

        if not force and (children or assets):
            raise ValidationError(
                message=f"分类下仍有 {len(children)} 个子分类、{assets} 个素材；"
                f"请先处理或使用 force 参数",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        # 子节点上移到当前节点的父级（不级联删除）
        if children:
            await session.execute(
                text(
                    """
                    UPDATE asset_category
                       SET parent_id = :newpid,
                           parent_scope_key = :newpsc,
                           depth = depth - 1,
                           path_revision = path_revision + 1,
                           updated_at = :now,
                           revision = revision + 1
                     WHERE tenant_id = :t AND library_id = :lid AND parent_id = :cid
                    """
                ),
                {
                    "t": tenant_id,
                    "lid": library_id,
                    "cid": category_id,
                    "newpid": cur["parent_id"],
                    "newpsc": cur["parent_scope_key"],
                    "now": to_db_naive(datetime.now(UTC)),
                },
            )

        # 清空引用该分类的素材（置 NULL，不删素材）
        await session.execute(
            text(
                "UPDATE asset_asset SET category_id = NULL "
                "WHERE tenant_id = :t AND library_id = :lid AND category_id = :cid"
            ),
            {"t": tenant_id, "lid": library_id, "cid": category_id},
        )

        result = await session.execute(
            text(
                """
                DELETE FROM asset_category
                 WHERE tenant_id = :t AND library_id = :lid AND category_id = :cid
                   AND revision = :rev
                """
            ),
            {
                "t": tenant_id,
                "lid": library_id,
                "cid": category_id,
                "rev": expected_revision,
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="分类已被修改，请刷新后重试")


def _subtree_height(descendants: list[dict]) -> int:
    """子树高度（用于移动后的深度检查）。"""
    if not descendants:
        return 0
    return max(int(d.get("depth", 1)) for d in descendants)


async def _recompute_subtree_depth(
    session: AsyncSession, *, tenant_id: str, library_id: str, root_id: str
) -> None:
    """重算子树 depth（移动后调用）。

    用一次递归 UPDATE 完成：先算出每个后代到 root 的相对层数，
    再加 root 的新 depth。
    """
    await session.execute(
        text(
            """
            WITH RECURSIVE sub AS (
                SELECT category_id, 0 AS rel
                  FROM asset_category
                 WHERE tenant_id = :t AND library_id = :lid AND category_id = :rid
                UNION ALL
                SELECT c.category_id, s.rel + 1
                  FROM asset_category c
                  JOIN sub s
                    ON c.tenant_id = :t AND c.library_id = :lid
                   AND c.parent_id = s.category_id
            )
            UPDATE asset_category c
              JOIN sub s ON c.category_id = s.category_id
               AND c.tenant_id = :t AND c.library_id = :lid
               SET c.depth = (SELECT depth FROM (
                        SELECT depth FROM asset_category
                         WHERE tenant_id = :t AND library_id = :lid AND category_id = :rid
                     ) r) + s.rel,
                   c.path_revision = c.path_revision + 1
             WHERE s.rel > 0
            """
        ),
        {"t": tenant_id, "lid": library_id, "rid": root_id},
    )
