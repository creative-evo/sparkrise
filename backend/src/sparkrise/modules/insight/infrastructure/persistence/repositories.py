"""insight 模块仓储（指标观察 / 事件 / 报告 / 迭代建议）。

依据（真实 DDL 反查，2026-12-11）：

| 表 | 唯一键 | 语义 |
| --- | --- | --- |
| ``metric_observation`` | **9 列**（见下） | 口径版本化 |
| ``insight_event`` | ``(tenant, source_event_id)`` | 源事件幂等 |
| ``insight_report`` | ``(tenant, report_id)`` | 可复现性设计 |
| ``iteration_suggestion`` | ``(tenant, suggestion_id)`` | 应用幂等 |

## 四个核心设计

### 1. ``metric_observation`` 的 9 列唯一键

```
(tenant, platform, platform_account_ref, content_id, metric_date,
 window_start, window_end, data_source, caliber_version)
```

**为什么 ``window_start``/``window_end`` 都进唯一键**：
指标可以按小时/天/周/月聚合。若只有 ``metric_date``，
「2 点到 3 点的曝光」和「全天曝光」会撞键。

**为什么 ``caliber_version`` 进唯一键**：
口径（指标定义）会演进。例如「有效播放」的定义从「播放 > 3 秒」
改成「播放 > 10 秒」。这是**不同的指标**，不是同一指标的新数值。

若不加 ``caliber_version``：
- 新口径数据会覆盖旧口径数据
- 历史报表无法复现（不知道当时用的哪个口径）
- 趋势图会出现「某天数值突变」（实际是口径变了，不是业务变了）

### 2. ``caliber_snapshot`` 存完整口径定义

只存版本号不够——若口径定义的原文丢失，无法知道 v3 具体是什么。
所以 `caliber_snapshot` 存完整定义（JSON）。

**与 ``stage_cache`` 的 ``stage_version`` 同理**：
版本号用于隔离，快照用于解释。

### 3. ``insight_report`` 的四重可复现性

| 字段 | 作用 |
| --- | --- |
| ``data_snapshot`` | 生成时用的数据快照 |
| ``data_hash`` | 快照指纹（可验证未被篡改） |
| ``model_snapshot`` | 模型配置快照 |
| ``prompt_version_id`` | prompt 版本 |

**四者齐全才能复现**：同一份数据 + 同一模型 + 同一 prompt → 同一结论。
缺任一个，报告就只是一段「无法验证的文字」。

### 4. ``iteration_suggestion`` 的「应用」是跨模块动作

``applied_plan_id`` 与 ``target_plan_revision`` 说明：
应用建议会**修改 plan 模块的计划**。

**``target_plan_revision`` 的作用**：乐观并发控制。
用户看建议时计划是 rev 5，应用时若计划已变成 rev 7，
说明被人改过——不能盲目覆盖。

**``apply_command_id``**：应用操作的幂等键（防双击应用两次）。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, date, datetime
from decimal import Decimal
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

log = get_logger("insight.repo")

#: 数据来源
DATA_SOURCES: frozenset[str] = frozenset(
    {"platform_api", "manual_csv", "rpa_scrape", "webhook", "derived"}
)

#: 批次类型
BATCH_TYPES: frozenset[str] = frozenset({"incremental", "full", "correction"})

#: 导入状态（``insight_data_import``）
IMPORT_STATUS: frozenset[str] = frozenset(
    {"parsing", "parsed", "importing", "succeeded", "failed", "cancelled"}
)

#: 同步任务状态（``insight_sync_task``）
SYNC_STATUS: frozenset[str] = frozenset(
    {"running", "succeeded", "failed", "cancelled"}
)

#: 报告类型
REPORT_TYPES: frozenset[str] = frozenset(
    {
        "content_performance", "account_diagnosis", "competitor_analysis",
        "trend_forecast", "attribution", "custom",
        # W4 IN-05：行业对标（证据前置校验 + 确定性统计 + 只解释数字）
        "industry_benchmark",
    }
)

#: 证据状态（`31:266` 四值；``invalid`` 仅由复算失败 ``mark_invalid`` 写入）
EVIDENCE_STATUS: frozenset[str] = frozenset(
    {"sufficient", "insufficient", "invalid", "partial"}
)

#: 建议状态
SUGGESTION_STATUS: frozenset[str] = frozenset(
    {"draft", "ready", "applied", "dismissed", "expired"}
)

#: 允许**发起/重新发起**应用的建议状态（IN-07）。
#:
#: 为什么含 ``failed``：上次应用被 plan 拒绝（如版本冲突/撤权）时建议不置
#: ``applied``（仍为 0），把 ``failed`` 纳入允许集合后可用**新的幂等键**
#: 重新预检并应用；同旧幂等键重放仍只返回原 failed run（见路由摘要比对）。
#: H5 观察项：``applying``/``failed`` 是应用流程态，不在既有 ``SUGGESTION_STATUS``
#: （draft/ready/applied/dismissed/expired）里，26 枚举则包含它们。
APPLYABLE_SUGGESTION_STATUSES: frozenset[str] = frozenset(
    {"draft", "ready", "failed"}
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


def row_fingerprint(row: dict) -> bytes:
    """源数据行指纹（``BINARY(32)``）。

    **用于导入去重**：同一条源数据重复导入时，
    指纹相同说明是同一行，不重复插入。
    """
    return hashlib.sha256(_j(row).encode("utf-8")).digest()


def data_fingerprint(snapshot: dict) -> bytes:
    """数据快照指纹（``BINARY(32)``）。**排序保证确定性**。"""
    return hashlib.sha256(_j(snapshot).encode("utf-8")).digest()


def _hash32(data: Any) -> bytes:
    """通用 32 字节 SHA256（``BINARY(32)`` 列的写入值）。

    **WL-152 遗漏**：``DataImportRepository`` / ``ImportRowErrorRepository``
    调用了它三次，但文件里从未定义。Python 不在导入时报错（名字在
    函数体内解析），只在调用时抛 ``NameError``——所以既有的
    「导入能成功」测试全绿，真库走到导入分支才炸。

    WL-159 由成员实测发现并修复。
    """
    raw = data if isinstance(data, (bytes, bytearray)) else _j(data).encode("utf-8")
    return hashlib.sha256(raw).digest()


class MetricObservationRepository:
    """指标观察（读多写少，9 列唯一键）。"""

    async def record(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        content_id: str,
        platform: str,
        platform_account_ref: str,
        data_source: str,
        metric_date: date,
        window_start: datetime,
        window_end: datetime,
        caliber_version: str,
        caliber_definition: dict,
        counts: dict,
        source_batch_id: str,
        source_batch_type: str = "incremental",
        spend: Decimal | None = None,
        revenue: Decimal | None = None,
        currency: str | None = None,
        public_metrics: dict | None = None,
        scope_snapshot: dict | None = None,
        observed_at: datetime | None = None,
        legacy_metric_id: str | None = None,
    ) -> dict:
        """记一条指标观察。

        ## 三个前置校验

        1. ``window_end > window_start`` —— 时间窗口必须有效
        2. ``data_source`` 白名单
        3. ``spend/revenue`` 与 ``currency`` 成对

        **唯一键撞了就说明已存在同口径同窗口的记录**——
        这时应走「修正」路径（``source_batch_type=correction``），
        而不是覆盖（覆盖会丢失原始值）。
        """
        if data_source not in DATA_SOURCES:
            raise ValidationError(
                message=f"非法 data_source {data_source}；允许 {sorted(DATA_SOURCES)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if source_batch_type not in BATCH_TYPES:
            raise ValidationError(
                message=f"非法 source_batch_type {source_batch_type}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if window_end <= window_start:
            raise ValidationError(
                message="window_end 必须晚于 window_start",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        # **金额与币种的成对规则**：
        #   有任金额 → 必须有 currency
        #   有 currency → 必须有任金额（否则无意义）
        #
        # 注意**不是**「spend 与 currency 成对」+「revenue 与 currency 成对」——
        # 那样会要求 spend 和 revenue 必须同时给，
        # 但「只有投放花费、暂无收入」是完全正常的业务场景。
        has_amount = spend is not None or revenue is not None
        has_currency = currency is not None
        if has_amount and not has_currency:
            raise ValidationError(
                message="提供 spend/revenue 时必须同时给 currency",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if has_currency and not has_amount:
            raise ValidationError(
                message="提供 currency 时必须至少给 spend 或 revenue 之一",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if currency is not None:
            cur = currency.strip().upper()
            if len(cur) != 3 or not cur.isalpha():
                raise ValidationError(
                    message="currency 必须是 3 位 ISO 4217",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            currency = cur
        if not caliber_version.strip():
            raise ValidationError(
                message="caliber_version 不能为空（口径必须版本化）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        oid = _new_id("obs")
        now = datetime.now(UTC)
        src_hash = row_fingerprint(
            {
                "content_id": content_id,
                "platform": platform,
                "account": platform_account_ref,
                "metric_date": metric_date.isoformat(),
                "window_start": window_start.isoformat(),
                "window_end": window_end.isoformat(),
                "counts": counts,
            }
        )

        await session.execute(
            text(
                """
                INSERT INTO insight_metric_observation (
                    observation_id, tenant_id, workspace_id, library_id,
                    content_id, platform, platform_account_ref, data_source,
                    metric_date, window_start, window_end,
                    caliber_version, source_batch_id, counts,
                    spend, revenue, currency, source_row_hash, public_metrics,
                    created_at, updated_at, revision,
                    source_batch_type, legacy_metric_id, observed_at,
                    caliber_snapshot, business_node_id, scope_snapshot
                ) VALUES (
                    :oid, :t, :w, :lib,
                    :cid, :p, :pref, :dsrc,
                    :mdate, :ws, :we,
                    :cver, :bid, CAST(:counts AS JSON),
                    :spend, :rev, :cur, :rhash, CAST(:pm AS JSON),
                    :now, :now, 1,
                    :btype, :legacy, :obs_at,
                    CAST(:csnap AS JSON), :node, CAST(:scope AS JSON)
                )
                """
            ),
            {
                "oid": oid,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "cid": content_id,
                "p": platform,
                "pref": platform_account_ref,
                "dsrc": data_source,
                "mdate": metric_date,
                "ws": to_db_naive(window_start),
                "we": to_db_naive(window_end),
                "cver": caliber_version,
                "bid": source_batch_id,
                "counts": _j(counts),
                "spend": spend,
                "rev": revenue,
                "cur": currency,
                "rhash": src_hash,
                "pm": _j(public_metrics or {}),
                "now": to_db_naive(now),
                "btype": source_batch_type,
                "legacy": legacy_metric_id,
                "obs_at": to_db_naive(observed_at or now),
                "csnap": _j(caliber_definition),
                "node": business_node_id,
                "scope": _j(scope_snapshot or {}),
            },
        )
        return {"observation_id": oid, "source_row_hash": src_hash.hex()}

    async def find_existing(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        content_id: str,
        platform: str,
        platform_account_ref: str,
        metric_date: date,
        window_start: datetime,
        window_end: datetime,
        data_source: str,
        caliber_version: str,
    ) -> dict | None:
        """按 **9 列唯一键** 查是否已存在（导入前去重）。

        导入流程应：先 ``find_existing``，有则更新（修正），无则插入。
        """
        row = (
            await session.execute(
                text(
                    """
                    SELECT observation_id, counts, revision, source_batch_id
                      FROM insight_metric_observation
                     WHERE tenant_id = :t AND platform = :p
                       AND platform_account_ref = :pref AND content_id = :cid
                       AND metric_date = :mdate
                       AND window_start = :ws AND window_end = :we
                       AND data_source = :dsrc AND caliber_version = :cver
                     LIMIT 1
                    """
                ),
                {
                    "t": tenant_id,
                    "p": platform,
                    "pref": platform_account_ref,
                    "cid": content_id,
                    "mdate": metric_date,
                    "ws": to_db_naive(window_start),
                    "we": to_db_naive(window_end),
                    "dsrc": data_source,
                    "cver": caliber_version,
                },
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["counts"] = _json_out(d["counts"])
        return d

    async def correct(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        observation_id: str,
        expected_revision: int,
        counts: dict,
        source_batch_id: str,
        spend: Decimal | None = None,
        revenue: Decimal | None = None,
    ) -> None:
        """**修正**已有观察（``source_batch_type=correction``）。

        **不是覆盖原值**——是「平台给了更正数据」。
        原值已被审计留存（`insight_audit_record`），此处更新为最新正确值。
        """
        spec = CasSpec(
            table="insight_metric_observation",
            scope={"tenant_id": tenant_id, "observation_id": observation_id},
            assignments={
                "counts": _j(counts),
                "source_batch_id": source_batch_id,
                "source_batch_type": "correction",
            },
        )
        if spend is not None:
            spec.assignments["spend"] = spend
        if revenue is not None:
            spec.assignments["revenue"] = revenue
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="观察记录已被修改，请刷新后重试",
        )

    async def query_range(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        content_id: str | None = None,
        platform: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        caliber_version: str | None = None,
        limit: int = 1000,
    ) -> list[dict]:
        """按条件查观察记录（**报表主查询**）。

        **``caliber_version`` 建议必传**：不传会把不同口径的数据混在一起，
        趋势图会出现假突变。
        """
        wheres = ["tenant_id = :t"]
        params: dict[str, Any] = {"t": tenant_id, "lim": limit}
        if content_id:
            wheres.append("content_id = :cid")
            params["cid"] = content_id
        if platform:
            wheres.append("platform = :p")
            params["p"] = platform
        if date_from:
            wheres.append("metric_date >= :df")
            params["df"] = date_from
        if date_to:
            wheres.append("metric_date <= :dt")
            params["dt"] = date_to
        if caliber_version:
            wheres.append("caliber_version = :cver")
            params["cver"] = caliber_version

        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT observation_id, content_id, platform,
                           platform_account_ref, data_source, metric_date,
                           window_start, window_end, caliber_version,
                           counts, spend, revenue, currency, public_metrics
                      FROM insight_metric_observation
                     WHERE {' AND '.join(wheres)}
                     ORDER BY metric_date, window_start
                     LIMIT :lim
                    """
                ),
                params,
            )
        ).mappings().all()
        return [
            {
                **dict(r),
                "window_start": ensure_utc(r["window_start"]),
                "window_end": ensure_utc(r["window_end"]),
                "counts": _json_out(r["counts"]),
                "public_metrics": _json_out(r["public_metrics"]),
            }
            for r in rows
        ]


