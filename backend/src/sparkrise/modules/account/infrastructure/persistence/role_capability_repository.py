"""租户角色能力矩阵（``account_role_capability``）的读写。

依据：

- `03` §17-26：四角色（admin/planner/editor/viewer）× 八能力矩阵
- `26` DBT-009：``uk (tenant_id, role, capability)``
- `AC-10`：租户管理员操作**本租户**矩阵，改完必须递增 ``permission_version``
- `25` §20.2 I5 / `31:691`：开通事务要建「32 角色能力」（4 角色 × 8 能力）

## 为什么这张表必须真的写库

``app/middleware/auth.py`` 每次请求都会 ``list_capabilities`` 读这张表，
取 ``allowed=1`` 的项填进 ``actor.capabilities``；``Scope.require(cap)``
只认这份注入值。**表空 → capabilities 空 → 所有业务接口 403**。

``common/auth/capabilities.py`` 的 ``DEFAULT_ROLE_CAPABILITIES`` 只是
**编译期护栏**（开通种子 / 单测基线 / 启动自检）。把它当成运行时矩阵，
等于让「表是空的」这件事永远看不见——本模块存在的意义就是让种子落库，
并且让「矩阵长什么样」只有一个可查询的事实来源。

## 为什么种子是「全量 32 行」而不是「只写 allowed 的行」

矩阵是**白名单**也是**显式拒绝**的载体：中间件区分
``allowed`` 与 ``denied``（显式拒绝优先）。只写允许项时，一个角色
「没有某能力」只能靠**缺行**表达；而缺行与「矩阵还没种」在数据上
无法区分。全量 32 行让每个 (角色, 能力) 都有明确答案。

## 为什么种子的 ON DUPLICATE 是「空操作」

``tenant.create`` / 首个租户开通是**幂等**流程，可能重复执行。
但重复执行**不允许覆盖**租户管理员事后调过的矩阵（`25` §20.1
「不把幂等实现成覆盖 active 政策」）。所以种子只补缺行，
已存在的行原样保留。
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from sparkrise.common.auth.capabilities import (
    DEFAULT_ROLE_CAPABILITIES,
    Capability,
    Role,
)
from sparkrise.common.contracts.errors import ReasonCode, ValidationError
from sparkrise.common.db import to_db_naive

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

#: 契约里的四个客户角色（`03` §17 矩阵的列，顺序稳定）
ROLE_CODES: tuple[str, ...] = tuple(r.value for r in Role)

#: 契约里的八项能力（`03` §17 矩阵的行，顺序稳定）
CAPABILITY_CODES: tuple[str, ...] = tuple(c.value for c in Capability)

#: 矩阵行数：4 × 8 = 32（`31:691`「32 角色能力」）
MATRIX_SIZE = len(ROLE_CODES) * len(CAPABILITY_CODES)


def default_matrix_rows(tenant_id: str) -> list[dict[str, Any]]:
    """按 `03` §17 生成开通种子：**4 角色 × 8 能力 = 32 行**。

    未在 ``DEFAULT_ROLE_CAPABILITIES`` 里的 (角色, 能力) 组合写成
    ``allowed=0`` 的**显式拒绝行**，而不是省略。
    """
    rows: list[dict[str, Any]] = []
    for role_code in ROLE_CODES:
        allowed = {
            c.value for c in DEFAULT_ROLE_CAPABILITIES[Role(role_code)]
        }
        for capability in CAPABILITY_CODES:
            rows.append(
                {
                    "role": role_code,
                    "capability": capability,
                    "allowed": 1 if capability in allowed else 0,
                }
            )
    return rows


def matrix_revision(rows: list[dict[str, Any]]) -> int:
    """矩阵修订号 = 各行的 ``max(revision)``（没有行时为 0）。

    `31:277` 的 ``RoleMatrix{revision,entries}`` 需要一个**租户级**修订号
    做 CAS：矩阵没有独立的表头，所以取所有行的最大 ``revision``。
    写操作把**每一行**都 +1，最大值因此单调递增——
    这正是「客户端拿旧 revision 提交必须被拒」的依据。
    """
    return max((int(r.get("revision") or 0) for r in rows), default=0)


class RoleCapabilityRepository:
    """角色能力矩阵。**只碰 ``account_role_capability``（+ 成员版本递增）**。"""

    # ---------------- 读 ----------------

    async def list_matrix(
        self, session: AsyncSession, *, tenant_id: str
    ) -> list[dict[str, Any]]:
        """本租户矩阵的全部行（含 ``allowed=0``），按角色/能力排序。"""
        rows = (
            await session.execute(
                text(
                    "SELECT role, capability, allowed, revision"
                    "  FROM account_role_capability"
                    " WHERE tenant_id = :t"
                    " ORDER BY role, capability"
                ),
                {"t": tenant_id},
            )
        ).mappings().all()
        return [
            {
                "role": str(r["role"]),
                "capability": str(r["capability"]),
                "allowed": bool(r["allowed"]),
                "revision": int(r["revision"]),
            }
            for r in rows
        ]

    # ---------------- 写：开通种子 ----------------

    async def seed_defaults(
        self, session: AsyncSession, *, tenant_id: str
    ) -> int:
        """写入 32 行默认矩阵。**幂等且不覆盖**已有行。

        返回**尝试写入**的行数（32）。已存在的行由 ``WHERE NOT EXISTS``
        跳过，保持原值（`25` §20.1「不把幂等实现成覆盖 active 政策」）。

        ## 为什么不用 ``ON DUPLICATE KEY UPDATE``

        两种写法在生产库上等价（唯一键 ``uk (tenant, role, capability)``
        是最终护栏），但 ``ON DUPLICATE`` 是 MySQL 专有语法：本模块的单测
        把**同一份 SQL** 放到 sqlite 替身上跑（``tests/unit/_sqlite_session.py``），
        而那里的表结构由 DDL 转出、不带唯一键。用 ``WHERE NOT EXISTS``
        让「幂等」这件事在两边都能被测到，而不是靠测试改 SQL 来迁就实现。

        并发重复执行的兜底仍是唯一键：两个并发事务都通过了 NOT EXISTS 时，
        后者会撞键报错（失败可见），而不是静默写第二条。
        """
        rows = default_matrix_rows(tenant_id)
        now = to_db_naive(datetime.now(UTC))
        for row in rows:
            await session.execute(
                text(
                    "INSERT INTO account_role_capability ("
                    " role_capability_id, tenant_id, role, capability, allowed,"
                    " created_at, updated_at, revision"
                    ") SELECT :rid, :t, :r, :c, :a, :now, :now, 1"
                    " WHERE NOT EXISTS ("
                    "   SELECT 1 FROM account_role_capability"
                    "    WHERE tenant_id = :t AND role = :r AND capability = :c"
                    " )"
                ),
                {
                    "rid": "rcd_" + secrets.token_hex(12),
                    "t": tenant_id,
                    "r": row["role"],
                    "c": row["capability"],
                    "a": row["allowed"],
                    "now": now,
                },
            )
        return len(rows)

    # ---------------- 写：管理员改矩阵（AC-10） ----------------

    async def apply_matrix(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        entries: list[dict[str, Any]],
    ) -> int:
        """按条目改矩阵，返回**实际变化**的行数。

        ``entries`` 的每项是 ``{"role","capability","allowed"}``；
        合法性（角色/能力值域、去重）由路由层校验，这里只做写入。

        ## 为什么是「先 UPDATE、没命中再 INSERT」

        一条 ``ON DUPLICATE KEY UPDATE`` 也能做，但需要
        ``IF(allowed <> VALUES(allowed), 1, 0)`` 这种依赖 MySQL **从左到右**
        求值顺序的写法——顺序写错时 ``revision`` 静默不递增，CAS 就废了，
        而且这种 bug 只能在真库上暴露。拆成两条显式语句后：
        「值变了才 +1」是**读得出来的代码**，也能被单测（sqlite 替身）覆盖。
        """
        now = to_db_naive(datetime.now(UTC))
        changed = 0
        for entry in entries:
            role = str(entry["role"])
            capability = str(entry["capability"])
            allowed = 1 if entry["allowed"] else 0
            params = {
                "t": tenant_id,
                "r": role,
                "c": capability,
                "a": allowed,
                "now": now,
            }
            updated = await session.execute(
                text(
                    "UPDATE account_role_capability"
                    "   SET allowed = :a, updated_at = :now,"
                    "       revision = revision + 1"
                    " WHERE tenant_id = :t AND role = :r AND capability = :c"
                    "   AND allowed <> :a"
                ),
                params,
            )
            if int(updated.rowcount or 0) > 0:
                changed += int(updated.rowcount)
                continue

            exists = (
                await session.execute(
                    text(
                        "SELECT 1 AS hit FROM account_role_capability"
                        " WHERE tenant_id = :t AND role = :r AND capability = :c"
                        " LIMIT 1"
                    ),
                    params,
                )
            ).first()
            if exists is not None:
                # 值没变：不递增 revision（否则 CAS 会被「没有变化的保存」打断）
                continue

            await session.execute(
                text(
                    "INSERT INTO account_role_capability ("
                    " role_capability_id, tenant_id, role, capability, allowed,"
                    " created_at, updated_at, revision"
                    ") VALUES ("
                    " :rid, :t, :r, :c, :a, :now, :now, 1"
                    ")"
                ),
                {**params, "rid": "rcd_" + secrets.token_hex(12)},
            )
            changed += 1
        return changed

    async def bump_membership_permission_versions(
        self, session: AsyncSession, *, tenant_id: str
    ) -> int:
        """把本租户**全部 active 成员**的 ``permission_version`` +1。

        ## 为什么必须做

        中间件比对的是 ``account_membership.permission_version`` 与会话里的
        快照（`app/middleware/auth.py`）。矩阵改了却不动成员版本，已登录
        会话里的 ``capabilities`` 就**还是旧的**——管理员刚收掉的权限，
        对方在会话过期前一直能用。递增版本会让旧会话在下一次请求返回
        401「权限已变更，请重新登录」，这是唯一能让收权立刻生效的机制。

        停用（非 active）的成员不动：他们本就进不来。
        """
        result = await session.execute(
            text(
                "UPDATE account_membership"
                "   SET permission_version = permission_version + 1,"
                "       updated_at = :now,"
                "       revision = revision + 1"
                " WHERE tenant_id = :t AND status = 'active'"
            ),
            {"t": tenant_id, "now": to_db_naive(datetime.now(UTC))},
        )
        return int(result.rowcount or 0)


def validate_matrix_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """校验 ``AC-10`` PUT 的 entries，返回规范化的条目。

    三条规则（都来自契约，不自行发明）：

    1. **只认 03 的四角色八能力**——`31:277`「只03四角色八能力，
       不拼 guest/member/platform_admin」。多一个自造角色，就等于给
       一个从未出现在矩阵里的身份开了一条可配权限的口子。
    2. **同一 (角色, 能力) 只能出现一次**——重复条目让「最终值」取决于
       数组顺序，前端与审计都会看到两个相反的答案。
    3. **不能空**——空 PUT 是「什么都不改」，那不该是一条变更
       （也不该因此递增 permission_version 把全员踢下线）。
    """
    if not entries:
        raise ValidationError(
            message="entries 不能为空（空矩阵变更没有意义）",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, Any]] = []
    for raw in entries:
        role = str(raw.get("role") or "")
        capability = str(raw.get("capability") or "")
        if role not in ROLE_CODES:
            raise ValidationError(
                message=f"未知角色 {role!r}，只接受 {list(ROLE_CODES)}",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
        if capability not in CAPABILITY_CODES:
            raise ValidationError(
                message=f"未知能力 {capability!r}，只接受 {list(CAPABILITY_CODES)}",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
        key = (role, capability)
        if key in seen:
            raise ValidationError(
                message=f"重复条目 role={role} capability={capability}",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
        seen.add(key)
        out.append(
            {"role": role, "capability": capability, "allowed": bool(raw.get("allowed"))}
        )
    return out
