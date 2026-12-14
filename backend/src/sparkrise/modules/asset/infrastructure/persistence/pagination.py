"""asset 列表接口的 keyset 分页（**不透明游标**）。

## 为什么不用 ``OFFSET``

``LIMIT 20 OFFSET 4000`` 要扫过前 4000 行再丢弃，页越深越慢；而且
翻页期间有人插入新行时，第 2 页会重复第 1 页末尾的行（用户看到同一张素材两次）。
keyset（「从上一页最后一行的位置往后取」）两个问题都没有。

## 游标为什么是 ``"<created_at ISO>|<id>"``

asset 这批表的主键（``library_id``/``knowledge_id``/``avatar_id``/...）
都是应用生成的不透明 ID，**没有自增列**，拿不到「比上次大的 seq」。
所以游标取「排序键 + 主键」：``created_at`` 精度是微秒但仍可能撞
（同一事务里插多行），主键做第二排序键消歧。

**这是不透明游标，前端不得解析或构造，只能原样回传。**
前端一旦自己拼游标，服务端换排序键或改编码格式就会静默错页；
更糟的是「自己构造一个很大的时间戳」可以跳过范围过滤的前半段。

## 为什么多取一行

``LIMIT limit + 1`` 多拿一行只为判断「后面还有没有」：
只看 ``len(items) == limit`` 无法区分「刚好取完」和「还有下一页」，
会把「还有 300 条」显示成「到底了」。

## 过滤指纹（`31` §1「变过滤重置 cursor」）

游标里可以再带一段**过滤指纹**（``filter_fingerprint`` 的摘要）：它把
「租户 + 库 + 本接口的过滤条件」一起哈希进去。换了过滤条件却仍拿旧游标
往后翻，两侧的读取范围已经不是同一个集合，翻出来的行既不完整也可能包含
不该出现的行。这种情况直接 422 ``CURSOR_EXPIRED``，不静默按旧位置继续。

不带指纹的老游标仍然可以解（``filters=None``），所以已迁移的列表
（`AS-01`/`AS-04`/...）行为不变。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Any, Callable, TypeVar

from sparkrise.common.contracts.errors import ReasonCode, ValidationError
from sparkrise.common.db import ensure_utc, to_db_naive

#: 单页上限。与 asset 已实现的 AS-11/AS-25/AS-39 保持一致（50/200）。
MAX_PAGE_SIZE = 200
DEFAULT_PAGE_SIZE = 50

#: 游标里的时间戳与 ID 之间的分隔符
_CURSOR_SEP = "|"

#: 允许拼进 SQL 的列名形状。列名只来自本文件调用处的常量，
#: 正则只是为了「万一有人把它接到用户输入上」时不至于变成注入。
_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")

T = TypeVar("T")


def clamp_limit(limit: int) -> int:
    """页大小校验。**越界直接拒，不静默改写调用方的意图。**

    静默截断成 200 会让「我明明要 500 条」变成「悄悄只给了 200 条」，
    调用方以为取全了。
    """
    if not 1 <= int(limit) <= MAX_PAGE_SIZE:
        raise ValidationError(
            message=f"limit 必须在 1..{MAX_PAGE_SIZE}",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return int(limit)


def filter_fingerprint(*parts: Any) -> str:
    """过滤条件指纹：绑进游标，换过滤条件就必须从第一页重取（`31` §1）。

    参与哈希的必须包含**租户与库**：拿 A 租户的游标去翻 B 租户，
    位置值本身是合法的（都是时间戳 + ID），不带指纹就会被静默放行。
    """
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _cursor_error() -> ValidationError:
    return ValidationError(
        message="游标无效或过滤条件已变更，请从第一页重新取",
        reason=ReasonCode.CURSOR_EXPIRED,
        http_status=422,
    )


def encode_cursor(
    created_at: datetime, row_id: str, *, filters: str | None = None
) -> str:
    """把「本页最后一行的位置」编成游标。

    时间统一转 UTC ISO：库里存的是 naive UTC，游标里带时区，
    解回来再 ``to_db_naive``，两端都不依赖进程本地时区。

    ``filters`` 非空时把指纹追加为第三段（不透明的十六进制摘要，
    前端只原样回传，解不出任何业务含义）。
    """
    base = f"{ensure_utc(created_at).isoformat()}{_CURSOR_SEP}{row_id}"
    return base if filters is None else f"{base}{_CURSOR_SEP}{filters}"


def decode_cursor(
    cursor: str | None, *, filters: str | None = None
) -> tuple[datetime, str] | None:
    """解游标。``None`` 表示第一页。格式不对**直接 422**，不猜。

    游标是认证凭据的一部分（它决定从哪儿往后读），静默忽略非法游标
    会让客户端拿到第 1 页还以为翻页成功。

    ``filters`` 给了就必须与游标里的指纹一致：不一致说明调用方换了
    过滤条件（或换了租户）却复用旧游标，此时按旧位置继续读是错页。
    """
    if cursor is None:
        return None
    raw = cursor.strip()
    if not raw:
        return None
    parts = raw.split(_CURSOR_SEP)
    if len(parts) == 3:
        at, row_id, fp = parts
        if filters is None or fp != filters:
            raise _cursor_error()
    elif len(parts) == 2:
        at, row_id = parts
        # 调用方要求绑指纹但游标没有 → 旧格式游标，不能当作同一过滤条件
        if filters is not None:
            raise _cursor_error()
    else:
        raise _cursor_error()
    if not row_id:
        raise _cursor_error()
    try:
        ts = datetime.fromisoformat(at)
    except ValueError:
        raise _cursor_error() from None
    if ts.tzinfo is None:
        raise ValidationError(
            message="cursor 非法（缺少时区，应原样回传）",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return ts, row_id


def cursor_where(
    id_column: str, cursor: tuple[datetime, str] | None
) -> tuple[str, dict[str, Any]]:
    """生成 keyset 条件片段与参数。

    排序统一是 ``created_at DESC, <主键> DESC``（`31` §1 的默认排序），
    所以条件是「严格小于上一页最后一行」，用行构造器比较一次搞定
    （``(a,b) < (x,y)`` 等价于 ``a<x OR (a=x AND b<y)``，MySQL 8 能走
    ``(tenant, library, created_at, 主键)`` 索引）。
    """
    if cursor is None:
        return "", {}
    if not _IDENT.match(id_column):
        # 列名不可信时宁可 500 也不拼进 SQL
        raise ValueError(f"非法列名 {id_column!r}")
    return (
        f"AND (created_at, {id_column}) < (:cur_at, :cur_id)",
        {"cur_at": to_db_naive(cursor[0]), "cur_id": cursor[1]},
    )


def split_page(
    rows: list[T],
    limit: int,
    *,
    id_of: Callable[[T], str],
    created_of: Callable[[T], datetime],
    filters: str | None = None,
) -> tuple[list[T], str | None]:
    """把 ``limit + 1`` 行切成 (本页, next_cursor)。

    ``next_cursor is None`` 就是「没有下一页」——不再另给 ``has_more``
    布尔：两个字段表达同一件事，迟早会有一天对不上。
    """
    page = rows[:limit]
    if len(rows) <= limit or not page:
        return page, None
    last = page[-1]
    return page, encode_cursor(created_of(last), id_of(last), filters=filters)
