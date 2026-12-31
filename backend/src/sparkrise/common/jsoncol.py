"""MySQL ``JSON`` 列解码。

## 为什么需要这个模块

SQLAlchemy 的 ``JSON`` 类型会在结果处理阶段反序列化，但本项目的查询全部是
``text()`` + ``:name`` 的裸 SQL —— 没有列类型信息，驱动返回什么就给什么。
``asyncmy`` / ``pymysql`` 对 ``json`` 列**不做反序列化**，返回的是一段
``str``（形如 ``'{"tone": "x"}'``），``BLOB`` 形态（部分驱动/协议）则是
``bytes``。

于是 ``dict(row.get("content_style") or {})`` 会拿字符串去构造 dict：

    ValueError: dictionary update sequence element #0 has length 1; 2 is required

``row.get(...) or {}`` 只在 ``None``/空值时兜底，**值为非空字符串时不做任何
转换**，这是全仓反复出现的缺陷。``list("...")`` 更隐蔽：不抛错，但得到的是
字符列表 ``['{', '"', 't', ...]``，接口 200 却返回垃圾数据。

## strict 怎么选

``strict=False``（默认，宽松）：用于**展示投影**。一条脏数据不该让整页 500，
降级为空结构 + ``logger.warning``（有日志可查，不是彻底静默）。

``strict=True``：用于**读后即参与校验/哈希/授权决策**的字段。此时「降级为空」
会改变语义，必须炸出来：

- ``account_admin_operation.request_body``：``canonical_hash(request_body)`` 是
  「批准 A、执行 B」的防线（`27` §14.2）。静默降级成 ``{}`` 会让审批 hash 恒等于
  空体的 hash —— 安全语义被悄悄改掉。
- 其它 NOT NULL 的 JSON 列若被写入校验/权限判定，同样应显式传 ``strict=True``。
"""

from __future__ import annotations

import json
import logging
from typing import Any

__all__ = [
    "JsonColumnDecodeError",
    "json_dict",
    "json_list",
    "json_value",
]

_LOG = logging.getLogger(__name__)


class JsonColumnDecodeError(ValueError):
    """JSON 列内容无法解码成契约要求的形状（仅 ``strict=True`` 抛出）。"""


def _as_text(raw: Any) -> str:
    if isinstance(raw, (bytes, bytearray)):
        return raw.decode("utf-8", "replace")
    return raw


def _decode(
    raw: Any,
    *,
    expect: type,
    strict: bool,
    column: str | None,
) -> Any:
    """把 JSON 列原值解码成 ``expect`` 类型的容器。

    返回 ``None`` 表示「无法解码」；``expect`` 类型的实例表示成功。
    """
    label = column or "<json column>"

    if raw is None:
        if strict:
            raise JsonColumnDecodeError(f"{label}: JSON 列为 NULL，契约要求非空")
        return None

    if isinstance(raw, expect):
        # 已经是解析好的对象（仓储层解码过，或调用方传的是内存对象）
        return raw

    if isinstance(raw, (bytes, bytearray)):
        raw = _as_text(raw)

    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            if strict:
                raise JsonColumnDecodeError(f"{label}: JSON 列为空字符串")
            return None
        try:
            parsed = json.loads(text)
        except Exception as exc:  # noqa: BLE001 - 任何解析失败都归一
            if strict:
                raise JsonColumnDecodeError(
                    f"{label}: 不是合法 JSON（{exc}）"
                ) from exc
            _LOG.warning("JSON 列解码失败 %s: %r", label, raw[:120])
            return None
        if not isinstance(parsed, expect):
            if strict:
                raise JsonColumnDecodeError(
                    f"{label}: JSON 顶层类型是 {type(parsed).__name__}，"
                    f"契约要求 {expect.__name__}"
                )
            _LOG.warning(
                "JSON 列类型不符 %s: 期望 %s 实际 %s",
                label,
                expect.__name__,
                type(parsed).__name__,
            )
            return None
        return parsed

    if strict:
        raise JsonColumnDecodeError(
            f"{label}: 无法识别的列值类型 {type(raw).__name__}"
        )
    _LOG.warning("JSON 列类型无法识别 %s: %s", label, type(raw).__name__)
    return None


def json_dict(
    raw: Any,
    *,
    strict: bool = False,
    column: str | None = None,
) -> dict[str, Any]:
    """把 ``JSON`` 列的原始值读成 ``dict``。

    >>> json_dict('{"a": 1}')
    {'a': 1}
    >>> json_dict(None)
    {}

    返回的是**新 dict**，改它不会影响行对象。
    """
    out = _decode(raw, expect=dict, strict=strict, column=column)
    return {} if out is None else dict(out)


def json_list(
    raw: Any,
    *,
    strict: bool = False,
    column: str | None = None,
) -> list[Any]:
    """把 ``JSON`` 列的原始值读成 ``list``。

    >>> json_list('["a", "b"]')
    ['a', 'b']
    >>> json_list('"abc"')      # 不是数组 → 宽松降级为空，不返回字符列表
    []
    """
    out = _decode(raw, expect=list, strict=strict, column=column)
    return [] if out is None else list(out)


def json_value(raw: Any) -> Any:
    """把 ``JSON`` 列原始值解码成任意 JSON 值（**宽松、静默**）。

    与 :func:`json_dict` / :func:`json_list` 的区别：不强制容器类型、
    解码失败**返回 ``None`` 且不打日志**（历史 ``_json_out`` 的既有语义，
    全仓 19 处重复实现收敛于此）。

    >>> json_value('{"a": 1}')
    {'a': 1}
    >>> json_value("not json")
    None
    """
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
