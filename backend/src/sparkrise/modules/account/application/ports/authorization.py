"""account → 其它模块的只读授权复核端口（**当前**写权复核）。

依据：

- `AGENTS.md`：模块 Repository/ORM/Session/事务私有，跨模块只本地 typed port /
  安全 DTO / 本地 Outbox-Inbox；plan 不得直接查 ``account_*`` 表。
- `27` §5：每次访问复核 membership/tenant 与当前对象范围——会话快照可能是旧的。
- `31` §6：「当前授权先于幂等回执」：执行跨域写之前必须重验**当前**权限。
- `03` §1.1：能力只认 ``account_role_capability`` 展开，不认角色名。
- `26` DBT-009 注：成员范围由 ``membership_scope`` 限制，不把角色名当全机构万能权限。

## 为什么只回 ``AuthorizationDecision``

跨模块只允许安全 DTO：调用方不需要知道成员 ID、角色名、授权行本身，
只需要「能不能做」+ 一个稳定原因码。``reason`` 只有六个固定值
（``OK`` / ``ACCOUNT_DISABLED`` / ``TENANT_INACTIVE`` / ``MEMBERSHIP_MISSING`` /
``CAPABILITY_MISSING`` / ``SCOPE_MISSING``），不拼异常文本、不带内部 ID，
可以直接进日志与回执。

## 为什么异常不在这里吞掉

DB 不可用时**不许静默放行**，也不该在这里伪造 403（那会把「依赖挂了」
说成「你没权限」，用户会去重新申请权限）。适配器让异常原样上抛，
由调用方（如 plan 的 ``SuggestionApplyPort`` / 路由层）映射为 503。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Protocol, runtime_checkable

#: 授权通过
REASON_OK: Final[str] = "OK"
#: 登录账号不存在 / 已停用（``account_account.status != enabled``）
REASON_ACCOUNT_DISABLED: Final[str] = "ACCOUNT_DISABLED"
#: 租户不存在 / 非 ``active``（``account_tenant.status != active``）
REASON_TENANT_INACTIVE: Final[str] = "TENANT_INACTIVE"
#: 成员不存在 / 已停用（对外不区分，避免成为探测面）
REASON_MEMBERSHIP_MISSING: Final[str] = "MEMBERSHIP_MISSING"
#: 当前角色在本租户矩阵里没有该能力（含显式 ``allowed=0`` 拒绝）
REASON_CAPABILITY_MISSING: Final[str] = "CAPABILITY_MISSING"
#: 工作空间不存在/停用，或库级资源授权缺失/过期/不含写动作
REASON_SCOPE_MISSING: Final[str] = "SCOPE_MISSING"

#: 库级授权里代表「可写」的动作名（既有邀请授权样例：``["read", "write"]``）
WRITE_ACTION: Final[str] = "write"

#: 稳定原因码白名单（调用方/测试按它分支，不允许自由文本）
AUTHORIZATION_REASONS: frozenset[str] = frozenset(
    {
        REASON_OK,
        REASON_ACCOUNT_DISABLED,
        REASON_TENANT_INACTIVE,
        REASON_MEMBERSHIP_MISSING,
        REASON_CAPABILITY_MISSING,
        REASON_SCOPE_MISSING,
    }
)


@dataclass(frozen=True)
class AuthorizationDecision:
    """一次当前授权复核的结果（安全布尔 DTO）。"""

    allowed: bool
    reason: str

    def __post_init__(self) -> None:
        if self.reason not in AUTHORIZATION_REASONS:
            raise ValueError(f"未知授权原因码 {self.reason!r}")
        # allowed=True 只能配 OK：防「拼错 reason 却放行」
        if self.allowed != (self.reason == REASON_OK):
            raise ValueError("allowed 与 reason 不一致")


@runtime_checkable
class AuthorizationPort(Protocol):
    """account 发布的只读授权复核能力。"""

    async def assert_capability(
        self,
        *,
        tenant_id: str,
        account_id: str,
        workspace_id: str | None,
        library_id: str | None,
        capability: str,
        business_node_id: str | None = None,
    ) -> AuthorizationDecision:
        """复核 ``account_id`` 在 ``tenant_id`` 当前是否有 ``capability`` 且覆盖给定范围。

        - 账号不存在/停用 → ``ACCOUNT_DISABLED``；租户不存在/非 active → ``TENANT_INACTIVE``
        - ``workspace_id`` 给出 → 必须是本租户 ``active`` 的工作空间
        - ``library_id`` 给出 → 必须有该成员对该库的未过期库级授权且含写动作
        - ``business_node_id`` 给出 → 库级授权兜底，或该成员对该节点的未过期节点级授权
        - 成员不存在/停用、能力缺失、范围不覆盖一律 ``allowed=False``
        - 依赖异常**不吞**：向上抛，由调用方映射 503
        """
        ...


__all__ = [
    "AUTHORIZATION_REASONS",
    "AuthorizationDecision",
    "AuthorizationPort",
    "REASON_ACCOUNT_DISABLED",
    "REASON_CAPABILITY_MISSING",
    "REASON_MEMBERSHIP_MISSING",
    "REASON_OK",
    "REASON_SCOPE_MISSING",
    "REASON_TENANT_INACTIVE",
    "WRITE_ACTION",
]
