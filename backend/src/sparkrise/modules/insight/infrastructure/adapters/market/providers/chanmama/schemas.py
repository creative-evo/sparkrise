"""蝉妈妈 Skill 全接口 v1.3 的**信封**解析（`62` §0.1 / §0.2）。

信封形状（材料 §2，示意值）：

```json
{
  "rid": "...",
  "code": 0,
  "msg": "success",
  "data": {
    "data": { ... 业务体（= 材料里的 data.data） ... },
    "remaining_ai_score": 679,
    "remaining_ai_score_decimal": "679.71",
    "call_session": {
      "status": "available", "session_id": "...", "call_count": 1,
      "remind_at": 50, "notify": false
    }
  }
}
```

## 设计取舍

- **信封严格、业务体宽松**：信封字段缺/类型错 = ``MalformedEnvelopeError``
  （不重试、不进映射）；业务体（中文键）由 ``mapper`` 白名单逐键取，
  未用字段（评论/画像/带货/销售额）在映射前丢弃——**不会**因为供应商
  多返回了字段就把它们带进任何持久层或 DTO。
- **``call_count`` 可空**：材料 §0.2 明确「invalid/unavailable 或
  call_count=null 显示计数未知，禁止重建会话绕过」。``None`` 原样保留。
- **``session_id`` 只在内存/加密引用里，绝不外泄**：这里只取摘要给
  ``session_summary``；原始 ``session_id`` 只由 ``client`` 在请求头使用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

#: 响应体上限（62：限制体积；超限直接判 malformed，不读入映射）
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class MalformedEnvelopeError(Exception):
    """信封不合法（坏 JSON/缺 data/类型错/超大）。**不重试**。"""


@dataclass(frozen=True)
class SessionSummary:
    status: str = "available"
    call_count: int | None = None
    remind_at: int | None = None
    notify: bool = False
    reminder_text: str | None = None
    #: 原始 session_id **只在 client 内部流转**，不进摘要对外传输的 repr
    session_id: str | None = field(default=None, repr=False, compare=False)

    @property
    def count_known(self) -> bool:
        return self.call_count is not None

    def public(self) -> dict[str, Any]:
        """脱敏摘要（不含 session_id）——进回执/查询详情的就是这一份。"""
        out: dict[str, Any] = {
            "status": self.status,
            "call_count": self.call_count,
            "remind_at": self.remind_at,
            "notify": self.notify,
        }
        if self.reminder_text is not None:
            out["reminder_text"] = self.reminder_text
        return out


@dataclass(frozen=True)
class ChanmamaEnvelope:
    """:class:`parse_envelope` 的解析结果（``data.data`` 保持原样给 mapper）。"""

    rid: str | None
    code: int
    msg: str
    business: Any
    remaining_ai_score_decimal: str | None
    session: SessionSummary | None


def _require_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise MalformedEnvelopeError(f"信封字段 {name} 必须是整数")
    return value


def parse_envelope(body: Any) -> ChanmamaEnvelope:
    """解析供应商响应 JSON（``body`` 必须是 dict）。"""
    if not isinstance(body, dict):
        raise MalformedEnvelopeError("供应商响应不是 JSON 对象")
    if "code" not in body:
        raise MalformedEnvelopeError("供应商响应缺 code")
    code = _require_int(body.get("code"), "code")
    msg = body.get("msg")
    if msg is None:
        msg = ""
    if not isinstance(msg, str):
        raise MalformedEnvelopeError("信封字段 msg 必须是字符串")

    raw_rid = body.get("rid")
    rid = raw_rid if isinstance(raw_rid, str) else None

    data = body.get("data")
    if code == 0:
        if not isinstance(data, dict):
            raise MalformedEnvelopeError("供应商响应缺 data 对象")
        if "data" not in data:
            raise MalformedEnvelopeError("供应商响应缺 data.data")
    elif not isinstance(data, dict):
        # 错误信封（52000/-1 等）可能没有 data 或 data 为 null——仍可读 code/msg
        data = {}
    business = data.get("data")

    score_dec = data.get("remaining_ai_score_decimal")
    score = score_dec if isinstance(score_dec, str) else None

    session: SessionSummary | None = None
    raw_session = data.get("call_session")
    if isinstance(raw_session, dict):
        raw_count = raw_session.get("call_count")
        raw_remind = raw_session.get("remind_at")
        status = raw_session.get("status")
        raw_session_id = raw_session.get("session_id")
        reminder = raw_session.get("reminder")
        session = SessionSummary(
            status=status if isinstance(status, str) and status else "unavailable",
            call_count=raw_count if isinstance(raw_count, int) and not isinstance(raw_count, bool) else None,
            remind_at=raw_remind if isinstance(raw_remind, int) and not isinstance(raw_remind, bool) else None,
            notify=raw_session.get("notify") is True,
            reminder_text=reminder if isinstance(reminder, str) else None,
            session_id=raw_session_id if isinstance(raw_session_id, str) else None,
        )

    return ChanmamaEnvelope(
        rid=rid,
        code=code,
        msg=msg,
        business=business,
        remaining_ai_score_decimal=score,
        session=session,
    )


__all__ = [
    "ChanmamaEnvelope",
    "MAX_RESPONSE_BYTES",
    "MalformedEnvelopeError",
    "SessionSummary",
    "parse_envelope",
]
