"""运维三件套通用仓储：告警 / 死信 / 配置（9 模块 × 4 表 = 36 张）。

真库反查（2026-12-11）确认 9 个模块的同名表**列结构完全一致**：

| 表 | 模块数 | 关键唯一键 |
| --- | --- | --- |
| `{mod}_alert_record` | 9 | ``uk (scope_key, dedup_key)`` |
| `{mod}_dead_letter` | 9 | ``uk (scope_key, source_service, consumer_name, source_message_id)`` |
| `{mod}_configuration_version` | 9 | ``uk (owner_code, config_key, scope_key, version_no)`` |
| `{mod}_configuration_binding` | 9 | ``uk (owner_code, config_key, scope_key)`` |

## 四个核心设计

### 1. 告警按 ``dedup_key`` 聚合而不是每次新建

``uk (scope_key, dedup_key)`` + ``occurrences`` 计数。

**问题**：一个供应商超时如果每分钟告警一条，一天 1440 条，
运维会把整个告警面板关掉——比没有告警更糟。

**做法**：``dedup_key`` 由「告警类型 + 主体」派生。同 key 再来时
只 ``occurrences += 1`` 并更新 ``last_seen_at``，不新建行。
这样「一个问题一直存在」显示为「1 条告警，发生 1440 次」。

### 2. ``scope_key`` 在 alert/dead_letter 上是**普通列**，在 configuration 上是**生成列**

这是真库里两组表的关键差异，**踩错会 3105**：

| 表组 | ``scope_key`` | 谁写 |
| --- | --- | --- |
| `alert_record` / `dead_letter` | 普通列 | 应用写 |
| `configuration_version` / `configuration_binding` | **STORED GENERATED** | 数据库从 ``scope_kind`` 派生 |

生成列的 CASE 是：

```sql
case scope_kind
  when 'platform'      then 'platform'
  when 'tenant'        then concat('tenant:', tenant_id)
  when 'workspace'     then concat('workspace:', workspace_id)
  when 'library'       then concat('library:', library_id)
  when 'business_node' then concat('node:', business_node_id)
end
```

**绝不能显式写 ``scope_key``**——MySQL 报 3105。所以配置类仓储
的 INSERT 必须省略该列。

### 3. 死信必须保留 ``payload`` 原文才能重放

``payload_hash`` 用于「重放前校验原文未变」；``replay_command_id``
保证重放幂等（同一死信不能重放两次产生两份效果）。

### 4. 配置用「版本 + 绑定指针」，不直接改配置行

| 表 | 角色 |
| --- | --- |
| ``configuration_version`` | **不可变**的历史版本链（``version_no`` 递增） |
| ``configuration_binding`` | 指向当前 ``active_version_id`` 的**单行指针** |

改配置 = 新建 version + 移动 binding 指针，**不是 UPDATE 原行**。

这样：
- 任何时刻都能回到任意历史版本（审计/回滚）
- ``next_version_no`` 在 binding 上，保证版本号不重用
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.db import ensure_utc, to_db_naive
from sparkrise.common.db_cas import CasSpec, cas_update
from sparkrise.common.observability.logging import get_logger, log_extra

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("ops")

#: 允许的模块（表名前缀）。白名单防注入。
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

#: 告警的 ``scope_kind``（`26`：tenant / platform）
#: 告警是「谁出问题了」，只有「某租户」或「平台级」两种。
ALERT_SCOPE_KINDS: frozenset[str] = frozenset({"tenant", "platform"})

#: 配置的 ``scope_kind``（`26`：5 种，与生成列的 CASE 严格对应）
#: **必须与 DDL 生成列的分支完全一致**，多一个值会算出 NULL。
CONFIG_SCOPE_KINDS: frozenset[str] = frozenset(
    {"platform", "tenant", "workspace", "library", "business_node"}
)

#: 告警严重度
SEVERITIES: frozenset[str] = frozenset({"info", "warning", "critical"})

#: 告警状态
ALERT_STATUS: frozenset[str] = frozenset({"open", "acknowledged", "resolved"})

#: 告警投递状态（是否已推给通知渠道）
DELIVERY_STATUS: frozenset[str] = frozenset(
    {"pending", "sent", "failed", "suppressed"}
)

#: 死信状态
DEAD_STATUS: frozenset[str] = frozenset({"pending", "replayed", "discarded"})

#: 配置版本状态
CONFIG_STATUS: frozenset[str] = frozenset({"draft", "active", "retired"})


def _check_module(module: str) -> None:
    if module not in MODULES:
        raise ValidationError(
            message=f"未知模块 {module}；允许 {sorted(MODULES)}",
            reason=ReasonCode.VALIDATION_FAILED,
        )


def _table(module: str, suffix: str) -> str:
    _check_module(module)
    return f"{module}_{suffix}"


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


def _j(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        default=lambda o: o.isoformat() if isinstance(o, datetime) else str(o),
    )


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


def _hash32(data: Any) -> bytes:
    raw = data if isinstance(data, (bytes, bytearray)) else _j(data).encode("utf-8")
    return hashlib.sha256(raw).digest()


def compute_scope_key(
    scope_kind: str, *, tenant_id: str | None = None,
    workspace_id: str | None = None, library_id: str | None = None,
    business_node_id: str | None = None,
) -> str:
    """按 DDL 生成列的 CASE **在应用层重算一次** ``scope_key``。

    ## 为什么应用层还要算

    生成列由 DB 算，但**告警与死信的 ``scope_key`` 是普通列**，
    必须应用写。而且应用层算出来才能在做「同 key 聚合」查询时
    传参——不可能先插再查。

    这里刻意与 DDL 的 CASE 保持**逐字对应**，任何不一致都会导致
    「应用写的 key」与「DB 算的 key」不同，两条数据永远聚合不到一起。
    """
    k = scope_kind.strip()
    if k == "platform":
        return "platform"
    if k == "tenant":
        if not tenant_id:
            raise ValidationError(
                message="scope_kind=tenant 时 tenant_id 必填",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        return f"tenant:{tenant_id}"
    if k == "workspace":
        if not workspace_id:
            raise ValidationError(
                message="scope_kind=workspace 时 workspace_id 必填",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        return f"workspace:{workspace_id}"
    if k == "library":
        if not library_id:
            raise ValidationError(
                message="scope_kind=library 时 library_id 必填",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        return f"library:{library_id}"
    if k == "business_node":
        if not business_node_id:
            raise ValidationError(
                message="scope_kind=business_node 时 business_node_id 必填",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        return f"node:{business_node_id}"
    raise ValidationError(
        message=f"非法 scope_kind {scope_kind}；允许 {sorted(CONFIG_SCOPE_KINDS)}",
        reason=ReasonCode.VALIDATION_FAILED,
    )


class AlertRepository:
    """告警（``{mod}_alert_record``）。**按 dedup_key 聚合，不刷屏**。"""

    def __init__(self, module: str) -> None:
        self.module = module
        self.table = _table(module, "alert_record")

    async def raise_alert(
        self,
        session: AsyncSession,
        *,
        alert_type: str,
        owner_service: str,
        dedup_payload: dict,
        detail: dict,
        severity: str = "warning",
        scope_kind: str = "tenant",
        tenant_id: str | None = None,
        workspace_id: str | None = None,
        library_id: str | None = None,
        run_ref: str | None = None,
        trace_id: str | None = None,
        business_node_id: str | None = None,
    ) -> dict:
        """发起或**聚合**一条告警。

        ## 为什么必须聚合

        一个持续故障如果每次检测都发一条，一天能刷 1440 条，
        运维会把告警面板关掉——**比没有告警更糟**。

        所以 ``uk (scope_key, dedup_key)``：同 key 再来只是
        ``occurrences += 1``，行数不变。

        ``dedup_key`` 由 ``dedup_payload`` 规范化 hash 得到。
        **不要用 ``alert_type`` 当 key**——同一类型可能对应多个主体
        （哪个用户的哪个任务），会全部聚成一条，失去定位能力。

        ## 已 resolved 的告警再触发要复活

        ``status`` 从 ``resolved`` 变回 ``open``，并清 ``resolved_at``。
        否则「修好了又坏」会一直显示为已解决。
        """
        if severity not in SEVERITIES:
            raise ValidationError(
                message=f"非法 severity {severity}；允许 {sorted(SEVERITIES)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if scope_kind not in ALERT_SCOPE_KINDS:
            raise ValidationError(
                message=f"非法告警 scope_kind {scope_kind}；"
                f"允许 {sorted(ALERT_SCOPE_KINDS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not alert_type.strip():
            raise ValidationError(
                message="alert_type 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if not owner_service.strip():
            raise ValidationError(
                message="owner_service 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if scope_kind == "tenant" and not tenant_id:
            raise ValidationError(
                message="告警 scope_kind=tenant 时 tenant_id 必填",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        skey = compute_scope_key(
            scope_kind,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            library_id=library_id,
            business_node_id=business_node_id,
        )
        dkey = _hash32(dedup_payload)
        now = datetime.now(UTC)

        existing = (
            await session.execute(
                text(
                    f"SELECT alert_id, status, occurrences, revision FROM {self.table}"
                    f" WHERE scope_key = :sk AND dedup_key = :dk LIMIT 1"
                ),
                {"sk": skey, "dk": dkey},
            )
        ).mappings().first()
        if existing:
            await session.execute(
                text(
                    # **CASE 里的 status 必须判定两次且顺序要对**：
                    # MySQL 的 SET 子句右侧引用的是**本行当前值**，
                    # 但同一语句里前后赋值会互相影响——先改 status 再判
                    # resolved_at 就会读到新的 'open'，导致 resolved_at 清不掉。
                    # 所以 resolved_at 的 CASE 必须放在 status 的 CASE **之前**。
                    f"UPDATE {self.table}"
                    f"   SET occurrences = occurrences + 1,"
                    f"       last_seen_at = :now,"
                    f"       resolved_at = CASE WHEN status = 'resolved' THEN NULL"
                    f"                         ELSE resolved_at END,"
                    f"       status = CASE WHEN status = 'resolved' THEN 'open'"
                    f"                    ELSE status END,"
                    f"       updated_at = :now, revision = revision + 1"
                    f" WHERE scope_key = :sk AND dedup_key = :dk"
                ),
                {"sk": skey, "dk": dkey, "now": to_db_naive(now)},
            )
            log.info(
                "告警聚合（同类再次发生）",
                extra=log_extra(
                    event_name="ops.alert.aggregated",
                    operation_id=str(existing["alert_id"]),
                ),
            )
            return {
                "alert_id": str(existing["alert_id"]),
                "created": False,
                "revived": str(existing["status"]) == "resolved",
            }

        aid = _new_id("alert")
        await session.execute(
            text(
                f"""
                INSERT INTO {self.table} (
                    tenant_id, workspace_id, library_id, alert_id, alert_type,
                    detail, created_at, updated_at, revision, owner_service,
                    run_ref, dedup_key, severity, status, delivery_status,
                    occurrences, first_seen_at, last_seen_at, resolved_at,
                    trace_id, scope_kind, scope_key, run_owner_service,
                    business_node_id
                ) VALUES (
                    :t, :w, :lib, :aid, :atype,
                    CAST(:detail AS JSON), :now, :now, 1, :osvc,
                    :rref, :dk, :sev, 'open', 'pending',
                    1, :now, :now, NULL,
                    :trace, :skind, :skey, :osvc,
                    :node
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "aid": aid,
                "atype": alert_type[:512],
                "detail": _j(detail),
                "now": to_db_naive(now),
                "osvc": owner_service,
                "rref": run_ref,
                "dk": dkey,
                "sev": severity,
                "trace": trace_id,
                "skind": scope_kind,
                "skey": skey,
                "node": business_node_id,
            },
        )
        return {"alert_id": aid, "created": True, "revived": False}

    async def acknowledge(
        self, session: AsyncSession, *, alert_id: str, expected_revision: int
    ) -> None:
        """确认告警（人已看到，但未解决）。"""
        spec = CasSpec(
            table=self.table,
            scope={"alert_id": alert_id},
            assignments={"status": "acknowledged"},
            extra_where=["status = 'open'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="告警不是 open 状态或已被修改",
        )

    async def resolve(
        self, session: AsyncSession, *, alert_id: str, expected_revision: int
    ) -> None:
        spec = CasSpec(
            table=self.table,
            scope={"alert_id": alert_id},
            assignments={"status": "resolved", "resolved_at": to_db_naive(datetime.now(UTC))},
            extra_where=["status <> 'resolved'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="告警已解决或已被修改",
        )

    async def mark_delivered(
        self,
        session: AsyncSession,
        *,
        alert_id: str,
        expected_revision: int,
        ok: bool,
    ) -> None:
        """标记投递结果。

        **``suppressed`` 是一个有效状态**：低优先级告警在
        「已有一条 critical 同类告警」时不再单独推送，避免重复打扰。
        """
        spec = CasSpec(
            table=self.table,
            scope={"alert_id": alert_id},
            assignments={"delivery_status": "sent" if ok else "failed"},
            extra_where=["delivery_status = 'pending'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="告警投递状态不是 pending 或已被修改",
        )

    async def list_active(
        self,
        session: AsyncSession,
        *,
        scope_key: str | None = None,
        severity: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        """列出未解决的告警（看板用）。"""
        where = ["status <> 'resolved'"]
        params: dict[str, Any] = {"lim": int(limit)}
        if scope_key:
            where.append("scope_key = :sk")
            params["sk"] = scope_key
        if severity:
            if severity not in SEVERITIES:
                raise ValidationError(
                    message=f"非法 severity {severity}",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            where.append("severity = :sev")
            params["sev"] = severity
        rows = (
            await session.execute(
                text(
                    f"SELECT alert_id, alert_type, severity, status,"
                    f" delivery_status, occurrences, first_seen_at, last_seen_at,"
                    f" scope_key, owner_service"
                    f"  FROM {self.table} WHERE {' AND '.join(where)}"
                    f" ORDER BY last_seen_at DESC LIMIT :lim"
                ),
                params,
            )
        ).mappings().all()
        return [
            {
                **dict(r),
                "first_seen_at": ensure_utc(r["first_seen_at"]),
                "last_seen_at": ensure_utc(r["last_seen_at"]),
            }
            for r in rows
        ]


class DeadLetterRepository:
    """死信（``{mod}_dead_letter``）。**保留原文才能重放**。"""

    def __init__(self, module: str) -> None:
        self.module = module
        self.table = _table(module, "dead_letter")

    async def park(
        self,
        session: AsyncSession,
        *,
        source_message_id: str,
        source_service: str,
        consumer_name: str,
        task_type: str,
        ref_id: str,
        payload: dict,
        error_code: str,
        message_schema_version: int = 1,
        scope_kind: str = "tenant",
        tenant_id: str | None = None,
        workspace_id: str | None = None,
        library_id: str | None = None,
        run_id: str | None = None,
        attempt_id: str | None = None,
        run_owner_service: str | None = None,
        legacy_queue_ref: str | None = None,
        business_node_id: str | None = None,
    ) -> dict:
        """把一条失败消息收进死信。

        ## ``payload`` 原文必须存

        没有原文就无法重放。只存 ``payload_hash`` 只能校验，
        不能重放——那这条死信就永远只能是「一条无法处理的记录」。

        ## 同一消息不能重复入死信

        ``uk (scope_key, source_service, consumer_name, source_message_id)``
        ——消费方重试彻底失败后再调用一次，不应产生两条死信。
        """
        if not source_message_id.strip():
            raise ValidationError(
                message="source_message_id 不能为空",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if scope_kind not in ALERT_SCOPE_KINDS:
            raise ValidationError(
                message=f"非法 scope_kind {scope_kind}；允许 {sorted(ALERT_SCOPE_KINDS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if message_schema_version < 1:
            raise ValidationError(
                message="message_schema_version 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        skey = compute_scope_key(
            scope_kind,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            library_id=library_id,
            business_node_id=business_node_id,
        )
        now = datetime.now(UTC)
        phash = _hash32(payload)

        existing = (
            await session.execute(
                text(
                    f"SELECT dead_id, status, revision FROM {self.table}"
                    f" WHERE scope_key = :sk AND source_service = :ss"
                    f"   AND consumer_name = :cn AND source_message_id = :sm"
                    f" LIMIT 1"
                ),
                {
                    "sk": skey, "ss": source_service,
                    "cn": consumer_name, "sm": source_message_id,
                },
            )
        ).mappings().first()
        if existing:
            return {
                "dead_id": str(existing["dead_id"]),
                "status": str(existing["status"]),
                "revision": int(existing["revision"]),
                "duplicate": True,
            }

        did = _new_id("dead")
        await session.execute(
            text(
                f"""
                INSERT INTO {self.table} (
                    tenant_id, workspace_id, library_id, dead_id,
                    source_message_id, task_type, ref_id, payload, error_code,
                    failed_at, created_at, updated_at, revision,
                    source_service, consumer_name, run_id, attempt_id,
                    message_schema_version, payload_hash, replay_command_id,
                    status, resolved_at, scope_kind, scope_key,
                    run_owner_service, legacy_queue_ref, business_node_id
                ) VALUES (
                    :t, :w, :lib, :did,
                    :smid, :ttype, :ref, CAST(:payload AS JSON), :ec,
                    :now, :now, :now, 1,
                    :ssvc, :cname, :rid, :aid,
                    :sver, :phash, NULL,
                    'pending', NULL, :skind, :skey,
                    :rosvc, :lqr, :node
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "did": did,
                "smid": source_message_id,
                "ttype": task_type[:512],
                "ref": ref_id,
                "payload": _j(payload),
                "ec": error_code[:512],
                "now": to_db_naive(now),
                "ssvc": source_service,
                "cname": consumer_name,
                "rid": run_id,
                "aid": attempt_id,
                "sver": message_schema_version,
                "phash": phash,
                "skind": scope_kind,
                "skey": skey,
                "rosvc": run_owner_service,
                "lqr": legacy_queue_ref,
                "node": business_node_id,
            },
        )
        return {"dead_id": did, "status": "pending", "revision": 1, "duplicate": False}

    async def get_payload(
        self, session: AsyncSession, *, dead_id: str
    ) -> dict | None:
        """取死信原文 + 校验 hash。

        调用方**必须**先用 ``payload_hash`` 校验原文未被篡改，
        再决定是否重放。返回 ``verified`` 供调用方判断。
        """
        row = (
            await session.execute(
                text(
                    f"SELECT dead_id, payload, payload_hash, status,"
                    f" replay_command_id, task_type, source_service, consumer_name"
                    f"  FROM {self.table} WHERE dead_id = :d"
                ),
                {"d": dead_id},
            )
        ).mappings().first()
        if not row:
            return None
        payload = _json_out(row["payload"])
        actual = _hash32(payload)
        expected = bytes(row["payload_hash"])
        return {
            "dead_id": str(row["dead_id"]),
            "payload": payload,
            "status": str(row["status"]),
            "task_type": row["task_type"],
            "source_service": row["source_service"],
            "consumer_name": row["consumer_name"],
            "replay_command_id": row["replay_command_id"],
            "verified": actual == expected,
            "expected_hash": expected.hex(),
            "actual_hash": actual.hex(),
        }

    async def mark_replayed(
        self,
        session: AsyncSession,
        *,
        dead_id: str,
        replay_command_id: str,
        expected_revision: int,
    ) -> None:
        """标记已重放。

        ``uk (tenant, replay_command_id)`` 在表上不存在，所以幂等
        靠这里 ``status = 'pending'`` 的条件：同一条死信第二次重放
        会因状态已变而被拒。
        """
        if not replay_command_id.strip():
            raise ValidationError(
                message="replay_command_id 不能为空（重放必须幂等）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        spec = CasSpec(
            table=self.table,
            scope={"dead_id": dead_id},
            assignments={
                "status": "replayed",
                "replay_command_id": replay_command_id,
                "resolved_at": to_db_naive(datetime.now(UTC)),
            },
            extra_where=["status = 'pending'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="死信不是 pending 状态或已被重放",
        )

    async def discard(
        self, session: AsyncSession, *, dead_id: str, expected_revision: int
    ) -> None:
        spec = CasSpec(
            table=self.table,
            scope={"dead_id": dead_id},
            assignments={
                "status": "discarded",
                "resolved_at": to_db_naive(datetime.now(UTC)),
            },
            extra_where=["status = 'pending'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="死信不是 pending 状态或已被处理",
        )

    async def list_pending(
        self,
        session: AsyncSession,
        *,
        source_service: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        where = ["status = 'pending'"]
        params: dict[str, Any] = {"lim": int(limit)}
        if source_service:
            where.append("source_service = :ss")
            params["ss"] = source_service
        rows = (
            await session.execute(
                text(
                    f"SELECT dead_id, source_service, consumer_name, task_type,"
                    f" ref_id, error_code, failed_at, run_id, attempt_id"
                    f"  FROM {self.table} WHERE {' AND '.join(where)}"
                    f" ORDER BY failed_at LIMIT :lim"
                ),
                params,
            )
        ).mappings().all()
        return [
            {**dict(r), "failed_at": ensure_utc(r["failed_at"])} for r in rows
        ]


class ConfigurationRepository:
    """配置（``version`` + ``binding``）。

    **注意 ``scope_key`` 是 STORED GENERATED 列，绝不能显式写（3105）。**
    """

    def __init__(self, module: str) -> None:
        self.module = module
        self.version_table = _table(module, "configuration_version")
        self.binding_table = _table(module, "configuration_binding")

    @staticmethod
    def _validate_scope(
        scope_kind: str,
        tenant_id: str | None,
        workspace_id: str | None,
        library_id: str | None,
        business_node_id: str | None,
    ) -> str:
        """校验 scope 四元组并返回应用侧 ``scope_key``（用于查询）。"""
        if scope_kind not in CONFIG_SCOPE_KINDS:
            raise ValidationError(
                message=f"非法配置 scope_kind {scope_kind}；"
                f"允许 {sorted(CONFIG_SCOPE_KINDS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        return compute_scope_key(
            scope_kind,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            library_id=library_id,
            business_node_id=business_node_id,
        )

    async def _ensure_binding(
        self,
        session: AsyncSession,
        *,
        owner_code: str,
        config_key: str,
        scope_kind: str,
        tenant_id: str | None,
        workspace_id: str | None,
        library_id: str | None,
        business_node_id: str | None,
    ) -> dict:
        """取或建 binding 行（记录 ``next_version_no``）。"""
        skey = self._validate_scope(
            scope_kind, tenant_id, workspace_id, library_id, business_node_id
        )
        row = (
            await session.execute(
                text(
                    f"SELECT binding_id, active_version_id, next_version_no, revision"
                    f"  FROM {self.binding_table}"
                    f" WHERE owner_code = :oc AND config_key = :ck AND scope_key = :sk"
                ),
                {"oc": owner_code, "ck": config_key, "sk": skey},
            )
        ).mappings().first()
        if row:
            return {**dict(row), "created": False}

        bid = _new_id("bind")
        now = datetime.now(UTC)
        # **scope_key 是生成列，不能出现在 INSERT 列表里**
        await session.execute(
            text(
                f"""
                INSERT INTO {self.binding_table} (
                    binding_id, owner_code, config_key, scope_kind,
                    tenant_id, workspace_id, library_id, business_node_id,
                    active_version_id, next_version_no, revision,
                    activated_at, source_operation_id, created_at, updated_at
                ) VALUES (
                    :bid, :oc, :ck, :skind,
                    :t, :w, :lib, :node,
                    NULL, 1, 1,
                    NULL, NULL, :now, :now
                )
                """
            ),
            {
                "bid": bid,
                "oc": owner_code,
                "ck": config_key,
                "skind": scope_kind,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "node": business_node_id,
                "now": to_db_naive(now),
            },
        )
        return {
            "binding_id": bid,
            "active_version_id": None,
            "next_version_no": 1,
            "revision": 1,
            "created": True,
        }

    async def publish_version(
        self,
        session: AsyncSession,
        *,
        owner_code: str,
        config_key: str,
        document: dict,
        schema_version: str,
        created_by_actor_type: str,
        created_by_actor_id: str,
        scope_kind: str = "tenant",
        tenant_id: str | None = None,
        workspace_id: str | None = None,
        library_id: str | None = None,
        business_node_id: str | None = None,
        auto_activate: bool = False,
        source_operation_id: str | None = None,
    ) -> dict:
        """发布一个新版本。

        ## ``version_no`` 从 binding 的 ``next_version_no`` 取

        不能用 ``MAX(version_no)+1``：并发发布会取到同一个值，
        撞 ``uk (owner_code, config_key, scope_key, version_no)``。

        ## ``document_hash`` 服务端算

        用于校验「当前生效的配置就是当时审过的那份」。
        """
        if not owner_code.strip():
            raise ValidationError(
                message="owner_code 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if not config_key.strip():
            raise ValidationError(
                message="config_key 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if not document:
            raise ValidationError(
                message="document 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if not schema_version.strip():
            raise ValidationError(
                message="schema_version 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if not created_by_actor_type.strip() or not created_by_actor_id.strip():
            raise ValidationError(
                message="必须记录创建者（actor_type + actor_id）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        binding = await self._ensure_binding(
            session,
            owner_code=owner_code,
            config_key=config_key,
            scope_kind=scope_kind,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            library_id=library_id,
            business_node_id=business_node_id,
        )
        ver_no = int(binding["next_version_no"])

        vid = _new_id("cfgv")
        now = datetime.now(UTC)
        dhash = _hash32(document)
        # **scope_key 是生成列，不能出现在 INSERT 列表里**
        await session.execute(
            text(
                f"""
                INSERT INTO {self.version_table} (
                    config_version_id, owner_code, config_key, scope_kind,
                    tenant_id, workspace_id, library_id, business_node_id,
                    version_no, schema_version, document, document_hash,
                    status, created_by_actor_type, created_by_actor_id,
                    source_operation_id, sealed_at, created_at, updated_at, revision
                ) VALUES (
                    :vid, :oc, :ck, :skind,
                    :t, :w, :lib, :node,
                    :vno, :sver, CAST(:doc AS JSON), :dhash,
                    'draft', :atype, :aid,
                    :sop, :now, :now, :now, 1
                )
                """
            ),
            {
                "vid": vid,
                "oc": owner_code,
                "ck": config_key,
                "skind": scope_kind,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "node": business_node_id,
                "vno": ver_no,
                "sver": schema_version,
                "doc": _j(document),
                "dhash": dhash,
                "atype": created_by_actor_type,
                "aid": created_by_actor_id,
                "sop": source_operation_id,
                "now": to_db_naive(now),
            },
        )

        # 推进 next_version_no（CAS，带 revision 防并发）
        await cas_update(
            session,
            CasSpec(
                table=self.binding_table,
                scope={"binding_id": binding["binding_id"]},
                assignments={"next_version_no": ver_no + 1},
            ),
            expected_revision=int(binding["revision"]),
            conflict_message="配置绑定已被修改，请重试",
        )

        if auto_activate:
            await self.activate(
                session,
                config_version_id=vid,
                owner_code=owner_code,
                config_key=config_key,
                scope_kind=scope_kind,
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                library_id=library_id,
                business_node_id=business_node_id,
                source_operation_id=source_operation_id,
            )

        return {
            "config_version_id": vid,
            "version_no": ver_no,
            "document_hash": dhash.hex(),
            "status": "active" if auto_activate else "draft",
        }

    async def activate(
        self,
        session: AsyncSession,
        *,
        config_version_id: str,
        owner_code: str,
        config_key: str,
        scope_kind: str,
        tenant_id: str | None = None,
        workspace_id: str | None = None,
        library_id: str | None = None,
        business_node_id: str | None = None,
        source_operation_id: str | None = None,
    ) -> None:
        """把某个版本设为当前生效版本。

        ## 两步必须同事务

        1. 旧 active 版本 → ``retired``
        2. 新版本 → ``active``，同时移动 binding 指针

        只做第 2 步会让两个版本同时 ``active``——读取时按
        ``status='active'`` 查会拿到两行，行为不确定。
        """
        skey = self._validate_scope(
            scope_kind, tenant_id, workspace_id, library_id, business_node_id
        )
        now = datetime.now(UTC)

        row = (
            await session.execute(
                text(
                    f"SELECT binding_id, active_version_id, revision"
                    f"  FROM {self.binding_table}"
                    f" WHERE owner_code = :oc AND config_key = :ck AND scope_key = :sk"
                ),
                {"oc": owner_code, "ck": config_key, "sk": skey},
            )
        ).mappings().first()
        if not row:
            raise NotFoundError(message="配置绑定不存在")

        # 1. 旧 active 退役
        if row["active_version_id"]:
            await session.execute(
                text(
                    f"UPDATE {self.version_table} SET status = 'retired',"
                    f" updated_at = :now, revision = revision + 1"
                    f" WHERE config_version_id = :v AND status = 'active'"
                ),
                {"v": row["active_version_id"], "now": to_db_naive(now)},
            )

        # 2. 新版本置 active
        new_rev = (
            await session.execute(
                text(
                    f"SELECT revision FROM {self.version_table}"
                    f" WHERE config_version_id = :v"
                ),
                {"v": config_version_id},
            )
        ).scalar()
        if new_rev is None:
            raise NotFoundError(message="配置版本不存在")
        await cas_update(
            session,
            CasSpec(
                table=self.version_table,
                scope={"config_version_id": config_version_id},
                assignments={"status": "active", "sealed_at": to_db_naive(now)},
                extra_where=["status IN ('draft', 'retired')"],
            ),
            expected_revision=int(new_rev),
            conflict_message="配置版本已是 active 或状态不允许激活",
        )

        # 3. 移动指针
        await cas_update(
            session,
            CasSpec(
                table=self.binding_table,
                scope={"binding_id": row["binding_id"]},
                assignments={
                    "active_version_id": config_version_id,
                    "activated_at": to_db_naive(now),
                    "source_operation_id": source_operation_id,
                },
            ),
            expected_revision=int(row["revision"]),
            conflict_message="配置绑定已被修改",
        )

    async def get_active(
        self,
        session: AsyncSession,
        *,
        owner_code: str,
        config_key: str,
        scope_kind: str = "tenant",
        tenant_id: str | None = None,
        workspace_id: str | None = None,
        library_id: str | None = None,
        business_node_id: str | None = None,
    ) -> dict | None:
        """取当前生效配置。**同时校验 document_hash**。"""
        skey = self._validate_scope(
            scope_kind, tenant_id, workspace_id, library_id, business_node_id
        )
        row = (
            await session.execute(
                text(
                    f"SELECT v.config_version_id, v.version_no, v.schema_version,"
                    f"       v.document, v.document_hash, v.status, v.created_at"
                    f"  FROM {self.binding_table} b"
                    f"  JOIN {self.version_table} v"
                    f"    ON v.config_version_id = b.active_version_id"
                    f" WHERE b.owner_code = :oc AND b.config_key = :ck"
                    f"   AND b.scope_key = :sk"
                ),
                {"oc": owner_code, "ck": config_key, "sk": skey},
            )
        ).mappings().first()
        if not row:
            return None
        doc = _json_out(row["document"])
        expected = bytes(row["document_hash"])
        actual = _hash32(doc)
        return {
            "config_version_id": str(row["config_version_id"]),
            "version_no": int(row["version_no"]),
            "schema_version": str(row["schema_version"]),
            "document": doc,
            "status": str(row["status"]),
            "hash_verified": actual == expected,
            "created_at": ensure_utc(row["created_at"]),
        }

    async def list_versions(
        self,
        session: AsyncSession,
        *,
        owner_code: str,
        config_key: str,
        scope_key: str,
        limit: int = 50,
    ) -> list[dict]:
        """列出版本链（审计/回滚用），按版本号倒序。"""
        rows = (
            await session.execute(
                text(
                    f"SELECT config_version_id, version_no, schema_version, status,"
                    f" created_by_actor_type, created_by_actor_id, sealed_at, created_at"
                    f"  FROM {self.version_table}"
                    f" WHERE owner_code = :oc AND config_key = :ck AND scope_key = :sk"
                    f" ORDER BY version_no DESC LIMIT :lim"
                ),
                {"oc": owner_code, "ck": config_key, "sk": scope_key, "lim": int(limit)},
            )
        ).mappings().all()
        return [
            {
                **dict(r),
                "created_at": ensure_utc(r["created_at"]),
                "sealed_at": ensure_utc(r["sealed_at"]) if r["sealed_at"] else None,
            }
            for r in rows
        ]
