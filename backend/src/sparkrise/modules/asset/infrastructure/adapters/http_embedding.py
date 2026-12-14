"""``asset.embed`` 的 HTTP 向量化适配器（骨架：需向量模型服务）。

## 当前状态：**本仓还没有调用点**

``grep -rn "CAP_ASSET_EMBED"`` 只命中 ``common/external_ports.py`` 的定义：
``asset.parse`` 目前只切块落 ``asset_chunk``，没有「写向量」这一步
（``asset_chunk`` 的向量列由 Qdrant 侧承载，见 `asset_index_version`
的 ``physical_collection`` 蓝绿设计）。

所以本适配器先按**最可能的契约**实现并注册：

```python
vectors = await port(texts=["...", "..."])          # list[list[float]]
```

等到真正接入调用点时，若契约不同（例如要传 ``asset_uid``/``point_id``），
只需在 ``__call__`` 上加参数——**注册名不变**，装配不受影响。

## 要跑起来需要什么

| 配置 | 说明 |
| --- | --- |
| ``SPARKRISE_EMBED_BASE_URL`` | OpenAI 兼容网关基址（自动拼 ``/embeddings``） |
| ``SPARKRISE_EMBED_API_KEY`` | 供应商凭据；**不进日志** |
| ``SPARKRISE_EMBED_MODEL`` | 模型名（如 ``bge-m3`` / ``text-embedding-3-small``） |

三者缺任一 → 构造期抛 :class:`PortNotConfiguredError`（未配置就不注册，
调用点拿到 ``None`` 后按既有的显式失败路径处理）。

## 为什么维度要校验

向量维度写错（例如 1024 的集合里写 1536 维）在 Qdrant 侧是**静默接受或整批失败**
两种极端，而调用方无法区分。所以适配器在返回前校验：
所有向量长度一致、都是有限数（``NaN``/``Inf`` 会让余弦相似度全变 NaN，
检索结果看起来「有」但全是垃圾）。
"""

from __future__ import annotations

import math
from typing import Any
from urllib.parse import urljoin

import httpx

from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.external_ports import CAP_ASSET_EMBED, PortNotConfiguredError
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("asset.adapters.embedding")

TASK_NAME_PARSE = "sr.asset.parse.media"

#: 单次请求最多多少条文本（网关普遍有 input 数量上限）
MAX_BATCH = 256


class HttpEmbeddingAdapter:
    """调用 OpenAI 兼容的 ``/embeddings``。

    :raises PortNotConfiguredError: 缺 base_url / api_key / model 任一
    """

    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.AsyncClient | None = None,
        max_batch: int = MAX_BATCH,
    ) -> None:
        base_url = (settings.embed_base_url or "").strip()
        api_key = _secret(settings.embed_api_key)
        model = (settings.embed_model or "").strip()
        if not base_url or not api_key or not model:
            raise PortNotConfiguredError(CAP_ASSET_EMBED, task_name=TASK_NAME_PARSE)
        self._base_url = base_url.rstrip("/") + "/"
        self._api_key = api_key
        self._model = model
        self._timeout = float(settings.adapter_http_timeout_seconds)
        self._client = client
        self._max_batch = int(max_batch)

    async def __call__(
        self, *, texts: list[str] | None = None, **kwargs: Any
    ) -> list[list[float]]:
        """``texts`` → 向量；空输入返回空列表（不该被当成错误）。"""
        return await self.embed(list(texts or []))

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if len(texts) > self._max_batch:
            raise ValidationError(
                message=f"单次向量化条数超过上限 {self._max_batch}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        cleaned = [str(t) for t in texts]
        if any(not t.strip() for t in cleaned):
            # 空串向量化：模型会返回一个「什么都没说」的向量，
            # 它会在检索里稳定命中，等于给知识库投毒
            raise ValidationError(
                message="存在空文本，拒绝向量化（空向量会被稳定检索命中）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        payload = await self._post(cleaned)
        vectors = self._parse(payload, expected=len(cleaned))
        log.info(
            "向量化完成",
            extra=log_extra(
                event_name="asset.embed.done",
                safe_reason=f"n={len(vectors)} dim={len(vectors[0]) if vectors else 0}",
            ),
        )
        return vectors

    async def _post(self, texts: list[str]) -> Any:
        client = self._client or httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout), follow_redirects=False
        )
        owns = self._client is None
        try:
            response = await client.post(
                urljoin(self._base_url, "embeddings"),
                headers={"Authorization": f"Bearer {self._api_key}"},
                json={"model": self._model, "input": texts},
            )
        except httpx.HTTPError as exc:
            raise DependencyUnavailableError(
                message=f"向量服务不可用（{type(exc).__name__}）",
                reason=ReasonCode.DEPENDENCY_TIMEOUT,
            ) from exc
        finally:
            if owns:
                await client.aclose()

        if response.status_code >= 400:
            raise DependencyUnavailableError(
                message=f"向量服务返回 {response.status_code}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        try:
            return response.json()
        except ValueError as exc:
            raise DependencyUnavailableError(
                message="向量服务返回的不是 JSON",
                reason=ReasonCode.VALIDATION_FAILED,
            ) from exc

    @staticmethod
    def _parse(payload: Any, *, expected: int) -> list[list[float]]:
        if not isinstance(payload, dict):
            raise DependencyUnavailableError(
                message="向量服务返回结构不合法（期望对象）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        data = payload.get("data")
        if not isinstance(data, list):
            raise DependencyUnavailableError(
                message="向量服务返回缺少 data 数组",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if len(data) != expected:
            # 数量对不上：错位入库会让 chunk 与向量永久错配，宁可整批失败
            raise DependencyUnavailableError(
                message=f"向量数量不符（期望 {expected}，收到 {len(data)}）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        vectors: list[list[float]] = []
        for item in data:
            raw = item.get("embedding") if isinstance(item, dict) else None
            if not isinstance(raw, list) or not raw:
                raise DependencyUnavailableError(
                    message="向量服务返回的 embedding 不是非空数组",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            values = [float(v) for v in raw]
            if not all(math.isfinite(v) for v in values):
                raise DependencyUnavailableError(
                    message="向量含 NaN/Inf（会让相似度全部失效）",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            vectors.append(values)
        dims = {len(v) for v in vectors}
        if len(dims) != 1:
            raise DependencyUnavailableError(
                message=f"同批向量维度不一致：{sorted(dims)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        return vectors


def _secret(value: Any) -> str:
    if value is None:
        return ""
    getter = getattr(value, "get_secret_value", None)
    return str(getter() if getter is not None else value).strip()


__all__ = ["HttpEmbeddingAdapter", "MAX_BATCH"]
