"""首个平台操作员的离线 bootstrap 持久化（`25` §20.2 **I2 account人员根**）。

依据：

- `25` §20.2 I2：「两个不同 ``(issuer,subject)`` 的 active platform_admin 及
  ``permission_version=1``，来自真正受信 IdP 核验」「无默认用户名/口令/假 subject，
  不从客户 admin 推断；**仅首次空平台受审离线建立**，后续人员走原 operations」
- `25` §20.1：「每 owner 用本模块 migration/seed 最小身份，只本模块 sparkrise
  前缀表；幂等范围 platform 或目标 tenant、``operation=bootstrap.<stage>.v1``、
  稳定 key 绑定 environment/seed_version/owner/stage，``request_hash`` 覆盖该阶段
  完整规范意图。相同 key/hash 核对现态后 no-op 回原已存 response_ref；
  相同 key 异 hash 拒 409」
- `25` §20.3：「拟交付 ``backend/tools/bootstrap/``（**只入口/manifest 验证和
  owner ports，不能放跨域 ORM**）以及各 ``modules/{owner}/application/commands/
  bootstrap_*`` 用例」

## 为什么这一段 SQL 落在 account 而不是 ``tools/bootstrap/``

契约把「跨域 ORM」明确排除在工具目录之外：工具只做 manifest 解析与端口调用。
``account_platform_operator`` 是 account 的表，读写它的 SQL 只能待在
account 的 ``infrastructure/persistence``，与 ``PlatformOperatorRepository``
同层同前缀——架构测试 ``test_module_boundary.py`` 也是按这个口径扫描的。

## 为什么幂等不用 ``common.outbox.IdempotencyRepository``

它推导出的平台作用域是 ``scope_kind='system'/scope_key='system'``，而
`25` §20.1 明确 platform 范围是 ``platform``（同一 ``scope_key`` 约定也被
``admin_queries.runtime_guard_state`` 用于 ``account_configuration_binding``）。
把 bootstrap 记录写成 ``system`` 会让「平台级初始化」在库里查不到，
所以这里按同一张表、同一唯一键，显式写 ``platform``。

## 为什么不 upsert

``upsert_from_oidc`` 是**登录**路径：身份已由 IdP 证明，重登录刷新展示名。
bootstrap 是**建身份**路径：库里已有同 identity 却是另一个 `operator_id`，
或同 `operator_id` 已是另一个 identity，都说明 manifest 与现网不符——
此时覆盖会静默改写「谁是谁」。所以这里只 INSERT，冲突一律报错。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from sparkrise.common.contracts.errors import ConflictError, ReasonCode
from sparkrise.common.db import to_db_naive

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

#: 本阶段幂等操作名（`25` §20.1：``bootstrap.<stage>.v1``）
BOOTSTRAP_OPERATION = "bootstrap.operators.v1"

#: 平台作用域：平台级初始化**不伪造客户 tenant**（`25` §20.1）
PLATFORM_SCOPE_KIND = "platform"
PLATFORM_SCOPE_KEY = "platform"

#: 固定 bootstrap 写入身份（`25` §20.2 I1「``created_by_actor_type=service`` 和
#: 固定 bootstrap 身份」）。**不是**某个人的 operator_id——一次性的写身份在
#: apply 结束后即撤去，人不该被冒名。
BOOTSTRAP_SERVICE_CODE = "ops-bootstrap"

#: 幂等记录状态（`26` DBT-020 ``status`` 受控枚举的 in_progress/succeeded/failed）
STATUS_IN_PROGRESS = "in_progress"
STATUS_SUCCEEDED = "succeeded"
STATUS_FAILED = "failed"


def _new_record_id() -> str:
    return "idem_" + secrets.token_hex(12)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _json_out(raw: Any) -> Any:
    if raw is None:
        return None
    if isinstance(raw, (dict, list, int, float, bool)):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def stable_key(*, environment: str, seed_version: str, owner: str, stage: str) -> str:
    """幂等稳定 key（`25` §20.1：「绑定 environment/seed_version/owner/stage」）。

    它**不含** manifest hash——hash 是 ``request_hash``。于是同 key 异 hash
    才能被识别成「同一阶段换了意图」而不是「另一个阶段」。
    """
    for name, value in (
        ("environment", environment),
        ("seed_version", seed_version),
        ("owner", owner),
        ("stage", stage),
    ):
        if not value or not str(value).strip():
            raise ConflictError(
                message=f"幂等 key 的 {name} 不能为空",
                reason=ReasonCode.VALIDATION_FAILED,
            )
    return f"{environment}|{seed_version}|{owner}|{stage}"


def key_hash(raw_key: str) -> bytes:
    return hashlib.sha256(raw_key.encode("utf-8")).digest()


class PlatformOperatorBootstrapRepository:
    """``account_platform_operator`` 的**只读核对 + 固定 ID 插入**。

    不带任何跨域表；不带 UPDATE/DELETE（bootstrap 不改既有身份，
    人员变更走原 ``operator.set_roles``/``operator.suspend`` 双人审批）。
    """

    async def count_operators(self, session: AsyncSession) -> int:
        return int(
            (
                await session.execute(
                    text("SELECT COUNT(*) FROM account_platform_operator")
                )
            ).scalar_one()
        )

    async def list_operators(self, session: AsyncSession) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    "SELECT operator_id, oidc_issuer, oidc_subject, display_name,"
                    " role_codes, status, permission_version, revision"
                    "  FROM account_platform_operator ORDER BY operator_id"
                )
            )
        ).mappings().all()
        out = []
        for row in rows:
            item = dict(row)
            item["role_codes"] = _json_out(item.get("role_codes")) or []
            out.append(item)
        return out

    async def get(self, session: AsyncSession, *, operator_id: str) -> dict | None:
        row = (
            await session.execute(
                text(
                    "SELECT operator_id, oidc_issuer, oidc_subject, display_name,"
                    " role_codes, status, permission_version, revision"
                    "  FROM account_platform_operator WHERE operator_id = :o"
                ),
                {"o": operator_id},
            )
        ).mappings().first()
        if not row:
            return None
        item = dict(row)
        item["role_codes"] = _json_out(item.get("role_codes")) or []
        return item

    async def find_by_identity(
        self, session: AsyncSession, *, issuer: str, subject: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    "SELECT operator_id, oidc_issuer, oidc_subject, status"
                    "  FROM account_platform_operator"
                    " WHERE oidc_issuer = :iss AND oidc_subject = :sub"
                ),
                {"iss": issuer, "sub": subject},
            )
        ).mappings().first()
        return dict(row) if row else None

    async def insert_operator(
        self,
        session: AsyncSession,
        *,
        operator_id: str,
        issuer: str,
        subject: str,
        display_name: str,
        role_codes: list[str],
        status: str = "active",
    ) -> None:
        """按 manifest **预分配 ID** 插入（不重新生成 ID，`25` §20.1）。

        ``permission_version`` 固定为 1（`25` §20.2 I2 原文）。
        ``last_login_at`` 留空——**这里没有登录**，写一个值就是伪造 MFA 时间。
        """
        now = datetime.now(UTC)
        await session.execute(
            text(
                "INSERT INTO account_platform_operator ("
                " operator_id, linked_account_id, oidc_issuer, oidc_subject,"
                " display_name, role_codes, status, permission_version,"
                " last_login_at, created_at, updated_at, revision"
                ") VALUES ("
                " :oid, NULL, :iss, :sub,"
                " :name, CAST(:roles AS JSON), :st, 1,"
                " NULL, :now, :now, 1)"
            ),
            {
                "oid": operator_id,
                "iss": issuer,
                "sub": subject,
                "name": display_name[:255],
                "roles": _json(sorted(set(role_codes))),
                "st": status,
                "now": to_db_naive(now),
            },
        )


class BootstrapIdempotencyRepository:
    """平台级幂等记录（``account_idempotency_record``，scope=platform）。

    三段式：``begin`` 占位 → 业务写 → ``commit`` 记回执。
    **不提供 GET 之外的读法**，回执只按 ``(platform, caller, operation, key)`` 定位。
    """

    async def lookup(
        self,
        session: AsyncSession,
        *,
        operation: str,
        raw_key: str,
        request_hash: bytes,
    ) -> dict:
        """**只读**查占位状态（``plan`` 用，绝不写表）。

        返回状态与 ``begin`` 同义：``absent``（从没跑过）/
        ``replay``（成功过且 hash 相同）/ ``mismatch``（同 key 异 hash）/
        ``in_flight``（占位未完成）。
        """
        existing = (
            await session.execute(
                text(
                    "SELECT record_id, status, request_hash, response_ref"
                    "  FROM account_idempotency_record"
                    " WHERE scope_key = :skey AND caller_service = :svc"
                    "   AND operation = :op AND key_hash = :kh"
                ),
                {
                    "skey": PLATFORM_SCOPE_KEY,
                    "svc": BOOTSTRAP_SERVICE_CODE,
                    "op": operation,
                    "kh": key_hash(raw_key),
                },
            )
        ).mappings().first()
        if existing is None:
            return {"state": "absent", "record_id": None}
        if bytes(existing["request_hash"]) != request_hash:
            return {"state": "mismatch", "record_id": existing["record_id"]}
        if existing["status"] == STATUS_SUCCEEDED:
            return {
                "state": "replay",
                "record_id": existing["record_id"],
                "response": _json_out(existing["response_ref"]) or {},
            }
        return {"state": "in_flight", "record_id": existing["record_id"]}

    async def begin(
        self,
        session: AsyncSession,
        *,
        operation: str,
        raw_key: str,
        request_hash: bytes,
        ttl_hours: int = 24 * 30,
    ) -> dict:
        """返回 ``{"state": claimed|replay|in_flight|mismatch, ...}``。

        与 ``common.outbox.IdempotencyRepository`` 的四个状态同名同义，
        区别只有作用域（platform）和「不做租约接管」——本地 CLI 单进程，
        没有第二个执行者会来抢，抢占逻辑在这里只会掩盖「上次没跑完」。
        """
        khash = key_hash(raw_key)
        existing = (
            await session.execute(
                text(
                    "SELECT record_id, status, request_hash, response_ref"
                    "  FROM account_idempotency_record"
                    " WHERE scope_key = :skey AND caller_service = :svc"
                    "   AND operation = :op AND key_hash = :kh"
                ),
                {
                    "skey": PLATFORM_SCOPE_KEY,
                    "svc": BOOTSTRAP_SERVICE_CODE,
                    "op": operation,
                    "kh": khash,
                },
            )
        ).mappings().first()

        if existing is not None:
            if bytes(existing["request_hash"]) != request_hash:
                return {"state": "mismatch", "record_id": existing["record_id"]}
            if existing["status"] == STATUS_SUCCEEDED:
                return {
                    "state": "replay",
                    "record_id": existing["record_id"],
                    "response": _json_out(existing["response_ref"]) or {},
                }
            return {"state": "in_flight", "record_id": existing["record_id"]}

        now = datetime.now(UTC)
        rid = _new_record_id()
        await session.execute(
            text(
                "INSERT INTO account_idempotency_record ("
                " record_id, tenant_id, caller_service, operation, key_hash,"
                " raw_key, request_hash, status, owner_token, lease_until,"
                " http_status, response_ref, expires_at, created_at, updated_at,"
                " revision, scope_kind, scope_key"
                ") VALUES ("
                " :rid, NULL, :svc, :op, :kh,"
                " :rkey, :rhash, :st, NULL, NULL,"
                " NULL, NULL, :exp, :now, :now,"
                " 1, :skind, :skey)"
            ),
            {
                "rid": rid,
                "svc": BOOTSTRAP_SERVICE_CODE,
                "op": operation,
                "kh": khash,
                "rkey": raw_key[:255],
                "rhash": request_hash,
                "st": STATUS_IN_PROGRESS,
                "exp": to_db_naive(now + timedelta(hours=ttl_hours)),
                "now": to_db_naive(now),
                "skind": PLATFORM_SCOPE_KIND,
                "skey": PLATFORM_SCOPE_KEY,
            },
        )
        return {"state": "claimed", "record_id": rid}

    async def commit(
        self,
        session: AsyncSession,
        *,
        record_id: str,
        response: dict,
    ) -> None:
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                "UPDATE account_idempotency_record"
                "   SET status = :st, http_status = 200,"
                "       response_ref = CAST(:resp AS JSON),"
                "       updated_at = :now, revision = revision + 1"
                " WHERE record_id = :rid AND status = :prev"
            ),
            {
                "rid": record_id,
                "st": STATUS_SUCCEEDED,
                "prev": STATUS_IN_PROGRESS,
                "resp": _json(response),
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="幂等占位已失效，回执不可写入",
                reason=ReasonCode.UNIQUE_CONFLICT,
            )

    async def mark_failed(self, session: AsyncSession, *, record_id: str) -> None:
        """失败标 ``failed``。**仅用于「占位已单独提交」的场景**。

        正常失败路径是同一 UoW 整体回滚（占位随业务写一起消失），
        所以这里不给自动调用——留着它只为「占位已提交、业务随后失败」
        这种需要显式释放 key 的运维情形（见 ``apply`` 的异常分支说明）。
        """
        now = datetime.now(UTC)
        await session.execute(
            text(
                "UPDATE account_idempotency_record"
                "   SET status = :st, updated_at = :now, revision = revision + 1"
                " WHERE record_id = :rid AND status = :prev"
            ),
            {
                "rid": record_id,
                "st": STATUS_FAILED,
                "prev": STATUS_IN_PROGRESS,
                "now": to_db_naive(now),
            },
        )


__all__ = [
    "BOOTSTRAP_OPERATION",
    "BOOTSTRAP_SERVICE_CODE",
    "BootstrapIdempotencyRepository",
    "PLATFORM_SCOPE_KEY",
    "PLATFORM_SCOPE_KIND",
    "PlatformOperatorBootstrapRepository",
    "stable_key",
]
