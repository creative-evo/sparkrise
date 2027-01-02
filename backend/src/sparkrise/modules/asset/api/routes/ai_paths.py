"""原 `/ai/*` 绝对路径路由（`AS-15` / `AS-16` / `AI-03` / `AI-05` / `AI-06`）。

| ID | 方法/路径 | 实现 |
| --- | --- | --- |
| AI-03 | ``GET /api/v1/ai/tasks/{task_id}`` | ✅ |
| AI-05 | ``GET /api/v1/ai/assets/{asset_uid}`` | ✅（安全结果缺列举能力，见下） |
| AI-06 | ``POST /api/v1/ai/compliance/check`` | ✅ 202（异步受理；缺服务端定价时 503 ``E0011``） |
| AS-15 | ``POST /api/v1/ai/search`` | ✅ 配置 brandvault 时转调其混合检索；未配置 503（以图搜图/标签/日期过滤仍不支持） |
| AS-16 | ``POST /api/v1/ai/assets/ingest`` | ✅（202 接单 + 投递 ``asset.parse`` 队列） |

## 路径口径：这五个都是「原六个 /ai 绝对路径」

`03` §1 原文：「**除原六个/ai绝对路径外**，客户接口前缀 /api/v1/{owner}」。

`03` §17 那张表的列名就叫**「绝对路径」**，值写的是 ``GET /ai/tasks/{task_id}``。
所以它们的完整路径是 ``/api/v1/ai/tasks/{task_id}``，
**不是** ``/api/v1/asset/ai/tasks/{task_id}``——后者是「把 /ai 当成 asset 的子路径」，
既与 §17 的「绝对路径」矛盾，也会让老前端（已经调 `/api/v1/ai/...`）全部 404。

六个绝对路径正好是：``/ai/brands``（AS-01 POST）、``/ai/search``（AS-15）、
``/ai/assets/ingest``（AS-16）、``/ai/tasks/{id}``（AI-03）、
``/ai/assets/{uid}``（AI-05）、``/ai/compliance/check``（AI-06）——数量对得上。

## 为什么落在 asset 而不是 ai 模块

`03` §17 原文：「原前缀由单 web 固定 router 路由 **asset 模块 facade**；
品牌写仍 asset，**ai 模块内部模型叶子不因路径同名取得品牌写权**」。
即路径归 asset 实现，ai 模块**不建任何客户路由**（零 HTTP 接口）。
所以本文件直接读 asset 自己的表（``asset_parse_task`` / ``asset_chunk`` /
``asset_index_version``），需要 run 状态时走 ``common.workflow`` 的
通用仓储（它按 module 拼出 ``asset_workflow_run``，仍是本模块的表）。
**没有跨模块 SQL JOIN**（`AGENTS.md` 硬边界）。

## AS-15 的检索语义不是「关键字 LIKE」

原文「原浮点秒/两 rank/RRF」：两路召回（文本 + 向量）各自排名，
再用 Reciprocal Rank Fusion 融合。用 ``LIKE '%query%'`` 顶替会
既慢又不准——而且会让前端以为「搜不到就是没有」，
实际是索引没建成。
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from sparkrise.common.auth.capabilities import Capability
from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    IdempotencyKeyReusedError,
    InternalError,
    NotFoundError,
    PolicyNotConfiguredError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.contracts.run_refs import run_links
from sparkrise.common.db import session_scope
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.outbox import IdempotencyRepository
from sparkrise.common.workflow import WorkflowRunRepository as CommonWorkflowRuns
from sparkrise.common.workflow import WorkflowStepRepository
from sparkrise.modules.asset.api.routes.shared import (
    Scope,
    current_scope,
    engine_of,
    idempotency_key,
    not_implemented,
    resolve_library,
    workspace_of,
)
from sparkrise.modules.asset.application.compliance import SafetyReviewView
from sparkrise.modules.asset.infrastructure.persistence.processing_repository import (
    PARSE_STAGES,
    PARSE_STATUS,
    AuditRecordRepository,
    ChunkRepository,
    IndexVersionRepository,
    ParseTaskRepository,
)
from sparkrise.modules.asset.infrastructure.persistence.repositories import (
    AssetRepository,
    AssetVersionRepository,
    BusinessNodeRepository,
    ObjectManifestRepository,
)

router = APIRouter(prefix="/api/v1/ai", tags=["asset"])

log = get_logger("asset.routes.ai_paths")

#: ``AI-03`` 状态未知时的对账提示（`24`/`26`「未知不伪报」）
RECONCILE_HINT = "处理中（状态待对账），请稍后刷新"

#: ``AI-05`` 默认索引类型（与 ``CHUNK_SOURCE_TYPES`` 的 asset 侧一致）
DEFAULT_INDEX_KIND = "asset"

#: `AS-16` 的**固定七阶段**（`03` AS-16 / `31` §13.2）。
#:
#: 顺序固定、不可裁：客户传来的 ``stages`` 必须是这份完整有序列表。
#: **不接受只挑一部分**——跳过 ``compliance`` 就是「不审就上」，
#: 而部分重算本该由阶段缓存（``asset_stage_cache``）决定，不是客户端说了算。
#:
#: 注意这套名字与 ``PARSE_STAGES`` 不是一回事：后者是
#: ``asset_parse_task.stage`` 列的可取值（queued/transcribing/chunking/…），
#: 这里是**流水线阶段**，两者不要混用。
INGEST_STAGES: tuple[str, ...] = (
    "probe",
    "chunk",
    "transcribe",
    "tag",
    "embed",
    "compliance",
    "index",
)

#: `AS-16` 建的 run 类型（`31` §13.6「完整摄入 run_type=asset.parse」）
INGEST_RUN_TYPE = "asset.parse"

#: `AI-06` 只做合规，不跑完整摄入（`31` §13.6）。
COMPLIANCE_RUN_TYPE = "asset.compliance"
COMPLIANCE_STEP_KEY = "compliance_input"

#: `AS-16` run 的二次预算（``common.workflow.WorkflowRunRepository.start``
#: 三个参数都必给：缺一个就可能让病态 run 无限跑）。解析本身不消耗模型
#: token（转写走媒体的 ASR 端口），但仍要有个上限，防「同一步骤无限重算」。
_INGEST_MAX_STEPS = 100
_INGEST_MAX_TOKENS = 100_000

#: BUG-10（66 §24.2）AS-16 的服务端定价键（对齐 account points_quote 的 action 键）。
INGEST_PRICING_ACTION = "asset.parse"
INGEST_PRICING_VERSION = "asset-ingest-pricing.v1"

#: 服务端解析 AS-16 的单价（**空 = 未开通，不是免费**）。
#: 测试注入点（66 BUG-10 之前是生产定价源，现仅供测试 monkeypatch；生产走 PricingPort）
INGEST_ACTION_POINTS: dict[str, int] = {}


def _points_billing_enabled() -> bool:
    """点数功能总开关（``SPARKRISE_POINTS_ENABLED``，默认关闭）。

    关闭时 AS-16 / AI-06 不解析定价、不冻结点数、不写预约凭据；
    ``run_executor._bill_*`` 对无预约的任务直接跳过，链路天然通。
    """
    from sparkrise.modules.account.infrastructure.adapters.points_port import (
        points_enabled,
    )

    return points_enabled()


async def _require_ingest_price(request: Request, tenant_id: str) -> int:
    """服务端解析 AS-16 的价格；没价或 0 价一律 503 ``E0011``（不伪造免费）。

    测试注入点优先（``INGEST_ACTION_POINTS``），否则按 account 已激活的
    ``points_quote`` 策略解析（``_pricing_of``）；不用客户端 quote，也不把
    ``max_cost`` 记成 0 就放行受理。
    点数功能关闭时返回 0（未收费，不计价、不冻结）。
    """
    if not _points_billing_enabled():
        return 0
    points = INGEST_ACTION_POINTS.get(INGEST_PRICING_ACTION)
    if points is None or points <= 0:
        pricing = _pricing_of(request)
        if pricing is not None:
            points = await pricing.resolve_action_price(
                tenant_id=tenant_id, action_key=INGEST_PRICING_ACTION
            )
    if points is None or points <= 0:
        raise PolicyNotConfiguredError(
            message="此能力的策略或定价尚未开通，暂不受理解析请求",
            reason=ReasonCode.POLICY_MISSING,
        )
    return int(points)

# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------


class SearchRequest(BaseModel):
    """`AS-15` POST：检索条件。

    ``query`` 与 ``image_object_key`` 至少给一个（纯图搜、纯文搜、混合搜）。
    ``scope`` 由服务端从认证范围取，不出现在请求模型里。
    """

    model_config = ConfigDict(extra="forbid")

    query: str | None = Field(default=None, max_length=500)
    image_object_key: str | None = Field(default=None, max_length=1024)
    brand_id: str | None = Field(default=None, max_length=150)
    tags: list[str] = Field(default_factory=list)
    asset_type: str | None = Field(default=None, max_length=64)
    channel: str | None = Field(default=None, max_length=64)
    date_from: str | None = Field(default=None, max_length=32)
    date_to: str | None = Field(default=None, max_length=32)
    limit: int = Field(default=50, ge=1, le=200)


class SearchHitView(BaseModel):
    """`AS-15`：命中项。``score`` 是 RRF 融合后的分数（浮点秒级排序键另存）。"""

    model_config = ConfigDict(extra="forbid")

    asset_id: str
    asset_version_id: str | None
    score: float
    matched_by: str
    # ---- 镜头级字段（brandvault 检索时给出；可选，旧调用方不受影响）----
    chunk_id: str | None = None
    kind: str | None = None
    start_ts: float | None = Field(default=None, description="秒，浮点；图片为 null")
    end_ts: float | None = None
    text: str | None = None


class SearchResponse(BaseModel):
    """`AS-15`：检索结果。"""

    model_config = ConfigDict(extra="forbid")

    items: list[SearchHitView]
    took_ms: int


class IngestRequest(BaseModel):
    """Only a registered version can identify the input to AS-16."""

    model_config = ConfigDict(extra="forbid")

    asset_version_id: str = Field(min_length=1, max_length=150)
    brand_id: str | None = Field(default=None, min_length=1, max_length=150)
    retry_policy: str = Field(default="default", pattern="^(default|no_retry)$")
    quote: str | None = Field(default=None, max_length=2000)
    stages: list[str] = Field(
        default_factory=list, description="固定七阶段，省略则用默认全集"
    )
    command_id: str | None = Field(default=None, max_length=150)


class IngestAcceptedView(BaseModel):
    """`AS-16`：受理结果（202）。**阶段缓存幂等**，重复接单不重跑。

    ## 两个 id 都要给

    - ``task_id`` —— 业务任务号，就是 ``asset_parse_task.parse_id``；
      `AI-03` ``GET /ai/tasks/{task_id}`` 直接拿它查进度
    - ``run_id`` —— 本域 ``asset_workflow_run.run_id``，是 ``status_url`` /
      ``events_url``（`03` §11 四件套）的寻址键

    两者不同：`31` §13.2 写「task_id=本域 run_id」，但 `13.3` 的
    ``GET /ai/tasks/{task_id}`` 读的是解析任务行。若把 ``task_id`` 直接当
    ``run_id`` 用，那条已实现的查询路径就永远 404。所以**两个都返回**，
    各按自己的键寻址，不用一个 id 冒充另一个。

    ## ``status`` 永远是受理态，不可能在这里是 ``ready``

    `03` AS-16 原文「显式接单、不隐式解析」：接口返回时解析**还没开始跑**。
    这里返回 run 的真实状态（新接单是 ``queued``）——**绝不返回 ``ready``**，
    否则前端会去取还不存在的分块，用户看到「已完成但没有内容」。
    """

    model_config = ConfigDict(extra="forbid")

    task_id: str
    run_id: str
    owner_service: str
    status: str
    run_status: str
    asset_uid: str
    asset_id: str
    asset_version_id: str
    stages: list[str]
    status_url: str
    events_url: str
    result_url: str


class TaskView(BaseModel):
    """`AI-03`：任务状态。

    ## ``status`` / ``stage`` **原样返回，不做映射**

    `24`/`26` 反复强调「未知不伪报」。把数据库里的未知值猜成
    ``failed`` 会让用户以为任务失败了并重新提交（重跑要花钱）；
    猜成 ``done`` 更糟——前端会去取还不存在的结果。
    所以这里一律透传原值，未知时额外给 ``reconcile_hint``，
    前端据此显示「处理中，稍后刷新」。
    """

    model_config = ConfigDict(extra="forbid")

    task_id: str
    status: str
    stage: str
    progress: int
    run_id: str | None
    run_status: str | None
    index_status: str | None
    retry_count: int
    retryable: bool
    error_code: str | None
    asset_id: str | None
    asset_version_id: str | None
    last_run_version: int | None
    degrade: dict[str, Any] | None
    reconcile_hint: str | None
    updated_at: datetime


class ComplianceTaskView(BaseModel):
    """`AI-03` 的合规分支（`31:527` / `31:537`）。

    合规检查不是素材解析，**不返回 asset_uid/asset_version_id**（非素材目标
    不伪造素材），也不套 ``IngestTaskView`` 的资产字段。``result`` 只在任务
    已终结且审核记录可投影时给出；未完成时 ``result=None`` + 真实 ``run_status``，
    与「任务不存在」的 404 语义分开。
    """

    model_config = ConfigDict(extra="forbid")

    task_id: str
    status: str
    stage: str | None
    progress: int
    run_id: str
    run_status: str
    error_code: str | None
    retryable: bool
    result_ref: str | None
    result: SafetyReviewView | None
    reconcile_hint: str | None


class AssetVersionBriefView(BaseModel):
    """`AI-05`：版本摘要（不含 sha256/对象 key，那要走 `AS-27` 授权）。"""

    model_config = ConfigDict(extra="forbid")

    version_id: str
    version_no: int
    mime: str
    size_bytes: int
    created_at: datetime


class ChunkView(BaseModel):
    """`AI-05`：分块（点位 + 时间段 + 标签）。

    ``point_id`` 只在**某个索引版本内**唯一，所以一起返回 ``index_version_id``，
    否则前端拿 point_id 去另一个版本里查会查错。
    """

    model_config = ConfigDict(extra="forbid")

    index_version_id: str
    point_id: str
    text: str
    start_ts: float | None
    end_ts: float | None
    tags: list[str]
    source_type: str
    asset_version_id: str | None


class IndexVersionView(BaseModel):
    """`AI-05`：当前活跃索引版本（应用侧只认 alias）。"""

    model_config = ConfigDict(extra="forbid")

    index_version_id: str
    status: str
    collection_alias: str
    embedding_model_version_id: str
    dimensions: int
    distance_metric: str


class AssetParseDetailView(BaseModel):
    """`AI-05`：素材解析详情（**纯读快照**）。

    ``safety_note`` 说明安全结果为什么没在本次返回里：
    ``asset_stage_cache`` 的键是 (version, stage, stage_version, input_hash)
    四元组点查，没有「按版本列举各阶段结果」的方法。
    塞一个空列表会让前端以为「检查过、没问题」，比明说更危险。
    """

    model_config = ConfigDict(extra="forbid")

    asset_id: str
    library_id: str
    business_node_id: str
    asset_type: str
    status: str
    current_version_id: str | None
    version_id: str | None
    versions: list[AssetVersionBriefView]
    index: IndexVersionView | None
    chunks: list[ChunkView]
    has_more_chunks: bool
    safety_note: str | None


class AssetComplianceTarget(BaseModel):
    """`AI-06` target：当前 scope 内已登记的不可变素材版本。"""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["asset"] = "asset"
    asset_uid: str = Field(pattern=r"^ast_[0-9a-f]{32}$")
    asset_version_id: str = Field(min_length=1, max_length=150)


class TextComplianceTarget(BaseModel):
    """`AI-06` target：当前业务节点的非公开检查快照，不写共享素材。"""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["text"] = "text"
    text: str = Field(min_length=1, max_length=8000)

    @field_validator("text")
    @classmethod
    def _utf8_limit(cls, value: str) -> str:
        # 8000 字符上限已比 32KiB 更紧（UTF-8 单字符最多 4 字节），
        # 但仍显式守住字节界，防止后续放宽字符上限时把 32KiB 一起放掉。
        if len(value.encode("utf-8")) > 32 * 1024:
            raise ValueError("text 超过 32KiB")
        return value


class TimelineComplianceTarget(BaseModel):
    """`AI-06` target：当前有权已保存的剪辑版本。"""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["timeline"] = "timeline"
    edit_version_ref: str = Field(min_length=1, max_length=150)


ComplianceTarget = Annotated[
    AssetComplianceTarget | TextComplianceTarget | TimelineComplianceTarget,
    Field(discriminator="kind"),
]


class ComplianceCheckRequest(BaseModel):
    """`AI-06` POST：受权素材 / 有限文本 / 时间轴三选一（31 §13.6）。"""

    model_config = ConfigDict(extra="forbid")

    target: ComplianceTarget
    brand_id: str | None = Field(default=None, max_length=150)
    channels: list[str] | None = None
    usage_at: datetime | None = None
    quote: str | None = Field(default=None, max_length=2000)
    purpose: str = Field(default="publish", max_length=64)
    command_id: str | None = Field(default=None, max_length=150)


class ComplianceAccepted(BaseModel):
    """`AI-06`：202 只表示已受理，不表示检查通过（31:287）。"""

    model_config = ConfigDict(extra="forbid")

    owner_service: Literal["asset"] = "asset"
    run_id: str
    task_id: str
    status: Literal["queued"] = "queued"
    run_status: str
    status_url: str
    events_url: str
    result_url: str


# ---------------------------------------------------------------------------
# AI-03 任务状态
# ---------------------------------------------------------------------------

#: `31:527` 的 run 十二态 → 任务状态。合规只有一步，进行中即 compliance 阶段。
_COMPLIANCE_STATUS: dict[str, str] = {
    "created": "queued",
    "awaiting_reservation": "queued",
    "queued": "queued",
    "running": "compliance",
    "retrying": "compliance",
    "waiting_approval": "compliance",
    "unknown": "compliance",
    "cancel_requested": "compliance",
    "finalizing": "compliance",
    "succeeded": "done",
    "failed": "failed",
    "cancelled": "failed",
}

#: audit_record.result（26:3634 枚举）→ SafetyReviewView.decision。
_RESULT_TO_DECISION: dict[str, str] = {
    "pass": "allow",
    "reject": "reject",
    "unknown": "needs_review",
}

_VIEW_ENVELOPE = "safety-review-view.v1"


async def _compliance_task_view(
    db: Any, scope: Scope, run: dict[str, Any]
) -> ComplianceTaskView:
    """把合规 run + 审核记录投影成受权视图。

    受权：tenant/workspace/library 任一不匹配都按「不存在」处理，不泄露存在性。
    一致性：``result`` 列反推的 decision、``BINARY(32)`` decision_hash 都必须
    与视图逐字相等；不等说明数据损坏，抛 ``InternalError`` 而不是挑一边返回。
    """
    run_id = str(run["run_id"])
    if str(scope.library_id or "") != str(run.get("library_id") or "") or str(
        scope.workspace_id or ""
    ) != str(run.get("workspace_id") or ""):
        raise NotFoundError(message="任务不存在")

    run_status = str(run.get("status") or "")
    status = _COMPLIANCE_STATUS.get(run_status)
    if status is None:
        raise InternalError(message="合规任务状态未知，无法安全投影")

    result_ref = run.get("result_ref")
    result: SafetyReviewView | None = None
    if result_ref:
        audit = await AuditRecordRepository().get(
            db, tenant_id=str(scope.tenant_id), audit_id=str(result_ref)
        )
        # workflow_run_ref 必须是本 run，防止把别的 run 的结果挂过来
        if audit is None or str(audit.get("workflow_run_ref") or "") != run_id:
            raise InternalError(message="合规结果引用损坏")
        if str(audit.get("library_id") or "") != str(
            run.get("library_id") or ""
        ) or str(audit.get("workspace_id") or "") != str(run.get("workspace_id") or ""):
            raise InternalError(message="合规结果归属与运行不一致")

        stored = audit.get("violations")
        if not isinstance(stored, dict) or stored.get("envelope") != _VIEW_ENVELOPE:
            raise InternalError(message="合规结果信封版本不可识别")
        try:
            result = SafetyReviewView.model_validate(stored["view"])
        except Exception as exc:  # noqa: BLE001 - 视图损坏统一按内部错误
            raise InternalError(message="合规结果视图无法还原") from exc

        expected = _RESULT_TO_DECISION.get(str(audit.get("result") or ""))
        if expected is None or expected != result.decision:
            raise InternalError(message="合规结果判定不一致")
        digest = audit.get("decision_hash")
        hexed = (
            bytes(digest).hex()
            if isinstance(digest, (bytes, bytearray, memoryview))
            else str(digest or "").lower()
        )
        if hexed != result.decision_hash:
            raise InternalError(message="合规结果决策哈希不一致")

    return ComplianceTaskView(
        task_id=run_id,
        status=status,
        stage=None if status == "queued" else "compliance",
        # 合规只有一步：未开始 0、执行中 50、有结果 100（不虚报阶段进度）
        progress=100 if result_ref else (50 if status == "compliance" else 0),
        run_id=run_id,
        run_status=run_status,
        error_code=run.get("error_code"),
        retryable=False,
        result_ref=str(result_ref) if result_ref else None,
        result=result,
        reconcile_hint=None,
    )


@router.get(
    "/tasks/{task_id}", response_model=TaskView | ComplianceTaskView
)
async def get_ai_task(task_id: str, request: Request) -> TaskView:
    """`AI-03` GET：任务状态 + 运行单状态 + 真实阶段。

    ## 只读，不触发任何模型调用

    查不到就去重新解析，会把「用户点开详情页刷新五次」变成「解析五次」——
    每次都烧钱。本接口不读模型、不建任务；解析详情由 `AS-16` ingest 产生。

    ## unknown 先查原单，再原样返回

    状态/阶段不在已知集合里时，**先查运行单**（``asset_workflow_run``）
    拿到 ``run_status``，然后**把数据库里的原值原样返回**，只额外给
    ``reconcile_hint``。绝不映射成 ``failed``/``succeeded``：
    猜 failed 用户会重提（重复花钱），猜 succeeded 前端会去取不存在的结果。

    ## 任务 id 的落点

    解析任务：``task_id`` 就是 ``asset_parse_task.parse_id``。
    合规任务（``run_type=asset.compliance``）：``task_id`` 就是 ``run_id``
    （`31:536`），先按 run 分流，未终结时返回 run 状态、``result=None``；
    终结后从 ``result_ref`` 投影受权 ``SafetyReviewView``。
    跨租户/跨库/不存在一律 404，不泄露存在性。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)

    tasks = ParseTaskRepository()
    runs = CommonWorkflowRuns("asset")
    async with session_scope(engine_of(request)) as db:
        # 合规任务的 task_id 就是 run_id（`31:536`）；先按 run 精确分流，
        # asset.parse 等其它 run_type 原样落回下面的 ParseTaskRepository 路径。
        run = await runs.get(db, tenant_id=scope.tenant_id, run_id=task_id)
        if run is not None and str(run.get("run_type") or "") == "asset.compliance":
            view = await _compliance_task_view(db, scope, run)
            await db.commit()
            return view

        row = await tasks.get(db, tenant_id=scope.tenant_id, parse_id=task_id)
        if row is None:
            await db.commit()
            raise NotFoundError(message="任务不存在")
        run_status: str | None = None
        if row["workflow_run_id"]:
            run = await runs.get(
                db, tenant_id=scope.tenant_id, run_id=str(row["workflow_run_id"])
            )
            if run is not None:
                run_status = run.get("status")
        await db.commit()

    status = str(row["status"])
    stage = str(row["stage"])
    # 已知集合来自仓储的常量；不在里面就说明状态不认识 → 提示对账，但不改值
    known = status in PARSE_STATUS and stage in PARSE_STAGES
    hint = None if known and run_status is not None else RECONCILE_HINT
    return TaskView(
        task_id=str(row["parse_id"]),
        status=status,
        stage=stage,
        progress=int(row["progress"] or 0),
        run_id=str(row["workflow_run_id"]) if row["workflow_run_id"] else None,
        run_status=None if run_status is None else str(run_status),
        index_status=row.get("index_status"),
        retry_count=int(row["retry_count"] or 0),
        retryable=bool(row["retryable"]),
        error_code=row.get("error_code"),
        asset_id=row.get("asset_id"),
        asset_version_id=row.get("asset_version_id"),
        last_run_version=(
            None if row.get("last_run_version") is None
            else int(row["last_run_version"])
        ),
        degrade=row.get("degrade"),
        reconcile_hint=hint,
        updated_at=row["updated_at"],
    )


