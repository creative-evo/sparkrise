"""5 个 LLM 适配器 + 注册机制：契约映射 / 未配置行为 / 不静默成功。

## 本文件守什么

| 断言 | 守的是 |
| --- | --- |
| 未配置 → 注册表为空、`get_port` 为 `None`、适配器构造抛 `PortNotConfiguredError` | 「没配」必须显式失败，不能静默降级 |
| 配置齐全 → 5 个能力全部注册（且只注册这 5 个） | 注册机制真的接上了 |
| 适配器返回值能通过**真实契约模型**的 `model_validate` | 映射对了，且没有多/少字段（`extra="forbid"`） |
| 模型输出畸形/超时 → 抛错，不返回 `succeeded` | 不假成功 |
| 适配器请求体里含正确的 prompt 上下文 | 真的发出了请求，不是空转 |
| 日志/异常里没有 api_key | 凭据不泄漏 |
| 适配器内的 `TASK_NAME` 与 tasks.py 常量一致 | 端口报错时能指对任务 |

**没有真实 API key**：全部走 ``httpx.MockTransport``（mock HTTP，不 mock 适配器），
所以验证的是「请求形状 + 响应解析 + 错误处理」，不是「供应商真的回得好」。
"""

from __future__ import annotations

import json
import logging
import os
from datetime import date
from typing import Any

import httpx
import pytest

from sparkrise.app import worker_bootstrap as wb
from sparkrise.common import external_ports as ports
from sparkrise.common.config.settings import Settings
from sparkrise.common.external_ports import (
    CAP_AI_PROVIDER,
    CAP_ASSET_EMBED,
    CAP_ASSET_TRANSCRIBE,
    CAP_CONVERSATION_TURN,
    CAP_DISTRIBUTION_PUBLISH,
    CAP_INSIGHT_REPORT,
    CAP_PRODUCTION_GENERATE,
    CAP_VIRAL_ANALYZE,
    CAP_PLAN_GENERATE,
    PortNotConfiguredError,
)
from sparkrise.common.providers.openai_compatible import (
    ProviderResponseError,
    ProviderUnavailableError,
)

BASE = "https://llm.example.com/v1"
KEY = "sk-test-DO-NOT-LEAK-0123456789"
MODEL = "test-model"


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch) -> Any:
    """清空注册表 + 清掉外部 SPARKRISE_* 环境变量（extra=forbid 会拒未知键）。"""
    for key in list(os.environ):
        if key.startswith("SPARKRISE_"):
            monkeypatch.delenv(key, raising=False)
    ports.reset_ports()
    yield
    ports.reset_ports()


def _settings(**over: Any) -> Settings:
    base: dict[str, Any] = {
        "release_id": "test-release-1",
        "db_user": "sr",
        "db_password": "pwd",
        "redis_cache_password": "pwd",
        "redis_work_password": "pwd",
    }
    base.update(over)
    return Settings(**base)


def _configured(**over: Any) -> Settings:
    base: dict[str, Any] = {
        "llm_base_url": BASE,
        "llm_api_key": KEY,
        "llm_model_default": MODEL,
    }
    base.update(over)
    return _settings(**base)


class _Stub:
    """HTTP 层替身：记录请求，返回固定响应（或抛固定异常）。"""

    def __init__(
        self,
        content: str | None = None,
        *,
        status: int = 200,
        body: dict[str, Any] | None = None,
        raise_exc: Exception | None = None,
        raw_text: str | None = None,
    ) -> None:
        self.requests: list[httpx.Request] = []
        self._content = content
        self._status = status
        self._body = body
        self._raise = raise_exc
        self._raw = raw_text

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self._raise is not None:
            raise self._raise
        if self._raw is not None:
            return httpx.Response(self._status, text=self._raw)
        if self._body is not None:
            return httpx.Response(self._status, json=self._body)
        return httpx.Response(self._status, json=_completion(self._content or ""))

    def transport(self) -> httpx.AsyncBaseTransport:
        return httpx.MockTransport(self)

    def body_of(self, index: int = 0) -> dict[str, Any]:
        return json.loads(self.requests[index].content)


