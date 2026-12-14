"""租户成员关系（``account_membership``）的读与受控改（`AC-09`）。

依据：

- `03` §2 `AC-09`：「GET/PATCH /memberships | 本租户成员/role/grant/revision |
  新增成员走AC-16/17邀请同意；修改仅本租户有权范围，不重设全局口令，
  **保护最后有效管理员**」
- `26` DBT-004：``uk (tenant_id, account_id)``、``permission_version``
- `27` §5：角色只是能力的载体，**不能按角色名硬编码判断**

## 「最后有效管理员」怎么判

不按 ``role_code == 'admin'``（`AGENTS.md` 硬边界：禁止硬编码角色判断），
而是问「**还有别的 active 成员，其角色在本租户矩阵里被允许
``account_manage`` 吗**」。判据来自 ``account_role_capability``：

- 矩阵可以被租户管理员改（`AC-10`），所以「谁是管理员」是**数据**不是常量；
- 一个租户可以把 admin 的 account_manage 关掉——那时「最后管理员」
  按能力算应是 0 人，而不是按角色名算还有 1 人。

## 为什么改角色要递增 ``permission_version``

中间件比对成员行的 ``permission_version`` 与会话快照。改了角色却不递增，
被降级的人在会话过期前仍是旧权限——收权必须立刻生效。
"""

from __future__ import annotations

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
from sparkrise.modules.account.domain.entities import MembershipStatus

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

#: ``AC-09`` 允许的成员状态（`26` DBT-004，见 domain.MembershipStatus）
MEMBERSHIP_STATUS: frozenset[str] = frozenset(s.value for s in MembershipStatus)

#: 「有效管理员」的判据能力（**不是角色名**）
ADMIN_CAPABILITY = "account_manage"


