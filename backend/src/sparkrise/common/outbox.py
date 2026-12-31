"""通用 Outbox / Inbox / 幂等记录实现（覆盖 99 张同构表）。

## 背景：99 张表是同一套模式的实例

本项目 9 个模块各有 11 张基础设施表（outbox / inbox / idempotency /
dead_letter / alert / configuration×2 / workflow×4），其中前三张
是**事务性消息模式**的标准三件套：

| 表 | 作用 | 唯一键 |
| --- | --- | --- |
| ``{module}_outbox_event`` | 事务内写"待发消息" | ``(scope_key, aggregate_type, aggregate_id, aggregate_revision, event_type)`` |
| ``{module}_inbox_receipt`` | 消费者去重 | ``(scope_key, source_service, consumer_name, event_id)`` |
| ``{module}_idempotency_record`` | 请求幂等 | ``(scope_key, caller_service, operation, key_hash)`` |

**99 张表结构完全一致**（只有表名前缀不同）。所以做一套通用实现，
通过 ``module`` 参数切换表名即可覆盖全部。

## 为什么是 Outbox 而不是直接发消息

**问题**：业务写库与发消息是两个系统，无法原子。
- 先写库再发消息 → 消息发送失败，业务已生效但下游不知道
- 先发消息再写库 → 写库失败，下游收到了不存在的业务

**Outbox 解法**：把「待发消息」写进**同一个事务**的 outbox 表，
再由独立进程（control）轮询投递。

- 业务与消息**原子提交**（同库同事务）
- 投递失败可重试（outbox 行还在）
- 消息不会丢（除非 outbox 行被误删）

**代价**：至少一次投递（可能重复）。所以消费端必须有 Inbox 去重。

## Inbox：消费端去重

消费者收到消息后，先在 inbox 表插一条 ``(event_id, consumer_name)`` 收据。
- 插入成功 → 首次处理
- 唯一键冲突 → 已处理过，跳过

**这是「至少一次投递 + 幂等消费 = 恰好一次语义」的标准做法。**

## 幂等记录：请求级去重

与 Inbox 类似，但用于 **HTTP 请求**：同一 caller 用同一 key 重复请求，
返回缓存的响应而不是重跑。

**与 Inbox 的区别**：
- Inbox 防的是「消息重复投递」
- 幂等记录防的是「客户端重试」
"""

from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from sparkrise.common.contracts.errors import ConflictError, ReasonCode, ValidationError
from sparkrise.common.db import ensure_utc, to_db_naive
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.jsoncol import json_value as _json_out

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("common.outbox")

#: 允许的模块前缀（**白名单，防 SQL 注入拼接表名**）
MODULES: frozenset[str] = frozenset(
    {
        "account",
        "asset",
        "plan",
        "production",
        "distribution",
        "insight",
        "viral",
        "ai",
        "conversation",
    }
)

#: Outbox 状态
OUTBOX_STATUS: frozenset[str] = frozenset(
    {"pending", "sending", "sent", "failed", "dead"}
)

#: Inbox 状态
INBOX_STATUS: frozenset[str] = frozenset({"received", "processed", "failed"})

#: 幂等记录状态
IDEM_STATUS: frozenset[str] = frozenset(
    {"in_progress", "succeeded", "failed", "expired"}
)

#: 作用域类型
SCOPE_KINDS: frozenset[str] = frozenset({"tenant", "workspace", "library", "system"})


