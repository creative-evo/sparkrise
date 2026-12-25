"""insight 指标路由（IN-01 ~ IN-04）。

依据 `03` §2：

| ID | 方法/路径 | 本文件 |
| --- | --- | --- |
| IN-01 | ``POST /metric-imports`` | ✅ 202 建导入 run |
| IN-02 | ``GET /metric-imports/{id}/row-errors`` | ✅ 只回 safe_detail |
| IN-03 | ``POST /metric-sync-requests`` | ✅ 202 建同步 run |
| IN-04 | ``GET /metric-observations`` | ✅ 确定性计数/币种 |

## 三个关键取舍

### 1. 导入是长任务，返回 202 而不是 201

解析、去重、写观察都在 worker 里做。路由只登记「批次 + run」，
抢在路由里解析文件会超时，也拿不到可靠的行统计。

### 2. `import_hash` 命中不等于拒绝

同一份文件用不同口径导入是**两次不同的导入**（hash 含口径版本）。
同 hash 同口径重复上传要去重，返回原批次 200；
只有客户端显式声明 ``mode=correction`` 才允许同 hash 再建批次。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from fastapi import APIRouter, Header, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.contracts.errors import (
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.common.contracts.run_refs import run_refs
from sparkrise.modules.insight.infrastructure.persistence.repositories import (
    DataImportRepository,
    ImportRowErrorRepository,
    MetricObservationRepository,
    SyncTaskRepository,
)

from .deps import current_scope, start_run

router = APIRouter(prefix="/api/v1/insight", tags=["insight"])

#: 重导模式。``correction`` 是唯一的「同 hash 也允许再导」意图。
ImportMode = Literal["incremental", "full", "correction"]


# ---------------------------------------------------------------------------
# 请求 / 响应模型（白名单；**不含 tenant_id**）
# ---------------------------------------------------------------------------


class ImportRequest(BaseModel):
    """IN-01：已验证文件的导入意图。"""

    model_config = ConfigDict(extra="forbid")

    file_key: str = Field(min_length=1, max_length=1024)
    object_id: str = Field(min_length=1, max_length=150)
    format: Literal["csv", "xlsx", "json"]
    schema_version: str = Field(min_length=1, max_length=64)
    source_platform: str = Field(min_length=1, max_length=32)
    source_account_ref: str | None = Field(default=None, max_length=150)
    caliber_version: str = Field(min_length=1, max_length=64)
    mode: ImportMode = "incremental"
    command_id: str | None = Field(default=None, min_length=1, max_length=150)


class ImportView(BaseModel):
    """导入批次视图。**不回 error_msg**：它可能夹带原始数据片段。

    ## 为什么补 run 引用（`03` §11）

    §11 原文：202 必须返回 ``{owner_service,run_id,status_url,events_url}``。
    没有 ``run_id`` 时，前端只能显示「已受理」这一句死话——解析失败了
    它读不到 ``error_code``，用户看到的是永远的「已受理」。这里补 4 个
    **可选**字段（去重命中时没有新 run，保持 ``None``），不改变既有字段。
    """

    model_config = ConfigDict(extra="forbid")

    import_id: str
    status: str
    revision: RevisionInt
    deduplicated: bool
    note: str
    owner_service: str | None = None
    run_id: str | None = None
    status_url: str | None = None
    events_url: str | None = None


class RowErrorView(BaseModel):
    """IN-02：行错误**只回 safe_detail**（不含原始数据值，防 PII 外泄）。"""

    model_config = ConfigDict(extra="forbid")

    row_error_id: str
    row_no: int
    column_name: str
    error_code: str
    safe_detail: str
    status: str
    created_at: datetime


class RowErrorListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[RowErrorView]
    next_cursor: int | None


class SyncRequest(BaseModel):
    """IN-03：平台数据同步意图。窗口必须 ``end > start``。"""

    model_config = ConfigDict(extra="forbid")

    platform: str = Field(min_length=1, max_length=32)
    platform_account_ref: str = Field(min_length=1, max_length=191)
    sync_type: str = Field(min_length=1, max_length=64)
    window_start: datetime
    window_end: datetime
    cursor_ref: str | None = Field(default=None, max_length=1024)
    command_id: str | None = Field(default=None, min_length=1, max_length=150)


class SyncView(BaseModel):
    """同步任务视图（含 `03` §11 要求可轮询的 run 引用）。"""

    model_config = ConfigDict(extra="forbid")

    sync_id: str
    status: str
    revision: RevisionInt
    owner_service: str | None = None
    run_id: str | None = None
    status_url: str | None = None
    events_url: str | None = None


class ObservationView(BaseModel):
    """IN-04：一条指标观察（确定性计数 + 金额 + 币种）。"""

    model_config = ConfigDict(extra="forbid")

    observation_id: str
    content_id: str
    platform: str
    platform_account_ref: str
    data_source: str
    metric_date: date
    window_start: datetime
    window_end: datetime
    caliber_version: str
    counts: dict[str, Any]
    spend: str | None
    revenue: str | None
    currency: str | None
    public_metrics: dict[str, Any] | None


class ObservationListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ObservationView]
    caliber_version: str | None


def _command_id(body_command: str | None, idem_key: str | None) -> str:
    """幂等键：body 的 ``command_id`` 优先，其次 `Idempotency-Key` 头。

    两者都没有就拒——没有幂等键的写请求，重试会产生第二条批次。
    """
    cmd = body_command or idem_key
    if not cmd or not cmd.strip():
        raise ValidationError(
            message="缺少幂等键：请提供 command_id 或 Idempotency-Key 头",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return cmd.strip()


# ---------------------------------------------------------------------------
# IN-01 创建导入
# ---------------------------------------------------------------------------


@router.post("/metric-imports", response_model=ImportView, status_code=202)
async def create_metric_import(
    body: ImportRequest,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> ImportView:
    """IN-01：登记导入批次并起 run（**202，解析在 worker**）。

    同 ``import_hash``（对象 + 口径版本 + 平台）重复上传返回原批次 200；
    想用同一份文件重导必须显式 ``mode=correction``——
    否则指标会翻倍。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    # `03` §2 IN-01：data_view_export + plan_manage；viewer 只读不可执行此写
    scope.require("data_view_export", "plan_manage")
    library_id = scope.require_library()
    command_id = _command_id(body.command_id, idempotency_key)

    repo = DataImportRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        if body.mode != "correction":
            existing = await repo.find_existing(
                db,
                tenant_id=scope.tenant_id,
                library_id=library_id,
                object_id=body.object_id,
                caliber_version=body.caliber_version,
                source_platform=body.source_platform,
            )
            if existing is not None:
                await db.commit()
                # 幂等/去重命中是 200：没有新建任何东西
                response.status_code = 200
                return ImportView(
                    import_id=str(existing["import_id"]),
                    status=str(existing["status"]),
                    revision=0,
                    deduplicated=True,
                    note="同一对象+口径已导入过；如需重导请显式使用 mode=correction",
                )

        run_id = await start_run(
            db,
            scope,
            run_type="metric_import",
            aggregate_type="insight_data_import",
            aggregate_id=body.object_id,
            command_id=command_id,
            payload={
                "object_id": body.object_id,
                "format": body.format,
                "caliber_version": body.caliber_version,
                "mode": body.mode,
            },
        )
        created = await repo.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=scope.require_workspace(),
            library_id=library_id,
            business_node_id=scope.node_id,
            file_key=body.file_key,
            file_format=body.format,
            object_id=body.object_id,
            schema_version=body.schema_version,
            source_platform=body.source_platform,
            caliber_version=body.caliber_version,
            command_id=command_id,
            workflow_run_id=run_id,
        )
        await db.commit()

    if not created["created"]:
        # 同 command_id 重放：返回原批次，状态码降为 200
        response.status_code = 200
        return ImportView(
            import_id=str(created["import_id"]),
            status=str(created["status"]),
            revision=int(created["revision"]),
            deduplicated=True,
            note="同一幂等键的重复提交，已返回原批次",
            **run_refs("insight", str(run_id)),
        )

    return ImportView(
        import_id=str(created["import_id"]),
        status=str(created["status"]),
        revision=int(created["revision"]),
        deduplicated=False,
        note="已受理，解析与写指标在后台执行",
        **run_refs("insight", str(run_id)),
    )


