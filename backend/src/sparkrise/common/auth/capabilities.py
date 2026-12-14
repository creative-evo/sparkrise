"""能力判定（唯一入口）。

依据：
- `03` §17-26：四角色（admin/planner/editor/viewer）× 八能力矩阵
- `24` §2：权限判定**只读** ``role_capability`` 与网关注入的 ``capabilities[]``
- `AGENTS.md` 硬边界：**禁止硬编码角色、禁止按 UI 推断**

## 三条铁律

1. **只认 capability，不认 role 字面**
   业务代码写 ``require(Capability.ASSET_MANAGE)``，不写 ``if role == "admin"``。
   角色只是能力的载体，换角色体系时业务代码不用改。

2. **矩阵是启动期常量，不是运行时读库**
   `03` 的矩阵在开通时写入 ``account_role_capability`` 表；本模块内置
   **默认矩阵**用于启动校验与测试，运行时以 DB 为准（S1 接入）。
   两者不一致时**以 DB 为准**——这里只是编译期护栏。

3. **拒绝必须返回 403 + 注册 reason**
   不能返回 404 假装不存在（除非对象本身跨范围，那是 `E0004`）。
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache

from sparkrise.common.contracts.envelopes import ActorContext, Realm
from sparkrise.common.contracts.errors import (
    ForbiddenError,
    ReasonCode,
    UnauthenticatedError,
)


class Capability(StrEnum):
    """八项能力（`03` §17 矩阵的行）。"""

    BRAND_PROFILE = "brand_profile"
    ASSET_MANAGE = "asset_manage"
    PLAN_MANAGE = "plan_manage"
    CONTENT_EDIT = "content_edit"
    PUBLISH = "publish"
    DATA_VIEW_EXPORT = "data_view_export"
    ACCOUNT_MANAGE = "account_manage"
    CONVERSATION_USE = "conversation_use"


class Role(StrEnum):
    """四个客户侧角色（`03` §17 矩阵的列）。"""

    ADMIN = "admin"
    PLANNER = "planner"
    EDITOR = "editor"
    VIEWER = "viewer"


#: 默认角色→能力矩阵（`03` §17-26 原文，逐格对应）。
#:
#: ⚠️ 这是**启动期护栏**。运行时以 ``account_role_capability`` 表为准，
#: 用户可在后台调整；本表用于：首次开通种子、单元测试基线、启动自检。
DEFAULT_ROLE_CAPABILITIES: dict[Role, frozenset[Capability]] = {
    Role.ADMIN: frozenset(
        {
            Capability.BRAND_PROFILE,
            Capability.ASSET_MANAGE,
            Capability.PLAN_MANAGE,
            Capability.CONTENT_EDIT,
            Capability.PUBLISH,
            Capability.DATA_VIEW_EXPORT,
            Capability.ACCOUNT_MANAGE,
            Capability.CONVERSATION_USE,
        }
    ),
    Role.PLANNER: frozenset(
        {
            Capability.BRAND_PROFILE,
            Capability.ASSET_MANAGE,
            Capability.PLAN_MANAGE,
            Capability.CONTENT_EDIT,
            Capability.PUBLISH,
            Capability.DATA_VIEW_EXPORT,
            Capability.CONVERSATION_USE,
        }
    ),
    Role.EDITOR: frozenset(
        {
            Capability.ASSET_MANAGE,
            Capability.CONTENT_EDIT,
            Capability.CONVERSATION_USE,
        }
    ),
    Role.VIEWER: frozenset(
        {
            Capability.DATA_VIEW_EXPORT,
        }
    ),
}


def capabilities_for_roles(roles: tuple[str, ...]) -> frozenset[Capability]:
    """把角色列表展开成能力并集。

    未知角色**忽略**（不报错）——角色体系可能演进，
    但 ``require`` 会因为缺少能力而拒绝，不会因此放行。
    """
    caps: set[Capability] = set()
    for r in roles:
        try:
            role = Role(r)
        except ValueError:
            continue
        caps |= DEFAULT_ROLE_CAPABILITIES[role]
    return frozenset(caps)


def has_capability(actor: ActorContext, cap: Capability) -> bool:
    """判定是否具备某项能力。

    只读 ``actor.capabilities``（网关注入 / middleware 从 DB 展开），
    **不看** ``actor.roles``——避免绕过 DB 里的真实授权。
    """
    return cap.value in actor.capabilities


def require_capability(actor: ActorContext | None, cap: Capability) -> None:
    """断言具备能力，否则抛 403。

    ``actor is None`` 视为未登录（401），不是 403——
    这样前端能区分「去登录」和「无权」。
    """
    if actor is None:
        raise UnauthenticatedError(reason=ReasonCode.AUTH_SESSION_EXPIRED)
    if not has_capability(actor, cap):
        raise ForbiddenError(
            message=f"缺少 {cap.value} 能力",
            reason=ReasonCode.AUTH_SCOPE_MISSING,
        )


def require_realm(actor: ActorContext | None, expected: Realm) -> None:
    """断言 realm 匹配（`21` §3：两 realm 双重拒跨域）。"""
    if actor is None:
        raise UnauthenticatedError(reason=ReasonCode.AUTH_SESSION_EXPIRED)
    if actor.realm is not expected:
        raise ForbiddenError(
            message="跨 realm 访问被拒绝",
            reason=ReasonCode.AUTH_REALM_MISMATCH,
        )


def require_tenant_scope(actor: ActorContext | None) -> str:
    """要求已绑定租户，返回 ``tenant_id``。

    平台域操作（``tenant.create`` 等）不要求 tenant；
    租户内操作必须绑定，否则视为越权。
    """
    if actor is None:
        raise UnauthenticatedError(reason=ReasonCode.AUTH_SESSION_EXPIRED)
    tid = actor.scope.tenant_id
    if not tid:
        raise ForbiddenError(
            message="操作未绑定租户",
            reason=ReasonCode.AUTH_SCOPE_MISSING,
        )
    return tid


@lru_cache(maxsize=1)
def matrix_snapshot() -> dict[str, list[str]]:
    """矩阵快照，供启动自检与 ``/internal/metrics`` 暴露。

    返回 ``{role: [capability, ...]}``，排序稳定便于断言。
    """
    return {
        role.value: sorted(c.value for c in caps)
        for role, caps in DEFAULT_ROLE_CAPABILITIES.items()
    }
