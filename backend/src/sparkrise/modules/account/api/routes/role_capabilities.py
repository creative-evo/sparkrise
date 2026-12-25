"""account 角色能力矩阵（`AC-10` ``GET/PUT /role-capabilities``）。

依据 `03` §2、`31:277`：

| ID | 方法/路径 | 请求 | 契约要求 |
| --- | --- | --- | --- |
| AC-10 | ``GET /role-capabilities`` | 无 | 返回 ``RoleMatrix{revision, entries:[{role,capability,allowed}]}`` |
| AC-10 | ``PUT /role-capabilities`` | ``If-Match`` + entries | 租户管理员操作**本租户**矩阵并**增加 ``permission_version``**，不以 UI 推断权限 |

## 为什么改完必须递增 ``permission_version``

中间件每次都拿 ``account_membership.permission_version`` 和会话里的
快照比对（`app/middleware/auth.py`）。矩阵改了却不动成员版本，
已登录会话里的 ``capabilities`` **还是旧的**：管理员刚收掉的权限，
对方在会话过期前一直能点。递增版本会让旧会话在下一次请求收到
401「权限已变更，请重新登录」——这是唯一能让收权立刻生效的机制。

## ⚠️ 后果：**改矩阵的操作者自己也会被踢**

递增范围是「本租户**全部 active 成员**」（`bump_membership_permission_versions`），
**包含操作者本人**。所以 `PUT` 返回 200 之后，这位管理员的下一个请求就会
收到 401「权限已变更，请重新登录」。

**这不是 bug，是刻意的**。如果对操作者豁免，就会出现这个漏洞：
管理员把自己角色收窄（或把自己降级）后，**自己仍拿着旧会话的旧能力继续操作**——
恰恰是「收权后旧会话还能用」这个本接口要防的场景。**谁改的谁也要重登**，
是这条机制自洽的必要条件。

代价是 UX 上有点突兀：保存成功后立刻要重登。**当前管理端还没有 AC-10 的
UI 入口**（`grep -rln "role-capabilities" admin-frontend/src/` 返回空），
所以这个 UX 后果暂时只对直接调 API 的人可见。将来接 UI 时，正确解法是
**保存成功后主动 `refreshContext` 并让 CSRF 续期**，而不是从递增范围里
剔除操作者——后者会重新打开那个漏洞。

## 为什么矩阵修订号取「各行的最大 revision」

矩阵没有表头行（`26` DBT-009 只有 (tenant, role, capability, allowed)），
而 `31:277` 要求返回一个 ``revision``。取所有行的最大值，并在写时把
**每一行**都 +1，最大值因此单调递增——CAS 才有意义。
没有行时是 0，此时任何 ``If-Match`` 都会因不匹配被拒（先跑开通种子）。

## 为什么不能返回「按 UI 推断」的能力

`AC-10` 原文：「不以UI推断权限」。本接口只回矩阵本身
（4 角色 × 8 能力），不回「某个账号当前能做什么」——后者是
`AC-04 /context` 的职责，且必须来自网关注入的已核验值。
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.modules.account.api.routes.billing import current_scope
from sparkrise.modules.account.infrastructure.persistence.role_capability_repository import (
    RoleCapabilityRepository,
    matrix_revision,
    validate_matrix_entries,
)

router = APIRouter(prefix="/api/v1/account", tags=["account"])


# ---------------------------------------------------------------------------
# DTO
# ---------------------------------------------------------------------------


class MatrixEntry(BaseModel):
    """矩阵的一格（`31:277`：``{role, capability, allowed}``）。"""

    model_config = ConfigDict(extra="forbid")

    role: str
    capability: str
    allowed: bool


class RoleMatrix(BaseModel):
    """`31:277`：``RoleMatrix{revision, entries}``。

    **只 03 四角色八能力**——不拼 guest/member/platform_admin。
    """

    model_config = ConfigDict(extra="forbid")

    revision: RevisionInt
    entries: list[MatrixEntry]


class MatrixUpdateRequest(BaseModel):
    """`AC-10` PUT：``entries`` 至少要有一格。

    ``revision`` 也可以放在 body 里（与 ``If-Match`` 二选一）：
    部分客户端没有自定义头的能力，但**必须给其中一个**。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    entries: list[MatrixEntry] = Field(min_length=1, max_length=32)
    revision: RevisionInt | None = Field(default=None, ge=0)


