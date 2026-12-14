"""租户（``account_tenant``）的读与建。

依据：

- `26` DBT-011：``tenant_id`` / ``name`` / ``status`` / ``settings_version``
  全部 NOT NULL
- `AC-06`：客户**不能**创建租户；建租户只发生在平台受审操作
  （`tenant.create`）或受控离线首租户初始化（`25` §20.2 I5）
- `27` §14.2：「tenant.create | account/预生成tenant ID | 0点，不给默认口令」

## 为什么单独一个文件

``AccountRepository.get_tenant`` 是「已授权范围里读自己的租户」，
本仓储的 ``create`` 是**平台侧开通写**。两者的授权假设相反
（前者按会话租户，后者不依赖会话），塞进一个类会让调用点难以判断
「这次读是不是已经过授权」。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from sparkrise.common.contracts.errors import ReasonCode, ValidationError
from sparkrise.common.db import to_db_naive

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

#: ``account_tenant.status`` 允许值（`26` DBT-011）
TENANT_STATUS: frozenset[str] = frozenset({"active", "suspended"})


class TenantRepository:
    """租户读写（**只碰 ``account_tenant``**）。"""

    async def get(
        self, session: AsyncSession, *, tenant_id: str
    ) -> dict[str, Any] | None:
        row = (
            await session.execute(
                text(
                    "SELECT tenant_id, name, status, settings_version, revision"
                    "  FROM account_tenant WHERE tenant_id = :t LIMIT 1"
                ),
                {"t": tenant_id},
            )
        ).mappings().first()
        return dict(row) if row else None

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        name: str,
        status: str = "active",
        settings_version: int = 1,
    ) -> dict[str, Any]:
        """建租户。

        ``tenant_id`` 由**调用方给定**（开通服务用稳定派生 ID，见
        ``application/tenant_provisioning.py``）：`31:691` 要求
        「新建ID服务端生成」，并允许「重放从原回执取」——稳定 ID 正是
        让重复执行落到同一行、而不是再造一个同名租户的前提。

        ``status`` 默认 ``active``：`25` §20.2 I5 原文「tenant可active
        但功能/guard仍关闭」——租户状态与「功能是否放开」是两件事，
        后者由平台 guard 控制，不由这里造。
        """
        if not name or not name.strip():
            raise ValidationError(
                message="租户名称不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if status not in TENANT_STATUS:
            raise ValidationError(
                message=f"非法租户状态 {status}；允许 {sorted(TENANT_STATUS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        now = to_db_naive(datetime.now(UTC))
        await session.execute(
            text(
                "INSERT INTO account_tenant ("
                " tenant_id, name, status, settings_version,"
                " created_at, updated_at, revision"
                ") VALUES ("
                " :tid, :name, :st, :sv, :now, :now, 1"
                ")"
            ),
            {
                "tid": tenant_id,
                "name": name.strip()[:255],
                "st": status,
                "sv": int(settings_version),
                "now": now,
            },
        )
        return {
            "tenant_id": tenant_id,
            "name": name.strip()[:255],
            "status": status,
            "settings_version": int(settings_version),
            "revision": 1,
        }
