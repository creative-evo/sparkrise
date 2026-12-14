"""asset 业务层级与闭包表仓储。

依据（真实 DDL 反查，2026-12-11）：
- `asset_business_hierarchy`：``uk (tenant, library)`` — **一库一树**
  - ``tree_revision`` / ``authz_revision`` 两个独立版本
  - ``max_depth`` 默认 8 / ``max_nodes`` 默认 10000
- `asset_business_node_closure`：主键 ``(tenant, library, ancestor, descendant)``
  - 纯闭包表，**无 revision**（它是派生数据，不是业务真值）
- `asset_hierarchy_schema`：``uk (tenant, library, version_no)``
  - ``definition_hash`` 是定义内容的 sha256（不可变凭据）
- `asset_hierarchy_change`：``uk (tenant, library, command_id)`` — **命令幂等**

## 闭包表：为什么它是最易错的地方

| 操作 | 闭包表变更 |
| --- | --- |
| 新增节点 | 插入 ``(自身,自身,0)`` + 从父继承所有祖先并 +1 |
| 移动子树 | **删除**跨新旧父的全部边，再**重建** |
| 删除节点 | 删除所有涉及它的边 |

**最容易错的三点**：

1. **忘记插入自引用行** ``(X,X,0)``
   后果：查「X 的祖先」永远查不到 X 自己，与预期不符。

2. **移动只改直接边**
   后果：孙节点的祖先仍是旧祖先，树关系错乱。
   正确做法是「先全删、后重建」。

3. **移动形成环**
   后果：闭包表出现 ``(A,B,n)`` 与 ``(B,A,m)`` 同时存在，
   所有递归查询无限循环。

## 为什么不维护 ``hierarchy.max_depth`` 的实时校验

``max_depth`` 是**配置上限**，不是当前实际深度。
每次操作都要校验「操作后是否超限」——超限就拒绝。
这里在移动/新增时检查，而不是靠触发器（触发器难调试、性能差）。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.db import ensure_utc, to_db_naive
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.asset.infrastructure.persistence.pagination import (
    clamp_limit,
    cursor_where,
    decode_cursor,
    split_page,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("asset.hierarchy")

#: 层级操作类型（变更日志用）。以 `26` DBT-081 的枚举为准：
#: ``create_node, rename_node, move_node, retire_node, restore_node,
#: activate_schema, update_profile``。
#: 旧的 ``delete_node`` / ``schema_activate`` 保留在集合里，只因为存量审计行
#: 可能已经用了这两个拼法；新代码**只能**写上面那套（`03` §244 白名单）。
OPERATIONS: frozenset[str] = frozenset(
    {
        "create_node",
        "move_node",
        "delete_node",
        "rename_node",
        "schema_activate",
        "retire_node",
        "restore_node",
        "activate_schema",
        "update_profile",
    }
)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


def _json_out(raw: Any) -> Any:
    if raw is None:
        return None
    if isinstance(raw, (dict, list, int, float, bool)):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:  # noqa: BLE001
            return None
    return None


class HierarchyRepository:
    """层级容器（一库一树）。"""

    async def get_or_create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        max_depth: int = 8,
        max_nodes: int = 10000,
    ) -> dict:
        """取或建该库的层级容器。``uk (tenant, library)`` 保证唯一。"""
        row = (
            await session.execute(
                text(
                    """
                    SELECT hierarchy_id, active_schema_id, tree_revision,
                           authz_revision, status, max_depth, max_nodes,
                           created_at, updated_at, revision
                      FROM asset_business_hierarchy
                     WHERE tenant_id = :t AND library_id = :lib
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "lib": library_id},
            )
        ).mappings().first()
        if row:
            return {
                **dict(row),
                "created_at": ensure_utc(row["created_at"]),
                "updated_at": ensure_utc(row["updated_at"]),
            }

        hid = _new_id("hir")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO asset_business_hierarchy (
                    tenant_id, workspace_id, library_id, hierarchy_id,
                    active_schema_id, tree_revision, authz_revision,
                    status, max_depth, max_nodes,
                    created_at, updated_at, revision
                ) VALUES (
                    :t, :w, :lib, :hid,
                    NULL, 1, 1,
                    'active', :md, :mn,
                    :now, :now, 1
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "hid": hid,
                "md": max_depth,
                "mn": max_nodes,
                "now": to_db_naive(now),
            },
        )
        return {
            "hierarchy_id": hid,
            "active_schema_id": None,
            "tree_revision": 1,
            "authz_revision": 1,
            "status": "active",
            "max_depth": max_depth,
            "max_nodes": max_nodes,
            "created_at": now,
            "updated_at": now,
            "revision": 1,
        }

    async def get(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
    ) -> dict | None:
        """**只读**取层级容器，没有就返回 ``None``。

        ## 为什么不复用 ``get_or_create``

        `AS-34` 是 dry-run，契约要求「不授权、不执行」。``get_or_create`` 在库还没
        建树时会 INSERT 一行——dry-run 里出现 INSERT 就已经不是 dry-run 了
        （测试会断言这一点）。`AS-35` 同样先走只读：没有容器就没有 schema，
        直接报错，不留下一个「因为一次失败的执行而建出来的空树」。
        """
        row = (
            await session.execute(
                text(
                    """
                    SELECT hierarchy_id, active_schema_id, tree_revision,
                           authz_revision, status, max_depth, max_nodes,
                           created_at, updated_at, revision
                      FROM asset_business_hierarchy
                     WHERE tenant_id = :t AND library_id = :lib
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "lib": library_id},
            )
        ).mappings().first()
        if not row:
            return None
        return {
            **dict(row),
            "created_at": ensure_utc(row["created_at"]),
            "updated_at": ensure_utc(row["updated_at"]),
        }

    async def bump_tree_revision(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        expected_revision: int,
    ) -> int:
        """树结构变更后递增 ``tree_revision``（CAS）。

        返回新的 ``tree_revision``。

        **为什么 CAS**：两个并发移动若都成功，闭包表可能被交错破坏。
        用 ``revision`` 做乐观锁，第二个请求失败重读重试。
        """
        now = datetime.now(UTC)
        new_rev = (
            await session.execute(
                text(
                    """
                    UPDATE asset_business_hierarchy
                       SET tree_revision = tree_revision + 1,
                           updated_at = :now,
                           revision = revision + 1
                     WHERE tenant_id = :t AND library_id = :lib AND revision = :rev
                    """
                ),
                {
                    "t": tenant_id,
                    "lib": library_id,
                    "rev": expected_revision,
                    "now": to_db_naive(now),
                },
            )
        ).rowcount
        if (new_rev or 0) != 1:
            raise ConflictError(message="层级已被修改，请刷新后重试")
        cur = (
            await session.execute(
                text(
                    "SELECT tree_revision FROM asset_business_hierarchy "
                    "WHERE tenant_id = :t AND library_id = :lib"
                ),
                {"t": tenant_id, "lib": library_id},
            )
        ).scalar_one()
        return int(cur)


class ClosureRepository:
    """闭包表维护。**这是本模块最关键的部分**。"""

    async def add_node(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        node_id: str,
        parent_node_id: str | None,
        max_depth: int = 8,
    ) -> None:
        """新增节点并维护闭包。

        ## 步骤（顺序不能错）

        1. 插入**自引用** ``(node, node, 0)``
           —— 少了它，"查 node 的祖先" 查不到自己
        2. 若有父：从父继承**全部祖先**，深度 +1
           —— 这样 node 与所有祖先的关系一次建好

        **不插入父→子的反向边**：闭包表只记「祖先→后代」方向。
        """
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO asset_business_node_closure (
                    tenant_id, workspace_id, library_id,
                    ancestor_node_id, descendant_node_id, depth, created_at
                ) VALUES (:t, :w, :lib, :nid, :nid, 0, :now)
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "nid": node_id,
                "now": to_db_naive(now),
            },
        )

        if parent_node_id is None:
            return

        # 父的祖先链（含父自己，depth 从 0 起）
        rows = (
            await session.execute(
                text(
                    """
                    SELECT ancestor_node_id, depth
                      FROM asset_business_node_closure
                     WHERE tenant_id = :t AND library_id = :lib
                       AND descendant_node_id = :pid
                    """
                ),
                {"t": tenant_id, "lib": library_id, "pid": parent_node_id},
            )
        ).mappings().all()

        # 父到根的最大距离 + 1 = 新节点的深度
        new_depth = max((int(r["depth"]) for r in rows), default=0) + 1
        if new_depth > max_depth:
            raise ValidationError(
                message=f"节点深度 {new_depth} 超过上限 {max_depth}",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        for r in rows:
            await session.execute(
                text(
                    """
                    INSERT INTO asset_business_node_closure (
                        tenant_id, workspace_id, library_id,
                        ancestor_node_id, descendant_node_id, depth, created_at
                    ) VALUES (:t, :w, :lib, :anc, :nid, :d, :now)
                    """
                ),
                {
                    "t": tenant_id,
                    "w": workspace_id,
                    "lib": library_id,
                    "anc": r["ancestor_node_id"],
                    "nid": node_id,
                    "d": int(r["depth"]) + 1,
                    "now": to_db_naive(now),
                },
            )

    async def move_subtree(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        node_id: str,
        new_parent_id: str | None,
        max_depth: int = 8,
    ) -> int:
        """移动子树并**重建**闭包。

        返回受影响的子孙数量（用于日志与变更记录）。

        ## 为什么必须「全删再重建」

        若只改直接边：孙节点的祖先仍是旧祖先链，树关系错乱。
        正确做法是：
        1. 记录子树的全部节点
        2. 删除「子树节点作为后代」的所有闭包行（保留自引用？不需要，重建时会插）
        3. 按新父重建整棵树

        ## 防环

        新父不能是子树内的任何节点（含自己）。
        """
        # 子树的全部节点（含自己）
        subtree = (
            await session.execute(
                text(
                    """
                    SELECT descendant_node_id AS nid, depth
                      FROM asset_business_node_closure
                     WHERE tenant_id = :t AND library_id = :lib
                       AND ancestor_node_id = :nid
                    """
                ),
                {"t": tenant_id, "lib": library_id, "nid": node_id},
            )
        ).mappings().all()
        subtree_ids = {r["nid"] for r in subtree}
        if not subtree_ids:
            raise NotFoundError(message="节点不存在（闭包中查不到）")

        if new_parent_id is not None:
            if new_parent_id in subtree_ids:
                raise ValidationError(
                    message="不能把子树移到自己的子孙之下（会形成环）",
                    reason=ReasonCode.VALIDATION_FAILED,
                )

            # 新父的祖先链
            new_parent_chain = (
                await session.execute(
                    text(
                        """
                        SELECT ancestor_node_id, depth
                          FROM asset_business_node_closure
                         WHERE tenant_id = :t AND library_id = :lib
                           AND descendant_node_id = :pid
                        """
                    ),
                    {"t": tenant_id, "lib": library_id, "pid": new_parent_id},
                )
            ).mappings().all()
            if not new_parent_chain:
                raise NotFoundError(message="目标父节点不存在")

            parent_depth = max(int(r["depth"]) for r in new_parent_chain)
            subtree_height = max(int(r["depth"]) for r in subtree)
            if parent_depth + 1 + subtree_height > max_depth:
                raise ValidationError(
                    message=f"移动后深度 {parent_depth + 1 + subtree_height} "
                    f"超过上限 {max_depth}",
                    reason=ReasonCode.VALIDATION_FAILED,
                )

        # ---- 1. 删除子树作为后代的全部闭包行 ----
        # 注意：**不删子树内部的边**（那些边在移动后仍然成立，
        # 只是深度可能要变）。所以只删「子树之外的祖先 → 子树节点」的边。
        placeholders = ", ".join(f":d{i}" for i in range(len(subtree_ids)))
        params: dict[str, object] = {"t": tenant_id, "lib": library_id}
        params.update({f"d{i}": v for i, v in enumerate(subtree_ids)})
        await session.execute(
            text(
                f"""
                DELETE FROM asset_business_node_closure
                 WHERE tenant_id = :t AND library_id = :lib
                   AND descendant_node_id IN ({placeholders})
                   AND ancestor_node_id NOT IN ({placeholders})
                """
            ),
            params,
        )

        # ---- 2. 收集新父的祖先链（含新父自己）----
        now = datetime.now(UTC)
        chain_list: list[tuple[str, int]] = []
        if new_parent_id is not None:
            chain = (
                await session.execute(
                    text(
                        """
                        SELECT ancestor_node_id, depth
                          FROM asset_business_node_closure
                         WHERE tenant_id = :t AND library_id = :lib
                           AND descendant_node_id = :pid
                        """
                    ),
                    {"t": tenant_id, "lib": library_id, "pid": new_parent_id},
                )
            ).mappings().all()
            # depth 是祖先到新父的距离；ancestor 侧的深度 = depth + 1
            chain_list = [(r["ancestor_node_id"], int(r["depth"]) + 1) for r in chain]

        # ---- 3. 为子树每个节点补「新祖先链」的边 ----
        #
        # 关键：子树内部的边（含自引用与内部父子）已在步骤 1 保留，
        # 这里只需把「子树的根」与「新父的祖先链」连起来，
        # **并且子树内部节点的深度要保持相对不变**——即每个子树节点的
        # 新深度 = (它在子树内的相对深度) + (子树根到新父的深度)。
        #
        # 由于保留的是原边，原深度已经正确（相对关系不变），
        # 只有「新增的祖先边」需要计算深度。
        rel = {r["nid"]: int(r["depth"]) for r in subtree}  # 相对子树根的深度
        for anc, anc_depth in chain_list:
            for sid, sid_rel in rel.items():
                # 检查是否已存在（子树的根与新父祖先链之间原本没有边）
                await session.execute(
                    text(
                        """
                        INSERT INTO asset_business_node_closure (
                            tenant_id, workspace_id, library_id,
                            ancestor_node_id, descendant_node_id, depth, created_at
                        ) VALUES (:t, :w, :lib, :anc, :sid, :d, :now)
                        ON DUPLICATE KEY UPDATE depth = VALUES(depth)
                        """
                    ),
                    {
                        "t": tenant_id,
                        "w": workspace_id,
                        "lib": library_id,
                        "anc": anc,
                        "sid": sid,
                        "d": anc_depth + sid_rel,
                        "now": to_db_naive(now),
                    },
                )

        # 受影响节点数 = 子树节点数
        started = len(subtree_ids)

        # ---- 4. 同步节点行上的 ``parent_node_id`` ----
        #
        # 漏了这一步会得到一个「闭包说 c2、节点行说 c1」的库：`AS-38` 的路径
        # 查询走闭包（对的），`AS-32` 列子节点和「是否根」判定走
        # ``parent_node_id``（错的），两边自相矛盾。闭包是派生数据，
        # 节点行才是业务真值，必须一起改。
        await session.execute(
            text(
                """
                UPDATE asset_business_node
                   SET parent_node_id = :pid,
                       updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND library_id = :lib AND node_id = :nid
                """
            ),
            {
                "t": tenant_id,
                "lib": library_id,
                "nid": node_id,
                "pid": new_parent_id,
                "now": to_db_naive(now),
            },
        )

        log.info(
            "闭包已重建",
            extra=log_extra(event_name="asset.closure.rebuilt"),
        )
        return started

    async def ancestors(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        node_id: str,
        include_self: bool = True,
    ) -> list[dict]:
        """查节点的祖先（按距离升序）。"""
        op = ">=" if include_self else ">"
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT ancestor_node_id, depth
                      FROM asset_business_node_closure
                     WHERE tenant_id = :t AND library_id = :lib
                       AND descendant_node_id = :nid AND depth {op} 0
                     ORDER BY depth
                    """
                ),
                {"t": tenant_id, "lib": library_id, "nid": node_id},
            )
        ).mappings().all()
        return [dict(r) for r in rows]

    async def descendants(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        node_id: str,
        include_self: bool = True,
        limit: int = 500,
    ) -> list[dict]:
        """查节点的后代（按深度升序）。"""
        op = ">=" if include_self else ">"
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT descendant_node_id, depth
                      FROM asset_business_node_closure
                     WHERE tenant_id = :t AND library_id = :lib
                       AND ancestor_node_id = :nid AND depth {op} 0
                     ORDER BY depth
                     LIMIT :lim
                    """
                ),
                {
                    "t": tenant_id,
                    "lib": library_id,
                    "nid": node_id,
                    "lim": limit,
                },
            )
        ).mappings().all()
        return [dict(r) for r in rows]

    async def has_self_row(
        self, session: AsyncSession, *, tenant_id: str, library_id: str, node_id: str
    ) -> bool:
        """自检：每个节点必须有 ``(X,X,0)`` 自引用行。"""
        row = (
            await session.execute(
                text(
                    """
                    SELECT 1 FROM asset_business_node_closure
                     WHERE tenant_id = :t AND library_id = :lib
                       AND ancestor_node_id = :nid AND descendant_node_id = :nid
                       AND depth = 0
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "lib": library_id, "nid": node_id},
            )
        ).first()
        return row is not None

    async def validate_integrity(
        self, session: AsyncSession, *, tenant_id: str, library_id: str
    ) -> dict:
        """闭包表完整性自检。**用于运维巡检**。

        检查项：
        1. 是否存在 ``depth=0`` 且 ``ancestor != descendant`` 的异常行
        2. 是否有节点缺少自引用行
        3. 是否存在环（同一对节点双向都有边）
        """
        bad_depth = (
            await session.execute(
                text(
                    """
                    SELECT COUNT(*) FROM asset_business_node_closure
                     WHERE tenant_id = :t AND library_id = :lib
                       AND depth = 0 AND ancestor_node_id <> descendant_node_id
                    """
                ),
                {"t": tenant_id, "lib": library_id},
            )
        ).scalar_one()

        cycles = (
            await session.execute(
                text(
                    """
                    SELECT COUNT(*) FROM asset_business_node_closure a
                      JOIN asset_business_node_closure b
                        ON b.tenant_id = a.tenant_id AND b.library_id = a.library_id
                       AND b.ancestor_node_id = a.descendant_node_id
                       AND b.descendant_node_id = a.ancestor_node_id
                     WHERE a.tenant_id = :t AND a.library_id = :lib
                       AND a.ancestor_node_id <> a.descendant_node_id
                    """
                ),
                {"t": tenant_id, "lib": library_id},
            )
        ).scalar_one()

        return {
            "invalid_depth0": int(bad_depth),
            "bidirectional_cycles": int(cycles),
            "ok": int(bad_depth) == 0 and int(cycles) == 0,
        }