def _table(module: str, suffix: str) -> str:
    """拼表名。**module 必须来自白名单**——防 SQL 注入。"""
    if module not in MODULES:
        raise ValidationError(
            message=f"未知模块 {module}；允许 {sorted(MODULES)}",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return f"{module}_{suffix}"


def _id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


def _scope(tenant_id: str | None, workspace_id: str | None, library_id: str | None) -> tuple[str, str]:
    """推导 ``(scope_kind, scope_key)``。

    ``scope_key`` 是唯一键的第一列——它承载了「作用域」语义，
    所以唯一键里不需要再写 ``tenant_id``。

    优先级：library > workspace > tenant > system（最具体的优先）。
    """
    if library_id:
        return "library", library_id
    if workspace_id:
        return "workspace", workspace_id
    if tenant_id:
        return "tenant", tenant_id
    return "system", "system"


def _j(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def payload_hash(payload: dict) -> bytes:
    """载荷指纹（``BINARY(32)``）。"""
    return hashlib.sha256(_j(payload).encode("utf-8")).digest()


class OutboxRepository:
    """事务性消息发件箱。

    ## 核心保证

    ``(scope_key, aggregate_type, aggregate_id, aggregate_revision, event_type)``
    唯一——**同一聚合的同一修订，同一类型的事件只写一次**。

    这个唯一键的含义：``aggregate_revision`` 变化说明聚合被改了，
    应该发新事件；revision 相同则说明是重复写（应拒绝）。
    """

    def __init__(self, module: str) -> None:
        self.table = _table(module, "outbox_event")
        self.module = module

    async def append(
        self,
        session: AsyncSession,
        *,
        aggregate_type: str,
        aggregate_id: str,
        aggregate_revision: int,
        event_type: str,
        payload: dict,
        destination: str,
        schema_version: int = 1,
        tenant_id: str | None = None,
        workspace_id: str | None = None,
        library_id: str | None = None,
        business_node_id: str | None = None,
        delay_seconds: int = 0,
    ) -> dict:
        """**在业务事务内**追加一条待发事件。

        ## 必须在业务事务内调用

        若单独开事务写 outbox，就失去了「业务与消息原子」的意义。

        用法::

            async with session_scope(engine) as db:
                await asset_repo.create(db, ...)       # 业务写
                await outbox.append(db, ...)           # 消息写（同事务）
                await db.commit()                       # 一起提交

        ## 返回

        ``{"event_id": ..., "appended": bool}``。
        ``appended=False`` 表示该 (aggregate, revision, event_type) 已存在
        ——**不是错误**，是幂等命中。
        """
        if not aggregate_type.strip() or len(aggregate_type) > 64:
            raise ValidationError(
                message="aggregate_type 非法（1-64）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not event_type.strip() or len(event_type) > 64:
            raise ValidationError(
                message="event_type 非法（1-64）", reason=ReasonCode.VALIDATION_FAILED
            )
        if aggregate_revision < 1:
            raise ValidationError(
                message="aggregate_revision 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not destination.strip() or len(destination) > 128:
            raise ValidationError(
                message="destination 非法（1-128）", reason=ReasonCode.VALIDATION_FAILED
            )

        eid = _id("evt")
        now = datetime.now(UTC)
        kind, key = _scope(tenant_id, workspace_id, library_id)
        available = now + timedelta(seconds=delay_seconds)

        result = await session.execute(
            text(
                f"""
                INSERT INTO {self.table} (
                    event_id, tenant_id, workspace_id, library_id,
                    aggregate_type, aggregate_id, aggregate_revision,
                    event_type, schema_version, destination, payload,
                    status, available_at, attempts,
                    delivery_lease_token, lease_until, sent_at, last_error,
                    created_at, updated_at, revision,
                    scope_kind, scope_key, business_node_id
                )
                SELECT
                    :eid, :t, :w, :lib,
                    :atype, :aid, :arev,
                    :etype, :sver, :dest, CAST(:payload AS JSON),
                    'pending', :avail, 0,
                    NULL, NULL, NULL, NULL,
                    :now, :now, 1,
                    :skind, :skey, :node
                 FROM DUAL
                 WHERE NOT EXISTS (
                     SELECT 1 FROM {self.table}
                      WHERE scope_key = :skey AND aggregate_type = :atype
                        AND aggregate_id = :aid AND aggregate_revision = :arev
                        AND event_type = :etype
                 )
                """
            ),
            {
                "eid": eid,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "atype": aggregate_type,
                "aid": aggregate_id,
                "arev": aggregate_revision,
                "etype": event_type,
                "sver": schema_version,
                "dest": destination,
                "payload": _j(payload),
                "avail": to_db_naive(available),
                "now": to_db_naive(now),
                "skind": kind,
                "skey": key,
                "node": business_node_id,
            },
        )

        appended = (result.rowcount or 0) == 1
        if not appended:
            log.info(
                "outbox 事件已存在（幂等命中）",
                extra=log_extra(event_name="outbox.append.idempotent"),
            )
        return {"event_id": eid, "appended": appended}

    async def claim_batch(
        self,
        session: AsyncSession,
        *,
        limit: int = 50,
        lease_seconds: int = 60,
        statuses: tuple[str, ...] = ("pending", "failed"),
    ) -> list[dict]:
        """**领取一批待投递事件**（control 进程调用）。

        ## 租约机制

        领取时写 ``delivery_lease_token`` 与 ``lease_until``。
        租约到期后其他进程可重新领取——**崩溃的派发者不会永久占住事件**。

        ## 认领条件

        1. ``status IN (pending, failed)``
        2. ``available_at <= now``（支持延迟投递与重试退避）
        3. ``lease_until IS NULL OR lease_until < now``（未被他人持有）
        """
        if limit <= 0 or limit > 500:
            raise ValidationError(
                message="limit 必须在 1-500", reason=ReasonCode.VALIDATION_FAILED
            )
        for s in statuses:
            if s not in OUTBOX_STATUS:
                raise ValidationError(
                    message=f"非法状态 {s}", reason=ReasonCode.VALIDATION_FAILED
                )

        now = datetime.now(UTC)
        token = str(uuid.uuid4())
        placeholders = ", ".join(f":st{i}" for i in range(len(statuses)))
        params: dict[str, Any] = {
            "now": to_db_naive(now),
            "until": to_db_naive(now + timedelta(seconds=lease_seconds)),
            "tok": token,
            "lim": limit,
        }
        params.update({f"st{i}": s for i, s in enumerate(statuses)})

        # 先选中 id，再按 id 更新（避免 MySQL 的 UPDATE...LIMIT 不确定性）
        id_rows = (
            await session.execute(
                text(
                    f"""
                    SELECT event_id FROM {self.table}
                     WHERE status IN ({placeholders})
                       AND available_at <= :now
                       AND (lease_until IS NULL OR lease_until < :now)
                     ORDER BY available_at, created_at
                     LIMIT :lim
                    """
                ),
                params,
            )
        ).scalars().all()

        if not id_rows:
            return []

        id_params = dict(params)
        id_params.update({f"id{i}": v for i, v in enumerate(id_rows)})
        id_placeholders = ", ".join(f":id{i}" for i in range(len(id_rows)))

        # 条件 UPDATE：WHERE 必须重带领取条件（status/available_at/lease），
        # 否则并发 dispatcher 会在 SELECT 之后覆盖彼此刚写下的租约
        # （甚至把已 sent 的事件改回 sending 再投一次）。rowcount 只反映
        # 本次真正抢到的行；后续按 delivery_lease_token = :tok 查回天然只含它们。
        updated = await session.execute(
            text(
                f"""
                UPDATE {self.table}
                   SET status = 'sending',
                       delivery_lease_token = :tok,
                       lease_until = :until,
                       attempts = attempts + 1,
                       updated_at = :now,
                       revision = revision + 1
                 WHERE event_id IN ({id_placeholders})
                   AND status IN ({placeholders})
                   AND available_at <= :now
                   AND (lease_until IS NULL OR lease_until < :now)
                """
            ),
            id_params,
        )
        if (updated.rowcount or 0) == 0:
            return []

        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT event_id, aggregate_type, aggregate_id,
                           aggregate_revision, event_type, schema_version,
                           destination, payload, attempts, tenant_id,
                           scope_kind, scope_key
                      FROM {self.table}
                     WHERE event_id IN ({id_placeholders})
                       AND delivery_lease_token = :tok
                     ORDER BY available_at, created_at
                    """
                ),
                id_params,
            )
        ).mappings().all()

        return [
            {
                **dict(r),
                "payload": _json_out(r["payload"]),
                "lease_token": token,
            }
            for r in rows
        ]

    async def mark_sent(
        self,
        session: AsyncSession,
        *,
        event_id: str,
        lease_token: str,
    ) -> None:
        """标记已投递。

        **必须校验 ``lease_token``**：只有持有租约的进程才能标记，
        防止租约过期后原持有者误标（此时事件可能已被别人重发）。
        """
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                f"""
                UPDATE {self.table}
                   SET status = 'sent', sent_at = :now,
                       delivery_lease_token = NULL, lease_until = NULL,
                       last_error = NULL,
                       updated_at = :now, revision = revision + 1
                 WHERE event_id = :eid AND delivery_lease_token = :tok
                """
            ),
            {"eid": event_id, "tok": lease_token, "now": to_db_naive(now)},
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="租约已失效（可能已被其他进程接手），本次投递结果不可采用"
            )

    async def mark_failed(
        self,
        session: AsyncSession,
        *,
        event_id: str,
        lease_token: str,
        error: str,
        retry_after_seconds: int = 0,
        max_attempts: int = 10,
    ) -> str:
        """标记投递失败。返回新状态（``failed`` 或 ``dead``）。

        **超过 ``max_attempts`` 转 ``dead``**：不再自动重试，
        需要人工介入（这是「毒消息」保护——防止一条坏消息无限重试拖垮队列）。
        """
        now = datetime.now(UTC)
        cur = (
            await session.execute(
                text(
                    f"SELECT attempts FROM {self.table} "
                    "WHERE event_id = :eid AND delivery_lease_token = :tok"
                ),
                {"eid": event_id, "tok": lease_token},
            )
        ).scalar()

        if cur is None:
            raise ConflictError(message="租约已失效，无法标记失败")

        attempts = int(cur)
        new_status = "dead" if attempts >= max_attempts else "failed"
        available = now + timedelta(seconds=retry_after_seconds)

        result = await session.execute(
            text(
                f"""
                UPDATE {self.table}
                   SET status = :status, last_error = :err,
                       available_at = :avail,
                       delivery_lease_token = NULL, lease_until = NULL,
                       updated_at = :now, revision = revision + 1
                 WHERE event_id = :eid AND delivery_lease_token = :tok
                """
            ),
            {
                "eid": event_id,
                "tok": lease_token,
                "status": new_status,
                "err": error[:512],
                "avail": to_db_naive(available),
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="租约已失效")

        if new_status == "dead":
            log.warning(
                "outbox 事件转入死信",
                extra=log_extra(event_name="outbox.event.dead"),
            )
        return new_status

    async def list_by_aggregate(
        self,
        session: AsyncSession,
        *,
        aggregate_type: str,
        aggregate_id: str,
        limit: int = 100,
    ) -> list[dict]:
        """查某聚合的全部事件（**重放/排障用**）。"""
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT event_id, aggregate_revision, event_type, status,
                           destination, attempts, sent_at, last_error, created_at
                      FROM {self.table}
                     WHERE aggregate_type = :atype AND aggregate_id = :aid
                     ORDER BY aggregate_revision, created_at
                     LIMIT :lim
                    """
                ),
                {"atype": aggregate_type, "aid": aggregate_id, "lim": limit},
            )
        ).mappings().all()
        return [
            {
                **dict(r),
                "sent_at": ensure_utc(r["sent_at"]),
                "created_at": ensure_utc(r["created_at"]),
            }
            for r in rows
        ]


class InboxRepository:
    """消费端收件回执（去重）。

    ## 核心保证

    ``(scope_key, source_service, consumer_name, event_id)`` 唯一——
    **同一消费者对同一事件只处理一次**。

    这是「至少一次投递」能变成「恰好一次处理」的关键。
    """

    def __init__(self, module: str) -> None:
        self.table = _table(module, "inbox_receipt")
        self.module = module

    async def begin(
        self,
        session: AsyncSession,
        *,
        event_id: str,
        source_service: str,
        consumer_name: str,
        payload: dict,
        tenant_id: str | None = None,
        workspace_id: str | None = None,
        library_id: str | None = None,
    ) -> dict:
        """**尝试占位**。返回 ``{"claimed": bool, "receipt_id": ...}``。

        - ``claimed=True`` → 首次处理，调用方应执行业务逻辑
        - ``claimed=False`` → 已处理过，调用方应跳过

        **必须在业务事务内调用**：若业务失败回滚，收据也回滚，
        下次重投时可重新处理（这是正确的语义）。
        """
        rid = _id("rcp")
        now = datetime.now(UTC)
        kind, key = _scope(tenant_id, workspace_id, library_id)

        result = await session.execute(
            text(
                f"""
                INSERT INTO {self.table} (
                    receipt_id, tenant_id, consumer_name, event_id,
                    source_service, payload_hash, status, result_ref,
                    processed_at, created_at, updated_at, revision,
                    scope_kind, scope_key
                )
                SELECT
                    :rid, :t, :cname, :eid,
                    :svc, :phash, 'received', NULL,
                    NULL, :now, :now, 1,
                    :skind, :skey
                 FROM DUAL
                 WHERE NOT EXISTS (
                     SELECT 1 FROM {self.table}
                      WHERE scope_key = :skey AND source_service = :svc
                        AND consumer_name = :cname AND event_id = :eid
                 )
                """
            ),
            {
                "rid": rid,
                "t": tenant_id,
                "cname": consumer_name,
                "eid": event_id,
                "svc": source_service,
                "phash": payload_hash(payload),
                "now": to_db_naive(now),
                "skind": kind,
                "skey": key,
            },
        )

        claimed = (result.rowcount or 0) == 1
        if not claimed:
            existing = (
                await session.execute(
                    text(
                        f"""
                        SELECT receipt_id, status, result_ref FROM {self.table}
                         WHERE scope_key = :skey AND source_service = :svc
                           AND consumer_name = :cname AND event_id = :eid
                         LIMIT 1
                        """
                    ),
                    {"skey": key, "svc": source_service, "cname": consumer_name, "eid": event_id},
                )
            ).mappings().first()
            return {
                "claimed": False,
                "receipt_id": existing["receipt_id"] if existing else None,
                "status": existing["status"] if existing else None,
                "result_ref": existing["result_ref"] if existing else None,
            }

        return {"claimed": True, "receipt_id": rid, "status": "received", "result_ref": None}

    async def mark_processed(
        self,
        session: AsyncSession,
        *,
        receipt_id: str,
        result_ref: str | None = None,
    ) -> None:
        """标记处理完成。"""
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                f"""
                UPDATE {self.table}
                   SET status = 'processed', result_ref = :rref,
                       processed_at = :now, updated_at = :now,
                       revision = revision + 1
                 WHERE receipt_id = :rid AND status = 'received'
                """
            ),
            {"rid": receipt_id, "rref": result_ref, "now": to_db_naive(now)},
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="收据状态不允许标记完成")

    async def mark_failed(
        self, session: AsyncSession, *, receipt_id: str, result_ref: str | None = None
    ) -> None:
        now = datetime.now(UTC)
        await session.execute(
            text(
                f"""
                UPDATE {self.table}
                   SET status = 'failed', result_ref = :rref,
                       processed_at = :now, updated_at = :now,
                       revision = revision + 1
                 WHERE receipt_id = :rid AND status = 'received'
                """
            ),
            {"rid": receipt_id, "rref": result_ref, "now": to_db_naive(now)},
        )


