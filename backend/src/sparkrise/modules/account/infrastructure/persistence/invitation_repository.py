"""客户邀请签发与领取（`account_customer_invitation`）。

依据：
- `26` DBT-086：邀请表结构（``token_hash BINARY(32)``、``status``、``expires_at``）
- `27` §5：「compte_invitation 仅存一次性 token hash、期限（默认 72 小时）、
  绑定登录名或既有 account、拟授角色/资源与操作者证据；领取时重验
  当前邀请人授权/租户状态/资源范围」
- `27` §5：「已有账号必须登录且匹配邀请对象，不出链接把他人账号自动绑入团队；
  新账号在领取事务设置口令并创建成员关系。领取幂等，一次使用/撤销/过期后不可复用」

## 五个必须的设计点

1. **token 只存 hash**（``BINARY(32)``）—— 库泄露也无法用邀请链接
2. **一次性**：``status`` 从 ``pending`` → ``accepted``，原子 CAS
3. **领取时重验**：邀请人权限、租户状态、资源范围都要**重新查**，不信签发时的快照
4. **已有账号必须登录**：不能凭链接把别人的账号绑进团队
5. **幂等**：重复领取返回同一结果，不重复建成员关系
"""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import text

from sparkrise.common.db import ensure_utc, to_db_naive
from sparkrise.common.contracts.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.observability.logging import get_logger, log_extra

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


log = get_logger("account.invitation")

#: 默认有效期 72 小时（`27` §5）
DEFAULT_TTL = timedelta(hours=72)

#: token 随机字节（32 字节 = 256 位，与 session token 同级）
TOKEN_BYTES = 32


class InvitationStatus(StrEnum):
    """``status`` 允许值。

    文档未列举具体枚举值，按语义取。**若与 DB 约束不符以 DB 为准**。
    """

    PENDING = "pending"
    ACCEPTED = "accepted"
    REVOKED = "revoked"
    EXPIRED = "expired"


def _hash_token_bytes(token: str) -> bytes:
    """token → 32 字节 SHA256（对应 ``BINARY(32)`` 列）。"""
    return hashlib.sha256(token.encode("utf-8")).digest()


@dataclass
class InvitationRow:
    """邀请行（读取用）。"""

    invitation_id: str
    tenant_id: str
    invitee_account_id: str | None
    invitee_login_name: str
    role_code: str
    scope_grants: dict
    status: str
    expires_at: datetime
    accepted_account_id: str | None
    accepted_membership_id: str | None
    revision: int


@dataclass
class IssuedInvitation:
    """签发结果。``token`` **只在此处出现一次**。"""

    invitation_id: str
    token: str
    expires_at: datetime