def _completion(content: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-test-1",
        "object": "chat.completion",
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": content},
             "finish_reason": "stop"}
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


# ---------------------------------------------------------------------------
# 1. 未配置：不注册、构造即抛
# ---------------------------------------------------------------------------


class TestUnconfigured:
    def test_llm_capabilities_are_not_registered(self) -> None:
        """未配置 → 5 个 LLM 能力都不注册（媒体/平台段由另一位 owner 负责，不在本断言内）。"""
        from sparkrise.app.provider_registry import (
            LLM_CAPABILITIES,
            register_configured_ports,
            registered_llm_capabilities,
        )

        registered = register_configured_ports(_settings())

        assert registered_llm_capabilities() == []
        assert not (set(registered) & set(LLM_CAPABILITIES))
        for capability in LLM_CAPABILITIES:
            assert ports.get_port(capability) is None

    @pytest.mark.parametrize(
        "missing",
        [
            {"llm_base_url": ""},
            {"llm_api_key": ""},
            {"llm_model_default": ""},
        ],
    )
    def test_any_missing_field_keeps_every_llm_capability_unregistered(
        self, missing: dict[str, Any]
    ) -> None:
        """缺任意一项 → 5 个都不可用（不存在「部分可用」）。"""
        from sparkrise.app.provider_registry import (
            LLM_CAPABILITIES,
            register_configured_ports,
        )

        registered = register_configured_ports(_configured(**missing))
        assert not (set(registered) & set(LLM_CAPABILITIES))

    def test_bad_scheme_is_treated_as_missing(self) -> None:
        from sparkrise.app.provider_registry import (
            LLM_CAPABILITIES,
            register_configured_ports,
        )

        registered = register_configured_ports(_configured(llm_base_url="llm.example.com"))
        assert not (set(registered) & set(LLM_CAPABILITIES))

    @pytest.mark.parametrize(
        ("module_path", "class_name", "capability"),
        [
            ("sparkrise.modules.ai.infrastructure.adapters.provider_call", "AiProviderAdapter", CAP_AI_PROVIDER),
            ("sparkrise.modules.plan.infrastructure.adapters.plan_generator", "PlanGeneratorAdapter", CAP_PLAN_GENERATE),
            ("sparkrise.modules.production.infrastructure.adapters.generation", "ProductionGenerationAdapter", CAP_PRODUCTION_GENERATE),
            ("sparkrise.modules.viral.infrastructure.adapters.analyzer", "ViralAnalyzeAdapter", CAP_VIRAL_ANALYZE),
            ("sparkrise.modules.insight.infrastructure.adapters.report_generator", "InsightReportAdapter", CAP_INSIGHT_REPORT),
        ],
    )
    def test_adapter_construction_raises_port_not_configured(
        self, module_path: str, class_name: str, capability: str
    ) -> None:
        import importlib

        cls = getattr(importlib.import_module(module_path), class_name)
        with pytest.raises(PortNotConfiguredError) as ei:
            cls(_settings())
        assert ei.value.capability == capability
        assert ei.value.http_status == 503

    def test_task_side_still_raises_when_unregistered(self) -> None:
        """注册器没注册 → 任务层 ``get_port`` 仍是 None（这是显式失败的入口）。"""
        from sparkrise.app.provider_registry import register_configured_ports

        register_configured_ports(_settings())
        assert ports.get_port(CAP_AI_PROVIDER) is None
        with pytest.raises(PortNotConfiguredError):
            ports.require_port(CAP_AI_PROVIDER, task_name="sr.ai.provider.interactive")


# ---------------------------------------------------------------------------
# 2. 配置齐全：只注册这 5 个
# ---------------------------------------------------------------------------


