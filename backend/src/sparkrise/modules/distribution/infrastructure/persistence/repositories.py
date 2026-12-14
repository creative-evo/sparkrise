"""distribution 模块仓储（平台账号 / 凭据版本 / 发布任务 / 发布回执）。

依据（真实 DDL 反查，2026-12-11）：

| 表 | 唯一键 | 语义 |
| --- | --- | --- |
| ``platform_account`` | ``(tenant, library, platform, external_account_id)`` | 同平台账号只绑一次 |
| ``credential_version`` | ``(key_id, nonce)`` + ``(secret_ref)`` + ``(tenant, pa_id, refresh_operation_id)`` | **三把锁** |
| ``publish_task`` | ``(tenant, publish_command_id)`` | 发布命令幂等 |
| ``publish_receipt`` | ``(platform, provider_account_ref, provider_event_id)`` | **回调幂等** |

## 四个核心安全问题

### 1. ``nonce`` 唯一 —— AES-GCM 的**强制要求**

``uk_credential_nonce (key_id, nonce)``

**这不是业务约束，是密码学约束**：

AES-GCM 用一个 (key, nonce) 对加密两条不同明文，
会**同时泄露两条明文的异或**，并且**认证密钥被攻破**——
攻击者可以伪造任意密文。

后果的严重性：两条消息一起泄露 + 之后所有消息可伪造。

所以 DDL 给 ``(key_id, nonce)`` 建唯一索引是**保命的**，
不是"顺手加的"。应用层如果自己生成 nonce 后不检查唯一性，
撞了就会静默产生致命漏洞。本实现依赖 DDL 的唯一键 ——
**撞了就报错，绝不自动换 nonce 重试**（换 nonce 必须显式重新加密）。

### 2. ``credential_version`` 三个唯一键各司其职

| 唯一键 | 防什么 |
| --- | --- |
| ``uk_credential_nonce (key_id, nonce)`` | GCM nonce 重用（**密码学**） |
| ``uk_credential_ref (secret_ref)`` | 同一密钥引用只能有一条有效记录 |
| ``uk_credential_refresh (tenant, pa_id, refresh_operation_id)`` | 刷新命令重复执行 |

### 3. ``secret_ref`` 只是"引用"，不是密钥本身

``platform_account.secret_ref`` 与 ``credential_version.secret_ref``
都是**指向密钥的标识**，真正的密文在 ``credential_version.ciphertext``。

**为什么分开**：

- ``platform_account`` 是"账号档案"（谁在用），高频读取
- ``credential_version`` 是"密钥材料"（加密后的 token），低频读取

**分开的意义**：查账号列表时不会把 ciphertext 也捞出来（省流量 + 减少泄露面）。

### 4. ``publish_receipt`` 的验签三件套

| 字段 | 作用 |
| --- | --- |
| ``signature_verified`` | 平台签名是否验过 |
| ``verification_method`` | 用什么方法验的（hmac/rsa/none） |
| ``payload_hash`` | 回调载荷指纹（防篡改） |

**``verified`` 与 ``signature_verified`` 是两个字段**——
前者是"我们验过了"，后者是"平台给了签名且验过了"。
若平台不支持签名，``signature_verified=0`` 但仍可 ``verified=1``（如通过 API 反查确认）。

## 发布结果的不确定性

``publish_task.outcome_state`` 与 ``external_publish_id`` 的组合表达：

| outcome_state | 含义 |
| --- | --- |
| ``unknown`` | 已提交但不知道结果（网络中断） |
| ``confirmed`` | 平台确认已发布 |
| ``failed`` | 确定失败 |
| ``rejected`` | 平台拒收（内容违规等） |

**``unknown`` 是最需要处理的**：不能当失败重发（会重复发布），
也不能当成功（用户看不到）。必须查询平台确认。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.db import ensure_utc, to_db_naive
from sparkrise.common.db_cas import CasSpec, cas_update, stale_guard
from sparkrise.common.observability.logging import get_logger, log_extra

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("distribution.repo")

#: 平台白名单（`26` 未列举，按业务取；新增平台需同步 DDL 注释）
PLATFORMS: frozenset[str] = frozenset(
    {"douyin", "xiaohongshu", "shipinhao", "bilibili", "kuaishou", "weibo", "youtube"}
)

#: 授权状态
AUTH_STATUS: frozenset[str] = frozenset(
    {"unauthorized", "authorized", "expired", "revoked"}
)

#: 同步状态
SYNC_STATUS: frozenset[str] = frozenset({"normal", "delayed", "failed"})

#: 同步频率
SYNC_FREQUENCIES: frozenset[str] = frozenset({"hourly", "daily", "weekly", "manual"})

#: 凭据状态
CREDENTIAL_STATUS: frozenset[str] = frozenset(
    {"staged", "active", "expired", "revoked"}
)

#: 发布任务状态
PUBLISH_STATUS: frozenset[str] = frozenset(
    {"queued", "publishing", "published", "failed", "cancelled", "pending_review"}
)

#: 发布结果状态（与 status 不同，专门表达「平台侧的真实结果」）
OUTCOME_STATES: frozenset[str] = frozenset(
    {"unknown", "confirmed", "failed", "rejected"}
)

#: 回执状态
RECEIPT_STATES: frozenset[str] = frozenset(
    {"received", "processed", "rejected", "duplicate"}
)

#: 验签方式
VERIFICATION_METHODS: frozenset[str] = frozenset(
    {"hmac", "rsa", "api_lookup", "none"}
)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


def _json_out(raw: Any) -> Any:
    if raw is None:
        return None
    if isinstance(raw, (dict, list, int, float, bool)):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:  # noqa: BLE001
            return None
    return None


def _j(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class PlatformAccountRepository:
    """平台账号绑定。"""

    async def bind(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        platform: str,
        external_account_id: str,
        secret_ref: str,
        key_id: str,
        credential_version: int = 1,
        auth_expire: datetime | None = None,
        scopes: list[str] | None = None,
        sync_frequency: str = "daily",
        sync_time_of_day: time = time(8, 0),
        timezone: str = "Asia/Shanghai",
        api_available: bool = True,
        rpa_enabled: bool = False,
    ) -> dict:
        """绑定平台账号。

        ``uk (tenant, library, platform, external_account_id)`` 保证
        **同一平台账号在同一库内只绑一次**——重复绑定会串号。
        """
        if platform not in PLATFORMS:
            raise ValidationError(
                message=f"不支持的平台 {platform}；允许 {sorted(PLATFORMS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if sync_frequency not in SYNC_FREQUENCIES:
            raise ValidationError(
                message=f"非法 sync_frequency {sync_frequency}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not external_account_id.strip() or len(external_account_id) > 191:
            raise ValidationError(
                message="external_account_id 非法（1-191）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not secret_ref.strip() or len(secret_ref) > 255:
            raise ValidationError(
                message="secret_ref 非法（1-255）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if credential_version < 1:
            raise ValidationError(
                message="credential_version 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        dup = (
            await session.execute(
                text(
                    """
                    SELECT pa_id, auth_status FROM distribution_platform_account
                     WHERE tenant_id = :t AND library_id = :lib
                       AND platform = :p AND external_account_id = :eid
                     LIMIT 1
                    """
                ),
                {
                    "t": tenant_id,
                    "lib": library_id,
                    "p": platform,
                    "eid": external_account_id,
                },
            )
        ).mappings().first()
        if dup:
            raise ConflictError(
                message=f"该平台账号已绑定（pa_id={dup['pa_id']}，"
                f"状态={dup['auth_status']}）"
            )

        pa_id = _new_id("pa")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO distribution_platform_account (
                    tenant_id, workspace_id, pa_id, library_id,
                    platform, external_account_id, auth_status, auth_expire,
                    sync_frequency, sync_status, sync_time_of_day, rpa_enabled,
                    timezone, api_available, updated_at, created_at, revision,
                    secret_ref, key_id, scopes, credential_version, revoked_at,
                    business_node_id
                ) VALUES (
                    :t, :w, :pid, :lib,
                    :p, :eid, 'authorized', :aexp,
                    :freq, 'normal', :stod, :rpa,
                    :tz, :api, :now, :now, 1,
                    :sref, :kid, CAST(:scopes AS JSON), :cver, NULL,
                    :node
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "pid": pa_id,
                "lib": library_id,
                "p": platform,
                "eid": external_account_id,
                "aexp": to_db_naive(auth_expire) if auth_expire else None,
                "freq": sync_frequency,
                "stod": sync_time_of_day,
                "rpa": 1 if rpa_enabled else 0,
                "tz": timezone,
                "api": 1 if api_available else 0,
                "now": to_db_naive(now),
                "sref": secret_ref,
                "kid": key_id,
                "scopes": _j(scopes or []),
                "cver": credential_version,
                "node": business_node_id,
            },
        )
        return {"pa_id": pa_id, "auth_status": "authorized"}

    async def rotate_credential(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        pa_id: str,
        expected_revision: int,
        new_secret_ref: str,
        new_key_id: str,
    ) -> int:
        """轮换凭据引用（``credential_version + 1``）。

        **不直接改密文**——密文在 ``credential_version`` 表。
        这里只更新账号指向的密钥引用与版本号。

        返回新版本号。旧版本的密文仍保留（供审计与回滚），
        由 ``retention_until`` 到期后清理。
        """
        spec = CasSpec(
            table="distribution_platform_account",
            scope={"tenant_id": tenant_id, "pa_id": pa_id},
            assignments={
                "secret_ref": new_secret_ref,
                "key_id": new_key_id,
            },
            extra_where=["revoked_at IS NULL"],
        )
        sql, params = spec.build(expected_revision=expected_revision)
        sql = sql.replace(
            "revision = revision + 1",
            "revision = revision + 1, credential_version = credential_version + 1",
        )
        result = await session.execute(text(sql), params)
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="账号已撤销或已被修改")

        cur = (
            await session.execute(
                text(
                    "SELECT credential_version FROM distribution_platform_account "
                    "WHERE tenant_id = :t AND pa_id = :p"
                ),
                {"t": tenant_id, "p": pa_id},
            )
        ).scalar_one()
        return int(cur)

    async def revoke(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        pa_id: str,
        expected_revision: int,
    ) -> None:
        """撤销授权。``revoked_at`` 一旦设置不可清除（审计要求）。"""
        now = datetime.now(UTC)
        spec = CasSpec(
            table="distribution_platform_account",
            scope={"tenant_id": tenant_id, "pa_id": pa_id},
            assignments={
                "auth_status": "revoked",
                "revoked_at": to_db_naive(now),
            },
            extra_where=["revoked_at IS NULL"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="账号已撤销或已被修改",
        )

    async def list_expiring(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        within_days: int = 7,
        limit: int = 100,
    ) -> list[dict]:
        """列即将过期的授权（运维提醒用）。

        ``auth_expire`` 到期后不能发布——必须提前续期。
        """
        rows = (
            await session.execute(
                text(
                    """
                    SELECT pa_id, platform, external_account_id, auth_status,
                           auth_expire
                      FROM distribution_platform_account
                     WHERE tenant_id = :t AND revoked_at IS NULL
                       AND auth_expire IS NOT NULL
                       AND auth_expire <= DATE_ADD(UTC_TIMESTAMP(6), INTERVAL :d DAY)
                     ORDER BY auth_expire
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "d": within_days, "lim": limit},
            )
        ).mappings().all()
        return [{**dict(r), "auth_expire": ensure_utc(r["auth_expire"])} for r in rows]

    async def get(
        self, session: AsyncSession, *, tenant_id: str, pa_id: str
    ) -> dict | None:
        """读账号。**不含密文**（密文在 credential_version 表）。"""
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, pa_id, library_id, platform,
                           external_account_id, auth_status, auth_expire,
                           sync_frequency, sync_status, sync_time_of_day,
                           rpa_enabled, timezone, api_available,
                           created_at, updated_at, revision,
                           secret_ref, key_id, scopes, credential_version,
                           revoked_at, business_node_id
                      FROM distribution_platform_account
                     WHERE tenant_id = :t AND pa_id = :p
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "p": pa_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["scopes"] = _json_out(d["scopes"])
        for k in ("auth_expire", "created_at", "updated_at", "revoked_at"):
            d[k] = ensure_utc(d[k])
        return d


