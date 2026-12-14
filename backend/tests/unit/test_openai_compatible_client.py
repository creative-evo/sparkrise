"""OpenAI 兼容客户端：请求形状 / 重试 / 错误映射 / 密钥不泄漏。

## 为什么这一层要单独测

5 个适配器都靠它把「失败」翻译成正确的异常。若这里把 4xx 当可重试、
或把超时吞成空字符串，5 条业务链路会同时坏掉，而且**每一条都表现为
「生成出来是空的」**——最难排查的一类缺陷。

所以本文件只断言协议层事实，不碰业务映射：

| 断言 | 守的是 |
| --- | --- |
| URL / 头 / body 的**真实形状** | 适配器真的发出了「正确的请求」，不是空转 |
| 429/5xx 重试、4xx 不重试 | 错误分类正确 |
| 超时/连接失败 → `ProviderUnavailableError` | 不静默成功 |
| 200 但畸形 → `ProviderResponseError` | 不静默成功 |
| repr / 异常串 / 日志里没有 api_key | 凭据不外泄 |

全部用 ``httpx.MockTransport``：**mock 的是 HTTP 层**，被端的客户端逻辑
（组包、重试、解析）全是真的。
"""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx
import pytest

from sparkrise.common.providers.openai_compatible import (
    OpenAICompatibleClient,
    ProviderRejectedError,
    ProviderResponseError,
    ProviderUnavailableError,
    extract_message_text,
    extract_usage,
    parse_json_object,
)

BASE = "https://llm.example.com/v1"
KEY = "sk-test-DO-NOT-LEAK-0123456789"


def _client(
    handler: Any,
    *,
    max_retries: int = 2,
    ok: bool = True,
) -> OpenAICompatibleClient:
    return OpenAICompatibleClient(
        base_url=BASE,
        api_key=KEY,
        model="test-model",
        timeout_seconds=5.0,
        max_retries=max_retries,
        retry_backoff_seconds=0.0,  # 测试不等退避
        transport=httpx.MockTransport(handler),
    )


def _ok_body(content: str = "hello") -> dict[str, Any]:
    return {
        "id": "chatcmpl-123",
        "object": "chat.completion",
        "model": "test-model",
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": content},
             "finish_reason": "stop"}
        ],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    }


class _Recorder:
    """记录每次请求，便于断言「真的发出了什么」。"""

    def __init__(self, responses: list[httpx.Response | Exception]) -> None:
        self.requests: list[httpx.Request] = []
        self._responses = responses

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        item = self._responses[min(len(self.requests) - 1, len(self._responses) - 1)]
        if isinstance(item, Exception):
            raise item
        return item


# ---------------------------------------------------------------------------
# 请求形状
# ---------------------------------------------------------------------------


class TestRequestShape:
    async def test_posts_to_chat_completions_with_bearer_and_model(self) -> None:
        rec = _Recorder([httpx.Response(200, json=_ok_body())])
        client = _client(rec)

        payload = await client.chat(
            [{"role": "system", "content": "S"}, {"role": "user", "content": "U"}],
            temperature=0.2,
        )

        assert payload["choices"][0]["message"]["content"] == "hello"
        assert len(rec.requests) == 1
        request = rec.requests[0]
        assert request.method == "POST"
        assert str(request.url) == f"{BASE}/chat/completions"
        assert request.headers["authorization"] == f"Bearer {KEY}"
        assert request.headers["content-type"] == "application/json"

        body = json.loads(request.content)
        assert body["model"] == "test-model"
        assert body["messages"] == [
            {"role": "system", "content": "S"},
            {"role": "user", "content": "U"},
        ]
        assert body["temperature"] == 0.2

    async def test_model_override_per_call(self) -> None:
        rec = _Recorder([httpx.Response(200, json=_ok_body())])
        await _client(rec).chat([{"role": "user", "content": "U"}], model="other-model")
        assert json.loads(rec.requests[0].content)["model"] == "other-model"

    async def test_trailing_slash_in_base_url_normalized(self) -> None:
        rec = _Recorder([httpx.Response(200, json=_ok_body())])
        client = OpenAICompatibleClient(
            base_url=f"{BASE}/",
            api_key=KEY,
            model="m",
            transport=httpx.MockTransport(rec),
        )
        await client.chat([{"role": "user", "content": "U"}])
        assert str(rec.requests[0].url) == f"{BASE}/chat/completions"

    async def test_unknown_param_rejected(self) -> None:
        """白名单之外的键不许透传：防止把内部字段灌进供应商请求体。"""
        rec = _Recorder([httpx.Response(200, json=_ok_body())])
        with pytest.raises(ValueError, match="不支持的 chat 参数"):
            await _client(rec).chat([{"role": "user", "content": "U"}], tenant_id="t1")
        assert rec.requests == []

    async def test_empty_messages_rejected(self) -> None:
        with pytest.raises(ProviderRejectedError):
            await _client(_Recorder([httpx.Response(200, json=_ok_body())])).chat([])

    async def test_bare_string_message_wrapped_as_user_role(self) -> None:
        rec = _Recorder([httpx.Response(200, json=_ok_body())])
        await _client(rec).chat(["just text"])
        assert json.loads(rec.requests[0].content)["messages"] == [
            {"role": "user", "content": "just text"}
        ]


# ---------------------------------------------------------------------------
# 重试与错误映射
# ---------------------------------------------------------------------------


