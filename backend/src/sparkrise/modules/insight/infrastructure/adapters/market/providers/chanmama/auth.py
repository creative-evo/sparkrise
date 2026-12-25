"""凭据与请求头构造（`31` §29 只读 Secret；**不读 ENV / 不写日志**）。

``Authorization: Bearer <secret>`` 只在此处按需拼进请求头；``X-CMM-Session-Id``
由 session 流程返回后仅在内存传递，不进入公开 DTO / 日志 / repr。
"""

from __future__ import annotations

from sparkrise.modules.insight.application.ports.market_credential import (
    MarketCredentialPort,
)

PROVIDER_NAME = "chanmama"


def build_headers(
    credential: MarketCredentialPort,
    *,
    provider: str = PROVIDER_NAME,
    session_id: str | None = None,
    content_type: bool = True,
) -> dict[str, str]:
    """构造请求头；凭据缺失时 :class:`CredentialUnavailableError` 由端口抛出。"""
    secret = credential.read(provider)
    headers: dict[str, str] = {"Authorization": f"Bearer {secret}"}
    if content_type:
        headers["Content-Type"] = "application/json; charset=utf-8"
    if session_id:
        headers["X-CMM-Session-Id"] = session_id
    return headers


__all__ = ["PROVIDER_NAME", "build_headers"]
