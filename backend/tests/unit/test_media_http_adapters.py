"""5 个「需外部服务」适配器的测试：未配置必抛、配置后能走通、Key 不进日志。

## 这 5 个在本机**跑不了真实外部服务**

所以本文件守三件事，而不是「假装跑通了」：

1. **未配置 → ``PortNotConfiguredError``**（构造期就抛）。这是本任务的核心
   要求：缺配置不许返回空/降级。变异验证：把构造期检查删掉，本组用例红。
2. **配置齐全 + ``httpx.MockTransport`` → 真的走一遍请求**：断言请求方法/URL/
   body 与**返回值的契约形状**（能被任务层的 ``model_validate`` 吃下）。
   这验证的是「接线与解析」，不是「供应商真的通了」。
3. **API Key 不进日志**：用一个可识别的哨兵串，断言日志里找不到它。

注意：``MockTransport`` 只替掉了「网络这一层」，适配器里的解析、错误映射、
契约构造都是真实代码。
"""

from __future__ import annotations

import logging
import json
from typing import Any

import httpx
import pytest

from sparkrise.common.config.settings import Settings
from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ValidationError,
)
from sparkrise.common.external_ports import (
    CAP_ASSET_EMBED,
    CAP_ASSET_TRANSCRIBE,
    CAP_CONVERSATION_TURN,
    CAP_DISTRIBUTION_PUBLISH,
    CAP_INSIGHT_SYNC,
    PortNotConfiguredError,
)
from sparkrise.modules.asset.infrastructure.adapters.http_asr import HttpAsrAdapter
from sparkrise.modules.asset.infrastructure.adapters.http_embedding import (
    HttpEmbeddingAdapter,
)
from sparkrise.modules.conversation.application.tasks import TurnMessage
from sparkrise.modules.conversation.infrastructure.adapters.http_turn import (
    HttpConversationTurnAdapter,
)
from sparkrise.modules.distribution.application.tasks import PublishOutcome
from sparkrise.modules.distribution.infrastructure.adapters.http_publish import (
    HttpPublishAdapter,
)
from sparkrise.modules.insight.infrastructure.adapters.platform_sync import (
    HttpInsightSyncAdapter,
)

#: 哨兵：日志里出现它就说明 Key 泄漏了
SENTINEL_KEY = "sk-SENTINEL-must-not-be-logged-9f2a"


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "release_id": "test-release",
        "db_user": "sr_web",
        "db_password": "pwd",
        "redis_cache_password": "pwd",
        "redis_work_password": "pwd",
    }
    base.update(overrides)
    return Settings(**base)


