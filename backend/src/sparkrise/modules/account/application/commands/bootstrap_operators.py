"""首个平台操作员的受审离线 bootstrap 用例（`25` §20.2 I2 + §20.3）。

依据：

- `25` §24：「两位真实独立人员分别经受信 IdP 完成身份/MFA 验证，记录
  issuer/subject 精确绑定及各自核验人/审批摘要 → 运维构造限时
  BootstrapManifestV1（无 Token/密码）→ validate/plan 展示两绑定/目录 hash/
  实际 migration head 及 0 点 guard 暂停 → 两独立人核同 manifest hash 签署 →
  有限本地 bootstrap apply 经 account 用例同 UoW 落两 operator/审计/幂等 →
  verify 两人分别 console 强认证、交叉批准/自批拒绝、guard 仍暂停 →
  撤去一次性 bootstrap 写身份/受控材料，保批准摘要与回执。
  **缺真实人或 IdP/MFA 任一项不得伪造 ID 继续**。人员恢复另审，
  不提供公网 bootstrap 或默认口令。」
- `25` §20.2 I2：「**仅首次空平台受审离线建立**，后续人员走原 operations」

## 这个用例拒绝做的四件事

1. **不生成 operator_id**：ID 必须由 manifest 预分配（`25` §20.1「ID 在
   manifest 先固定，断电不重新生成另一套」）。这里没有 ``_new_id("opr")``。
2. **不编造 MFA 证据**：``last_login_at`` 一律留空；批准摘要来自 manifest
   的两人签署，用例只核「签的是不是同一个 hash」，不产生签名。
3. **不做审批替代**：缺任一份批准、或两份批准的 hash 与 manifest 不一致，
   直接拒（``ValidationError``）。不降级成「单人批准即可」。
4. **不覆盖既有身份**：库里已有同 identity 或占用同 operator_id 时，
   报冲突而不是 upsert（人员续期走 ``operator.*`` 双人审批）。

## 为什么「批准人 == 待建操作员」

`25` §24 的顺序是「两人先各自过 IdP/MFA，记录 issuer/subject 精确绑定……
两人核同 manifest hash 签署」——签名的人就是那两个被建立的人。
把批准人扩展成「任意第三方」会让「谁的身份被验证过」与「谁批准的」
脱钩，正是契约要堵的伪造路径。所以这里要求两个集合**相等**
（允许顺序不同），核对失败直接拒绝并说明原因。

外部 IdP 客户端配置、MFA 策略等**一次性材料不在这里**：契约要求
「撤去一次性 bootstrap 写身份/受控材料」，它们不进 manifest、不进库。
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sparkrise.common.contracts.errors import (
    ConflictError,
    ReasonCode,
    ValidationError,
)
from sparkrise.modules.account.api.admin_catalog import (
    PLATFORM_ROLES,
    ROLE_ADMIN,
)
from sparkrise.modules.account.infrastructure.persistence.admin_queries import (
    runtime_guard_state,
)
from sparkrise.modules.account.infrastructure.persistence.audit_repository import (
    ActorType,
    AuditAction,
    AuditReason,
    AuditRepository,
    Decision,
)
from sparkrise.modules.account.infrastructure.persistence.platform_bootstrap_repository import (  # noqa: E501
    BOOTSTRAP_OPERATION,
    BOOTSTRAP_SERVICE_CODE,
    BootstrapIdempotencyRepository,
    PlatformOperatorBootstrapRepository,
    stable_key,
)

if TYPE_CHECKING:
    from contextlib import AbstractAsyncContextManager

    from sqlalchemy.ext.asyncio import AsyncSession

#: 首两位 admin 的人数（`25` §20.2 I2「两个不同 (issuer,subject) 的 active
#: platform_admin」）。**不是「至少两个」**：单人或三人都不满足契约的双人控制。
REQUIRED_OPERATORS = 2

#: 批准份数（`25` §24「两独立人核同 manifest hash 签署」）
REQUIRED_APPROVALS = 2

#: 本阶段名（组成幂等稳定 key：``bootstrap.<stage>.v1``）
BOOTSTRAP_STAGE = "operators"

#: 允许的 operator 状态（`26` DBT-084 的受控枚举）
OPERATOR_STATUS_ACTIVE = "active"


@dataclass(frozen=True)
class OperatorBinding:
    """manifest 里的一条 ``operator_bindings`` 项（owner port 输入）。

    ``oidc_issuer``/``oidc_subject`` 必须是**真实受信 IdP 的核验结果**：
    用例只校验格式与非空，无法也不应「验证它真的是 IdP 发的」。
    """

    operator_id: str
    oidc_issuer: str
    oidc_subject: str
    display_name: str
    role_codes: tuple[str, ...]


@dataclass(frozen=True)
class ApprovalEvidence:
    """一份批准：谁（issuer/subject）在何时签了哪个 manifest hash。"""

    approval_id: str
    approver_issuer: str
    approver_subject: str
    digest: str
    identity_verified_by: str
    verified_via: str


@dataclass(frozen=True)
class BootstrapOperatorRequest:
    """bootstrap I2 的规范意图（**不是**公共 API 请求体）。

    ``manifest_hash`` 是 manifest 的规范化 SHA256（hex）。``request_hash``
    取它的原始 32 字节——同 key 异 hash 才会被判成「阶段意图变了」。
    """

    environment: str
    seed_version: str
    release_id: str
    manifest_hash: str
    bindings: tuple[OperatorBinding, ...]
    approvals: tuple[ApprovalEvidence, ...]
    expires_at: datetime

    @property
    def request_hash(self) -> bytes:
        return bytes.fromhex(self.manifest_hash)

    @property
    def idempotency_key(self) -> str:
        return stable_key(
            environment=self.environment,
            seed_version=self.seed_version,
            owner="account",
            stage=BOOTSTRAP_STAGE,
        )


def _now() -> datetime:
    return datetime.now(UTC)


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _norm_roles(codes: tuple[str, ...]) -> list[str]:
    return sorted({c.strip() for c in codes if c and c.strip()})


class FirstOperatorBootstrapper:
    """``validate→plan→apply→verify`` 的 owner 侧实现（account 域）。

    注入 ``session_factory``（``() -> async context manager``）而不是
    ``AsyncEngine``：真实运行传 ``session_scope(engine)``，单测传 sqlite
    替身（``tests/unit/_sqlite_session.py``）——同一份 SQL 两边都跑。
    """

    def __init__(
        self,
        session_factory: Callable[[], "AbstractAsyncContextManager[AsyncSession]"],
    ) -> None:
        self._session_factory = session_factory
        self._operators = PlatformOperatorBootstrapRepository()
        self._idempotency = BootstrapIdempotencyRepository()
        self._audit = AuditRepository()

    # ------------------------------------------------------------------ 校验

    def _check_request(self, request: BootstrapOperatorRequest) -> None:
        """结构 + 域内不变量。**任何一条不满足都直接拒，不猜**。"""
        if len(request.bindings) != REQUIRED_OPERATORS:
            raise ValidationError(
                message=(
                    f"operator_bindings 必须恰好 {REQUIRED_OPERATORS} 条"
                    f"（首两位 platform_admin，双人控制），实际 {len(request.bindings)} 条"
                ),
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
        ids: set[str] = set()
        identities: set[tuple[str, str]] = set()
        admin_count = 0
        for binding in request.bindings:
            if not binding.operator_id.strip():
                raise ValidationError(
                    message="operator_id 不能为空（ID 必须由 manifest 预分配）",
                    reason=ReasonCode.VALIDATION_FAILED,
                    http_status=422,
                )
            if binding.operator_id in ids:
                raise ValidationError(
                    message=f"operator_id 重复：{binding.operator_id}",
                    reason=ReasonCode.VALIDATION_FAILED,
                    http_status=422,
                )
            ids.add(binding.operator_id)
            identity = (binding.oidc_issuer.strip(), binding.oidc_subject.strip())
            if not all(identity):
                raise ValidationError(
                    message=(
                        f"{binding.operator_id} 缺真实 IdP 身份："
                        "oidc_issuer / oidc_subject 必须是非空的受信 IdP 值"
                        "（不提供就停下来找运维，用例不会生成假 subject）"
                    ),
                    reason=ReasonCode.VALIDATION_FAILED,
                    http_status=422,
                )
            if identity in identities:
                raise ValidationError(
                    message=(
                        f"两个 operator 的 (issuer,subject) 相同：{identity}。"
                        "I2 要求两个不同身份（同一人不能占两个 admin 位）"
                    ),
                    reason=ReasonCode.VALIDATION_FAILED,
                    http_status=422,
                )
            identities.add(identity)
            roles = _norm_roles(binding.role_codes)
            if not roles:
                raise ValidationError(
                    message=f"{binding.operator_id} 的 role_codes 不能为空",
                    reason=ReasonCode.VALIDATION_FAILED,
                    http_status=422,
                )
            unknown = sorted(set(roles) - PLATFORM_ROLES)
            if unknown:
                raise ValidationError(
                    message=(
                        f"{binding.operator_id} 的 role_codes 含未注册平台岗位 "
                        f"{unknown}，只接受 {sorted(PLATFORM_ROLES)}"
                    ),
                    reason=ReasonCode.VALIDATION_FAILED,
                    http_status=422,
                )
            if ROLE_ADMIN in roles:
                admin_count += 1
        if admin_count < REQUIRED_OPERATORS:
            raise ValidationError(
                message=(
                    "两条 operator_bindings 都必须含 platform_admin"
                    "（I2：两个 active platform_admin；否则引导完成后没人能审批）"
                ),
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )

    # 注意（比契约字面更严）：下面的「批准人身份集合 == operator_bindings
    # 身份集合」判定**严于** `25` §24 的字面要求。契约写的是「两位真实独立
    # 人员……两独立人核同 manifest hash 签署」，没明说签名人必须就是被建立的
    # 那两人；本实现要求集合相等，因为把两者脱钩后「谁被验证过」与「谁批准了」
    # 就不再是同两个人，正是契约要堵的伪造路径。
    # 若将来要允许第三方运维批准（例如合规岗代签），**这里是唯一改动点**，
    # 且必须同时补一条「核验人与被批准人交叉留痕」的证据规则。
    # 见台账 UE-bootstrap-21（争议点 3）。
    def _check_approvals(
        self, request: BootstrapOperatorRequest, *, expected_hash: str
    ) -> None:
        """双人批准 + hash 固定（`25` §20.3「apply 要求固定 manifest hash 与批准证据」）。"""
        if not expected_hash or not expected_hash.strip():
            raise ValidationError(
                message=(
                    "apply 必须用 --expect-hash 固定 manifest hash"
                    "（两人签的就是这个值；不给等于没有批准证据的锚点）"
                ),
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
        pinned = expected_hash.strip().lower()
        if pinned != request.manifest_hash.lower():
            raise ValidationError(
                message=(
                    "固定的 hash 与本次 manifest 实际 hash 不一致：\n"
                    f"  --expect-hash {pinned}\n"
                    f"  manifest      {request.manifest_hash.lower()}\n"
                    "manifest 在签署后被改过，或 pin 错了文件——重新走 validate/plan/签署"
                ),
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
        if len(request.approvals) != REQUIRED_APPROVALS:
            raise ValidationError(
                message=(
                    f"必须有 {REQUIRED_APPROVALS} 份独立批准"
                    f"（两位真实独立人员），实际 {len(request.approvals)} 份"
                ),
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
        approver_identities: set[tuple[str, str]] = set()
        approver_ids: set[str] = set()
        for approval in request.approvals:
            if not approval.approval_id.strip():
                raise ValidationError(
                    message="approvals[].approval_id 不能为空",
                    reason=ReasonCode.VALIDATION_FAILED,
                    http_status=422,
                )
            if approval.approval_id in approver_ids:
                raise ValidationError(
                    message=f"approval_id 重复：{approval.approval_id}",
                    reason=ReasonCode.VALIDATION_FAILED,
                    http_status=422,
                )
            approver_ids.add(approval.approval_id)
            identity = (
                approval.approver_issuer.strip(),
                approval.approver_subject.strip(),
            )
            if not all(identity):
                raise ValidationError(
                    message=(
                        f"批准 {approval.approval_id} 缺真实 IdP 身份"
                        "（approver_issuer/approver_subject 必须由运维填写，"
                        "用例不生成假值）"
                    ),
                    reason=ReasonCode.VALIDATION_FAILED,
                    http_status=422,
                )
            if identity in approver_identities:
                raise ValidationError(
                    message=(
                        f"批准人身份重复：{identity}。"
                        "同一人签两次不构成双人批准"
                    ),
                    reason=ReasonCode.VALIDATION_FAILED,
                    http_status=422,
                )
            approver_identities.add(identity)
            digest = (approval.digest or "").strip().lower()
            if digest != request.manifest_hash.lower():
                raise ValidationError(
                    message=(
                        f"批准 {approval.approval_id} 签的 hash 不是本次 manifest：\n"
                        f"  签署 {digest or '（空）'}\n"
                        f"  manifest {request.manifest_hash.lower()}\n"
                        "两人必须核同一份 manifest；hash 不同说明有人签了旧版本"
                    ),
                    reason=ReasonCode.VALIDATION_FAILED,
                    http_status=422,
                )

        binding_identities = {
            (b.oidc_issuer.strip(), b.oidc_subject.strip()) for b in request.bindings
        }
        if approver_identities != binding_identities:
            raise ValidationError(
                message=(
                    "批准人身份与 operator_bindings 不一致：\n"
                    f"  批准  {sorted(approver_identities)}\n"
                    f"  绑定  {sorted(binding_identities)}\n"
                    "`25` §24 要求「两人先各自过 IdP/MFA 再核同一 manifest hash 签署」，"
                    "即签名人必须就是被验证身份并建立的那两个人；"
                    "换成第三方批准会把「谁被验证过」与「谁批准了」脱钩"
                ),
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )

    # -------------------------------------------------------------------- plan

    async def plan(self, request: BootstrapOperatorRequest) -> dict[str, Any]:
        """差异预览（**只读**，不写任何表）。"""
        self._check_request(request)
        expired = _as_utc(request.expires_at) <= _now()

        async with self._session_factory() as session:
            existing = await self._operators.list_operators(session)
            by_id = {row["operator_id"]: row for row in existing}
            actions: list[dict[str, Any]] = []
            conflicts: list[str] = []
            for binding in request.bindings:
                row = by_id.get(binding.operator_id)
                identity_row = await self._operators.find_by_identity(
                    session,
                    issuer=binding.oidc_issuer,
                    subject=binding.oidc_subject,
                )
                if row is None and identity_row is None:
                    action = "create"
                    detail = "库里没有该 ID 也没有该身份"
                elif row is not None and (
                    row["oidc_issuer"] == binding.oidc_issuer
                    and row["oidc_subject"] == binding.oidc_subject
                ):
                    action = "already_present"
                    detail = "同 ID 同身份已在库（本次 no-op）"
                elif identity_row is not None:
                    action = "conflict"
                    detail = (
                        "该 (issuer,subject) 已绑定到另一个 operator_id："
                        f"{identity_row['operator_id']}"
                    )
                    conflicts.append(detail)
                else:
                    action = "conflict"
                    detail = (
                        f"operator_id 已被另一身份占用："
                        f"{row['oidc_issuer']} / {row['oidc_subject']}"
                    )
                    conflicts.append(detail)
                actions.append(
                    {
                        "operator_id": binding.operator_id,
                        "oidc_issuer": binding.oidc_issuer,
                        "oidc_subject": binding.oidc_subject,
                        "display_name": binding.display_name,
                        "role_codes": _norm_roles(binding.role_codes),
                        "action": action,
                        "detail": detail,
                    }
                )

            idem = await self._idempotency.lookup(
                session,
                operation=BOOTSTRAP_OPERATION,
                raw_key=request.idempotency_key,
                request_hash=request.request_hash,
            )
            guard = await runtime_guard_state(session)

        return {
            "stage": "plan",
            "manifest_hash": request.manifest_hash.lower(),
            "environment": request.environment,
            "seed_version": request.seed_version,
            "release_id": request.release_id,
            "expires_at": _as_utc(request.expires_at).isoformat(),
            "expired": expired,
            "approvals": [
                {
                    "approval_id": a.approval_id,
                    "approver_issuer": a.approver_issuer,
                    "approver_subject": a.approver_subject,
                    "signed_hash": a.digest.lower(),
                    "identity_verified_by": a.identity_verified_by,
                    "verified_via": a.verified_via,
                }
                for a in request.approvals
            ],
            "existing_operator_count": len(existing),
            "existing_operator_ids": [row["operator_id"] for row in existing],
            "bindings": actions,
            "conflicts": conflicts,
            "idempotency": idem["state"],
            "guard": _guard_view(guard),
            "would_write": sum(1 for a in actions if a["action"] == "create"),
        }

    # ------------------------------------------------------------------- apply

    async def apply(
        self, request: BootstrapOperatorRequest, *, expected_hash: str
    ) -> dict[str, Any]:
        """写入两个 operator + 审计 + 幂等回执（**同一 UoW**）。

        ``25` §20.2 I1「初始… ``source_operation_id`` 初始化分支可 null，
        ``created_by_actor_type=service`` 和固定 bootstrap 身份，
        ``security_audit`` 记录 manifest hash/两人证明」——operator 表没有
        ``created_by_*`` 列，故「固定 bootstrap 身份」在这里体现为
        **审计行的 actor_type=service / actor_id=ops-bootstrap**，
        以及幂等行的 ``caller_service``。
        """
        self._check_request(request)
        self._check_approvals(request, expected_hash=expected_hash)
        if _as_utc(request.expires_at) <= _now():
            raise ConflictError(
                message=(
                    f"manifest 已过期（expires_at={_as_utc(request.expires_at).isoformat()}）。"
                    "限时 manifest 过期即失效，重新走 validate/plan/双人签署"
                ),
                reason=ReasonCode.OPERATION_CHANGED,
                http_status=409,
            )

        trace_id = secrets.token_hex(16)
        created: list[dict[str, Any]] = []
        response: dict[str, Any] = {}

        async with self._session_factory() as session:
            idem = await self._idempotency.begin(
                session,
                operation=BOOTSTRAP_OPERATION,
                raw_key=request.idempotency_key,
                request_hash=request.request_hash,
            )
            if idem["state"] == "replay":
                await session.rollback()
                return {
                    "stage": "apply",
                    "result": "replayed",
                    "manifest_hash": request.manifest_hash.lower(),
                    "idempotency_key": request.idempotency_key,
                    "previous_response": idem.get("response") or {},
                    "note": "同 key 同 hash 已成功执行过——本次 no-op 回原回执（`25` §20.1）",
                }
            if idem["state"] == "mismatch":
                await session.rollback()
                raise ConflictError(
                    message=(
                        f"同一 bootstrap 阶段（{request.idempotency_key}）已用另一个 "
                        "manifest hash 执行过。同 key 异 hash 按 `25` §20.1 拒绝（409）："
                        "不 silent upsert。请人工核对库内现状后另行审批"
                    ),
                    reason=ReasonCode.IDEMPOTENCY_KEY_HASH_MISMATCH,
                    http_status=409,
                )
            if idem["state"] == "in_flight":
                await session.rollback()
                raise ConflictError(
                    message=(
                        "同一 bootstrap 阶段已有未完成的占位（in_progress）。"
                        "另一个 apply 正在执行，或上次进程被强杀——先确认库内 "
                        "account_platform_operator 现状再决定，不要盲目重跑"
                    ),
                    reason=ReasonCode.REVISION_CONFLICT,
                    http_status=409,
                )

            try:
                now = _now()
                for binding in request.bindings:
                    row = await self._operators.get(
                        session, operator_id=binding.operator_id
                    )
                    if row is not None:
                        if (
                            row["oidc_issuer"] != binding.oidc_issuer
                            or row["oidc_subject"] != binding.oidc_subject
                        ):
                            raise ConflictError(
                                message=(
                                    f"operator_id {binding.operator_id} 已被另一身份占用"
                                    f"（{row['oidc_issuer']} / {row['oidc_subject']}）；"
                                    "bootstrap 不覆盖既有身份"
                                ),
                                reason=ReasonCode.UNIQUE_CONFLICT,
                                http_status=409,
                            )
                        created.append(
                            {
                                "operator_id": binding.operator_id,
                                "created": False,
                                "note": "同 ID 同身份已存在，本次 no-op",
                            }
                        )
                        continue
                    other = await self._operators.find_by_identity(
                        session,
                        issuer=binding.oidc_issuer,
                        subject=binding.oidc_subject,
                    )
                    if other is not None:
                        raise ConflictError(
                            message=(
                                f"(issuer,subject)=({binding.oidc_issuer},"
                                f"{binding.oidc_subject}) 已绑定到 "
                                f"{other['operator_id']}；同一身份不能有第二个 operator_id"
                            ),
                            reason=ReasonCode.UNIQUE_CONFLICT,
                            http_status=409,
                        )

                    await self._operators.insert_operator(
                        session,
                        operator_id=binding.operator_id,
                        issuer=binding.oidc_issuer,
                        subject=binding.oidc_subject,
                        display_name=binding.display_name,
                        role_codes=_norm_roles(binding.role_codes),
                    )
                    await self._audit.record(
                        session,
                        action=AuditAction.PLATFORM_OPERATOR_BOOTSTRAPPED,
                        decision=Decision.ALLOW,
                        reason_code=AuditReason.BOOTSTRAP_MANIFEST_APPROVED,
                        trace_id=trace_id,
                        tenant_id=None,
                        actor_type=ActorType.SERVICE,
                        actor_id=BOOTSTRAP_SERVICE_CODE,
                        target_type="platform_operator",
                        target_id=binding.operator_id,
                        metadata={
                            "realm": "platform_admin",
                            "role_code": _norm_roles(binding.role_codes)[0],
                            "idempotency_key_present": True,
                        },
                        evidence={
                            "manifest_hash": request.manifest_hash.lower(),
                            "release_id": request.release_id,
                            "seed_version": request.seed_version,
                            "approval_digests": [
                                a.digest.lower() for a in request.approvals
                            ],
                            "approval_ids": [a.approval_id for a in request.approvals],
                            "oidc_subject_hash": hashlib.sha256(
                                binding.oidc_subject.encode("utf-8")
                            ).hexdigest()[:32],
                        },
                        command_id=request.idempotency_key,
                    )
                    created.append(
                        {"operator_id": binding.operator_id, "created": True}
                    )

                response = {
                    "stage": "apply",
                    "result": "applied",
                    "manifest_hash": request.manifest_hash.lower(),
                    "idempotency_key": request.idempotency_key,
                    "trace_id": trace_id,
                    "operators": created,
                    "created_count": sum(1 for c in created if c["created"]),
                    "applied_at": now.isoformat(),
                }
                await self._idempotency.commit(
                    session, record_id=idem["record_id"], response=response
                )
                await session.commit()
            except Exception:
                # 同一 UoW 整体回滚：占位、operator 行、审计行一起消失。
                # 不写 failed 占位——那会让下一次同 key 被判成 in_flight。
                await session.rollback()
                raise

        return response

    # ------------------------------------------------------------------ verify

    async def verify(self, request: BootstrapOperatorRequest) -> dict[str, Any]:
        """核对落库结果 + guard 仍暂停（`25` §24 的 verify 段）。

        **不写任何表**：verify 只出证据，不改状态。console 强认证、交叉批准/
        自批拒绝那两步要人在真实 console 上做，CLI 不能代替
        （否则就是「假标 passed」）。
        """
        self._check_request(request)
        checks: list[dict[str, Any]] = []
        warnings: list[str] = []

        async with self._session_factory() as session:
            rows = await self._operators.list_operators(session)
            by_id = {row["operator_id"]: row for row in rows}
            for binding in request.bindings:
                row = by_id.get(binding.operator_id)
                if row is None:
                    checks.append(
                        _check(
                            f"operator {binding.operator_id} 已落库",
                            False,
                            "库里没有这一行",
                        )
                    )
                    continue
                checks.append(
                    _check(f"operator {binding.operator_id} 已落库", True, None)
                )
                checks.append(
                    _check(
                        f"operator {binding.operator_id} 身份绑定精确",
                        row["oidc_issuer"] == binding.oidc_issuer
                        and row["oidc_subject"] == binding.oidc_subject,
                        f"库内 {row['oidc_issuer']} / {row['oidc_subject']}",
                    )
                )
                checks.append(
                    _check(
                        f"operator {binding.operator_id} 状态 active",
                        row["status"] == OPERATOR_STATUS_ACTIVE,
                        f"库内 status={row['status']}",
                    )
                )
                checks.append(
                    _check(
                        f"operator {binding.operator_id} 含 platform_admin",
                        ROLE_ADMIN in (row["role_codes"] or []),
                        f"库内 role_codes={row['role_codes']}",
                    )
                )
                checks.append(
                    _check(
                        f"operator {binding.operator_id} permission_version=1",
                        int(row["permission_version"]) == 1,
                        f"库内 {row['permission_version']}",
                    )
                )

            identities = [
                (r["oidc_issuer"], r["oidc_subject"])
                for r in rows
            ]
            checks.append(
                _check(
                    "两个 operator 的 (issuer,subject) 互不相同",
                    len(identities) == len(set(identities)),
                    None,
                )
            )
            checks.append(
                _check(
                    "库里恰好两个 platform_admin 级的 operator",
                    len(rows) == REQUIRED_OPERATORS,
                    f"库内共 {len(rows)} 个 operator；多出来的需人工核对来源",
                )
            )

            guard = await runtime_guard_state(session)

        guard_view = _guard_view(guard)
        if guard is None:
            warnings.append(
                "CFG-031（account.runtime_guard）尚未配置。按 `25` §20.2 I1"
                "「缺配置仍关闭」，系统默认为停止态；但正式放流前必须由受审"
                "配置发布建立 guard（pause_new_work/pause_new_external_effects=true）。"
            )
            guard_ok = True
        else:
            guard_ok = bool(guard["pause_new_work"]) and bool(
                guard["pause_new_external_effects"]
            )
        checks.append(
            _check(
                "guard 仍暂停（pause_new_work 且 pause_new_external_effects）",
                guard_ok,
                None if guard is None else (
                    f"guard v{guard['version_no']}: "
                    f"pause_new_work={guard['pause_new_work']}, "
                    f"pause_new_external_effects={guard['pause_new_external_effects']}"
                ),
            )
        )

        warnings.append(
            "verify 只核对库内证据。下列两步必须在真实 console 人工完成并留证："
            "① 两人分别 OIDC+MFA 强认证登录；② 交叉批准成功、自批被拒。"
            "CLI 不能代替这两步，也不能把结果标成 passed。"
        )

        return {
            "stage": "verify",
            "manifest_hash": request.manifest_hash.lower(),
            "checks": checks,
            "failed": [c for c in checks if not c["ok"]],
            "ok": all(c["ok"] for c in checks),
            "guard": guard_view,
            "warnings": warnings,
        }


def _check(name: str, ok: bool, detail: str | None) -> dict[str, Any]:
    return {"check": name, "ok": bool(ok), "detail": detail}


def _guard_view(guard: dict[str, Any] | None) -> dict[str, Any]:
    if guard is None:
        return {
            "configured": False,
            "pause_new_work": True,
            "pause_new_external_effects": True,
            "note": "未配置 → 按契约默认为关闭（fail-closed），但需正式发布 guard",
        }
    return {
        "configured": True,
        "version_no": guard["version_no"],
        "pause_new_work": bool(guard["pause_new_work"]),
        "pause_new_external_effects": bool(guard["pause_new_external_effects"]),
        "blocked_action_count": guard["blocked_action_count"],
    }


__all__ = [
    "ApprovalEvidence",
    "BootstrapOperatorRequest",
    "FirstOperatorBootstrapper",
    "OperatorBinding",
    "REQUIRED_APPROVALS",
    "REQUIRED_OPERATORS",
]