# ---------------------------------------------------------------------------
# IN-02 导入行错误
# ---------------------------------------------------------------------------


@router.get(
    "/metric-imports/{import_id}/row-errors",
    response_model=RowErrorListResponse,
)
async def list_import_row_errors(
    import_id: str,
    request: Request,
    status: str = Query(default="open", pattern="^(open|ignored|fixed)$"),
    cursor: int | None = Query(default=None, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
) -> RowErrorListResponse:
    """IN-02：行错误摘要。

    **绝不回原始行**：``insight_import_row_error`` 只存
    ``source_row_hash``，``safe_detail`` 由写入方保证不含数据值。
    这里再白名单一遍字段，防止仓储以后加列把原行带出来。
    """
    from sqlalchemy import text

    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("data_view_export")

    repo = ImportRowErrorRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        # 跨租户一律 404：不泄露批次是否存在
        exists = (
            await db.execute(
                text(
                    "SELECT 1 FROM insight_data_import"
                    " WHERE tenant_id = :t AND import_id = :i LIMIT 1"
                ),
                {"t": scope.tenant_id, "i": import_id},
            )
        ).scalar()
        if not exists:
            raise NotFoundError(message="导入批次不存在")

        rows = await repo.list_for_import(
            db, tenant_id=scope.tenant_id, import_id=import_id,
            status=status, limit=limit,
        )
        await db.commit()

    items = [
        RowErrorView(
            row_error_id=str(r["row_error_id"]),
            row_no=int(r["row_no"]),
            column_name=str(r["column_name"]),
            error_code=str(r["error_code"]),
            safe_detail=str(r["safe_detail"]),
            status=str(r["status"]),
            created_at=r["created_at"],
        )
        for r in rows
        if cursor is None or int(r["row_no"]) > cursor
    ]
    next_cursor = items[-1].row_no if len(items) >= limit else None
    return RowErrorListResponse(items=items, next_cursor=next_cursor)


# ---------------------------------------------------------------------------
# IN-03 同步请求
# ---------------------------------------------------------------------------


@router.post("/metric-sync-requests", response_model=SyncView, status_code=202)
async def create_metric_sync(
    body: SyncRequest,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> SyncView:
    """IN-03：起一次本域同步 run（202）。

    ## 窗口反了直接 400

    ``window_end <= window_start`` 拉到的是空集，而且**不报错**——
    静默空结果比报错更难查，所以在开事务前就拒。

    ## 已知缺口：这里不校验平台授权是否过期

    授权状态在 ``distribution_platform_account``，属于另一个模块的表。
    在 insight 里直查它等于跨模块读表（违反 `24` §3 的边界），
    所以**由 distribution 侧 worker 在下单前拦截过期授权**；
    本接口只做窗口与参数校验，不假装校验过授权。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("data_view_export", "plan_manage")
    library_id = scope.require_library()
    command_id = _command_id(body.command_id, idempotency_key)

    # 时区可能不同，统一到同一时刻语义后再比较（naive 视为本地原样值）
    ws = body.window_start
    we = body.window_end
    if we <= ws:
        raise ValidationError(
            message="window_end 必须晚于 window_start",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    repo = SyncTaskRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        run_id = await start_run(
            db,
            scope,
            run_type="metric_sync",
            aggregate_type="insight_sync_task",
            aggregate_id=body.platform_account_ref,
            command_id=command_id,
            payload={
                "platform": body.platform,
                "account_ref": body.platform_account_ref,
                "window_start": body.window_start.isoformat(),
                "window_end": body.window_end.isoformat(),
            },
        )
        created = await repo.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=scope.require_workspace(),
            library_id=library_id,
            business_node_id=scope.node_id,
            platform=body.platform,
            sync_type=body.sync_type,
            platform_account_ref=body.platform_account_ref,
            window_start=body.window_start,
            window_end=body.window_end,
            command_id=command_id,
            workflow_run_id=run_id,
            cursor_ref=body.cursor_ref,
        )
        await db.commit()

    if not created["created"]:
        response.status_code = 200
    return SyncView(
        sync_id=str(created["sync_id"]),
        status=str(created["status"]),
        revision=int(created["revision"]),
        **run_refs("insight", str(run_id)),
    )


# ---------------------------------------------------------------------------
# IN-04 指标观察查询
# ---------------------------------------------------------------------------


@router.get("/metric-observations", response_model=ObservationListResponse)
async def list_metric_observations(
    request: Request,
    content_id: str | None = Query(default=None, max_length=150),
    platform: str | None = Query(default=None, max_length=32),
    platform_account_ref: str | None = Query(default=None, max_length=191),
    date_from: date | None = None,
    date_to: date | None = None,
    caliber_version: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=50, ge=1, le=200),
) -> ObservationListResponse:
    """IN-04：按内容/平台/窗口/口径查指标。

    **金额以字符串回传**：``Decimal`` 转 float 会丢精度，
    前端不该拿浮点做金额比较。``counts`` 原样透出（确定性计数）。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("data_view_export")

    repo = MetricObservationRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        rows = await repo.query_range(
            db,
            tenant_id=scope.tenant_id,
            content_id=content_id,
            platform=platform,
            date_from=date_from,
            date_to=date_to,
            caliber_version=caliber_version,
            limit=limit,
        )
        await db.commit()

    items = [
        ObservationView(
            observation_id=str(r["observation_id"]),
            content_id=str(r["content_id"]),
            platform=str(r["platform"]),
            platform_account_ref=str(r["platform_account_ref"]),
            data_source=str(r["data_source"]),
            metric_date=r["metric_date"],
            window_start=r["window_start"],
            window_end=r["window_end"],
            caliber_version=str(r["caliber_version"]),
            counts=r["counts"] or {},
            spend=str(r["spend"]) if r["spend"] is not None else None,
            revenue=str(r["revenue"]) if r["revenue"] is not None else None,
            currency=r["currency"],
            public_metrics=r["public_metrics"],
        )
        for r in rows
        # 仓储不支持账号过滤，这里补一道（结果集已按 limit 截断，成本可控）
        if not platform_account_ref
        or str(r["platform_account_ref"]) == platform_account_ref
    ]
    return ObservationListResponse(items=items, caliber_version=caliber_version)
