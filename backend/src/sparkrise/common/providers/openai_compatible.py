"""OpenAI 兼容 HTTP 客户端（``/chat/completions``）。

## 为什么是「OpenAI 兼容」而不是某个厂商 SDK

本项目的 LLM 调用点是 5 个不同模块（ai / plan / production / viral / insight）。
如果每个模块各自接一家 SDK：

- 5 份重试/超时/错误映射逻辑，行为必然不一致（某处把 429 当成功、某处不重试）；
- 供应商换端点要改 5 处；
- 测试要 mock 5 个 SDK。

OpenAI 兼容协议（``POST {base_url}/chat/completions``）是当下事实标准，
OpenAI/DeepSeek/Moonshot/通义/vLLM/Ollama 都遵循它。所以：

```
5 个 owner 适配器 → 本客户端（协议 + 重试 + 错误映射）→ httpx
```

## 错误必须能被区分（这是本模块的核心价值）

| 情况 | 抛什么 | 能不能重试 |
| --- | --- | --- |
| 连接失败 / 超时 | ``ProviderUnavailableError``（E0007 503） | 已内部重试，用尽后抛 |
| 429 限流 | ``ProviderUnavailableError``（reason=``RATE_LIMIT_EXCEEDED``） | 是 |
| 5xx | ``ProviderUnavailableError`` | 是 |
| 其它 4xx | ``ProviderRejectedError`` | **否**（同一请求重发结果一样） |
| 200 但响应体不可用 | ``ProviderResponseError`` | 否（内容坏了，重发也坏） |

**绝不把失败吞成成功**：200 但 ``choices[0].message.content`` 是空串/缺失时
抛 ``ProviderResponseError``，而不是返回 ``""``——空串走到下游会变成
「生成成功但内容为空」，那是最难排查的一类缺陷。

## 为什么不复用``common/storage``的 httpx 连接

worker 里每个任务一个 loop、一次外呼，复用连接池的收益远小于
「AsyncClient 绑定到已关闭的 loop」这类事故的成本，所以：**每次 ``chat``
自建 client 并关闭**（``async with``）。需要连接池时应显式注入
``transport`` 之外的自建 client，而不是隐式共享。

## 密钥

``api_key`` 用 ``SecretStr`` 持有，``__repr__``/``safe_summary`` 一律脱敏；
``base_url`` 里内嵌的 ``user:pass@`` 也一并抹掉——它同样是凭据。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Final
from urllib.parse import urlsplit, urlunsplit

import httpx
from pydantic import SecretStr

from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.errors import DependencyUnavailableError, ReasonCode
from sparkrise.common.external_ports import PortNotConfiguredError
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("provider.openai_compatible")

#: ``/chat/completions`` 相对路径（OpenAI 兼容端点）
CHAT_COMPLETIONS_PATH: Final[str] = "/chat/completions"

#: 默认重试次数（不含首次）。2 次 ≈ 覆盖一次瞬时抖动，且不会把任务拖太久。
DEFAULT_MAX_RETRIES: Final[int] = 2

#: 首次退避（秒），按指数增长。
DEFAULT_RETRY_BACKOFF_SECONDS: Final[float] = 0.5

#: 可重试的 HTTP 状态：429 与 5xx（其余 4xx 是请求本身有问题，重发无意义）
RETRYABLE_STATUS: Final[frozenset[int]] = frozenset({429, 500, 502, 503, 504})

#: 允许透传给供应商的采样参数（白名单：防止把内部字段塞进请求体）
_PASSTHROUGH_PARAMS: Final[frozenset[str]] = frozenset(
    {"temperature", "top_p", "max_tokens", "stop", "response_format", "seed", "presence_penalty",
     "frequency_penalty", "user"}
)

#: 配置缺口的可读名（用于启动期日志，**不含值**）
_CFG_BASE_URL: Final[str] = "SPARKRISE_LLM_BASE_URL"
_CFG_API_KEY: Final[str] = "SPARKRISE_LLM_API_KEY"
_CFG_MODEL: Final[str] = "SPARKRISE_LLM_MODEL_DEFAULT"


# ---------------------------------------------------------------------------
# 异常
# ---------------------------------------------------------------------------


class ProviderUnavailableError(DependencyUnavailableError):
    """供应商不可达/超时/限流/5xx（内部已重试，用尽后抛）。

    ``E0007 503`` 而不是 ``500``：对调用方而言这是「依赖暂时不可用」，
    重试有意义；与「请求写错了」（4xx → :class:`ProviderRejectedError`）严格区分。
    """

    def __init__(
        self,
        message: str,
        *,
        reason: ReasonCode = ReasonCode.DEPENDENCY_TIMEOUT,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message=message, reason=reason)
        self.status_code = status_code


class ProviderRejectedError(Exception):
    """供应商明确拒绝（4xx，429 除外）。**不重试**，也不降级成空结果。"""

    def __init__(self, message: str, *, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


class ProviderResponseError(Exception):
    """HTTP 200 但响应体不可用（非 JSON / 缺 ``choices`` / 内容为空）。"""


# ---------------------------------------------------------------------------
# 配置判定（注册器与适配器共用，保证「同一份判定」）
# ---------------------------------------------------------------------------


def _secret_value(secret: SecretStr | str | None) -> str:
    if secret is None:
        return ""
    return secret.get_secret_value() if hasattr(secret, "get_secret_value") else secret


def llm_config_problem(settings: Settings) -> str | None:
    """返回**首个**配置缺口的名字；配置齐全返回 ``None``。

    只要缺一项，5 个 LLM 能力就整体不可用：base_url 有但 key 空、
    或 key 有但 model 空，发出去的请求都必然失败——那不是「部分可用」，
    而是「配错了」。所以这里按**整体**判定，不做逐能力猜测。
    """
    base_url = (settings.llm_base_url or "").strip()
    if not base_url:
        return _CFG_BASE_URL
    parts = urlsplit(base_url)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return _CFG_BASE_URL
    if not _secret_value(settings.llm_api_key).strip():
        return _CFG_API_KEY
    if not (settings.llm_model_default or "").strip():
        return _CFG_MODEL
    return None


def is_llm_configured(settings: Settings) -> bool:
    """5 个 LLM 能力是否可注册（缺配置 → 不注册 → 运行时显式 PortNotConfiguredError）。"""
    return llm_config_problem(settings) is None


def build_client(
    settings: Settings,
    *,
    capability: str,
    task_name: str,
    transport: httpx.AsyncBaseTransport | None = None,
    model: str | None = None,
) -> OpenAICompatibleClient:
    """按 ``Settings`` 构造客户端；**配置缺失抛** :class:`PortNotConfiguredError`。

    ``transport`` 只用于测试（``httpx.MockTransport``）与私有网关；生产传 ``None``。
    """
    problem = llm_config_problem(settings)
    if problem is not None:
        # 显式失败：不构造一个「发不出请求的客户端」让调用方在第一次外呼时才炸。
        raise PortNotConfiguredError(capability, task_name=f"{task_name}（缺 {problem}）")
    return OpenAICompatibleClient(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        model=model or settings.llm_model_default,
        timeout_seconds=settings.llm_timeout_seconds,
        transport=transport,
    )


# ---------------------------------------------------------------------------
# 客户端
# ---------------------------------------------------------------------------


def _mask_url(url: str) -> str:
    """抹掉 URL 里的 ``user:pass@``（同样是凭据，不能进日志/异常串）。"""
    try:
        parts = urlsplit(url)
    except ValueError:  # pragma: no cover - 非法 URL 不该走到这里
        return "<invalid-url>"
    if parts.username or parts.password:
        netloc = parts.hostname or ""
        if parts.port:
            netloc = f"{netloc}:{parts.port}"
        parts = parts._replace(netloc=netloc)
    return urlunsplit(parts)


class OpenAICompatibleClient:
    """最小可用的 OpenAI 兼容客户端：``chat()`` 返回**原始**响应 dict。

    解析（把 content 读成 JSON、映射到契约模型）留给 owner 适配器——
    每家模型返回的业务结构不同，那是业务知识，不是协议知识。
    """

    __slots__ = ("_api_key", "_backoff", "_base_url", "_max_retries", "_model", "_timeout", "_transport")

    def __init__(
        self,
        *,
        base_url: str,
        api_key: SecretStr | str,
        model: str,
        timeout_seconds: float = 60.0,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_backoff_seconds: float = DEFAULT_RETRY_BACKOFF_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not base_url.strip():
            raise ValueError("base_url 不能为空")
        if not model.strip():
            raise ValueError("model 不能为空")
        self._base_url = base_url.strip().rstrip("/")
        self._api_key = api_key if isinstance(api_key, SecretStr) else SecretStr(api_key)
        self._model = model.strip()
        self._timeout = float(timeout_seconds)
        self._max_retries = max(0, int(max_retries))
        self._backoff = max(0.0, float(retry_backoff_seconds))
        self._transport = transport

    # ---------------- 只读属性 ----------------

    @property
    def model(self) -> str:
        return self._model

    @property
    def endpoint(self) -> str:
        return f"{self._base_url}{CHAT_COMPLETIONS_PATH}"

    def __repr__(self) -> str:
        """**永不**输出 api_key（含 base_url 内嵌的 userinfo）。"""
        return (
            f"OpenAICompatibleClient(base_url={_mask_url(self._base_url)!r}, "
            f"model={self._model!r}, api_key=<redacted>)"
        )

    def safe_summary(self) -> dict[str, str | int | float]:
        return {
            "base_url": _mask_url(self._base_url),
            "model": self._model,
            "timeout_seconds": self._timeout,
            "max_retries": self._max_retries,
        }

    # ---------------- 主入口 ----------------

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        **params: Any,
    ) -> dict[str, Any]:
        """发起一次 ``/chat/completions``，返回解析后的 JSON dict。

        :raises ProviderUnavailableError: 连接失败/超时/429/5xx（重试用尽后）
        :raises ProviderRejectedError: 其它 4xx
        :raises ProviderResponseError: 200 但响应体不可用
        """
        if not messages:
            raise ProviderRejectedError("messages 不能为空", status_code=0)

        body: dict[str, Any] = {
            "model": (model or self._model),
            "messages": [_as_message(m) for m in messages],
        }
        for key, value in params.items():
            if value is None:
                continue
            if key not in _PASSTHROUGH_PARAMS:
                # 白名单之外的键不许透传：防止把内部字段（如 tenant_id）灌进供应商请求体
                raise ValueError(f"不支持的 chat 参数 {key!r}")
            body[key] = value

        headers = {
            "Authorization": f"Bearer {_secret_value(self._api_key)}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        last: ProviderUnavailableError | None = None
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout), transport=self._transport
        ) as client:
            for attempt in range(self._max_retries + 1):
                payload, retryable = await self._attempt(client, headers, body)
                if payload is not None:
                    return payload
                assert retryable is not None  # 二者必有一个
                last = retryable
                if attempt < self._max_retries:
                    log.warning(
                        "供应商请求失败，准备重试",
                        extra=log_extra(
                            event_name="provider.llm.retry",
                            error_type="retryable",
                            http_status=retryable.status_code,
                        ),
                    )
                    if self._backoff:
                        await asyncio.sleep(self._backoff * (2**attempt))
                    continue
                break

        assert last is not None  # 循环要么 return，要么留下 last
        log.error(
            "供应商请求重试用尽",
            extra=log_extra(
                event_name="provider.llm.exhausted",
                error_type="exhausted",
                http_status=last.status_code,
            ),
        )
        raise last

    # ---------------- 单次尝试 ----------------

    async def _attempt(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        body: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, ProviderUnavailableError | None]:
        """发一次请求。

        返回 ``(payload, None)`` 表示成功；``(None, err)`` 表示**可重试**失败。
        不可重试的失败（4xx 非 429、200 但响应体坏）**在这里直接抛**。
        """
        try:
            response = await client.post(self.endpoint, json=body, headers=headers)
        except httpx.TimeoutException:
            return None, ProviderUnavailableError(
                f"供应商请求超时（{self._timeout}s）",
                reason=ReasonCode.DEPENDENCY_TIMEOUT,
            )
        except httpx.HTTPError as exc:
            # 连接拒绝/DNS/TLS/协议错误：对调用方都是「依赖不可达」
            return None, ProviderUnavailableError(
                f"供应商不可达（{type(exc).__name__}）",
                reason=ReasonCode.DEPENDENCY_TIMEOUT,
            )

        status = response.status_code
        if status == 200:
            return _decode_json(response), None
        if status == 429:
            return None, ProviderUnavailableError(
                "供应商限流（HTTP 429）",
                reason=ReasonCode.RATE_LIMIT_EXCEEDED,
                status_code=status,
            )
        if status in RETRYABLE_STATUS:
            return None, ProviderUnavailableError(
                f"供应商服务端错误（HTTP {status}）",
                reason=ReasonCode.DEPENDENCY_TIMEOUT,
                status_code=status,
            )
        # 其余 4xx：请求本身有问题（鉴权失败/参数非法/模型不存在），重发无意义
        raise ProviderRejectedError(
            f"供应商拒绝请求（HTTP {status}）", status_code=status
        )


def _decode_json(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError as exc:
        raise ProviderResponseError("供应商响应不是合法 JSON") from exc
    if not isinstance(data, dict):
        raise ProviderResponseError("供应商响应不是 JSON 对象")
    return data


def _as_message(message: Any) -> dict[str, Any]:
    """把 ``{"role","content"}`` 或裸字符串统一成 OpenAI 的 message 形状。"""
    if isinstance(message, str):
        return {"role": "user", "content": message}
    if not isinstance(message, dict):
        raise ProviderRejectedError("message 必须是 dict 或 str", status_code=0)
    role = message.get("role")
    content = message.get("content")
    if not isinstance(role, str) or not role:
        raise ProviderRejectedError("message.role 缺失", status_code=0)
    if not isinstance(content, str):
        raise ProviderRejectedError("message.content 必须是字符串", status_code=0)
    return {"role": role, "content": content}


# ---------------------------------------------------------------------------
# 协议层小工具（OpenAI 兼容响应形状；**不含业务解析**）
# ---------------------------------------------------------------------------


def extract_message_text(response: dict[str, Any]) -> str:
    """取 ``choices[0].message.content``；缺失/为空**抛错**（不返回空串）。"""
    choices = response.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ProviderResponseError("供应商响应缺少 choices")
    first = choices[0]
    if not isinstance(first, dict):
        raise ProviderResponseError("供应商响应的 choices[0] 不是对象")
    message = first.get("message")
    if not isinstance(message, dict):
        raise ProviderResponseError("供应商响应缺少 choices[0].message")
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ProviderResponseError("供应商返回了空内容")
    return content


def extract_usage(response: dict[str, Any]) -> dict[str, Any] | None:
    """取 ``usage``（token 用量）；缺失返回 ``None``，类型不对抛错。"""
    usage = response.get("usage")
    if usage is None:
        return None
    if not isinstance(usage, dict):
        raise ProviderResponseError("供应商响应的 usage 不是对象")
    return dict(usage)


def parse_json_object(text: str) -> dict[str, Any]:
    """把模型输出解析成 JSON 对象（容忍 ```json 代码围栏）。

    模型输出不是「数据」而是「文本」——必须显式解析并校验形状，
    不能 ``eval``、不能「解析失败就当空 dict」。
    """
    stripped = text.strip()
    if stripped.startswith("```"):
        # ```json\n{...}\n``` → {...}
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        stripped = "\n".join(lines).strip()
    try:
        parsed = json.loads(stripped)
    except ValueError as exc:
        raise ProviderResponseError("模型输出不是合法 JSON") from exc
    if not isinstance(parsed, dict):
        raise ProviderResponseError("模型输出不是 JSON 对象")
    return parsed


__all__ = [
    "CHAT_COMPLETIONS_PATH",
    "DEFAULT_MAX_RETRIES",
    "OpenAICompatibleClient",
    "ProviderRejectedError",
    "ProviderResponseError",
    "ProviderUnavailableError",
    "build_client",
    "extract_message_text",
    "extract_usage",
    "is_llm_configured",
    "llm_config_problem",
    "parse_json_object",
]
