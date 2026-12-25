"""对外 DTO 的行修订号 / 序号线格式（`31:8` §1、`31:27`）。

## 为什么 BIGINT 必须以十进制字符串出线

`26` 里 ``revision`` / ``*_revision`` / ``seq`` 一律是 ``BIGINT UNSIGNED``
（上限 `2^64-1`），而浏览器 ``JSON.parse`` 的数字只有 IEEE-754 双精度：
``9007199254740992`` 与 ``9007199254740993`` 解析后是**同一个值**。
客户端拿它回传 ``If-Match`` 或 ``expected_revision`` 时，CAS 就无法区分
相邻两个修订号——要么误放行（把旧版本当新版本），要么永远 409。
所以 `31:8` 规定 JSON 内 BIGINT 一律十进制字符串，前端不得 ``Number()``。

## 为什么输入仍双收（int 与 str）

滚动部署期间旧前端仍会发 number 请求体（它此前从 JSON 拿到 number、
原样回传）。后端先上线：输出字符串、输入两收；前端随后只发字符串。
兼容窗口结束后 ``int`` 分支仍保留（无害且能挡住手工构造的旧客户端），
但**拒绝** float/bool/前导零/负数/科学计数法，避免 ``"0123"``、``1.0``
这类值被静默规范成另一个修订号。

## 为什么内部仍是 int

现有 SQL、CAS 比较、幂等摘要都按 Python ``int``（任意精度）工作，
不需要也不应该为了线格式改内部类型：序列化只发生在 JSON 出口
（``when_used="json"``）。``model_dump(mode="python")`` 保持 int，
``model_dump(mode="json")`` 为十进制字符串；真值比较语义不变。
"""

from __future__ import annotations

import re
from typing import Annotated, Any

from pydantic import BeforeValidator, PlainSerializer

#: ``BIGINT UNSIGNED`` 上限（`26`）。
UINT64_MAX: int = 2**64 - 1

#: 十进制整数：允许 0 与无前导零的正整数；拒绝符号、空白、小数点、指数。
_DECIMAL_RE = re.compile(r"^(0|[1-9][0-9]*)$")


def parse_revision_str(raw: Any) -> int:
    """把线格式 revision（JSON 整数或十进制字符串）解析为内部 ``int``。

    供 DTO 校验与 ``If-Match`` 头解析复用（头值先去掉引号/空白再传入）。
    非法输入抛 ``ValueError``（Pydantic 会转成校验错误 → 422）。
    """
    if isinstance(raw, bool):
        # bool 是 int 子类：不先拦会把 true 当成 revision=1
        raise ValueError("revision 不能是布尔值")
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str):
        if not _DECIMAL_RE.fullmatch(raw):
            raise ValueError("revision 必须是正十进制字符串（无前导零/符号）")
        value = int(raw)
    else:
        raise ValueError("revision 必须是整数或十进制字符串")
    if value < 0 or value > UINT64_MAX:
        raise ValueError("revision 超出 BIGINT UNSIGNED 范围")
    return value


def _parse_revision_value(value: Any) -> int:
    return parse_revision_str(value)


#: 对外 DTO 的行修订号 / 序号类型：输入 int|str，内部 int，JSON 输出十进制字符串。
#:
#: 用法：``revision: RevisionInt``、``revision: RevisionInt | None = None``、
#: ``expected_revision: RevisionInt = Field(ge=1)``。
RevisionInt = Annotated[
    int,
    BeforeValidator(_parse_revision_value),
    PlainSerializer(lambda v: str(v), return_type=str, when_used="json"),
]

__all__ = ["RevisionInt", "UINT64_MAX", "parse_revision_str"]