class CredentialVersionRepository:
    """凭据版本（**已加密的密钥材料**）。

    ## 本仓储**不做加解密**

    密文由上层（``crypto`` 适配器）用 KMS 主密钥加密后传入。
    本仓储只负责存储与版本管理。

    **为什么不做加解密**：

    - 主密钥不应出现在业务代码里（应由 KMS/vault 注入）
    - 加解密属适配器职责（可换实现）

    仓储的职责是「保证存储正确」，不是「保管主密钥」。

    ## nonce 唯一性是**密码学要求**

    ``(key_id, nonce)`` 唯一。撞了就报错，**绝不自动重试**。
    """

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        pa_id: str,
        secret_ref: str,
        key_id: str,
        nonce: bytes,
        ciphertext: bytes,
        aad_hash: bytes,
        refresh_operation_id: str,
        retention_until: datetime,
        cipher_algorithm: str = "AES-256-GCM",
        payload_schema: str = "platform-token.v1",
        access_expires_at: datetime | None = None,
        refresh_expires_at: datetime | None = None,
        status: str = "staged",
    ) -> dict:
        """存一条凭据版本。

        ## 前置检查（缺一个都是安全隐患）

        | 检查 | 为什么 |
        | --- | --- |
        | ``nonce`` 长度 == 12 | GCM 标准 nonce 长度 |
        | ``aad_hash`` 长度 == 32 | ``BINARY(32)`` |
        | ``retention_until`` 必须给 | 密钥材料不能无限留存 |
        | ``refresh_operation_id`` 必须给 | 刷新幂等键 |
        """
        if len(nonce) != 12:
            raise ValidationError(
                message=f"nonce 必须是 12 字节（GCM 标准），收到 {len(nonce)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if len(aad_hash) != 32:
            raise ValidationError(
                message="aad_hash 必须是 32 字节",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not ciphertext:
            raise ValidationError(
                message="ciphertext 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if status not in CREDENTIAL_STATUS:
            raise ValidationError(
                message=f"非法状态 {status}", reason=ReasonCode.VALIDATION_FAILED
            )
        if not refresh_operation_id.strip():
            raise ValidationError(
                message="refresh_operation_id 不能为空（刷新幂等键）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        # 幂等：同 refresh_operation_id 不重复写
        dup = (
            await session.execute(
                text(
                    """
                    SELECT secret_version_id, status
                      FROM distribution_credential_version
                     WHERE tenant_id = :t AND pa_id = :p
                       AND refresh_operation_id = :op
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "p": pa_id, "op": refresh_operation_id},
            )
        ).mappings().first()
        if dup:
            log.info(
                "凭据刷新命令幂等命中",
                extra=log_extra(event_name="distribution.credential.idempotent"),
            )
            return {
                "secret_version_id": dup["secret_version_id"],
                "status": dup["status"],
                "idempotent": True,
            }

        vid = _new_id("sec")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO distribution_credential_version (
                    secret_version_id, tenant_id, pa_id, secret_ref, key_id,
                    cipher_algorithm, nonce, ciphertext, aad_hash,
                    payload_schema, access_expires_at, refresh_expires_at,
                    retention_until, status, refresh_operation_id,
                    revision, created_at, revoked_at
                ) VALUES (
                    :vid, :t, :p, :sref, :kid,
                    :alg, :nonce, :ct, :aadh,
                    :pschema, :aexp, :rexp,
                    :ret, :status, :op,
                    1, :now, NULL
                )
                """
            ),
            {
                "vid": vid,
                "t": tenant_id,
                "p": pa_id,
                "sref": secret_ref,
                "kid": key_id,
                "alg": cipher_algorithm,
                "nonce": nonce,
                "ct": ciphertext,
                "aadh": aad_hash,
                "pschema": payload_schema,
                "aexp": to_db_naive(access_expires_at) if access_expires_at else None,
                "rexp": to_db_naive(refresh_expires_at) if refresh_expires_at else None,
                "ret": to_db_naive(retention_until),
                "status": status,
                "op": refresh_operation_id,
                "now": to_db_naive(now),
            },
        )
        return {"secret_version_id": vid, "status": status, "idempotent": False}

    async def activate(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        secret_version_id: str,
        expected_revision: int,
    ) -> None:
        """激活（``staged`` → ``active``）。

        同一 ``pa_id`` 的旧 active 应同时改为 ``expired``——
        由调用方在同一事务内处理（或由 ``retire_others`` 辅助）。
        """
        # **该表没有 updated_at 列**（凭据是不可变记录，变更靠新增版本）
        # 所以必须显式关闭 touch_updated_at，否则 SQL 会引用不存在的列
        spec = CasSpec(
            table="distribution_credential_version",
            scope={"tenant_id": tenant_id, "secret_version_id": secret_version_id},
            assignments={"status": "active"},
            extra_where=["status = 'staged'"],
            touch_updated_at=False,
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="凭据不是 staged 状态或已被修改",
        )

    async def retire_others(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        pa_id: str,
        keep_secret_version_id: str,
    ) -> int:
        """把同账号的其他 active 凭据置为 ``expired``。

        **必须与 ``activate`` 在同一事务内**：否则可能出现
        「两条 active 同时存在」，无法确定用哪个。
        """
        result = await session.execute(
            text(
                """
                UPDATE distribution_credential_version
                   SET status = 'expired', revision = revision + 1
                 WHERE tenant_id = :t AND pa_id = :p
                   AND secret_version_id <> :keep
                   AND status = 'active'
                """
            ),
            {"t": tenant_id, "p": pa_id, "keep": keep_secret_version_id},
        )
        return int(result.rowcount or 0)

    async def get_ciphertext(
        self, session: AsyncSession, *, tenant_id: str, pa_id: str
    ) -> dict | None:
        """取当前 active 凭据的密文（**给解密适配器用**）。

        **单独一个方法**——不是 ``get()`` 的字段。
        这样"读账号"的路径天然不会漏带密文。
        """
        row = (
            await session.execute(
                text(
                    """
                    SELECT secret_version_id, secret_ref, key_id,
                           cipher_algorithm, nonce, ciphertext, aad_hash,
                           payload_schema, access_expires_at, refresh_expires_at,
                           revision
                      FROM distribution_credential_version
                     WHERE tenant_id = :t AND pa_id = :p AND status = 'active'
                     ORDER BY created_at DESC
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "p": pa_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["nonce"] = bytes(d["nonce"])
        d["ciphertext"] = bytes(d["ciphertext"])
        d["aad_hash"] = bytes(d["aad_hash"])
        d["access_expires_at"] = ensure_utc(d["access_expires_at"])
        d["refresh_expires_at"] = ensure_utc(d["refresh_expires_at"])
        return d

    async def purge_expired(
        self, session: AsyncSession, *, batch: int = 100
    ) -> int:
        """清理超过 ``retention_until`` 的旧凭据。

        **只清 revoked/expired**——active 的不清（即使已过期时间，
        因为可能还要解密用于排查）。
        """
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                DELETE FROM distribution_credential_version
                 WHERE retention_until < :now
                   AND status IN ('revoked', 'expired')
                 LIMIT :lim
                """
            ),
            {"now": to_db_naive(now), "lim": batch},
        )
        n = int(result.rowcount or 0)
        if n:
            log.info(
                "旧凭据已清理",
                extra=log_extra(event_name="distribution.credential.purged"),
            )
        return n


class PublishTaskRepository:
    """发布任务。**命令幂等 + 结果不确定性处理**。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        content_id: str,
        batch_id: str,
        platform: str,
        external_account_id: str,
        platform_account_id: str,
        workflow_run_id: str,
        artifact_id: str,
        artifact_revision: int,
        publish_command_id: str,
        title: str | None = None,
        tags: list[str] | None = None,
        description: str | None = None,
        cover_key: str | None = None,
        ratio: str | None = None,
        schedule_time: datetime | None = None,
        schedule_tz: str = "Asia/Shanghai",
        script_revision_ref: str | None = None,
        source_snapshot: dict | None = None,
        scope_snapshot: dict | None = None,
        approval_input_hash: bytes | None = None,
    ) -> dict:
        """建发布任务。

        ``uk (tenant, publish_command_id)`` —— 同命令重复提交只生效一次。
        防止用户双击导致同一内容发两次（平台侧删不掉）。
        """
        if platform not in PLATFORMS:
            raise ValidationError(
                message=f"不支持的平台 {platform}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if artifact_revision < 1:
            raise ValidationError(
                message="artifact_revision 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not publish_command_id.strip():
            raise ValidationError(
                message="publish_command_id 不能为空",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        pid = _new_id("pub")
        now = datetime.now(UTC)

        result = await session.execute(
            text(
                """
                INSERT INTO distribution_publish_task (
                    tenant_id, workspace_id, publish_id, library_id, content_id,
                    batch_id, platform, external_account_id, title, tags,
                    description, cover_key, ratio, schedule_time, schedule_tz,
                    status, error_code, rpa_risk, published_url,
                    created_at, updated_at, revision,
                    platform_account_id, workflow_run_id, last_run_version,
                    artifact_id, artifact_revision, script_revision_ref,
                    source_snapshot, publish_command_id, external_publish_id,
                    outcome_state, approved_by, approval_input_hash,
                    business_node_id, scope_snapshot
                )
                SELECT
                    :t, :w, :pid, :lib, :cid,
                    :bid, :p, :eid, :title, CAST(:tags AS JSON),
                    :desc, :cover, :ratio, :stime, :stz,
                    'queued', NULL, 0, NULL,
                    :now, :now, 1,
                    :paid, :wrid, 1,
                    :aid, :arev, :sref,
                    CAST(:src AS JSON), :cmd, NULL,
                    'unknown', NULL, :aih,
                    :node, CAST(:scope AS JSON)
                 FROM DUAL
                 WHERE NOT EXISTS (
                     SELECT 1 FROM distribution_publish_task
                      WHERE tenant_id = :t AND publish_command_id = :cmd
                 )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "pid": pid,
                "lib": library_id,
                "cid": content_id,
                "bid": batch_id,
                "p": platform,
                "eid": external_account_id,
                "title": title,
                "tags": _j(tags or []),
                "desc": description,
                "cover": cover_key,
                "ratio": ratio,
                "stime": to_db_naive(schedule_time) if schedule_time else None,
                "stz": schedule_tz,
                "now": to_db_naive(now),
                "paid": platform_account_id,
                "wrid": workflow_run_id,
                "aid": artifact_id,
                "arev": artifact_revision,
                "sref": script_revision_ref,
                "src": _j(source_snapshot or {}),
                "cmd": publish_command_id,
                "aih": approval_input_hash,
                "node": business_node_id,
                "scope": _j(scope_snapshot or {}),
            },
        )

        if (result.rowcount or 0) == 0:
            existing = (
                await session.execute(
                    text(
                        """
                        SELECT publish_id, status, outcome_state FROM distribution_publish_task
                         WHERE tenant_id = :t AND publish_command_id = :cmd
                         LIMIT 1
                        """
                    ),
                    {"t": tenant_id, "cmd": publish_command_id},
                )
            ).mappings().first()
            if existing:
                log.info(
                    "发布命令幂等命中",
                    extra=log_extra(event_name="distribution.publish.idempotent"),
                )
                return {
                    "publish_id": existing["publish_id"],
                    "idempotent": True,
                    "status": existing["status"],
                    "outcome_state": existing["outcome_state"],
                }
            raise ConflictError(message="命令键冲突但查不到记录")

        return {
            "publish_id": pid,
            "idempotent": False,
            "status": "queued",
            "outcome_state": "unknown",
        }

    async def mark_publishing(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        publish_id: str,
        expected_revision: int,
        expected_run_version: int,
    ) -> None:
        """开始发布（``queued`` → ``publishing``）。"""
        spec = CasSpec(
            table="distribution_publish_task",
            scope={"tenant_id": tenant_id, "publish_id": publish_id},
            assignments={"status": "publishing"},
            extra_where=[stale_guard(), "status = 'queued'"],
        )
        sql, params = spec.build(expected_revision=expected_revision)
        params["__rv"] = expected_run_version
        result = await session.execute(text(sql), params)
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="任务状态不允许发布或本次运行已过期")

    async def set_outcome(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        publish_id: str,
        expected_revision: int,
        expected_run_version: int,
        outcome_state: str,
        status: str,
        external_publish_id: str | None = None,
        published_url: str | None = None,
        error_code: str | None = None,
    ) -> None:
        """记录发布结果。

        ## ``outcome_state`` 与 ``status`` 的区别

        - ``status``：任务流程状态（publishing/published/failed）
        - ``outcome_state``：**平台侧的真实结果**（unknown/confirmed/failed/rejected）

        两者可以不一致：如 ``status=failed`` 但 ``outcome_state=unknown``
        ——本地认为失败（超时），但平台可能已发布。这种情况**不能重发**。
        """
        if outcome_state not in OUTCOME_STATES:
            raise ValidationError(
                message=f"非法 outcome_state {outcome_state}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if status not in PUBLISH_STATUS:
            raise ValidationError(
                message=f"非法 status {status}", reason=ReasonCode.VALIDATION_FAILED
            )

        assignments: dict[str, Any] = {
            "status": status,
            "outcome_state": outcome_state,
        }
        if external_publish_id is not None:
            assignments["external_publish_id"] = external_publish_id
        if published_url is not None:
            assignments["published_url"] = published_url
        if error_code is not None:
            assignments["error_code"] = error_code

        spec = CasSpec(
            table="distribution_publish_task",
            scope={"tenant_id": tenant_id, "publish_id": publish_id},
            assignments=assignments,
            extra_where=[stale_guard()],
        )
        sql, params = spec.build(expected_revision=expected_revision)
        params["__rv"] = expected_run_version
        result = await session.execute(text(sql), params)
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="任务已被修改或本次运行已过期")

    async def confirm_outcome(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        publish_id: str,
        expected_revision: int,
        outcome_state: str,
        external_publish_id: str | None = None,
    ) -> None:
        """**人工/查询确认结果**（把 ``unknown`` 改成确定值）。

        这是 ``outcome_state=unknown`` 的唯一出路——
        查平台 API 或人工核对后确认。

        **不允许**把 ``confirmed`` 改回 ``unknown``（单向收敛）。
        """
        if outcome_state not in {"confirmed", "failed", "rejected"}:
            raise ValidationError(
                message="确认结果只能是 confirmed/failed/rejected",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        assignments: dict[str, Any] = {"outcome_state": outcome_state}
        if external_publish_id is not None:
            assignments["external_publish_id"] = external_publish_id
        if outcome_state == "confirmed":
            assignments["status"] = "published"

        spec = CasSpec(
            table="distribution_publish_task",
            scope={"tenant_id": tenant_id, "publish_id": publish_id},
            assignments=assignments,
            extra_where=["outcome_state = 'unknown'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="只能确认 unknown 状态的结果",
        )

    async def bump_run_version(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        publish_id: str,
        expected_revision: int,
    ) -> int:
        """重试：递增 ``last_run_version``。

        **只在 ``outcome_state`` 不是 ``unknown`` 时才允许重试**——
        unknown 意味着可能已发布，重试会重复发布。
        """
        spec = CasSpec(
            table="distribution_publish_task",
            scope={"tenant_id": tenant_id, "publish_id": publish_id},
            assignments={"status": "queued", "error_code": None},
            extra_where=[
                "status = 'failed'",
                "outcome_state IN ('failed', 'rejected')",
            ],
        )
        sql, params = spec.build(expected_revision=expected_revision)
        sql = sql.replace(
            "revision = revision + 1",
            "revision = revision + 1, last_run_version = last_run_version + 1",
        )
        result = await session.execute(text(sql), params)
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="不可重试（结果未确认或状态不允许）——"
                "unknown 状态必须先确认，否则会重复发布"
            )
        cur = (
            await session.execute(
                text(
                    "SELECT last_run_version FROM distribution_publish_task "
                    "WHERE tenant_id = :t AND publish_id = :p"
                ),
                {"t": tenant_id, "p": publish_id},
            )
        ).scalar_one()
        return int(cur)

    async def get(
        self, session: AsyncSession, *, tenant_id: str, publish_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, publish_id, library_id, content_id,
                           batch_id, platform, external_account_id, title, tags,
                           description, cover_key, ratio, schedule_time, schedule_tz,
                           status, error_code, rpa_risk, published_url,
                           created_at, updated_at, revision,
                           platform_account_id, workflow_run_id, last_run_version,
                           artifact_id, artifact_revision, script_revision_ref,
                           source_snapshot, publish_command_id, external_publish_id,
                           outcome_state, approved_by, approval_input_hash,
                           business_node_id, scope_snapshot
                      FROM distribution_publish_task
                     WHERE tenant_id = :t AND publish_id = :p
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "p": publish_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        for k in ("tags", "source_snapshot", "scope_snapshot"):
            d[k] = _json_out(d[k])
        d["approval_input_hash"] = (
            bytes(d["approval_input_hash"]).hex() if d["approval_input_hash"] else None
        )
        for k in ("schedule_time", "created_at", "updated_at"):
            d[k] = ensure_utc(d[k])
        return d

    async def get_by_run_id(
        self, session: AsyncSession, *, tenant_id: str, run_id: str
    ) -> dict | None:
        """按 ``workflow_run_id`` 取发布任务（run 派发 → 业务对象的一次解析）。

        ``DS-03`` **逐平台建 run**：同一事务里一个 run 只建一个发布任务，
        所以这条查询是确定解析。只取派发需要的列。
        """
        row = (
            await session.execute(
                text(
                    "SELECT publish_id, status, outcome_state FROM distribution_publish_task"
                    " WHERE tenant_id = :t AND workflow_run_id = :rid LIMIT 1"
                ),
                {"t": tenant_id, "rid": run_id},
            )
        ).mappings().first()
        return dict(row) if row else None


class PublishReceiptRepository:
    """发布回执（平台回调）。

    ## 回调必须幂等

    ``(platform, provider_account_ref, provider_event_id)`` 唯一——
    平台回调重试是常态（网络抖动、超时重发），必须去重。

    ## 验签与验证是两个概念

    | 字段 | 含义 |
    | --- | --- |
    | ``signature_verified`` | 平台签名验过了吗 |
    | ``verified`` | 我们确认这条回执可信吗 |
    | ``verification_method`` | 用什么手段确认的 |

    平台不支持签名时 ``signature_verified=0``，但可以通过
    ``api_lookup``（反查平台 API）确认，此时 ``verified=1``。
    """

    async def record(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        platform: str,
        provider_account_ref: str,
        provider_event_id: str,
        payload: dict,
        receipt_state: str = "received",
        signature_verified: bool = False,
        verification_method: str = "none",
        verified: bool = False,
        publish_id: str | None = None,
        external_publish_id: str | None = None,
        evidence_ref: str | None = None,
        provider_occurred_at: datetime | None = None,
    ) -> dict:
        """记一条回执。

        返回 ``{"receipt_id", "duplicate": bool}``。
        ``duplicate=True`` 表示该事件已收到过（**不是错误**）。
        """
        if receipt_state not in RECEIPT_STATES:
            raise ValidationError(
                message=f"非法 receipt_state {receipt_state}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if verification_method not in VERIFICATION_METHODS:
            raise ValidationError(
                message=f"非法 verification_method {verification_method}",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        rid = _new_id("rct")
        now = datetime.now(UTC)
        phash = hashlib.sha256(_j(payload).encode("utf-8")).digest()

        result = await session.execute(
            text(
                """
                INSERT INTO distribution_publish_receipt (
                    receipt_id, tenant_id, workspace_id, library_id, publish_id,
                    platform, provider_account_ref, provider_event_id,
                    external_publish_id, receipt_state, signature_verified,
                    payload_hash, evidence_ref, provider_occurred_at,
                    created_at, updated_at, revision,
                    verification_method, verified, business_node_id
                )
                SELECT
                    :rid, :t, :w, :lib, :pid,
                    :p, :pref, :eid,
                    :epid, :state, :sig,
                    :phash, :ev, :occ,
                    :now, :now, 1,
                    :vm, :ver, :node
                 FROM DUAL
                 WHERE NOT EXISTS (
                     SELECT 1 FROM distribution_publish_receipt
                      WHERE platform = :p AND provider_account_ref = :pref
                        AND provider_event_id = :eid
                 )
                """
            ),
            {
                "rid": rid,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "pid": publish_id,
                "p": platform,
                "pref": provider_account_ref,
                "eid": provider_event_id,
                "epid": external_publish_id,
                "state": receipt_state,
                "sig": 1 if signature_verified else 0,
                "phash": phash,
                "ev": evidence_ref,
                "occ": to_db_naive(provider_occurred_at) if provider_occurred_at else None,
                "now": to_db_naive(now),
                "vm": verification_method,
                "ver": 1 if verified else 0,
                "node": business_node_id,
            },
        )

        if (result.rowcount or 0) == 0:
            dup = (
                await session.execute(
                    text(
                        """
                        SELECT receipt_id FROM distribution_publish_receipt
                         WHERE platform = :p AND provider_account_ref = :pref
                           AND provider_event_id = :eid
                         LIMIT 1
                        """
                    ),
                    {"p": platform, "pref": provider_account_ref, "eid": provider_event_id},
                )
            ).scalar()
            return {"receipt_id": str(dup) if dup else None, "duplicate": True}

        return {"receipt_id": rid, "duplicate": False}

    async def list_by_publish(
        self, session: AsyncSession, *, tenant_id: str, publish_id: str
    ) -> list[dict]:
        """查某发布任务的全部回执（**证据链**）。"""
        rows = (
            await session.execute(
                text(
                    """
                    SELECT receipt_id, platform, provider_event_id, receipt_state,
                           signature_verified, verified, verification_method,
                           external_publish_id, evidence_ref, payload_hash,
                           provider_occurred_at, created_at
                      FROM distribution_publish_receipt
                     WHERE tenant_id = :t AND publish_id = :pid
                     ORDER BY created_at
                    """
                ),
                {"t": tenant_id, "pid": publish_id},
            )
        ).mappings().all()
        return [
            {
                **dict(r),
                "payload_hash": bytes(r["payload_hash"]).hex()
                if r["payload_hash"]
                else None,
                "provider_occurred_at": ensure_utc(r["provider_occurred_at"]),
                "created_at": ensure_utc(r["created_at"]),
            }
            for r in rows
        ]