# ---------------------------------------------------------------------------
# AC-10 GET
# ---------------------------------------------------------------------------


@router.get("/role-capabilities", response_model=RoleMatrix)
async def get_role_matrix(request: Request) -> RoleMatrix:
    """`AC-10` GET：本租户的角色能力矩阵。

    需要 ``account_manage``：矩阵是**授权配置本身**，
    看得见矩阵就等于看得见「怎么提权」。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("account_manage")
    state = request.app.state.sr
    repo = RoleCapabilityRepository()

    async with session_scope(state.engine) as db:
        rows = await repo.list_matrix(db, tenant_id=scope.tenant_id)
        await db.commit()

    return RoleMatrix(
        revision=matrix_revision(rows),
        entries=[
            MatrixEntry(
                role=str(r["role"]),
                capability=str(r["capability"]),
                allowed=bool(r["allowed"]),
            )
            for r in rows
        ],
    )


# ---------------------------------------------------------------------------
# AC-10 PUT
# ---------------------------------------------------------------------------


@router.put("/role-capabilities", response_model=RoleMatrix)
async def put_role_matrix(
    body: MatrixUpdateRequest, request: Request
) -> RoleMatrix:
    """`AC-10` PUT：改本租户矩阵（**增量**，CAS，改完全员版本 +1）。

    ## 为什么是增量而不是整体替换

    `AC-10` 写的是「角色/能力白名单」，没有说「PUT 一份完整矩阵」。
    增量语义更安全：一个只想关掉 ``editor.publish`` 的客户端，
    不必先把 32 格全部读出来再回写——那种「读-改-写」在并发下
    会把别人刚改的另一格悄悄回滚。

    ## 409 而不是 422

    修订号不匹配是**并发冲突**（别人先改了），不是参数格式错。
    前端该做的是重新拉取矩阵再改，而不是修参数。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("account_manage")

    entries = validate_matrix_entries([e.model_dump() for e in body.entries])
    expected = _expected_revision(request, body.revision)

    state = request.app.state.sr
    repo = RoleCapabilityRepository()

    async with session_scope(state.engine) as db:
        current_rows = await repo.list_matrix(db, tenant_id=scope.tenant_id)
        current_rev = matrix_revision(current_rows)
        if not current_rows:
            # 矩阵还没种：这不是「版本不匹配」，是租户没开通完
            raise NotFoundError(
                message="本租户的角色矩阵尚未初始化，请先完成开通流程"
            )
        if expected != current_rev:
            raise ConflictError(
                message=(
                    f"矩阵已被修改（当前 revision={current_rev}，"
                    f"提交的是 {expected}），请重新读取后再改"
                ),
                reason=ReasonCode.REVISION_CONFLICT,
            )

        await repo.apply_matrix(db, tenant_id=scope.tenant_id, entries=entries)
        # **收权立刻生效**：递增全部 active 成员的 permission_version
        await repo.bump_membership_permission_versions(
            db, tenant_id=scope.tenant_id
        )
        rows = await repo.list_matrix(db, tenant_id=scope.tenant_id)
        await db.commit()

    return RoleMatrix(
        revision=matrix_revision(rows),
        entries=[
            MatrixEntry(
                role=str(r["role"]),
                capability=str(r["capability"]),
                allowed=bool(r["allowed"]),
            )
            for r in rows
        ],
    )


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _expected_revision(request: Request, from_body: int | None) -> int:
    """期望修订号：``If-Match`` 头优先，其次 body 的 ``revision``。

    两个都给且不一致 → 428（客户端自相矛盾，不能猜用哪个）。
    """
    raw = request.headers.get("if-match")
    header_value: int | None = None
    if raw is not None:
        text = raw.strip().strip('"')
        try:
            header_value = int(text)
        except ValueError:
            raise ValidationError(
                message="If-Match 必须是整数修订号",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=428,
            ) from None
        if header_value < 0:
            raise ValidationError(
                message="If-Match 修订号不能为负",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=428,
            )
    if header_value is not None and from_body is not None:
        if header_value != from_body:
            raise ValidationError(
                message="If-Match 与 body.revision 不一致，拒绝猜测以哪个为准",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=428,
            )
    if header_value is not None:
        return header_value
    if from_body is not None:
        return from_body
    raise ValidationError(
        message="缺少 If-Match: <revision> 请求头或 body.revision",
        reason=ReasonCode.VALIDATION_FAILED,
        http_status=428,
    )