def _client(handler: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# ---------------------------------------------------------------------------
# 1. asset.transcribe
# ---------------------------------------------------------------------------


class TestAsr:
    def test_unconfigured_raises(self) -> None:
        with pytest.raises(PortNotConfiguredError) as err:
            HttpAsrAdapter(_settings())
        assert err.value.capability == CAP_ASSET_TRANSCRIBE

    def test_base_url_without_key_raises(self) -> None:
        with pytest.raises(PortNotConfiguredError):
            HttpAsrAdapter(_settings(asr_base_url="https://asr.local/v1"))

    def test_without_resolver_raises(self) -> None:
        adapter = HttpAsrAdapter(
            _settings(asr_base_url="https://asr.local/v1", asr_api_key=SENTINEL_KEY)
        )

        async def _run() -> None:
            with pytest.raises(PortNotConfiguredError):
                await adapter(asset_id="a1", asset_version_id="av1", payload={})

        import asyncio

        asyncio.run(_run())

    async def test_transcribes_and_returns_contract(self) -> None:
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            if request.url.path.endswith("/media.mp3"):
                return httpx.Response(200, content=b"ID3-fake-audio-bytes")
            assert request.url.path == "/v1/audio/transcriptions"
            assert request.headers["authorization"] == f"Bearer {SENTINEL_KEY}"
            return httpx.Response(200, json={"text": "第一段口播"})

        client = _client(handler)

        async def resolver(asset_id: str, version_id: str) -> str:
            assert (asset_id, version_id) == ("a1", "av1")
            return "https://minio.local/bucket/media.mp3?X-Amz-Signature=s"

        adapter = HttpAsrAdapter(
            _settings(asr_base_url="https://asr.local/v1", asr_api_key=SENTINEL_KEY),
            source_resolver=resolver,
            client=client,
        )
        result = await adapter(asset_id="a1", asset_version_id="av1", payload={})
        assert result["text"] == "第一段口播"
        assert result["degrade"]["transcribing"] == "asr"
        await client.aclose()

    async def test_empty_transcript_returns_empty_text_not_fake_content(self) -> None:
        """转写真的没出字 → 返回空串（调用方据此标 transcript_empty 不可重试）。"""

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "minio.local":
                return httpx.Response(200, content=b"audio")
            return httpx.Response(200, json={"text": ""})

        client = _client(handler)
        adapter = HttpAsrAdapter(
            _settings(asr_base_url="https://asr.local/v1", asr_api_key=SENTINEL_KEY),
            source_resolver=lambda _a, _v: _coro("https://minio.local/x.mp3"),
            client=client,
        )
        result = await adapter(asset_id="a", asset_version_id="v")
        assert result["text"] == ""
        await client.aclose()


async def _coro(value: str) -> str:
    return value


# ---------------------------------------------------------------------------
# 2. asset.embed
# ---------------------------------------------------------------------------


class TestEmbedding:
    def test_unconfigured_raises(self) -> None:
        with pytest.raises(PortNotConfiguredError) as err:
            HttpEmbeddingAdapter(_settings())
        assert err.value.capability == CAP_ASSET_EMBED

    def test_model_missing_raises(self) -> None:
        with pytest.raises(PortNotConfiguredError):
            HttpEmbeddingAdapter(
                _settings(embed_base_url="https://e.local/v1", embed_api_key=SENTINEL_KEY)
            )

    async def test_embeds_and_returns_vectors(self) -> None:
        seen: dict[str, Any] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["path"] = request.url.path
            seen["body"] = json.loads(request.content)
            seen["auth"] = request.headers["authorization"]
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"index": 0, "embedding": [0.1, 0.2, 0.3]},
                        {"index": 1, "embedding": [0.4, 0.5, 0.6]},
                    ]
                },
            )

        client = _client(handler)
        adapter = HttpEmbeddingAdapter(
            _settings(
                embed_base_url="https://e.local/v1",
                embed_api_key=SENTINEL_KEY,
                embed_model="bge-m3",
            ),
            client=client,
        )
        vectors = await adapter(texts=["a", "b"])
        assert vectors == [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]]
        assert seen["path"] == "/v1/embeddings"
        assert seen["body"]["model"] == "bge-m3"
        assert seen["auth"] == f"Bearer {SENTINEL_KEY}"
        await client.aclose()

    async def test_empty_text_rejected(self) -> None:
        client = _client(lambda _r: httpx.Response(500))
        adapter = HttpEmbeddingAdapter(
            _settings(
                embed_base_url="https://e.local/v1",
                embed_api_key=SENTINEL_KEY,
                embed_model="m",
            ),
            client=client,
        )
        with pytest.raises(ValidationError):
            await adapter(texts=["a", "   "])
        await client.aclose()

    async def test_wrong_vector_count_rejected(self) -> None:
        """数量对不上 → 整批失败（错位入库会让 chunk 与向量永久错配）。"""
        client = _client(
            lambda _r: httpx.Response(200, json={"data": [{"embedding": [0.1]}]})
        )
        adapter = HttpEmbeddingAdapter(
            _settings(
                embed_base_url="https://e.local/v1",
                embed_api_key=SENTINEL_KEY,
                embed_model="m",
            ),
            client=client,
        )
        with pytest.raises(DependencyUnavailableError):
            await adapter(texts=["a", "b"])
        await client.aclose()

    async def test_nan_vector_rejected(self) -> None:
        client = _client(
            lambda _r: httpx.Response(200, json={"data": [{"embedding": ["nan", 1]}]})
        )
        adapter = HttpEmbeddingAdapter(
            _settings(
                embed_base_url="https://e.local/v1",
                embed_api_key=SENTINEL_KEY,
                embed_model="m",
            ),
            client=client,
        )
        with pytest.raises(DependencyUnavailableError):
            await adapter(texts=["a"])
        await client.aclose()


# ---------------------------------------------------------------------------
# 3. distribution.publish
# ---------------------------------------------------------------------------


