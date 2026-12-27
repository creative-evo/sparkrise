"""viral 模块客户路由（爆款素材导入 / 结构 / 改写 / 确认 / 交接）。

依据 `03` §2 接口清单（line 109-114、134-135）：

| ID | 方法/路径 | 状态码 | 本文件 |
| --- | --- | --- | --- |
| VR-01 | ``POST /viral-items`` | 202（严格 ``RunAccepted``，无 ``viral_id``） | ✅ |
| VR-02 | ``GET /viral-items/{viral_id}`` | 200 | ✅ |
| VR-03 | ``POST /viral-items/{viral_id}/rewrite-requests`` | 202 | ✅ |
| VR-04 | ``POST /viral-versions/{version_id}/confirmations`` | 200 | ✅ |
| VR-05 | ``POST /viral-versions/{version_id}/production-handoffs`` | 202 | ✅ |
| VR-06 | ``GET /viral-items`` | 200 | ✅ |
| VR-07 | ``GET /viral-items/{viral_id}/versions`` | 200 | ✅ |
| VR-08 | ``GET /viral-versions/{version_id}`` | 200 | ✅ |
| VR-09 | ``DELETE /viral-items/{viral_id}`` | 200 | ✅ |

### VR-09 的来路（**契约补登记，不是自行发明**）

VR-09 原本**不在** `03` §2 的 VR-01~VR-08 里，是实现时发现的功能缺口。
已按项目流程**补登记进契约**并留痕：

- 契约变更编号 **CG-01**，见 `07-工作日志.md` 的 **WL-160**
- 依据：`viral_viral.deleted_at` 字段、`viral_viral.status` 的 `archived` 值、
  仓储早已实现的 `ViralRepository.soft_delete()` ——**数据层与仓储
  都按「要能软删」设计，唯独接口清单漏了这一行**
- 判定：属「已设计未登记」，**不破坏契约冻结**

将来任何人想再加接口，必须同样走契约变更（先改 `03` §2，再写路由），
不能直接写个路由糊上去——`test_only_one_supplementary_route` 锁住了这一点。

## 三条贯穿全部接口的约束

### 1. 范围一律取自 ``request.state.auth``，不信客户端

``tenant_id`` / ``account_id`` / ``workspace_id`` / ``library_id`` 从认证中间件
注入的 ``ActorContext`` 读，**请求模型里没有 ``tenant_id`` 字段**——
接受它等于允许越权（`AC-04`「不信客户端自报角色」）。

### 2. 只返回白名单字段

每个响应都是显式 Pydantic 模型（``extra="forbid"``），不 ``return rows``。
仓储返回的 dict 里有 ``rights_declaration`` 原文、``source_hash`` 二进制等
不该整块给前端的字段，所以 VR-02 把权利声明收敛成 ``rights_declared`` 布尔。

### 3. 写操作幂等 + 乐观并发

- 幂等：``Idempotency-Key`` 头（VR-01 另按 ``source_hash`` 去重，同一份素材重复导入不建第二条）
- 并发：``If-Match: "<revision>"``，不匹配 → 409 ``E0009``

## VR-09（``DELETE /viral-items/{id}``）的登记来历

原 `03` §2 只有 VR-01~VR-08，**没有删除接口**——但 `viral_viral.deleted_at`
与仓储 ``soft_delete`` 早就存在，属「已设计、未登记」的真空档。

该缺口已由 **WL-160 / 契约变更 CG-01** 补登记为 **VR-09**（`03` §2 line 136）。
状态码定为 **200 而非 204**：要回 ``deleted_at`` 给前端，204 不能带 body，
前端就得再发一次 GET 才知道删没删成。

语义边界（照 VR-09 原文）：软删只落 ``deleted_at`` + ``status=archived``，
**行保留供审计**，不物理删除版本与产物；已交接生产任务的素材仍可从生产侧
追溯；恢复窗口与物理 GC 另配。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    ForbiddenError,
    IdempotencyKeyReusedError,
    NotFoundError,
    ReasonCode,
    UnauthenticatedError,
    ValidationError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.common.contracts.run_refs import run_refs
from sparkrise.common.workflow import WorkflowRunRepository
from sparkrise.modules.production.application.ports.viral_handoff import (
    parse_handoff_quote,
)
from sparkrise.modules.viral.infrastructure.persistence.repositories import (
    ViralRepository,
    ViralVersionRepository,
    ViralVideoRepository,
)

router = APIRouter(prefix="/api/v1/viral", tags=["viral"])


def ports_of(request: Request) -> Any:
    """取 ``app/ports.py`` 装配好的跨模块端口。

    未装配时**显式 503**：`VR-05` 若跳过 production 端口就只能写一行
    假交接记录（``task_id=None`` + 用 ``vv_id`` 冒充 run），
    那正是这条链原来的死链。宁可让运维看到「端口没装配」。
    """
    state = getattr(request.app.state, "sr", None)
    ports = getattr(state, "ports", None)
    if ports is None:
        raise DependencyUnavailableError(
            message="跨模块端口未装配（DB 未就绪或装配失败）",
            reason=ReasonCode.POLICY_MISSING,
        )
    return ports


#: 一次改写最多产出的候选数（与 `03` §2「variants_count」的量级对齐）
MAX_VARIANTS = 5


# ---------------------------------------------------------------------------
# 依赖：从认证上下文取范围
# ---------------------------------------------------------------------------


class Scope:
    """当前请求的已核验范围。**全部来自 ``request.state.auth``。**"""

    __slots__ = (
        "tenant_id",
        "account_id",
        "workspace_id",
        "library_id",
        "capabilities",
    )

    def __init__(
        self,
        tenant_id: str,
        account_id: str,
        workspace_id: str | None,
        library_id: str | None,
        capabilities: frozenset[str],
    ) -> None:
        self.tenant_id = tenant_id
        self.account_id = account_id
        self.workspace_id = workspace_id
        self.library_id = library_id
        self.capabilities = capabilities

    def require(self, cap: str) -> None:
        """能力校验。**读网关注入的 capabilities，不按 UI 推断。**"""
        if cap not in self.capabilities:
            raise ForbiddenError(
                message=f"需要能力 {cap}", reason=ReasonCode.AUTH_SCOPE_MISSING
            )

    def location(self) -> tuple[str, str]:
        """取 ``(workspace_id, library_id)``。

        ``viral_*`` 三表这两列都是 NOT NULL，而是**范围**不是资源标识，
        所以只能来自会话（当前工作空间/素材库），不接受客户端在 body 里指定——
        否则可以把素材写进任意别人的库里。
        """
        if not self.workspace_id or not self.library_id:
            raise ValidationError(
                message="当前会话未选定工作空间/素材库，请先在页头切换",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )
        return self.workspace_id, self.library_id


def current_scope(request: Request) -> Scope:
    """从中间件注入的 auth 上下文构造范围。"""
    auth = getattr(request.state, "auth", None)
    if auth is None:
        raise UnauthenticatedError(message="未登录")
    actor = getattr(auth, "actor", None)
    if actor is None:
        raise UnauthenticatedError(message="会话缺少执行者上下文，请先登录")
    scope = getattr(actor, "scope", None)
    tenant_id = getattr(scope, "tenant_id", None)
    account_id = getattr(actor, "actor_id", None)
    if not tenant_id or not account_id:
        raise UnauthenticatedError(message="会话缺少租户上下文，请先选择租户")
    return Scope(
        tenant_id=str(tenant_id),
        account_id=str(account_id),
        workspace_id=getattr(scope, "workspace_id", None),
        library_id=getattr(scope, "library_id", None),
        capabilities=frozenset(getattr(actor, "capabilities", None) or ()),
    )


# ---------------------------------------------------------------------------
# 请求头工具
# ---------------------------------------------------------------------------


def _revision_header(request: Request) -> int:
    """解析 ``If-Match: "<revision>"``。

    `03` §16：「If-Match 只按有既有目标/父版本的动作要求」——所以只在
    确认/交接这类改动既有资源的动作上取，新建动作不无中生有要 revision。
    """
    raw = request.headers.get("if-match")
    if raw is None:
        raise ValidationError(
            message="缺少 If-Match 头（需携带当前 revision）",
            reason=ReasonCode.REVISION_CONFLICT,
            http_status=428,
        )
    try:
        return int(raw.strip().strip('"'))
    except ValueError as exc:
        raise ValidationError(
            message="If-Match 必须是整数 revision",
            reason=ReasonCode.REVISION_CONFLICT,
        ) from exc


def _idempotency_key(request: Request) -> str | None:
    """读 ``Idempotency-Key``。长度按 `31` §15：随机 ASCII 16~128。"""
    raw = request.headers.get("idempotency-key")
    if raw is None:
        return None
    key = raw.strip()
    if not (16 <= len(key) <= 128):
        raise ValidationError(
            message="Idempotency-Key 长度必须 16~128",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return key


def _require_idempotency_key(request: Request) -> str:
    """`VR-01` 的 ``Idempotency-Key`` **必填**（`31` §1：write 必须带）。

    缺头按语义校验失败返回 422 ``E0001``（与 FastAPI 校验错误同码），
    不像 ``VR-05`` 那样退回派生键——受理入口要能明确区分「重复点击」
    与「两个不同意图」，缺键就重放不了原 run。
    """
    key = _idempotency_key(request)
    if key is None:
        raise ValidationError(
            message="缺少 Idempotency-Key 头（VR-01 必填，16~128 字符）",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    return key


# ---------------------------------------------------------------------------
# 响应模型（**显式白名单**）
# ---------------------------------------------------------------------------


class ViralItemView(BaseModel):
    """`VR-01` / `VR-02`：爆款素材与结构拆解结果。

    **不含 ``rights_declaration`` 原文**——那是合规存证，前端只需要知道
    「声明过没有」（``rights_declared``）。也不含 ``workflow_run_id``：
    内部运行标识对前端没有意义，前端用 ``status`` 表达进度。
    """

    model_config = ConfigDict(extra="forbid")

    viral_id: str
    library_id: str
    business_node_id: str
    import_type: str
    source_url: str | None
    structure: dict[str, Any]
    hooks: list[Any]
    adapted_script: str | None
    status: str
    degrades: list[Any]
    compliance_confirmed: bool
    infringement_risk: bool
    rights_declared: bool
    source_revision: RevisionInt
    source_hash: str | None
    current_version_id: str | None
    error_code: str | None
    deleted_at: datetime | None
    created_at: datetime
    revision: RevisionInt


class ViralItemPage(BaseModel):
    """`VR-06`：素材列表（游标分页，**不用 offset**）。"""

    model_config = ConfigDict(extra="forbid")

    items: list[ViralItemView]
    next_cursor: str | None


class ViralVersionView(BaseModel):
    """`VR-04` / `VR-08`：不可变仿写版本。

    ``source_snapshot`` 是「这一版是用什么输入生成的」的不可变证据
    （`31` §404：其中 ``rewrite_output`` 固定 ``{step_id,object_id,sha256,
    schema_version,variant_key}``），前端据此与原版比较。
    """

    model_config = ConfigDict(extra="forbid")

    version_id: str
    viral_id: str
    version_no: int
    adapted_script: str
    write_style: str
    target_platform: str
    producible: bool
    status: str
    confirmed_by: str | None
    confirmed_at: datetime | None
    model_version_id: str | None
    knowledge_ids: list[str]
    source_snapshot: dict[str, Any]
    created_at: datetime
    revision: RevisionInt


class ViralVersionSummaryView(BaseModel):
    """`VR-07`：版本列表项（**只读，不因列表查询自动新建或确认**）。"""

    model_config = ConfigDict(extra="forbid")

    version_id: str
    version_no: int
    status: str
    write_style: str
    producible: bool
    confirmed_at: datetime | None
    created_at: datetime


class ViralVersionPage(BaseModel):
    """`VR-07`：``next_cursor`` 是本批最后一行的 ``version_no``。"""

    model_config = ConfigDict(extra="forbid")

    items: list[ViralVersionSummaryView]
    next_cursor: int | None


class HandoffView(BaseModel):
    """`VR-05`：爆款→生产交接记录。

    ``production_run_ref`` 不在返回里：那是生产域内部运行标识，
    前端走 ``task_id``（`03` §17：「task_id 是生产域 generate_task 业务标识」）。
    """

    model_config = ConfigDict(extra="forbid")

    vv_id: str
    viral_id: str
    version_id: str | None
    task_id: str | None
    status: str
    error_code: str | None
    created_at: datetime
    revision: RevisionInt


class RewriteAcceptedResponse(BaseModel):
    """`VR-03`：异步受理回执。

    ``request_id`` 只用于日志/排查关联，**不是轮询键**——轮询/订阅用
    ``status_url`` / ``events_url``（服务端给的地址，别自己拼）。
    改写没有 workflow run：``run_id`` 用素材 id，状态取
    ``viral_viral.status``（``adapting`` → ``adapted``）。
    """

    model_config = ConfigDict(extra="forbid")

    viral_id: str
    request_id: str
    status: str
    variants_count: int
    item_url: str
    versions_url: str
    owner_service: str
    run_id: str
    status_url: str
    events_url: str


class HandoffAcceptedResponse(BaseModel):
    """`VR-05`：交接已受理（202 而非 201）。

    生产任务由 production 模块的 ``accept_viral_handoff`` 派生，
    本接口只保证「一个 handoff 意图只建一个生产任务」。
    """

    model_config = ConfigDict(extra="forbid")

    vv_id: str
    viral_id: str
    version_id: str | None
    status: str
    task_id: str | None
    item_url: str
    owner_service: str
    run_id: str
    status_url: str
    events_url: str


class RunAccepted(BaseModel):
    """`VR-01`：导入受理回执（202）。**严格 `RunAccepted`，不含 ``viral_id``**。

    `31` §4/§27 冻结的七个字段（``extra="forbid"``，一个不多一个不少）：
    ``owner_service, run_id, command_id, status_url, events_url, status, revision``。

    首响应刻意不给资源 ID：受理只代表「viral + 分析 run 已落库」，
    资源 ID 经原 run（``aggregate_id``）/``VR-02``/``VR-06`` 取得。
    ``status_url`` / ``events_url`` 由 :func:`run_refs` 生成，前端不自己拼。
    """

    model_config = ConfigDict(extra="forbid")

    owner_service: str
    run_id: str
    command_id: str
    status_url: str
    events_url: str
    status: str
    revision: RevisionInt


class DeleteItemResponse(BaseModel):
    """`VR-09`：软删回执。**返回 ``deleted_at`` 而非 204 空响应。**"""

    model_config = ConfigDict(extra="forbid")

    viral_id: str
    status: str
    deleted_at: datetime
    revision: RevisionInt


# ---------------------------------------------------------------------------
# 请求模型（**没有 tenant_id 字段**）
# ---------------------------------------------------------------------------


class ImportItemRequest(BaseModel):
    """`VR-01`：导入爆款素材（`31:155` 白名单，``extra="forbid"``）。

    | 字段 | 说明 |
    | --- | --- |
    | ``import_type`` | ``url`` / ``file`` / ``text``（``file`` 内部映射 ``object``） |
    | 来源 | ``url`` 必填 ``source_url``；``file`` 必填 ``source_object_id``；``text`` 必填 ``source_text`` |
    | ``rights_declaration`` | **必填**：版权合规第一道门，缺/空 → 400 |
    | ``model_version_id`` | **必填**：当前范围可用的已封版模型（`31` §2） |
    | ``quote`` | **必填**：本次受理的有效报价（服务器校验，不由前端定价） |

    ``business_node_id`` 与 ``compliance_confirmed`` 沿用既有导入语义
    （节点归属 + 用户显式合规确认）；``source_key`` 保留为文件来源的
    去重辅助指纹（同一份文件重复导入回原受理）。
    """

    model_config = ConfigDict(extra="forbid")

    import_type: Literal["url", "file", "text"] = Field(
        description="url / file / text（file 需要 source_object_id）"
    )
    business_node_id: str = Field(min_length=1, max_length=150)
    rights_declaration: dict[str, Any] = Field(
        description="权利声明：自有/已授权/公开内容等，必填"
    )
    model_version_id: str = Field(
        min_length=1,
        max_length=150,
        description="结构拆解使用的已封版模型版本（当前范围可用）",
    )
    quote: dict[str, Any] = Field(
        description="本次受理的有效报价（quote_id/action/cost_points 等）"
    )
    source_url: str | None = Field(default=None, max_length=1024)
    source_key: str | None = Field(default=None, max_length=1024)
    source_text: str | None = None
    source_object_id: str | None = Field(default=None, max_length=150)
    compliance_confirmed: bool = False


class RewriteRequest(BaseModel):
    """`VR-03`：改写请求（**不收 owner/history/结构**，结构由服务端定）。"""

    model_config = ConfigDict(extra="forbid")

    write_style: str = Field(min_length=1, max_length=32)
    target_platform: str = Field(min_length=1, max_length=512)
    variants_count: int = Field(default=1, ge=1, le=MAX_VARIANTS)
    knowledge_ids: list[str] = Field(default_factory=list)
    model_version_id: str | None = Field(default=None, max_length=150)
    input_hash: str = Field(
        min_length=8,
        max_length=128,
        description="客户端对本次改写输入的规范 hash，供幂等与审计",
    )


class ConfirmationRequest(BaseModel):
    """`VR-04`：确认版本进生产输入。

    ``version_hash`` 是「我确认的就是这一版文案」的指纹；
    ``compliance_confirmed`` 必须是显式 ``true``——进生产前的硬门槛。
    """

    model_config = ConfigDict(extra="forbid")

    version_hash: str = Field(min_length=8, max_length=128)
    compliance_confirmed: bool = False


class HandoffRequest(BaseModel):
    """`VR-05`：交接生产。``quote`` 由 production 域校验，本域只透传。"""

    model_config = ConfigDict(extra="forbid")

    quote: dict[str, Any] = Field(description="有效报价，由 production PR-01 校验")
    confirmed: bool = False


# ---------------------------------------------------------------------------
# 内部小工具
# ---------------------------------------------------------------------------


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _json_out(raw: Any) -> Any:
    """MySQL JSON 列可能是 str/bytes/dict，统一成 Python 对象。"""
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


def _hex_of(raw: Any) -> str | None:
    """``BINARY(32)`` 列（``source_hash``）转 hex，前端不处理裸字节。"""
    if raw is None:
        return None
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw).hex()
    return str(raw)


def _item_view(row: dict[str, Any]) -> ViralItemView:
    """仓储行 → 响应模型（**字段白名单**）。"""
    return ViralItemView(
        viral_id=str(row["viral_id"]),
        library_id=str(row["library_id"]),
        business_node_id=str(row.get("business_node_id") or ""),
        import_type=str(row["import_type"]),
        source_url=row.get("source_url") or None,
        structure=_json_out(row.get("structure_json")) or {},
        hooks=_json_out(row.get("hooks")) or [],
        adapted_script=row.get("adapted_script"),
        status=str(row["status"]),
        degrades=_json_out(row.get("degrades")) or [],
        compliance_confirmed=bool(row.get("compliance_confirmed")),
        infringement_risk=bool(row.get("infringement_risk")),
        rights_declared=bool(_json_out(row.get("rights_declaration"))),
        source_revision=int(row.get("source_revision") or 1),
        source_hash=_hex_of(row.get("source_hash")),
        current_version_id=row.get("current_version_id"),
        error_code=row.get("error_code") or None,
        deleted_at=row.get("deleted_at"),
        created_at=row["created_at"],
        revision=int(row["revision"]),
    )


def _encode_cursor(created_at: datetime, row_id: str) -> str:
    """游标 = ``<created_at ISO>|<id>``，与 ``ORDER BY created_at DESC, id DESC`` 配套。"""
    return f"{created_at.isoformat()}|{row_id}"


def _decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        ts, row_id = cursor.rsplit("|", 1)
        return datetime.fromisoformat(ts), row_id
    except Exception as exc:  # noqa: BLE001
        raise ValidationError(
            message="游标格式非法，请重新拉取列表",
            reason=ReasonCode.CURSOR_EXPIRED,
        ) from exc


# ---------------------------------------------------------------------------
# VR-01 导入素材（写，202 严格 RunAccepted + 同 UoW 建 viral/run/Outbox）
# ---------------------------------------------------------------------------

#: 结构拆解 run 的二次预算（与 insight ``start_run`` 同口径：非点数动作给
#: 最小正值而不是伪造大额度；外呼由 ``CAP_VIRAL_ANALYZE`` 端口承担）
_ANALYZE_MAX_STEPS = 20
_ANALYZE_MAX_TOKENS = 1


@router.post("/viral-items", response_model=RunAccepted, status_code=202)
async def import_viral_item(body: ImportItemRequest, request: Request) -> RunAccepted:
    """`VR-01`：受理爆款素材导入，返回 202 严格 `RunAccepted`（**无 ``viral_id``**）。

    ## 同一 UoW 落三件事

    ```
    viral(status=imported, structure=占位)
    + workflow_run(run_type=viral_analyze, command_id="run:<Idempotency-Key>")
    + Outbox(RunStateChanged → sr.run.dispatch.viral，由 WorkflowRunRepository.start 同事务写)
    ```

    之后由 worker 的 ``("viral", "viral_analyze")`` 执行器取文本、
    调既有 ``handle_viral`` 回写结构（双版本守卫）。

    ## 幂等与重复导入

    - 同一 ``Idempotency-Key`` 重放：``find_by_source`` 命中上一次建出的
      viral → 回原 run 的回执（不建第二条素材、不二次建 run/扣费）；
    - 同一来源、新幂等键：同样回原 viral 的 run 回执；历史 201 老记录没有 run
      的，用稳定 command（``run:viral-import:{viral_id}``）补建一次（幂等）；
    - 同键但来源不同：``start`` 幂等命中别人的 run → 409 ``E0010``，不绑错。

    ## 为什么结构是占位

    结构拆解是异步 run 的产出，客户端不能自报结构；表上 ``structure_json``
    是 NOT NULL，所以落显式「未就绪」占位，等 ``mark_structured`` 覆盖。
    不填假结构。

    ## 权限

    `31:155`：``plan_manage``（导入即起分析 run，属付费分析入口）。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("plan_manage")
    workspace_id, library_id = scope.location()
    idem_key = _require_idempotency_key(request)
    if not body.rights_declaration:
        # 版权合规第一道门：明确 400，绝不吞成 500 也绝不默认放行
        raise ValidationError(
            message="缺少 rights_declaration（版权权利声明），不能导入素材",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if not body.quote:
        raise ValidationError(
            message="缺少有效报价（quote），不能受理导入",
            reason=ReasonCode.POLICY_MISSING,
        )
    # 品牌禁用词统一校验（53 §11.1）：文本导入命中品牌禁用词 → 422 E2002
    # brand_rule 是增强校验，端口未装配时跳过（主流程 scope.require 已做能力校验）
    if body.source_text and body.source_text.strip():
        _state = getattr(request.app.state, "sr", None)
        _ports = getattr(_state, "ports", None)
        brand_rule = getattr(_ports, "brand_rule", None) if _ports is not None else None
        if brand_rule is not None:
            await brand_rule.check_banned_words(
                tenant_id=scope.tenant_id,
                library_id=library_id,
                business_node_id=body.business_node_id,
                text=body.source_text,
                field="source_text",
            )
    # 合同 ``import_type=file`` 映射到内部仓储/表的 ``object`` 语义（source_object_id）
    source_type = "object" if body.import_type == "file" else body.import_type
    if body.import_type == "url" and not (
        body.source_url and body.source_url.strip()
    ):
        raise ValidationError(
            message="import_type=url 时 source_url 必填",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if body.import_type == "text" and not (
        body.source_text and body.source_text.strip()
    ):
        raise ValidationError(
            message="import_type=text 时 source_text 必填",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if body.import_type == "file" and not (
        body.source_object_id and body.source_object_id.strip()
    ):
        raise ValidationError(
            message="import_type=file 时 source_object_id 必填",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    repo = ViralRepository()
    runs = WorkflowRunRepository("viral")
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        existing = await repo.find_by_source(
            db,
            tenant_id=scope.tenant_id,
            library_id=library_id,
            source_url=body.source_url,
            source_key=body.source_key,
            source_text=body.source_text,
            source_object_id=body.source_object_id,
        )
        if existing is not None:
            # 重复导入：回原素材的受理回执（不新建第二条、不二次建 run）
            viral_id = str(existing["viral_id"])
            row = await repo.get(db, tenant_id=scope.tenant_id, viral_id=viral_id)
            if row is None:
                raise NotFoundError(message="素材不存在")
            run_id = row.get("workflow_run_id")
            if not run_id:
                # 历史 201 老记录没有 run：稳定 command 补建一次（幂等），仍回 202
                run = await runs.start(
                    db,
                    tenant_id=scope.tenant_id,
                    run_type="viral_analyze",
                    aggregate_type="viral",
                    aggregate_id=viral_id,
                    aggregate_revision=1,
                    command_id=f"run:viral-import:{viral_id}",
                    input_payload={
                        "viral_id": viral_id,
                        "import_type": str(row["import_type"]),
                        "source_revision": int(row["source_revision"]),
                        "model_version_id": body.model_version_id,
                    },
                    max_steps=_ANALYZE_MAX_STEPS,
                    max_tokens=_ANALYZE_MAX_TOKENS,
                    max_cost=Decimal("0"),
                    workspace_id=workspace_id,
                    library_id=library_id,
                    business_node_id=str(row.get("business_node_id") or library_id),
                    scope_snapshot={
                        "tenant_id": scope.tenant_id,
                        "workspace_id": workspace_id,
                        "library_id": library_id,
                    },
                )
                run_id = str(run["run_id"])
                await repo.bind_workflow_run(
                    db,
                    tenant_id=scope.tenant_id,
                    viral_id=viral_id,
                    workflow_run_id=run_id,
                )
            run_row = await runs.get(
                db, tenant_id=scope.tenant_id, run_id=str(run_id)
            )
            if run_row is None:
                raise NotFoundError(message="分析 run 不存在")
            await db.commit()
            return RunAccepted(
                command_id=str(run_row["command_id"]),
                status=str(run_row["status"]),
                revision=int(run_row["revision"]),
                **run_refs("viral", str(run_row["run_id"])),
            )

        created = await repo.import_source(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_id,
            library_id=library_id,
            business_node_id=body.business_node_id,
            import_type=source_type,
            # 结构未就绪的显式占位：status 会停在 imported 直到 run 回写
            structure={"status": "pending_analysis", "schema_version": 1},
            hooks=[],
            rights_declaration=body.rights_declaration,
            source_url=body.source_url,
            source_key=body.source_key,
            source_text=body.source_text,
            source_object_id=body.source_object_id,
            compliance_confirmed=body.compliance_confirmed,
        )
        viral_id = str(created["viral_id"])
        command_id = f"run:{idem_key}"
        run = await runs.start(
            db,
            tenant_id=scope.tenant_id,
            run_type="viral_analyze",
            aggregate_type="viral",
            aggregate_id=viral_id,
            aggregate_revision=1,
            command_id=command_id,
            # 只放标识与来源类型：原文不进队列/Outbox，执行器从本域表读
            input_payload={
                "viral_id": viral_id,
                "import_type": source_type,
                "source_revision": 1,
                "model_version_id": body.model_version_id,
            },
            max_steps=_ANALYZE_MAX_STEPS,
            max_tokens=_ANALYZE_MAX_TOKENS,
            max_cost=Decimal("0"),
            workspace_id=workspace_id,
            library_id=library_id,
            business_node_id=body.business_node_id,
            scope_snapshot={
                "tenant_id": scope.tenant_id,
                "workspace_id": workspace_id,
                "library_id": library_id,
            },
        )
        if not run["created"]:
            # 同幂等键但来源指纹未命中：旧 run 属于别的导入意图，不能绑错，
            # 也不能把新素材留在库里 → E0010 并随 UoW 回滚
            raise IdempotencyKeyReusedError(
                message="Idempotency-Key 已用于其他导入请求",
                reason=ReasonCode.IDEMPOTENCY_KEY_HASH_MISMATCH,
            )
        run_id = str(run["run_id"])
        await repo.bind_workflow_run(
            db,
            tenant_id=scope.tenant_id,
            viral_id=viral_id,
            workflow_run_id=run_id,
        )
        await db.commit()

    return RunAccepted(
        command_id=command_id,
        status=str(run["status"]),
        revision=int(run["revision"]),
        **run_refs("viral", run_id),
    )


# ---------------------------------------------------------------------------
# VR-06 素材列表（读，游标分页）
# ---------------------------------------------------------------------------


@router.get("/viral-items", response_model=ViralItemPage)
async def list_viral_items(
    request: Request,
    import_type: str | None = Query(default=None, max_length=32),
    status: str | None = Query(default=None, max_length=32),
    after_seq: str | None = Query(default=None, max_length=256),
    limit: int = Query(default=50, ge=1, le=200),
) -> ViralItemPage:
    """`VR-06`：历史素材列表。

    游标按 ``(created_at, viral_id)`` 倒序推进，**不用 offset**——
    offset 在导入并发时会重复/漏行。

    ``after_seq`` 是**排序键编码** ``<created_at ISO>|<viral_id>`` 而不是序号：
    素材表没有自增列（PK 是生成的 ``viral_id``），硬用整数截断
    ``created_at`` 会让同一微秒导入的两条静默丢一条。

    **``after_seq`` 对 VR-06 是不透明游标，前端不得解析或构造，只能把
    ``next_cursor`` 原样回传。** 格式属服务端实现细节，后续可能演进
    （例如随 DDL 补上真实序号列）；一旦前端开始拼这个字符串，服务端就改不动了。
    """
    from sqlalchemy import text

    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("content_edit")
    _, library_id = scope.location()
    state = request.app.state.sr

    where = ["tenant_id = :t", "library_id = :lib", "deleted_at IS NULL"]
    params: dict[str, Any] = {
        "t": scope.tenant_id,
        "lib": library_id,
        "lim": limit + 1,
    }
    if import_type:
        where.append("import_type = :itype")
        params["itype"] = import_type
    if status:
        where.append("status = :st")
        params["st"] = status
    if after_seq:
        ca, vid = _decode_cursor(after_seq)
        where.append("(created_at, viral_id) < (:ca, :cv)")
        params["ca"] = ca.replace(tzinfo=None)
        params["cv"] = vid

    sql = (
        "SELECT viral_id, library_id, business_node_id, import_type, source_url,"
        " structure_json, hooks, adapted_script, status, degrades,"
        " compliance_confirmed, infringement_risk, error_code, source_revision,"
        " source_hash, current_version_id, deleted_at, created_at, revision,"
        " rights_declaration"
        "  FROM viral_viral"
        f" WHERE {' AND '.join(where)}"
        " ORDER BY created_at DESC, viral_id DESC LIMIT :lim"
    )
    async with session_scope(state.engine) as db:
        rows = (await db.execute(text(sql), params)).mappings().all()
        await db.commit()

    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = (
        _encode_cursor(page[-1]["created_at"], str(page[-1]["viral_id"]))
        if has_more and page
        else None
    )
    return ViralItemPage(
        items=[_item_view(dict(r)) for r in page], next_cursor=next_cursor
    )


# ---------------------------------------------------------------------------
# VR-02 素材详情（读）
# ---------------------------------------------------------------------------


@router.get("/viral-items/{viral_id}", response_model=ViralItemView)
async def get_viral_item(viral_id: str, request: Request) -> ViralItemView:
    """`VR-02`：结构 / 钩子 / 证据 / 状态。

    **返回的是分析结果，不是搬运授权**——`03` §2 VR-02 原文
    「非直接搬运授权」。真正的使用权仍取决于 ``compliance_confirmed``
    与 VR-04 的确认，前端不能拿这个 200 当「可以发」。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("content_edit")
    _, library_id = scope.location()
    repo = ViralRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        row = await repo.get(db, tenant_id=scope.tenant_id, viral_id=viral_id)
        await db.commit()

    # 跨库/已删一律 404，不泄露存在性
    if row is None or row["library_id"] != library_id or row["deleted_at"]:
        raise NotFoundError(message="素材不存在")
    return _item_view(row)


# ---------------------------------------------------------------------------
# VR-03 改写请求（写，异步受理 202）
# ---------------------------------------------------------------------------


@router.post(
    "/viral-items/{viral_id}/rewrite-requests",
    response_model=RewriteAcceptedResponse,
    status_code=202,
)
async def request_rewrite(
    viral_id: str,
    body: RewriteRequest,
    request: Request,
) -> RewriteAcceptedResponse:
    """`VR-03`：发起受控改写，返回 202 与受理回执。

    ## 为什么是 202 而不是 200

    改写是受控 AI 编排（`invoke_model` 内部命令），耗时不可控。
    202 的语义就是「已受理、未完成」——前端据此轮询 ``VR-02/VR-07``，
    不能把 202 当「已生成好」。

    ## 受理做了什么

    把素材状态推进到 ``adapting``（CAS，防并发覆盖）。真正调用模型、
    落不可变版本由 viral worker 完成——**本卡只做 HTTP 路由层，
    不在这里外呼模型，也不在路由层重新编排 AI**（`03` §4 内部命令边界）。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("content_edit")
    _, library_id = scope.location()
    repo = ViralRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        row = await repo.get(db, tenant_id=scope.tenant_id, viral_id=viral_id)
        if row is None or row["library_id"] != library_id or row["deleted_at"]:
            raise NotFoundError(message="素材不存在")
        if not row.get("compliance_confirmed"):
            # 未确认合规就改写，等于替用户批量生产侵权内容，先拦住
            raise ConflictError(
                message="请先完成素材的合规确认（VR-04）再发起改写",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if row["status"] == "adapting":
            raise ConflictError(
                message="该素材已有改写任务在进行中",
                reason=ReasonCode.CALL_SLOT_OCCUPIED,
            )
        await repo.begin_adapting(
            db,
            tenant_id=scope.tenant_id,
            viral_id=viral_id,
            expected_revision=int(row["revision"]),
            expected_source_revision=int(row["source_revision"]),
        )
        await db.commit()

    return RewriteAcceptedResponse(
        viral_id=viral_id,
        request_id=f"rw_{secrets.token_hex(12)}",
        status="adapting",
        variants_count=body.variants_count,
        item_url=f"/api/v1/viral/viral-items/{viral_id}",
        versions_url=f"/api/v1/viral/viral-items/{viral_id}/versions",
        # 改写没有 workflow run：run_id 用素材 id，观测端点按资源型受理读
        # ``viral_viral.status``（adapting → adapted）。
        **run_refs("viral", viral_id),
    )


# ---------------------------------------------------------------------------
# VR-07 版本列表（读，游标）
# ---------------------------------------------------------------------------


@router.get(
    "/viral-items/{viral_id}/versions", response_model=ViralVersionPage
)
async def list_viral_versions(
    viral_id: str,
    request: Request,
    after_seq: int | None = Query(default=None, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
) -> ViralVersionPage:
    """`VR-07`：同 scope 的多候选 / 历史版本列表。

    **读取不自动新建也不自动确认**（`03` §2 VR-07 原文）。

    游标 ``after_seq`` 就是 ``version_no``（真正的序号，单调递减可用），
    ``next_cursor`` 回本批最后一行的 ``version_no``。
    """
    from sqlalchemy import text

    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("content_edit")
    _, library_id = scope.location()
    repo = ViralRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        # 先确认父素材在本库内且未删——否则等于允许跨库枚举版本
        parent = await repo.get(
            db, tenant_id=scope.tenant_id, viral_id=viral_id
        )
        if (
            parent is None
            or parent["library_id"] != library_id
            or parent["deleted_at"]
        ):
            await db.commit()
            raise NotFoundError(message="素材不存在")

        params: dict[str, Any] = {
            "t": scope.tenant_id,
            "v": viral_id,
            "lim": limit + 1,
        }
        extra = ""
        if after_seq is not None:
            extra = " AND version_no < :avno"
            params["avno"] = int(after_seq)
        rows = (
            await db.execute(
                text(
                    "SELECT version_id, version_no, status, write_style,"
                    " producible, confirmed_at, created_at"
                    "  FROM viral_viral_version"
                    " WHERE tenant_id = :t AND viral_id = :v" + extra +
                    " ORDER BY version_no DESC LIMIT :lim"
                ),
                params,
            )
        ).mappings().all()
        await db.commit()

    has_more = len(rows) > limit
    page = rows[:limit]
    return ViralVersionPage(
        items=[
            ViralVersionSummaryView(
                version_id=str(r["version_id"]),
                version_no=int(r["version_no"]),
                status=str(r["status"]),
                write_style=str(r["write_style"]),
                producible=bool(r["producible"]),
                confirmed_at=r["confirmed_at"],
                created_at=r["created_at"],
            )
            for r in page
        ],
        next_cursor=int(page[-1]["version_no"]) if has_more and page else None,
    )


# ---------------------------------------------------------------------------
# 版本读取小工具
# ---------------------------------------------------------------------------


async def _load_version(
    db, *, tenant_id: str, version_id: str, library_id: str
) -> dict[str, Any]:
    """取版本行并校验它落在当前库——**跨库按不存在处理**。"""
    from sqlalchemy import text

    row = (
        await db.execute(
            text(
                "SELECT version_id, viral_id, library_id, version_no,"
                " adapted_script, write_style, target_platform, knowledge_ids,"
                " producible, status, confirmed_by, confirmed_at,"
                " model_version_id, source_snapshot, created_at, revision"
                "  FROM viral_viral_version"
                " WHERE tenant_id = :t AND version_id = :v"
            ),
            {"t": tenant_id, "v": version_id},
        )
    ).mappings().first()
    if row is None or str(row["library_id"]) != library_id:
        raise NotFoundError(message="版本不存在")
    d = dict(row)
    d["knowledge_ids"] = _json_out(d.get("knowledge_ids")) or []
    d["source_snapshot"] = _json_out(d.get("source_snapshot")) or {}
    return d


def _version_view(row: dict[str, Any]) -> ViralVersionView:
    return ViralVersionView(
        version_id=str(row["version_id"]),
        viral_id=str(row["viral_id"]),
        version_no=int(row["version_no"]),
        adapted_script=str(row["adapted_script"]),
        write_style=str(row["write_style"]),
        target_platform=str(row["target_platform"]),
        producible=bool(row["producible"]),
        status=str(row["status"]),
        confirmed_by=row.get("confirmed_by"),
        confirmed_at=row.get("confirmed_at"),
        model_version_id=row.get("model_version_id"),
        knowledge_ids=[str(k) for k in row.get("knowledge_ids") or []],
        source_snapshot=row.get("source_snapshot") or {},
        created_at=row["created_at"],
        revision=int(row["revision"]),
    )


# ---------------------------------------------------------------------------
# VR-08 版本详情（读）
# ---------------------------------------------------------------------------


@router.get(
    "/viral-versions/{version_id}", response_model=ViralVersionView
)
async def get_viral_version(version_id: str, request: Request) -> ViralVersionView:
    """`VR-08`：不可变仿写版本 + ScriptV1 安全结果的证据引用。

    `31` §404：``source_snapshot.rewrite_output`` 是固定
    ``{step_id,object_id,sha256,schema_version,variant_key}`` 的不可变证据，
    这里原样返回供前端做「与原版比较」，服务端不改写它。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("content_edit")
    _, library_id = scope.location()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        row = await _load_version(
            db, tenant_id=scope.tenant_id, version_id=version_id,
            library_id=library_id,
        )
        await db.commit()
    return _version_view(row)


# ---------------------------------------------------------------------------
# VR-04 版本确认（写，硬门槛 + 幂等）
# ---------------------------------------------------------------------------


@router.post(
    "/viral-versions/{version_id}/confirmations",
    response_model=ViralVersionView,
    status_code=200,
)
async def confirm_viral_version(
    version_id: str,
    body: ConfirmationRequest,
    request: Request,
) -> ViralVersionView:
    """`VR-04`：确认版本，固定生产输入。

    ## 三个硬检查（顺序不能换）

    ```
    1. version_hash 必须等于当前文案的指纹  → 否则 409（你确认的不是这一版）
    2. compliance_confirmed 必须显式为 true → 否则 400（版权硬门槛）
    3. 父素材的 compliance_confirmed 落库    → CAS 幂等
    ```

    ## 为什么合规确认放在本接口里

    `03` §2 VR-04 的行为原文就是「合规/授权检查，固定生产输入」——
    合规确认不是一个可以跳过的旁路，而是确认动作的组成部分。
    仓储 ``confirm_compliance`` 用 ``WHERE compliance_confirmed = 0`` 做 CAS，
    已确认过再调用会冲突，所以**先判后调**，重复提交返回当前状态（幂等）。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("content_edit")
    _, library_id = scope.location()
    item_repo = ViralRepository()
    version_repo = ViralVersionRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        ver = await _load_version(
            db, tenant_id=scope.tenant_id, version_id=version_id,
            library_id=library_id,
        )
        _assert_hash(ver["adapted_script"], body.version_hash)

        # 幂等命中：同一版本已确认过，直接回当前状态（不重复推进 CAS）
        if ver["status"] == "confirmed":
            await db.commit()
            return _version_view(ver)
        if ver["status"] != "draft":
            raise ConflictError(
                message=f"版本状态为 {ver['status']}，不可确认",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not body.compliance_confirmed:
            raise ValidationError(
                message="必须显式确认版权合规（compliance_confirmed=true）才能确认版本",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        item = await item_repo.get(
            db, tenant_id=scope.tenant_id, viral_id=str(ver["viral_id"])
        )
        if item is None:
            raise NotFoundError(message="素材不存在")

        if not item.get("compliance_confirmed"):
            await item_repo.confirm_compliance(
                db,
                tenant_id=scope.tenant_id,
                viral_id=str(ver["viral_id"]),
                expected_revision=int(item["revision"]),
            )
            item["revision"] = int(item["revision"]) + 1

        await version_repo.confirm(
            db,
            tenant_id=scope.tenant_id,
            version_id=version_id,
            confirmed_by=scope.account_id,
            expected_revision=int(ver["revision"]),
        )
        # 当前版本指针后置：先确认版本再移指针，避免指针指向未确认版本
        await item_repo.set_current_version(
            db,
            tenant_id=scope.tenant_id,
            viral_id=str(ver["viral_id"]),
            version_id=version_id,
            expected_revision=int(item["revision"]),
        )
        fresh = await _load_version(
            db, tenant_id=scope.tenant_id, version_id=version_id,
            library_id=library_id,
        )
        await db.commit()
    return _version_view(fresh)


def _assert_hash(adapted_script: str, version_hash: str) -> None:
    """校验「确认的就是这一版」。

    允许前缀匹配：客户端可能只回传前 8/32 位；但**不允许**长度不足
    或不等——那意味着文案在确认过程中被改过。
    """
    actual = _sha256_hex(adapted_script)
    if not actual.startswith(version_hash.lower()):
        raise ConflictError(
            message="version_hash 与当前版本内容不一致，请刷新后重新确认",
            reason=ReasonCode.REVISION_CONFLICT,
        )


# ---------------------------------------------------------------------------
# VR-05 交接生产（写，幂等 + 硬门槛）
# ---------------------------------------------------------------------------


@router.post(
    "/viral-versions/{version_id}/production-handoffs",
    response_model=HandoffAcceptedResponse,
    status_code=202,
)
async def handoff_to_production(
    version_id: str,
    body: HandoffRequest,
    request: Request,
) -> HandoffAcceptedResponse:
    """`VR-05`：「一个 handoff 意图只建一个生产任务」。

    ## 幂等键从哪来

    `03` §2 VR-05 输入要点写明「幂等键」。优先用 ``Idempotency-Key`` 头，
    没给就退回 ``If-Match`` 同级的 ``version_id`` + revision 派生——
    **不生成随机键**：随机键等于没有幂等，连点就会建两个生产任务。

    ## 硬门槛

    只有 ``status='confirmed'`` 的版本能交接，且父素材必须已确认合规。
    这两条都在仓储之外再查一次：客户端可能绕过 VR-04 直接打本接口。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("content_edit")
    workspace_id, library_id = scope.location()
    if not body.confirmed:
        raise ValidationError(
            message="外发/生产需用户显式确认（confirmed=true）",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    if not body.quote:
        raise ValidationError(
            message="缺少有效报价（quote），不能创建生产任务",
            reason=ReasonCode.POLICY_MISSING,
        )

    key = _idempotency_key(request)
    if key is None:
        # 没给头就用「版本 + 版本行 revision」派生稳定键：
        # 连点两次拿到同一个键，仓储 uk(tenant, handoff_command_id) 拦住第二条。
        # **不能用随机键**——随机键等于没有幂等。
        key = f"viral-handoff:{version_id}"
    item_repo = ViralRepository()
    video_repo = ViralVideoRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        ver = await _load_version(
            db, tenant_id=scope.tenant_id, version_id=version_id,
            library_id=library_id,
        )
        if ver["status"] != "confirmed":
            raise ConflictError(
                message=f"版本状态为 {ver['status']}，需先 VR-04 确认",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        item = await item_repo.get(
            db, tenant_id=scope.tenant_id, viral_id=str(ver["viral_id"])
        )
        if item is None:
            raise NotFoundError(message="素材不存在")
        if not item.get("compliance_confirmed"):
            raise ConflictError(
                message="素材未确认合规，不能交接生产",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        await db.commit()

    # ---- 交接必须真的建生产任务（`03` §4 production.accept_viral_handoff）----
    #
    # 旧实现只往 ``viral_viral_video`` 插一行：``task_id`` 恒为 ``None``，
    # ``status_url`` 拿 ``vv_id`` 冒充 run——用户点「交接生产」拿到一个
    # 永远 ``running`` 的死链。现在经 **typed port** 让 production 在它自己
    # 的 UoW 里建 run + 任务并冻结点数，两个真实 ID 一起回填到交接记录。
    handoff = await ports_of(request).viral_handoff.accept_viral_handoff(
        tenant_id=scope.tenant_id,
        workspace_id=workspace_id,
        library_id=library_id,
        business_node_id=str(item.get("business_node_id") or library_id),
        viral_id=str(ver["viral_id"]),
        version_id=version_id,
        # VR-04 确认时的「同一版」指纹：由 adapted_script 重算（表里没有 hash 列）
        version_hash=_sha256_hex(str(ver.get("adapted_script") or "")),
        source_revision=int(item["source_revision"]),
        quote=parse_handoff_quote(body.quote),
        command_id=key,
        confirmed=body.confirmed,
    )

    async with session_scope(state.engine) as db:
        created = await video_repo.handoff(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=workspace_id,
            library_id=library_id,
            viral_id=str(ver["viral_id"]),
            business_node_id=str(item.get("business_node_id") or ""),
            handoff_command_id=key,
            source_revision=int(item["source_revision"]),
            version_id=version_id,
            # 两个真实 ID：任务标识 + 生产域 run（status_url 指向后者）
            task_id=handoff.task_id,
            production_run_ref=handoff.run_id,
        )
        await db.commit()

    return HandoffAcceptedResponse(
        vv_id=str(created["vv_id"]),
        viral_id=str(ver["viral_id"]),
        version_id=version_id,
        # 生产域任务状态（``generating``），不是把 ``vv`` 的占位 ``running`` 当进度
        status=str(handoff.status),
        task_id=handoff.task_id,
        item_url=f"/api/v1/viral/viral-items/{ver['viral_id']}",
        # 交接记录（viral_viral_video）仍是幂等真值；**但状态地址指生产 run**
        **run_refs("production", handoff.run_id),
    )


# ---------------------------------------------------------------------------
# VR-09 软删（写）
# ---------------------------------------------------------------------------


@router.delete("/viral-items/{viral_id}", response_model=DeleteItemResponse)
async def delete_viral_item(
    viral_id: str, request: Request
) -> DeleteItemResponse:
    """`VR-09`：软删素材。**返回 200 带 ``deleted_at``，不是 204。**

    204 不能带 body，前端就要再发一次 GET 才知道删没删成。
    物理清理交给归档任务——素材可能被生产引用，立即物理删会打断在跑的任务。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("content_edit")
    _, library_id = scope.location()
    revision = _revision_header(request)
    repo = ViralRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        row = await repo.get(db, tenant_id=scope.tenant_id, viral_id=viral_id)
        if row is None or row["library_id"] != library_id:
            raise NotFoundError(message="素材不存在")
        if row["deleted_at"]:
            # 已删：幂等返回原删除时间，不报 404（重试不该看到不同结果）
            await db.commit()
            return DeleteItemResponse(
                viral_id=viral_id,
                status=str(row["status"]),
                deleted_at=row["deleted_at"],
                revision=int(row["revision"]),
            )
        await repo.soft_delete(
            db, tenant_id=scope.tenant_id, viral_id=viral_id,
            expected_revision=revision,
        )
        fresh = await repo.get(
            db, tenant_id=scope.tenant_id, viral_id=viral_id
        )
        await db.commit()

    if fresh is None or fresh["deleted_at"] is None:
        raise ConflictError(
            message="删除未生效，请刷新后重试",
            reason=ReasonCode.REVISION_CONFLICT,
        )
    return DeleteItemResponse(
        viral_id=viral_id,
        status=str(fresh["status"]),
        deleted_at=fresh["deleted_at"],
        revision=int(fresh["revision"]),
    )