class TestRegistry:
    def test_registers_exactly_the_five_llm_capabilities(self) -> None:
        from sparkrise.app.provider_registry import (
            LLM_CAPABILITIES,
            register_configured_ports,
            registered_llm_capabilities,
        )

        registered = register_configured_ports(_configured())

        assert registered_llm_capabilities() == sorted(LLM_CAPABILITIES)
        assert len(LLM_CAPABILITIES) == 5
        assert set(LLM_CAPABILITIES) <= set(registered)

    def test_unregistering_llm_does_not_touch_media_capabilities(self) -> None:
        """两段各管各的：清空 LLM 配置不许把媒体/平台段的注册一起摘掉。"""
        from sparkrise.app.provider_registry import (
            register_configured_ports,
            registered_media_capabilities,
        )

        register_configured_ports(_configured())
        media_before = registered_media_capabilities()

        register_configured_ports(_settings())  # LLM 配置清空
        assert registered_media_capabilities() == media_before
        assert ports.get_port(CAP_AI_PROVIDER) is None

    def test_idempotent(self) -> None:
        from sparkrise.app.provider_registry import register_configured_ports

        first = register_configured_ports(_configured())
        second = register_configured_ports(_configured())
        assert first == second

    def test_reconfiguring_to_empty_unregisters(self) -> None:
        """配置被清空后必须摘掉旧实现：否则仍会外呼一个已失效的端点。"""
        from sparkrise.app.provider_registry import register_configured_ports

        register_configured_ports(_configured())
        assert ports.get_port(CAP_AI_PROVIDER) is not None

        from sparkrise.app.provider_registry import registered_llm_capabilities

        register_configured_ports(_settings())
        assert registered_llm_capabilities() == []
        assert ports.get_port(CAP_AI_PROVIDER) is None

    def test_registry_injects_transport(self) -> None:
        """注册出的适配器用的就是我们注入的 transport（证明注册的是真适配器）。"""
        from sparkrise.app.provider_registry import register_configured_ports

        stub = _Stub("hi")
        register_configured_ports(_configured(), transport=stub.transport())
        adapter = ports.get_port(CAP_AI_PROVIDER)
        assert adapter is not None
        assert adapter.model == MODEL


# ---------------------------------------------------------------------------
# 3. ai.provider 适配器
# ---------------------------------------------------------------------------


