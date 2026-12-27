"""计划路由（`PL-01` / `PL-02` / `PL-08`）。

| ID | 方法/路径 | 实现 |
| --- | --- | --- |
| PL-01 | ``GET /api/v1/plan/plans`` | ✅ |
| PL-01 | ``POST /api/v1/plan/plans`` | ✅ 201 |
| PL-01 | ``PATCH /api/v1/plan/plans`` | ✅ （``plan_id`` 在 body） |
| PL-02 | ``POST /api/v1/plan/plans/{plan_id}/generation-requests`` | ✅ 202 |
| PL-08 | ``POST /api/v1/plan/plans/{plan_id}/export-requests`` | ✅ 202 |

## `PATCH /plans` 为什么把 ``plan_id`` 放 body

`03` §2 原文写 ``GET/POST/PATCH /plans``——表里其余条目要定位单个对象时
都显式写 ``{id}``（如 ``/plans/{id}/generation-requests``）。这里没有 ``{id}``，
说明契约就是「对 /plans 资源族发 PATCH，目标由 body 指明」。
**契约冻结，不自行改成 ``PATCH /plans/{id}``。**

## 用户目标状态 vs 执行 run 状态

`03` 该行原文「用户目标业务状态，与执行run状态分开」：

- ``plan_plan.status``：``draft/generating/ready/confirmed/failed/archived``
- ``plan_workflow_run.status``：``queued/running/succeeded/failed/...``

生成请求只推进 run，并把计划打到 ``generating``；**run 的成功与否不回写
成计划的确认状态**——计划是否可用由人确认（`PL-05` 是内容项确认，
计划确认走仓储 ``confirm``），两者不能混为一谈。
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.auth.capabilities import Capability
from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.common.contracts.run_refs import run_links
from sparkrise.common.db import ensure_utc, session_scope, to_db_naive
from sparkrise.common.jsoncol import json_dict, json_list
from sparkrise.common.outbox import OutboxRepository
from sparkrise.common.workflow import WorkflowRunRepository, task_envelope
from sparkrise.modules.plan.api.routes.shared import (
    Page,
    after_clause,
    as_int,
    current_scope,
    decode_cursor,
    engine_of,
    filter_fingerprint,
    guard_idem,
    idem_begin,
    idem_commit,
    idempotency_key,
    if_match_revision,
    library_of,
    page_of,
    workspace_of,
)
from sparkrise.modules.plan.infrastructure.persistence.repositories import (
    PRODUCT_STAGES,
    PlanRepository,
)

log = get_logger("plan.routes")

router = APIRouter(prefix="/api/v1/plan", tags=["plan"])

#: 单 run 的执行上限（运营常量，不是客户契约）。
#: 与 ``ai_budget_account`` 无关——这是「防一个病态 run 烧光整月预算」的准入阀。
RUN_MAX_STEPS = 12
RUN_MAX_TOKENS = 200_000


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------


class PlanView(BaseModel):
    """`PL-01`：计划白名单视图。

    金额/预算用**十进制字符串**（`23` §：BigInt/金额/revision 用十进制
    字符串不丢精度），不转 float。
    """

    model_config = ConfigDict(extra="forbid")

    plan_id: str
    product_stage: str
    audience: str
    scenes: list[str]
    selling_points: list[str]
    content_style: dict[str, Any]
    platforms: list[str]
    plan_period: str
    period_start: date | None
    period_end: date | None
    status: str
    budget: str | None
    pricing_currency: str | None
    knowledge_ids: list[str]
    brand_constraints: str | None
    custom_fields: dict[str, Any]
    workflow_run_id: str | None
    revision: RevisionInt
    confirmed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class CreatePlanRequest(BaseModel):
    """`PL-01` POST：**四必填**（``03``：「四必填 product_stage/audience/
    selling_points/plan_period；场景/风格/平台可选」）。

    ``tenant_id``/``workspace_id``/``library_id`` 一律不从 body 取。
    """

    model_config = ConfigDict(extra="forbid")

    product_stage: str = Field(min_length=1, max_length=32)
    audience: str = Field(min_length=1, max_length=512)
    selling_points: list[str] = Field(min_length=1)
    plan_period: str = Field(min_length=1, max_length=512)
    scenes: list[str] = Field(default_factory=list)
    content_style: dict[str, Any] = Field(default_factory=dict)
    platforms: list[str] = Field(default_factory=list)
    period_start: date | None = None
    period_end: date | None = None
    #: 预算与币种**成对**（仓储与 asset_product_profile 同规则）
    budget: str | None = None
    pricing_currency: str | None = Field(default=None, max_length=3)
    knowledge_ids: list[str] = Field(default_factory=list)
    brand_constraints: str | None = None
    command_id: str | None = Field(default=None, max_length=150)


class UpdatePlanRequest(BaseModel):
    """`PL-01` PATCH：目标/因素/自定义字段/预算/日期（全可选）。

    只列 ``03`` 该行点名的五类；未列出的列（``status``/``confirmed_*``）
    不开放 —— 状态推进走各自专用动作，不能让 PATCH 直接改。
    """

    model_config = ConfigDict(extra="forbid")

    plan_id: str = Field(min_length=1, max_length=150)
    audience: str | None = Field(default=None, min_length=1, max_length=512)
    scenes: list[str] | None = None
    selling_points: list[str] | None = None
    content_style: dict[str, Any] | None = None
    platforms: list[str] | None = None
    plan_period: str | None = Field(default=None, min_length=1, max_length=512)
    period_start: date | None = None
    period_end: date | None = None
    budget: str | None = None
    pricing_currency: str | None = Field(default=None, max_length=3)
    custom_fields: dict[str, Any] | None = None
    brand_constraints: str | None = None


class GenerationRequest(BaseModel):
    """`PL-02`：输入版本/知识/模型/模板。

    **不接受脚本内容**——生成只认「已存在的输入版本引用」，
    否则客户端可以塞一段没经过确认的输入进来。
    """

    model_config = ConfigDict(extra="forbid")

    knowledge_ids: list[str] = Field(default_factory=list)
    model_version_id: str | None = Field(default=None, max_length=150)
    prompt_version_id: str | None = Field(default=None, max_length=150)
    workflow_version_id: str | None = Field(default=None, max_length=150)
    product_stage_version: str | None = Field(default=None, max_length=150)
    template_id: str | None = Field(default=None, max_length=150)
    input_snapshot: dict[str, Any] = Field(default_factory=dict)
    command_id: str | None = Field(default=None, max_length=150)


class RunAccepted(BaseModel):
    """生成/导出类已受理（202）。**只表示受理，不代表已完成。**

    ``status_url`` / ``events_url`` 由服务端给（`03` §11）——前端**不许**
    自己拼 ``/api/v1/plan/runs/{run_id}``，否则后端调路由时会静默失效。

    ## ``record_id`` 是什么

    导出类受理（`PL-08`）的**产物引用**：导出记录的权威行在 asset 域
    （``asset_export_record``），客户端拿这个 ID 去 `PL-11`
    （``GET /plans/{id}/export-requests/{record_id}``）查状态与下载地址。

    **可选字段**（缺省 ``None``）：生成类受理（`PL-02`）没有导出记录，
    强制它填一个假 ID 会让前端把「生成」也当成「有文件可下」。
    """

    model_config = ConfigDict(extra="forbid")

    plan_id: str
    run_id: str
    run_type: str
    status: str
    accepted: bool
    note: str
    owner_service: str
    status_url: str
    events_url: str
    #: `PL-08` 的导出记录 ID（`PL-11` 用它查产物）；其它受理为 ``None``
    record_id: str | None = None


class PlanExportView(BaseModel):
    """`PL-11`：导出记录的状态与受控下载（`03` §2 补登记）。

    ## 为什么 ``download_url`` 只有 ``completed`` 才有值

    未完成时给一个签名 URL 等于承诺一个可能永远不存在的对象：前端会显示
    「可下载」而点开是 404。所以 ``pending``/``failed`` 只回状态——
    「还在跑」和「跑挂了」必须能区分，二者都不能伪装成「已导出」。

    ``download_url`` 带签名、**短时有效**（`AS-27` 同口径 5 分钟），
    **不写业务表、不入日志**（`37` §13.1）；``expires_at`` 让前端知道何时该重取。
    """

    model_config = ConfigDict(extra="forbid")

    record_id: str
    plan_id: str
    export_format: str
    status: str
    size_bytes: int | None = None
    #: 对象键**不是**权限凭据（下载必须走签名 URL）；只作运维对账用
    object_key: str | None = None
    download_url: str | None = None
    download_expires_at: datetime | None = None
    revision: RevisionInt
    updated_at: datetime | None = None


class ExportRequest(BaseModel):
    """`PL-08`：版本/格式 → 导出命令交 asset 所有者。"""

    model_config = ConfigDict(extra="forbid")

    #: 只放行**有渲染器**的格式。
    #:
    #: 原白名单是 ``docx|xlsx|pdf|mp4|zip``，但 ``export_render.SUPPORTED_FORMATS``
    #: 只有 docx/xlsx —— 放行 pdf/mp4/zip 的后果是 ``retry_or_dead`` 试尽至
    #: ``dead``，record 停在 ``pending``、对象存储零写入，用户在页面上等到
    #: 一个永远不会完成的导出。**契约先收窄再谈扩展**：要支持新格式，先补
    #: 渲染器再改这一个 pattern 与 ``03`` 的 PL-08 行，顺序不能反。
    export_format: str = Field(pattern="^(docx|xlsx)$")
    plan_revision: RevisionInt | None = Field(default=None, ge=1)
    include: list[str] = Field(default_factory=list)
    command_id: str | None = Field(default=None, max_length=150)


# ---------------------------------------------------------------------------
# PL-01 计划
# ---------------------------------------------------------------------------


@router.get("/plans", response_model=Page[PlanView])
async def list_plans(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    status: str | None = Query(default=None, max_length=32),
    cursor: str | None = Query(default=None, max_length=512),
) -> Page[PlanView]:
    """`PL-01` GET：本租户计划列表（软删的不返回）。

    **不按 ``library_id`` 过滤**：计划的可见范围是租户，
    库只是创建时落库的归属，跨库列表是产品页的既有需求。

    ## 为什么是 ``Page`` 而不是裸数组

    `31:115` 明文 ``Page<PlanView> / 200``；`31` §1 要求
    ``data={items,next_cursor}``、``total`` 省略。旧实现返回裸数组，
    前端只能拿到「一页」，超出 ``limit`` 的计划静默消失。

    ## 游标为什么绑过滤指纹

    `31` §1「变过滤重置 cursor」：换了 ``status`` 还拿旧游标，会从错误
    位置继续翻，静默漏行。指纹不符直接 422 让前端从第一页重取。
    """
    from sqlalchemy import text

    scope = current_scope(request)
    scope.require(Capability.PLAN_MANAGE)
    if status is not None and status not in {
        "draft", "generating", "ready", "confirmed", "failed", "archived",
    }:
        raise ValidationError(
            message=f"非法 status {status}", reason=ReasonCode.VALIDATION_FAILED
        )

    filters = filter_fingerprint("plans", scope.tenant_id, status)
    pos = decode_cursor(cursor, filters=filters)
    after = (
        None
        if pos is None
        else (to_db_naive(datetime.fromisoformat(pos[0])), pos[1])
    )

    where = "tenant_id = :t AND deleted_at IS NULL"
    params: dict[str, Any] = {"t": scope.tenant_id, "lim": limit + 1}
    if status is not None:
        where += " AND status = :st"
        params["st"] = status
    keyset, after_params = after_clause(after, id_col="plan_id")
    params.update(after_params)

    async with session_scope(engine_of(request)) as db:
        rows = (
            await db.execute(
                text(
                    "SELECT plan_id, product_stage, audience, scenes,"
                    " selling_points, content_style, platforms, plan_period,"
                    " period_start, period_end, status, budget, pricing_currency,"
                    " knowledge_ids, brand_constraints, custom_fields,"
                    " workflow_run_id, revision, confirmed_at, created_at, updated_at"
                    f"  FROM plan_plan WHERE {where}{keyset}"
                    " ORDER BY created_at DESC, plan_id DESC LIMIT :lim"
                ),
                params,
            )
        ).mappings().all()
        await db.commit()

    items, next_cursor = page_of(
        [dict(r) for r in rows],
        limit=limit,
        filters=filters,
        # 排序键与 SQL 的 ORDER BY 必须一致，否则游标指向的位置对不上
        key=lambda r: (ensure_utc(r["created_at"]), r["plan_id"]),
    )
    return Page[PlanView](
        items=[_plan_view(r) for r in items], next_cursor=next_cursor
    )


@router.post("/plans", response_model=PlanView, status_code=201)
async def create_plan(
    body: CreatePlanRequest, request: Request, response: Response
) -> PlanView:
    """`PL-01` POST：建计划（草稿态）。

    ## 幂等靠请求级幂等表

    ``plan_plan`` 没有 ``command_id``/幂等键列（DDL 反查确认），
    所以同 key 重放只能靠 ``plan_idempotency_record`` 缓存响应，
    重放返回 **200 + 原计划**。

    ## 为什么审计字段不用客户端传

    ``created_by`` 之类不存在；``confirmed_by`` 只由确认动作写
    （``PlanRepository.confirm``），创建不能自带确认。
    """
    scope = current_scope(request)
    scope.require(Capability.PLAN_MANAGE)
    key = idempotency_key(request, body.command_id)
    ws = workspace_of(scope)
    lib = library_of(scope)

    if body.product_stage not in PRODUCT_STAGES:
        raise ValidationError(
            message=f"非法 product_stage {body.product_stage}；允许 {sorted(PRODUCT_STAGES)}",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if (body.budget is None) != (body.pricing_currency is None):
        raise ValidationError(
            message="budget 与 pricing_currency 必须成对提供",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    # 品牌禁用词统一校验（53 §11.1 规则一）：卖点命中品牌禁用词 → 422 E2002
    brand_rule = brand_rule_of(request)
    for sp in body.selling_points:
        await brand_rule.check_banned_words(
            tenant_id=scope.tenant_id,
            library_id=lib,
            business_node_id=lib,
            text=sp,
            field="selling_points",
        )

    repo = PlanRepository()
    async with session_scope(engine_of(request)) as db:
        idem = await idem_begin(
            db, operation="plan.create", key=key, payload=body.model_dump(mode="json"),
            scope=scope,
        )
        guard_idem(idem)
        if idem["state"] == "replay":
            await db.commit()
            response.status_code = 200
            return PlanView(**idem["response"])

        created = await repo.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=ws,
            library_id=lib,
            business_node_id=lib,
            product_stage=body.product_stage,
            audience=body.audience,
            plan_period=body.plan_period,
            scenes=body.scenes,
            selling_points=body.selling_points,
            content_style=body.content_style,
            platforms=body.platforms,
            period_start=body.period_start,
            period_end=body.period_end,
            budget=None if body.budget is None else Decimal(body.budget),
            pricing_currency=body.pricing_currency,
            knowledge_ids=body.knowledge_ids,
            brand_constraints=body.brand_constraints,
        )
        row = await repo.get(db, tenant_id=scope.tenant_id, plan_id=created["plan_id"])
        if row is None:
            raise NotFoundError(message="计划创建后读不到")
        view = _plan_view(row)
        await idem_commit(db, idem, http_status=201, response=view.model_dump(mode="json"))
        await db.commit()
    return view


@router.patch("/plans", response_model=PlanView)
async def update_plan(body: UpdatePlanRequest, request: Request) -> PlanView:
    """`PL-01` PATCH：改目标/因素/自定义字段/预算/日期。

    **``If-Match`` 必带**：并发编辑同一计划时，后写者必须知道自己
    改的是哪一版，否则会静默覆盖别人的修改。

    改输入（受众/卖点/日期等）会让**已确认计划失效**——这里不改
    ``status``，但仓储的 ``last_run_version`` 不受影响，因为计划本身
    没有被重新生成；前端据 ``revision`` 变化提示「需重新生成」。
    """
    from sqlalchemy import text

    scope = current_scope(request)
    scope.require(Capability.PLAN_MANAGE)
    expected = if_match_revision(request)

    # 白名单映射：body 字段 → (列名, 是否 JSON 列)。列名是字面量，无注入面。
    columns: dict[str, tuple[str, bool]] = {
        "audience": ("audience", False),
        "scenes": ("scenes", True),
        "selling_points": ("selling_points", True),
        "content_style": ("content_style", True),
        "platforms": ("platforms", True),
        "plan_period": ("plan_period", False),
        "period_start": ("period_start", False),
        "period_end": ("period_end", False),
        "budget": ("budget", False),
        "pricing_currency": ("pricing_currency", False),
        "custom_fields": ("custom_fields", True),
        "brand_constraints": ("brand_constraints", False),
    }
    given = body.model_dump(exclude_unset=True, exclude={"plan_id"})
    # 品牌禁用词统一校验（53 §11.1）：卖点命中品牌禁用词 → 422 E2002
    if body.selling_points is not None:
        brand_rule = brand_rule_of(request)
        for sp in body.selling_points:
            await brand_rule.check_banned_words(
                tenant_id=scope.tenant_id,
                library_id=library_of(scope),
                business_node_id=library_of(scope),
                text=sp,
                field="selling_points",
            )
    # 未传的字段不写；显式传 null 的字段要写 null（清空是合法意图）
    sets: list[str] = []
    params: dict[str, Any] = {
        "t": scope.tenant_id,
        "pid": body.plan_id,
        "rev": expected,
        "now": datetime.now().astimezone(),
    }
    for name, value in given.items():
        col, is_json = columns[name]
        tag = f"v_{col}"
        sets.append(f"{col} = CAST(:{tag} AS JSON)" if is_json else f"{col} = :{tag}")
        if is_json:
            import json

            params[tag] = json.dumps(value, ensure_ascii=False) if value is not None else None
        elif name == "budget" and value is not None:
            params[tag] = Decimal(str(value))
        else:
            params[tag] = value
    if not sets:
        raise ValidationError(
            message="没有要修改的字段", reason=ReasonCode.VALIDATION_FAILED
        )

    sets.append("updated_at = :now")
    sets.append("revision = revision + 1")

    repo = PlanRepository()
    async with session_scope(engine_of(request)) as db:
        result = await db.execute(
            text(
                "UPDATE plan_plan"
                f"   SET {', '.join(sets)}"
                " WHERE tenant_id = :t AND plan_id = :pid"
                "   AND revision = :rev AND deleted_at IS NULL"
            ),
            params,
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="计划已被修改或不存在，请刷新后重试",
                reason=ReasonCode.REVISION_CONFLICT,
            )
        row = await repo.get(db, tenant_id=scope.tenant_id, plan_id=body.plan_id)
        await db.commit()
    if row is None:
        raise NotFoundError(message="计划不存在")
    return _plan_view(row)


# ---------------------------------------------------------------------------
# PL-02 生成请求
# ---------------------------------------------------------------------------


@router.post(
    "/plans/{plan_id}/generation-requests",
    response_model=RunAccepted,
    status_code=202,
)
async def request_plan_generation(
    plan_id: str, body: GenerationRequest, request: Request, response: Response
) -> RunAccepted:
    """`PL-02`：固定输入 + 建本域 run，**202**（未生成完）。

    ## 顺序：先固定输入，再建 run

    ``input_snapshot``/``knowledge_ids``/模型与模板版本一起进 run 的
    ``input_payload``，run 的 ``input_hash`` 由 ``WorkflowRunRepository``
    服务端计算——**不接受客户端传 hash**，否则「输入未变」判定永远成立。

    ## 幂等

    ``plan_workflow_run`` 有 ``uk (tenant, command_id)``，
    同 key 重放返回原 run（200 + 原 run，不重复推进计划）。
    """
    scope = current_scope(request)
    scope.require(Capability.PLAN_MANAGE)
    key = idempotency_key(request, body.command_id)

    repo = PlanRepository()
    runs = WorkflowRunRepository("plan")

    async with session_scope(engine_of(request)) as db:
        plan = await repo.get(db, tenant_id=scope.tenant_id, plan_id=plan_id)
        if plan is None or plan["deleted_at"] is not None:
            raise NotFoundError(message="计划不存在")

        payload = {
            "plan_id": plan_id,
            "plan_revision": as_int(plan["revision"]),
            "knowledge_ids": body.knowledge_ids,
            "model_version_id": body.model_version_id,
            "prompt_version_id": body.prompt_version_id,
            "workflow_version_id": body.workflow_version_id,
            "template_id": body.template_id,
            "product_stage_version": body.product_stage_version,
            "input_snapshot": body.input_snapshot,
        }
        run = await runs.start(
            db,
            tenant_id=scope.tenant_id,
            run_type="plan.generate",
            aggregate_type="plan",
            aggregate_id=plan_id,
            aggregate_revision=as_int(plan["revision"], 1),
            command_id=key,
            input_payload=payload,
            max_steps=RUN_MAX_STEPS,
            max_tokens=RUN_MAX_TOKENS,
            max_cost=_cash_budget(plan),
            budget_currency=str(plan.get("pricing_currency") or "CNY"),
            workspace_id=str(plan["workspace_id"]),
            library_id=str(plan["library_id"]),
            business_node_id=str(plan.get("business_node_id") or plan["library_id"]),
            workflow_version_id=body.workflow_version_id,
            scope_snapshot={"plan_revision": as_int(plan["revision"])},
        )

        if not run["created"]:
            await db.commit()
            response.status_code = 200
            return RunAccepted(
                plan_id=plan_id,
                run_id=str(run["run_id"]),
                run_type="plan.generate",
                status=str(run["status"]),
                accepted=True,
                note="幂等命中：返回已受理的同一 run",
                **run_links("plan", str(run["run_id"])),
            )

        # 计划只推进到 generating；run 的成功与否不回写成计划确认状态
        from sqlalchemy import text

        # D-3：计划被锁在 generating 的兜底放行——上一轮 run 已终态
        # （failed/dead/cancelled）或根本查不到（run 记录丢失）时，计划状态
        # 不可能再被推进，必须允许重新发起；否则「生成中」永久禁用且无自救入口。
        # 判定只看真实 run 状态，不猜：run 仍 queued/running 时照旧 409。
        expected_rev = as_int(plan["revision"], 1)
        release_stale = 0
        if str(plan.get("status") or "") == "generating":
            prev_run_id = str(plan.get("workflow_run_id") or "")
            prev_run = (
                await runs.get(db, tenant_id=scope.tenant_id, run_id=prev_run_id)
                if prev_run_id
                else None
            )
            if prev_run is None or str(prev_run.get("status") or "") in {
                "failed",
                "dead",
                "cancelled",
            }:
                release_stale = 1
                log.info(
                    "计划曾被锁在 generating 但上一轮 run 已不可推进，放行重新生成",
                    extra=log_extra(
                        event_name="plan.generation.stale_released",
                        operation_id=plan_id,
                    ),
                )

        result = await db.execute(
            text(
                "UPDATE plan_plan"
                "   SET workflow_run_id = :rid, status = 'generating',"
                "       input_snapshot = CAST(:snap AS JSON),"
                "       knowledge_ids = CAST(:kids AS JSON),"
                "       model_version_id = :mvid, prompt_version_id = :pvid,"
                "       workflow_version_id = :wvid, updated_at = :now,"
                "       revision = revision + 1"
                " WHERE tenant_id = :t AND plan_id = :pid"
                "   AND revision = :rev AND deleted_at IS NULL"
                "   AND (status <> 'generating' OR :release_stale = 1)"
            ),
            {
                "rid": str(run["run_id"]),
                "snap": _json(body.input_snapshot),
                "kids": _json(body.knowledge_ids),
                "mvid": body.model_version_id,
                "pvid": body.prompt_version_id,
                "wvid": body.workflow_version_id,
                "now": _now(),
                "t": scope.tenant_id,
                "pid": plan_id,
                "rev": expected_rev,
                "release_stale": release_stale,
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="计划已在生成中，请刷新后重试")
        await db.commit()

    return RunAccepted(
        plan_id=plan_id,
        run_id=str(run["run_id"]),
        run_type="plan.generate",
        status=str(run["status"]),
        accepted=True,
        note="生成已受理；进度与结果以 run 事件流为准",
        **run_links("plan", str(run["run_id"])),
    )


# ---------------------------------------------------------------------------
# PL-08 导出请求
# ---------------------------------------------------------------------------


@router.post(
    "/plans/{plan_id}/export-requests",
    response_model=RunAccepted,
    status_code=202,
)
async def request_plan_export(
    plan_id: str, body: ExportRequest, request: Request, response: Response
) -> RunAccepted:
    """`PL-08`：**生成导出命令交 asset 所有者**，返回 run + 导出记录。

    ## 为什么不在 plan 里生成文件

    导出记录/导出文件的权威行在 asset 域（`asset_export_record` /
    `asset_export_file`），签名 URL 也归 asset（`03`：「交 asset 所有者」）。
    plan 侧做两件事：建 run（执行器负责渲染字节）+ 通过 typed port 让 asset
    登记一条 ``pending`` 记录。**plan 里没有一行 ``asset_*`` 表的 SQL**
    （`AGENTS.md` 硬边界，架构测试守着）。

    ## 三步的顺序（以及为什么不能换）

    1. **建导出记录**（asset）→ 拿到 ``record_id``；记录必须先进 run 的
       ``input_payload``，否则执行器领到 run 时不知道该完成哪条记录
    2. **建 run**（本域，同事务写 ``RunStateChanged`` 派发事件）
    3. **写导出命令事件** ``plan.export.requested``，destination 是
       **已注册的任务名** ``sr.plan.export``

    第 3 步与第 2 步的派发事件是**同一个动作的两个触发点**：都走
    ``common.run_dispatch.handle_run_dispatch``，靠 ``acquire_lease`` 的 CAS
    互斥——先到者执行，后到者拿到 ``not_claimable`` 正常返回。
    多写这一条事件是为了「导出请求」本身在 Outbox 里留下可对账的业务事件
    （断链可重投、可 grep），而不是只依赖 run 状态表。

    ## 能力

    `03` 的导入/导出动作一律要求 ``data_view_export`` 与
    ``plan_manage`` 的交集（``IN-01/03/05`` 同规则），viewer 只有前者
    不能执行导出写动作——所以两条都要。
    """
    scope = current_scope(request)
    scope.require(Capability.DATA_VIEW_EXPORT)
    scope.require(Capability.PLAN_MANAGE)
    key = idempotency_key(request, body.command_id)
    exports = export_records_of(request)

    repo = PlanRepository()
    runs = WorkflowRunRepository("plan")
    outbox = OutboxRepository("plan")

    async with session_scope(engine_of(request)) as db:
        plan = await repo.get(db, tenant_id=scope.tenant_id, plan_id=plan_id)
        if plan is None or plan["deleted_at"] is not None:
            raise NotFoundError(message="计划不存在")

        revision = as_int(plan["revision"], 1)
        if body.plan_revision is not None and body.plan_revision != revision:
            raise ConflictError(
                message="计划已变化，导出的版本不存在",
                reason=ReasonCode.REVISION_CONFLICT,
            )

        # 1) asset 侧登记（幂等：同 command_id 复用原记录）。
        #    用 port 自己的 UoW——不把本模块事务递过去（禁止共享 Session）。
        record_id = await exports.create_record(
            tenant_id=scope.tenant_id,
            workspace_id=str(plan["workspace_id"]),
            library_id=str(plan["library_id"]),
            command_id=key,
            operator=scope.account_id,
            formats=[body.export_format],
            source_snapshot={
                "source_service": "plan",
                "plan_id": plan_id,
                "plan_revision": revision,
                "export_format": body.export_format,
                "include": list(body.include),
            },
            authorization_snapshot={
                "account_id": scope.account_id,
                "capabilities": sorted(scope.capabilities),
                "plan_revision": revision,
                "requested_at_revision": revision,
            },
        )

        # 2) 本域 run（进 queued 时同事务写派发事件）
        run = await runs.start(
            db,
            tenant_id=scope.tenant_id,
            run_type="plan.export",
            aggregate_type="plan",
            aggregate_id=plan_id,
            aggregate_revision=revision,
            command_id=key,
            input_payload={
                "plan_id": plan_id,
                "plan_revision": revision,
                "export_format": body.export_format,
                "include": body.include,
                "record_id": record_id,
            },
            max_steps=4,
            max_tokens=1,
            max_cost=Decimal("0"),
            budget_currency=str(plan.get("pricing_currency") or "CNY"),
            workspace_id=str(plan["workspace_id"]),
            library_id=str(plan["library_id"]),
            business_node_id=str(plan.get("business_node_id") or plan["library_id"]),
        )

        if not run["created"]:
            await db.commit()
            response.status_code = 200
            return RunAccepted(
                plan_id=plan_id,
                run_id=str(run["run_id"]),
                run_type="plan.export",
                status=str(run["status"]),
                accepted=True,
                note="幂等命中：返回已受理的同一导出 run",
                record_id=record_id,
                **run_links("plan", str(run["run_id"])),
            )

        # 3) 导出命令事件。destination 必须是**已注册的任务名**
        #    （`sr.plan.export`，宿主 plan 主队列）；写成模块名会让
        #    CeleryTransport 抛 UnroutableDestination → 事件 3 秒内转 dead。
        await outbox.append(
            db,
            aggregate_type="plan",
            aggregate_id=plan_id,
            aggregate_revision=revision,
            event_type="plan.export.requested",
            payload=task_envelope(
                owner="plan",
                role="plan",
                lane="batch",
                tenant_id=scope.tenant_id,
                run_id=str(run["run_id"]),
                workspace_id=str(plan["workspace_id"]),
                library_id=str(plan["library_id"]),
                payload={
                    "run_type": "plan.export",
                    "run_status": str(run["status"]),
                    "previous_status": "created",
                    "aggregate_type": "plan",
                    "aggregate_id": plan_id,
                    "aggregate_revision": revision,
                },
            ),
            destination="sr.plan.export",
            tenant_id=scope.tenant_id,
            workspace_id=str(plan["workspace_id"]),
            library_id=str(plan["library_id"]),
            business_node_id=str(plan.get("business_node_id") or plan["library_id"]),
        )
        await db.commit()

    return RunAccepted(
        plan_id=plan_id,
        run_id=str(run["run_id"]),
        run_type="plan.export",
        status=str(run["status"]),
        accepted=True,
        note="导出已受理；产物状态与下载地址见 record_id 对应查询",
        record_id=record_id,
        **run_links("plan", str(run["run_id"])),
    )


# ---------------------------------------------------------------------------
# PL-11 导出记录查询（`03` §2 补登记，见 WL-178）
# ---------------------------------------------------------------------------


@router.get(
    "/plans/{plan_id}/export-requests/{record_id}",
    response_model=PlanExportView,
)
async def get_plan_export(
    plan_id: str, record_id: str, request: Request
) -> PlanExportView:
    """`PL-11`：查一次导出的状态与受控下载地址。

    ## 只有一条读路径，不建版本、不推进 run

    查询是**只读动作**：不创建、不确认、不改 ``revision``。前端轮询它
    与轮询 ``status_url`` 都是安全的。

    ## 三条「查不到」必须合流成 404

    - 记录不存在
    - 记录属于别的租户（port 的 SQL 带 ``tenant_id``，天然查不到）
    - 记录属于别的 plan（``source_snapshot.plan_id`` 不符）

    分开报会让攻击者用状态码枚举「别人有没有这条导出」(`03` §11 同口径)。

    ## 下载地址

    ``completed`` 才现签 5 分钟 URL（`AS-27`）；`pending`/`failed` 只回状态。
    URL **不落库**——每次查询重新签，泄漏窗口只有那 5 分钟。
    """
    scope = current_scope(request)
    scope.require(Capability.DATA_VIEW_EXPORT)
    exports = export_records_of(request)

    # 先确认计划存在（否则 /plans/{乱写}/export-requests/{乱写} 会返回 404
    # 之外的东西，前端无法区分「计划没了」和「记录没了」）——这里两者都 404。
    async with session_scope(engine_of(request)) as db:
        plan = await PlanRepository().get(
            db, tenant_id=scope.tenant_id, plan_id=plan_id
        )
        await db.commit()
    if plan is None or plan["deleted_at"] is not None:
        raise NotFoundError(message="导出记录不存在")

    view = await exports.describe(tenant_id=scope.tenant_id, record_id=record_id)
    source = dict(view.source_snapshot or {}) if view is not None else {}
    if view is None or str(source.get("plan_id") or "") != plan_id:
        raise NotFoundError(message="导出记录不存在")

    return PlanExportView(
        record_id=view.record_id,
        plan_id=plan_id,
        export_format=(view.formats[0] if view.formats else str(source.get("export_format") or "")),
        status=view.status,
        size_bytes=view.size_bytes,
        object_key=view.object_key,
        download_url=view.download_url,
        download_expires_at=view.download_expires_at,
        revision=view.revision,
        updated_at=view.updated_at,
    )


# ---------------------------------------------------------------------------
# 内部
# ---------------------------------------------------------------------------


def export_records_of(request: Request):
    """取 ``app/ports.py`` 装配的导出记录端口（asset 域发布）。

    ## 为什么必须经 ``app.state.sr.ports``

    装配点只有一个（``app/ports.py``）：路由里 ``new AssetExportRecordAdapter(...)``
    会让「换实现」变成全仓搜改，也会让「DB 未就绪」这种装配问题变成
    运行期 AttributeError。

    ## 未装配 → 503 而不是 500

    端口没装配意味着 DB 没起来或 ``build_ports`` 失败——那是**依赖不可用**
    （``E0007``），不是这条请求本身有问题。给 500 会让前端按「后端 bug」
    处理，给 4xx 会让前端以为用户操作有错，两者都会掩盖真正的运维问题。
    """
    state = getattr(request.app.state, "sr", None)
    ports = getattr(state, "ports", None)
    port = getattr(ports, "export_records", None)
    if port is None:
        raise DependencyUnavailableError(
            message="跨模块导出端口未装配（DB 未就绪或装配失败），导出不可用",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )
    return port


def brand_rule_of(request: Request):
    """取 ``app/ports.py`` 装配的品牌禁用词检查端口（asset 域发布）。"""
    state = getattr(request.app.state, "sr", None)
    ports = getattr(state, "ports", None)
    port = getattr(ports, "brand_rule", None)
    if port is None:
        raise DependencyUnavailableError(
            message="跨模块品牌规则端口未装配（DB 未就绪或装配失败），禁用词校验不可用",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        )
    return port


def _json(value: Any) -> str:
    import json

    return json.dumps(value if value is not None else {}, ensure_ascii=False, sort_keys=True)


def _now() -> datetime:
    from datetime import UTC

    from sparkrise.common.db import to_db_naive

    return to_db_naive(datetime.now(UTC))


def _cash_budget(plan: dict[str, Any]) -> Decimal:
    """run 的供应商现金准入上限。

    用计划预算是有意的**上界近似**：计划预算就是用户愿意为这个计划花的钱，
    单 run 的现金花费不该超过它。缺失时给 0——**不猜一个额度**，
    让 run 走到需要付费的步骤时被策略层拒（`03`：「未知费用不猜0」指的是
    不把**未知的实际消耗**记成 0，这里是**准入上限**，0 表示不放行付费步骤）。
    """
    raw = plan.get("budget")
    if raw is None:
        return Decimal("0")
    return Decimal(str(raw))


def _plan_view(row: dict[str, Any]) -> PlanView:
    """仓储行 → 白名单视图（**不序列化 ORM/dict**）。

    `scenes` / `selling_points` / `content_style` / `platforms` /
    `knowledge_ids` / `custom_fields` 在 DDL 里是 ``JSON`` 列，裸 SQL 查询下
    驱动（asyncmy）返回的是 **字符串**，必须走 ``json_list`` / ``json_dict``
    解码：``dict("...")`` 会抛 ``ValueError``（→ 500 E0006），
    ``[str(x) for x in "..."]`` 会静默变成字符列表。
    """
    budget = row.get("budget")
    return PlanView(
        plan_id=str(row["plan_id"]),
        product_stage=str(row["product_stage"]),
        audience=str(row["audience"]),
        scenes=[
            str(x) for x in json_list(row.get("scenes"), column="plan_plan.scenes")
        ],
        selling_points=[
            str(x)
            for x in json_list(
                row.get("selling_points"), column="plan_plan.selling_points"
            )
        ],
        content_style=json_dict(
            row.get("content_style"), column="plan_plan.content_style"
        ),
        platforms=[
            str(x)
            for x in json_list(row.get("platforms"), column="plan_plan.platforms")
        ],
        plan_period=str(row["plan_period"]),
        period_start=row.get("period_start"),
        period_end=row.get("period_end"),
        status=str(row["status"]),
        budget=None if budget is None else str(budget),
        pricing_currency=row.get("pricing_currency"),
        knowledge_ids=[
            str(x)
            for x in json_list(
                row.get("knowledge_ids"), column="plan_plan.knowledge_ids"
            )
        ],
        brand_constraints=row.get("brand_constraints"),
        custom_fields=json_dict(
            row.get("custom_fields"), column="plan_plan.custom_fields"
        ),
        workflow_run_id=row.get("workflow_run_id"),
        revision=as_int(row["revision"], 1),
        confirmed_at=row.get("confirmed_at"),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )
