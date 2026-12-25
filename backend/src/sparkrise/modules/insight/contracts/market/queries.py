"""市场查询的公开契约（IN-09 / IN-10 / IN-11，`31` §4 CHG-013 精确字段）。

## 为什么受理回执不是 ``RunAccepted``

``IN-09`` 的查询结果归 insight 市场域，但**不建 workflow_run / 不订阅 SSE**
（31 §4：资源型受理回执不得套 RunAccepted）——客户端拿 ``query_id`` 去
``IN-10`` 轮询。``MarketQueryAccepted`` 因此没有 ``run_id``/``events_url``。

## 为什么 GET 必须纯读

``IN-10``/``IN-11`` 是只读投影：不得推进状态、不得触发供应商外呼、
不得改写预算。重试走 `03` §19 纯读重试预算。

## ``call_session`` 为什么单独一块

供应商在 session 第 50 次成功查询后返回 ``notify=true``：必须先展示
已有结果、完整安全提醒、已用次数、未完成部分，等用户明确同意后沿原
session 继续（`62` §0.2）。``session.call_count`` 可空 → ``count_known=False``
（计数未知，不写 0）。是否暂停由状态 ``awaiting_confirmation`` 表达。
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.contracts.revision import RevisionInt

from .content import MarketContent

#: 查询状态（`62` §3.1 逻辑状态机；31 §4 QueryStatus）
QueryStatus = Literal[
    "accepted",
    "running",
    "succeeded",
    "partial",
    "failed",
    "unknown",
    "awaiting_confirmation",
    "expired",
]

#: 用途白名单（``monitor`` 属 W6，不纳入首期）
MarketPurpose = Literal["discovery", "benchmark", "assistant"]

#: 查询种类（判别联合）
MarketQueryKind = Literal["content_search", "content_detail", "benchmark_cohort"]

#: 安全警告码（31 §4 注册枚举，不透传供应商 msg）
WarningCode = Literal[
    "MARKET_PROVIDER_UNKNOWN",
    "MARKET_SESSION_CONFIRMATION_REQUIRED",
    "MARKET_EVIDENCE_EXPIRED",
    "MARKET_BUDGET_FROZEN",
    "MARKET_SAMPLE_BIAS",
]

#: 供应商响应分类（31 §4 MarketEvidenceRef.status_class）
ProviderStatusClass = Literal[
    "no_result_confirmed",
    "param_error",
    "permission",
    "timeout",
    "rate_limit",
    "credits_exhausted",
    "malformed",
    "provider_unknown_error",
]

#: 成本状态（31 §4 MarketQueryView.cost）
CostStatus = Literal["estimated", "settled", "unknown", "frozen"]

#: 视频时长分档（与供应商参数 `durations` / 前端 `MarketDurationBand` 同一组编码）
DurationBand = Literal["0-15", "15-30", "30-60", "60-"]


class MarketContentSearchFilters(BaseModel):
    """``filters`` 有界模型（`31:150`：按 kind 注册的有界 schema；未知键 422）。

    - ``follower_count`` / ``digg``：``min-max`` 十进制（各 ≤9 位；``min<=max`` 由
      ``application/market/query_rules.normalize_filters`` 再校验并规范化键序）。
    - ``durations``：只接受 4 档时长编码。
    - 刻意不含 ``publish_time``：发布时间窗就是请求顶层 ``window``，不重复表达。
    """

    model_config = ConfigDict(extra="forbid")

    follower_count: str | None = Field(default=None, pattern=r"^\d{1,9}-\d{1,9}$", max_length=25)
    digg: str | None = Field(default=None, pattern=r"^\d{1,9}-\d{1,9}$", max_length=25)
    durations: DurationBand | None = None


class MarketContentSearchRequest(BaseModel):
    """``kind=content_search``：关键词/类目检索（W3 发现）。"""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["content_search"] = "content_search"
    keyword: str | None = Field(default=None, max_length=100)
    category_id: str | None = Field(default=None, max_length=64)
    window: dict[str, str] | None = Field(
        default=None,
        description="窗口 {start,end,timezone}；YYYY-MM-DD；缺省=近 7 天（T+1）",
    )
    sort: Literal["digg_count", "comment_count", "share_count"] | None = None
    filters: MarketContentSearchFilters = Field(default_factory=MarketContentSearchFilters)


class MarketContentDetailRequest(BaseModel):
    """``kind=content_detail``：指定作品详情（W2 链接导入取文本）。"""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["content_detail"] = "content_detail"
    content_id: str = Field(min_length=1, max_length=150)


class MarketBenchmarkCohortRequest(BaseModel):
    """``kind=benchmark_cohort``：行业对标样本（W4）。"""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["benchmark_cohort"] = "benchmark_cohort"
    keyword: str | None = Field(default=None, max_length=100)
    category_id: str | None = Field(default=None, max_length=64)
    window: dict[str, str] | None = None
    follower_band: str | None = Field(default=None, max_length=64)
    sort: Literal["digg_count", "comment_count", "share_count"] | None = None


MarketQuerySpec = (
    MarketContentSearchRequest | MarketContentDetailRequest | MarketBenchmarkCohortRequest
)


class MarketQueryRequest(BaseModel):
    """``IN-09`` 请求体（31:152 字段；未知字段拒绝）。

    ``quote`` 沿用 AC-12 报价形状（本域试点 0 点、供应商积分另记，W0 §5）；
    ``confirmed`` 必须为 ``true``（付费供应商调用需要显式确认）。
    """

    model_config = ConfigDict(extra="forbid")

    platform: Literal["douyin"]
    purpose: MarketPurpose
    kind: MarketQueryKind
    keyword: str | None = Field(default=None, max_length=100)
    category_id: str | None = Field(default=None, max_length=64)
    content_type: Literal["video"] | None = None
    window: dict[str, str] | None = None
    sort: Literal["digg_count", "comment_count", "share_count"] | None = None
    filters: MarketContentSearchFilters = Field(default_factory=MarketContentSearchFilters)
    content_id: str | None = Field(default=None, max_length=150)
    follower_band: str | None = Field(default=None, max_length=64)
    cursor_ref: str | None = Field(default=None, max_length=512)
    session_acknowledge: bool = False
    quote: dict = Field(description="AC-12 报价；本域试点 0 点策略")
    confirmed: bool


class MarketEstimatedCost(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_credits: str = "0"
    max_credits: str = "0"
    unit: str = "provider_credits"
    bill_to: str = "platform"


class MarketQueryAccepted(BaseModel):
    """``IN-09`` 202 回执（资源型受理，**无 run/SSE**）。"""

    model_config = ConfigDict(extra="forbid")

    owner_service: str = "insight"
    query_id: str
    status: QueryStatus = "accepted"
    status_url: str
    estimated_cost: MarketEstimatedCost | None = None
    expires_at: datetime | None = None


class MarketSessionSummary(BaseModel):
    """供应商 session 提醒摘要（不含原始 session_id/鉴权串）。"""

    model_config = ConfigDict(extra="forbid")

    status: str = "available"
    call_count: int | None = None
    count_known: bool = True
    remind_at: int | None = None
    notify: bool = False
    reminder_text: str | None = None


class MarketCostSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    estimated_credits: str | None = None
    settled_credits: str | None = None
    cost_status: CostStatus = "unknown"


class MarketQueryWarning(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: WarningCode
    message: str


class MarketEvidenceRef(BaseModel):
    """证据引用（31 §4 MarketEvidenceRef；无原始回执/msg 原文/session 原值）。"""

    model_config = ConfigDict(extra="forbid")

    evidence_id: str
    query_ref: str
    call_ref: str | None = None
    provider: str
    capability: str
    status_class: ProviderStatusClass
    warning_code: str | None = None
    http_status: int | None = None
    call_session: dict | None = None
    observed_at: datetime | None = None
    window: dict | None = None
    caliber_version: str | None = None
    license_version: str | None = None
    expires_at: datetime | None = None
    request_hash: str
    response_sha256: str | None = None


class MarketQueryView(BaseModel):
    """``IN-10`` 查询详情（纯读投影，31 §4 精确字段）。"""

    model_config = ConfigDict(extra="forbid")

    query_id: str
    platform: str
    provider: str
    capability: str
    status: QueryStatus
    items: list[MarketContent] = Field(default_factory=list)
    next_cursor: str | None = None
    as_of: datetime | None = None
    coverage: dict | None = None
    warnings: list[MarketQueryWarning] = Field(default_factory=list)
    session: MarketSessionSummary | None = None
    cost: MarketCostSummary = Field(default_factory=MarketCostSummary)
    evidence_refs: list[MarketEvidenceRef] = Field(default_factory=list)
    expires_at: datetime | None = None
    revision: RevisionInt


class MarketCapabilityPlatform(BaseModel):
    """一个平台在当前 scope/purpose 下的可用能力投影（31 §4）。"""

    model_config = ConfigDict(extra="forbid")

    platform: str
    content_types: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)
    filters: list[str] = Field(default_factory=list)
    sorts: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)
    requires_confirmation: bool = True
    limitations: list[str] = Field(default_factory=list)


class MarketCapabilitiesView(BaseModel):
    """``IN-11`` 能力矩阵（只读配置/授权，不外呼）。"""

    model_config = ConfigDict(extra="forbid")

    purpose: str
    version: str
    as_of: datetime | None = None
    platforms: list[MarketCapabilityPlatform] = Field(default_factory=list)
    expires_at: datetime | None = None


__all__ = [
    "CostStatus",
    "DurationBand",
    "MarketCapabilitiesView",
    "MarketCapabilityPlatform",
    "MarketContentSearchFilters",
    "MarketCostSummary",
    "MarketEstimatedCost",
    "MarketEvidenceRef",
    "MarketPurpose",
    "MarketQueryAccepted",
    "MarketQueryKind",
    "MarketQueryRequest",
    "MarketQuerySpec",
    "MarketQueryView",
    "MarketQueryWarning",
    "MarketSessionSummary",
    "ProviderStatusClass",
    "QueryStatus",
    "WarningCode",
]