class TestAiProviderAdapter:
    async def test_returns_provider_outcome_contract(self) -> None:
        from sparkrise.modules.ai.application.tasks import ProviderOutcome
        from sparkrise.modules.ai.infrastructure.adapters.provider_call import (
            AiProviderAdapter,
        )

        stub = _Stub("模型回答")
        adapter = AiProviderAdapter(_configured(), transport=stub.transport())

        produced = await adapter(
            call_id="call_1",
            tenant_id="t1",
            model_version_id="mv1",
            prompt_version_id="pv1",
            provider_code="openai",
            provider_account_ref="pacc1",
            lane="interactive",
            payload={"call_id": "call_1", "messages": [{"role": "user", "content": "你好"}]},
        )

        outcome = ProviderOutcome.model_validate(produced)  # extra=forbid 会抓多余键
        assert outcome.status == "succeeded"
        assert outcome.usage == {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "total_tokens": 15,
        }
        assert outcome.external_task_id == "chatcmpl-test-1"
        assert outcome.estimated_cost is None and outcome.actual_cost is None

        body = stub.body_of()
        assert body["model"] == MODEL
        assert body["messages"] == [{"role": "user", "content": "你好"}]

    async def test_prompt_string_becomes_user_message(self) -> None:
        from sparkrise.modules.ai.infrastructure.adapters.provider_call import (
            AiProviderAdapter,
        )

        stub = _Stub("ok")
        adapter = AiProviderAdapter(_configured(), transport=stub.transport())
        await adapter(
            call_id="c1", tenant_id="t1", model_version_id="mv", prompt_version_id=None,
            provider_code="openai", provider_account_ref="p", lane="batch",
            payload={"prompt": "写一句 slogan"},
        )
        assert stub.body_of()["messages"] == [{"role": "user", "content": "写一句 slogan"}]

    async def test_missing_prompt_raises_instead_of_sending_empty(self) -> None:
        from sparkrise.common.contracts.errors import ValidationError
        from sparkrise.modules.ai.infrastructure.adapters.provider_call import (
            AiProviderAdapter,
        )

        stub = _Stub("ok")
        adapter = AiProviderAdapter(_configured(), transport=stub.transport())
        with pytest.raises(ValidationError, match="messages"):
            await adapter(
                call_id="c1", tenant_id="t1", model_version_id="mv",
                prompt_version_id="pv", provider_code="openai",
                provider_account_ref="p", lane="batch",
                payload={"call_id": "c1"},
            )
        assert stub.requests == [], "缺 prompt 时不该发请求"

    async def test_timeout_raises_not_succeeds(self) -> None:
        from sparkrise.modules.ai.infrastructure.adapters.provider_call import (
            AiProviderAdapter,
        )

        stub = _Stub(raise_exc=httpx.ReadTimeout("boom"))
        adapter = AiProviderAdapter(
            _configured(llm_timeout_seconds=0.1), transport=stub.transport()
        )
        with pytest.raises(ProviderUnavailableError):
            await adapter(
                call_id="c1", tenant_id="t1", model_version_id="mv",
                prompt_version_id="pv", provider_code="openai",
                provider_account_ref="p", lane="batch",
                payload={"prompt": "hi"},
            )


# ---------------------------------------------------------------------------
# 4. plan.generate 适配器
# ---------------------------------------------------------------------------


class TestPlanAdapter:
    async def test_maps_items_to_ready(self) -> None:
        from sparkrise.modules.plan.application.tasks import PlanResult
        from sparkrise.modules.plan.infrastructure.adapters.plan_generator import (
            PlanGeneratorAdapter,
        )

        produced_json = json.dumps(
            {"items": [{"scheduled_date": "2026-12-15", "title": "秋季通勤穿搭",
                        "angle": "痛点", "format": "image_text", "platform": "douyin",
                        "script": "开场：早八通勤 3 分钟搞定穿搭。",
                        "storyboard": [{"shot": 1, "visual": "地铁口开场"}]}],
             "notes": "ok"}
        )
        stub = _Stub(f"```json\n{produced_json}\n```")
        adapter = PlanGeneratorAdapter(_configured(), transport=stub.transport())

        produced = await adapter(
            plan_id="p1", tenant_id="t1",
            input_snapshot={"brand": "SPARK", "goal": "涨粉"},
            payload={"plan_id": "p1"},
        )

        result = PlanResult.model_validate(produced)
        assert result.status == "ready"
        assert result.error_code is None
        # 内容随结果返回（UE-port-22 缺口 3）：不是只有状态
        assert result.items is not None and len(result.items) == 1
        item = result.items[0]
        assert item.schedule_date == date(2026, 12, 15)   # scheduled_date 别名归一
        assert item.content_type == "image"               # image_text → image
        assert item.script.startswith("开场")
        assert item.storyboard == [{"shot": 1, "visual": "地铁口开场"}]

        body = stub.body_of()
        assert "计划输入快照" in body["messages"][1]["content"]
        assert "SPARK" in body["messages"][1]["content"]

    async def test_items_without_script_raise_instead_of_dropping(self) -> None:
        """有条目但没脚本：抛错（不静默丢条目、不假成功）。"""
        from sparkrise.modules.plan.infrastructure.adapters.plan_generator import (
            PlanGeneratorAdapter,
        )

        stub = _Stub(json.dumps(
            {"items": [{"schedule_date": "2026-12-15", "title": "无脚本条目"}]}
        ))
        with pytest.raises(ProviderResponseError, match="script"):
            await PlanGeneratorAdapter(_configured(), transport=stub.transport())(
                plan_id="p1", tenant_id="t1", input_snapshot={}, payload={}
            )

    async def test_model_reported_shortage_maps_to_failed(self) -> None:
        from sparkrise.modules.plan.application.tasks import PlanResult
        from sparkrise.modules.plan.infrastructure.adapters.plan_generator import (
            ERROR_PLAN_INCOMPLETE,
            PlanGeneratorAdapter,
        )

        stub = _Stub(json.dumps({"error": "缺少品牌调性"}))
        produced = await PlanGeneratorAdapter(
            _configured(), transport=stub.transport()
        )(plan_id="p1", tenant_id="t1", input_snapshot={}, payload={})

        result = PlanResult.model_validate(produced)
        assert result.status == "failed"
        assert result.error_code == ERROR_PLAN_INCOMPLETE

    @pytest.mark.parametrize(
        "content",
        [
            json.dumps({"items": []}),          # 空数组：等于没生成
            json.dumps({"notes": "no items"}),  # 缺 items
            "抱歉，我无法生成计划",              # 不是 JSON
        ],
    )
    async def test_unusable_output_raises(self, content: str) -> None:
        from sparkrise.modules.plan.infrastructure.adapters.plan_generator import (
            PlanGeneratorAdapter,
        )

        stub = _Stub(content)
        with pytest.raises(ProviderResponseError):
            await PlanGeneratorAdapter(_configured(), transport=stub.transport())(
                plan_id="p1", tenant_id="t1", input_snapshot={}, payload={}
            )


