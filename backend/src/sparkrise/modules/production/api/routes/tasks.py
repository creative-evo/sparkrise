"""生成任务路由（`PR-01`~`PR-03`）。

| ID | 方法/路径 | 实现 |
| --- | --- | --- |
| PR-01 | ``POST /api/v1/production/generation-tasks`` | ✅ 202 |
| PR-02 | ``GET /api/v1/production/generation-tasks`` | ✅ 游标 |
| PR-03 | ``GET /api/v1/production/generation-tasks/{task_id}`` | ✅ |

## 点数三段式（**这一片最容易写错的地方**）

`production_generate_task` 有三列：

| 列 | 含义 |
| --- | --- |
| ``points_reservation_id`` | 预扣凭据（任务启动时冻结点数） |
| ``cost_points`` | 实际消耗（预扣期间是**上限**，结算后是真实值） |
| ``billing_command_id`` | 结算命令（幂等） |

**为什么必须三段**：生成是长任务且可能失败。
- 只在成功时扣 → 并发任务会把余额花成负数
- 只在启动时扣 → 失败不退钱

所以本文件只做**前两段**（报价 → 冻结 → 建任务，同一事务），
**绝不在路由层扣点**：``settle``（第三段）由 worker 成功回调驱动，
且必须带 ``billing_command_id`` 幂等。路由里出现 ``settle`` 或直接写
``cost_points`` 实际值都是错的。

## 这套账与 ai 模块的现金预算账**不是一本账**

`26` DBT-057：``workflow_run.max_cost`` 是**供应商现金费用**准入上限，
`cost_points` 是**客户点数**。两者不能相加、不能互相换算后记到对方账上。
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from sparkrise.common.auth.capabilities import Capability
from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.common.contracts.run_refs import run_refs
from sparkrise.common.db import session_scope
from sparkrise.common.jsoncol import json_dict, json_list
from sparkrise.common.observability.logging import get_logger
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.production.api.routes.shared import (
    as_int,
    brand_rule_of,
    current_scope,
    decode_cursor,
    encode_cursor,
    engine_of,
    idempotency_key,
    points_of,
    workspace_of,
)
from sparkrise.modules.production.infrastructure.persistence.repositories import (
    GENERATE_MODES,
    MATERIAL_PREFERENCES,
    RATIOS,
    GenerateTaskRepository,
)

router = APIRouter(prefix="/api/v1/production", tags=["production"])

log = get_logger("production.routes.tasks")


def points_billing_enabled() -> bool:
    """点数功能总开关（``SPARKRISE_POINTS_ENABLED``，默认关闭）。

    关闭时 PR-01 不再冻结/校验点数、报价可按 0 点受理；只读查询照常。
    """
    from sparkrise.modules.account.infrastructure.adapters.points_port import (
        points_enabled,
    )

    return points_enabled()

#: 单 run 的执行上限（运营常量，不是客户契约）
RUN_MAX_STEPS = 8
RUN_MAX_TOKENS = 120_000


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------


class Quote(BaseModel):
    """报价确认。**点数只从这里来**，不接受「直接指定 cost_points」。

    ``quoted_points`` 默认须为正整数；点数功能关闭时（``SPARKRISE_POINTS_ENABLED=false``）
    AC-12 报价固定 0 点，此时允许 0（仍不接受负数）。
    """

    model_config = ConfigDict(extra="forbid")

    pricing_policy_id: str = Field(min_length=1, max_length=150)
    quoted_points: int = Field(ge=0)
    quote_id: str | None = Field(default=None, max_length=150)


class CreateGenerationTaskRequest(BaseModel):
    """`PR-01`：确认脚本/显式 Prompt + 素材快照 + 模型参数 + 报价确认。

    ``script_revision_id`` **必填**：显式 Prompt 也不能绕过脚本确认
    （`03` §362：「显式Prompt仍必带已确认script_revision_id及同hash」）。
    ``tenant_id``/``workspace_id``/``library_id`` 一律不从 body 取。
    """

    model_config = ConfigDict(extra="forbid")

    content_id: str = Field(min_length=1, max_length=150)
    script_revision_id: str = Field(min_length=1, max_length=150)
    explicit_prompt: str | None = Field(default=None, max_length=8000)
    script_snapshot: dict[str, Any] = Field(default_factory=dict)
    source_snapshot: dict[str, Any] = Field(default_factory=dict)

    mode: str = Field(min_length=1, max_length=32)
    ratio: str = Field(default="9:16", max_length=32)
    voice: str | None = Field(default=None, max_length=512)
    bgm: str | None = Field(default=None, max_length=512)
    target_duration: int = Field(default=30, gt=0, le=1800)
    material_preference: str = Field(default="real_first", max_length=512)
    avatar_id: str | None = Field(default=None, max_length=150)
    knowledge_ids: list[str] = Field(default_factory=list)
    asset_refs: list[dict[str, Any]] = Field(default_factory=list)

    model_version_id: str | None = Field(default=None, max_length=150)
    prompt_version_id: str | None = Field(default=None, max_length=150)
    workflow_version_id: str | None = Field(default=None, max_length=150)
    quote: Quote
    command_id: str | None = Field(default=None, max_length=1024)


class GenerationTaskAccepted(BaseModel):
    """`PR-01` 已受理（202）。**只表示任务已排队，不代表视频已生成。**

    ``workflow_run_id`` 是本域的既有字段名（不改），``run_id`` 是
    `03` §11 规定的统一键——两者同值，保留前者是为了不破坏既有调用方。
    """

    model_config = ConfigDict(extra="forbid")

    task_id: str
    workflow_run_id: str
    status: str
    cost_points: int
    points_reservation_id: str | None
    revision: RevisionInt
    accepted: bool
    note: str
    owner_service: str
    run_id: str
    status_url: str
    events_url: str


class GenerationTaskSummary(BaseModel):
    """`PR-02`：任务列表投影。

    **不返回 ``output_key``/``cover_key``/任何 URL**——`03` 原文
    「不返回私有永久URL」。对象是否需要下载由 asset 侧签发短时凭据。
    """

    model_config = ConfigDict(extra="forbid")

    task_id: str
    content_id: str
    mode: str
    ratio: str
    status: str
    progress: int
    cost_points: int
    artifact_id: str | None
    has_output: bool
    error_code: str | None
    created_at: datetime
    finished_at: datetime | None
    revision: RevisionInt


class GenerationTaskListResponse(BaseModel):
    """游标分页：``next_cursor`` 为 null 表示没有更多。"""

    model_config = ConfigDict(extra="forbid")

    items: list[GenerationTaskSummary]
    next_cursor: str | None
    summary: dict[str, Any]


class GenerationTaskDetail(BaseModel):
    """`PR-03`：详情 / 阶段 / 费用处理状态 / 来源版本。"""

    model_config = ConfigDict(extra="forbid")

    task_id: str
    workflow_run_id: str
    content_id: str
    mode: str
    ratio: str
    voice: str | None
    bgm: str | None
    target_duration: int
    material_preference: str
    avatar_id: str | None
    knowledge_ids: list[str]
    status: str
    stage: str
    progress: int
    error_code: str | None
    audit_status: str
    #: ``reserved``（已冻结点数）/``settled``（已结算）/``released``（已释放）
    billing_state: str
    cost_points: int
    artifact_id: str | None
    #: 来源版本：脚本修订引用 + 输入指纹 + 模型版本
    script_revision_ref: str | None
    input_hash: str | None
    model_version_id: str | None
    script_snapshot: dict[str, Any]
    source_snapshot: dict[str, Any]
    revision: RevisionInt
    created_at: datetime
    finished_at: datetime | None


# ---------------------------------------------------------------------------
# PR-01 建生成任务
# ---------------------------------------------------------------------------


@router.post(
    "/generation-tasks", response_model=GenerationTaskAccepted, status_code=202
)
async def create_generation_task(
    body: CreateGenerationTaskRequest, request: Request, response: Response
) -> GenerationTaskAccepted:
    """`PR-01`：**验范围/许可/预算/定价 → 冻结点数 → 建任务 + 建 run → 202**。

    ## 路由层做的三件事（顺序固定）

    1. **报价**：``quote`` 必带，且 ``pricing_policy_id`` 必须与请求一致。
       缺价直接拒——`03`「未配置动作定价不发供应商请求」。
    2. **冻结**：``reserve_points`` 写 ``points_reservation_id`` 与预扣上限。
       这一步在**提交前**完成，所以对外只可能出现「已冻结且任务存在」，
       不会出现「任务在跑但没冻结点数」。
    3. **建任务 + 建 run**：run 先于任务（``generate_task.workflow_run_id``
       有外键指向 ``production_workflow_run``）。

    ## 路由层**不做**的事

    - **不扣点**：``cost_points`` 的实际值只能由 ``settle`` 写
    - **不调供应商**：真正调用由 worker 领取 run 后做
    - **不签发下载地址**：产物登记在 asset 域

    ## 许可与预算

    素材许可（``asset_refs`` 的 ``commercial``/``channels``）与点数余额
    分别在 asset / account 域，plan 与 production 都不能跨模块查表
    （`AGENTS.md` 硬边界）。所以这里固定**客户端提交的素材快照**
    （``source_snapshot``），点数经 **typed port**（``PointsPort`` →
    ``AccountPointsPort``，在 ``app/ports.py`` 装配）同步冻结——
    跨域不共享 Session，account 在自己 UoW 里提交。

    **旧实现在这里写 ``resv_<task_id>`` 并发一条 Outbox 事件**，而那条
    事件全仓没有消费者：任务不冻结点数就能跑，等于免费无限生成。
    现在余额不足会真的拒绝（409 / ``BUDGET_EXCEEDED``），任务行不落库。
    """
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    key = idempotency_key(request, body.command_id)
    ws = workspace_of(scope)

    _validate(body)

    # 品牌禁用词统一校验（53 §11.1）：提示词命中品牌禁用词 → 422 E2002
    if body.explicit_prompt and body.explicit_prompt.strip():
        brand_rule = brand_rule_of(request)
        await brand_rule.check_banned_words(
            tenant_id=scope.tenant_id,
            library_id=scope.library_id,
            business_node_id=scope.library_id,
            text=body.explicit_prompt,
            field="explicit_prompt",
        )

    tasks = GenerateTaskRepository()
    runs = WorkflowRunRepository("production")
    # 点数真账在 account：经装配好的 typed port 同步冻结（不写假 ID、不发无人消费的事件）
    points = points_of(request) if points_billing_enabled() else None

    async with session_scope(engine_of(request)) as db:
        run = await runs.start(
            db,
            tenant_id=scope.tenant_id,
            run_type="production.generate",
            aggregate_type="content_item",
            aggregate_id=body.content_id,
            aggregate_revision=1,
            command_id=key,
            input_payload={
                "content_id": body.content_id,
                "script_revision_id": body.script_revision_id,
                "explicit_prompt": body.explicit_prompt,
                "mode": body.mode,
                "ratio": body.ratio,
                "model_version_id": body.model_version_id,
                "pricing_policy_id": body.quote.pricing_policy_id,
                "quoted_points": body.quote.quoted_points,
                "source_snapshot": body.source_snapshot,
            },
            max_steps=RUN_MAX_STEPS,
            max_tokens=RUN_MAX_TOKENS,
            # 现金准入上限取报价点数以外的 0：本 run 的供应商现金由
            # ai 预算账单独管，这里不重复给额度（给了就会绕过 ai 的限额）
            max_cost=Decimal("0"),
            budget_currency="CNY",
            workspace_id=ws,
            library_id=scope.library_id,
            business_node_id=scope.library_id,
        )

        task = await tasks.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=ws,
            library_id=scope.library_id or ws,
            business_node_id=scope.library_id or ws,
            content_id=body.content_id,
            mode=body.mode,
            workflow_run_id=str(run["run_id"]),
            # 幂等键直接用请求级 key：generate_task 的应用层预检按它查重
            idempotency_key=key,
            ratio=body.ratio,
            voice=body.voice,
            bgm=body.bgm,
            target_duration=body.target_duration,
            material_preference=body.material_preference,
            avatar_id=body.avatar_id,
            knowledge_ids=body.knowledge_ids,
            asset_refs=body.asset_refs,
            model_version_id=body.model_version_id,
            script_revision_ref=body.script_revision_id,
            script_snapshot={
                **body.script_snapshot,
                "script_revision_id": body.script_revision_id,
                "explicit_prompt": body.explicit_prompt,
            },
            source_snapshot=body.source_snapshot,
            pricing_policy_id=body.quote.pricing_policy_id,
            prompt_version_id=body.prompt_version_id,
            workflow_version_id=body.workflow_version_id,
        )

        if task["idempotent"]:
            # 幂等命中：返回原任务（**不再冻结第二次点数**）
            row = await tasks.get(
                db, tenant_id=scope.tenant_id, task_id=str(task["task_id"])
            )
            await db.commit()
            response.status_code = 200
            if row is None:
                raise NotFoundError(message="任务不存在")
            return GenerationTaskAccepted(
                task_id=str(row["task_id"]),
                workflow_run_id=str(row["workflow_run_id"]),
                status=str(row["status"]),
                cost_points=as_int(row["cost_points"]),
                points_reservation_id=row["points_reservation_id"],
                revision=as_int(row["revision"], 1),
                accepted=True,
                note="幂等命中：返回已受理的同一任务",
                **run_refs("production", str(row["workflow_run_id"])),
            )

        # ---- 冻结：**同步调 account 的 typed port**，不再写假 ID 发事件 ----
        #
        # 旧实现在这里写 ``resv_<task_id>`` 并发一条
        # ``production.points.reserve.requested`` 事件——那条事件**全仓没有
        # 消费者**，于是任务可以免费无限跑（`E3002` 永远不触发）。
        # 现在：port 在自己的 UoW 里真冻结，余额不足抛
        # ``InsufficientBudgetError``（409 / ``BUDGET_EXCEEDED``）；
        # 本域事务随异常回滚，**任务行不会落库**。
        reservation_id: str | None = None
        if points is not None and body.quote.quoted_points > 0:
            reservation = await points.reserve_points(
                tenant_id=scope.tenant_id,
                reserved_points=body.quote.quoted_points,
                source_kind="production",
                source_ref=str(run["run_id"]),
                command_id=key[:150],
                request_payload={
                    "source": "production.generate",
                    "task_id": str(task["task_id"]),
                    "run_id": str(run["run_id"]),
                    "pricing_policy_id": body.quote.pricing_policy_id,
                    "points": body.quote.quoted_points,
                },
            )
            reservation_id = reservation.reservation_id
        try:
            if reservation_id is not None:
                await tasks.reserve_points(
                    db,
                    tenant_id=scope.tenant_id,
                    task_id=str(task["task_id"]),
                    expected_revision=as_int(task["revision"], 1),
                    reservation_id=reservation_id,
                    reserved_points=body.quote.quoted_points,
                )
            await db.commit()
        except Exception:
            # 本域没提交成 → 把刚冻结的点数还回去（best effort）。
            # 补偿也失败时，预约的 expires_at 到期会被 control 回收。
            if reservation_id is not None:
                await _release_quietly(
                    points,
                    tenant_id=scope.tenant_id,
                    reservation_id=reservation_id,
                    reason="production 建任务事务失败",
                )
            raise

    return GenerationTaskAccepted(
        task_id=str(task["task_id"]),
        workflow_run_id=str(run["run_id"]),
        status=str(task["status"]),
        cost_points=body.quote.quoted_points,
        points_reservation_id=reservation_id,
        revision=as_int(task["revision"], 1),
        accepted=True,
        note=(
            "生成任务已受理；点数已冻结，成功结算/失败释放由 worker 驱动"
            if reservation_id is not None
            else "生成任务已受理；点数功能未启用，本次不冻结/不扣点"
        ),
        **run_refs("production", str(run["run_id"])),
    )


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


async def _release_quietly(
    points: Any, *, tenant_id: str, reservation_id: str, reason: str
) -> None:
    """释放冻结的补偿动作：**失败只记日志，不掩盖原始异常**。

    本域事务已经失败，再抛一个「释放失败」只会把真正的成因挤掉；
    释放没做成时预约会在 ``expires_at`` 到期后被 control 回收
    （先还额度再标 expired），不会永久占用。
    """
    try:
        await points.release_points(
            tenant_id=tenant_id, reservation_id=reservation_id, reason=reason
        )
    except Exception as exc:  # noqa: BLE001 - 补偿失败不得覆盖原始异常
        log.warning(
            "点数释放补偿失败（等待 TTL 回收）",
            extra={
                "event_name": "production.points.release.failed",
                "reservation_id": reservation_id,
                "error_type": type(exc).__name__,
            },
        )


# ---------------------------------------------------------------------------
# PR-02 任务列表
# ---------------------------------------------------------------------------


@router.get("/generation-tasks", response_model=GenerationTaskListResponse)
async def list_generation_tasks(
    request: Request,
    status: str | None = Query(default=None, max_length=32),
    content_id: str | None = Query(default=None, max_length=150),
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=50, ge=1, le=200),
) -> GenerationTaskListResponse:
    """`PR-02`：游标分页的任务 + 受控 run 投影。

    ## 为什么用游标而不是 offset

    生成任务在翻页过程中会持续新增。offset 分页会把新插入的行挤到
    上一页造成**重复**，或把行挤到下一页造成**漏读**。键集游标
    ``(created_at, task_id)`` 不会。

    ## 为什么同时取 ``limit + 1``

    多看一条即可判断「还有没有下一页」，不必再发一次 ``COUNT(*)``
    （大表 COUNT 是慢查询）。
    """
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    if status is not None and status not in {
        "generating", "ready", "failed", "cancelled", "expired",
    }:
        raise ValidationError(
            message=f"非法 status {status}", reason=ReasonCode.VALIDATION_FAILED
        )

    where = ["tenant_id = :t"]
    params: dict[str, Any] = {"t": scope.tenant_id, "lim": limit + 1}
    if status is not None:
        where.append("status = :st")
        params["st"] = status
    if content_id is not None:
        where.append("content_id = :cid")
        params["cid"] = content_id
    decoded = decode_cursor(cursor)
    if decoded is not None:
        where.append("(created_at < :c_at OR (created_at = :c_at AND task_id < :c_id))")
        params["c_at"] = decoded[0]
        params["c_id"] = decoded[1]

    async with session_scope(engine_of(request)) as db:
        rows = (
            await db.execute(
                text(
                    "SELECT task_id, content_id, mode, ratio, status, progress,"
                    " cost_points, artifact_id, output_key, error_code,"
                    " created_at, finished_at, revision"
                    "  FROM production_generate_task"
                    f" WHERE {' AND '.join(where)}"
                    " ORDER BY created_at DESC, task_id DESC LIMIT :lim"
                ),
                params,
            )
        ).mappings().all()
        await db.commit()

    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = (
        encode_cursor(page[-1]["created_at"], str(page[-1]["task_id"]))
        if has_more and page
        else None
    )
    by_status: dict[str, int] = {}
    for row in page:
        by_status[row["status"]] = by_status.get(row["status"], 0) + 1
    return GenerationTaskListResponse(
        items=[_summary(dict(r)) for r in page],
        next_cursor=next_cursor,
        summary={"total": len(page), "by_status": by_status},
    )


# ---------------------------------------------------------------------------
# PR-03 任务详情
# ---------------------------------------------------------------------------


@router.get("/generation-tasks/{task_id}", response_model=GenerationTaskDetail)
async def get_generation_task(task_id: str, request: Request) -> GenerationTaskDetail:
    """`PR-03`：详情/阶段/费用处理状态/来源版本。

    `03` 原文「成功需Saga终结」——所以 ``status='ready'`` 只有在
    ``billing_command_id`` 已写入（结算完成）时才如实呈现；
    费用处理状态由 ``billing_state`` 明说，避免前端把「已出片未结算」
    误当「已完成」。
    """
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)

    repo = GenerateTaskRepository()
    async with session_scope(engine_of(request)) as db:
        row = await repo.get(db, tenant_id=scope.tenant_id, task_id=task_id)
        await db.commit()
    if row is None:
        raise NotFoundError(message="生成任务不存在")
    return _detail(row)


# ---------------------------------------------------------------------------
# 内部
# ---------------------------------------------------------------------------


def _validate(body: CreateGenerationTaskRequest) -> None:
    """契约级校验（值与仓储白名单同源，避免两处漂移）。"""
    if body.mode not in GENERATE_MODES:
        raise ValidationError(
            message=f"非法 mode {body.mode}；允许 {sorted(GENERATE_MODES)}",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if body.ratio not in RATIOS:
        raise ValidationError(
            message=f"不支持的 ratio {body.ratio}", reason=ReasonCode.VALIDATION_FAILED
        )
    if body.material_preference not in MATERIAL_PREFERENCES:
        raise ValidationError(
            message=f"非法 material_preference {body.material_preference}",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if points_billing_enabled():
        if not body.quote.quoted_points:
            raise ValidationError(
                message="缺少报价确认（quoted_points）",
                reason=ReasonCode.POLICY_MISSING,
            )
    elif body.quote.quoted_points < 0:
        raise ValidationError(
            message="quoted_points 不能为负",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if not body.script_revision_id:
        # 显式 Prompt 也不能绕过脚本确认
        raise ValidationError(
            message="必须提供已确认的 script_revision_id",
            reason=ReasonCode.VALIDATION_FAILED,
        )


def _summary(row: dict[str, Any]) -> GenerationTaskSummary:
    return GenerationTaskSummary(
        task_id=str(row["task_id"]),
        content_id=str(row["content_id"]),
        mode=str(row["mode"]),
        ratio=str(row["ratio"]),
        status=str(row["status"]),
        progress=as_int(row["progress"]),
        cost_points=as_int(row["cost_points"]),
        artifact_id=row.get("artifact_id"),
        has_output=bool(row.get("output_key")),
        error_code=(row.get("error_code") or None),
        created_at=row["created_at"],
        finished_at=row.get("finished_at"),
        revision=as_int(row["revision"], 1),
    )


def _detail(row: dict[str, Any]) -> GenerationTaskDetail:
    return GenerationTaskDetail(
        task_id=str(row["task_id"]),
        workflow_run_id=str(row["workflow_run_id"]),
        content_id=str(row["content_id"]),
        mode=str(row["mode"]),
        ratio=str(row["ratio"]),
        voice=row.get("voice") or None,
        bgm=row.get("bgm") or None,
        target_duration=as_int(row.get("target_duration"), 30),
        material_preference=str(row.get("material_preference") or "real_first"),
        avatar_id=row.get("avatar_id"),
        knowledge_ids=[
            str(x)
            for x in json_list(
                row.get("knowledge_ids"),
                column="production_generate_task.knowledge_ids",
            )
        ],
        status=str(row["status"]),
        stage=_stage(str(row["status"])),
        progress=as_int(row.get("progress")),
        error_code=(row.get("error_code") or None),
        audit_status=str(row.get("audit_status") or "pending"),
        billing_state=_billing_state(row),
        cost_points=as_int(row.get("cost_points")),
        artifact_id=row.get("artifact_id"),
        script_revision_ref=row.get("script_revision_ref"),
        input_hash=row.get("input_hash"),
        model_version_id=row.get("model_version_id"),
        script_snapshot=json_dict(
            row.get("script_snapshot"),
            column="production_generate_task.script_snapshot",
        ),
        source_snapshot=json_dict(
            row.get("source_snapshot"),
            column="production_generate_task.source_snapshot",
        ),
        revision=as_int(row.get("revision"), 1),
        created_at=row["created_at"],
        finished_at=row.get("finished_at"),
    )


def _stage(status: str) -> str:
    """任务状态 → 对外阶段名（不改 DDL 状态机，只做展示投影）。"""
    return {
        "generating": "generating",
        "ready": "completed",
        "failed": "failed",
        "cancelled": "cancelled",
        "expired": "expired",
    }.get(status, status)


def _billing_state(row: dict[str, Any]) -> str:
    """费用处理状态：**结算凭据存在才算 settled**。

    不能只看 ``status='ready'`` 就报「已结算」——成功但未结算的任务
    对账时是有差额的，必须让前端看得见。
    """
    if row.get("billing_command_id"):
        return "settled"
    if row.get("points_reservation_id"):
        return "released" if str(row["status"]) in {"failed", "cancelled", "expired"} else "reserved"
    if str(row["status"]) in {"failed", "cancelled", "expired"}:
        return "released"
    return "none"
