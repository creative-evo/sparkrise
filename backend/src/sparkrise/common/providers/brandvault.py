"""brandvault AI 服务客户端（镜头级入库 / 检索 / 实拍混剪出片）。

brandvault 是内网独立服务（``content-marketing-agent`` 仓库），接口契约见其
``docs/openapi.json`` 与 ``docs/sparkrise-integration.md``。本模块只做三件事：
协议（Bearer 鉴权、JSON）、超时、**错误分类**——调用方只需关心「能不能重试」。

## 错误映射（brandvault 错误体：``{"error_code", "message", "retryable"}``）

| brandvault | 抛什么 | 重试 |
| --- | --- | --- |
| 422 ``E5010`` 素材不能用于出片（无授权 / 渠道不符 / 禁用词 / 检索不到） | ``ValidationError``（422，原文 message） | 否 |
| 400 ``E5001`` / 409 ``E5003`` / 422 ``E5004`` | ``ValidationError``（422） | 否 |
| 404 ``E5002`` | ``NotFoundError`` | 否 |
| 401 ``E5008`` | ``DependencyUnavailableError``（POLICY_MISSING：令牌配错） | 否（修配置） |
| 5xx / ``E5006`` / 网络错误 / 超时 | ``DependencyUnavailableError``（DEPENDENCY_TIMEOUT） | 是 |

brandvault 的 message 已是面向用户的中文，**原样透传**；不回显请求体、不记 URL。

## 启用条件

``brandvault_base_url`` 与 ``brandvault_api_token`` 都非空才算配置；
:func:`brandvault_config_problem` 返回 None 即可用。
"""

from __future__ import annotations

import os
import tempfile
from typing import Any

import httpx

from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("common.providers.brandvault")

#: 成片下载上限（与对象存储单对象上限一致）
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024


def _secret(value: Any) -> str:
    if value is None:
        return ""
    getter = getattr(value, "get_secret_value", None)
    return str(getter() if getter is not None else value).strip()


def brandvault_config_problem(settings: Settings) -> str | None:
    """配置是否齐全；返回缺什么（不含任何密钥值），齐全返回 None。"""
    if not (getattr(settings, "brandvault_base_url", "") or "").strip():
        return "brandvault_base_url 未配置"
    if not _secret(getattr(settings, "brandvault_api_token", None)):
        return "brandvault_api_token 未配置"
    return None