# ---------------------------------------------------------------------------
# 5. production.generate 适配器
# ---------------------------------------------------------------------------


class TestProductionAdapter:
    async def test_maps_shots_to_full_progress_without_settle(self) -> None:
        from sparkrise.modules.production.application.tasks import StepResult
        from sparkrise.modules.production.infrastructure.adapters.generation import (
            ProductionGenerationAdapter,
        )

        content = json.dumps(
            {"shots": [{"index": 1, "duration_sec": 3.0, "visual": "开场特写",
                        "voiceover": "…", "asset_refs": ["ast_1"]}],
             "total_duration_sec": 30}
        )
        stub = _Stub(content)
        adapter = ProductionGenerationAdapter(_configured(), transport=stub.transport())

        produced = await adapter(
            task_id="tk1", tenant_id="t1", stage="generation",
            source_snapshot={"script": "开场…"}, payload={"task_id": "tk1"},
        )

        step = StepResult.model_validate(produced)
        assert step.progress == 100
        assert step.settle is None, "生成阶段不许自己结算点数（计费是调用方的事）"

    async def test_model_reported_shortage_raises(self) -> None:
        from sparkrise.modules.production.infrastructure.adapters.generation import (
            ProductionGenerationAdapter,
        )

        with pytest.raises(ProviderResponseError):
            await ProductionGenerationAdapter(
                _configured(), transport=_Stub(json.dumps({"error": "素材不足"})).transport()
            )(task_id="tk1", tenant_id="t1", stage="generation", source_snapshot={}, payload={})

    async def test_wrong_stage_rejected(self) -> None:
        from sparkrise.common.contracts.errors import ValidationError
        from sparkrise.modules.production.infrastructure.adapters.generation import (
            ProductionGenerationAdapter,
        )

        with pytest.raises(ValidationError, match="stage"):
            await ProductionGenerationAdapter(
                _configured(), transport=_Stub("{}").transport()
            )(task_id="tk1", tenant_id="t1", stage="render", source_snapshot={}, payload={})


# ---------------------------------------------------------------------------
# 6. viral.analyze 适配器
# ---------------------------------------------------------------------------