class TestPublish:
    def test_unconfigured_raises(self) -> None:
        with pytest.raises(PortNotConfiguredError) as err:
            HttpPublishAdapter(_settings())
        assert err.value.capability == CAP_DISTRIBUTION_PUBLISH

    async def test_confirmed_outcome_validates(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/publish"
            assert request.headers["idempotency-key"] == "publish:pub_1"
            body = json.loads(request.content)
            assert body["platform"] == "douyin"
            # 快照只带白名单字段
            assert set(body["snapshot"]) <= {"ratio", "cover_key", "tags", "scheduled_at"}
            return httpx.Response(
                200, json={"external_publish_id": "dy_999", "published_url": "https://dy/x"}
            )

        client = _client(handler)
        adapter = HttpPublishAdapter(
            _settings(
                distribution_base_url="https://gw.local", distribution_api_key=SENTINEL_KEY
            ),
            client=client,
        )
        result = await adapter(
            publish_id="pub_1",
            tenant_id="t1",
            platform="douyin",
            platform_account_id="pa_1",
            artifact_id="art_1",
            title="标题",
            source_snapshot={"ratio": "9:16", "private_note": "不该传出去"},
        )
        outcome = PublishOutcome.model_validate(result)  # ← 任务层的真实验收
        assert outcome.outcome_state == "confirmed"
        assert outcome.external_publish_id == "dy_999"
        await client.aclose()

    @pytest.mark.parametrize(
        ("status", "payload", "expected"),
        [
            (403, {}, "failed"),          # 鉴权失效：确定没发出去
            (422, {"error_code": "E5002"}, "rejected"),  # 平台明确拒绝
            (500, {}, "unknown"),         # 5xx：可能已经发出去了
        ],
    )
    async def test_status_mapping(
        self, status: int, payload: dict[str, Any], expected: str
    ) -> None:
        client = _client(lambda _r: httpx.Response(status, json=payload))
        adapter = HttpPublishAdapter(
            _settings(
                distribution_base_url="https://gw.local", distribution_api_key=SENTINEL_KEY
            ),
            client=client,
        )
        result = await adapter(
            publish_id="pub_2",
            tenant_id="t1",
            platform="douyin",
            platform_account_id="pa_1",
            artifact_id="art_1",
        )
        assert PublishOutcome.model_validate(result).outcome_state == expected
        await client.aclose()

    async def test_transport_error_is_unknown_not_failed(self) -> None:
        """超时/连接错误 → ``unknown``（禁止重发，必须人工确认）。"""

        def boom(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout("timeout")

        client = _client(boom)
        adapter = HttpPublishAdapter(
            _settings(
                distribution_base_url="https://gw.local", distribution_api_key=SENTINEL_KEY
            ),
            client=client,
        )
        result = await adapter(
            publish_id="pub_3",
            tenant_id="t1",
            platform="douyin",
            platform_account_id="pa_1",
            artifact_id="art_1",
        )
        assert PublishOutcome.model_validate(result).outcome_state == "unknown"
        await client.aclose()

    async def test_2xx_without_external_id_is_unknown(self) -> None:
        client = _client(lambda _r: httpx.Response(200, json={}))
        adapter = HttpPublishAdapter(
            _settings(
                distribution_base_url="https://gw.local", distribution_api_key=SENTINEL_KEY
            ),
            client=client,
        )
        result = await adapter(
            publish_id="pub_4",
            tenant_id="t1",
            platform="douyin",
            platform_account_id="pa_1",
            artifact_id="art_1",
        )
        assert PublishOutcome.model_validate(result).outcome_state == "unknown"
        await client.aclose()


# ---------------------------------------------------------------------------
# 4. insight.sync
# ---------------------------------------------------------------------------


class TestSync:
    def test_unconfigured_raises(self) -> None:
        with pytest.raises(PortNotConfiguredError) as err:
            HttpInsightSyncAdapter(_settings())
        assert err.value.capability == CAP_INSIGHT_SYNC

    async def test_rows_and_cursor(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/metrics"
            params = dict(request.url.params)
            assert params["platform"] == "douyin"
            assert params["cursor"] == "c_0"
            assert request.headers["authorization"] == f"Bearer {SENTINEL_KEY}"
            return httpx.Response(
                200,
                json={"rows": [{"content_id": "c1", "counts": {"views": 5}}], "cursor_ref": "c_1"},
            )

        client = _client(handler)
        adapter = HttpInsightSyncAdapter(
            _settings(
                insight_sync_base_url="https://sync.local",
                insight_sync_api_key=SENTINEL_KEY,
            ),
            client=client,
        )
        result = await adapter(
            platform="douyin",
            platform_account_ref="acc_1",
            window_start="2026-12-01T00:00:00",
            window_end="2026-12-02T00:00:00",
            cursor_ref="c_0",
            sync_type="daily",
        )
        # tasks.py 读这两个键
        assert result["rows"][0]["content_id"] == "c1"
        assert result["cursor_ref"] == "c_1"
        await client.aclose()

    async def test_http_error_raises_dependency_unavailable(self) -> None:
        client = _client(lambda _r: httpx.Response(503, text="token=leak"))
        adapter = HttpInsightSyncAdapter(
            _settings(
                insight_sync_base_url="https://sync.local",
                insight_sync_api_key=SENTINEL_KEY,
            ),
            client=client,
        )
        with pytest.raises(DependencyUnavailableError) as err:
            await adapter(platform="douyin", platform_account_ref="acc_1")
        # 不回显平台错误体
        assert "leak" not in err.value.message
        await client.aclose()


# ---------------------------------------------------------------------------
# 5. conversation.turn
# ---------------------------------------------------------------------------


class TestConversationTurn:
    def test_unconfigured_raises(self) -> None:
        with pytest.raises(PortNotConfiguredError) as err:
            HttpConversationTurnAdapter(_settings())
        assert err.value.capability == CAP_CONVERSATION_TURN

    async def test_without_history_resolver_raises(self) -> None:
        adapter = HttpConversationTurnAdapter(
            _settings(
                conversation_base_url="https://llm.local/v1",
                conversation_api_key=SENTINEL_KEY,
                conversation_model="m",
            )
        )
        with pytest.raises(PortNotConfiguredError):
            await adapter(
                tenant_id="t1", conversation_id="c1", turn_id="turn_1",
                context_message_ids=["msg_1"],
            )

    async def test_generates_message_validating_against_TurnMessage(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            assert body["model"] == "gpt-x"
            assert body["messages"][0]["role"] == "system"
            assert body["messages"][1] == {"role": "user", "content": "帮我写标题"}
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "这是回答"}}]}
            )

        async def resolver(ids: list[str]) -> list[dict[str, str]]:
            assert ids == ["msg_1"]
            return [{"role": "user", "content": "帮我写标题"}]

        client = _client(handler)
        adapter = HttpConversationTurnAdapter(
            _settings(
                conversation_base_url="https://llm.local/v1",
                conversation_api_key=SENTINEL_KEY,
                conversation_model="gpt-x",
            ),
            history_resolver=resolver,
            client=client,
        )
        result = await adapter(
            tenant_id="t1", conversation_id="c1", turn_id="turn_1",
            context_message_ids=["msg_1"],
        )
        assert result["status"] == "succeeded"
        message = TurnMessage.model_validate(result["message"])  # ← 任务层的真实验收
        assert message.content_text == "这是回答"
        await client.aclose()

    async def test_empty_reply_rejected(self) -> None:
        client = _client(
            lambda _r: httpx.Response(200, json={"choices": [{"message": {"content": "  "}}]})
        )
        adapter = HttpConversationTurnAdapter(
            _settings(
                conversation_base_url="https://llm.local/v1",
                conversation_api_key=SENTINEL_KEY,
                conversation_model="m",
            ),
            history_resolver=lambda _ids: _rows(),
            client=client,
        )
        with pytest.raises(DependencyUnavailableError):
            await adapter(
                tenant_id="t1", conversation_id="c1", turn_id="turn_1",
                context_message_ids=["msg_1"],
            )
        await client.aclose()