# ---------------------------------------------------------------------------
# AI-05 素材解析详情
# ---------------------------------------------------------------------------


@router.get("/assets/{asset_uid}", response_model=AssetParseDetailView)
async def get_asset_parse_detail(
    asset_uid: str,
    request: Request,
    library_id: str | None = Query(default=None, max_length=150),
    version_id: str | None = Query(
        default=None, max_length=150, description="省略则用当前版本"
    ),
    index_kind: str = Query(default=DEFAULT_INDEX_KIND, max_length=32),
    # `chunk_limit` 是**本合同单独规定的 20/100**，不是通用 ListQuery 的 50/200：
    # `31:527` 原文「limit 各 20 默认/最大 100」（同句里的 violation_limit 也一样）。
    # 曾实现成 100/500——**超出合同上限 5 倍**，且响应硬界 1MiB 会被 500 条
    # chunk 撑爆，先崩在序列化上而不是给用户一个明确 422。
    chunk_limit: int = Query(default=20, ge=1, le=100),
) -> AssetParseDetailView:
    """`AI-05` GET：当前 scope + 必要版本的解析详情 / 分块 / 安全结果。

    ## 本接口不跑模型

    纯读快照。**解析详情由 `AS-16` ingest 产生**——这里再触发一次解析，
    等于让「打开详情页」变成写操作。查不到就是查不到，返回空版本/空分块。

    ## 安全结果的缺口

    ``asset_stage_cache`` 按 (version, stage, stage_version, input_hash)
    四元组点查，没有「按版本列举各阶段结果」的方法，所以本次不返回安全结果，
    用 ``safety_note`` 明说。**不返回空列表**：空列表会被读成
    「检查过了、没问题」，而真相是「还没法列举」。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    lib = resolve_library(library_id, scope)

    assets = AssetRepository()
    versions = AssetVersionRepository()
    indexes = IndexVersionRepository()
    chunks = ChunkRepository()
    async with session_scope(engine_of(request)) as db:
        asset = await assets.get(db, tenant_id=scope.tenant_id, asset_id=asset_uid)
        if asset is None or asset.deleted_at is not None or asset.library_id != lib:
            await db.commit()
            raise NotFoundError(message="素材不存在")

        rows = await versions.list_for_asset(
            db, tenant_id=scope.tenant_id, asset_id=asset_uid
        )
        target_version = version_id or asset.current_version_id
        # BUG-01：指定版本必须真的属于这个素材——否则传别的素材的 version_id
        # 会在共享索引里读到别人的分块（越权）。无合法版本 → 422，不回退整库。
        if target_version and not any(
            str(v.version_id) == str(target_version) for v in rows
        ):
            await db.commit()
            raise ValidationError(
                message="指定的版本不属于该素材",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
        index = await indexes.get_active(
            db,
            tenant_id=scope.tenant_id,
            scope_key=f"library:{lib}",
            index_kind=index_kind,
        )
        # 多取一条判断有没有下一页，不把「取满了」当成「到底了」
        chunk_limit = int(chunk_limit)
        chunk_rows = (
            await chunks.list_by_version(
                db,
                tenant_id=scope.tenant_id,
                index_version_id=str(index["index_version_id"]),
                limit=chunk_limit + 1,
                asset_version_id=str(target_version),
                library_id=lib,
                business_node_id=str(asset.business_node_id),
                asset_id=asset_uid,
            )
            if index is not None and target_version
            else []
        )
        await db.commit()

    return AssetParseDetailView(
        asset_id=asset.asset_id,
        library_id=asset.library_id,
        business_node_id=asset.business_node_id,
        asset_type=asset.asset_type,
        status=asset.status.value,
        current_version_id=asset.current_version_id,
        version_id=target_version,
        versions=[
            AssetVersionBriefView(
                version_id=v.version_id,
                version_no=v.version_no,
                mime=v.mime,
                size_bytes=v.size_bytes,
                created_at=v.created_at,
            )
            for v in rows
        ],
        index=None
        if index is None
        else IndexVersionView(
            index_version_id=str(index["index_version_id"]),
            status=str(index["status"]),
            collection_alias=str(index["collection_alias"]),
            embedding_model_version_id=str(index["embedding_model_version_id"]),
            dimensions=int(index["dimensions"]),
            distance_metric=str(index["distance_metric"]),
        ),
        chunks=[
            ChunkView(
                index_version_id=str(index["index_version_id"]) if index else "",
                point_id=str(c["point_id"]),
                text=str(c["text"]),
                start_ts=None if c["start_ts"] is None else float(c["start_ts"]),
                end_ts=None if c["end_ts"] is None else float(c["end_ts"]),
                tags=[str(t) for t in (c.get("tags") or [])],
                source_type=str(c["source_type"]),
                asset_version_id=c.get("asset_version_id"),
            )
            for c in chunk_rows[:chunk_limit]
        ],
        has_more_chunks=len(chunk_rows) > chunk_limit,
        safety_note=(
            "安全结果需 StageCacheRepository 按 asset_version 列举（当前只能按四元键点查）"
            if index is not None
            else "本库尚无活跃索引版本，暂无分块与安全结果"
        ),
    )


# ---------------------------------------------------------------------------
# AI-06 合规检查
# ---------------------------------------------------------------------------

#: 合规动作在 points 定价策略里的 action 键（对齐 account ``points_quote`` 策略体）。
COMPLIANCE_PRICING_ACTION = "asset.compliance_check"

#: 该次定价的版本标记，随冻结请求一起留痕，便于对账时说明「按哪版价冻结」。
COMPLIANCE_PRICING_VERSION = "asset-compliance-pricing.v1"

#: **服务端**的合规动作定价表（action → 点数）。**现在是空的**。
#:
#: 空即「未开通」，不是「免费」：
#: - ``points_quote`` 策略体里只种了 ``video.generate`` / ``video.shot_regen`` /
#:   ``viral.production_handoff``，没有合规动作（``tools/bootstrap/seed_points_policy``）；
#: - asset 侧也没有「读 account 定价策略」的 typed port（`AGENTS.md` 禁跨模块读表），
#:   受理时无法解析出真实单价。
#:
#: 所以受理口径就是 **503 ``E0011`` 关闭能力**：不编造 0 点、不默认免费、
#: 也不把客户端 ``quote`` 里的数字当价格。等 account 下发合规定价并补齐只读端口，
#: 把这里换成「按策略解析」即可——冻结/结算链路（本文件 + run_executor）已就绪。
#: 测试注入点（GAP-03 之前是生产定价源，现仅供测试 monkeypatch；生产走 PricingPort）
SERVER_ACTION_POINTS: dict[str, int] = {}


async def _require_compliance_price(request: Request, tenant_id: str) -> int:
    """服务端解析合规动作的价格；没价或 0 价一律 503 ``E0011``。

    测试注入点优先（``SERVER_ACTION_POINTS``），否则按 account 已激活的
    ``points_quote`` 策略解析（GAP-03：真实定价源）。
    点数功能关闭时返回 0（未收费，不计价、不冻结）。
    """
    if not _points_billing_enabled():
        return 0
    points = SERVER_ACTION_POINTS.get(COMPLIANCE_PRICING_ACTION)
    if points is None or points <= 0:
        pricing = _pricing_of(request)
        if pricing is not None:
            points = await pricing.resolve_action_price(
                tenant_id=tenant_id, action_key=COMPLIANCE_PRICING_ACTION
            )
    if points is None or points <= 0:
        raise PolicyNotConfiguredError(
            message="此能力的策略或定价尚未开通，暂不受理合规检查",
            reason=ReasonCode.POLICY_MISSING,
        )
    return int(points)


def _points_of(request: Request) -> Any:
    """取 account 点数端口（只认 Protocol，不认实现）。

    未装配就**拒绝**而不是「跳过冻结先跑起来」——那正是
    「点数预约空转、功能免费跑」的成因（`app/ports.py` 的同一口径）。
    """
    state = getattr(request.app.state, "sr", None)
    ports = getattr(state, "ports", None)
    if ports is None:
        raise DependencyUnavailableError(
            message="跨模块端口未装配（DB 未就绪或装配失败）",
            reason=ReasonCode.POLICY_MISSING,
        )
    return ports.points


def _pricing_of(request: Request) -> Any:
    """取 account 定价端口；未装配返回 None（调用方据此落到缺价 503）。"""
    state = getattr(request.app.state, "sr", None)
    ports = getattr(state, "ports", None)
    return getattr(ports, "pricing", None) if ports is not None else None


async def _release_quietly(
    points: Any, *, tenant_id: str, reservation_id: str, reason: str
) -> None:
    """best effort 释放冻结：失败只记日志（预约到期由 control 回收），不掩盖原始异常。"""
    try:
        await points.release_points(
            tenant_id=tenant_id, reservation_id=reservation_id, reason=reason
        )
    except Exception:  # noqa: BLE001 - 补偿失败不能顶掉受理失败的真实原因
        log.warning(
            "点数释放失败，将由预约到期回收",
            extra=log_extra(
                event_name="asset.compliance.release_failed",
                operation_id=reservation_id,
            ),
        )


def _compliance_snapshot(body: ComplianceCheckRequest) -> dict[str, Any]:
    """冻结检查输入；规范化 JSON 后参与 run 与幂等键的 hash。"""
    target = body.target
    snapshot: dict[str, Any] = {
        "kind": target.kind,
        "brand_id": body.brand_id,
        "channels": list(body.channels) if body.channels is not None else None,
        "usage_at": body.usage_at.isoformat() if body.usage_at else None,
        "purpose": body.purpose,
        "quote": body.quote,
    }
    if isinstance(target, AssetComplianceTarget):
        snapshot.update(
            asset_uid=target.asset_uid, asset_version_id=target.asset_version_id
        )
    elif isinstance(target, TextComplianceTarget):
        snapshot["text"] = target.text
    else:
        snapshot["edit_version_ref"] = target.edit_version_ref
    return snapshot


async def _compliance_node_id(
    db: Any, scope: Scope, lib: str, target: ComplianceTarget
) -> str | None:
    """证据预检 + 当前业务节点归属（权威值，不接受客户端自报）。

    本文件禁止裸 SQL，只能走仓储公开方法。``asset_stage_cache`` 的
    probe/转写/帧明细没有「按版本列举」的仓储能力，故以主档 ``ready``
    作为已解析证据；这是已报告的偏差，不自动补跑。
    """
    if isinstance(target, TimelineComplianceTarget):
        # production 的剪辑版本不能跨模块读（AGENTS.md 硬边界）；缺证据就拒。
        return None
    if isinstance(target, TextComplianceTarget):
        # 文本是当前选定业务节点的非公开快照；scope 不带节点时取本库唯一根。
        node_id = await BusinessNodeRepository().root_node_id(
            db, tenant_id=scope.tenant_id, library_id=lib
        )
        if not node_id:
            await db.commit()
            raise ValidationError(
                message="当前库无库根节点，无法合规检查",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
        return node_id

    assets = AssetRepository()
    versions = AssetVersionRepository()
    asset = await assets.get(db, tenant_id=scope.tenant_id, asset_id=target.asset_uid)
    if asset is None or asset.deleted_at is not None or asset.library_id != lib:
        return None
    rows = await versions.list_for_asset(
        db, tenant_id=scope.tenant_id, asset_id=target.asset_uid
    )
    if not any(r.version_id == target.asset_version_id for r in rows):
        return None
    if str(asset.status.value) != "ready":
        return None
    return str(asset.business_node_id)


def _compliance_view(run_id: str, run_status: str) -> ComplianceAccepted:
    links = run_links("asset", run_id)
    return ComplianceAccepted(
        run_id=run_id,
        task_id=run_id,
        run_status=run_status,
        result_url=f"/api/v1/ai/tasks/{run_id}",
        **links,
    )


@router.post("/compliance/check", response_model=ComplianceAccepted, status_code=202)
async def create_compliance_check(
    body: ComplianceCheckRequest, request: Request, response: Response
) -> ComplianceAccepted:
    """`AI-06` POST：真异步受理（202），判定由 asset runner 按 run 执行。

    接单只做证据预检、冻结输入、建 run + compliance_input 步骤 + 幂等回执。
    不同步跑合规引擎，也不派生假的 task_id；文本目标同样走这条异步链路。
    旧实现在这里用 ``not_implemented(`` 返回 503；冻结契约后证据缺失改 409，
    真判定交由 runner，不再用「依赖未部署」掩盖受理态。

    ## 计费边界（本卡新增）

    - **有价才受理**：合规动作在服务端定价表里没有价格 → 503 ``E0011``，
      在**建 run 之前**拦下。不编 0 点、不默认免费（`31:546` T-IF14）。
    - **冻结走端口**：``reserved_points`` 只取服务端解析价，客户端 ``quote``
      仅作为输入快照的一部分参与幂等 hash，**不当金额用**。
    - 冻结命中/失败由 ``PointsPort`` 自己的 UoW 决定；本域事务随后失败会
      best-effort 释放，不留孤儿冻结。
    - 结算/释放由 runner 在 CAS 收尾成功后按裁决处理（见 ``run_executor``）。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    key = idempotency_key(request, body.command_id)
    # DTO 判别联合已保证三选一；这里防 model_construct 之类的绕过路径。
    given = (
        isinstance(body.target, AssetComplianceTarget),
        isinstance(body.target, TextComplianceTarget),
        isinstance(body.target, TimelineComplianceTarget),
    )
    if sum(given) != 1:
        raise ValidationError(
            message="target 必须且只能命中 asset / text / timeline 之一",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    lib = resolve_library(None, scope)
    workspace_id = workspace_of(scope)
    snapshot = _compliance_snapshot(body)
    input_hash = hashlib.sha256(_canonical(snapshot).encode("utf-8")).hexdigest()
    # 时间轴证据端口尚未实现；不把 503 推给用户，降级为受控 409 的根因。
    evidence_gap = (
        not_implemented("时间轴证据读取", "production 剪辑版本受权读取端口")
        if isinstance(body.target, TimelineComplianceTarget)
        else None
    )

    runs = CommonWorkflowRuns("asset")
    steps = WorkflowStepRepository("asset")
    idem = IdempotencyRepository("asset")

    async with session_scope(engine_of(request)) as db:
        node_id = await _compliance_node_id(db, scope, lib, body.target)
        if not node_id:
            await db.commit()
            raise ConflictError(
                message=(
                    "当前业务节点或素材/时间轴证据未就绪："
                    "请先完成明确解析（probe / 转写 / 帧证据），本接口不会自动补跑"
                ),
                reason=ReasonCode.INPUT_NOT_READY,
            ) from evidence_gap

        # 有价才受理（`31:546` T-IF14）：合规动作此刻没有服务端定价 → 503 E0011，
        # 且在**建 run 之前**拦下（不建 run、不冻结点数）。
        # 放在证据预检之后：缺证据是客户端能自己修的 409，缺价是能力未开通的 503。
        server_points = await _require_compliance_price(request, scope.tenant_id)
        points = _points_of(request) if _points_billing_enabled() else None

        claim = await idem.begin(
            db,
            caller_service="asset",
            operation="asset.compliance",
            idempotency_key=key,
            request_payload=snapshot,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_id,
            library_id=lib,
        )
        if claim["state"] == "mismatch":
            await db.commit()
            raise IdempotencyKeyReusedError(
                message="同一 Idempotency-Key 的请求参数不同（异 hash）"
            )
        if claim["state"] == "in_flight":
            await db.commit()
            raise ConflictError(message="同一请求正在处理中，请稍后重试")
        if claim["state"] == "replay":
            cached = claim.get("response") or {}
            await db.commit()
            if not cached:
                raise DependencyUnavailableError(
                    message="幂等回执缺失，请用 task_id 查询任务状态"
                )
            response.status_code = 200
            return ComplianceAccepted(**cached)

        run = await runs.start(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_id,
            library_id=lib,
            run_type=COMPLIANCE_RUN_TYPE,
            aggregate_type="workflow_run",
            # start() 内部才生成 run_id 且无自引用参数，run 行无法字面写自身 ID；
            # run 行用幂等键作聚合标识，事件侧仍以 run_id 自根（已登记契约偏差）。
            aggregate_id=key,
            aggregate_revision=1,
            command_id=key,
            input_payload=snapshot,
            max_steps=_INGEST_MAX_STEPS,
            max_tokens=_INGEST_MAX_TOKENS,
            max_cost=Decimal("0"),
            business_node_id=node_id,
        )
        run_id = str(run["run_id"])
        # 冻结走 account 的 typed port（自己的 UoW，失败时本域事务整体回滚）。
        # ``reserved_points`` 只取**服务端**解析出的价：客户端 ``quote`` 只是
        # 参与幂等 hash 的输入，永远不当金额用（`31` §279「cost_points 不接受客户端赋值」）。
        # 点数功能关闭时不计价、不冻结，快照里的预约字段留空（runner 跳过结算）。
        reservation = None
        if _points_billing_enabled():
            points = _points_of(request)
            reservation = await points.reserve_points(
                tenant_id=scope.tenant_id,
                reserved_points=server_points,
                source_kind="asset",
                source_ref=run_id,
                command_id=key[:150],
                request_payload={
                    "source": "asset.compliance",
                    "action": COMPLIANCE_PRICING_ACTION,
                    "run_id": run_id,
                    "input_hash": input_hash,
                    "points": server_points,
                    "pricing_version": COMPLIANCE_PRICING_VERSION,
                },
            )
        try:
            # 预约凭据随冻结快照一起落库：asset 侧没有点数列（不新增表/列），
            # 而 runner 必须拿到 reservation_id 才能「allow 结算 / 拒绝释放」。
            # 快照只写一次（upsert 不做覆盖），所以要排在预留之后。
            await steps.upsert(
                db,
                tenant_id=scope.tenant_id,
                run_id=run_id,
                step_key=COMPLIANCE_STEP_KEY,
                step_version="1",
                input_payload=snapshot,
                workspace_id=workspace_id,
                library_id=lib,
                business_node_id=node_id,
                input_snapshot={
                    **snapshot,
                    "source_ref": f"compliance_input:{run_id}:1:{input_hash}",
                    "run_id": run_id,
                    "revision": 1,
                    "input_hash": input_hash,
                    "points_reservation_id": (
                        reservation.reservation_id if reservation is not None else None
                    ),
                    "points_reserved": server_points if reservation is not None else None,
                },
            )
            # transition(queued) 已同事务写 RunStateChanged；再投一条会让 run 跑两遍。
            view = _compliance_view(run_id, str(run["status"]))
            await idem.commit_result(
                db,
                record_id=str(claim["record_id"]),
                owner_token=str(claim["owner_token"]),
                http_status=202,
                response=view.model_dump(mode="json"),
            )
            await db.commit()
        except Exception:
            # 本域没提交成（run/step/回执都不落库）→ 把刚冻结的点数还回去。
            # 不回滚就已经收了钱，会出现「有预约、没任务」的孤儿冻结。
            if reservation is not None:
                await _release_quietly(
                    points,
                    tenant_id=scope.tenant_id,
                    reservation_id=reservation.reservation_id,
                    reason="asset.compliance 受理事务失败",
                )
            raise

    return view


# ---------------------------------------------------------------------------
# AS-15 / AS-16
# ---------------------------------------------------------------------------


@router.post("/search", response_model=SearchResponse)
async def search_assets(body: SearchRequest, request: Request) -> SearchResponse:
    """`AS-15` POST：混合检索。配置 brandvault 时转调其混合检索（向量+BM25，RRF）；
    未配置 brandvault 时报 503（能力未就绪，不是「库为空」）。"""
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)

    from sparkrise.common.config.settings import get_settings
    from sparkrise.common.providers.brandvault import (
        BrandvaultClient,
        brandvault_config_problem,
    )

    settings = get_settings()
    problem = brandvault_config_problem(settings)
    if problem is not None:
        raise not_implemented("素材检索", f"brandvault 未配置（{problem}）")
    client = BrandvaultClient(settings)
    return await _search_via_brandvault(body, request, scope, client)


class ShotcardsView(BaseModel):
    """BV 镜头卡（``files`` 值为相对路径：SHOTS.md / timeline.md / shots/NNN.md）。"""

    model_config = ConfigDict(extra="forbid")

    asset_uid: str
    shots: int = 0
    files: dict[str, str] = Field(default_factory=dict)


@router.get("/assets/{asset_uid}/shotcards", response_model=ShotcardsView)
async def get_asset_shotcards(asset_uid: str, request: Request) -> ShotcardsView:
    """镜头卡（供脚本生成用的镜头描述）：代理 BV ``GET /ai/assets/{uid}/shotcards``。

    ``{asset_uid}`` 是 **BV 素材 UID**（``ast_<sha256[:32]>``，AS-15 检索命中里返回），
    不是 SR 的 ``asset_id``。brandvault 未配置时 503（能力未就绪，不是「没有镜头卡」）。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)

    from sparkrise.common.config.settings import get_settings
    from sparkrise.common.providers.brandvault import (
        BrandvaultClient,
        brandvault_config_problem,
    )

    settings = get_settings()
    problem = brandvault_config_problem(settings)
    if problem is not None:
        raise not_implemented("镜头卡", f"brandvault 未配置（{problem}）")
    result = await BrandvaultClient(settings).get_shotcards(asset_uid)
    return ShotcardsView(
        asset_uid=str(result.get("asset_uid") or asset_uid),
        shots=int(result.get("shots") or 0),
        files={str(k): str(v) for k, v in (result.get("files") or {}).items()},
    )


#: AS-15 ``asset_type`` → brandvault 检索单元 ``kind``
_KIND_BY_ASSET_TYPE = {"video": "shot", "image": "image", "logo": "image", "audio": "audio"}


async def _search_via_brandvault(
    body: SearchRequest, request: Request, scope: Scope, client: Any
) -> SearchResponse:
    """brandvault 混合检索（向量 + BM25，RRF；授权在排序前过滤）→ 映射回本库素材版本。

    - **必须给 ``brand_id``**：可以是品牌节点或其下任意项目节点，按「最近的带品牌档案的祖先」
      换算成品牌；节点必须属于当前租户 / 当前库（防拿别家品牌 ID 来搜）。不给就是跨品牌检索，拒绝。
    - **HTTP 调用期间不占 DB 连接**：先查品牌、关会话，再调 brandvault，最后一条查询回映射。
    - 命中按 sha256 前缀在**该品牌子树**内反查版本；查不到（已删除 / 别的库）就丢弃。
    - 以图搜图、按标签 / 日期过滤暂不支持：显式报错，不静默忽略条件。
    """
    import time as _time

    from sparkrise.modules.asset.application.brandvault_sync import (
        brand_for_node,
        map_hits_to_versions,
    )

    t0 = _time.monotonic()
    if not body.query:
        raise not_implemented("以图搜图", "brandvault 目前只支持文本检索")
    if not body.brand_id:
        raise ValidationError(
            message="请先选择品牌（brand_id）再检索",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    req: dict[str, Any] = {"query": body.query, "top_k": min(body.limit, 100)}
    if body.channel:
        req["channel"] = body.channel
    if body.asset_type:
        kind = _KIND_BY_ASSET_TYPE.get(body.asset_type)
        if kind is None:
            raise ValidationError(
                message=f"不支持按素材类型 {body.asset_type} 检索",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
        req["kind"] = kind
    lib = resolve_library(None, scope)
    async with session_scope(engine_of(request)) as db:
        brand = await brand_for_node(
            db, tenant_id=scope.tenant_id, library_id=lib, node_id=body.brand_id
        )
    if brand is None:
        raise NotFoundError(message="品牌不存在，或该节点不在任何品牌下")
    req["brand_id"] = brand
    hits = (await client.search(req)).get("hits") or []
    if not hits:
        return SearchResponse(items=[], took_ms=int((_time.monotonic() - t0) * 1000))
    async with session_scope(engine_of(request)) as db:
        versions = await map_hits_to_versions(
            db,
            tenant_id=scope.tenant_id,
            library_id=lib,
            brand_id=brand,
            asset_uids=[str(h.get("asset_uid") or "") for h in hits],
        )
    # 本地候选范围过滤：标签（AND）+ 日期区间（66 §3.2「SR 负责候选范围、先过滤再排名」）
    asset_ids = sorted({str(v["asset_id"]) for vs in versions.values() for v in vs})
    tag_map: dict[str, tuple[list[str], Any]] = {}
    if (body.tags or body.date_from or body.date_to) and asset_ids:
        from sparkrise.modules.asset.application.brandvault_sync import asset_tag_rows

        async with session_scope(engine_of(request)) as db:
            rows = await asset_tag_rows(db, tenant_id=scope.tenant_id, asset_ids=asset_ids)
        for r in rows:
            raw = r["tags"]
            if isinstance(raw, list):
                tags = [str(t) for t in raw]
            elif isinstance(raw, str):
                try:
                    parsed = json.loads(raw)
                    tags = [str(t) for t in parsed] if isinstance(parsed, list) else []
                except (ValueError, TypeError):
                    tags = []
            else:
                tags = []
            tag_map[str(r["asset_id"])] = (tags, r["created_at"])

    def _matches(asset_id: str) -> bool:
        if not tag_map:
            return True
        info = tag_map.get(asset_id)
        if info is None:
            return False
        tags, created = info
        if body.tags and not all(t in tags for t in body.tags):
            return False
        if body.date_from or body.date_to:
            if created is None:
                return False
            d = created.date().isoformat() if hasattr(created, "date") else str(created)[:10]
            if body.date_from and d < body.date_from:
                return False
            if body.date_to and d > body.date_to:
                return False
        return True

    items: list[SearchHitView] = []
    for h in hits:
        for v in versions.get(str(h.get("asset_uid") or ""), []):
            if not _matches(str(v["asset_id"])):
                continue
            dense, bm25 = h.get("dense_rank"), h.get("bm25_rank")
            items.append(
                SearchHitView(
                    asset_id=str(v["asset_id"]),
                    asset_version_id=str(v["version_id"]),
                    score=float(h.get("score") or 0.0),
                    matched_by="dense+bm25" if dense and bm25 else ("dense" if dense else "bm25"),
                    chunk_id=h.get("chunk_id"),
                    kind=h.get("kind"),
                    start_ts=h.get("start_ts"),
                    end_ts=h.get("end_ts"),
                    text=(h.get("text") or None),
                )
            )
    return SearchResponse(items=items[: body.limit], took_ms=int((_time.monotonic() - t0) * 1000))


@router.post("/assets/ingest", response_model=IngestAcceptedView, status_code=202)
async def ingest_asset(
    body: IngestRequest, request: Request, response: Response
) -> IngestAcceptedView:
    """`AS-16` POST：接单入库（202，**显式接单、不隐式解析**）。

    ## 这里只做四件事，不做第五件

    1. **定位已登记的版本**：``object_key`` 必须是本素材库里某素材主档的
       ``file_key``，且该素材有 ``asset_version_no`` 这一版
       （`AS-40` 建主档、`AS-12` 登记版本）。**本接口不建素材/版本**——
       建主档是 `AS-40`，登记版本是 `AS-12`，这里再建一份就会出现
       「一个文件两条主档」
    2. **验对象 ready**：该版本指向的 ``object_id`` 在
       ``asset_object_manifest`` 里必须是 ``active``（`AS-09` 把 ``pending``
       转成 ``active`` 才算「传完且校验过」），且服务端验过的 sha256 与上报值
       一致——客户上报的 hash 只是声明，不是证据
    3. **同一事务写 run + parse_task + Outbox + 幂等回执**：四者原子，
       断链可重投，重试拿回同一份回执
    4. **返回 202 + ``{owner_service, run_id, status_url, events_url}``**

    第五件事——解析——**不在这里做**。`03` AS-16 原文「显式接单、不隐式解析」：
    接单就同步解析会让连接挂住、超时后前端重试又是一份钱；也会让
    「用户只是想先把文件放进来」变成一次模型调用。

    ## 幂等：`asset_idempotency_record` 三段式（占位 → 执行 → 记回执）

    键是 ``(scope, caller='asset', operation='asset.ingest', key_hash)``，
    请求体 hash 覆盖整份输入快照（对象键/完整 SHA/版本/阶段/报价）。
    同 key 同 hash → 回原来那份 202 回执（同一个 ``task_id``/``run_id``）；
    同 key 异 hash → ``409 E0010``；第一次还没跑完 → 409 让它稍后重试。
    **不用业务表猜幂等**：run 表上的 ``command_id`` 只证明「受理过」，
    说不出当时回了什么。

    ## 阶段缓存幂等靠执行层

    ``stages`` 只是「这七阶段都要跑」，**不能**用它在接单时跳过任何阶段：
    部分重算由 ``asset_stage_cache`` 按 (版本, 阶段, stage_version, input_hash)
    决定，客户端说了不算。绕过 ``compliance`` 就是「不审就上」。

    ## 报价 / guard 的边界（BUG-10 整改）

    `31` §13.2 要求「接受前价格/当前 guard/预算齐备」，66 §24.2 BUG-10 要求
    「缺价、价过期、额度不足时零付费调用」。本接口先取**服务端定价**
    （``_require_ingest_price``，定价表空 = 未开通 → 503 ``E0011``），
    不再把 ``max_cost`` 记成 0 就放行受理；客户端 ``quote`` 只入快照参与
    幂等 hash，**不能当定价**。
    """
    scope = current_scope(request)
    scope.require(Capability.ASSET_MANAGE)
    # BUG-10：缺价 → 零付费调用（503 E0011），不建 run / 不写 Outbox / 不预留
    server_points = await _require_ingest_price(request, scope.tenant_id)
    key = idempotency_key(request, body.command_id)
    stages = _ingest_stages(body.stages)
    lib = resolve_library(None, scope)

    assets = AssetRepository()
    versions = AssetVersionRepository()
    manifests = ObjectManifestRepository()
    nodes = BusinessNodeRepository()
    tasks = ParseTaskRepository()
    # **必须用 common 的 run 仓储**：它建 run 时先落 ``created`` 再经
    # ``transition()`` 进 ``queued``，而在进 ``queued`` 的同事务里写
    # ``RunStateChanged`` Outbox 事件——消费者 ``common/run_dispatch.py``
    # 就是靠这条事件领租约把 run 交给执行器。
    # 直接用模块内的 ``processing_repository.WorkflowRunRepository`` 会
    # ``INSERT ... status='queued'`` 完事（那个类已删除），结果是
    # 「库里有 queued run，但没有任何人知道它可以被领」——202 之后永远空转。
    runs = CommonWorkflowRuns("asset")
    idem = IdempotencyRepository("asset")

    async with session_scope(engine_of(request)) as db:
        # 1) 主档 + 版本：ingest 只解析**已登记**的不可变版本，不建素材
        version = await versions.get_by_id(
            db, tenant_id=scope.tenant_id, version_id=body.asset_version_id
        )
        if version is None or version.library_id != lib or version.workspace_id != scope.workspace_id:
            raise ValidationError(message="素材版本不在当前范围", reason=ReasonCode.VALIDATION_FAILED, http_status=422)
        asset = await assets.get(db, tenant_id=scope.tenant_id, asset_id=version.asset_id)
        if (asset is None or asset.deleted_at is not None or asset.library_id != lib
                or asset.workspace_id != version.workspace_id or asset.business_node_id != version.business_node_id):
            raise ValidationError(message="素材与版本归属不一致", reason=ReasonCode.VALIDATION_FAILED, http_status=422)
        manifest = (
            await manifests.get(
                db, tenant_id=scope.tenant_id, object_id=str(version.object_id)
            )
            if version.object_id
            else None
        )
        if manifest is None or manifest["status"] != "active":
            await db.commit()
            raise ValidationError(
                message=(
                    "object_key 指向的对象尚未通过 AS-09 校验（需 ready 才能解析）"
                ),
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
        server_sha = str(manifest["sha256_hex"] or "")
        if (len(server_sha) != 64 or manifest["object_key"] != version.file_key
                or manifest["library_id"] != lib or manifest["workspace_id"] != version.workspace_id
                or manifest["purpose"] != "asset" or manifest["owner_service"] != "asset"):
            raise ConflictError(message="版本与已验证对象不一致")
        sha_hex = server_sha
        if version.sha256 and bytes(version.sha256).hex() != sha_hex:
            # 拿一个对象键去解析另一个内容的版本 = 索引与源不一致
            await db.commit()
            raise ConflictError(
                message="该版本的 sha256 与对象不符，不能拿它做解析输入"
            )

        # 3) 业务树节点必须存在（解析结果挂在它下面，分块按节点授权）
        node = await nodes.get(
            db,
            tenant_id=scope.tenant_id,
            library_id=lib,
            node_id=str(asset.business_node_id),
        )
        if node is None or node.get("deleted_at") is not None:
            await db.commit()
            raise NotFoundError(message="素材所属业务节点不存在于该素材库")

        workspace_id = str(asset.workspace_id or manifest["workspace_id"] or "")
        workspace_id = workspace_id or workspace_of(scope)
        snapshot = {
            "object_key": version.file_key,
            "object_id": version.object_id,
            "brand_id": body.brand_id,
            "retry_policy": body.retry_policy,
            "sha256": sha_hex,
            "asset_id": asset.asset_id,
            "asset_version_id": version.version_id,
            "asset_version_no": int(version.version_no),
            "stages": list(stages),
            "quote": body.quote,
        }

        # 4) 幂等：`asset_idempotency_record` 按 (scope, caller, operation, key)
        #    去重，请求体 hash 不同直接判 mismatch —— 不靠业务表猜
        claim = await idem.begin(
            db,
            caller_service="asset",
            operation="asset.ingest",
            idempotency_key=key,
            request_payload=snapshot,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_id,
            library_id=lib,
        )
        if claim["state"] == "mismatch":
            await db.commit()
            raise IdempotencyKeyReusedError(
                message="同一 Idempotency-Key 的请求参数不同（异 hash）"
            )
        if claim["state"] == "in_flight":
            # 同 key 的第一次请求还在执行：客户端应稍后重试，不能并行建第二个任务
            await db.commit()
            raise ConflictError(message="同一请求正在处理中，请稍后重试")
        if claim["state"] == "replay":
            cached = claim.get("response") or {}
            await db.commit()
            if not cached:
                raise DependencyUnavailableError(
                    message="幂等回执缺失，请用 task_id 查询任务状态"
                )
            response.status_code = 200  # 幂等命中：回原任务，不新建
            return IngestAcceptedView(**cached)

        # 5) run（含 RunStateChanged Outbox）+ parse_task + 幂等回执 同一事务
        run = await runs.start(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_id,
            library_id=lib,
            run_type=INGEST_RUN_TYPE,
            aggregate_type="asset",
            aggregate_id=asset.asset_id,
            aggregate_revision=max(int(asset.revision or 1), 1),
            command_id=key,
            input_payload=snapshot,
            # 预算三元组必须全给（``start()`` 拒收缺省值，防病态 run 无限跑）
            max_steps=_INGEST_MAX_STEPS,
            max_tokens=_INGEST_MAX_TOKENS,
            max_cost=Decimal("0"),
            business_node_id=str(asset.business_node_id),
        )
        run_id = str(run["run_id"])
        # BUG-10：有价才受理 → 建 run 后立即冻结（account 自己的 UoW），
        # reservation_id 持久化到 parse_task，runner 收尾后 settle/release。
        # 点数功能关闭（SPARKRISE_POINTS_ENABLED=false）时不计价、不冻结点数，
        # 预约凭据留空（run_executor 收尾对空凭据直接跳过结算）。
        points = None
        reservation = None
        if _points_billing_enabled():
            points = _points_of(request)
            reservation = await points.reserve_points(
                tenant_id=scope.tenant_id,
                reserved_points=server_points,
                source_kind="asset",
                source_ref=run_id,
                command_id=key[:150],
                request_payload={
                    "source": "asset.ingest",
                    "action": INGEST_PRICING_ACTION,
                    "run_id": run_id,
                    "points": server_points,
                    "pricing_version": INGEST_PRICING_VERSION,
                },
            )
        try:
            created = await tasks.create(
                db,
                tenant_id=scope.tenant_id,
                workspace_id=workspace_id,
                library_id=lib,
                business_node_id=str(asset.business_node_id),
                asset_id=asset.asset_id,
                asset_version_id=version.version_id,
                workflow_run_id=run_id,
                last_run_version=1,
                points_reservation_id=(reservation.reservation_id if reservation is not None else None),
                points_reserved=(server_points if reservation is not None else None),
            )
            parse_id = str(created["parse_id"])
            # 重新接单解析：上一次失败的素材主档复位为「待解析」，任务终态会再回写成败
            await assets.reset_failed_for_parse(db, tenant_id=scope.tenant_id, asset_id=asset.asset_id)

            # **不再额外投一条 ``asset.parse.requested``**
            #
            # run 进 ``queued`` 时 ``transition()`` 已经在**同一事务**写了
            # ``RunStateChanged``（destination=``sr.run.dispatch.asset``），
            # 消费者领租约后调 ``execute_asset_parse_run`` → ``handle_parse``。
            # 再投一条直连 ``sr.asset.parse.media`` 的事件就是**同一个解析跑两遍**：
            # 第二遍会撞 ``bump_run_version`` 冲突并记一条假 ERROR（第一次实测就是
            # 这个现象），还要多烧一次 ASR 钱。**一个 run 只留一个触发点。**

            # 状态取 run 的真实状态（新接单是 queued）——**绝不是 ready**
            view = _ingest_view(
                task_id=parse_id,
                run_id=run_id,
                status="queued",
                asset_id=asset.asset_id,
                asset_version_id=version.version_id,
                sha_hex=sha_hex,
                stages=stages,
            )
            await idem.commit_result(
                db,
                record_id=str(claim["record_id"]),
                owner_token=str(claim["owner_token"]),
                http_status=202,
                response=view.model_dump(),
            )
            await db.commit()
        except Exception:
            # 本域没提交成（run/parse_task/回执都不落库）→ 把刚冻结的点数还回去。
            if reservation is not None:
                await _release_quietly(
                    points,
                    tenant_id=scope.tenant_id,
                    reservation_id=reservation.reservation_id,
                    reason="asset.ingest 受理事务失败",
                )
            raise

    return view


# ---------------------------------------------------------------------------
# AS-16 内部辅助
# ---------------------------------------------------------------------------


def _ingest_stages(given: list[str]) -> tuple[str, ...]:
    """``stages`` 只能是**完整有序的七阶段**或省略。

    部分列表直接 422：跳过 ``compliance`` 就是「不审就上」，跳过 ``probe``
    则会拿没有时长的素材去切块。部分重算是阶段缓存的职责，不是客户能选的。
    """
    if not given:
        return INGEST_STAGES
    if tuple(given) != INGEST_STAGES:
        raise ValidationError(
            message=(
                f"stages 必须是完整有序的七阶段 {list(INGEST_STAGES)}；"
                "部分重算由阶段缓存决定，不接受跳过安全阶段"
            ),
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    return INGEST_STAGES


def _canonical(value: Any) -> str:
    """输入快照的规范化 JSON（与 ``WorkflowRunRepository`` 算 hash 的口径一致）。

    两边必须先过同一个函数再比，否则「同样的请求」会算出两个 hash，
    幂等回放永远命中不了。
    """
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _ingest_view(
    *,
    task_id: str,
    run_id: str,
    status: str,
    asset_id: str,
    asset_version_id: str,
    sha_hex: str,
    stages: tuple[str, ...],
) -> IngestAcceptedView:
    """受理回执。``asset_uid`` 是内容别名 ``ast_`` + sha256 前 32 hex。"""
    links = run_links("asset", run_id)
    return IngestAcceptedView(
        task_id=task_id,
        run_id=run_id,
        owner_service=links["owner_service"],
        status=status,
        run_status=status,
        asset_uid=f"ast_{sha_hex[:32]}",
        asset_id=asset_id,
        asset_version_id=asset_version_id,
        stages=list(stages),
        status_url=links["status_url"],
        events_url=links["events_url"],
        result_url=f"/api/v1/ai/tasks/{task_id}",
    )