class TestViralAdapter:
    async def test_maps_structure_hooks_degrades(self) -> None:
        from sparkrise.modules.viral.application.tasks import ViralResult
        from sparkrise.modules.viral.infrastructure.adapters.analyzer import (
            ViralAnalyzeAdapter,
        )

        content = json.dumps(
            {
                "structure": {"hook": "前3秒反转", "rhythm": "快切", "cta": "评论区"},
                "hooks": [{"type": "反常识", "span": "0-3s", "why": "制造悬念"}],
                "degrades": None,
            }
        )
        stub = _Stub(content)
        produced = await ViralAnalyzeAdapter(
            _configured(), transport=stub.transport()
        )(
            viral_id="v1", tenant_id="t1", source_url="https://x/1",
            source_key="k1", payload={"transcript": "大家好，今天讲三件事…"},
        )

        result = ViralResult.model_validate(produced)
        assert result.structure["hook"] == "前3秒反转"
        assert len(result.hooks) == 1
        assert result.degrades is None

        body = stub.body_of()
        assert "大家好" in body["messages"][1]["content"], "字幕文本必须进 prompt"

    async def test_empty_structure_raises(self) -> None:
        from sparkrise.modules.viral.infrastructure.adapters.analyzer import (
            ViralAnalyzeAdapter,
        )

        with pytest.raises(ProviderResponseError, match="structure"):
            await ViralAnalyzeAdapter(
                _configured(), transport=_Stub(json.dumps({"structure": {}, "hooks": []})).transport()
            )(viral_id="v1", tenant_id="t1", payload={"transcript": "文本"})

    async def test_missing_text_raises_instead_of_guessing_from_url(self) -> None:
        from sparkrise.common.contracts.errors import ValidationError
        from sparkrise.modules.viral.infrastructure.adapters.analyzer import (
            ViralAnalyzeAdapter,
        )

        stub = _Stub("{}")
        with pytest.raises(ValidationError, match="transcript"):
            await ViralAnalyzeAdapter(_configured(), transport=stub.transport())(
                viral_id="v1", tenant_id="t1", source_url="https://x/1",
                source_key=None, payload={"viral_id": "v1"},
            )
        assert stub.requests == []


# ---------------------------------------------------------------------------
# 7. insight.report 适配器
# ---------------------------------------------------------------------------


class TestInsightAdapter:
    async def test_maps_conclusion_and_evidence(self) -> None:
        from sparkrise.modules.insight.infrastructure.adapters.report_generator import (
            InsightReportAdapter,
        )
        from sparkrise.modules.insight.infrastructure.persistence.repositories import (
            EVIDENCE_STATUS,
        )

        content = json.dumps(
            {
                "conclusion": "本周播放量环比 +18%，主要来自 12/09 那条",
                "evidence": [{"metric": "views", "value": 18000, "comparison": "+18%"}],
                "evidence_status": "sufficient",
            }
        )
        stub = _Stub(content)
        produced = await InsightReportAdapter(
            _configured(), transport=stub.transport()
        )(
            report_type="weekly", target_id="brand_1",
            data_snapshot={"views": 18000}, payload={"report_id": "r1"},
        )

        # 任务侧的判定就是这两个：dict + 非空 conclusion
        assert isinstance(produced, dict)
        assert produced["conclusion"]
        assert produced["evidence_status"] in EVIDENCE_STATUS
        assert isinstance(produced["evidence"], list)
        assert "views" in stub.body_of()["messages"][1]["content"]

    async def test_empty_conclusion_raises(self) -> None:
        from sparkrise.modules.insight.infrastructure.adapters.report_generator import (
            InsightReportAdapter,
        )

        with pytest.raises(ProviderResponseError, match="conclusion"):
            await InsightReportAdapter(
                _configured(), transport=_Stub(json.dumps({"conclusion": "  "})).transport()
            )(report_type="weekly", target_id="b1", data_snapshot={}, payload={})

    async def test_illegal_evidence_status_raises(self) -> None:
        from sparkrise.modules.insight.infrastructure.adapters.report_generator import (
            InsightReportAdapter,
        )

        with pytest.raises(ProviderResponseError, match="evidence_status"):
            await InsightReportAdapter(
                _configured(),
                transport=_Stub(
                    json.dumps({"conclusion": "x", "evidence_status": "enough"})
                ).transport(),
            )(report_type="weekly", target_id="b1", data_snapshot={}, payload={})

    async def test_absent_evidence_status_uses_default(self) -> None:
        from sparkrise.modules.insight.infrastructure.adapters.report_generator import (
            DEFAULT_EVIDENCE_STATUS,
            InsightReportAdapter,
        )

        produced = await InsightReportAdapter(
            _configured(),
            transport=_Stub(json.dumps({"conclusion": "ok"})).transport(),
        )(report_type="weekly", target_id="b1", data_snapshot={}, payload={})
        assert produced["evidence_status"] == DEFAULT_EVIDENCE_STATUS


