"""客户 realm 的列表分页：``Page{items,next_cursor}`` + 不透明 keyset 游标。

## 为什么要单独一个文件

`31` §1 的列表形状有三条硬要求，分散写在各路由里必然有人漏：

1. ``data={items, next_cursor}``，**不给 ``total``**（没有独立统计能力时省略，
   不填当前页长度或 0）；
2. 游标**不透明**且绑定「用途 + 租户 + 过滤 hash + 最后位置」，
   `31` §1「变过滤重置 cursor」——换了过滤还拿旧游标会静默错页；
3. 排序键必须**稳定**：``created_at DESC + 主键 DESC``（`31` §1
   「同一 timestamp 以 ID 消歧」）。只按 ``created_at`` 时，同一时间戳的
   多行顺序不定，翻页会漏行或重复。

## 为什么不复用 ``admin_deps`` 的那一套

`03` §9.1：「两入口共用 account 服务，**不能共用客户 session 或把
tenant admin 当平台工作人员**」。管理端的游标实现挂在 admin 的认证依赖
模块里，客户路由 import 它会把管理端 realm 的依赖链一起拖进来。
两边的差异只在 filters 指纹的前缀上，**方案一致、实现分开**才对。

## 也不 import ``session_context.PageView``

同为 account 客户路由，``session_context`` 里已有同形状的 ``PageView``，
但它 ``from ...billing import current_scope``；billing 再 import 它就成环。
所以这里自己定义 ``Page``，形状与 `31` §1 一致。
"""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict

from sparkrise.common.contracts.errors import ReasonCode, ValidationError

T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    """``{items, next_cursor}``（`31` §1）。**不给 ``total``**。"""

    model_config = ConfigDict(extra="forbid")

    items: list[T]
    next_cursor: str | None = None


def filter_fingerprint(*parts: Any) -> str:
    """过滤条件指纹：绑进游标，变过滤就必须从第一页重取。"""
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def encode_cursor(created_at: datetime, row_id: str, *, filters: str) -> str:
    """``(created_at, 主键)`` + 过滤指纹 → 不透明游标。"""
    # DB 读出的 DATETIME 是 naive UTC；直接 astimezone 会被当成本地时区
    aware = created_at if created_at.tzinfo else created_at.replace(tzinfo=UTC)
    raw = json.dumps(
        {"t": aware.astimezone(UTC).isoformat(), "i": row_id, "f": filters},
        separators=(",", ":"),
    )
    return base64.urlsafe_b64encode(raw.encode()).decode("ascii")


def decode_cursor(cursor: str | None, *, filters: str) -> tuple[datetime, str] | None:
    """解游标并校验过滤指纹；不符 → 422 ``CURSOR_EXPIRED``。"""
    if not cursor:
        return None
    try:
        raw = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        if raw.get("f") != filters:
            raise ValueError("filter mismatch")
        return datetime.fromisoformat(raw["t"]), str(raw["i"])
    except Exception as exc:  # noqa: BLE001
        raise ValidationError(
            message="游标无效或过滤条件已变更，请从第一页重新取",
            reason=ReasonCode.CURSOR_EXPIRED,
            http_status=422,
        ) from exc


def after_clause(
    after: tuple[datetime, str] | None, *, id_col: str
) -> tuple[str, dict[str, Any]]:
    """keyset 条件（``(created_at, id) < (:t, :i)``，配 ``DESC`` 排序）。"""
    if after is None:
        return "", {}
    return (
        f" AND (created_at < :after_t"
        f" OR (created_at = :after_t AND {id_col} < :after_i))",
        {"after_t": after[0], "after_i": after[1]},
    )


def page_of(
    rows: list[dict[str, Any]], *, limit: int, filters: str, key
) -> tuple[list[dict[str, Any]], str | None]:
    """把 ``limit + 1`` 行切成 ``(items, next_cursor)``（不查 COUNT）。"""
    has_more = len(rows) > limit
    page = rows[:limit]
    cursor = None
    if has_more and page:
        last = key(page[-1])
        cursor = encode_cursor(last[0], last[1], filters=filters)
    return page, cursor
