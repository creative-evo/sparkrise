"""HTTP 前置条件与运行时依赖的公共 helper（跨模块路由层复用）。

asset / plan / production 三个模块的 ``api/routes/shared.py`` 各自复制了
逐字相同的 ``engine_of`` / ``if_match_revision`` / ``if_match_optional`` /
``_parse_revision``。按「模块只依赖 common + 自身」的边界（24 §3），
这些与模块领域无关的纯 HTTP/运行时工具统一放这里，各模块重导出保持名字不变。
"""

from __future__ import annotations

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncEngine

from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ReasonCode,
    ValidationError,
)

__all__ = [
    "engine_of",
    "if_match_optional",
    "if_match_revision",
    "parse_if_match_revision",
]


def engine_of(request: Request) -> AsyncEngine:
    """取 lifespan 装配的 engine。"""
    state = getattr(request.app.state, "sr", None)
    engine = getattr(state, "engine", None)
    if engine is None:
        raise DependencyUnavailableError(
            message="数据库未就绪", reason=ReasonCode.DEPENDENCY_TIMEOUT
        )
    return engine


def if_match_revision(request: Request) -> int:
    """``If-Match: <revision>`` → int。**缺失直接拒**（428）。

    `31` §15 要求更新必须带前置修订号：没有它就无法区分
    「我看到的版本」与「当前版本」，两个编辑者会互相覆盖。
    """
    raw = request.headers.get("if-match")
    if raw is None:
        raise ValidationError(
            message="缺少 If-Match: <revision> 请求头",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=428,
        )
    return parse_if_match_revision(raw)


def if_match_optional(request: Request) -> int | None:
    """``If-Match`` 可选版的读取（upsert 类接口：新建时没有前置版本）。"""
    raw = request.headers.get("if-match")
    return None if raw is None else parse_if_match_revision(raw)


def parse_if_match_revision(raw: str) -> int:
    # 允许 ETag 写法 ``If-Match: "3"``，客户端按标准 ETag 传也能用
    text = raw.strip().strip('"')
    try:
        return int(text)
    except ValueError:
        raise ValidationError(
            message="If-Match 必须是整数修订号",
            reason=ReasonCode.VALIDATION_FAILED,
        ) from None
