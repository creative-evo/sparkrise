"""account 成员关系（`AC-09` ``GET/PATCH /memberships``）。

依据 `03` §2：

| ID | 方法/路径 | 请求 | 契约要求 |
| --- | --- | --- | --- |
| AC-09 | ``GET /memberships`` | 游标 | 本租户成员 / role / grant / revision |
| AC-09 | ``PATCH /memberships`` | ``membership_id`` / role / status / ``expected_revision`` | 修改仅本租户有权范围，**不重设全局口令**，**保护最后有效管理员** |

## 三条硬约束

1. **新增成员不在这里**
   `AC-09` 原文：「新增成员走AC-16/17邀请同意」。本文件的 POST 形态
   **不存在**——直接建成员等于绕开邀请同意与一次性 token。
2. **不重设全局口令**
   请求体里没有任何口令字段（``extra="forbid"`` 会让多传的字段 422）。
   口令只能走 `AC-18` 的本人改密路径；让管理员改别人口令，等于把
   「谁用什么口令」变成组织内的可操作项。
3. **保护最后有效管理员**
   见 ``application/…``/仓储的判据：按**能力**（矩阵里
   ``account_manage=1``）数，不按角色名。降级/停用最后一个人 → 409。

## 为什么 PATCH 走集合路径

`03` §2 的契约路径就是 ``PATCH /memberships``（没有 ``/{id}``），
目标成员放在请求体里（``membership_id``）。按契约实现，不自行改成
子资源路径——前端按合同生成调用，改成子路径就是 404。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.modules.account.api.routes.billing import current_scope
from sparkrise.modules.account.api.routes.pagination import (
    Page,
    decode_cursor,
    filter_fingerprint,
    page_of,
)
from sparkrise.modules.account.infrastructure.persistence.membership_repository import (
    MEMBERSHIP_STATUS,
    MembershipRepository,
)
from sparkrise.modules.account.infrastructure.persistence.role_capability_repository import (
    ROLE_CODES,
)

router = APIRouter(prefix="/api/v1/account", tags=["account"])


# ---------------------------------------------------------------------------
# DTO
# ---------------------------------------------------------------------------


class GrantSummary(BaseModel):
    """资源授权安全摘要（**不含内部过期策略之外的东西**）。"""

    model_config = ConfigDict(extra="forbid")

    resource_type: str
    resource_id: str
    actions: list[str]
    include_descendants: bool = False


class MembershipView(BaseModel):
    """`AC-09`：成员 + 角色 + 授权摘要 + 修订号。

    **不含口令 hash / credential_version**：成员列表不需要它们，
    泄露出去只会扩大「谁能重置谁凭据」的攻击面。
    """

    model_config = ConfigDict(extra="forbid")

    membership_id: str
    account_id: str
    account_name: str | None = None
    display_name: str | None = None
    role_code: str
    status: str
    permission_version: int
    revision: RevisionInt
    grants: list[GrantSummary] = []


class MembershipPatchRequest(BaseModel):
    """`AC-09` PATCH：改角色/状态（CAS）。

    ``expected_revision`` **必填**：`31` §15 要求更新必须带前置修订号，
    否则两个管理员同时改同一个人会互相覆盖。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    membership_id: str = Field(min_length=1, max_length=150)
    role_code: str | None = Field(default=None, max_length=64)
    status: str | None = Field(default=None, max_length=16)
    expected_revision: RevisionInt = Field(ge=1)


# ---------------------------------------------------------------------------
# AC-09 GET
# ---------------------------------------------------------------------------


@router.get("/memberships", response_model=Page[MembershipView])
async def list_memberships(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None, max_length=512),
) -> Page[MembershipView]:
    """`AC-09` GET：本租户成员列表。

    ## 为什么读也要 ``account_manage``

    契约把 `AC-09` 与 `AC-16`（邀请签发）放在同一族，都是「本租户受权
    管理员」的操作面。成员列表含**每个成员的角色与资源授权摘要**，
    那是组织结构的完整视图；普通编辑者能看到它，就知道该找谁要权限、
    以及谁的权限最大。`AC-07` 的读是选择器（人人要用），性质不同。
    """
    from sparkrise.common.db import session_scope, to_db_naive

    scope = current_scope(request)
    scope.require("account_manage")
    state = request.app.state.sr
    repo = MembershipRepository()

    filters = filter_fingerprint("memberships", scope.tenant_id)
    pos = decode_cursor(cursor, filters=filters)
    after = None if pos is None else (to_db_naive(pos[0]), pos[1])

    async with session_scope(state.engine) as db:
        rows = await repo.list_page(
            db, tenant_id=scope.tenant_id, limit=limit + 1, after=after
        )
        grants = await repo.list_grants(
            db,
            tenant_id=scope.tenant_id,
            membership_ids=[str(r["membership_id"]) for r in rows[:limit]],
        )
        await db.commit()

    items, next_cursor = page_of(
        rows, limit=limit, filters=filters,
        key=lambda r: (r["created_at"], r["membership_id"]),
    )
    return Page[MembershipView](
        items=[_view(r, grants.get(str(r["membership_id"]), [])) for r in items],
        next_cursor=next_cursor,
    )


