"""租户开通用例（`tenant.create` 与 CLI 共用）。

依据：

- `25` §20.2 **I5 account客户开通**：「真实tenant/workspace ID/名称、
  points_account total=0/reserved=0、03四角色八能力矩阵与当前tenant guard，
  首admin一次性邀请 … 邀请只可信渠道一次交付，hash存DB，日志不出链接」
- `31:691` `tenant.create`：「复用25同域开通用例创建
  tenant/workspace/**32角色能力**/0点/暂停，首admin邀请走25受审可信交付，
  **不假称已发邮件**」
- `27` §14.2：「0点，不给默认口令」

## 五件事，一件都不能省

| # | 建什么 | 省了会怎样 |
| --- | --- | --- |
| 1 | ``account_tenant`` | 没有租户，登录后拿不到任何上下文 |
| 2 | ``account_workspace`` | `plan_*` 全部 NOT NULL 依赖 ``workspace_id``，做不出计划 |
| 3 | ``account_role_capability``（32 行） | **所有业务接口 403**（中间件读表，表空=没有能力） |
| 4 | ``account_points_account``（0 点） | 报价/生成没有账户可结算 |
| 5 | 首管理员一次性邀请 | 没有人能进这个租户（不造默认口令） |

素材库（``asset_library``）是**第 6 件事，但不在这里**：
它属 asset 的账，`25` §20.2 I6 明确「跨域不伪成account事务」。
本服务在 account 事务**提交后**经 typed port 请求 asset 建库，
两个事务各自可重试（见 ``account/application/ports/library_provisioning.py``）。

## 幂等怎么实现

三类稳定键，重复执行都落在同一行：

1. **确定性 ID**：``tenant_id = ten_<sha256(归一名称)[:24]>``、
   ``workspace_id = wsp_<sha256(tenant|归一名称)[:24]>``。
   `31:691` 要求「新建ID服务端生成、重放从原回执取」——稳定派生 ID
   让「重跑一次开通」不产生第二个同名租户，也不需要额外一张
   「bootstrap 状态表」（`25` §20.1 明确不新建全局 seed 总表）。
2. **唯一键**：32 行列由 ``uk (tenant, role, capability)`` 保证，
   种子的 ``ON DUPLICATE`` 是**空操作**（不覆盖管理员改过的矩阵）。
3. **自然键查重**：积分账户 ``uk (tenant, scope_kind, scope_key)``；
   邀请按 ``(租户, 登录名, 角色, pending)`` 查，已有就用它。

## 为什么「不假称已发邮件」

``tenant.create`` 的执行结果里**没有**「邀请已发送」这种字段。
只给出 ``invitation_id`` 与**一次的** ``claim_token``（调用方/操作员
经可信渠道交付）。第二次查询拿不到原 token——`AC-16` 原文
「一次返回邀请链接，后续查询无原token」。
"""

from __future__ import annotations

