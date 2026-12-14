"""account 模块仓储（显式 SQL，只碰 account_ 前缀表）。

依据：
- `25` §2：仓储只用自己的表，**禁止跨模块 SQL**
- `26`：字段名/类型以表定义为准
- `31` §325：只返回安全投影，不返回 ORM/Session

## 为什么用 text() 显式 SQL 而非 ORM

1. **表是 DDL 生成的**（`db/ddl-*.sql`），没有 ORM 模型定义
2. 显式 SQL 让「查了哪些表」一目了然，便于审「是否跨模块」
3. 避免 ORM 懒加载导致 N+1 与意外跨表关联

## 前缀强制

每个查询的表名都写死在 SQL 字符串里，且全部以 ``account_`` 开头。
下面的 ``_assert_own_tables()`` 在测试中扫源码验证这一点。
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import text

from sparkrise.modules.account.domain.entities import (
    Account,
    AccountStatus,
    Membership,
    MembershipStatus,
    RoleCapability,
    Tenant,
    TenantStatus,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

#: 本仓储允许访问的表（全部 account_ 前缀）
ALLOWED_TABLES = frozenset(
    {
        "account_account",
        "account_tenant",
        "account_membership",
        "account_membership_scope",
        "account_role_capability",
        "account_workspace",
        "account_security_audit",
        "account_token_revocation",
    }
)


class AccountRepository:
    """账号/租户/成员读取。**只读为主**，写入集中在少数方法。"""

    # ---------------- 账号 ----------------

    async def get_account_by_name(
        self, session: AsyncSession, account_name: str
    ) -> Account | None:
        """按登录名查账号。

        `27` §5：登录名归一（NFKC + 去空白 + casefold）后比对 ``account_name``；
        这里假设调用方已归一。**不区分大小写**由 DDL 的 collation 决定
        （``utf8mb4_0900_ai_ci`` 是 ci，即不区分）。
        """
        row = (
            await session.execute(
                text(
                    """
                    SELECT account_id, account_name, password_hash, status,
                           created_at, updated_at, revision, display_name,
                           password_changed_at, credential_version
                      FROM account_account
                     WHERE account_name = :name
                     LIMIT 1
                    """
                ),
                {"name": account_name},
            )
        ).mappings().first()
        return _row_to_account(row) if row else None

    async def get_account(
        self, session: AsyncSession, account_id: str
    ) -> Account | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT account_id, account_name, password_hash, status,
                           created_at, updated_at, revision, display_name,
                           password_changed_at, credential_version
                      FROM account_account
                     WHERE account_id = :aid
                     LIMIT 1
                    """
                ),
                {"aid": account_id},
            )
        ).mappings().first()
        return _row_to_account(row) if row else None

    async def bump_credential_version(
        self, session: AsyncSession, account_id: str, *, expected_revision: int
    ) -> int:
        """递增 ``credential_version``，使旧会话失效。

        `27` §5：改口令/全局停用递增，客户会话核验时比对。

        用 **CAS**（``revision = :expected``）防并发：
        若另一事务已改，返回受影响行数 0，调用方应重读。
        """
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE account_account
                   SET credential_version = credential_version + 1,
                       password_changed_at = :now,
                       updated_at = :now,
                       revision = revision + 1
                 WHERE account_id = :aid AND revision = :rev
                """
            ),
            {"aid": account_id, "rev": expected_revision, "now": now},
        )
        return result.rowcount or 0

    async def create_account(
        self,
        session: AsyncSession,
        *,
        account_name: str,
        password_hash: str,
        display_name: str | None = None,
    ) -> str:
        """新建登录账号（`AC-17` 邀请领取用）。返回 ``account_id``。

        **只收口令哈希，不收明文**——明文在该方法调用前就已哈希，
        本层不可能把口令写进日志或异常信息。

        ``credential_version`` 从 1 起（`26` DBT-001 默认值）。
        """
        aid = "acc_" + secrets.token_hex(12)
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO account_account (
                    account_id, account_name, password_hash, status,
                    created_at, updated_at, revision, display_name,
                    password_changed_at, credential_version
                ) VALUES (
                    :aid, :name, :ph, 'enabled',
                    :now, :now, 1, :dn,
                    :now, 1
                )
                """
            ),
            {
                "aid": aid,
                "name": account_name,
                "ph": password_hash,
                "dn": display_name,
                "now": now,
            },
        )
        return aid

    async def change_password(
        self,
        session: AsyncSession,
        *,
        account_id: str,
        password_hash: str,
        expected_revision: int,
    ) -> int:
        """改口令：写新哈希 + 递增 ``credential_version``（`AC-18`）。

        用 **CAS**（``revision = :expected``）防并发：返回 0 说明账号已被
        别的请求改过，调用方必须当作冲突而不是成功。

        ``credential_version + 1`` 是关键——中间件每次请求都比对它，
        旧会话在**下一次请求**就必然 401，这是撤掉旧设备的兜底。
        """
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE account_account
                   SET password_hash = :ph,
                       credential_version = credential_version + 1,
                       password_changed_at = :now,
                       updated_at = :now,
                       revision = revision + 1
                 WHERE account_id = :aid AND revision = :rev
                """
            ),
            {"aid": account_id, "ph": password_hash, "rev": expected_revision, "now": now},
        )
        return result.rowcount or 0

    # ---------------- 租户 ----------------

    async def get_tenant(
        self, session: AsyncSession, tenant_id: str
    ) -> Tenant | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, name, status, settings_version,
                           created_at, updated_at, revision
                      FROM account_tenant
                     WHERE tenant_id = :tid
                     LIMIT 1
                    """
                ),
                {"tid": tenant_id},
            )
        ).mappings().first()
        return _row_to_tenant(row) if row else None

    # ---------------- 成员 ----------------

    async def list_memberships(
        self, session: AsyncSession, account_id: str
    ) -> list[Membership]:
        """一个账号的所有成员关系（可能属于多个租户）。"""
        rows = (
            await session.execute(
                text(
                    """
                    SELECT membership_id, tenant_id, account_id, role_code,
                           status, permission_version,
                           created_at, updated_at, revision
                      FROM account_membership
                     WHERE account_id = :aid
                     ORDER BY created_at
                    """
                ),
                {"aid": account_id},
            )
        ).mappings().all()
        return [_row_to_membership(r) for r in rows]

    async def get_membership(
        self, session: AsyncSession, tenant_id: str, account_id: str
    ) -> Membership | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT membership_id, tenant_id, account_id, role_code,
                           status, permission_version,
                           created_at, updated_at, revision
                      FROM account_membership
                     WHERE tenant_id = :tid AND account_id = :aid
                     LIMIT 1
                    """
                ),
                {"tid": tenant_id, "aid": account_id},
            )
        ).mappings().first()
        return _row_to_membership(row) if row else None

    # ---------------- 能力 ----------------

    async def list_capabilities(
        self, session: AsyncSession, tenant_id: str, roles: tuple[str, ...]
    ) -> list[RoleCapability]:
        """按角色展开能力（`26` DBT-009，真实列 ``role``/``capability``/``allowed``）。

        **权限判定只认这张表**，不硬编码角色（`24` §2）。
        空 ``roles`` 直接返回空——不能退化成「全放行」。

        返回**全部**记录（含 ``allowed=False``），由上层区分允许与显式拒绝。
        """
        if not roles:
            return []
        placeholders = ", ".join(f":r{i}" for i in range(len(roles)))
        params: dict[str, object] = {"tid": tenant_id}
        params.update({f"r{i}": r for i, r in enumerate(roles)})

        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT tenant_id, role, capability, allowed
                      FROM account_role_capability
                     WHERE tenant_id = :tid AND role IN ({placeholders})
                    """
                ),
                params,
            )
        ).mappings().all()
        return [
            RoleCapability(
                tenant_id=r["tenant_id"],
                role=r["role"],
                capability=r["capability"],
                allowed=bool(r["allowed"]),
            )
            for r in rows
        ]

    # ---------------- 会话吊销 ----------------

    async def is_token_revoked(
        self, session: AsyncSession, jti: str
    ) -> bool:
        """查令牌是否已被吊销（`26` DBT-012，真实列 ``jti``）。

        `27` §5：退出/改密时写吊销，服务端核验需查这里。

        **必须带 ``expires_at > NOW()`` 条件**：
        过期的吊销记录已无意义（token 本身也过期了），
        过滤掉可避免随表增长变慢。清理由 control 的 retention 任务做。
        """
        row = (
            await session.execute(
                text(
                    """
                    SELECT 1 AS hit
                      FROM account_token_revocation
                     WHERE jti = :j
                       AND expires_at > UTC_TIMESTAMP(6)
                     LIMIT 1
                    """
                ),
                {"j": jti},
            )
        ).first()
        return row is not None

    async def record_token_revocation(
        self,
        session: AsyncSession,
        *,
        jti: str,
        account_id: str,
        issuer: str,
        expires_at: datetime,
        reason_code: str,
    ) -> None:
        """写一条吊销记录（`26` DBT-012，`27` §5）。

        **为什么必须落库**：登出删 Redis 会话键后，吊销凭据就只存在于缓存里。
        Redis 重启 / 驱逐 / 主从切换一发生，已吊销 token 就在 TTL 内复活，
        而这条路径上没有任何东西会拦——`credential_version` 只兜底「全账号失效」，
        对「单条 token 吊销」无效。

        **`jti` 用 token 的 sha256 hex**（与 ``sr:session:v1:{hash}`` 同一口径）：
        本系统的 token 是 CSPRNG 随机串，没有 JWT 的 jti 三元组；把 hash 当作
        签发域内唯一的令牌 ID，既满足 ``uk_token_revocation(issuer, jti)``，
        又不落明文 token。

        幂等：同一 ``(issuer, jti)`` 重复写直接跳过（唯一键冲突视为已完成）。
        """
        await session.execute(
            text(
                """
                INSERT INTO account_token_revocation
                    (revocation_id, jti, account_id, issuer, expires_at,
                     reason_code, revoked_at, created_at, updated_at, revision)
                VALUES
                    (:rid, :jti, :aid, :iss, :exp, :reason,
                     UTC_TIMESTAMP(6), UTC_TIMESTAMP(6), UTC_TIMESTAMP(6), 1)
                ON DUPLICATE KEY UPDATE updated_at = UTC_TIMESTAMP(6)
                """
            ),
            {
                "rid": f"tr_{secrets.token_hex(12)}",
                "jti": jti,
                "aid": account_id,
                "iss": issuer,
                "exp": expires_at,
                "reason": reason_code,
            },
        )