class InvitationRepository:
    """邀请的读写。**只碰 account_ 表**。"""

    # ---------------- 签发 ----------------

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        invitee_login_name: str,
        role_code: str,
        scope_grants: dict,
        invited_by_account_id: str | None = None,
        invited_by_operator_id: str | None = None,
        created_by_service: str | None = None,
        ttl: timedelta = DEFAULT_TTL,
    ) -> IssuedInvitation:
        """创建邀请。返回**明文 token**（调用方负责投递，不落库）。"""
        # 邀请人必须是二者之一（`26`：created_by_account_id / created_by_operator_id / service）
        if not any((invited_by_account_id, invited_by_operator_id, created_by_service)):
            raise ValidationError(
                message="必须指定邀请人或受控服务身份",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        token = secrets.token_urlsafe(TOKEN_BYTES)
        now = datetime.now(UTC)
        expires = now + ttl
        inv_id = "inv_" + secrets.token_hex(12)

        await session.execute(
            text(
                """
                INSERT INTO account_customer_invitation (
                    invitation_id, tenant_id, invitee_account_id,
                    invitee_login_name, role_code, scope_grants,
                    token_hash, status, expires_at,
                    created_by_account_id, created_by_operator_id,
                    accepted_account_id, accepted_membership_id, accepted_at,
                    created_at, updated_at, revision, created_by_service
                ) VALUES (
                    :iid, :tid, NULL,
                    :login, :role, CAST(:grants AS JSON),
                    :thash, :status, :exp,
                    :by_acc, :by_op,
                    NULL, NULL, NULL,
                    :now, :now, 1, :svc
                )
                """
            ),
            {
                "iid": inv_id,
                "tid": tenant_id,
                "login": invitee_login_name.casefold(),
                "role": role_code,
                "grants": json.dumps(scope_grants, ensure_ascii=False),
                "thash": _hash_token_bytes(token),
                "status": InvitationStatus.PENDING.value,
                "exp": to_db_naive(expires),
                "by_acc": invited_by_account_id,
                "by_op": invited_by_operator_id,
                "svc": created_by_service,
                "now": now,
            },
        )
        log.info(
            "邀请已创建",
            extra=log_extra(event_name="invitation.created"),
        )
        return IssuedInvitation(invitation_id=inv_id, token=token, expires_at=expires)

    # ---------------- 读取 ----------------

    async def get_by_token(
        self, session: AsyncSession, token: str
    ) -> InvitationRow | None:
        """按 token 查（**用 hash 查，不存明文**）。"""
        if not token:
            return None
        row = (
            await session.execute(
                text(
                    """
                    SELECT invitation_id, tenant_id, invitee_account_id,
                           invitee_login_name, role_code, scope_grants,
                           status, expires_at, accepted_account_id,
                           accepted_membership_id, revision
                      FROM account_customer_invitation
                     WHERE token_hash = :th
                     LIMIT 1
                    """
                ),
                # pymysql 需要 bytes；SQLAlchemy 会按列类型传
                {"th": _hash_token_bytes(token)},
            )
        ).mappings().first()
        return _row_to_invitation(row) if row else None

    async def list_page(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        limit: int,
        after: tuple[datetime, str] | None = None,
    ) -> list[dict]:
        """本租户邀请列表（`AC-16` GET）。

        **不返回 ``token_hash`` / 原 token**：`AC-16` 原文
        「一次返回邀请链接，后续查询无原token」。这里连 hash 都不出——
        它没有展示价值，只会让人误以为可以反推。
        """
        where = " WHERE tenant_id = :t"
        params: dict[str, object] = {"t": tenant_id, "lim": limit}
        if after is not None:
            where += (
                " AND (created_at < :after_t"
                " OR (created_at = :after_t AND invitation_id < :after_i))"
            )
            params["after_t"] = to_db_naive(after[0])
            params["after_i"] = after[1]
        rows = (
            await session.execute(
                text(
                    "SELECT invitation_id, tenant_id, invitee_account_id,"
                    " invitee_login_name, role_code, scope_grants, status,"
                    " expires_at, accepted_account_id, accepted_membership_id,"
                    " accepted_at, revision, created_at"
                    "  FROM account_customer_invitation" + where +
                    " ORDER BY created_at DESC, invitation_id DESC"
                    " LIMIT :lim"
                ),
                params,
            )
        ).mappings().all()
        return [_invitation_projection(r) for r in rows]

    async def get(
        self, session: AsyncSession, *, tenant_id: str, invitation_id: str
    ) -> dict | None:
        """单条邀请（`AC-16`，**不含 token**）。"""
        row = (
            await session.execute(
                text(
                    "SELECT invitation_id, tenant_id, invitee_account_id,"
                    " invitee_login_name, role_code, scope_grants, status,"
                    " expires_at, accepted_account_id, accepted_membership_id,"
                    " accepted_at, revision, created_at"
                    "  FROM account_customer_invitation"
                    " WHERE tenant_id = :t AND invitation_id = :i"
                    " LIMIT 1"
                ),
                {"t": tenant_id, "i": invitation_id},
            )
        ).mappings().first()
        return _invitation_projection(row) if row else None

    async def find_pending_by_login(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        invitee_login_name: str,
        role_code: str,
    ) -> dict | None:
        """同一 (租户, 登录名, 角色) 的**未领取**邀请。

        `AC-16` POST 的幂等键：重复提交不该签发第二张链接——两张都有效
        意味着「撤销了其中一张」并不能真的让那个人进不来。
        """
        row = (
            await session.execute(
                text(
                    "SELECT invitation_id, tenant_id, invitee_account_id,"
                    " invitee_login_name, role_code, scope_grants, status,"
                    " expires_at, accepted_account_id, accepted_membership_id,"
                    " accepted_at, revision, created_at"
                    "  FROM account_customer_invitation"
                    " WHERE tenant_id = :t AND invitee_login_name = :login"
                    "   AND role_code = :role AND status = :pending"
                    " ORDER BY created_at DESC LIMIT 1"
                ),
                {
                    "t": tenant_id,
                    "login": invitee_login_name.casefold(),
                    "role": role_code,
                    "pending": InvitationStatus.PENDING.value,
                },
            )
        ).mappings().first()
        return _invitation_projection(row) if row else None

    # ---------------- 消费 ----------------

    async def consume(
        self,
        session: AsyncSession,
        *,
        invitation_id: str,
        expected_revision: int,
        accepted_account_id: str,
        accepted_membership_id: str,
    ) -> bool:
        """原子标记为已领取（**CAS**）。

        返回 ``True`` 表示本次调用成功占用；``False`` 表示别人已抢先。
        调用方必须据此决定是继续建成员关系还是回滚。
        """
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE account_customer_invitation
                   SET status = :accepted,
                       accepted_account_id = :acc,
                       accepted_membership_id = :mem,
                       accepted_at = :now,
                       updated_at = :now,
                       revision = revision + 1
                 WHERE invitation_id = :iid
                   AND revision = :rev
                   AND status = :pending
                """
            ),
            {
                "iid": invitation_id,
                "rev": expected_revision,
                "pending": InvitationStatus.PENDING.value,
                "accepted": InvitationStatus.ACCEPTED.value,
                "acc": accepted_account_id,
                "mem": accepted_membership_id,
                "now": now,
            },
        )
        return (result.rowcount or 0) == 1

    async def revoke(
        self, session: AsyncSession, *, invitation_id: str, expected_revision: int
    ) -> bool:
        """撤销未领取的邀请（CAS）。"""
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE account_customer_invitation
                   SET status = :revoked, updated_at = :now, revision = revision + 1
                 WHERE invitation_id = :iid AND revision = :rev AND status = :pending
                """
            ),
            {
                "iid": invitation_id,
                "rev": expected_revision,
                "revoked": InvitationStatus.REVOKED.value,
                "pending": InvitationStatus.PENDING.value,
                "now": now,
            },
        )
        return (result.rowcount or 0) == 1

    # ---------------- 成员关系 ----------------

    async def create_membership(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        account_id: str,
        role_code: str,
    ) -> str:
        """创建成员关系。返回 ``membership_id``。

        **不重复创建**：若已有同租户同账号的 active 成员关系，直接返回其 id。
        """
        existing = (
            await session.execute(
                text(
                    """
                    SELECT membership_id FROM account_membership
                     WHERE tenant_id = :tid AND account_id = :aid AND status = 'active'
                     LIMIT 1
                    """
                ),
                {"tid": tenant_id, "aid": account_id},
            )
        ).scalar()
        if existing:
            return str(existing)

        mid = "mem_" + secrets.token_hex(12)
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO account_membership (
                    membership_id, tenant_id, account_id, role_code, status,
                    permission_version, created_at, updated_at, revision
                ) VALUES (
                    :mid, :tid, :aid, :role, 'active',
                    1, :now, :now, 1
                )
                """
            ),
            {
                "mid": mid,
                "tid": tenant_id,
                "aid": account_id,
                "role": role_code,
                "now": now,
            },
        )
        return mid


def _invitation_projection(row) -> dict:  # type: ignore[no-untyped-def]
    """行 → 安全投影（`AC-16`：**不含 token / token_hash**）。"""
    grants = row["scope_grants"]
    if isinstance(grants, (str, bytes)):
        try:
            grants = json.loads(grants)
        except Exception:  # noqa: BLE001
            grants = {}
    return {
        "invitation_id": str(row["invitation_id"]),
        "tenant_id": str(row["tenant_id"]),
        "invitee_account_id": row["invitee_account_id"],
        "invitee_login_name": row["invitee_login_name"],
        "role_code": str(row["role_code"]),
        "scope_grants": grants or {},
        "status": str(row["status"]),
        "expires_at": ensure_utc(row["expires_at"]),
        "accepted_account_id": row["accepted_account_id"],
        "accepted_membership_id": row["accepted_membership_id"],
        "accepted_at": ensure_utc(row.get("accepted_at"))
        if row.get("accepted_at") is not None
        else None,
        "revision": int(row["revision"]),
        "created_at": ensure_utc(row.get("created_at")),
    }


def _row_to_invitation(row) -> InvitationRow:  # type: ignore[no-untyped-def]
    grants = row["scope_grants"]
    if isinstance(grants, (str, bytes)):
        try:
            grants = json.loads(grants)
        except Exception:  # noqa: BLE001
            grants = {}
    return InvitationRow(
        invitation_id=row["invitation_id"],
        tenant_id=row["tenant_id"],
        invitee_account_id=row["invitee_account_id"],
        invitee_login_name=row["invitee_login_name"],
        role_code=row["role_code"],
        scope_grants=grants or {},
        status=row["status"],
        expires_at=row["expires_at"],
        accepted_account_id=row["accepted_account_id"],
        accepted_membership_id=row["accepted_membership_id"],
        revision=row["revision"],
    )


# ---------------------------------------------------------------------------
# 领取用例（应用层）
# ---------------------------------------------------------------------------


class AcceptOutcome(StrEnum):
    """领取结果。"""

    ACCEPTED = "accepted"
    ALREADY_ACCEPTED = "already_accepted"


async def accept_invitation(
    session: AsyncSession,
    *,
    token: str,
    authenticated_account,
    repo: InvitationRepository,
    recheck_inviter_allowed=None,
) -> tuple[AcceptOutcome, str]:
    """领取邀请。

    ``authenticated_account``：**已认证的账号**（`27` §5：已有账号必须登录）。
    ``recheck_inviter_allowed``：重验回调，默认用
    :func:`recheck_inviter_authorization`（检查租户状态 + 邀请人仍有
    ``account_manage`` 能力）。测试可注入替身。

    返回 ``(结果, membership_id)``。

    失败情形：
    - token 不存在 → 404
    - 已过期 → 400（并顺手标 expired）
    - 已被他人领取 → 409
    - 已撤销 → 403
    - 账号名不匹配 → 403（**不能凭链接把别人账号绑进团队**）
    - 邀请人已失权 → 403（重验失败）
    """
    row = await repo.get_by_token(session, token)
    if row is None:
        raise NotFoundError(message="邀请不存在")

    # 已领取：幂等返回（同一账号才允许）
    if row.status == InvitationStatus.ACCEPTED.value:
        if row.accepted_account_id != authenticated_account.account_id:
            raise ConflictError(message="邀请已被其他人领取")
        return AcceptOutcome.ALREADY_ACCEPTED, row.accepted_membership_id or ""

    if row.status == InvitationStatus.REVOKED.value:
        raise ForbiddenError(message="邀请已撤销", reason=ReasonCode.AUTH_SCOPE_MISSING)

    # MySQL 读回的 DATETIME 是 naive；补 UTC 再比较（26 §2.1：库里一律 UTC）
    now = datetime.now(UTC)
    expires = ensure_utc(row.expires_at)
    if expires is not None and expires <= now:
        # 标为 expired（顺带清理，但不阻断返回）
        await session.execute(
            text(
                """
                UPDATE account_customer_invitation
                   SET status = :expired, updated_at = :now, revision = revision + 1
                 WHERE invitation_id = :iid AND status = :pending
                """
            ),
            {
                "iid": row.invitation_id,
                "expired": InvitationStatus.EXPIRED.value,
                "pending": InvitationStatus.PENDING.value,
                "now": now,
            },
        )
        raise ValidationError(message="邀请已过期", reason=ReasonCode.VALIDATION_FAILED)

    # 邀请对象必须与当前登录账号匹配（防"链接绑他人账号"）
    if authenticated_account.account_name.casefold() != row.invitee_login_name:
        raise ForbiddenError(
            message="该邀请不属于当前账号",
            reason=ReasonCode.AUTH_SCOPE_MISSING,
        )

    # 重验邀请人当前授权（不信签发时快照）
    checker = recheck_inviter_allowed or recheck_inviter_authorization
    if not await checker(session, row):
        raise ForbiddenError(
            message="邀请人已无授权", reason=ReasonCode.AUTH_SCOPE_MISSING
        )

    # 抢占（CAS）
    # 先建成员关系，再 CAS 邀请——若 CAS 失败则整体回滚
    membership_id = await repo.create_membership(
        session,
        tenant_id=row.tenant_id,
        account_id=authenticated_account.account_id,
        role_code=row.role_code,
    )
    ok = await repo.consume(
        session,
        invitation_id=row.invitation_id,
        expected_revision=row.revision,
        accepted_account_id=authenticated_account.account_id,
        accepted_membership_id=membership_id,
    )
    if not ok:
        # 并发：别人抢先了。抛错让上层回滚（成员关系不会留下）
        raise ConflictError(message="邀请正在被处理，请重试")

    log.info(
        "邀请已领取",
        extra=log_extra(event_name="invitation.accepted"),
    )
    return AcceptOutcome.ACCEPTED, membership_id


async def recheck_inviter_authorization(
    session: AsyncSession, row: InvitationRow
) -> bool:
    """重验邀请人与租户状态（`27` §5：「领取时重验当前邀请人授权/租户状态」）。

    **不信签发时的快照**——签发到领取可能隔了 72 小时，
    期间邀请人可能被降级、租户可能被停用。

    校验项：
    1. 租户仍 ``active``
    2. 若邀请人账号仍在（``created_by_account_id`` 非空），
       其 membership 仍 ``active`` 且角色仍允许管理成员
    3. 平台操作员发起的邀请（``created_by_operator_id`` 非空）跳过 2

    返回 ``False`` 表示不复核通过，调用方应拒绝领取。
    """
    # ---- 1. 租户必须 active ----
    tenant_status = (
        await session.execute(
            text(
                "SELECT status FROM account_tenant WHERE tenant_id = :tid LIMIT 1"
            ),
            {"tid": row.tenant_id},
        )
    ).scalar()
    if tenant_status != "active":
        log.warning(
            "邀请所在租户不可用",
            extra=log_extra(
                event_name="invitation.recheck.tenant_inactive",
                error_type="tenant_not_active",
            ),
        )
        return False

    # 平台操作员发起：不检查租户内邀请人
    inviter = (
        await session.execute(
            text(
                "SELECT created_by_account_id, created_by_operator_id,"
                " created_by_service"
                "  FROM account_customer_invitation WHERE invitation_id = :iid"
            ),
            {"iid": row.invitation_id},
        )
    ).mappings().first()
    if inviter is None:
        return False
    if inviter["created_by_operator_id"]:
        return True
    if inviter["created_by_service"]:
        # 受控离线首租户初始化服务签发（`26` DBT-086 注释：``created_by_service``
        # 「仅受控离线首租户初始化服务；不能由公共API自报」）。
        # 它的「邀请人授权」不来自租户内成员关系——那时租户里还没有成员——
        # 而来自部署阶段的受审 manifest（`25` §20.2 I5）。
        # 不认这一条，首管理员邀请就**永远领不了**：租户里没人、也没有
        # 平台 operator，于是「全新部署 → 第一个管理员」这条路直接断掉。
        #
        # 仍然保留其余校验：租户必须 active（上面已查）、
        # 领取账号名必须与邀请对象一致（下面调用方已查）。
        return True
    by_account = inviter["created_by_account_id"]
    if not by_account:
        # 三方都没有？create() 已拒这种情形，这里保守拒绝
        return False

    # ---- 2. 邀请人 membership 仍 active ----
    membership = (
        await session.execute(
            text(
                """
                SELECT role_code, status FROM account_membership
                 WHERE tenant_id = :tid AND account_id = :aid LIMIT 1
                """
            ),
            {"tid": row.tenant_id, "aid": by_account},
        )
    ).mappings().first()
    if membership is None or membership["status"] != "active":
        log.warning(
            "邀请人已不在租户内",
            extra=log_extra(
                event_name="invitation.recheck.inviter_gone",
                error_type="inviter_not_member",
            ),
        )
        return False

    # ---- 3. 邀请人角色仍具备成员管理能力（account_manage）----
    has_cap = (
        await session.execute(
            text(
                """
                SELECT 1 FROM account_role_capability
                 WHERE tenant_id = :tid AND role = :role
                   AND capability = :cap AND allowed = 1
                 LIMIT 1
                """
            ),
            {
                "tid": row.tenant_id,
                "role": membership["role_code"],
                "cap": "account_manage",
            },
        )
    ).first()
    if has_cap is None:
        log.warning(
            "邀请人已失成员管理能力",
            extra=log_extra(
                event_name="invitation.recheck.capability_lost",
                error_type="capability_missing",
            ),
        )
        return False

    return True