import hashlib
import unicodedata
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sparkrise.common.contracts.errors import ReasonCode, ValidationError
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.account.application.ports.library_provisioning import (
    LibraryProvisioned,
    LibraryProvisioningPort,
)
from sparkrise.modules.account.infrastructure.persistence.invitation_repository import (
    InvitationRepository,
)
from sparkrise.modules.account.infrastructure.persistence.membership_repository import (
    MembershipRepository,
)
from sparkrise.modules.account.infrastructure.persistence.role_capability_repository import (
    RoleCapabilityRepository,
    matrix_revision,
)
from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
    PointsAccountRepository,
    WorkspaceRepository,
)
from sparkrise.modules.account.infrastructure.persistence.tenant_repository import (
    TenantRepository,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

log = get_logger("account.provisioning")

#: 首管理员角色（`03` §17 四角色之一；能力仍由矩阵决定，不在这里判权限）
DEFAULT_ADMIN_ROLE = "admin"


def normalize_name(value: str) -> str:
    """名称归一（NFKC + 去首尾空白 + casefold），与登录名同口径。"""
    return unicodedata.normalize("NFKC", value).strip().casefold()


def tenant_id_for(tenant_name: str) -> str:
    """租户 ID：由**归一名称**派生（稳定 → 幂等的前提）。

    不透明的固定前缀 + 24 hex，长度 < 150（列宽），且不含名称原文——
    ID 出现在日志/URL 里时不会带出客户名称。
    """
    digest = hashlib.sha256(normalize_name(tenant_name).encode("utf-8")).hexdigest()
    return f"ten_{digest[:24]}"


def workspace_id_for(tenant_id: str, workspace_name: str) -> str:
    """工作空间 ID：由 ``(租户, 归一名称)`` 派生（同租户同名 → 同一 ID）。"""
    raw = f"{tenant_id}|{normalize_name(workspace_name)}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"wsp_{digest[:24]}"


@dataclass(frozen=True)
class TenantProvisionRequest:
    """开通意图（**不是**公共 API 请求体，见 `25` §20.1 BootstrapManifestV1）。

    ``admin_login_name`` 为 ``None`` 时不发邀请：`25` §20.2 I5 是
    「显式选择时」才执行；没有真实登录名时**不编造**一个。
    """

    tenant_name: str
    workspace_name: str
    admin_login_name: str | None = None
    admin_role_code: str = DEFAULT_ADMIN_ROLE
    library_name: str | None = None
    scope_grants: dict[str, Any] = field(default_factory=dict)
    invited_by_operator_id: str | None = None
    invited_by_account_id: str | None = None
    created_by_service: str | None = None
    reason_code: str | None = None

    def validate(self) -> TenantProvisionRequest:
        """参数校验。**任何一条不满足都直接拒绝，不猜默认值。**"""
        if not self.tenant_name or not self.tenant_name.strip():
            raise ValidationError(
                message="tenant_name 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if len(self.tenant_name.strip()) > 255:
            raise ValidationError(
                message="tenant_name 不得超过 255 字符",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not self.workspace_name or not self.workspace_name.strip():
            raise ValidationError(
                message="workspace_name 不能为空",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if len(self.workspace_name.strip()) > 255:
            raise ValidationError(
                message="workspace_name 不得超过 255 字符",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if self.admin_login_name is not None:
            if not self.admin_login_name.strip():
                raise ValidationError(
                    message="admin_login_name 不能是空字符串（不要邀请空身份）",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            if len(self.admin_login_name.strip()) > 191:
                raise ValidationError(
                    message="admin_login_name 不得超过 191 字符",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            # 邀请必须有邀请人：`26` DBT-086 的 check 语义（三选一）
            if not any(
                (
                    self.invited_by_operator_id,
                    self.invited_by_account_id,
                    self.created_by_service,
                )
            ):
                raise ValidationError(
                    message="发起首管理员邀请必须指定邀请人或受控服务身份",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
        return self


@dataclass
class TenantProvisionResult:
    """开通结果（可进 ``result_summary``；**不含口令/token 之外的秘密**）。"""

    tenant_id: str
    tenant_name: str
    workspace_id: str
    workspace_name: str
    points_account_id: str
    total_points: int
    capability_rows: int
    matrix_revision: int
    tenant_replayed: bool = False
    workspace_replayed: bool = False
    invitation_id: str | None = None
    #: 邀请原 token。**只在本次调用返回一次**，后续查询不再有。
    claim_token: str | None = None
    invitation_replayed: bool = False
    library: LibraryProvisioned | None = None
    notes: list[str] = field(default_factory=list)
    #: 建库阶段结果：``pending``（未执行）/``created``/``not_configured``/
    #: ``failed``/``not_requested``。只放枚举，不进异常消息或堆栈。
    library_status: str = "pending"
    #: 建库失败时的安全异常类型名（如 ``RuntimeError``），不含堆栈/消息。
    library_error_type: str | None = None

    def to_summary(self) -> dict[str, Any]:
        """安全摘要（管理端 ``result_summary`` 用）。

        **不含 ``claim_token``**：`31` §18.1 的 ``result_summary`` 是
        长期留存、可被多名操作员查看的回执。把一次性 token 写进去，
        等于让它变成「谁都能再取一次」——那正是 `AC-16` 要防的。
        token 只经 ``claim_token`` 字段/CLI stdout 交付一次。
        """
        out: dict[str, Any] = {
            "tenant_id": self.tenant_id,
            "workspace_id": self.workspace_id,
            "points_account_id": self.points_account_id,
            "total_points": self.total_points,
            "capability_rows": self.capability_rows,
            "matrix_revision": self.matrix_revision,
            "tenant_replayed": self.tenant_replayed,
            "workspace_replayed": self.workspace_replayed,
            "invitation_id": self.invitation_id,
            "invitation_replayed": self.invitation_replayed,
            "invitation_claim_link_issued": self.claim_token is not None,
        }
        if self.library is not None:
            out["library_id"] = self.library.library_id
            out["library_created"] = self.library.created
        if self.notes:
            out["notes"] = list(self.notes)
        return out


class TenantProvisioningRepositories:
    """开通用到的仓储集合（**可注入**，便于不连库做行为测试）。"""

    __slots__ = (
        "tenants",
        "workspaces",
        "points",
        "role_capabilities",
        "invitations",
        "memberships",
    )

    def __init__(
        self,
        *,
        tenants: Any | None = None,
        workspaces: Any | None = None,
        points: Any | None = None,
        role_capabilities: Any | None = None,
        invitations: Any | None = None,
        memberships: Any | None = None,
    ) -> None:
        self.tenants = tenants or TenantRepository()
        self.workspaces = workspaces or WorkspaceRepository()
        self.points = points or PointsAccountRepository()
        self.role_capabilities = role_capabilities or RoleCapabilityRepository()
        self.invitations = invitations or InvitationRepository()
        self.memberships = memberships or MembershipRepository()


class TenantProvisioner:
    """幂等开通事务。**account 侧在一个 UoW 内完成**。"""

    def __init__(
        self,
        *,
        repositories: TenantProvisioningRepositories | None = None,
        library_port: LibraryProvisioningPort | None = None,
    ) -> None:
        self.repos = repositories or TenantProvisioningRepositories()
        self.library_port = library_port

    # ------------------------------------------------------------------
    # account 侧（调用方负责 commit）
    # ------------------------------------------------------------------

    async def provision_account(
        self, db: AsyncSession, request: TenantProvisionRequest
    ) -> TenantProvisionResult:
        """在**给定的** UoW 里建租户/工作空间/32 能力/0 点/首管理员邀请。

        调用方（管理端执行器 / CLI）负责 ``commit``——这样
        「开通」与「记一条 ``executed``」可以落在同一个事务里，
        不会出现「租户建好了但操作没标执行」的半成品。
        """
        req = request.validate()
        tenant_id = tenant_id_for(req.tenant_name)
        workspace_id = workspace_id_for(tenant_id, req.workspace_name)

        # ---- 1. 租户 ----
        tenant_replayed = False
        existing_tenant = await self.repos.tenants.get(db, tenant_id=tenant_id)
        if existing_tenant is None:
            await self.repos.tenants.create(
                db, tenant_id=tenant_id, name=req.tenant_name.strip()
            )
        else:
            tenant_replayed = True

        # ---- 2. 默认工作空间 ----
        workspace_replayed = False
        existing_ws = await self.repos.workspaces.get(
            db, tenant_id=tenant_id, workspace_id=workspace_id
        )
        if existing_ws is None:
            await self.repos.workspaces.create(
                db,
                tenant_id=tenant_id,
                name=req.workspace_name.strip(),
                workspace_id=workspace_id,
            )
        else:
            workspace_replayed = True

        # ---- 3. 32 行角色能力（缺陷 1 的根因，必须有） ----
        await self.repos.role_capabilities.seed_defaults(db, tenant_id=tenant_id)
        matrix_rows = await self.repos.role_capabilities.list_matrix(
            db, tenant_id=tenant_id
        )

        # ---- 4. 0 点积分账户 ----
        points = await self.repos.points.get_or_create(
            db,
            tenant_id=tenant_id,
            scope_kind="tenant",
            scope_key=tenant_id,
            initial_points=0,
        )

        # ---- 5. 首管理员一次性邀请 ----
        invitation_id: str | None = None
        claim_token: str | None = None
        invitation_replayed = False
        if req.admin_login_name:
            pending = await self.repos.invitations.find_pending_by_login(
                db,
                tenant_id=tenant_id,
                invitee_login_name=req.admin_login_name,
                role_code=req.admin_role_code,
            )
            if pending is not None:
                # 幂等命中：**原 token 已经交付过一次，不能再取**
                invitation_id = str(pending["invitation_id"])
                invitation_replayed = True
            else:
                issued = await self.repos.invitations.create(
                    db,
                    tenant_id=tenant_id,
                    invitee_login_name=req.admin_login_name,
                    role_code=req.admin_role_code,
                    scope_grants=req.scope_grants or {"grants": []},
                    invited_by_account_id=req.invited_by_account_id,
                    invited_by_operator_id=req.invited_by_operator_id,
                    created_by_service=req.created_by_service,
                )
                invitation_id = issued.invitation_id
                claim_token = issued.token

        result = TenantProvisionResult(
            tenant_id=tenant_id,
            tenant_name=req.tenant_name.strip(),
            workspace_id=workspace_id,
            workspace_name=req.workspace_name.strip(),
            points_account_id=str(points["points_account_id"]),
            total_points=int(points.get("total_points") or 0),
            capability_rows=len(matrix_rows),
            matrix_revision=matrix_revision(matrix_rows),
            tenant_replayed=tenant_replayed,
            workspace_replayed=workspace_replayed,
            invitation_id=invitation_id,
            claim_token=claim_token,
            invitation_replayed=invitation_replayed,
        )

        if result.capability_rows < 32:  # pragma: no cover - 防御性断言
            # 少一行 = 某个角色的能力缺失 = 该角色会 403。
            # 这里不是「可能」而是「一定」出错，所以直接报错而不是记 note。
            raise ValidationError(
                message=(
                    f"角色能力矩阵不完整（{result.capability_rows}/32），"
                    "开通未完成"
                ),
                reason=ReasonCode.VALIDATION_FAILED,
            )

        log.info(
            "租户开通事务已写入（account 侧）",
            extra=log_extra(event_name="account.tenant.provisioned"),
        )
        return result

    # ------------------------------------------------------------------
    # asset 侧（独立 UoW，account 事务提交之后）
    # ------------------------------------------------------------------

    async def provision_library(
        self,
        result: TenantProvisionResult,
        *,
        library_name: str | None,
        description: str | None = None,
        engine: AsyncEngine,
    ) -> TenantProvisionResult:
        """在 asset 自己的事务里建默认素材库（`25` §20.2 I6）。

        失败**不回滚**已提交的开通结果（`25` §20.1「失败保持guard暂停，
        不自动DROP/回滚已确认账本」），而是写进 ``notes`` 明说没建成——
        让操作员看见真实状态，而不是以为有库。

        **失败后不得重开账户**：本方法只碰 asset 侧并回填状态，绝不调用
        ``provision_account``；重试建库也复用同参数默认库（asset 侧幂等）。
        """
        if not library_name:
            result.library_status = "not_requested"
            return result
        if self.library_port is None:
            result.library_status = "not_configured"
            result.notes.append(
                "未配置素材库端口：asset_library 未创建，/assets 与 /brands 在选定库前不可用"
            )
            return result
        try:
            library = await self.library_port.create_default_library(
                tenant_id=result.tenant_id,
                workspace_id=result.workspace_id,
                library_name=library_name,
                description=description,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "默认素材库创建失败（account 开通已提交，不回滚）",
                extra=log_extra(
                    event_name="account.tenant.library_failed",
                    error_type=type(exc).__name__,
                ),
            )
            result.library_status = "failed"
            # 只记类型名：异常消息可能带 SQL/内部细节，不能进审计或响应
            result.library_error_type = type(exc).__name__
            result.notes.append(
                "默认素材库创建失败："
                f"{type(exc).__name__}；租户与权限已开通，库需按 I6 阶段重试"
            )
            return result
        result.library = library
        result.library_status = "created"

        # 建库成功后补种库级写授权（47 §415 / DATA-023）：注册即用，无需管理员授权。
        # 补种失败不回滚库/账号，只记 notes——「库已建成」是既定事实。
        # ``engine`` 为必填：不允许「忘了传」静默跳过补种。
        from sparkrise.common.db import session_scope

        from sparkrise.modules.account.application.seed_scope_grants import (
            seed_library_write_grants_for_library,
        )

        try:
            async with session_scope(engine) as db:
                seeded = await seed_library_write_grants_for_library(
                    db,
                    tenant_id=result.tenant_id,
                    library_id=library.library_id,
                )
                await db.commit()
            log.info(
                "默认库写授权已补种",
                extra=log_extra(
                    event_name="account.tenant.scope_grants_seeded",
                    operation_id=result.tenant_id,
                    safe_reason=(
                        f"inserted={seeded.inserted},updated={seeded.updated},"
                        f"skipped={seeded.skipped},expired={seeded.expired}"
                    ),
                ),
            )
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "默认库写授权补种失败（库已建成，不回滚）",
                extra=log_extra(
                    event_name="account.tenant.scope_grants_failed",
                    error_type=type(exc).__name__,
                ),
            )
            result.notes.append(
                "默认库写授权补种失败："
                f"{type(exc).__name__}；成员需管理员手动授权"
            )
        return result

    # ------------------------------------------------------------------
    # 便捷入口（CLI 用）
    # ------------------------------------------------------------------

    async def provision(
        self, engine: Any, request: TenantProvisionRequest
    ) -> TenantProvisionResult:
        """完整流程：account 事务提交 → asset 建库（独立事务）。"""
        from sparkrise.common.db import session_scope

        async with session_scope(engine) as db:
            result = await self.provision_account(db, request)
            await db.commit()

        return await self.provision_library(
            result,
            library_name=request.library_name,
            description=None,
            engine=engine,
        )
