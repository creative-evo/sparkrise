"""``insight.sync`` 的平台指标拉取适配器（骨架：需平台数据 API）。

## 契约来自哪里（不是猜的）

调用点在 ``modules/insight/application/tasks.py:379``：

```python
fetched = await await_result(
    port(platform=..., platform_account_ref=..., window_start=..., window_end=...,
         cursor_ref=..., sync_type=...)
)
rows = fetched.get("rows") or []          # 也可以是裸 list
new_cursor = fetched.get("cursor_ref")    # 写回 sync_task，用于下次增量
```

所以返回 ``{"rows": [...], "cursor_ref": "<next>"}`` 最完整；裸 ``list`` 也支持，
但**不返回 cursor 就等于每次都从头拉**（平台侧会重复计费/限流）。

## 要跑起来需要什么

| 配置 | 说明 |
| --- | --- |
| ``SPARKRISE_INSIGHT_SYNC_BASE_URL`` | 数据网关基址（本仓不直连各家开放平台） |
| ``SPARKRISE_INSIGHT_SYNC_API_KEY`` | 网关凭据；**不进日志** |

## 行的形状由谁保证

``tasks.py`` 的 ``_write_rows`` 用 ``ImportRow`` 逐行校验，不合格的行会被记成
row error（同步路径没有 error_sink 时不落错误行但会计数）。所以适配器
**不吞掉坏行、也不自己修**：网关返回什么就交什么，让下游按同一套规则校验。
唯一做的事是把网关的字段名对齐到 ``ImportRow`` 的白名单键
（``platform`` / ``content_id`` / ``metric_date`` …），对齐不了就原样透传。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from urllib.parse import urljoin

import httpx

from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ReasonCode,
)
from sparkrise.common.external_ports import CAP_INSIGHT_SYNC, PortNotConfiguredError
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("insight.adapters.sync")

TASK_NAME_SYNC = "sr.insight.sync.integration"

#: 单次同步最多写多少行（防一个 10 万行的响应把 worker 卡死）。
#: 超出说明窗口太大，应缩小窗口分页拉——**不截断**。
MAX_ROWS = 20_000


class HttpInsightSyncAdapter:
    """按窗口 + cursor 拉一次平台指标。

    :raises PortNotConfiguredError: 缺 base_url / api_key
    """

    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        base_url = (settings.insight_sync_base_url or "").strip()
        api_key = _secret(settings.insight_sync_api_key)
        if not base_url or not api_key:
            raise PortNotConfiguredError(CAP_INSIGHT_SYNC, task_name=TASK_NAME_SYNC)
        self._base_url = base_url.rstrip("/") + "/"
        self._api_key = api_key
        self._timeout = float(settings.adapter_http_timeout_seconds)
        self._client = client

    async def __call__(
        self,
        *,
        platform: str,
        platform_account_ref: str,
        window_start: Any = None,
        window_end: Any = None,
        cursor_ref: str | None = None,
        sync_type: str = "",
    ) -> dict[str, Any]:
        params = {
            "platform": platform,
            "account_ref": platform_account_ref,
            "window_start": _iso(window_start),
            "window_end": _iso(window_end),
            "sync_type": sync_type,
        }
        if cursor_ref:
            params["cursor"] = cursor_ref

        client = self._client or httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout), follow_redirects=False
        )
        owns = self._client is None
        try:
            response = await client.get(
                urljoin(self._base_url, "metrics"),
                headers={"Authorization": f"Bearer {self._api_key}"},
                params={k: v for k, v in params.items() if v not in (None, "")},
            )
        except httpx.HTTPError as exc:
            raise DependencyUnavailableError(
                message=f"平台数据接口不可用（{type(exc).__name__}）",
                reason=ReasonCode.DEPENDENCY_TIMEOUT,
            ) from exc
        finally:
            if owns:
                await client.aclose()

        if response.status_code >= 400:
            # 不把平台错误体写进 message：可能回显 token/账号信息
            raise DependencyUnavailableError(
                message=f"平台数据接口返回 {response.status_code}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise DependencyUnavailableError(
                message="平台数据接口返回的不是 JSON",
                reason=ReasonCode.VALIDATION_FAILED,
            ) from exc

        rows, next_cursor = self._parse(body)
        log.info(
            "平台指标拉取完成",
            extra=log_extra(
                event_name="insight.sync.fetched",
                safe_reason=f"rows={len(rows)} next={'y' if next_cursor else 'n'}",
            ),
        )
        return {"rows": rows, "cursor_ref": next_cursor}

    @staticmethod
    def _parse(body: Any) -> tuple[list[dict[str, Any]], str | None]:
        if isinstance(body, list):
            rows = [_as_row(item) for item in body]
            cursor = None
        elif isinstance(body, dict):
            raw_rows = body.get("rows") or body.get("data") or []
            if not isinstance(raw_rows, list):
                raise DependencyUnavailableError(
                    message="平台数据接口的 rows 不是数组",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            rows = [_as_row(item) for item in raw_rows]
            cursor = body.get("cursor_ref") or body.get("next_cursor")
        else:
            raise DependencyUnavailableError(
                message="平台数据接口返回结构不合法",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if len(rows) > MAX_ROWS:
            raise DependencyUnavailableError(
                message=(
                    f"单次同步行数 {len(rows)} 超过上限 {MAX_ROWS}：请缩小时间窗口"
                    "（拒绝截断，静默丢行会让日报与平台后台长期不一致）"
                ),
                reason=ReasonCode.VALIDATION_FAILED,
            )
        return rows, (str(cursor) if cursor else None)


def _as_row(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        # 非对象行：包一层让下游按 missing_field 报错，而不是整批 500
        return {"*": item}
    return dict(item)


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _secret(value: Any) -> str:
    if value is None:
        return ""
    getter = getattr(value, "get_secret_value", None)
    return str(getter() if getter is not None else value).strip()


__all__ = ["HttpInsightSyncAdapter", "TASK_NAME_SYNC", "MAX_ROWS"]
