"""plan 路由层共用依赖（10 个接口共享的四件事）。

1. **范围取自 ``request.state.auth``**，不接受 query/body 的 ``tenant_id``
2. **更新走 ``If-Match: <revision>``**，缺头 428，不匹配由 CAS 抛 409
3. **写操作走 ``Idempotency-Key``**（或 body 的 ``command_id``）
4. **请求级幂等记录**（``plan_idempotency_record``）——``plan_plan`` 上没有
   ``command_id`` 列，创建类接口只能靠通用幂等表兜底

抽在这里只因为这 10 个路由都用到；**不是框架**，每个路由一眼能看出用了哪条。
"""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, date, datetime
from typing import Any, Generic, TypeVar

from fastapi import Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    ForbiddenError,
    ReasonCode,
    UnauthenticatedError,
    ValidationError,
)
from sparkrise.common.outbox import IdempotencyRepository
from sparkrise.modules.plan.infrastructure.persistence.repositories import (
    script_fingerprint,
)

T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    """列表分页响应（`31` §1：``{items, next_cursor}``）。

    **不给 ``total``**：`03` §2「不把当前页长度当总数」；没有独立统计能力
    时省略该字段，而不是填 0 或当前页长度。

    ``next_cursor is None`` 就是「没有下一页」，不另给 ``has_more``——
    两个字段表达同一件事，迟早有一天会对不上。

    游标**不透明**，前端只能原样回传；自己拼游标会在排序键变化时静默错页。

    为什么 plan 自己一份而不用 ``account.admin_deps.Page``：`03` §9.1 要求
    两个 realm 不互相依赖，plan 属客户域；跨模块 import 会把管理端的认证
    依赖链带进来。
    """

    model_config = ConfigDict(extra="forbid")

    items: list[T]
    next_cursor: str | None = None