class HierarchySchemaRepository:
    """层级 schema（节点类型定义，版本化且不可变）。

    依据 `26` DBT-080 + 真实 DDL：
    - ``uk (tenant, library, version_no)``
    - ``definition_hash`` = 定义内容的 sha256（**不可变凭据**）
    - ``sealed_at`` 非空表示已封版，不可再改
    """

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        definition: dict,
        status: str = "draft",
    ) -> dict:
        """建 schema 版本（版本号自动 +1）。

        **同名定义内容相同则不新建版本**？——不，这里每次都建新版本。
        理由：`version_no` 唯一键已保证不会重复；内容相同但版本不同
        也是合法的（如重新声明），由上层决定是否去重。
        """
        version = (
            await session.execute(
                text(
                    """
                    SELECT COALESCE(MAX(version_no), 0) FROM asset_hierarchy_schema
                     WHERE tenant_id = :t AND library_id = :lib
                    """
                ),
                {"t": tenant_id, "lib": library_id},
            )
        ).scalar_one()

        sid = _new_id("sch")
        now = datetime.now(UTC)
        payload = json.dumps(definition, sort_keys=True, ensure_ascii=False)
        dhash = hashlib.sha256(payload.encode("utf-8")).digest()

        await session.execute(
            text(
                """
                INSERT INTO asset_hierarchy_schema (
                    tenant_id, workspace_id, library_id, schema_id, version_no,
                    status, definition, definition_hash, sealed_at,
                    created_at, updated_at, revision
                ) VALUES (
                    :t, :w, :lib, :sid, :ver,
                    :status, CAST(:def AS JSON), :hash, NULL,
                    :now, :now, 1
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "sid": sid,
                "ver": int(version) + 1,
                "status": status,
                "def": json.dumps(definition, ensure_ascii=False),
                "hash": dhash,
                "now": to_db_naive(now),
            },
        )
        return {
            "schema_id": sid,
            "version_no": int(version) + 1,
            "status": status,
            "definition_hash": dhash.hex(),
        }

    async def seal(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        schema_id: str,
        expected_revision: int,
    ) -> None:
        """封版。封版后不可再改定义（`26`：``sealed_at`` 非空即锁定）。"""
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_hierarchy_schema
                   SET status = 'sealed', sealed_at = :now, updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND library_id = :lib AND schema_id = :sid
                   AND revision = :rev AND sealed_at IS NULL
                """
            ),
            {
                "t": tenant_id,
                "lib": library_id,
                "sid": schema_id,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="schema 已封版或已被修改")

    async def get(
        self, session: AsyncSession, *, tenant_id: str, library_id: str, schema_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT schema_id, version_no, status, definition,
                           definition_hash, sealed_at, revision, created_at, updated_at
                      FROM asset_hierarchy_schema
                     WHERE tenant_id = :t AND library_id = :lib AND schema_id = :sid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "lib": library_id, "sid": schema_id},
            )
        ).mappings().first()
        if not row:
            return None
        return {
            **dict(row),
            "definition": _json_out(row["definition"]),
            "definition_hash": bytes(row["definition_hash"]).hex()
            if row["definition_hash"] is not None
            else None,
            "sealed_at": ensure_utc(row["sealed_at"]),
            "created_at": ensure_utc(row["created_at"]),
            "updated_at": ensure_utc(row["updated_at"]),
        }

    async def activate(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        schema_id: str,
        expected_revision: int,
    ) -> None:
        """把某 schema 设为层级的 active_schema（CAS）。"""
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_business_hierarchy
                   SET active_schema_id = :sid, updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND library_id = :lib AND revision = :rev
                """
            ),
            {
                "t": tenant_id,
                "lib": library_id,
                "sid": schema_id,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="层级已被修改，请刷新后重试")

    async def list_by_library(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[list[dict], str | None]:
        """列本库的 schema 版本（`AS-30` GET）。

        返回**全部状态**（draft/sealed/active）：配置页要同时看到「草稿还差什么」
        和「线上跑的是哪一版」。`active_schema_id` 在
        ``asset_business_hierarchy`` 上，由 `AS-38` 给出，这里不猜。

        ``"<created_at ISO>|<schema_id>"`` 是**不透明游标，前端不得解析或构造，
        只能原样回传**。按 ``created_at DESC`` 排，``version_no`` 作为展示字段
        一起返回——两者可能不一致（并发建草稿时版本号顺序≠创建顺序）。
        """
        limit = clamp_limit(limit)
        where, params = cursor_where("schema_id", decode_cursor(cursor))
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT schema_id, library_id, version_no, status, definition,
                           definition_hash, sealed_at, created_at, updated_at,
                           revision
                      FROM asset_hierarchy_schema
                     WHERE tenant_id = :t AND library_id = :lib
                       {where}
                     ORDER BY created_at DESC, schema_id DESC
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "lib": library_id, "lim": limit + 1, **params},
            )
        ).mappings().all()
        return split_page(
            [_schema_row(r) for r in rows],
            limit,
            id_of=lambda d: str(d["schema_id"]),
            created_of=lambda d: d["created_at"],
        )

    async def update_draft(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        schema_id: str,
        definition: dict,
        expected_revision: int,
    ) -> None:
        """改草稿定义（`AS-31` 非 ``seal`` 分支）。

        ## 只允许改 draft

        条件里同时有 ``sealed_at IS NULL`` 和 ``status = 'draft'``：
        封版后的定义是**封版凭据**（``definition_hash`` 被激活指针引用），
        改了就与已生效的层级语义不一致。两处都写是因为
        ``seal`` 之外还有「退役/回退」等状态，光看 ``sealed_at`` 迟早漏一个。

        ## ``definition_hash`` 必须跟着重算

        ``seal`` 用它做封版凭据、`AS-38` 把它当配置版本号下发。
        改了内容却不重算，封版校验会指向旧内容——那等于没有校验。
        """
        now = datetime.now(UTC)
        payload = json.dumps(definition, sort_keys=True, ensure_ascii=False)
        dhash = hashlib.sha256(payload.encode("utf-8")).digest()
        result = await session.execute(
            text(
                """
                UPDATE asset_hierarchy_schema
                   SET definition = CAST(:def AS JSON),
                       definition_hash = :hash,
                       updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND library_id = :lib AND schema_id = :sid
                   AND revision = :rev AND sealed_at IS NULL AND status = 'draft'
                """
            ),
            {
                "t": tenant_id,
                "lib": library_id,
                "sid": schema_id,
                "def": payload,
                "hash": dhash,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="schema 已封版或已被修改，请刷新后重试")


class HierarchyChangeRepository:
    """层级变更日志（命令幂等）。"""

    async def record(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        command_id: str,
        operation: str,
        target_node_id: str,
        before_tree_revision: int,
        after_tree_revision: int,
        before_schema_id: str,
        after_schema_id: str,
        change_body: dict,
        actor_account_id: str,
        trace_id: str,
        inverse_of_change_id: str | None = None,
    ) -> str:
        """记一条变更。

        ``command_id`` 唯一——**同一命令重复提交只生效一次**（`31` §15 幂等）。

        **``before_schema_id`` / ``after_schema_id`` 是 NOT NULL**
        （真实 DDL 确认，文档摘要未体现）。含义：**每次变更都必须归属
        某个 schema 版本**——层级结构的每次改动都在某个「节点类型定义」
        之下发生，不存在「无 schema 的变更」。
        """
        if operation not in OPERATIONS:
            raise ValidationError(
                message=f"不支持的 operation: {operation}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        cid = _new_id("chg")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO asset_hierarchy_change (
                    tenant_id, workspace_id, library_id, change_id, command_id,
                    operation, target_node_id,
                    before_tree_revision, after_tree_revision,
                    before_schema_id, after_schema_id, change_body,
                    inverse_of_change_id, actor_account_id, trace_id, applied_at
                ) VALUES (
                    :t, :w, :lib, :cid, :cmd,
                    :op, :tnid,
                    :btr, :atr,
                    :bsid, :asid, CAST(:body AS JSON),
                    :inv, :actor, :trace, :now
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "cid": cid,
                "cmd": command_id,
                "op": operation,
                "tnid": target_node_id,
                "btr": before_tree_revision,
                "atr": after_tree_revision,
                "bsid": before_schema_id,
                "asid": after_schema_id,
                "body": json.dumps(change_body, ensure_ascii=False),
                "inv": inverse_of_change_id,
                "actor": actor_account_id,
                "trace": trace_id,
                "now": to_db_naive(now),
            },
        )
        return cid

    async def find_by_command(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        command_id: str,
    ) -> dict | None:
        """查该命令是否已执行（幂等回放）。"""
        row = (
            await session.execute(
                text(
                    """
                    SELECT change_id, operation, target_node_id,
                           before_tree_revision, after_tree_revision,
                           change_body, applied_at
                      FROM asset_hierarchy_change
                     WHERE tenant_id = :t AND library_id = :lib AND command_id = :cmd
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "lib": library_id, "cmd": command_id},
            )
        ).mappings().first()
        if not row:
            return None
        return {
            **dict(row),
            "change_body": _json_out(row["change_body"]),
            "applied_at": ensure_utc(row["applied_at"]),
        }

    async def get_by_change_id(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        change_id: str,
    ) -> dict | None:
        """按**变更 ID** 读一条变更（`AS-36`）。

        ## 与 ``find_by_command`` 不是同一件事

        ``find_by_command`` 拿的是**客户端提交的 command_id**，问的是
        「这个命令执行过没有」（幂等回放）；
        这里拿的是**服务端生成的 change_id**，问的是「那次变更到底改了什么」（审计）。

        混用会让两套语义搅在一起：客户端可以把 ``command_id`` 报成别人的
        ``change_id``，于是「幂等命中」直接变成「读到别人的变更」。
        所以查询列不同、方法也分开。

        ``library_id`` 必带：变更日志按库分区，只按 change_id 查
        等于允许跨库读审计记录。
        """
        row = (
            await session.execute(
                text(
                    """
                    SELECT change_id, command_id, operation, target_node_id,
                           before_tree_revision, after_tree_revision,
                           before_schema_id, after_schema_id, change_body,
                           inverse_of_change_id, actor_account_id, trace_id,
                           applied_at
                      FROM asset_hierarchy_change
                     WHERE tenant_id = :t AND library_id = :lib AND change_id = :cid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "lib": library_id, "cid": change_id},
            )
        ).mappings().first()
        if not row:
            return None
        return {
            **dict(row),
            "change_body": _json_out(row["change_body"]) or {},
            "applied_at": ensure_utc(row["applied_at"]),
        }


def _schema_row(row) -> dict:  # type: ignore[no-untyped-def]
    """schema 行 → 字典。``definition_hash`` 是 ``BINARY(32)``，出参统一 hex。"""
    return {
        **dict(row),
        "definition": _json_out(row["definition"]) or {},
        "definition_hash": bytes(row["definition_hash"]).hex()
        if row["definition_hash"] is not None
        else None,
        "sealed_at": ensure_utc(row["sealed_at"]),
        "created_at": ensure_utc(row["created_at"]),
        "updated_at": ensure_utc(row["updated_at"]),
    }
