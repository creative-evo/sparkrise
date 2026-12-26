"""``asset.transcribe`` 的 HTTP ASR 适配器（骨架：需真实 ASR 服务）。

## 契约来自哪里（不是猜的）

调用点在 ``modules/asset/application/tasks.py:181``：

```python
port_result = await await_result(
    port(asset_id=..., asset_version_id=..., payload=envelope.payload)
)
text = port_result.get("text")            # 或直接返回字符串
degrade = dict(port_result.get("degrade") or {})
```

``text`` 空 → 调用方按 ``transcript_empty`` 标失败（**不可重试**），
所以本适配器在「转写确实没出字」时返回空串，而不是抛错。

## 要跑起来需要什么

| 配置 | 说明 |
| --- | --- |
| ``SPARKRISE_ASR_BASE_URL`` | OpenAI 兼容网关基址（自动拼 ``/audio/transcriptions``） |
| ``SPARKRISE_ASR_API_KEY`` | 供应商标识；**不进日志** |
| 媒体解析器（``source_resolver``） | ``(asset_id, asset_version_id) → 可下载 URL`` |

第三项**没有配置项**，必须由装配方注入：worker 拿到的是
``asset_id`` / ``asset_version_id``，而音视频字节在对象存储里；
``common/storage`` 只提供**预签名**（不提供下载客户端），所以由装配方把
``storage.presign_get`` 包成一个 resolver 传进来。未注入 → 抛
:class:`PortNotConfiguredError`（**不是**「返回空文本」——那会让素材被标成
`transcript_empty` 且不重试，用户永远等不到转写）。

## 为什么不在适配器里读对象存储

``24`` §15：parse/render/import 协调器是「受审用途的可信文件协调器」，
不在持 Secret 的进程里做不可信解码；凭据面越小越好。适配器只发一个
HTTP 请求 + 上传已拿到的字节流。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urljoin

import httpx

from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ReasonCode,
)
from sparkrise.common.external_ports import CAP_ASSET_TRANSCRIBE, PortNotConfiguredError
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("asset.adapters.asr")

TASK_NAME_PARSE = "sr.asset.parse.media"

#: ``(asset_id, asset_version_id) -> 可下载 URL``
SourceResolver = Callable[[str, str], Awaitable[str]]

#: 单次转写的媒体大小上限（超过说明投错了字段，不该拿一个 2GB 视频去 ASR）
MAX_MEDIA_BYTES = 200 * 1024 * 1024

#: 默认模型名（OpenAI 兼容网关普遍支持 whisper-1）
DEFAULT_MODEL = "whisper-1"


class HttpAsrAdapter:
    """调用 OpenAI 兼容的 ``/audio/transcriptions``。

    :raises PortNotConfiguredError: 构造时缺 ``asr_base_url`` / ``asr_api_key``
    """

    def __init__(
        self,
        settings: Settings,
        *,
        source_resolver: SourceResolver | None = None,
        client: httpx.AsyncClient | None = None,
        model: str | None = None,
    ) -> None:
        base_url = (settings.asr_base_url or "").strip()
        api_key = _secret(settings.asr_api_key)
        if not base_url or not api_key:
            raise PortNotConfiguredError(CAP_ASSET_TRANSCRIBE, task_name=TASK_NAME_PARSE)
        self._base_url = base_url.rstrip("/") + "/"
        self._api_key = api_key
        self._timeout = float(settings.adapter_http_timeout_seconds)
        self._resolver = source_resolver
        self._client = client
        self._model = model or DEFAULT_MODEL

    async def __call__(
        self,
        *,
        asset_id: str,
        asset_version_id: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """转写一个素材版本，返回 ``{"text": ..., "degrade": {...}}``。"""
        if self._resolver is None:
            # 没有媒体解析器就取不到字节；必须显式失败而不是返回空文本
            raise PortNotConfiguredError(CAP_ASSET_TRANSCRIBE, task_name=TASK_NAME_PARSE)

        if getattr(self._resolver, "requires_tenant", False):
            url = await self._resolver(asset_id, asset_version_id, tenant_id=(payload or {}).get("_tenant_id"))
        else:
            url = await self._resolver(asset_id, asset_version_id)
        if not url:
            raise DependencyUnavailableError(
                message="素材下载地址解析为空：无法转写",
                reason=ReasonCode.POLICY_MISSING,
            )
        media = await self._download(url)
        text = await self._transcribe(media, asset_id=asset_id, url=url)

        log.info(
            "转写完成",
            extra=log_extra(
                event_name="asset.transcribe.done",
                operation_id=asset_id,
                safe_reason=f"chars={len(text)}",
            ),
        )
        return {
            "text": text,
            # degrade 由调用方落 ``asset_parse_task.degrade``：这里如实说明
            # 「用了什么模型」，不编造质量分级
            "degrade": {"transcribing": "asr", "model": self._model},
        }

    async def _download(self, url: str) -> bytes:
        client = self._client or httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout), follow_redirects=False
        )
        owns = self._client is None
        try:
            response = await client.get(url)
            if response.status_code != 200:
                raise DependencyUnavailableError(
                    message=f"素材下载失败（HTTP {response.status_code}）",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            body = response.content
            if len(body) > MAX_MEDIA_BYTES:
                raise DependencyUnavailableError(
                    message="素材超过 ASR 上限（200 MiB）",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            return body
        except httpx.HTTPError as exc:
            raise DependencyUnavailableError(
                message=f"素材下载失败（{type(exc).__name__}）",
                reason=ReasonCode.DEPENDENCY_TIMEOUT,
            ) from exc
        finally:
            if owns:
                await client.aclose()

    async def _transcribe(self, media: bytes, *, asset_id: str, url: str) -> str:
        filename = url.rsplit("/", 1)[-1].split("?")[0] or "media.bin"
        client = self._client or httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout), follow_redirects=False
        )
        owns = self._client is None
        try:
            response = await client.post(
                urljoin(self._base_url, "audio/transcriptions"),
                headers={"Authorization": f"Bearer {self._api_key}"},
                files={"file": (filename, media, "application/octet-stream")},
                data={"model": self._model},
            )
        except httpx.HTTPError as exc:
            # **只报类型**：httpx 的异常 repr 可能带 URL（含签名参数）
            raise DependencyUnavailableError(
                message=f"ASR 服务不可用（{type(exc).__name__}）",
                reason=ReasonCode.DEPENDENCY_TIMEOUT,
            ) from exc
        finally:
            if owns:
                await client.aclose()

        if response.status_code >= 400:
            # 不回显 response.text：供应商错误体可能回显请求内容（音频元数据）
            raise DependencyUnavailableError(
                message=f"ASR 服务返回 {response.status_code}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise DependencyUnavailableError(
                message="ASR 服务返回的不是 JSON",
                reason=ReasonCode.VALIDATION_FAILED,
            ) from exc
        text = body.get("text") if isinstance(body, dict) else None
        return str(text or "")


def _secret(value: Any) -> str:
    """``SecretStr`` / ``str`` 统一取值（只在这里取，别处不得出现明文）。"""
    if value is None:
        return ""
    getter = getattr(value, "get_secret_value", None)
    return str(getter() if getter is not None else value).strip()


__all__ = ["HttpAsrAdapter", "SourceResolver", "TASK_NAME_PARSE"]
