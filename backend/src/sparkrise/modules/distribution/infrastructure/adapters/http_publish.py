"""``distribution.publish`` 的平台发布适配器（骨架：需平台授权）。

## 契约来自哪里（不是猜的）

调用点在 ``modules/distribution/application/tasks.py:125``：

```python
produced = await await_result(
    port(
        publish_id=..., tenant_id=..., platform=task["platform"],
        platform_account_id=task["platform_account_id"],
        artifact_id=task["artifact_id"], title=task.get("title"),
        source_snapshot=task.get("source_snapshot"), payload=envelope.payload,
    )
)
outcome = PublishOutcome.model_validate(produced)   # ← 出口契约
```

``PublishOutcome``：``outcome_state ∈ {unknown, confirmed, failed, rejected}``
+ ``external_publish_id`` / ``published_url`` / ``error_code``。

## 为什么「不确定」必须返回 ``unknown`` 而不是 ``failed``

发布是**不可撤销的外部动作**：请求发出去但响应超时，作品可能已经上线。
返回 ``failed`` 会让运营再发一次 → **平台上出现两条一样的视频**。
``unknown`` 在 ``tasks.py`` 里只改状态、不重发，必须人工确认（这是设计给的
唯一正确出口）。所以：

| 情况 | 返回 |
| --- | --- |
| 2xx 且带平台作品 ID | ``confirmed`` |
| 4xx 平台明确拒绝（违规/未授权内容） | ``rejected`` |
| 4xx 鉴权失效（401/403） | ``failed``（没发出去，可以换 token 重发） |
| 5xx / 超时 / 连接错误 | ``unknown``（**可能已发出**） |

## 要跑起来需要什么

| 配置 | 说明 |
| --- | --- |
| ``SPARKRISE_DISTRIBUTION_BASE_URL`` | 平台网关基址（本仓不直连各家开放平台） |
| ``SPARKRISE_DISTRIBUTION_API_KEY`` | 网关凭据；**不进日志** |

逐平台 OAuth token 在 ``platform_account`` 表里（``platform_account_id``），
不在环境变量里——本适配器把它原样传给网关，由网关负责换取。
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urljoin

import httpx

from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.errors import ReasonCode, ValidationError
from sparkrise.common.external_ports import (
    CAP_DISTRIBUTION_PUBLISH,
    PortNotConfiguredError,
)
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("distribution.adapters.publish")

TASK_NAME_PUBLISH = "sr.distribution.publish.platform"

#: 平台返回「明确拒绝」的 HTTP 状态：其余 4xx 按鉴权/参数问题算 failed
_REJECT_STATUSES = frozenset({400, 409, 422})


class HttpPublishAdapter:
    """把一次发布转成网关 HTTP 调用。

    :raises PortNotConfiguredError: 缺 base_url / api_key
    """

    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        base_url = (settings.distribution_base_url or "").strip()
        api_key = _secret(settings.distribution_api_key)
        if not base_url or not api_key:
            raise PortNotConfiguredError(CAP_DISTRIBUTION_PUBLISH, task_name=TASK_NAME_PUBLISH)
        self._base_url = base_url.rstrip("/") + "/"
        self._api_key = api_key
        # 发布是长动作（平台转码/审核），超时比普通调用放长一倍
        self._timeout = float(settings.adapter_http_timeout_seconds) * 2
        self._client = client

    async def __call__(
        self,
        *,
        publish_id: str,
        tenant_id: str,
        platform: str,
        platform_account_id: str,
        artifact_id: str,
        title: str | None = None,
        source_snapshot: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not platform or not artifact_id:
            raise ValidationError(
                message="发布缺少 platform 或 artifact_id",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        body = {
            "publish_id": publish_id,
            "tenant_id": tenant_id,
            "platform": platform,
            "platform_account_id": platform_account_id,
            "artifact_id": artifact_id,
            "title": title,
            # 只传白名单字段：source_snapshot 是客户端快照，可能含无关 PII
            "snapshot": {
                k: v
                for k, v in (source_snapshot or {}).items()
                if k in {"ratio", "cover_key", "tags", "scheduled_at"}
            },
        }

        client = self._client or httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout), follow_redirects=False
        )
        owns = self._client is None
        try:
            response = await client.post(
                urljoin(self._base_url, "publish"),
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Idempotency-Key": f"publish:{publish_id}",
                },
                json=body,
            )
        except httpx.HTTPError as exc:
            # 不知道发没发出去 → unknown（禁止重发，须人工确认）
            log.warning(
                "发布请求结果未知（不重发，需确认）",
                extra=log_extra(
                    event_name="distribution.publish.unknown",
                    operation_id=publish_id,
                    error_type=type(exc).__name__,
                ),
            )
            return _outcome("unknown", error_code=f"transport:{type(exc).__name__}")
        finally:
            if owns:
                await client.aclose()

        return self._interpret(response, publish_id=publish_id)

    # ---- 响应 → 契约 ------------------------------------------------

    def _interpret(self, response: httpx.Response, *, publish_id: str) -> dict[str, Any]:
        status = response.status_code
        if 200 <= status < 300:
            data = _json_or_empty(response)
            external_id = _str(data.get("external_publish_id")) or _str(
                data.get("post_id")
            )
            if not external_id:
                # 200 但没有平台作品 ID：不能报 confirmed（会写一个空凭据到库里）
                log.warning(
                    "发布返回 2xx 但缺平台作品 ID，按 unknown 处理",
                    extra=log_extra(
                        event_name="distribution.publish.no_external_id",
                        operation_id=publish_id,
                    ),
                )
                return _outcome("unknown", error_code="missing_external_id")
            return _outcome(
                "confirmed",
                external_publish_id=external_id,
                published_url=_str(data.get("published_url")),
            )
        if status in {401, 403}:
            # 鉴权失效：明确没发出去 → 可修配置后重试
            return _outcome("failed", error_code=f"platform_unauthorized:{status}")
        if status in _REJECT_STATUSES:
            data = _json_or_empty(response)
            return _outcome(
                "rejected",
                error_code=_str(data.get("error_code")) or f"rejected:{status}",
            )
        if status >= 500:
            # 5xx：网关可能已经把请求转给平台了 → unknown
            return _outcome("unknown", error_code=f"platform_{status}")
        return _outcome("failed", error_code=f"platform_{status}")


def _outcome(
    state: str,
    *,
    external_publish_id: str | None = None,
    published_url: str | None = None,
    error_code: str | None = None,
) -> dict[str, Any]:
    return {
        "outcome_state": state,
        "external_publish_id": external_publish_id,
        "published_url": published_url,
        "error_code": error_code,
    }


def _json_or_empty(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _str(value: Any) -> str | None:
    if value is None or value == "":
        return None
    return str(value)


def _secret(value: Any) -> str:
    if value is None:
        return ""
    getter = getattr(value, "get_secret_value", None)
    return str(getter() if getter is not None else value).strip()


__all__ = ["HttpPublishAdapter", "TASK_NAME_PUBLISH"]
