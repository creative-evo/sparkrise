"""内容项 / 脚本修订 / 确认 / 回退 / 日历批量（`PL-03`~`PL-06` / `PL-09` / `PL-10`）。

| ID | 方法/路径 | 实现 |
| --- | --- | --- |
| PL-03 | ``GET/PATCH /api/v1/plan/content-items/{content_id}`` | ✅ |
| PL-04 | ``GET/POST /content-items/{content_id}/script-revisions`` | ✅ 201 |
| PL-05 | ``POST /content-items/{content_id}/confirmations`` | ✅ |
| PL-06 | ``POST /content-items/{content_id}/reversion-requests`` | ✅ 202 |
| PL-09 | ``GET/POST /content-items`` | ✅ 201 |
| PL-10 | ``POST /content-item-batches`` | ✅ |

## 确认三件套是这一片的中心

``current_script_revision_id``（当前）/ ``confirmed_script_revision_id``（已确认）/
``confirmed_hash``（确认时指纹）+ ``requires_reconfirmation``。

**为什么不能省**：用户确认 A 版后剧本被改成 B 版，若只留 ``confirmed_*``，
系统会拿旧确认去生产 B 版内容 —— 产出与用户预期不符，是最严重的业务事故。
所以改动剧本一律走 `PL-04`（新版本 + 指针后置 + 按指纹差异置重新确认位）。

## 回退（`PL-06`）为什么不复用旧批准

回退是「把当前内容退回到已确认那一版」，但**它本身是一次新的内容变更**：
退回后用户并没有看过这一版的新排期/新上下文，旧批准不能顺延。
所以回退会新建一个 draft 修订，并把 ``requires_reconfirmation`` 置 1。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from sparkrise.common.auth.capabilities import Capability
from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    RevisionMismatchError,
    ValidationError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.common.contracts.run_refs import run_refs
from sparkrise.common.db import session_scope, to_db_naive
from sparkrise.modules.plan.api.routes.shared import (
    Page,
    after_clause_on,
    as_int,
    content_fingerprint,
    current_scope,
    decode_cursor,
    engine_of,
    filter_fingerprint,
    guard_idem,
    idem_begin,
    idem_commit,
    idempotency_key,
    if_match_revision,
    page_of,
)
from sparkrise.modules.plan.infrastructure.persistence.repositories import (
    CONTENT_ITEM_STATUS,
    ContentItemRepository,
    ScriptRevisionRepository,
)

router = APIRouter(prefix="/api/v1/plan", tags=["plan"])

#: `PL-10`：同一 plan 单批同类操作上限（`03`：「最多100项全成全败」）
BATCH_LIMIT = 100

#: 内容项类型白名单（DDL：``content_type`` 是受控枚举）
CONTENT_TYPES: frozenset[str] = frozenset(
    {"video", "image", "article", "audio", "live", "other"}
)


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------


class ContentItemView(BaseModel):
    """`PL-03`：内容项白名单。

    带 ``requires_reconfirmation`` 而不带内部指纹原文——
    前端只需知道「要不要重新确认」，指纹留在服务端比对。
    """

    model_config = ConfigDict(extra="forbid")

    content_id: str
    plan_id: str
    schedule_date: date
    content_type: str
    title: str | None
    status: str
    current_script_revision_id: str | None
    confirmed_script_revision_id: str | None
    requires_reconfirmation: bool
    revision: RevisionInt
    updated_at: datetime


class UpdateContentItemRequest(BaseModel):
    """`PL-03` PATCH：排期/类型（日历同页交互）。"""

    model_config = ConfigDict(extra="forbid")

    schedule_date: date | None = None
    content_type: str | None = Field(default=None, max_length=32)
    title: str | None = Field(default=None, max_length=255)


class RevisionSummary(BaseModel):
    """`PL-04` GET：已授权修订列表（**不含正文**，正文走 `PL-07`）。"""

    model_config = ConfigDict(extra="forbid")

    script_revision_id: str
    version_no: int
    title: str
    status: str
    confirmed_by: str | None
    confirmed_at: datetime | None
    created_at: datetime


class CreateRevisionRequest(BaseModel):
    """`PL-04` POST：新增修订（脚本/分镜/来源 hash）。

    ``source_hash`` 是**上游来源**（如 AI 生成稿）的指纹，落 ``input_hash``；
    它回答「这一版是用什么输入生成的」，与``confirmed_hash``（内容指纹）不同。
    """

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=512)
    script: str = Field(min_length=1)
    storyboard: list[Any] | dict[str, Any] | None = None
    bgm_suggestion: str | None = Field(default=None, max_length=1024)
    cover_suggestion: str | None = Field(default=None, max_length=1024)
    source_service: str | None = Field(default=None, max_length=64)
    source_version_id: str | None = Field(default=None, max_length=150)
    source_hash: str | None = Field(default=None, max_length=128)
    input_payload: dict[str, Any] = Field(default_factory=dict)
    command_id: str | None = Field(default=None, max_length=150)


class RevisionCreated(BaseModel):
    """`PL-04` POST 结果。**确认前不可生产**——所以带 ``requires_reconfirmation``。

    ``content_hash`` 是新建这一版的**内容指纹**：前端拿到就能直接确认
    （``PL-05``），不必「新建 → 再 GET `PL-07` → 才能确认」。
    它必须原样回传，不要自己算——Python ``json.dumps`` 与 JS
    ``JSON.stringify`` 在浮点上不一致（``1.0`` vs ``1``）。
    """

    model_config = ConfigDict(extra="forbid")

    content_id: str
    script_revision_id: str
    version_no: int
    status: str
    requires_reconfirmation: bool
    note: str
    #: 新建这一版的**内容指纹**（``sha256(json({title, script, storyboard}))``
    #: 的 hex）。前端把它写进修订历史的 hash 前缀，**必须原样回传**给 `PL-05`
    #: 确认，不要自己算。
    #:
    #: **必须使用本字段，不要在前端复刻 `script_fingerprint`。**
    #:
    #: 它依赖 Python ``json.dumps`` 的浮点表示与键序，**跨语言无法保证逐字节一致**：
    #: ``3.0`` → Python ``"3.0"`` / JS ``"3"``；``1e16`` → ``"1e+16"`` /
    #: ``"10000000000000000"``；``1e-7`` → ``"1e-07"`` / ``"1e-7"``（均已实测分叉）。
    #:
    #: 前端复刻出来的指纹会让**合法内容被 409 拒确认**——这比「多一次传输」
    #: 严重得多。这是契约缺口，不是性能优化点。
    content_hash: str


class ConfirmationRequest(BaseModel):
    """`PL-05`：确认具体版本（``script_revision_id`` + ``input_hash``）。"""

    model_config = ConfigDict(extra="forbid")

    script_revision_id: str = Field(min_length=1, max_length=150)
    input_hash: str | None = Field(default=None, max_length=128)


class ConfirmationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content_id: str
    script_revision_id: str
    confirmed_hash: str
    requires_reconfirmation: bool
    status: str


class ReversionRequest(BaseModel):
    """`PL-06`：回退到已确认版本（前一版内容作为**新草稿**写入）。"""

    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=512)
    command_id: str | None = Field(default=None, max_length=150)


class ReversionAccepted(BaseModel):
    """`PL-06` 回退已受理（202）。

    回退**同步**写出一行新修订（不可变版本），所以这里没有 workflow run 可查；
    ``run_id`` 用新修订 id，``status_url`` 指向同一套 run 观测端点，
    由它按资源型受理读修订状态——前端仍然只有一个轮询/订阅形状。
    """

    model_config = ConfigDict(extra="forbid")

    content_id: str
    script_revision_id: str
    requires_reconfirmation: bool
    accepted: bool
    note: str
    owner_service: str
    run_id: str
    status_url: str
    events_url: str


class CreateContentItemRequest(BaseModel):
    """`PL-09` POST：手动新增（**创建 draft，不伪造确认/不触发生成**）。"""

    model_config = ConfigDict(extra="forbid")

    plan_id: str = Field(min_length=1, max_length=150)
    schedule_date: date
    content_type: str = Field(default="other", max_length=32)
    title: str | None = Field(default=None, max_length=255)
    command_id: str | None = Field(default=None, max_length=150)


class BatchOperation(BaseModel):
    """`PL-10` 单个操作。

    ``revision`` 用于 reschedule/delete：带上是「我改的是这一版」的显式声明。
    """

    model_config = ConfigDict(extra="forbid")

    op: str = Field(pattern="^(create|reschedule|delete)$")
    content_id: str | None = Field(default=None, max_length=150)
    revision: RevisionInt | None = Field(default=None, ge=1)
    schedule_date: date | None = None
    content_type: str | None = Field(default=None, max_length=32)
    title: str | None = Field(default=None, max_length=255)


class ContentItemBatchRequest(BaseModel):
    """`PL-10`：同一 plan 的批量操作（**全成全败**）。"""

    model_config = ConfigDict(extra="forbid")

    plan_id: str = Field(min_length=1, max_length=150)
    expected_revision: RevisionInt = Field(ge=1)
    operations: list[BatchOperation] = Field(min_length=1, max_length=BATCH_LIMIT)
    command_id: str | None = Field(default=None, max_length=150)


class BatchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_id: str
    applied: int
    created: list[str]
    rescheduled: list[str]
    deleted: list[str]


# ---------------------------------------------------------------------------
# PL-09 内容项列表 / 新增
# ---------------------------------------------------------------------------


@router.get("/content-items", response_model=Page[ContentItemView])
async def list_content_items(
    request: Request,
    plan_id: str = Query(min_length=1, max_length=150),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None, max_length=512),
) -> Page[ContentItemView]:
    """`PL-09` GET：月/周日历查询（按 ``schedule_date`` 区间，`31:209`）。

    仓储的 ``list_by_plan`` 没有日期区间参数，日历页每次都要拉全量再
    前端过滤——数据量一大就拖慢首屏。这里按区间查（``deleted_at`` 过滤掉
    软删条目），**不返回脚本正文**。

    ## 排序键为什么是 ``schedule_date`` 而不是 ``created_at``

    `31` §1 的默认排序是 ``created_at DESC+主键 DESC``，但本端点注册的排序
    是**日历语义**：条目必须按排期日从早到晚排列，改成创建时间会让月视图
    的日子乱序。排序键仍然**稳定**（``schedule_date ASC, content_id ASC``），
    游标绑定的就是这个排序 + 主键消歧——稳定排序才是游标分页的前提。

    ## 区间也会重置游标

    换 ``date_from``/``date_to``/``plan_id`` 后旧游标的位置毫无意义，
    所以过滤指纹里带上了它们（`31` §1「变过滤重置 cursor」）。
    """
    scope = current_scope(request)
    scope.require(Capability.PLAN_MANAGE)
    if date_from and date_to and date_to < date_from:
        raise ValidationError(
            message="date_to 不能早于 date_from", reason=ReasonCode.VALIDATION_FAILED
        )

    filters = filter_fingerprint(
        "content-items", scope.tenant_id, plan_id, date_from, date_to
    )
    pos = decode_cursor(cursor, filters=filters)
    after = None if pos is None else (date.fromisoformat(pos[0]), pos[1])

    where = "tenant_id = :t AND plan_id = :pid AND deleted_at IS NULL"
    params: dict[str, Any] = {"t": scope.tenant_id, "pid": plan_id, "lim": limit + 1}
    if date_from is not None:
        where += " AND schedule_date >= :df"
        params["df"] = date_from
    if date_to is not None:
        where += " AND schedule_date <= :dt"
        params["dt"] = date_to
    keyset, after_params = after_clause_on(
        "schedule_date", after, id_col="content_id"
    )
    params.update(after_params)

    async with session_scope(engine_of(request)) as db:
        rows = (
            await db.execute(
                text(
                    "SELECT content_id, plan_id, schedule_date, content_type, title,"
                    " status, current_script_revision_id,"
                    " confirmed_script_revision_id, requires_reconfirmation,"
                    " revision, updated_at"
                    f"  FROM plan_content_item WHERE {where}{keyset}"
                    " ORDER BY schedule_date, content_id LIMIT :lim"
                ),
                params,
            )
        ).mappings().all()
        await db.commit()

    items, next_cursor = page_of(
        [dict(r) for r in rows],
        limit=limit,
        filters=filters,
        key=lambda r: (_as_date(r["schedule_date"]), r["content_id"]),
    )
    return Page[ContentItemView](
        items=[_content_view(r) for r in items], next_cursor=next_cursor
    )


def _as_date(value: Any) -> date:
    """``schedule_date`` 列可能是 ``date`` 或驱动返回的 ``YYYY-MM-DD`` 串。"""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


@router.post("/content-items", response_model=ContentItemView, status_code=201)
async def create_content_item(
    body: CreateContentItemRequest, request: Request, response: Response
) -> ContentItemView:
    """`PL-09` POST：手动新增条目（draft）。

    `03` 原文「创建draft，不伪造确认或模型生成」：
    这里只插 ``plan_content_item``，**不写** ``confirmed_*``、
    **不发** Outbox 事件、**不建** run —— 新增条目本身不该触发付费生成。
    """
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    key = idempotency_key(request, body.command_id)
    _check_content_type(body.content_type)

    repo = ContentItemRepository()
    async with session_scope(engine_of(request)) as db:
        plan = (
            await db.execute(
                text(
                    "SELECT plan_id, workspace_id, library_id, business_node_id"
                    "  FROM plan_plan"
                    " WHERE tenant_id = :t AND plan_id = :pid AND deleted_at IS NULL"
                    " LIMIT 1"
                ),
                {"t": scope.tenant_id, "pid": body.plan_id},
            )
        ).mappings().first()
        if plan is None:
            # 跨租户/不存在都 404，不泄露存在性
            raise NotFoundError(message="计划不存在")

        idem = await idem_begin(
            db, operation="plan.content_item.create", key=key,
            payload=body.model_dump(mode="json"), scope=scope,
        )
        guard_idem(idem)
        if idem["state"] == "replay":
            await db.commit()
            response.status_code = 200
            return ContentItemView(**idem["response"])

        created = await repo.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=str(plan["workspace_id"]),
            library_id=str(plan["library_id"]),
            business_node_id=str(plan["business_node_id"]),
            plan_id=body.plan_id,
            schedule_date=body.schedule_date,
            content_type=body.content_type,
            title=body.title,
        )
        row = await repo.get(db, tenant_id=scope.tenant_id, content_id=created["content_id"])
        if row is None:
            raise NotFoundError(message="内容项创建后读不到")
        view = _content_view(row)
        await idem_commit(db, idem, http_status=201, response=view.model_dump(mode="json"))
        await db.commit()
    return view


# ---------------------------------------------------------------------------
# PL-03 内容项详情 / 改排期
# ---------------------------------------------------------------------------


@router.get("/content-items/{content_id}", response_model=ContentItemView)
async def get_content_item(content_id: str, request: Request) -> ContentItemView:
    """`PL-03` GET。跨租户 404（不 403，避免暴露存在性）。"""
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    repo = ContentItemRepository()
    async with session_scope(engine_of(request)) as db:
        row = await repo.get(db, tenant_id=scope.tenant_id, content_id=content_id)
        await db.commit()
    if row is None or row["deleted_at"] is not None:
        raise NotFoundError(message="内容项不存在")
    return _content_view(row)


@router.patch("/content-items/{content_id}", response_model=ContentItemView)
async def update_content_item(
    content_id: str, body: UpdateContentItemRequest, request: Request
) -> ContentItemView:
    """`PL-03` PATCH：改排期/类型/标题（``If-Match`` 必带）。

    ## 为什么改排期也要 CAS

    日历页两个人同时拖动同一条：没有 ``If-Match`` 就会「A 拖到周三、
    B 拖到周五」互相覆盖，还都以为自己成功。CAS 让后拖的人收到 409。

    ## 改排期不该动确认状态

    排期变了但剧本没变 —— ``confirmed_*`` 保持。`03`：「主脚本内容由修订表维护」。
    """
    scope = current_scope(request)
    scope.require(Capability.PLAN_MANAGE)
    expected = if_match_revision(request)
    if body.content_type is not None:
        _check_content_type(body.content_type)

    sets: list[str] = []
    params: dict[str, Any] = {
        "t": scope.tenant_id,
        "cid": content_id,
        "rev": expected,
        "now": _now(),
    }
    given = body.model_dump(exclude_unset=True)
    for col in ("schedule_date", "content_type", "title"):
        if col in given:
            sets.append(f"{col} = :{col}")
            params[col] = given[col]
    if not sets:
        raise ValidationError(
            message="没有要修改的字段", reason=ReasonCode.VALIDATION_FAILED
        )

    repo = ContentItemRepository()
    async with session_scope(engine_of(request)) as db:
        result = await db.execute(
            text(
                "UPDATE plan_content_item"
                f"   SET {', '.join(sets)}, updated_at = :now, revision = revision + 1"
                " WHERE tenant_id = :t AND content_id = :cid"
                "   AND revision = :rev AND deleted_at IS NULL"
            ),
            params,
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="内容项已被修改或不存在，请刷新后重试",
                reason=ReasonCode.REVISION_CONFLICT,
            )
        row = await repo.get(db, tenant_id=scope.tenant_id, content_id=content_id)
        await db.commit()
    if row is None:
        raise NotFoundError(message="内容项不存在")
    return _content_view(row)


# ---------------------------------------------------------------------------
# PL-04 剧本修订列表 / 新增
# ---------------------------------------------------------------------------


@router.get(
    "/content-items/{content_id}/script-revisions",
    response_model=Page[RevisionSummary],
)
async def list_script_revisions(
    content_id: str,
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None, max_length=512),
) -> Page[RevisionSummary]:
    """`PL-04` GET：已授权修订列表（**新到旧**、分页）。

    ## 为什么返回 ``Page`` 而不是裸数组

    `31:121` 明文 ``Page<ScriptRevisionView> / 200``。旧实现连 ``limit``
    参数都没有：修订单越多，单次响应越大，最终会撞响应字节硬界，
    而客户端**没有任何办法**只取最近几版。

    ## 排序键为什么是 ``version_no`` 而不是 ``created_at``

    `31` §1 的默认排序是 ``created_at DESC + 主键 DESC``，但修订历史的注册
    语义是**版本序**：用户看的是 v5 → v4 → v3。版本号是同一内容项内递增的
    业务序号，补录/回退时创建时间可能与版本序不一致，按创建时间排会让历史
    错位（同 `PL-09` 保留 ``schedule_date`` 的先例）。排序仍然稳定
    （``version_no DESC, script_revision_id DESC``），游标绑的就是它。

    ## 游标绑 ``content_id``

    `31` §1「变过滤重置 cursor」：换个内容项还拿旧游标，会从上一项的版本号
    继续翻，静默错页。指纹不符直接 422 让前端重取第一页。
    """
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    items = ContentItemRepository()
    revisions = ScriptRevisionRepository()

    filters = filter_fingerprint(
        "script-revisions", scope.tenant_id, content_id
    )
    pos = decode_cursor(cursor, filters=filters)
    after = None if pos is None else (int(pos[0]), pos[1])

    async with session_scope(engine_of(request)) as db:
        item = await items.get(db, tenant_id=scope.tenant_id, content_id=content_id)
        if item is None or item["deleted_at"] is not None:
            raise NotFoundError(message="内容项不存在")
        rows = await revisions.list_for_content(
            db,
            tenant_id=scope.tenant_id,
            content_id=content_id,
            limit=limit + 1,
            after=after,
        )
        await db.commit()

    page, next_cursor = page_of(
        rows,
        limit=limit,
        filters=filters,
        # 排序键必须与 SQL 的 ORDER BY 一致，否则游标位置对不上
        key=lambda r: (as_int(r["version_no"], 1), r["script_revision_id"]),
    )
    return Page[RevisionSummary](
        items=[
            RevisionSummary(
                script_revision_id=str(r["script_revision_id"]),
                version_no=as_int(r["version_no"], 1),
                title=str(r["title"]),
                status=str(r["status"]),
                confirmed_by=r["confirmed_by"],
                confirmed_at=r["confirmed_at"],
                created_at=r["created_at"],
            )
            for r in page
        ],
        next_cursor=next_cursor,
    )


@router.post(
    "/content-items/{content_id}/script-revisions",
    response_model=RevisionCreated,
    status_code=201,
)
async def create_script_revision(
    content_id: str, body: CreateRevisionRequest, request: Request
) -> RevisionCreated:
    """`PL-04` POST：新增修订并**把指针切到新版本**。

    ## 顺序：先建修订，再切指针（循环外键）

    ``plan_content_item.current_script_revision_id`` 与
    ``plan_script_revision`` 互相引用，所以只能「建内容项时指针 NULL →
    建修订 → 回填指针」（仓储注释里的 1451/1452 就是顺序写错的报错）。

    ## ``If-Match`` 就是幂等闸门

    切指针是 CAS：同一次提交重放时，内容项的 ``revision`` 已被推进，
    第二次必然 409 —— **不会悄悄多建一个 v3 修订**。所以这里不再叠
    请求级幂等表（有天然的版本闸门，够了）。
    """
    scope = current_scope(request)
    scope.require(Capability.PLAN_MANAGE)
    expected = if_match_revision(request)

    items = ContentItemRepository()
    revisions = ScriptRevisionRepository()
    async with session_scope(engine_of(request)) as db:
        item = await items.get(db, tenant_id=scope.tenant_id, content_id=content_id)
        if item is None or item["deleted_at"] is not None:
            raise NotFoundError(message="内容项不存在")

        payload = dict(body.input_payload or {})
        if body.source_hash:
            payload["source_hash"] = body.source_hash
        # 内容指纹只算一次：既用于切指针判定，也回传给前端确认用
        fingerprint = content_fingerprint(body.title, body.script, body.storyboard)
        created = await revisions.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=str(item["workspace_id"]),
            library_id=str(item["library_id"]),
            business_node_id=str(item["business_node_id"]),
            content_id=content_id,
            title=body.title,
            script=body.script,
            storyboard=body.storyboard,
            bgm_suggestion=body.bgm_suggestion,
            cover_suggestion=body.cover_suggestion,
            input_payload=payload,
            source_service=body.source_service,
            source_version_id=body.source_version_id,
        )
        switched = await items.set_current_script(
            db,
            tenant_id=scope.tenant_id,
            content_id=content_id,
            script_revision_id=created["script_revision_id"],
            expected_revision=expected,
            # 传入新内容指纹：已确认过的内容项据此判断要不要重新确认
            new_content_fingerprint=fingerprint,
        )
        await db.commit()

    return RevisionCreated(
        content_id=content_id,
        script_revision_id=str(created["script_revision_id"]),
        version_no=as_int(created["version_no"], 1),
        status="draft",
        requires_reconfirmation=bool(switched["requires_reconfirmation"]),
        note="新修订已写入；确认（PL-05）前不可进入生产",
        content_hash=fingerprint.hex(),
    )


# ---------------------------------------------------------------------------
# PL-05 确认
# ---------------------------------------------------------------------------


@router.post(
    "/content-items/{content_id}/confirmations",
    response_model=ConfirmationResult,
)
async def confirm_script(
    content_id: str, body: ConfirmationRequest, request: Request
) -> ConfirmationResult:
    """`PL-05`：确认**具体版本**，并核对内容指纹。

    ## 为什么要 ``input_hash`` 比对

    用户点确认时看到的是某个版本的内容。若这中间内容被改过
    （同版本 ``script`` 是可 UPDATE 的 ``longtext``），只按 id 确认
    就会「确认了 A，实际批准 B」。所以这里重算指纹与客户端给的
    ``input_hash`` 比对，不一致直接 409，让前端刷新重看。

    ## 为什么只能确认当前版本

    确认历史版本没有意义：生产读的是 ``current_script_revision_id``。
    """
    scope = current_scope(request)
    scope.require(Capability.PLAN_MANAGE)
    expected = if_match_revision(request)

    items = ContentItemRepository()
    revisions = ScriptRevisionRepository()
    async with session_scope(engine_of(request)) as db:
        item = await items.get(db, tenant_id=scope.tenant_id, content_id=content_id)
        if item is None or item["deleted_at"] is not None:
            raise NotFoundError(message="内容项不存在")
        if item["current_script_revision_id"] != body.script_revision_id:
            raise ConflictError(
                message="只能确认当前版本；请刷新后确认最新修订",
                reason=ReasonCode.REVISION_CONFLICT,
            )
        rev = await revisions.get(
            db, tenant_id=scope.tenant_id, script_revision_id=body.script_revision_id
        )
        if rev is None:
            raise NotFoundError(message="剧本修订不存在")

        fp = content_fingerprint(rev["title"], rev["script"], rev["storyboard"])
        if body.input_hash and body.input_hash != fp.hex():
            raise RevisionMismatchError(
                message="内容已变化，请重新查看后再确认",
                reason=ReasonCode.REVISION_CONFLICT,
            )

        confirmed = await items.confirm_script(
            db,
            tenant_id=scope.tenant_id,
            content_id=content_id,
            confirmed_by=scope.account_id,
            expected_revision=expected,
        )
        await db.commit()

    return ConfirmationResult(
        content_id=content_id,
        script_revision_id=body.script_revision_id,
        confirmed_hash=str(confirmed["confirmed_hash"]),
        requires_reconfirmation=False,
        status="confirmed",
    )


# ---------------------------------------------------------------------------
# PL-06 回退
# ---------------------------------------------------------------------------


@router.post(
    "/content-items/{content_id}/reversion-requests",
    response_model=ReversionAccepted,
    status_code=202,
)
async def request_reversion(
    content_id: str, body: ReversionRequest, request: Request
) -> ReversionAccepted:
    """`PL-06`：回退到已确认版本（``If-Match`` 必带）。

    ## 生产引用保护（**本域状态投影**）

    `03` 原文「回退草稿前保护生产引用」。生产引用的明细在 production 域，
    plan 域不能跨模块查表（`AGENTS.md`：禁止跨模块 SQL/共享 Session），
    所以以 plan 自己的状态投影 ``status='in_production'`` 作为闸门 ——
    生产开始会把它推进到 ``in_production``，回退必须先等生产结束。
    这也让闸门判定不需要跨域往返。

    ## 为什么新建修订而不是把指针指回旧版

    指针回指旧版等于「历史被改写」：旧版曾被确认过，再指回去时
    ``confirmed_hash`` 与内容恰好一致，系统会误判「不需要重新确认」。
    `03` 明确「不复用旧批准」——所以把已确认内容**复制成新草稿**，
    并强制置 ``requires_reconfirmation=1``，必须重新确认一次。
    """
    scope = current_scope(request)
    scope.require(Capability.PLAN_MANAGE)
    expected = if_match_revision(request)

    items = ContentItemRepository()
    revisions = ScriptRevisionRepository()
    async with session_scope(engine_of(request)) as db:
        item = await items.get(db, tenant_id=scope.tenant_id, content_id=content_id)
        if item is None or item["deleted_at"] is not None:
            raise NotFoundError(message="内容项不存在")
        if item["status"] == "in_production":
            raise ConflictError(
                message="该条目正在生产，先结束生产再回退",
                reason=ReasonCode.HIER_ACTIVE_REFERENCE,
            )
        confirmed_id = item["confirmed_script_revision_id"]
        if not confirmed_id:
            raise ConflictError(
                message="没有已确认版本可回退", reason=ReasonCode.VALIDATION_FAILED
            )

        src = await revisions.get(
            db, tenant_id=scope.tenant_id, script_revision_id=str(confirmed_id)
        )
        if src is None:
            raise NotFoundError(message="已确认的剧本修订不存在")

        created = await revisions.create(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=str(item["workspace_id"]),
            library_id=str(item["library_id"]),
            business_node_id=str(item["business_node_id"]),
            content_id=content_id,
            title=str(src["title"]),
            script=str(src["script"]),
            storyboard=src["storyboard"],
            source_service="plan.revert",
            source_version_id=str(confirmed_id),
        )

        # 强制 requires_reconfirmation=1：仓储 set_current_script 只在
        # 「指纹与已确认不一致」时置位，而回退的内容指纹恰好相同 ——
        # 语义上必须重新确认，所以这里直接写，不复用旧批准。
        result = await db.execute(
            text(
                "UPDATE plan_content_item"
                "   SET current_script_revision_id = :srid,"
                "       requires_reconfirmation = 1, status = 'draft',"
                "       updated_at = :now, revision = revision + 1"
                " WHERE tenant_id = :t AND content_id = :cid"
                "   AND revision = :rev AND deleted_at IS NULL"
            ),
            {
                "srid": str(created["script_revision_id"]),
                "now": _now(),
                "t": scope.tenant_id,
                "cid": content_id,
                "rev": expected,
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="内容项已被修改，请刷新后重试",
                reason=ReasonCode.REVISION_CONFLICT,
            )
        await db.commit()

    return ReversionAccepted(
        content_id=content_id,
        script_revision_id=str(created["script_revision_id"]),
        requires_reconfirmation=True,
        accepted=True,
        note=(
            "已回退为新的草稿修订，需重新确认后才能生产"
            if body.reason is None
            else f"已回退为新的草稿修订（{body.reason}），需重新确认后才能生产"
        ),
        **run_refs("plan", str(created["script_revision_id"])),
    )


# ---------------------------------------------------------------------------
# PL-10 日历批量
# ---------------------------------------------------------------------------


@router.post("/content-item-batches", response_model=BatchResult)
async def apply_content_item_batch(
    body: ContentItemBatchRequest, request: Request
) -> BatchResult:
    """`PL-10`：同一 plan 的批量 create/reschedule/delete（**全成全败**）。

    ## 三条硬约束

    1. **上限 100**：单批超过 100 项拒绝（`03`：「最多100项」），
       不是截断——截断会让用户以为全改了。
    2. **先锁父 plan 再动作**：锁住 ``plan_plan`` 行 + 固化 ``expected_revision``，
       否则两个人同时批量拖日历会互相穿插，产生「半批成功」。
    3. **稳定锁序**：子项按 ``content_id`` 排序后逐个处理。
       不排序时两个批次以相反顺序锁同一批行会死锁（InnoDB 会杀一个事务，
       表现为随机的 500）。

    删除命中活跃生产引用（``status='in_production'``）→ 整批拒绝，
    不做「跳过这一条继续」——半批成功比整批失败更难收拾。
    """
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)
    scope.require(Capability.PLAN_MANAGE)

    if len(body.operations) > BATCH_LIMIT:
        raise ValidationError(
            message=f"单批最多 {BATCH_LIMIT} 项", reason=ReasonCode.VALIDATION_FAILED
        )
    for op in body.operations:
        if op.op != "create" and not op.content_id:
            raise ValidationError(
                message=f"{op.op} 必须带 content_id", reason=ReasonCode.VALIDATION_FAILED
            )
        if op.op == "create" and op.schedule_date is None:
            raise ValidationError(
                message="create 必须带 schedule_date",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if op.op == "reschedule" and op.schedule_date is None:
            raise ValidationError(
                message="reschedule 必须带 schedule_date",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if op.content_type is not None:
            _check_content_type(op.content_type)

    items = ContentItemRepository()
    created_ids: list[str] = []
    rescheduled: list[str] = []
    deleted: list[str] = []

    async with session_scope(engine_of(request)) as db:
        plan_row = (
            await db.execute(
                text(
                    "SELECT plan_id, workspace_id, library_id, business_node_id,"
                    " revision"
                    "  FROM plan_plan"
                    " WHERE tenant_id = :t AND plan_id = :pid AND deleted_at IS NULL"
                    " LIMIT 1 FOR UPDATE"
                ),
                {"t": scope.tenant_id, "pid": body.plan_id},
            )
        ).mappings().first()
        if plan_row is None:
            raise NotFoundError(message="计划不存在")
        if int(plan_row["revision"]) != body.expected_revision:
            raise ConflictError(
                message="计划已被修改，请刷新后重试",
                reason=ReasonCode.REVISION_CONFLICT,
            )

        # 稳定锁序：按 content_id 排序（None 排最前，create 无 id）
        ordered = sorted(body.operations, key=lambda o: (o.content_id or "", o.op))
        for op in ordered:
            if op.op == "create":
                made = await items.create(
                    db,
                    tenant_id=scope.tenant_id,
                    workspace_id=str(plan_row["workspace_id"]),
                    library_id=str(plan_row["library_id"]),
                    business_node_id=str(plan_row["business_node_id"]),
                    plan_id=body.plan_id,
                    schedule_date=op.schedule_date,
                    content_type=op.content_type or "other",
                    title=op.title,
                )
                created_ids.append(str(made["content_id"]))
                continue

            row = (
                await db.execute(
                    text(
                        "SELECT content_id, status, revision FROM plan_content_item"
                        " WHERE tenant_id = :t AND content_id = :cid"
                        "   AND plan_id = :pid AND deleted_at IS NULL"
                        " LIMIT 1 FOR UPDATE"
                    ),
                    {"t": scope.tenant_id, "cid": op.content_id, "pid": body.plan_id},
                )
            ).mappings().first()
            if row is None:
                raise NotFoundError(message=f"内容项 {op.content_id} 不存在")
            if op.revision is not None and op.revision != int(row["revision"]):
                raise ConflictError(
                    message=f"内容项 {op.content_id} 已被修改",
                    reason=ReasonCode.REVISION_CONFLICT,
                )

            if op.op == "delete":
                if row["status"] == "in_production":
                    raise ConflictError(
                        message=f"内容项 {op.content_id} 正在生产，不能删除",
                        reason=ReasonCode.HIER_ACTIVE_REFERENCE,
                    )
                await db.execute(
                    text(
                        "UPDATE plan_content_item"
                        "   SET deleted_at = :now, status = 'cancelled',"
                        "       updated_at = :now, revision = revision + 1"
                        " WHERE tenant_id = :t AND content_id = :cid"
                        "   AND revision = :rev"
                    ),
                    {
                        "now": _now(),
                        "t": scope.tenant_id,
                        "cid": op.content_id,
                        "rev": int(row["revision"]),
                    },
                )
                deleted.append(str(op.content_id))
                continue

            await db.execute(
                text(
                    "UPDATE plan_content_item"
                    "   SET schedule_date = :sd, updated_at = :now,"
                    "       revision = revision + 1"
                    " WHERE tenant_id = :t AND content_id = :cid"
                    "   AND revision = :rev"
                ),
                {
                    "sd": op.schedule_date,
                    "now": _now(),
                    "t": scope.tenant_id,
                    "cid": op.content_id,
                    "rev": int(row["revision"]),
                },
            )
            rescheduled.append(str(op.content_id))

        await db.commit()

    return BatchResult(
        plan_id=body.plan_id,
        applied=len(created_ids) + len(rescheduled) + len(deleted),
        created=created_ids,
        rescheduled=rescheduled,
        deleted=deleted,
    )


# ---------------------------------------------------------------------------
# 内部
# ---------------------------------------------------------------------------


def _check_content_type(value: str) -> None:
    if value not in CONTENT_TYPES:
        raise ValidationError(
            message=f"非法 content_type {value}；允许 {sorted(CONTENT_TYPES)}",
            reason=ReasonCode.VALIDATION_FAILED,
        )


def _now() -> datetime:
    from datetime import UTC

    return to_db_naive(datetime.now(UTC))


def _content_view(row: dict[str, Any]) -> ContentItemView:
    status = str(row.get("status") or "draft")
    if status not in CONTENT_ITEM_STATUS:  # 历史脏数据不让详情接口炸掉
        status = "draft"
    return ContentItemView(
        content_id=str(row["content_id"]),
        plan_id=str(row["plan_id"]),
        schedule_date=row["schedule_date"],
        content_type=str(row.get("content_type") or "other"),
        title=row.get("title"),
        status=status,
        current_script_revision_id=row.get("current_script_revision_id"),
        confirmed_script_revision_id=row.get("confirmed_script_revision_id"),
        requires_reconfirmation=bool(as_int(row.get("requires_reconfirmation"))),
        revision=as_int(row.get("revision"), 1),
        updated_at=row["updated_at"],
    )