class TestErrorMapping:
    async def test_429_is_retried_then_succeeds(self) -> None:
        rec = _Recorder(
            [httpx.Response(429, json={"error": "rate"}), httpx.Response(200, json=_ok_body())]
        )
        payload = await _client(rec, max_retries=2).chat([{"role": "user", "content": "U"}])
        assert payload["id"] == "chatcmpl-123"
        assert len(rec.requests) == 2

    async def test_5xx_exhausts_retries_and_raises_unavailable(self) -> None:
        rec = _Recorder([httpx.Response(503, text="down")])
        with pytest.raises(ProviderUnavailableError) as ei:
            await _client(rec, max_retries=1).chat([{"role": "user", "content": "U"}])
        # 首次 + 1 次重试 = 2 次
        assert len(rec.requests) == 2
        assert ei.value.status_code == 503
        assert ei.value.http_status == 503  # E0007

    async def test_400_is_not_retried(self) -> None:
        rec = _Recorder([httpx.Response(400, json={"error": "bad request"})])
        with pytest.raises(ProviderRejectedError) as ei:
            await _client(rec, max_retries=3).chat([{"role": "user", "content": "U"}])
        assert len(rec.requests) == 1, "4xx 重发结果一样，不该重试"
        assert ei.value.status_code == 400

    async def test_401_is_not_retried(self) -> None:
        rec = _Recorder([httpx.Response(401, json={"error": "unauthorized"})])
        with pytest.raises(ProviderRejectedError):
            await _client(rec, max_retries=3).chat([{"role": "user", "content": "U"}])
        assert len(rec.requests) == 1

    async def test_timeout_raises_unavailable_not_success(self) -> None:
        rec = _Recorder([httpx.ConnectTimeout("timed out")])
        with pytest.raises(ProviderUnavailableError) as ei:
            await _client(rec, max_retries=1).chat([{"role": "user", "content": "U"}])
        assert len(rec.requests) == 2
        assert "超时" in str(ei.value)

    async def test_connect_error_raises_unavailable(self) -> None:
        rec = _Recorder([httpx.ConnectError("refused")])
        with pytest.raises(ProviderUnavailableError, match="不可达"):
            await _client(rec, max_retries=0).chat([{"role": "user", "content": "U"}])

    async def test_invalid_json_body_raises_response_error(self) -> None:
        rec = _Recorder([httpx.Response(200, text="<html>not json</html>")])
        with pytest.raises(ProviderResponseError, match="不是合法 JSON"):
            await _client(rec).chat([{"role": "user", "content": "U"}])
        assert len(rec.requests) == 1, "响应体坏了重发也一样，不该重试"


# ---------------------------------------------------------------------------
# 协议层解析
# ---------------------------------------------------------------------------


class TestParse:
    def test_extract_message_text(self) -> None:
        assert extract_message_text(_ok_body("hi")) == "hi"

    def test_extract_message_text_empty_raises(self) -> None:
        with pytest.raises(ProviderResponseError, match="空内容"):
            extract_message_text(_ok_body("   "))

    def test_extract_message_text_missing_choices(self) -> None:
        with pytest.raises(ProviderResponseError, match="choices"):
            extract_message_text({"choices": []})

    def test_extract_usage(self) -> None:
        assert extract_usage(_ok_body()) == {
            "prompt_tokens": 11,
            "completion_tokens": 7,
            "total_tokens": 18,
        }

    def test_extract_usage_absent_is_none(self) -> None:
        assert extract_usage({"choices": []}) is None

    def test_parse_json_object_strips_fence(self) -> None:
        assert parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}

    def test_parse_json_object_rejects_array(self) -> None:
        with pytest.raises(ProviderResponseError, match="JSON 对象"):
            parse_json_object("[1,2]")

    def test_parse_json_object_rejects_garbage(self) -> None:
        with pytest.raises(ProviderResponseError):
            parse_json_object("抱歉，我无法完成")


# ---------------------------------------------------------------------------
# 密钥不泄漏
# ---------------------------------------------------------------------------


class TestSecretHygiene:
    def test_repr_masks_api_key(self) -> None:
        client = _client(lambda _r: httpx.Response(200, json=_ok_body()))
        assert KEY not in repr(client)
        assert "<redacted>" in repr(client)

    def test_safe_summary_has_no_key(self) -> None:
        client = _client(lambda _r: httpx.Response(200, json=_ok_body()))
        assert KEY not in json.dumps(client.safe_summary(), ensure_ascii=False)

    def test_repr_masks_userinfo_in_base_url(self) -> None:
        client = OpenAICompatibleClient(
            base_url="https://user:s3cret@llm.example.com/v1",
            api_key=KEY,
            model="m",
        )
        assert "s3cret" not in repr(client)
        assert "user" not in repr(client).split("base_url=")[1].split(",")[0]

    async def test_error_message_has_no_key(self) -> None:
        rec = _Recorder([httpx.Response(503, text="down")])
        with pytest.raises(ProviderUnavailableError) as ei:
            await _client(rec, max_retries=0).chat([{"role": "user", "content": "U"}])
        assert KEY not in str(ei.value)

    async def test_logs_have_no_key(self, caplog: pytest.LogCaptureFixture) -> None:
        """重试/耗尽会打日志——日志里不能出现 api_key 明文。"""
        caplog.set_level(logging.DEBUG)
        rec = _Recorder([httpx.Response(503, text="down")])
        with pytest.raises(ProviderUnavailableError):
            await _client(rec, max_retries=1).chat([{"role": "user", "content": "U"}])

        assert caplog.records, "本用例依赖重试日志，日志为空说明路径没走到"
        rendered = caplog.text + "\n".join(
            str({k: v for k, v in record.__dict__.items()}) for record in caplog.records
        )
        assert KEY not in rendered
        assert "sk-test" not in rendered