class IdempotencyRepository:
    """请求级幂等记录。

    ## 与 Inbox 的区别

    | 项 | Inbox | 幂等记录 |
    | --- | --- | --- |
    | 防什么 | 消息重复投递 | **客户端重试** |
    | 键 | ``event_id`` | ``(caller, operation, key_hash)`` |
    | 存什么 | 收据 | **缓存的 HTTP 响应** |

    ## 三段式：占位 → 执行 → 记结果

    1. ``begin()`` 占位（``in_progress`` + 租约）
    2. 执行业务
    3. ``commit_result()`` 记响应

    若执行中崩溃，租约到期后其他请求可接管。
    """

    def __init__(self, module: str) -> None:
        self.table = _table(module, "idempotency_record")
        self.module = module

    async def begin(
        self,
        session: AsyncSession,
        *,
        caller_service: str,
        operation: str,
        idempotency_key: str,
        request_payload: dict,
        tenant_id: str | None = None,
        workspace_id: str | None = None,
        library_id: str | None = None,
        ttl_hours: int = 24,
        lease_seconds: int = 60,
    ) -> dict:
        """尝试占位。

        返回 ``{"state": "claimed" | "replay" | "in_flight" | "mismatch", ...}``。

        | state | 含义 |
        | --- | --- |
        | ``claimed`` | 首次，可执行 |
        | ``replay`` | 已成功，返回缓存的响应 |
        | ``in_flight`` | 别人正在执行 |
        | ``mismatch`` | 同 key 但请求体不同（**必须拒绝**） |

        ``mismatch`` 是最重要的一条：同 key 不同请求体是**客户端 bug**，
        若放行会导致「用旧响应回新请求」的诡异问题。
        """
        if not caller_service.strip() or not operation.strip():
            raise ValidationError(
                message="caller_service 与 operation 不能为空",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not idempotency_key.strip():
            raise ValidationError(
                message="idempotency_key 不能为空",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if len(idempotency_key) > 255:
            raise ValidationError(
                message="idempotency_key 超过 255 字符",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        khash = hashlib.sha256(idempotency_key.encode("utf-8")).digest()
        rhash = payload_hash(request_payload)
        kind, key = _scope(tenant_id, workspace_id, library_id)
        now = datetime.now(UTC)
        rid = _id("idem")
        token = str(uuid.uuid4())

        existing = (
            await session.execute(
                text(
                    f"""
                    SELECT record_id, status, request_hash, response_ref,
                           http_status, owner_token, lease_until
                      FROM {self.table}
                     WHERE scope_key = :skey AND caller_service = :svc
                       AND operation = :op AND key_hash = :kh
                     LIMIT 1
                    """
                ),
                {"skey": key, "svc": caller_service, "op": operation, "kh": khash},
            )
        ).mappings().first()

        if existing is not None:
            # 请求体必须一致
            if bytes(existing["request_hash"]) != rhash:
                log.warning(
                    "幂等键复用于不同请求体",
                    extra=log_extra(event_name="idem.mismatch"),
                )
                return {
                    "state": "mismatch",
                    "record_id": existing["record_id"],
                }

            if existing["status"] == "succeeded":
                return {
                    "state": "replay",
                    "record_id": existing["record_id"],
                    "http_status": existing["http_status"],
                    "response": _json_out(existing["response_ref"]),
                }

            # 检查租约是否过期
            lease = ensure_utc(existing["lease_until"])
            if lease is not None and lease > now:
                return {"state": "in_flight", "record_id": existing["record_id"]}

            # 租约过期（原执行者崩溃）：接管
            await session.execute(
                text(
                    f"""
                    UPDATE {self.table}
                       SET status = 'in_progress', owner_token = :tok,
                           lease_until = :until, updated_at = :now,
                           revision = revision + 1
                     WHERE record_id = :rid
                    """
                ),
                {
                    "rid": existing["record_id"],
                    "tok": token,
                    "until": to_db_naive(now + timedelta(seconds=lease_seconds)),
                    "now": to_db_naive(now),
                },
            )
            return {
                "state": "claimed",
                "record_id": existing["record_id"],
                "owner_token": token,
                "taken_over": True,
            }

        await session.execute(
            text(
                f"""
                INSERT INTO {self.table} (
                    record_id, tenant_id, caller_service, operation, key_hash,
                    raw_key, request_hash, status, owner_token, lease_until,
                    http_status, response_ref, expires_at, created_at, updated_at,
                    revision, scope_kind, scope_key
                ) VALUES (
                    :rid, :t, :svc, :op, :kh,
                    :rkey, :rhash, 'in_progress', :tok,
                    :until, NULL, NULL, :exp, :now, :now,
                    1, :skind, :skey
                )
                """
            ),
            {
                "rid": rid,
                "t": tenant_id,
                "svc": caller_service,
                "op": operation,
                "kh": khash,
                "rkey": idempotency_key,
                "rhash": rhash,
                "tok": token,
                "until": to_db_naive(now + timedelta(seconds=lease_seconds)),
                "exp": to_db_naive(now + timedelta(hours=ttl_hours)),
                "now": to_db_naive(now),
                "skind": kind,
                "skey": key,
            },
        )
        return {
            "state": "claimed",
            "record_id": rid,
            "owner_token": token,
            "taken_over": False,
        }

    async def commit_result(
        self,
        session: AsyncSession,
        *,
        record_id: str,
        owner_token: str,
        http_status: int,
        response: dict | None = None,
        success: bool = True,
    ) -> None:
        """记结果。``success=False`` 时状态为 ``failed``（可被重试）。"""
        if not (100 <= http_status <= 599):
            raise ValidationError(
                message="http_status 必须在 100-599",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                f"""
                UPDATE {self.table}
                   SET status = :st, http_status = :hs,
                       response_ref = CAST(:resp AS JSON),
                       owner_token = NULL, lease_until = NULL,
                       updated_at = :now, revision = revision + 1
                 WHERE record_id = :rid AND owner_token = :tok
                """
            ),
            {
                "rid": record_id,
                "tok": owner_token,
                "st": "succeeded" if success else "failed",
                "hs": http_status,
                "resp": _j(response or {}),
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="占位已失效（租约被接管），结果不可写入")

    async def purge_expired(
        self, session: AsyncSession, *, batch: int = 1000
    ) -> int:
        """清理过期记录（定时任务调用）。返回删除条数。

        **为什么必须清理**：幂等记录会无限增长。
        过期后重放已无意义（TTL 已过），可安全删除。
        """
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                f"""
                DELETE FROM {self.table}
                 WHERE expires_at < :now
                 LIMIT :lim
                """
            ),
            {"now": to_db_naive(now), "lim": batch},
        )
        return int(result.rowcount or 0)