async def _rows() -> list[dict[str, str]]:
    return [{"role": "user", "content": "hi"}]


# ---------------------------------------------------------------------------
# Key 不进日志（5 个适配器统一守一条）
# ---------------------------------------------------------------------------


class TestNoSecretInLogs:
    async def test_api_keys_never_logged(self, caplog: pytest.LogCaptureFixture) -> None:
        caplog.set_level(logging.DEBUG)

        def ok(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/embeddings"):
                return httpx.Response(200, json={"data": [{"embedding": [1.0]}]})
            if request.url.path == "/metrics":
                return httpx.Response(200, json={"rows": []})
            if request.url.path == "/publish":
                return httpx.Response(200, json={"external_publish_id": "x"})
            if request.url.path.endswith("chat/completions"):
                return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
            return httpx.Response(200, json={"text": "t"})

        client = _client(ok)
        s = _settings(
            asr_base_url="https://asr.local/v1",
            asr_api_key=SENTINEL_KEY,
            embed_base_url="https://e.local/v1",
            embed_api_key=SENTINEL_KEY,
            embed_model="m",
            distribution_base_url="https://gw.local",
            distribution_api_key=SENTINEL_KEY,
            insight_sync_base_url="https://sync.local",
            insight_sync_api_key=SENTINEL_KEY,
            conversation_base_url="https://llm.local/v1",
            conversation_api_key=SENTINEL_KEY,
            conversation_model="m",
        )
        asr = HttpAsrAdapter(
            s,
            source_resolver=lambda _a, _v: _coro("https://minio.local/a.mp3"),
            client=client,
        )
        embed = HttpEmbeddingAdapter(s, client=client)
        publish = HttpPublishAdapter(s, client=client)
        sync = HttpInsightSyncAdapter(s, client=client)
        turn = HttpConversationTurnAdapter(s, history_resolver=lambda _i: _rows(), client=client)

        await asr(asset_id="a", asset_version_id="v")
        await embed(texts=["x"])
        await publish(
            publish_id="p", tenant_id="t", platform="douyin",
            platform_account_id="pa", artifact_id="art",
        )
        await sync(platform="douyin", platform_account_ref="acc")
        await turn(
            tenant_id="t", conversation_id="c", turn_id="turn",
            context_message_ids=["m"],
        )
        await client.aclose()

        assert SENTINEL_KEY not in caplog.text
        # 也断言 SecretStr 的 repr 不会带出明文（配置对象本身）
        assert SENTINEL_KEY not in repr(s)
        assert SENTINEL_KEY not in json.dumps(s.safe_summary(), ensure_ascii=False)