class BrandvaultClient:
    """无状态：每次调用自建 AsyncClient（与 ``openai_compatible`` 同一取舍）。"""

    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        problem = brandvault_config_problem(settings)
        if problem:
            raise DependencyUnavailableError(message=f"brandvault 未配置：{problem}",
                                             reason=ReasonCode.POLICY_MISSING)
        self._base = settings.brandvault_base_url.strip().rstrip("/")
        self._token = _secret(settings.brandvault_api_token)
        self._timeout = float(settings.brandvault_timeout_seconds)
        self._transport = transport

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._base, timeout=httpx.Timeout(self._timeout), transport=self._transport,
            headers={"Authorization": f"Bearer {self._token}"}, follow_redirects=False,
        )

    async def _request(self, method: str, path: str, *, json: Any = None) -> dict[str, Any]:
        try:
            async with self._client() as client:
                resp = await client.request(method, path, json=json)
        except httpx.HTTPError as exc:
            raise DependencyUnavailableError(
                message=f"AI 服务暂时不可用（{type(exc).__name__}）", reason=ReasonCode.DEPENDENCY_TIMEOUT,
            ) from exc
        return _parse(resp, path)

    # ------------------------------------------------------------ 品牌 / 入库
    async def upsert_brand(self, brand: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/ai/brands", json=brand)

    async def ingest(self, body: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/ai/assets/ingest", json=body)

    async def get_task(self, task_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/ai/tasks/{task_id}")

    async def get_asset(self, asset_uid: str) -> dict[str, Any]:
        return await self._request("GET", f"/ai/assets/{asset_uid}")

    # ------------------------------------------------------------ 检索
    async def search(self, body: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/ai/search", json=body)

    # ------------------------------------------------------------ 出片
    async def submit_edit(self, body: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/ai/edits", json=body)

    async def get_edit(self, edit_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/ai/edits/{edit_id}")

    async def download_edit_video(self, edit_id: str) -> str:
        """流式下载成片到临时文件，返回路径（调用方负责删除）。

        brandvault 用本地存储时直接回文件；用 OSS 时 307 到签名 URL——
        那种情况跟随一次重定向（目标是对象存储，不再带我们的令牌）。
        """
        fd, path = tempfile.mkstemp(prefix="bv-edit-", suffix=".mp4")
        os.close(fd)
        ok = False
        try:
            async with self._client() as client:
                url = f"/ai/edits/{edit_id}/video"
                async with client.stream("GET", url) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                        target = resp.headers["location"]
                        async with httpx.AsyncClient(timeout=httpx.Timeout(self._timeout),
                                                     transport=self._transport) as plain, \
                                plain.stream("GET", target) as redirected:
                            await _save(redirected, path, edit_id)
                    else:
                        await _save(resp, path, edit_id)
            ok = True
            return path
        except httpx.HTTPError as exc:
            raise DependencyUnavailableError(
                message=f"成片下载失败（{type(exc).__name__}）", reason=ReasonCode.DEPENDENCY_TIMEOUT,
            ) from exc
        finally:
            if not ok and os.path.exists(path):
                os.unlink(path)


async def _save(resp: httpx.Response, path: str, edit_id: str) -> None:
    if resp.status_code != 200:
        await resp.aread()
        _parse(resp, f"/ai/edits/{edit_id}/video")  # 统一错误分类；非 2xx 一定抛
        raise DependencyUnavailableError(message=f"成片下载返回 {resp.status_code}",
                                         reason=ReasonCode.DEPENDENCY_TIMEOUT)
    total = 0
    with open(path, "wb") as fh:
        async for block in resp.aiter_bytes(1 << 20):
            total += len(block)
            if total > MAX_DOWNLOAD_BYTES:
                raise ValidationError(message="成片超过 512 MiB 上限", reason=ReasonCode.VALIDATION_FAILED,
                                      http_status=422)
            fh.write(block)
    if total == 0:
        raise DependencyUnavailableError(message="成片为空文件，拒绝按成功处理",
                                         reason=ReasonCode.VALIDATION_FAILED)


def _parse(resp: httpx.Response, path: str) -> dict[str, Any]:
    try:
        body = resp.json()
    except ValueError:
        body = None
    if 200 <= resp.status_code < 300:
        if not isinstance(body, dict):
            raise DependencyUnavailableError(message="AI 服务返回的不是 JSON 对象",
                                             reason=ReasonCode.VALIDATION_FAILED)
        return body
    code = str((body or {}).get("error_code") or "") if isinstance(body, dict) else ""
    msg = str((body or {}).get("message") or "") if isinstance(body, dict) else ""
    retryable = bool((body or {}).get("retryable")) if isinstance(body, dict) else False
    log.warning(
        "brandvault 调用失败",
        extra=log_extra(event_name="brandvault.call.failed", http_status=resp.status_code,
                        error_type=code or "http_error", safe_reason=path.split("?")[0][:80]),
    )
    if resp.status_code == 401:
        raise DependencyUnavailableError(message="AI 服务鉴权失败（brandvault_api_token 配置错误）",
                                         reason=ReasonCode.POLICY_MISSING)
    if resp.status_code == 404:
        raise NotFoundError(message=msg or "AI 服务中不存在该对象")
    if resp.status_code >= 500 or retryable or code == "E5006":
        raise DependencyUnavailableError(message=msg or f"AI 服务暂时不可用（HTTP {resp.status_code}）",
                                         reason=ReasonCode.DEPENDENCY_TIMEOUT)
    raise ValidationError(message=msg or f"AI 服务拒绝了请求（HTTP {resp.status_code}）",
                          reason=ReasonCode.VALIDATION_FAILED, http_status=422)


__all__ = ["BrandvaultClient", "MAX_DOWNLOAD_BYTES", "brandvault_config_problem"]