# ---------------------------------------------------------------------------
# 行 → 实体
# ---------------------------------------------------------------------------


def _row_to_account(row: object) -> Account:
    r = row  # type: ignore[assignment]
    return Account(
        account_id=r["account_id"],
        account_name=r["account_name"],
        password_hash=r["password_hash"],
        status=AccountStatus(r["status"]),
        created_at=r["created_at"],
        updated_at=r["updated_at"],
        revision=r["revision"],
        display_name=r["display_name"],
        password_changed_at=r["password_changed_at"],
        credential_version=r["credential_version"],
    )


def _row_to_tenant(row: object) -> Tenant:
    r = row  # type: ignore[assignment]
    return Tenant(
        tenant_id=r["tenant_id"],
        name=r["name"],
        status=TenantStatus(r["status"]),
        settings_version=r["settings_version"],
        created_at=r["created_at"],
        updated_at=r["updated_at"],
        revision=r["revision"],
    )


def _row_to_membership(row: object) -> Membership:
    r = row  # type: ignore[assignment]
    return Membership(
        membership_id=r["membership_id"],
        tenant_id=r["tenant_id"],
        account_id=r["account_id"],
        role_code=r["role_code"],
        status=MembershipStatus(r["status"]),
        permission_version=r["permission_version"],
        created_at=r["created_at"],
        updated_at=r["updated_at"],
        revision=r["revision"],
    )