# ---------------------------------------------------------------------------
# 8. 不假成功：畸形响应 / 5xx 一律抛
# ---------------------------------------------------------------------------


class TestNoPseudoSuccess:
    @pytest.mark.parametrize(
        ("adapter_factory", "kwargs"),
        [
            (
                "sparkrise.modules.plan.infrastructure.adapters.plan_generator:PlanGeneratorAdapter",
                {"plan_id": "p1", "tenant_id": "t1", "input_snapshot": {}, "payload": {}},
            ),
            (
                "sparkrise.modules.insight.infrastructure.adapters.report_generator:InsightReportAdapter",
                {"report_type": "weekly", "target_id": "b1", "data_snapshot": {}, "payload": {}},
            ),
        ],
    )
    async def test_malformed_content_raises(
        self, adapter_factory: str, kwargs: dict[str, Any]
    ) -> None:
        import importlib

        module_path, class_name = adapter_factory.split(":")
        cls = getattr(importlib.import_module(module_path), class_name)
        stub = _Stub("这不是 JSON")
        with pytest.raises(ProviderResponseError):
            await cls(_configured(), transport=stub.transport())(**kwargs)

    async def test_provider_5xx_raises_unavailable(self) -> None:
        from sparkrise.modules.insight.infrastructure.adapters.report_generator import (
            InsightReportAdapter,
        )

        stub = _Stub(body={"error": "down"}, status=503)
        with pytest.raises(ProviderUnavailableError):
            await InsightReportAdapter(_configured(), transport=stub.transport())(
                report_type="weekly", target_id="b1", data_snapshot={}, payload={}
            )

    async def test_provider_401_raises_rejected(self) -> None:
        from sparkrise.common.providers.openai_compatible import ProviderRejectedError
        from sparkrise.modules.insight.infrastructure.adapters.report_generator import (
            InsightReportAdapter,
        )

        stub = _Stub(body={"error": "unauthorized"}, status=401)
        with pytest.raises(ProviderRejectedError):
            await InsightReportAdapter(_configured(), transport=stub.transport())(
                report_type="weekly", target_id="b1", data_snapshot={}, payload={}
            )

    async def test_adapter_logs_do_not_leak_key(self, caplog: pytest.LogCaptureFixture) -> None:
        from sparkrise.modules.insight.infrastructure.adapters.report_generator import (
            InsightReportAdapter,
        )

        caplog.set_level(logging.DEBUG)
        stub = _Stub(body={"error": "down"}, status=503)
        with pytest.raises(ProviderUnavailableError):
            await InsightReportAdapter(_configured(), transport=stub.transport())(
                report_type="weekly", target_id="b1", data_snapshot={}, payload={}
            )
        assert caplog.records
        rendered = caplog.text + "\n".join(
            str(record.__dict__) for record in caplog.records
        )
        assert KEY not in rendered


# ---------------------------------------------------------------------------
# 9. 与 tasks.py 的常量不脱节
# ---------------------------------------------------------------------------


