"""insight 队列的业务处理器（``insight.sync`` / ``insight.import`` / ``insight.report``）。

## 三个队列，三种"能真做"的程度

| 队列 | 真正做的事 | 外部依赖 |
| --- | --- | --- |
| ``insight.import`` | 逐行校验 → 去重 → 写 ``insight_metric_observation`` + 行错误 → 收尾批次 | 只有**读文件**需要（``CAP_INSIGHT_IMPORT_READ``）；行数据也可由 payload 直接给 |
| ``insight.sync`` | 平台返回的行同样逐行写观测 + 保存新 cursor | 拉数需要（``CAP_INSIGHT_SYNC``） |
| ``insight.report`` | 回填 ``insight_report.conclusion``（CAS + 防陈旧回写） | 生成需要（``CAP_INSIGHT_REPORT``） |

``insight.import`` 是本模块里**唯一完全不依赖外部服务也能跑通**的队列：
只要 payload 带 ``rows``，整条链路（校验、去重、写库、收尾）都在本仓内完成。
这也是 ``IN-01`` 路由注释里那句「解析与写指标在后台执行」的实际落点。

## 为什么行错误要逐条落库

``insight_import_row_error`` 的唯一键是
``(tenant, import_id, row_no, column_name, error_code)``——
同一行同一列同一错误只记一次，所以**重试导入不会堆重复错误**。
用户看到的是「第 7 行 metric_date 不合法」，而不是「导入失败」。

## 为什么不把原始行写进错误表

``safe_detail`` 只描述"第几列不符合什么规则"。原始值可能含 PII，
一旦落库就会被日志/导出/客服工具带走。缺的只有调试便利，
换掉的是一条数据合规风险。
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from sparkrise.common.contracts.errors import (
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.external_ports import (
    CAP_INSIGHT_IMPORT_READ,
    CAP_INSIGHT_REPORT,
    CAP_INSIGHT_SYNC,
    PortNotConfiguredError,
    await_result,
    get_port,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.insight.application.queries.benchmark import (
    verify_snapshot_numbers,
)
from sparkrise.modules.insight.infrastructure.persistence.repositories import (
    DataImportRepository,
    ImportRowErrorRepository,
    MetricObservationRepository,
    ReportRepository,
    SyncTaskRepository,
)

log = get_logger("insight.tasks")

TASK_NAME_IMPORT = "sr.insight.import.media"
TASK_NAME_SYNC = "sr.insight.sync.integration"
TASK_NAME_REPORT = "sr.insight.report.batch"

#: 终态（重复投递直接返回，不重跑）
_TERMINAL_IMPORT = frozenset({"succeeded", "failed", "cancelled"})
_TERMINAL_SYNC = frozenset({"succeeded", "failed", "cancelled"})


class ImportPayload(BaseModel):
    """``insight.import`` 载荷：``rows`` 与文件读取二选一。"""

    model_config = ConfigDict(extra="forbid")

    import_id: str
    rows: list[dict[str, Any]] | None = None
    caliber_definition: dict[str, Any] | None = None


class SyncPayload(BaseModel):
    """``insight.sync`` 载荷：``rows`` 由 payload 给或由端口拉。"""

    model_config = ConfigDict(extra="forbid")

    sync_id: str
    rows: list[dict[str, Any]] | None = None
    source_batch_type: str = "incremental"


class ReportPayload(BaseModel):
    """``insight.report`` 载荷：``result`` 由 payload 给或由端口生成。"""

    model_config = ConfigDict(extra="forbid")

    report_id: str
    result: dict[str, Any] | None = None


class ImportRow(BaseModel):
    """一条导入行（**白名单字段**，多余字段拒）。"""

    model_config = ConfigDict(extra="forbid")

    content_id: str = Field(min_length=1, max_length=150)
    platform: str = Field(min_length=1, max_length=32)
    platform_account_ref: str = Field(min_length=1, max_length=191)
    metric_date: date
    window_start: datetime
    window_end: datetime
    counts: dict[str, Any]
    spend: Decimal | None = None
    revenue: Decimal | None = None
    currency: str | None = None
    public_metrics: dict[str, Any] | None = None


def _parse_row(raw: dict[str, Any]) -> tuple[ImportRow | None, str, str]:
    """解析一行；返回 ``(row, 出错列, 错误码)``。

    错误信息**只带列名与规则**，不带原值。
    """
    try:
        row = ImportRow.model_validate(raw)
    except Exception:  # noqa: BLE001 - pydantic 的 message 可能回显原值
        missing = [
            k
            for k in (
                "content_id",
                "platform",
                "platform_account_ref",
                "metric_date",
                "window_start",
                "window_end",
                "counts",
            )
            if raw.get(k) in (None, "")
        ]
        if missing:
            return None, missing[0], "missing_field"
        return None, "*", "row_rejected"
    if row.window_end <= row.window_start:
        return None, "window_end", "window_invalid"
    if row.spend is not None or row.revenue is not None:
        if not row.currency:
            return None, "currency", "currency_required"
    elif row.currency:
        return None, "currency", "amount_required"
    return row, "", ""


async def _fetch_import(session: Any, *, tenant_id: str, import_id: str) -> dict[str, Any]:
    row = (
        await session.execute(
            text(
                "SELECT import_id, workspace_id, library_id, business_node_id,"
                " format, status, caliber_version, source_platform,"
                " source_account_ref, file_key, object_id, revision,"
                " last_run_version, row_count, success_rows, error_rows"
                "  FROM insight_data_import"
                " WHERE tenant_id = :t AND import_id = :i LIMIT 1"
            ),
            {"t": tenant_id, "i": import_id},
        )
    ).mappings().first()
    if row is None:
        raise NotFoundError(message="导入批次不存在")
    return dict(row)


async def _fetch_sync(session: Any, *, tenant_id: str, sync_id: str) -> dict[str, Any]:
    row = (
        await session.execute(
            text(
                "SELECT sync_id, workspace_id, library_id, business_node_id,"
                " platform, sync_type, status, platform_account_ref, cursor_ref,"
                " window_start, window_end, revision, last_run_version"
                "  FROM insight_sync_task"
                " WHERE tenant_id = :t AND sync_id = :s LIMIT 1"
            ),
            {"t": tenant_id, "s": sync_id},
        )
    ).mappings().first()
    if row is None:
        raise NotFoundError(message="同步任务不存在")
    return dict(row)


async def _write_rows(
    session: Any,
    *,
    tenant_id: str,
    ctx: dict[str, Any],
    rows: list[dict[str, Any]],
    data_source: str,
    batch_id: str,
    batch_type: str,
    caliber_definition: dict[str, Any],
    error_sink: ImportRowErrorRepository | None,
) -> dict[str, int]:
    """逐行写观测。返回 ``{row_count, success_rows, error_rows, skipped}``。"""
    obs_repo = MetricObservationRepository()
    stats = {"row_count": len(rows), "success_rows": 0, "error_rows": 0, "skipped": 0}

    for idx, raw in enumerate(rows):
        row_no = idx + 1
        parsed, column, error_code = _parse_row(raw)
        if parsed is None:
            stats["error_rows"] += 1
            if error_sink is not None:
                await error_sink.record(
                    session,
                    tenant_id=tenant_id,
                    workspace_id=ctx["workspace_id"],
                    library_id=ctx["library_id"],
                    business_node_id=ctx["business_node_id"],
                    import_id=batch_id,
                    row_no=row_no,
                    error_code=error_code,
                    # 只描述列与规则，不回显原值
                    safe_detail=f"第 {row_no} 行 {column} 未通过校验（{error_code}）",
                    source_row=raw,
                    column_name=column,
                )
            continue

        existing = await obs_repo.find_existing(
            session,
            tenant_id=tenant_id,
            content_id=parsed.content_id,
            platform=parsed.platform,
            platform_account_ref=parsed.platform_account_ref,
            metric_date=parsed.metric_date,
            window_start=parsed.window_start,
            window_end=parsed.window_end,
            data_source=data_source,
            caliber_version=ctx["caliber_version"],
        )
        if existing is not None:
            # 9 列唯一键已存在：同口径同窗口不重复插（口径变化才应换 caliber_version）
            stats["skipped"] += 1
            continue

        await obs_repo.record(
            session,
            tenant_id=tenant_id,
            workspace_id=ctx["workspace_id"],
            library_id=ctx["library_id"],
            business_node_id=ctx["business_node_id"],
            content_id=parsed.content_id,
            platform=parsed.platform,
            platform_account_ref=parsed.platform_account_ref,
            data_source=data_source,
            metric_date=parsed.metric_date,
            window_start=parsed.window_start,
            window_end=parsed.window_end,
            caliber_version=ctx["caliber_version"],
            caliber_definition=caliber_definition,
            counts=parsed.counts,
            source_batch_id=batch_id,
            source_batch_type=batch_type,
            spend=parsed.spend,
            revenue=parsed.revenue,
            currency=parsed.currency,
            public_metrics=parsed.public_metrics,
        )
        stats["success_rows"] += 1

    return stats


async def handle_import(session: Any, envelope: Any) -> dict[str, Any]:
    """``insight.import``：写指标 → 记行错误 → 收尾批次。"""
    tenant_id = envelope.scope.tenant_id
    payload = ImportPayload.model_validate(envelope.payload)
    batch = await _fetch_import(session, tenant_id=tenant_id, import_id=payload.import_id)

    if str(batch["status"]) in _TERMINAL_IMPORT:
        return {
            "import_id": payload.import_id,
            "status": str(batch["status"]),
            "unchanged": True,
        }

    rows = payload.rows
    if rows is None:
        # 没有行数据 → 必须能读文件；读不了就明确失败（批次保持 parsing 可重试）
        port = get_port(CAP_INSIGHT_IMPORT_READ)
        if port is None:
            raise PortNotConfiguredError(CAP_INSIGHT_IMPORT_READ, task_name=TASK_NAME_IMPORT)
        read = await await_result(
            port(file_key=batch["file_key"], file_format=batch["format"])
        )
        rows = read if isinstance(read, list) else (read or {}).get("rows") or []

    if not rows:
        # 空文件：不是错误，但也不该假装导入了数据
        await DataImportRepository().finish(
            session,
            tenant_id=tenant_id,
            import_id=payload.import_id,
            expected_revision=int(batch["revision"]),
            expected_run_version=int(batch["last_run_version"]),
            status="failed",
            row_count=0,
            success_rows=0,
            error_rows=0,
            error_msg="导入文件没有任何数据行",
        )
        raise ValidationError(
            message="导入文件没有任何数据行（批次已标记 failed）",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    ctx = {
        "workspace_id": batch["workspace_id"],
        "library_id": batch["library_id"],
        "business_node_id": batch["business_node_id"],
        "caliber_version": str(batch["caliber_version"]),
    }
    stats = await _write_rows(
        session,
        tenant_id=tenant_id,
        ctx=ctx,
        rows=rows,
        data_source="manual_csv",
        batch_id=payload.import_id,
        batch_type="correction",
        caliber_definition=payload.caliber_definition
        or {"caliber_version": ctx["caliber_version"], "source": "manual_csv"},
        error_sink=ImportRowErrorRepository(),
    )

    # 有成功行就算 succeeded（部分失败通过 error_rows 表达）；全失败才 failed
    status = "succeeded" if stats["success_rows"] > 0 else "failed"
    await DataImportRepository().finish(
        session,
        tenant_id=tenant_id,
        import_id=payload.import_id,
        expected_revision=int(batch["revision"]),
        expected_run_version=int(batch["last_run_version"]),
        status=status,
        row_count=stats["row_count"],
        success_rows=stats["success_rows"],
        error_rows=stats["error_rows"],
        error_msg=None if status == "succeeded" else "所有行均未通过校验",
    )

    log.info(
        "指标导入完成",
        extra=log_extra(
            event_name="insight.import.done",
            operation_id=payload.import_id,
            safe_reason=f"ok={stats['success_rows']} err={stats['error_rows']}",
        ),
    )
    return {"import_id": payload.import_id, "status": status, **stats}


async def handle_sync(session: Any, envelope: Any) -> dict[str, Any]:
    """``insight.sync``：拉到的行写观测 → 保存新 cursor → 收尾。"""
    tenant_id = envelope.scope.tenant_id
    payload = SyncPayload.model_validate(envelope.payload)
    task = await _fetch_sync(session, tenant_id=tenant_id, sync_id=payload.sync_id)

    if str(task["status"]) in _TERMINAL_SYNC:
        return {
            "sync_id": payload.sync_id,
            "status": str(task["status"]),
            "unchanged": True,
        }

    rows = payload.rows
    new_cursor: str | None = None
    if rows is None:
        port = get_port(CAP_INSIGHT_SYNC)
        if port is None:
            raise PortNotConfiguredError(CAP_INSIGHT_SYNC, task_name=TASK_NAME_SYNC)
        fetched = await await_result(
            port(
                platform=task["platform"],
                platform_account_ref=task["platform_account_ref"],
                window_start=task["window_start"],
                window_end=task["window_end"],
                cursor_ref=task["cursor_ref"],
                sync_type=task["sync_type"],
            )
        )
        if isinstance(fetched, dict):
            rows = fetched.get("rows") or []
            new_cursor = fetched.get("cursor_ref")
        else:
            rows = fetched or []

    ctx = {
        "workspace_id": task["workspace_id"],
        "library_id": task["library_id"],
        "business_node_id": task["business_node_id"],
        # 同步任务没有 caliber_version 列：口径版本由同步类型表达
        "caliber_version": str(task["sync_type"]),
    }
    stats = await _write_rows(
        session,
        tenant_id=tenant_id,
        ctx=ctx,
        rows=rows,
        data_source="platform_api",
        batch_id=payload.sync_id,
        batch_type=payload.source_batch_type,
        caliber_definition={"caliber_version": str(task["sync_type"]), "source": "platform_api"},
        error_sink=None,
    )

    await SyncTaskRepository().finish(
        session,
        tenant_id=tenant_id,
        sync_id=payload.sync_id,
        expected_revision=int(task["revision"]),
        expected_run_version=int(task["last_run_version"]),
        status="succeeded" if stats["error_rows"] == 0 else "failed",
        error_code=None if stats["error_rows"] == 0 else "row_rejected",
        cursor_ref=new_cursor,
    )
    return {"sync_id": payload.sync_id, "status": "succeeded", **stats}


#: 模型可以自报的证据状态（``invalid`` 只能由服务端复算失败 ``mark_invalid`` 写入）
_MODEL_EVIDENCE_STATUS: frozenset[str] = frozenset({"sufficient", "insufficient", "partial"})


def _collect_texts(value: Any) -> list[str]:
    """递归取字符串/数值（Mapping 只取值不取键，避免字段名里的数字误报）。"""
    if value is None or isinstance(value, bool):
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (int, float, Decimal)):
        return [str(value)]
    if isinstance(value, dict):
        out: list[str] = []
        for item in value.values():
            out.extend(_collect_texts(item))
        return out
    if isinstance(value, (list, tuple, set, frozenset)):
        out = []
        for item in value:
            out.extend(_collect_texts(item))
        return out
    return []


def _deterministic_benchmark_evidence(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """服务端确定性生成 evidence（丢弃模型自由数组，防绕过数字复算的第二通道）。"""
    algorithm_version = snapshot.get("algorithm_version")
    rows: list[dict[str, Any]] = []
    for entry in snapshot.get("metrics") or []:
        if not isinstance(entry, dict):
            continue
        rows.append(
            {
                "metric": entry.get("metric"),
                "self_value": entry.get("self_value"),
                "median": entry.get("median"),
                "q1": entry.get("q1"),
                "q3": entry.get("q3"),
                "abs_diff": entry.get("abs_diff"),
                "rel_change": entry.get("rel_change"),
                "n_works": entry.get("n_works"),
                "n_authors": entry.get("n_authors"),
                "exclusions": dict(entry.get("exclusions") or {}),
                "algorithm_version": algorithm_version,
            }
        )
    sample = snapshot.get("sample") if isinstance(snapshot.get("sample"), dict) else {}
    rows.append(
        {
            "metric": "sample",
            "n_works": sample.get("n_works"),
            "n_authors": sample.get("n_authors"),
            "n_works_raw": sample.get("n_works_raw"),
            "window": snapshot.get("window"),
            "source_label": sample.get("source_label"),
            "sample_bias": sample.get("sample_bias"),
            "observation_age": sample.get("observation_age"),
            "limitations": list(sample.get("limitations") or []),
            "algorithm_version": algorithm_version,
        }
    )
    return rows


async def handle_report(session: Any, envelope: Any) -> dict[str, Any]:
    """``insight.report``：回填报告结论（CAS + 防陈旧回写）。"""
    tenant_id = envelope.scope.tenant_id
    payload = ReportPayload.model_validate(envelope.payload)

    repo = ReportRepository()
    report = await repo.get(session, tenant_id=tenant_id, report_id=payload.report_id)
    if report is None:
        raise NotFoundError(message="报告不存在")
    if report.get("conclusion") is not None:
        return {"report_id": payload.report_id, "unchanged": True}

    result = payload.result
    if result is None:
        port = get_port(CAP_INSIGHT_REPORT)
        if port is None:
            raise PortNotConfiguredError(CAP_INSIGHT_REPORT, task_name=TASK_NAME_REPORT)
        result = await await_result(
            port(
                report_type=report["report_type"],
                target_id=report["target_id"],
                data_snapshot=report["data_snapshot"],
                payload=envelope.payload,
            )
        )
    if not isinstance(result, dict) or not result.get("conclusion"):
        raise ValidationError(
            message="报告生成结果缺少 conclusion：拒绝写入空结论",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    conclusion = str(result["conclusion"])

    if report.get("report_type") == "industry_benchmark":
        # 只解释快照里的数字：模型输出（conclusion + 模型 evidence）出现白名单外数字
        # → 判 invalid、不落任何模型文字、run 走 failed。
        snapshot = report.get("data_snapshot")
        snapshot = snapshot if isinstance(snapshot, dict) else {}
        texts = [conclusion, *_collect_texts(result.get("evidence"))]
        if verify_snapshot_numbers(snapshot, texts):
            await repo.mark_invalid(
                session,
                tenant_id=tenant_id,
                report_id=payload.report_id,
                expected_revision=int(report["revision"]),
                expected_run_version=int(report["last_run_version"]),
                reason_code="REPORT_NUMERIC_MISMATCH",
            )
            return {
                "report_id": payload.report_id,
                "status": "invalid",
                "error_code": "REPORT_NUMERIC_MISMATCH",
            }
        # 证据状态只认快照（忽略模型自报状态）；evidence 用服务端确定性生成
        raw_status = snapshot.get("status")
        evidence_status = (
            raw_status
            if isinstance(raw_status, str) and raw_status in _MODEL_EVIDENCE_STATUS
            else "insufficient"
        )
        await repo.complete(
            session,
            tenant_id=tenant_id,
            report_id=payload.report_id,
            expected_revision=int(report["revision"]),
            expected_run_version=int(report["last_run_version"]),
            conclusion=conclusion,
            evidence=_deterministic_benchmark_evidence(snapshot),
            evidence_status=evidence_status,
        )
        return {"report_id": payload.report_id, "status": "completed"}

    # 缺省/非法一律 insufficient：绝不默认 sufficient
    raw_evidence_status = result.get("evidence_status")
    evidence_status = (
        raw_evidence_status
        if isinstance(raw_evidence_status, str)
        and raw_evidence_status in _MODEL_EVIDENCE_STATUS
        else "insufficient"
    )
    await repo.complete(
        session,
        tenant_id=tenant_id,
        report_id=payload.report_id,
        expected_revision=int(report["revision"]),
        expected_run_version=int(report["last_run_version"]),
        conclusion=conclusion,
        evidence=result.get("evidence"),
        evidence_status=evidence_status,
    )
    return {"report_id": payload.report_id, "status": "completed"}


__all__ = [
    "TASK_NAME_IMPORT",
    "TASK_NAME_SYNC",
    "TASK_NAME_REPORT",
    "ImportPayload",
    "SyncPayload",
    "ReportPayload",
    "ImportRow",
    "handle_import",
    "handle_sync",
    "handle_report",
]