class MembershipRepository:
    """成员关系。**只碰 account_ 前缀表**（同模块内 JOIN，不是跨模块）。"""

    async def list_page(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        limit: int,
        after: tuple[datetime, str] | None = None,
    ) -> list[dict[str, Any]]:
        """本租户成员列表（`created_at DESC, membership_id DESC`）。

        带 ``account_name`` / ``display_name``：成员列表不显示「这是谁」
        在界面上没有意义，而让前端按 ``account_id`` 再逐个查账号
        既多 N 次请求，也绕过了本接口的授权判定。
        """
        where = " WHERE m.tenant_id = :t"
        params: dict[str, Any] = {"t": tenant_id, "lim": limit}
        if after is not None:
            where += (
                " AND (m.created_at < :after_t"
                " OR (m.created_at = :after_t AND m.membership_id < :after_i))"
            )
            params["after_t"] = after[0]
            params["after_i"] = after[1]
        rows = (
            await session.execute(
                text(
                    "SELECT m.membership_id, m.account_id, m.role_code,"
                    " m.status, m.permission_version, m.revision,"
                    " m.created_at, m.updated_at,"
                    " a.account_name, a.display_name"
                    "  FROM account_membership m"
                    "  LEFT JOIN account_account a ON a.account_id = m.account_id" +
                    where +
                    " ORDER BY m.created_at DESC, m.membership_id DESC"
                    " LIMIT :lim"
                ),
                params,
            )
        ).mappings().all()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["created_at"] = ensure_utc(d["created_at"])
            d["updated_at"] = ensure_utc(d["updated_at"])
            out.append(d)
        return out

    async def get(
        self, session: AsyncSession, *, tenant_id: str, membership_id: str
    ) -> dict[str, Any] | None:
        row = (
            await session.execute(
                text(
                    "SELECT membership_id, account_id, role_code, status,"
                    " permission_version, revision, created_at, updated_at"
                    "  FROM account_membership"
                    " WHERE tenant_id = :t AND membership_id = :m"
                    " LIMIT 1"
                ),
                {"t": tenant_id, "m": membership_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["created_at"] = ensure_utc(d["created_at"])
        d["updated_at"] = ensure_utc(d["updated_at"])
        return d

    async def list_grants(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        membership_ids: list[str],
    ) -> dict[str, list[dict[str, Any]]]:
        """批量取资源授权（`AC-09` 的 grant 摘要），按 ``membership_id`` 分组。

        一次 ``IN`` 查询而不是每人一次：一页 50 个成员时 N+1 会变成
        51 次往返，而它们的授权本来就在同一张表里。
        """
        if not membership_ids:
            return {}
        placeholders = ", ".join(f":m{i}" for i in range(len(membership_ids)))
        params: dict[str, Any] = {"t": tenant_id}
        params.update({f"m{i}": m for i, m in enumerate(membership_ids)})
        rows = (
            await session.execute(
                text(
                    "SELECT membership_id, resource_type, resource_id, actions,"
                    " include_descendants"
                    "  FROM account_membership_scope"
                    f" WHERE tenant_id = :t AND membership_id IN ({placeholders})"
                ),
                params,
            )
        ).mappings().all()
        out: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            actions = r["actions"]
            if isinstance(actions, (str, bytes)):
                import json

                try:
                    actions = json.loads(actions)
                except Exception:  # noqa: BLE001
                    actions = []
            out.setdefault(str(r["membership_id"]), []).append(
                {
                    "resource_type": str(r["resource_type"]),
                    "resource_id": str(r["resource_id"]),
                    "actions": list(actions or []),
                    "include_descendants": bool(r["include_descendants"]),
                }
            )
        return out

    async def count_active_admins(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        exclude_membership_id: str | None = None,
    ) -> int:
        """本租户**除指定成员外**还有几个 active 且被允许 ``account_manage`` 的成员。

        按能力算，不按角色名算（见模块 docstring）。
        """
        sql = (
            "SELECT COUNT(*) AS n"
            "  FROM account_membership m"
            "  JOIN account_role_capability rc"
            "    ON rc.tenant_id = m.tenant_id AND rc.role = m.role_code"
            " WHERE m.tenant_id = :t"
            "   AND m.status = 'active'"
            "   AND rc.capability = :cap"
            "   AND rc.allowed = 1"
        )
        params: dict[str, Any] = {"t": tenant_id, "cap": ADMIN_CAPABILITY}
        if exclude_membership_id:
            sql += " AND m.membership_id <> :ex"
            params["ex"] = exclude_membership_id
        return int(
            (
                await session.execute(text(sql), params)
            ).scalar()
            or 0
        )

    async def role_has_capability(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        role_code: str,
        capability: str = ADMIN_CAPABILITY,
    ) -> bool:
        """某角色在本租户矩阵里是否被允许该能力。"""
        row = (
            await session.execute(
                text(
                    "SELECT 1 AS hit FROM account_role_capability"
                    " WHERE tenant_id = :t AND role = :r"
                    "   AND capability = :cap AND allowed = 1"
                    " LIMIT 1"
                ),
                {"t": tenant_id, "r": role_code, "cap": capability},
            )
        ).first()
        return row is not None

    async def patch(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        membership_id: str,
        expected_revision: int,
        role_code: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        """改角色/状态（**CAS**）。

        ``AC-09`` 原文「修改仅本租户有权范围，不重设全局口令」：
        本方法**没有任何口令字段**——口令只能走 `AC-18` 的本人改密路径。

        改角色时 ``permission_version + 1``：旧会话在下一次请求即失效，
        收权立刻生效（见模块 docstring）。
        """
        if role_code is None and status is None:
            raise ValidationError(
                message="至少提供 role_code 或 status 之一",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
        if status is not None and status not in MEMBERSHIP_STATUS:
            raise ValidationError(
                message=f"非法 status {status}；允许 {sorted(MEMBERSHIP_STATUS)}",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )

        assignments = ["updated_at = :now", "revision = revision + 1"]
        params: dict[str, Any] = {
            "t": tenant_id,
            "m": membership_id,
            "rev": expected_revision,
            "now": to_db_naive(datetime.now(UTC)),
        }
        if role_code is not None:
            assignments.append("role_code = :role")
            # 角色变了 = 能力可能变了 → 旧会话必须重建
            assignments.append("permission_version = permission_version + 1")
            params["role"] = role_code
        if status is not None:
            assignments.append("status = :st")
            params["st"] = status

        result = await session.execute(
            text(
                "UPDATE account_membership SET " + ", ".join(assignments) +
                " WHERE tenant_id = :t AND membership_id = :m"
                "   AND revision = :rev"
            ),
            params,
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="成员已被修改，请重取后重试",
                reason=ReasonCode.REVISION_CONFLICT,
            )
        updated = await self.get(
            session, tenant_id=tenant_id, membership_id=membership_id
        )
        if updated is None:  # pragma: no cover - CAS 成功后再读不到属于不一致
            raise NotFoundError(message="成员不存在")
        return updated