class TestTaskNameAgreement:
    def test_task_names_match_application_layer(self) -> None:
        from sparkrise.modules.ai.application.tasks import (
            TASK_NAME_PROVIDER_BATCH,
            TASK_NAME_PROVIDER_INTERACTIVE,
        )
        from sparkrise.modules.ai.infrastructure.adapters.provider_call import (
            TASK_NAMES as AI_TASK_NAMES,
        )
        from sparkrise.modules.insight.application.tasks import TASK_NAME_REPORT
        from sparkrise.modules.insight.infrastructure.adapters.report_generator import (
            TASK_NAME as INSIGHT_TASK,
        )
        from sparkrise.modules.plan.application.tasks import TASK_NAME_PLAN
        from sparkrise.modules.plan.infrastructure.adapters.plan_generator import (
            TASK_NAME as PLAN_TASK,
        )
        from sparkrise.modules.production.application.tasks import TASK_NAME_GENERATION
        from sparkrise.modules.production.infrastructure.adapters.generation import (
            TASK_NAME as PRODUCTION_TASK,
        )
        from sparkrise.modules.viral.application.tasks import TASK_NAME_VIRAL
        from sparkrise.modules.viral.infrastructure.adapters.analyzer import (
            TASK_NAME as VIRAL_TASK,
        )

        assert AI_TASK_NAMES == (TASK_NAME_PROVIDER_INTERACTIVE, TASK_NAME_PROVIDER_BATCH)
        assert PLAN_TASK == TASK_NAME_PLAN
        assert PRODUCTION_TASK == TASK_NAME_GENERATION
        assert VIRAL_TASK == TASK_NAME_VIRAL
        assert INSIGHT_TASK == TASK_NAME_REPORT


# ---------------------------------------------------------------------------
# 10. 装配接线（worker 侧）
# ---------------------------------------------------------------------------


class TestWorkerWiring:
    """装配接线：``install_worker_assembly(settings=...)`` 真的去注册了 LLM 能力。

    注意 ``import sparkrise.runtime.tasks`` 会构造 Celery app（它读
    ``get_settings()``），所以这里必须先把最小环境变量放回去——
    本文件的 autouse fixture 会把 ``SPARKRISE_*`` 全删掉以保证
    ``extra="forbid"`` 不被误触发。
    """

    def test_install_assembly_registers_configured_ports(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sparkrise.app.provider_registry import (
            LLM_CAPABILITIES,
            registered_llm_capabilities,
        )

        _export_min_env(monkeypatch)
        wb.reset_worker_bootstrap()
        try:
            wb.install_worker_assembly(lambda _loop: object(), settings=_configured())
            assert registered_llm_capabilities() == sorted(LLM_CAPABILITIES)
        finally:
            wb.reset_worker_bootstrap()

    def test_install_assembly_without_settings_registers_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _export_min_env(monkeypatch)
        wb.reset_worker_bootstrap()
        try:
            wb.install_worker_assembly(lambda _loop: object())
            assert ports.get_port(CAP_AI_PROVIDER) is None
        finally:
            wb.reset_worker_bootstrap()

    def test_install_assembly_unconfigured_registers_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _export_min_env(monkeypatch)
        wb.reset_worker_bootstrap()
        try:
            wb.install_worker_assembly(lambda _loop: object(), settings=_settings())
            assert ports.get_port(CAP_PLAN_GENERATE) is None
        finally:
            wb.reset_worker_bootstrap()


def _export_min_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """最小可用环境变量（Celery app 构造时 ``get_settings()`` 需要）。"""
    from sparkrise.common.config.settings import get_settings

    for key, value in {
        "SPARKRISE_RELEASE_ID": "test-release-1",
        "SPARKRISE_DB_USER": "sr",
        "SPARKRISE_DB_PASSWORD": "pwd",
        "SPARKRISE_REDIS_CACHE_PASSWORD": "pwd",
        "SPARKRISE_REDIS_WORK_PASSWORD": "pwd",
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
