"""account 模块领域实体（纯 Python，不含 ORM/DB 依赖）。

依据：
- `24` §2：domain 层只放实体与规则，**不依赖 SQLAlchemy**
- `26`：字段权威在表定义；本层只做类型化表示
- `31` §325：实体不被客户 JSON 直接实例化

## 为什么实体与 ORM 分离

仓储层用 SQLAlchemy Core（显式 SQL），domain 层用 dataclass。
好处：

1. domain 可纯单测（不需要 DB）
2. 换 ORM 时 domain 不动
3. 强制「应用用例不写 SQL」——SQL 只在 infrastructure
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class AccountStatus(StrEnum):
    """`26` DBT-001 ``account_account.status`` 的允许值。"""

    ENABLED = "enabled"
    DISABLED = "disabled"


class MembershipStatus(StrEnum):
    """`26` DBT-004 ``account_membership.status``。

    具体值文档未列举，按语义取 active/invited/suspended。
    **若与 DB 实际枚举不符，以 DB 为准**（见 CHG-003 冲突处理规则）。
    """

    ACTIVE = "active"
    INVITED = "invited"
    SUSPENDED = "suspended"


class TenantStatus(StrEnum):
    """`26` DBT-011 ``account_tenant.status``。"""

    ACTIVE = "active"
    SUSPENDED = "suspended"


@dataclass(frozen=True, slots=True)
class Account:
    """登录账号（`26` DBT-001）。

    **不含口令明文**——只有 ``password_hash``（PHC 编码串）。
    """

    account_id: str
    account_name: str
    password_hash: str
    status: AccountStatus
    created_at: datetime
    updated_at: datetime
    revision: int
    display_name: str | None = None
    password_changed_at: datetime | None = None
    #: 口令更改/全局停用时递增；客户会话核验使旧会话失效
    credential_version: int = 1

    @property
    def is_enabled(self) -> bool:
        return self.status is AccountStatus.ENABLED


@dataclass(frozen=True, slots=True)
class Tenant:
    """租户（`26` DBT-011）。

    注意 ``name`` 与 ``settings_version`` 是 **NOT NULL**（真实 DDL 确认）。
    """

    tenant_id: str
    name: str
    status: TenantStatus
    settings_version: int
    created_at: datetime
    updated_at: datetime
    revision: int


@dataclass(frozen=True, slots=True)
class Membership:
    """租户成员（`26` DBT-004）。

    一个账号在一个租户的角色与状态。

    注意：角色挂在 ``role_code``（不是单独的关联表），
    ``permission_version`` 是权限版本——撤权时递增使旧会话失效。
    """

    membership_id: str
    tenant_id: str
    account_id: str
    role_code: str
    status: MembershipStatus
    permission_version: int
    created_at: datetime
    updated_at: datetime
    revision: int


@dataclass(frozen=True, slots=True)
class RoleCapability:
    """角色能力（`26` DBT-009）。

    **权限判定只读该表的展开结果**，不硬编码角色
    （`24` §2 + `AGENTS.md` 硬边界）。

    真实列名（DDL 确认）：``role`` / ``capability`` / ``allowed``。
    ``allowed=False`` 表示**显式拒绝**——比"没有这条记录"更强，
    所以查询时必须带上 ``allowed`` 并优先看 false。
    """

    tenant_id: str
    role: str
    capability: str
    allowed: bool


@dataclass
class AuthContext:
    """认证后的最小上下文（供构造 ``ActorContext``）。

    由 ``application`` 层在登录成功后组装，**不来自客户 JSON**。
    """

    account: Account
    tenant: Tenant
    membership: Membership
    capabilities: frozenset[str] = field(default_factory=frozenset)
    #: 显式拒绝的能力（``allowed=False``）——优先于 capabilities
    denied: frozenset[str] = field(default_factory=frozenset)
    workspace_id: str | None = None
    library_id: str | None = None
