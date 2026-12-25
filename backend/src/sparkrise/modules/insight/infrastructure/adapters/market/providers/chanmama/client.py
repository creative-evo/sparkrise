"""蝉妈妈三端点客户端（session → execute；permission/list）。

## 流程（`62` §0.2）

1. ``POST /session`` ``{create_request_id}`` → ``data.session_id``（32 hex），
   后续请求带 ``X-CMM-Session-Id``；session 与业务会话/SQL Session/任务原 call 分离。
2. ``POST /execute`` ``{api, query}`` → 信封（见 ``schemas.parse_envelope``）。
3. ``GET /permission/list?intent=...`` 查可用能力与周期限制。

## 真实外呼闸

``ChanmamaClient`` 只在 ``allow_real_calls=True`` 时才真正发请求；默认
``False`` 时 ``execute`` 直接抛 :class:`RealCallsDisabledError`——本轮不
发任何真实供应商调用（用户裁决），离线测试通过 ``transport`` 注入假响应。

## 不做什么

- 不自动重试付费调用（``unknown``/超时只查原 call）；
- 不串联 85/86/87（阻塞能力默认关闭）；
- 不把 ``session_id`` 写进任何返回值（只回摘要）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import httpx

from sparkrise.modules.insight.infrastructure.adapters.market.common.http_guard import (
    OutboundGuardError,
    guarded_request,
)
from sparkrise.modules.insight.infrastructure.adapters.market.providers.chanmama import (
    auth,
)
from sparkrise.modules.insight.infrastructure.adapters.market.providers.chanmama.schemas import (
    ChanmamaEnvelope,
    MalformedEnvelopeError,
    parse_envelope,
)


class RealCallsDisabledError(Exception):
    """真实外呼闸关闭（默认）——不发网络请求。"""


class ProviderTransportError(Exception):
    """传输层故障/超时（结果未知，不是业务失败）。"""

    def __init__(self, timed_out: bool = False) -> None:
        super().__init__("供应商传输超时" if timed_out else "供应商传输失败")
        self.timed_out = timed_out


@dataclass(frozen=True)
class CallRecord:
    """一次出站调用的脱敏回执（落 ``insight_market_call`` 的原料）。"""

    api: str
    endpoint: str
    http_status: int
    envelope_code: int | None
    #: 传输层已能确定的分类（malformed）；其余交给 error_classifier 按 code/msg
    classification: str | None = None
    msg: str = ""
    business_shape: str | None = None
    business: Any = None
    remaining_credits: str | None = None
    session: dict[str, Any] | None = None
    session_id: str | None = field(default=None, repr=False)
    http_headers: dict[str, str] | None = None


#: 允许调用的 api 白名单（首期只这些；85/86/87 不在）
ALLOWED_APIS: frozenset[str] = frozenset(
    {
        "video_library_custom_search_video",  # #76
        "video_detail_info",  # #80
        "video_rank_period",  # #83
        "video_golden_three_second_rank",  # #84
        "video_search",  # #7
        "author_category_search",  # #2
    }
)

#: 各端点单次调用的积分上限（用于预占，材料记录基础 search 常 0、其余约 1~30 分）
ENDPOINT_CREDIT_CEILING: dict[str, int] = {
    "video_detail_info": 10,
    "video_library_custom_search_video": 10,
    "video_rank_period": 10,
    "video_golden_three_second_rank": 10,
    "video_search": 1,
    "author_category_search": 1,
}


class ChanmamaClient:
    """三端点客户端；凭据经 ``MarketCredentialPort`` 只读取得。"""

    def __init__(
        self,
        credential_port: Any,
        *,
        allow_real_calls: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._credential = credential_port
        self._allow = allow_real_calls
        self._transport = transport
        self._timeout = timeout_seconds

    async def create_session(self, create_request_id: str) -> str:
        """``POST /session`` → ``session_id``（只回内存，不写日志）。"""
        if not self._allow:
            raise RealCallsDisabledError()
        headers = auth.build_headers(self._credential)
        try:
            resp = await guarded_request(
                method="POST",
                path="/session",
                headers=headers,
                json_body={"create_request_id": create_request_id},
                timeout_seconds=self._timeout,
                transport=self._transport,
            )
        except OutboundGuardError as exc:
            raise ProviderTransportError(timed_out=False) from exc
        if resp.timed_out:
            raise ProviderTransportError(timed_out=True)
        envelope = self._parse(resp.body)
        sid = envelope.session.session_id if envelope.session else None
        if not sid:
            raise MalformedEnvelopeError("session 响应缺 session_id")
        return sid

    async def execute(
        self,
        *,
        api: str,
        query: dict[str, Any],
        session_id: str | None,
    ) -> CallRecord:
        """``POST /execute`` → 信封解析后的 :class:`CallRecord`。"""
        if api not in ALLOWED_APIS:
            raise OutboundGuardError(f"api 不在白名单：{api}")
        if not self._allow:
            raise RealCallsDisabledError()
        headers = auth.build_headers(self._credential, session_id=session_id)
        try:
            resp = await guarded_request(
                method="POST",
                path="/execute",
                headers=headers,
                json_body={"api": api, "query": query},
                timeout_seconds=self._timeout,
                transport=self._transport,
            )
        except OutboundGuardError as exc:
            raise ProviderTransportError(timed_out=False) from exc
        if resp.timed_out:
            raise ProviderTransportError(timed_out=True)
        try:
            envelope = self._parse(resp.body)
        except MalformedEnvelopeError:
            return CallRecord(
                api=api,
                endpoint="/execute",
                http_status=resp.status_code,
                envelope_code=None,
                classification="malformed",
                business_shape=None,
                business=None,
            )
        shape = (
            "list"
            if isinstance(envelope.business, list)
            else "dict"
            if isinstance(envelope.business, dict)
            else None
            if envelope.business is None
            else "other"
        )
        return CallRecord(
            api=api,
            endpoint="/execute",
            http_status=resp.status_code,
            envelope_code=envelope.code,
            msg=envelope.msg,
            business_shape=shape,
            business=envelope.business,
            remaining_credits=envelope.remaining_ai_score_decimal,
            session=envelope.session.public() if envelope.session else None,
            session_id=envelope.session.session_id if envelope.session else None,
        )

    def _parse(self, body: bytes) -> ChanmamaEnvelope:
        import json

        try:
            decoded = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise MalformedEnvelopeError("供应商响应不是合法 JSON") from None
        return parse_envelope(decoded)


__all__ = [
    "ALLOWED_APIS",
    "CallRecord",
    "ChanmamaClient",
    "ENDPOINT_CREDIT_CEILING",
    "ProviderTransportError",
    "RealCallsDisabledError",
]