def filter_fingerprint(*parts: Any) -> str:
    """过滤条件指纹：绑进游标，变过滤就必须从第一页重取（`31` §1）。"""
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def encode_cursor(position: datetime | date | int, row_id: str, *, filters: str) -> str:
    """``(排序键, 主键)`` + 过滤指纹 → 不透明游标。

    ``position`` 允许三种排序键：

    - ``datetime``（`PL-01` 计划，``created_at DESC``）；
    - ``date``（`PL-09` 日历，``schedule_date ASC``）；
    - ``int``（`PL-04` 修订历史，``version_no DESC``——版本号是递增业务序号，
      按它排才是用户看到的 v5/v4/v3 顺序，改按 created_at 排会在补录历史
      时错位）。

    游标里统一存字符串，取回后由调用方按自己的列类型再转（``decode_cursor``
    不猜类型）。
    """
    if isinstance(position, datetime):
        # DB 读出的 DATETIME 是 naive UTC；直接 astimezone 会被当本地时区
        aware = position if position.tzinfo else position.replace(tzinfo=UTC)
        pos = aware.astimezone(UTC).isoformat()
    elif isinstance(position, date):
        pos = position.isoformat()
    else:
        pos = str(int(position))
    raw = json.dumps({"p": pos, "i": row_id, "f": filters}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode("ascii")


def decode_cursor(cursor: str | None, *, filters: str) -> tuple[str, str] | None:
    """解游标并校验过滤指纹；不符 → 422 ``CURSOR_EXPIRED``。

    返回**原始 iso 串**：计划列表要 ``datetime``、日历要 ``date``，
    由各自的 SQL 侧决定怎么绑定，不在这里猜类型。
    """
    if not cursor:
        return None
    try:
        raw = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        if raw.get("f") != filters:
            raise ValueError("filter mismatch")
        return str(raw["p"]), str(raw["i"])
    except Exception as exc:  # noqa: BLE001
        raise ValidationError(
            message="游标无效或过滤条件已变更，请从第一页重新取",
            reason=ReasonCode.CURSOR_EXPIRED,
            http_status=422,
        ) from exc


def after_clause(
    after: tuple[str, str] | None, *, id_col: str
) -> tuple[str, dict[str, Any]]:
    """keyset 条件（配 ``created_at DESC`` 排序）。

    **必须带主键消歧**：只按 created_at 分页时，同一时间戳的多行顺序不定，
    翻页会漏行或重复。
    """
    if after is None:
        return "", {}
    return (
        f" AND (created_at < :after_t"
        f" OR (created_at = :after_t AND {id_col} < :after_i))",
        {"after_t": after[0], "after_i": after[1]},
    )


def after_clause_on(
    column: str, after: tuple[str, str] | None, *, id_col: str
) -> tuple[str, dict[str, Any]]:
    """``after_clause`` 的升序/非时间列版本（日历按 ``schedule_date ASC``）。"""
    if after is None:
        return "", {}
    return (
        f" AND ({column} > :after_t"
        f" OR ({column} = :after_t AND {id_col} > :after_i))",
        {"after_t": after[0], "after_i": after[1]},
    )


def page_of(
    rows: list[dict[str, Any]], *, limit: int, filters: str, key
) -> tuple[list[dict[str, Any]], str | None]:
    """把 ``limit + 1`` 行切成 ``(items, next_cursor)``。

    多取一行判断有无下一页，**不查 COUNT**——统计全表与「分页是为了少读」
    自相矛盾。
    """
    has_more = len(rows) > limit
    page = rows[:limit]
    cursor = None
    if has_more and page:
        last = key(page[-1])
        cursor = encode_cursor(last[0], last[1], filters=filters)
    return page, cursor


class Scope:
    """当前请求的已核验范围。

    **全部来自 ``request.state.auth``**——`AC-04`「不信客户端自报角色」：
    ``tenant_id``/``library_id`` 若从 query 读，改一个参数就能建出/
    读到别家租户的计划。
    """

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
        """能力校验。**读中间件注入的 capabilities，不按 UI 推断角色。**"""
        if str(cap) not in self.capabilities:
            raise ForbiddenError(
                message=f"需要能力 {cap}", reason=ReasonCode.AUTH_SCOPE_MISSING
            )


def current_scope(request: Request) -> Scope:
    """从认证中间件注入的 ``AuthState.actor`` 构造范围。"""
    auth = getattr(request.state, "auth", None)
    actor = getattr(auth, "actor", None)
    if actor is None:
        raise UnauthenticatedError(message="未登录")
    inner = actor.scope
    if not inner.tenant_id:
        raise UnauthenticatedError(message="会话缺少租户上下文，请先选择租户")
    return Scope(
        tenant_id=str(inner.tenant_id),
        account_id=str(actor.actor_id),
        workspace_id=inner.workspace_id,
        library_id=inner.library_id,
        capabilities=frozenset(actor.capabilities or ()),
    )


def engine_of(request: Request) -> AsyncEngine:
    """取 lifespan 装配的 engine。"""
    state = getattr(request.app.state, "sr", None)
    engine = getattr(state, "engine", None)
    if engine is None:
        raise DependencyUnavailableError(
            message="数据库未就绪", reason=ReasonCode.DEPENDENCY_TIMEOUT
        )
    return engine


def workspace_of(scope: Scope) -> str:
    """写路径需要 ``workspace_id``（``plan_*`` 全部 NOT NULL）。

    不能拿 tenant_id 顶替——两者是不同维度，混用会让工作区隔离失效。
    """
    if not scope.workspace_id:
        raise ValidationError(
            message="会话未选中工作区", reason=ReasonCode.VALIDATION_FAILED
        )
    return str(scope.workspace_id)


def library_of(scope: Scope, explicit: str | None = None) -> str:
    """库范围：显式传入优先，否则用会话里选中的库。

    **只用于定位对象**。真正防越权的是每条 SQL 里的 ``tenant_id = :t``——
    即使传别家的 library_id，也查不到行。
    """
    lib = explicit or scope.library_id
    if not lib:
        raise ValidationError(
            message="缺少 library_id（且会话未选中素材库）",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return str(lib)


def if_match_revision(request: Request) -> int:
    """``If-Match: <revision>`` → int。**缺失直接拒**（428）。

    `31` §15：没有前置修订号就无法区分「我看到的版本」与「当前版本」，
    两个编辑者会互相覆盖。
    """
    raw = request.headers.get("if-match")
    if raw is None:
        raise ValidationError(
            message="缺少 If-Match: <revision> 请求头",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=428,
        )
    return _parse_revision(raw)


def if_match_optional(request: Request) -> int | None:
    """``If-Match`` 可选版（新建类接口没有前置版本）。"""
    raw = request.headers.get("if-match")
    return None if raw is None else _parse_revision(raw)


def _parse_revision(raw: str) -> int:
    # 允许 ETag 写法 ``If-Match: "3"``，客户端按标准 ETag 传也能用
    value = raw.strip().strip('"')
    try:
        return int(value)
    except ValueError:
        raise ValidationError(
            message="If-Match 必须是整数修订号",
            reason=ReasonCode.VALIDATION_FAILED,
        ) from None


def idempotency_key(request: Request, command_id: str | None = None) -> str:
    """幂等键：``Idempotency-Key`` 头优先，其次 body 的 ``command_id``。

    头优先是因为 body 里的 ``command_id`` 会进业务表，头不会留痕。
    """
    raw = request.headers.get("idempotency-key") or command_id
    if raw is None or not raw.strip():
        raise ValidationError(
            message="缺少 Idempotency-Key 请求头或 command_id",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return raw.strip()[:150]


# ---------------------------------------------------------------------------
# 请求级幂等（plan_plan 无 command_id 列，创建类接口靠这张表兜底）
# ---------------------------------------------------------------------------

#: 幂等记录的 ``caller_service``（与模块名一致，便于按调用方排查）
CALLER = "plan"


async def idem_begin(
    db: AsyncSession,
    *,
    operation: str,
    key: str,
    payload: dict[str, Any],
    scope: Scope,
) -> dict[str, Any]:
    """占位。返回 ``{"state": claimed|replay|in_flight|mismatch, ...}``。"""
    return await IdempotencyRepository(CALLER).begin(
        db,
        caller_service=CALLER,
        operation=operation,
        idempotency_key=key,
        request_payload=payload,
        tenant_id=scope.tenant_id,
        workspace_id=scope.workspace_id,
        library_id=scope.library_id,
    )


def guard_idem(idem: dict[str, Any]) -> None:
    """非 ``claimed`` 状态的处理。

    - ``in_flight``：同一 key 的首次请求还没跑完 → 409 让客户端等
    - ``mismatch``：同 key 不同请求体是客户端 bug → 409
      （放行会「用旧响应回新请求」）
    """
    state = idem["state"]
    if state == "in_flight":
        raise ConflictError(
            message="同一幂等键的请求正在处理中", reason=ReasonCode.UNIQUE_CONFLICT
        )
    if state == "mismatch":
        raise ConflictError(
            message="幂等键已用于不同的请求体",
            reason=ReasonCode.IDEMPOTENCY_KEY_HASH_MISMATCH,
        )


async def idem_commit(
    db: AsyncSession,
    idem: dict[str, Any],
    *,
    http_status: int,
    response: dict[str, Any],
) -> None:
    """记结果（与业务同事务提交，崩溃后重试能拿到同一响应）。"""
    await IdempotencyRepository(CALLER).commit_result(
        db,
        record_id=str(idem["record_id"]),
        owner_token=str(idem["owner_token"]),
        http_status=http_status,
        response=response,
    )


# ---------------------------------------------------------------------------
# 行 → 值
# ---------------------------------------------------------------------------


def as_int(value: Any, default: int = 0) -> int:
    """``BIGINT UNSIGNED`` 经驱动可能是 str/Decimal，统一转 int。"""
    if value is None:
        return default
    return int(value)


def content_fingerprint(title: Any, script: Any, storyboard: Any) -> bytes:
    """**内容指纹的唯一入口**（``BINARY(32)``）。

    三处必须都走这里：`PL-07` 详情、`PL-04` 新建响应、`PL-05` 确认比对。
    只要有一处传入的 ``storyboard`` 形态不同（DB 的 JSON 文本 vs 已解析对象），
    同一版本就会在不同接口返回**不同指纹**，前端「创建时写列表前缀、打开后
    覆盖同一 key」就会看到两个值，误以为内容变了。

    所以这里统一把 JSON 文本先解析——调用方可以直接把 DB 原始列值丢进来。

    算法本身由 ``script_fingerprint`` 决定（**不改**，否则已有数据的指纹全变）。
    """
    sb = storyboard
    if isinstance(sb, (str, bytes)):
        sb = json.loads(sb)
    return script_fingerprint(title, script, sb)
