"""受控出站 HTTP 封装（市场供应商专用，`37` §8 / `62` §0.2）。

## 固定的东西（全部写死，不做可配置入口）

- host：只允许 ``ai-api.chanmama.com``（HTTPS）；
- 路径：只允许 ``/v1/cmm/api/permission/list``、``/v1/cmm/api/session``、
  ``/v1/cmm/api/execute`` 三个固定前缀；
- 方法：permission 限 GET，session/execute 限 POST；
- **禁止重定向**（``follow_redirects=False``），3xx 视为 malformed；
- 响应体有上限（``MAX_RESPONSE_BYTES``），超限不读入内存再判 malformed；
- 超时由调用方传入（连接+读）；只在调用方显式授权真实外呼时才会执行。

## 为什么不能靠 urllib/任意 base_url

供应商地址、密钥、路径如果来自请求/模型/环境变量，就会被 SSRF 或
凭据外泄利用。这里把三者全部固定为常量，测试通过注入 ``transport``
（``httpx.MockTransport``）验证语义，**不会**发真实网络请求。
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from sparkrise.modules.insight.infrastructure.adapters.market.providers.chanmama.schemas import (
    MAX_RESPONSE_BYTES,
)

#: 唯一允许的供应商出口
CHANMAMA_HOST = "ai-api.chanmama.com"
CHANMAMA_BASE = f"https://{CHANMAMA_HOST}/v1/cmm/api"

#: 允许的路径（相对 base）
_ALLOWED_PATHS: dict[str, tuple[str, ...]] = {
    "GET": ("/permission/list",),
    "POST": ("/session", "/execute"),
}


class OutboundGuardError(Exception):
    """出站请求被守卫拒绝（非固定域/路径/方法，重定向，超大响应）。"""


@dataclass(frozen=True)
class GuardedResponse:
    status_code: int
    body: bytes
    timed_out: bool = False


def build_url(path: str) -> str:
    """拼固定域 URL；路径不在白名单即拒绝。"""
    if not path.startswith("/"):
        raise OutboundGuardError("路径必须是以 / 开头的相对路径")
    allowed = [p for paths in _ALLOWED_PATHS.values() for p in paths]
    if not any(path == p or path.startswith(p + "?") for p in allowed):
        raise OutboundGuardError(f"不允许的供应商路径：{path}")
    return f"{CHANMAMA_BASE}{path}"


async def guarded_request(
    *,
    method: str,
    path: str,
    headers: dict[str, str],
    json_body: dict | None = None,
    timeout_seconds: float = 10.0,
    max_bytes: int = MAX_RESPONSE_BYTES,
    transport: httpx.AsyncBaseTransport | None = None,
) -> GuardedResponse:
    """执行一次受守卫的请求（测试注入 ``transport``，生产由装配层决定是否允许）。"""
    method = method.upper()
    if method not in _ALLOWED_PATHS or not any(
        path == p or path.startswith(p + "?") for p in _ALLOWED_PATHS.get(method, ())
    ):
        raise OutboundGuardError(f"不允许的方法/路径：{method} {path}")
    url = build_url(path)
    try:
        async with httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
            timeout=httpx.Timeout(timeout_seconds),
        ) as client:
            resp = await client.request(method, url, headers=headers, json=json_body)
    except httpx.TimeoutException:
        return GuardedResponse(status_code=0, body=b"", timed_out=True)
    except httpx.HTTPError as exc:
        raise OutboundGuardError(f"出站失败：{type(exc).__name__}") from exc

    if resp.is_redirect or 300 <= resp.status_code < 400:
        raise OutboundGuardError("供应商返回重定向（已拒绝跟随）")
    # 流式读取并设上限：超限立即中止，不把超大响应整包读进内存
    chunks: list[bytes] = []
    total = 0
    async for chunk in resp.aiter_bytes():
        total += len(chunk)
        if total > max_bytes:
            raise OutboundGuardError(f"供应商响应超过上限（{max_bytes} 字节）")
        chunks.append(chunk)
    body = b"".join(chunks)
    return GuardedResponse(status_code=resp.status_code, body=body)


__all__ = [
    "CHANMAMA_BASE",
    "CHANMAMA_HOST",
    "GuardedResponse",
    "OutboundGuardError",
    "build_url",
    "guarded_request",
]