class EventRepository:
    """埋点事件。**源事件幂等**。"""

    async def record(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        account_id: str,
        event_type: str,
        source_event_id: str,
        payload: dict,
        occurred_at: datetime,
        session_id: str | None = None,
        schema_version: int = 1,
    ) -> dict:
        """记一条事件。

        ``uk (tenant, source_event_id)`` —— **同源事件只记一次**。
        埋点上报重试是常态（SDK 会自动重试），必须去重。

        ``session_hash`` 是会话 id 的 hash（**脱敏**）：
        能用于「同一会话内的事件关联」，但不暴露原始 session id。
        """
        if not event_type.strip() or len(event_type) > 512:
            raise ValidationError(
                message="event_type 非法（1-512）", reason=ReasonCode.VALIDATION_FAILED
            )
        if not source_event_id.strip() or len(source_event_id) > 191:
            raise ValidationError(
                message="source_event_id 非法（1-191）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if schema_version < 1:
            raise ValidationError(
                message="schema_version 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        phash = hashlib.sha256(_j(payload).encode("utf-8")).digest()
        eid = _new_id("evt")
        now = datetime.now(UTC)
        shash = (
            hashlib.sha256(session_id.encode("utf-8")).digest() if session_id else None
        )

        result = await session.execute(
            text(
                """
                INSERT INTO insight_event (
                    tenant_id, workspace_id, event_id, library_id,
                    account_id, event_type, payload,
                    created_at, updated_at, revision, schema_version,
                    session_hash, occurred_at, source_event_id, payload_hash,
                    business_node_id
                )
                SELECT
                    :t, :w, :eid, :lib,
                    :aid, :etype, CAST(:payload AS JSON),
                    :now, :now, 1, :sver,
                    :shash, :occ, :src, :phash,
                    :node
                 FROM DUAL
                 WHERE NOT EXISTS (
                     SELECT 1 FROM insight_event
                      WHERE tenant_id = :t AND source_event_id = :src
                 )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "eid": eid,
                "lib": library_id,
                "aid": account_id,
                "etype": event_type,
                "payload": _j(payload),
                "now": to_db_naive(now),
                "sver": schema_version,
                "shash": shash,
                "occ": to_db_naive(occurred_at),
                "src": source_event_id,
                "phash": phash,
                "node": business_node_id,
            },
        )

        if (result.rowcount or 0) == 0:
            existing = (
                await session.execute(
                    text(
                        "SELECT event_id FROM insight_event "
                        "WHERE tenant_id = :t AND source_event_id = :src LIMIT 1"
                    ),
                    {"t": tenant_id, "src": source_event_id},
                )
            ).scalar()
            return {"event_id": str(existing) if existing else None, "duplicate": True}

        return {"event_id": eid, "duplicate": False}

    async def list_by_session(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        session_id: str,
        limit: int = 200,
    ) -> list[dict]:
        """按会话查事件（**漏斗分析基础**）。"""
        shash = hashlib.sha256(session_id.encode("utf-8")).digest()
        rows = (
            await session.execute(
                text(
                    """
                    SELECT event_id, event_type, occurred_at, payload
                      FROM insight_event
                     WHERE tenant_id = :t AND session_hash = :sh
                     ORDER BY occurred_at
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "sh": shash, "lim": limit},
            )
        ).mappings().all()
        return [
            {
                **dict(r),
                "occurred_at": ensure_utc(r["occurred_at"]),
                "payload": _json_out(r["payload"]),
            }
            for r in rows
        ]


class ReportRepository:
    """分析报告。**四重可复现性**。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        report_type: str,
        target_id: str,
        data_snapshot: dict,
        conclusion: str | None = None,
        evidence: list | None = None,
        detail: dict | None = None,
        model_version_id: str | None = None,
        model_snapshot: dict | None = None,
        prompt_version_id: str | None = None,
        workflow_version_id: str | None = None,
        workflow_run_id: str | None = None,
        result_schema_version: str = "v1",
        evidence_status: str = "insufficient",
        report_id: str | None = None,
    ) -> dict:
        """建报告。

        ``data_hash`` 自动由 ``data_snapshot`` 计算——
        **这是可复现性的锚点**：拿着这个 hash 能验证「数据是否还是当时那份」。

        ``evidence_status`` 表达证据是否充分：
        - ``sufficient``：数据齐备，结论可信
        - ``partial``：部分数据缺失（或偏样本封顶）
        - ``insufficient``：数据太少，结论仅供参考（**缺省值：不默认充分**）
        - ``invalid``：仅由复算失败 ``mark_invalid`` 写入
        """
        if report_type not in REPORT_TYPES:
            raise ValidationError(
                message=f"非法 report_type {report_type}；允许 {sorted(REPORT_TYPES)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if evidence_status not in EVIDENCE_STATUS:
            raise ValidationError(
                message=f"非法 evidence_status {evidence_status}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not target_id.strip():
            raise ValidationError(
                message="target_id 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )

        rid = report_id.strip() if isinstance(report_id, str) and report_id.strip() else _new_id("rpt")
        now = datetime.now(UTC)
        dhash = data_fingerprint(data_snapshot)

        await session.execute(
            text(
                """
                INSERT INTO insight_report (
                    tenant_id, workspace_id, report_id, library_id,
                    report_type, target_id, conclusion, evidence, detail,
                    created_at, updated_at, revision,
                    model_version_id, model_snapshot, data_snapshot, data_hash,
                    prompt_version_id, workflow_version_id,
                    result_schema_version, evidence_status,
                    workflow_run_id, last_run_version, business_node_id
                ) VALUES (
                    :t, :w, :rid, :lib,
                    :rtype, :tid, :concl, CAST(:ev AS JSON), CAST(:det AS JSON),
                    :now, :now, 1,
                    :mvid, CAST(:msnap AS JSON), CAST(:dsnap AS JSON), :dhash,
                    :pvid, :wvid,
                    :rsver, :estatus,
                    :wrid, 1, :node
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "rid": rid,
                "lib": library_id,
                "rtype": report_type,
                "tid": target_id,
                "concl": conclusion,
                "ev": _j(evidence or []),
                "det": _j(detail or {}),
                "now": to_db_naive(now),
                "mvid": model_version_id,
                "msnap": _j(model_snapshot or {}),
                "dsnap": _j(data_snapshot),
                "dhash": dhash,
                "pvid": prompt_version_id,
                "wvid": workflow_version_id,
                "rsver": result_schema_version,
                "estatus": evidence_status,
                "wrid": workflow_run_id,
                "node": business_node_id,
            },
        )
        return {"report_id": rid, "data_hash": dhash.hex()}

    async def complete(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        report_id: str,
        expected_revision: int,
        expected_run_version: int,
        conclusion: str,
        evidence: list | None = None,
        evidence_status: str = "insufficient",
    ) -> None:
        """AI 生成完成后回填结论。**防陈旧 worker 回写**。

        ``evidence_status`` 缺省 ``insufficient``：模型没给状态时不得默认充分。
        """
        if evidence_status not in EVIDENCE_STATUS:
            raise ValidationError(
                message=f"非法 evidence_status {evidence_status}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        assignments: dict[str, Any] = {
            "conclusion": conclusion,
            "evidence_status": evidence_status,
        }
        if evidence is not None:
            assignments["evidence"] = _j(evidence)

        spec = CasSpec(
            table="insight_report",
            scope={"tenant_id": tenant_id, "report_id": report_id},
            assignments=assignments,
            extra_where=[stale_guard(), "conclusion IS NULL"],
        )
        sql, params = spec.build(expected_revision=expected_revision)
        params["__rv"] = expected_run_version
        result = await session.execute(text(sql), params)
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="报告已回填或本次运行已过期（陈旧 worker 回写被拒）"
            )

    async def mark_invalid(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        report_id: str,
        expected_revision: int,
        expected_run_version: int,
        reason_code: str,
    ) -> None:
        """复算失败：把报告判为 ``invalid`` 且结论保持 NULL（**不落模型文字**）。

        与 ``complete`` 同构的 CAS（``stale_guard`` + ``conclusion IS NULL``）：
        只写 ``evidence_status='invalid'``，**不改** ``evidence``/``data_snapshot``
        （快照仍可复算审计）。``reason_code`` 只进日志，不写库/不回前端
        （``insight_report`` 无错误码列，避免加列）。
        """
        if not reason_code or not reason_code.strip():
            raise ValidationError(
                message="reason_code 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        spec = CasSpec(
            table="insight_report",
            scope={"tenant_id": tenant_id, "report_id": report_id},
            assignments={"evidence_status": "invalid", "conclusion": None},
            extra_where=[stale_guard(), "conclusion IS NULL"],
        )
        sql, params = spec.build(expected_revision=expected_revision)
        params["__rv"] = expected_run_version
        result = await session.execute(text(sql), params)
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="报告已回填或本次运行已过期（陈旧 worker 回写被拒）"
            )
        log.warning(
            "报告复算未通过，已判 invalid",
            extra=log_extra(
                event_name="insight.report.invalid",
                operation_id=report_id,
                safe_code=reason_code[:32],
            ),
        )

    async def verify_reproducible(
        self, session: AsyncSession, *, tenant_id: str, report_id: str
    ) -> dict:
        """验证报告的数据快照未被篡改。

        重算 ``data_hash`` 与库中比对。
        **这是审计功能**——回答「这份报告的数据还是当时那份吗」。
        """
        row = (
            await session.execute(
                text(
                    "SELECT data_snapshot, data_hash FROM insight_report "
                    "WHERE tenant_id = :t AND report_id = :rid LIMIT 1"
                ),
                {"t": tenant_id, "rid": report_id},
            )
        ).mappings().first()
        if not row:
            raise NotFoundError(message="报告不存在")

        snapshot = _json_out(row["data_snapshot"]) or {}
        expected = bytes(row["data_hash"]) if row["data_hash"] else None
        actual = data_fingerprint(snapshot)
        return {
            "ok": expected == actual,
            "expected_hash": expected.hex() if expected else None,
            "actual_hash": actual.hex(),
        }

    async def get(
        self, session: AsyncSession, *, tenant_id: str, report_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, report_id, library_id,
                           report_type, target_id, conclusion, evidence, detail,
                           created_at, updated_at, revision,
                           model_version_id, model_snapshot, data_snapshot, data_hash,
                           prompt_version_id, workflow_version_id,
                           result_schema_version, evidence_status,
                           workflow_run_id, last_run_version, business_node_id
                      FROM insight_report
                     WHERE tenant_id = :t AND report_id = :rid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "rid": report_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        for k in ("evidence", "detail", "model_snapshot", "data_snapshot"):
            d[k] = _json_out(d[k])
        d["data_hash"] = bytes(d["data_hash"]).hex() if d["data_hash"] else None
        for k in ("created_at", "updated_at"):
            d[k] = ensure_utc(d[k])
        return d

    async def get_by_run_id(
        self, session: AsyncSession, *, tenant_id: str, run_id: str
    ) -> dict | None:
        """按 ``workflow_run_id`` 取报告（run 派发 → 业务对象的一次解析）。

        ``IN-05`` 在同一事务里建 run 与报告，一个 run 只对应一份报告。

        **只取存在且有用途的列**：``insight_report`` 没有 ``status`` 字段
        （报告没有自己的状态机，进度由 run 的 12 态表达）。早先这里多取了
        ``status``，真库直接 ``1054 Unknown column``，执行器连报告都读不到。
        """
        row = (
            await session.execute(
                text(
                    "SELECT report_id, conclusion FROM insight_report"
                    " WHERE tenant_id = :t AND workflow_run_id = :rid LIMIT 1"
                ),
                {"t": tenant_id, "rid": run_id},
            )
        ).mappings().first()
        return dict(row) if row else None


class IterationSuggestionRepository:
    """迭代建议。**应用是跨模块动作（改 plan）**。"""

    async def get_for_apply(
        self, session: AsyncSession, *, tenant_id: str, suggestion_id: str
    ) -> dict | None:
        """按 ``(tenant, suggestion_id)`` 取应用流程需要的列（路由预检 / 执行器收尾）。

        只取本表列；跨域对象（计划）一律经 ``SuggestionApplyPort``，不在这里查。
        """
        row = (
            await session.execute(
                text(
                    "SELECT suggestion_id, workspace_id, library_id, business_node_id,"
                    " report_id, source_report_revision, status, applied, revision,"
                    " apply_command_id, target_plan_revision, applied_plan_id"
                    "  FROM insight_iteration_suggestion"
                    " WHERE tenant_id = :t AND suggestion_id = :s LIMIT 1"
                ),
                {"t": tenant_id, "s": suggestion_id},
            )
        ).mappings().first()
        return dict(row) if row else None

    async def mark_applying(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        suggestion_id: str,
        expected_revision: int,
        apply_command_id: str,
        target_plan_revision: int,
    ) -> None:
        """把建议置为 ``applying``（**CAS：未应用 + 仍可应用 + 同 revision**）。

        为什么必须 CAS：同一建议双击/并发提交只允许一个命令拿到 applying；
        后到者 rowcount=0 → ConflictError，整 UoW 回滚（run 也不落库）。
        ``failed`` 也允许重新进入 ``applying``（上次被拒未生效，换新键重试）。
        """
        if not apply_command_id.strip():
            raise ValidationError(
                message="apply_command_id 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if target_plan_revision < 1:
            raise ValidationError(
                message="target_plan_revision 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        spec = CasSpec(
            table="insight_iteration_suggestion",
            scope={"tenant_id": tenant_id, "suggestion_id": suggestion_id},
            assignments={
                "apply_command_id": apply_command_id,
                "status": "applying",
                "target_plan_revision": target_plan_revision,
            },
            extra_where=["applied = 0", "status IN ('draft', 'ready', 'failed')"],
        )
        await cas_update(
            session,
            spec,
            expected_revision=expected_revision,
            conflict_message="建议已被修改或正在应用，请刷新后重试",
        )

    async def mark_apply_failed(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        suggestion_id: str,
        expected_revision: int,
    ) -> None:
        """应用失败：``status='failed'``，**``applied`` 保持 0**。

        语义：``failed`` = 「本次命令被 plan 拒绝、未生效」，**不是永久终态**——
        路由允许 ``APPLYABLE_SUGGESTION_STATUSES``（draft/ready/failed）用
        **新的幂等键**重新发起；同旧键重放只返回原 failed run。
        仅 ``status='applying' AND applied=0`` 时生效。观察项（H5）：26 枚举
        含 failed/applying，而本模块既有 ``SUGGESTION_STATUS`` 未含这两值。
        """
        spec = CasSpec(
            table="insight_iteration_suggestion",
            scope={"tenant_id": tenant_id, "suggestion_id": suggestion_id},
            assignments={"status": "failed"},
            extra_where=["applied = 0", "status = 'applying'"],
        )
        await cas_update(
            session,
            spec,
            expected_revision=expected_revision,
            conflict_message="建议状态已变化，无法标记应用失败",
        )

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        suggestion: str,
        feature_json: dict,
        strategy_version: str,
        report_id: str | None = None,
        source_report_revision: int = 1,
        status: str = "draft",
    ) -> dict:
        """建建议。

        ``feature_json`` 是**特征快照**（生成建议时用的输入特征）——
        与报告的 ``data_snapshot`` 同理，用于复现。
        """
        if status not in SUGGESTION_STATUS:
            raise ValidationError(
                message=f"非法状态 {status}", reason=ReasonCode.VALIDATION_FAILED
            )
        if not suggestion.strip():
            raise ValidationError(
                message="suggestion 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if source_report_revision < 1:
            raise ValidationError(
                message="source_report_revision 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        sid = _new_id("sug")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO insight_iteration_suggestion (
                    tenant_id, workspace_id, suggestion_id, library_id,
                    report_id, feature_json, suggestion, applied, applied_at,
                    applied_plan_id, created_at, updated_at, revision,
                    source_report_revision, strategy_version,
                    apply_command_id, status, target_plan_revision,
                    business_node_id
                ) VALUES (
                    :t, :w, :sid, :lib,
                    :rid, CAST(:feat AS JSON), :sug, 0, NULL,
                    NULL, :now, :now, 1,
                    :srev, :sver,
                    NULL, :status, NULL,
                    :node
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "sid": sid,
                "lib": library_id,
                "rid": report_id,
                "feat": _j(feature_json),
                "sug": suggestion,
                "now": to_db_naive(now),
                "srev": source_report_revision,
                "sver": strategy_version,
                "status": status,
                "node": business_node_id,
            },
        )
        return {"suggestion_id": sid, "status": status}

    async def mark_applied(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        suggestion_id: str,
        expected_revision: int,
        applied_plan_id: str,
        target_plan_revision: int,
        apply_command_id: str,
    ) -> None:
        """标记已应用（改动了某个计划）。

        ## 三个字段的作用

        - ``applied_plan_id``：改了哪个计划
        - ``target_plan_revision``：改的计划当时是第几版（**乐观并发凭据**）
        - ``apply_command_id``：应用命令幂等键

        **``target_plan_revision`` 的意义**：若实际计划 revision 与之不符，
        说明计划在「用户看建议」到「应用建议」之间被人改过——
        此时不应盲目覆盖，应由上层决定是否强制。
        """
        if target_plan_revision < 1:
            raise ValidationError(
                message="target_plan_revision 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not apply_command_id.strip():
            raise ValidationError(
                message="apply_command_id 不能为空（应用幂等键）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        now = datetime.now(UTC)
        spec = CasSpec(
            table="insight_iteration_suggestion",
            scope={"tenant_id": tenant_id, "suggestion_id": suggestion_id},
            assignments={
                "applied": 1,
                "applied_at": to_db_naive(now),
                "applied_plan_id": applied_plan_id,
                "target_plan_revision": target_plan_revision,
                "apply_command_id": apply_command_id,
                "status": "applied",
            },
            # 只有「路由已置 applying 且尚未应用」的建议才能落 applied；
            # 收到 plan 回执后的重放（已是 applied=1）由执行器幂等跳过，不重复写。
            extra_where=["applied = 0", "status = 'applying'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="建议已应用或已被修改",
        )

    async def dismiss(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        suggestion_id: str,
        expected_revision: int,
    ) -> None:
        """忽略建议。"""
        spec = CasSpec(
            table="insight_iteration_suggestion",
            scope={"tenant_id": tenant_id, "suggestion_id": suggestion_id},
            assignments={"status": "dismissed"},
            extra_where=["applied = 0", "status IN ('draft', 'ready')"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="建议已应用或已被修改",
        )

    async def list_by_report(
        self, session: AsyncSession, *, tenant_id: str, report_id: str
    ) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT suggestion_id, suggestion, status, applied,
                           applied_plan_id, target_plan_revision,
                           strategy_version, created_at
                      FROM insight_iteration_suggestion
                     WHERE tenant_id = :t AND report_id = :rid
                     ORDER BY created_at DESC
                    """
                ),
                {"t": tenant_id, "rid": report_id},
            )
        ).mappings().all()
        return [
            {**dict(r), "created_at": ensure_utc(r["created_at"])} for r in rows
        ]


class DataImportRepository:
    """数据导入批次（``command_id`` 幂等 + ``import_hash`` 去重）。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        file_key: str,
        file_format: str,
        object_id: str,
        schema_version: str,
        source_platform: str,
        caliber_version: str,
        command_id: str,
        workflow_run_id: str,
    ) -> dict:
        """建导入批次。

        ## ``import_hash`` 用于「同一份文件重复上传」去重

        由「对象 id + 口径版本 + 平台」算得。用户重试、双击上传
        不该产生两个批次——那会重复导入数据，指标翻倍。

        ## ``caliber_version`` 必须进 hash

        同一份文件用不同口径导入是**两次不同的导入**，
        不是同一批次的重复。口径变了 hash 必须变。
        """
        if file_format not in {"csv", "xlsx", "json"}:
            raise ValidationError(
                message=f"非法 format {file_format}；允许 csv/xlsx/json",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not caliber_version.strip():
            raise ValidationError(
                message="caliber_version 不能为空（口径必须版本化）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        existing = (
            await session.execute(
                text(
                    "SELECT import_id, status, revision FROM insight_data_import"
                    " WHERE tenant_id = :t AND command_id = :c LIMIT 1"
                ),
                {"t": tenant_id, "c": command_id},
            )
        ).mappings().first()
        if existing:
            return {
                "import_id": str(existing["import_id"]),
                "status": str(existing["status"]),
                "revision": int(existing["revision"]),
                "created": False,
            }

        ihash = _hash32(
            {
                "object_id": object_id,
                "caliber_version": caliber_version,
                "source_platform": source_platform,
            }
        )
        now = datetime.now(UTC)
        iid = _new_id("imp")
        await session.execute(
            text(
                "INSERT INTO insight_data_import ("
                " tenant_id, workspace_id, import_id, library_id, file_key,"
                " format, status, row_count, error_msg, created_at, updated_at,"
                " revision, object_id, import_hash, schema_version,"
                " source_platform, source_account_ref, caliber_version,"
                " command_id, workflow_run_id, last_run_version,"
                " success_rows, error_rows, business_node_id"
                ") VALUES ("
                " :t, :w, :iid, :lib, :fkey,"
                " :fmt, 'parsing', 0, '', :now, :now,"
                " 1, :oid, :ihash, :sver,"
                " :splat, NULL, :cver,"
                " :cmd, :wrid, 0,"
                " 0, 0, :node)"
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "iid": iid,
                "lib": library_id,
                "fkey": file_key[:1024],
                "fmt": file_format,
                "now": to_db_naive(now),
                "oid": object_id,
                "ihash": ihash,
                "sver": schema_version,
                "splat": source_platform,
                "cver": caliber_version,
                "cmd": command_id,
                "wrid": workflow_run_id,
                "node": business_node_id,
            },
        )
        return {
            "import_id": iid,
            "status": "parsing",
            "revision": 1,
            "created": True,
            "import_hash": ihash.hex(),
        }

    async def find_existing(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        object_id: str,
        caliber_version: str,
        source_platform: str,
    ) -> dict | None:
        """按 ``import_hash`` 查是否已导入过（去重预处理）。"""
        ihash = _hash32(
            {
                "object_id": object_id,
                "caliber_version": caliber_version,
                "source_platform": source_platform,
            }
        )
        row = (
            await session.execute(
                text(
                    "SELECT import_id, status, success_rows FROM insight_data_import"
                    " WHERE tenant_id = :t AND library_id = :lib"
                    "   AND import_hash = :h LIMIT 1"
                ),
                {"t": tenant_id, "lib": library_id, "h": ihash},
            )
        ).mappings().first()
        return dict(row) if row else None

    async def get_by_run_id(
        self, session: AsyncSession, *, tenant_id: str, run_id: str
    ) -> dict | None:
        """按 ``workflow_run_id`` 取导入批次（run 派发 → 业务对象的一次解析）。

        ``IN-01`` 在**同一事务**里建 run 与批次并写死 ``workflow_run_id``，
        一个 run 只对应一个批次，所以这是确定解析。
        只取派发需要的列；批次细节由 ``handle_import`` 自己重读。
        """
        row = (
            await session.execute(
                text(
                    "SELECT import_id, status, revision FROM insight_data_import"
                    " WHERE tenant_id = :t AND workflow_run_id = :rid LIMIT 1"
                ),
                {"t": tenant_id, "rid": run_id},
            )
        ).mappings().first()
        return dict(row) if row else None

    async def finish(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        import_id: str,
        expected_revision: int,
        expected_run_version: int,
        status: str,
        row_count: int,
        success_rows: int,
        error_rows: int,
        error_msg: str | None = None,
    ) -> None:
        """收尾。**带 ``last_run_version`` 防陈旧 worker**。

        导入任务重试后 ``last_run_version`` 递增，旧 worker 的回写被拒。
        """
        if status not in IMPORT_STATUS:
            raise ValidationError(
                message=f"非法 status {status}；允许 {sorted(IMPORT_STATUS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if status in {"parsing", "importing"}:
            raise ValidationError(
                message="finish 只能用于终态（succeeded/failed/cancelled）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        spec = CasSpec(
            table="insight_data_import",
            scope={"tenant_id": tenant_id, "import_id": import_id},
            assignments={
                "status": status,
                "row_count": int(row_count),
                "success_rows": int(success_rows),
                "error_rows": int(error_rows),
                "error_msg": (error_msg or "")[:512],
            },
            extra_where=["last_run_version = :__rv"],
        )
        sql, params = spec.build(expected_revision=expected_revision)
        params["__rv"] = expected_run_version
        result = await session.execute(text(sql), params)
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="导入批次已被修改或本次运行已过期",
                reason=ReasonCode.REVISION_CONFLICT,
            )

class ImportRowErrorRepository:
    """导入行错误（``uk (import_id, row_no, column, error_code)``）。"""

    async def record(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        import_id: str,
        row_no: int,
        error_code: str,
        safe_detail: str,
        source_row: dict,
        column_name: str = "*",
    ) -> dict:
        """记一条行错误。

        ``uk (tenant, import_id, row_no, column_name, error_code)``
        ——同一行的同一列同一错误只记一次。重试导入时不会堆重复错误。

        ``safe_detail`` 必须**不含原始数据值**（可能含 PII）；
        只描述「第几列不符合什么规则」。
        """
        if row_no < 1:
            raise ValidationError(
                message="row_no 必须 >= 1", reason=ReasonCode.VALIDATION_FAILED
            )
        if not error_code.strip():
            raise ValidationError(
                message="error_code 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if not safe_detail.strip():
            raise ValidationError(
                message="safe_detail 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )

        existing = (
            await session.execute(
                text(
                    "SELECT row_error_id FROM insight_import_row_error"
                    " WHERE tenant_id = :t AND import_id = :i AND row_no = :r"
                    "   AND column_name = :c AND error_code = :e LIMIT 1"
                ),
                {
                    "t": tenant_id, "i": import_id, "r": int(row_no),
                    "c": column_name[:128], "e": error_code[:64],
                },
            )
        ).scalar()
        if existing:
            return {"row_error_id": str(existing), "duplicate": True}

        eid = _new_id("rerr")
        now = datetime.now(UTC)
        await session.execute(
            text(
                "INSERT INTO insight_import_row_error ("
                " row_error_id, tenant_id, workspace_id, library_id, import_id,"
                " row_no, column_name, error_code, safe_detail, source_row_hash,"
                " status, created_at, updated_at, revision, business_node_id"
                ") VALUES ("
                " :eid, :t, :w, :lib, :iid,"
                " :rno, :cname, :ecode, :sdetail, :shash,"
                " 'open', :now, :now, 1, :node)"
            ),
            {
                "eid": eid,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "iid": import_id,
                "rno": int(row_no),
                "cname": column_name[:128],
                "ecode": error_code[:64],
                "sdetail": safe_detail[:1024],
                "shash": _hash32(source_row),
                "now": to_db_naive(now),
                "node": business_node_id,
            },
        )
        return {"row_error_id": eid, "duplicate": False}

    async def list_for_import(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        import_id: str,
        status: str = "open",
        limit: int = 200,
    ) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    "SELECT row_error_id, row_no, column_name, error_code,"
                    " safe_detail, status, created_at"
                    "  FROM insight_import_row_error"
                    " WHERE tenant_id = :t AND import_id = :i AND status = :st"
                    " ORDER BY row_no LIMIT :lim"
                ),
                {
                    "t": tenant_id, "i": import_id,
                    "st": status, "lim": int(limit),
                },
            )
        ).mappings().all()
        return [{**dict(r), "created_at": ensure_utc(r["created_at"])} for r in rows]

class SyncTaskRepository:
    """平台数据同步任务（``command_id`` 幂等 + 窗口）。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        platform: str,
        sync_type: str,
        platform_account_ref: str,
        window_start: datetime,
        window_end: datetime,
        command_id: str,
        workflow_run_id: str,
        cursor_ref: str | None = None,
    ) -> dict:
        """建同步任务。

        ## 窗口必须有序

        ``window_end > window_start``。窗口决定拉取哪个时间段的数据；
        反了会拉到空集，而且不报错。

        ## ``cursor_ref`` 支持增量

        上此同步的位置指针（平台提供的 cursor）。
        有 cursor 时优先用 cursor，窗口退化为「安全兜底边界」。
        """
        if window_end <= window_start:
            raise ValidationError(
                message="window_end 必须晚于 window_start",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not platform.strip() or not sync_type.strip():
            raise ValidationError(
                message="platform / sync_type 不能为空",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        existing = (
            await session.execute(
                text(
                    "SELECT sync_id, status, revision FROM insight_sync_task"
                    " WHERE tenant_id = :t AND command_id = :c LIMIT 1"
                ),
                {"t": tenant_id, "c": command_id},
            )
        ).mappings().first()
        if existing:
            return {
                "sync_id": str(existing["sync_id"]),
                "status": str(existing["status"]),
                "revision": int(existing["revision"]),
                "created": False,
            }

        sid = _new_id("sync")
        now = datetime.now(UTC)
        await session.execute(
            text(
                "INSERT INTO insight_sync_task ("
                " tenant_id, workspace_id, sync_id, library_id, platform,"
                " sync_type, status, attempts, error_code, created_at,"
                " updated_at, revision, workflow_run_id, last_run_version,"
                " platform_account_ref, cursor_ref, window_start, window_end,"
                " command_id, business_node_id"
                ") VALUES ("
                " :t, :w, :sid, :lib, :plat,"
                " :stype, 'running', 0, '', :now,"
                " :now, 1, :wrid, 0,"
                " :pref, :cursor, :ws, :we,"
                " :cmd, :node)"
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "sid": sid,
                "lib": library_id,
                "plat": platform,
                "stype": sync_type,
                "now": to_db_naive(now),
                "wrid": workflow_run_id,
                "pref": platform_account_ref,
                "cursor": cursor_ref[:1024] if cursor_ref else None,
                "ws": to_db_naive(window_start),
                "we": to_db_naive(window_end),
                "cmd": command_id,
                "node": business_node_id,
            },
        )
        return {"sync_id": sid, "status": "running", "revision": 1, "created": True}

    async def get_by_run_id(
        self, session: AsyncSession, *, tenant_id: str, run_id: str
    ) -> dict | None:
        """按 ``workflow_run_id`` 取同步任务（run 派发 → 业务对象的一次解析）。

        ``IN-03`` 在同一事务里建 run 与任务，一个 run 只对应一个任务。
        """
        row = (
            await session.execute(
                text(
                    "SELECT sync_id, status, revision FROM insight_sync_task"
                    " WHERE tenant_id = :t AND workflow_run_id = :rid LIMIT 1"
                ),
                {"t": tenant_id, "rid": run_id},
            )
        ).mappings().first()
        return dict(row) if row else None

    async def finish(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        sync_id: str,
        expected_revision: int,
        expected_run_version: int,
        status: str,
        error_code: str | None = None,
        cursor_ref: str | None = None,
    ) -> None:
        """收尾。成功后保存新 cursor 供下次增量。"""
        if status not in {"succeeded", "failed", "cancelled"}:
            raise ValidationError(
                message="finish 只接受 succeeded/failed/cancelled",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        assignments: dict[str, Any] = {
            "status": status,
            "error_code": (error_code or "")[:512],
            "attempts": "attempts",  # 占位，下面单独自增
        }
        assignments.pop("attempts")
        if cursor_ref is not None:
            assignments["cursor_ref"] = cursor_ref[:1024]
        spec = CasSpec(
            table="insight_sync_task",
            scope={"tenant_id": tenant_id, "sync_id": sync_id},
            assignments=assignments,
            extra_where=["last_run_version = :__rv"],
        )
        sql, params = spec.build(expected_revision=expected_revision)
        params["__rv"] = expected_run_version
        result = await session.execute(text(sql), params)
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="同步任务已被修改或本次运行已过期",
                reason=ReasonCode.REVISION_CONFLICT,
            )