# ---------------------------------------------------------------------------
# AC-09 PATCH
# ---------------------------------------------------------------------------


@router.patch("/memberships", response_model=MembershipView)
async def patch_membership(
    body: MembershipPatchRequest, request: Request
) -> MembershipView:
    """`AC-09` PATCH：改成员角色/状态（CAS + 最后管理员保护）。

    ## 保护最后有效管理员

    「有效管理员」= **active 且其角色在本租户矩阵里被允许
    ``account_manage``**（按能力，不按角色名）。要移除这个能力
    （降级成别的角色，或停用）时，若本租户**没有别人**还具备该能力，
    直接 409 拒绝。

    为什么不能只拦 ``role_code == 'admin'``：矩阵是可配置的
    （`AC-10`），「谁是管理员」是数据。按角色名判会漏掉两种真实情况：
    admin 的 ``account_manage`` 被关掉（其实已经没人能管），
    以及别的角色被授予了 ``account_manage``（其实还有别人能管）。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("account_manage")
    if body.role_code is None and body.status is None:
        raise ValidationError(
            message="至少提供 role_code 或 status 之一",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    if body.role_code is not None and body.role_code not in ROLE_CODES:
        raise ValidationError(
            message=f"未知角色 {body.role_code!r}，只接受 {list(ROLE_CODES)}",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    if body.status is not None and body.status not in MEMBERSHIP_STATUS:
        raise ValidationError(
            message=f"非法 status {body.status}；允许 {sorted(MEMBERSHIP_STATUS)}",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )

    state = request.app.state.sr
    repo = MembershipRepository()

    async with session_scope(state.engine) as db:
        current = await repo.get(
            db, tenant_id=scope.tenant_id, membership_id=body.membership_id
        )
        if current is None:
            # 跨租户也 404：不泄露「别家有这个 membership_id」
            raise NotFoundError(message="成员不存在")

        if await _loses_admin_capability(
            repo,
            db,
            tenant_id=scope.tenant_id,
            current=current,
            new_role=body.role_code,
            new_status=body.status,
        ):
            remaining = await repo.count_active_admins(
                db,
                tenant_id=scope.tenant_id,
                exclude_membership_id=body.membership_id,
            )
            if remaining < 1:
                raise ConflictError(
                    message=(
                        "不能移除本租户最后一个有效管理员：请先指定另一位"
                        "具备 account_manage 能力的成员"
                    ),
                    reason=ReasonCode.REVISION_CONFLICT,
                )

        await repo.patch(
            db,
            tenant_id=scope.tenant_id,
            membership_id=body.membership_id,
            expected_revision=body.expected_revision,
            role_code=body.role_code,
            status=body.status,
        )
        grants = await repo.list_grants(
            db, tenant_id=scope.tenant_id,
            membership_ids=[body.membership_id],
        )
        updated = await repo.get(
            db, tenant_id=scope.tenant_id, membership_id=body.membership_id
        )
        await db.commit()

    if updated is None:  # pragma: no cover - CAS 成功后再读不到属于不一致
        raise NotFoundError(message="成员不存在")
    return _view(updated, grants.get(body.membership_id, []))


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


async def _loses_admin_capability(
    repo: MembershipRepository,
    db: Any,
    *,
    tenant_id: str,
    current: dict,
    new_role: str | None,
    new_status: str | None,
) -> bool:
    """这次改动是否会让该成员**失去** ``account_manage`` 能力。

    只有「当前有、改完没有」才需要保护检查；给一个本来就不是管理员的
    成员改名字（role_code 换成语义相近的另一个），不该被拦。
    """
    if current["status"] != "active":
        return False
    if not await repo.role_has_capability(
        db, tenant_id=tenant_id, role_code=str(current["role_code"])
    ):
        return False

    if new_status is not None and new_status != "active":
        return True
    if new_role is not None and new_role != current["role_code"]:
        return not await repo.role_has_capability(
            db, tenant_id=tenant_id, role_code=new_role
        )
    return False


def _view(row: dict, grants: list[dict]) -> MembershipView:
    """仓储行 → 响应模型（**字段白名单**）。"""
    return MembershipView(
        membership_id=str(row["membership_id"]),
        account_id=str(row["account_id"]),
        account_name=row.get("account_name"),
        display_name=row.get("display_name"),
        role_code=str(row["role_code"]),
        status=str(row["status"]),
        permission_version=int(row["permission_version"]),
        revision=int(row["revision"]),
        grants=[
            GrantSummary(
                resource_type=str(g["resource_type"]),
                resource_id=str(g["resource_id"]),
                actions=[str(a) for a in (g.get("actions") or [])],
                include_descendants=bool(g.get("include_descendants")),
            )
            for g in grants
        ],
    )
