"""按配置注册外部能力端口（**装配层**，唯一 ``register_port`` 的地方）。

## 修的缺陷

``common/external_ports.py`` 的设计是「没注册就显式失败」——这比假成功好。
但全仓 ``register_port()`` 的**生产调用数为 0**：12 个能力全部未注册，
每条异步链路第一次调外部能力就抛 ``PortNotConfiguredError``。
``app/lifespan.py`` 的启动自检如实报出「12 个全缺」，但那只是**报告**，
没有人去装配。

本文件把「配置 → 能力」这一段接上。按 owner 分两段，**互不越界**：

| 段 | 能力 | owner |
| --- | --- | --- |
| LLM 类（5 个） | ``ai.provider`` / ``plan.generate`` / ``production.generate`` / ``viral.analyze`` / ``insight.report`` | 本文件前半（``LLM_CAPABILITIES``） |
| 媒体/平台类（7 个） | ``asset.transcribe`` / ``asset.embed`` / ``production.render`` / ``distribution.publish`` / ``insight.sync`` / ``insight.import.read`` / ``conversation.turn`` | 本文件 ``MEDIA_CAPABILITIES`` 段 |

两段的规则相同：**未配置 → 不注册**；配置齐全 → 注册；幂等（配置变空时把
旧注册摘掉）。摘除范围严格限于各自的常量元组，互不清理对方。

## 两条硬规则

1. **未配置 → 不注册**，不是「注册一个返回空结果的假实现」。
   假实现会让「没配」在运行期表现成「配了但内容为空」，比直接 503 难查得多。
2. **配置齐全 → 5 个一起注册**。它们共用同一组 ``llm_*`` 配置，
   缺任意一项时 5 个都发不出请求，所以不存在「部分可用」。

## 幂等

重复调用安全：配置齐全会**覆盖**注册（适配器无状态）；配置不齐会把
本文件的 5 个能力**摘掉**（``unregister_port``）——避免「先按 A 配置注册、
再按 B 配置调用」时残留一个指向旧端点的实现。摘除范围严格限于
``LLM_CAPABILITIES``，不碰别人的能力。
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from sparkrise.common import external_ports as ports
from sparkrise.common.external_ports import (
    CAP_AI_PROVIDER,
    CAP_ASSET_EMBED,
    CAP_ASSET_TRANSCRIBE,
    CAP_CONVERSATION_TURN,
    CAP_DISTRIBUTION_PUBLISH,
    CAP_INSIGHT_IMPORT_READ,
    CAP_INSIGHT_REPORT,
    CAP_INSIGHT_SYNC,
    CAP_PLAN_GENERATE,
    CAP_PRODUCTION_GENERATE,
    CAP_PRODUCTION_RENDER,
    CAP_VIRAL_ANALYZE,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.providers.brandvault import brandvault_config_problem
from sparkrise.common.providers.openai_compatible import llm_config_problem

if TYPE_CHECKING:
    from sparkrise.common.config.settings import Settings

log = get_logger("app.provider_registry")

#: 本文件负责的 5 个 LLM 能力（**只**动这些）
LLM_CAPABILITIES: Final[tuple[str, ...]] = (
    CAP_AI_PROVIDER,
    CAP_PLAN_GENERATE,
    CAP_PRODUCTION_GENERATE,
    CAP_VIRAL_ANALYZE,
    CAP_INSIGHT_REPORT,
)

#: 本文件负责的 **7 个媒体/平台类**能力（与 LLM 段互不重叠）
MEDIA_CAPABILITIES: Final[tuple[str, ...]] = (
    CAP_ASSET_TRANSCRIBE,
    CAP_ASSET_EMBED,
    CAP_PRODUCTION_RENDER,
    CAP_DISTRIBUTION_PUBLISH,
    CAP_INSIGHT_SYNC,
    CAP_INSIGHT_IMPORT_READ,
    CAP_CONVERSATION_TURN,
)


# ---------------------------------------------------------------------------
# 媒体/平台类 7 个能力
# ---------------------------------------------------------------------------


def register_media_ports(settings: Settings, *, transport: Any = None) -> list[str]:
    """按配置注册媒体/平台类能力，返回**本次注册成功的能力名**（已排序）。

    三种注册条件（详细理由见各 ``_register_*`` 与适配器模块 docstring）：

    | 能力 | 条件 |
    | --- | --- |
    | ``insight.import.read`` | 无条件（纯 CSV/JSON 解析，本机就能跑） |
    | ``production.render`` | 配了 brandvault → brandvault 实拍混剪；否则 ``shutil.which(ffmpeg_path)`` 命中 → 本机 ffmpeg |
    | 其余 5 个 | 基址 + 凭据（+ 模型名）都非空 |

    未配置的能力会被 ``unregister_port``（幂等：配置改空后不留旧实现）。

    :param transport: 只用于测试（``httpx.MockTransport`` 注入 5 个 HTTP 适配器）
    """
    registered: list[str] = []

    # ---- 1. 纯本地：文件导入读取（不需要任何配置）----
    from sparkrise.modules.insight.infrastructure.adapters.file_import_reader import (
        FileImportReader,
    )

    _safe_register(
        CAP_INSIGHT_IMPORT_READ, lambda: FileImportReader(settings), registered
    )

    # ---- 2. 渲染：配了 brandvault 用它（实拍混剪），否则本机 ffmpeg（图片幻灯片）----
    from sparkrise.modules.production.infrastructure.adapters.ffmpeg_render import (
        FfmpegRenderAdapter,
    )

    binary = (settings.ffmpeg_path or "ffmpeg").strip()
    if brandvault_config_problem(settings) is None:
        from sparkrise.modules.production.infrastructure.adapters.brandvault_render import (
            BrandvaultRenderAdapter,
        )

        _safe_register(
            CAP_PRODUCTION_RENDER,
            lambda: BrandvaultRenderAdapter(settings, client=_brandvault_client(settings, transport)),
            registered,
        )
    elif shutil.which(binary) or Path(binary).is_file():
        _safe_register(
            CAP_PRODUCTION_RENDER,
            lambda: FfmpegRenderAdapter(settings, binary=binary),
            registered,
        )
    else:
        # 不注册「一调用就抛错」的适配器：那会让启动自检误报「能力就绪」
        ports.unregister_port(CAP_PRODUCTION_RENDER)
        log.warning(
            "ffmpeg 未找到：production.render 不注册（渲染任务将显式失败）",
            extra=log_extra(
                event_name="provider.registry.ffmpeg_missing",
                error_type="toolchain_missing",
                safe_reason=f"path={binary}"[:120],
            ),
        )

    # ---- 3. 需要外部服务/凭据的 5 个 ----
    from sparkrise.modules.asset.infrastructure.adapters.http_asr import HttpAsrAdapter
    from sparkrise.modules.asset.infrastructure.adapters.http_embedding import (
        HttpEmbeddingAdapter,
    )
    from sparkrise.modules.conversation.infrastructure.adapters.http_turn import (
        HttpConversationTurnAdapter,
    )
    from sparkrise.modules.distribution.infrastructure.adapters.http_publish import (
        HttpPublishAdapter,
    )
    from sparkrise.modules.insight.infrastructure.adapters.platform_sync import (
        HttpInsightSyncAdapter,
    )

    client = _client_for(transport)
    _conditional(
        CAP_ASSET_TRANSCRIBE,
        ready=_filled(settings.asr_base_url) and _filled(settings.asr_api_key),
        build=lambda: HttpAsrAdapter(settings, client=client),
        registered=registered,
    )
    _conditional(
        CAP_ASSET_EMBED,
        ready=(
            _filled(settings.embed_base_url)
            and _filled(settings.embed_api_key)
            and _filled(settings.embed_model)
        ),
        build=lambda: HttpEmbeddingAdapter(settings, client=client),
        registered=registered,
    )
    _conditional(
        CAP_DISTRIBUTION_PUBLISH,
        ready=(
            _filled(settings.distribution_base_url)
            and _filled(settings.distribution_api_key)
        ),
        build=lambda: HttpPublishAdapter(settings, client=client),
        registered=registered,
    )
    _conditional(
        CAP_INSIGHT_SYNC,
        ready=(
            _filled(settings.insight_sync_base_url)
            and _filled(settings.insight_sync_api_key)
        ),
        build=lambda: HttpInsightSyncAdapter(settings, client=client),
        registered=registered,
    )
    _conditional(
        CAP_CONVERSATION_TURN,
        ready=(
            _filled(settings.conversation_base_url)
            and _filled(settings.conversation_api_key)
            and _filled(settings.conversation_model)
        ),
        build=lambda: HttpConversationTurnAdapter(settings, client=client),
        registered=registered,
    )
    return sorted(registered)


def registered_media_capabilities() -> list[str]:
    """当前**实际**已注册的媒体/平台类能力（供自检/测试）。"""
    return sorted(c for c in MEDIA_CAPABILITIES if ports.get_port(c) is not None)


def media_capability_state(settings: Settings) -> dict[str, bool]:
    """诊断用：7 个能力各自「按当前配置能不能注册」。**只读，不注册**。"""
    binary = (settings.ffmpeg_path or "ffmpeg").strip()
    return {
        CAP_ASSET_TRANSCRIBE: bool(
            _filled(settings.asr_base_url) and _filled(settings.asr_api_key)
        ),
        CAP_ASSET_EMBED: bool(
            _filled(settings.embed_base_url)
            and _filled(settings.embed_api_key)
            and _filled(settings.embed_model)
        ),
        CAP_PRODUCTION_RENDER: bool(
            brandvault_config_problem(settings) is None
            or shutil.which(binary)
            or Path(binary).is_file()
        ),
        CAP_DISTRIBUTION_PUBLISH: bool(
            _filled(settings.distribution_base_url)
            and _filled(settings.distribution_api_key)
        ),
        CAP_INSIGHT_SYNC: bool(
            _filled(settings.insight_sync_base_url)
            and _filled(settings.insight_sync_api_key)
        ),
        CAP_INSIGHT_IMPORT_READ: True,
        CAP_CONVERSATION_TURN: bool(
            _filled(settings.conversation_base_url)
            and _filled(settings.conversation_api_key)
            and _filled(settings.conversation_model)
        ),
    }


def _conditional(
    capability: str, *, ready: bool, build: Any, registered: list[str]
) -> None:
    """配置齐全就构造并注册；不齐就摘掉旧注册（不是注册假实现）。"""
    if not ready:
        ports.unregister_port(capability)
        return
    _safe_register(capability, build, registered)


def _safe_register(capability: str, build: Any, registered: list[str]) -> None:
    """构造 + 注册；构造失败（缺依赖等）只影响这一个能力。"""
    try:
        adapter = build()
    except Exception as exc:  # noqa: BLE001 - 单个能力装不上不该拖垮其余
        ports.unregister_port(capability)
        log.error(
            "媒体/平台能力注册失败（该能力保持未注册）",
            extra=log_extra(
                event_name="provider.registry.media_failed",
                error_type=type(exc).__name__,
                safe_reason=capability,
            ),
        )
        return
    ports.register_port(capability, adapter)
    registered.append(capability)


def _brandvault_client(settings: Settings, transport: Any) -> Any:
    """测试注入 ``httpx.MockTransport`` 时透传给 brandvault 客户端。"""
    from sparkrise.common.providers.brandvault import BrandvaultClient

    return BrandvaultClient(settings, transport=transport)


def _client_for(transport: Any) -> Any:
    """测试注入：``httpx.MockTransport`` → 一个共享的 AsyncClient。"""
    if transport is None:
        return None
    import httpx

    return httpx.AsyncClient(transport=transport)


def _filled(value: Any) -> bool:
    """``SecretStr`` / ``str`` 是否有非空值（**不返回明文**）。"""
    if value is None:
        return False
    getter = getattr(value, "get_secret_value", None)
    text = str(getter() if getter is not None else value).strip()
    return bool(text)



def _build_adapters(settings: Settings, *, transport: Any = None) -> list[tuple[str, Any]]:
    """构造 5 个适配器。

    import 放在函数内：``app/`` 顶层 import 会在 CLI/迁移等场景
    把整个 modules 树拉起来（启动变慢，且让循环依赖更容易出现）。
    """
    from sparkrise.modules.ai.infrastructure.adapters.provider_call import (
        AiProviderAdapter,
    )
    from sparkrise.modules.insight.infrastructure.adapters.report_generator import (
        InsightReportAdapter,
    )
    from sparkrise.modules.plan.infrastructure.adapters.plan_generator import (
        PlanGeneratorAdapter,
    )
    from sparkrise.modules.production.infrastructure.adapters.generation import (
        ProductionGenerationAdapter,
    )
    from sparkrise.modules.viral.infrastructure.adapters.analyzer import (
        ViralAnalyzeAdapter,
    )

    return [
        (CAP_AI_PROVIDER, AiProviderAdapter(settings, transport=transport)),
        (CAP_PLAN_GENERATE, PlanGeneratorAdapter(settings, transport=transport)),
        (
            CAP_PRODUCTION_GENERATE,
            ProductionGenerationAdapter(settings, transport=transport),
        ),
        (CAP_VIRAL_ANALYZE, ViralAnalyzeAdapter(settings, transport=transport)),
        (CAP_INSIGHT_REPORT, InsightReportAdapter(settings, transport=transport)),
    ]


def register_configured_ports(
    settings: Settings, *, transport: Any = None
) -> list[str]:
    """按配置注册可用的外部能力，返回**当前已注册的能力名**（已排序）。

    两组都跑一遍：**媒体/平台类 7 个**（:func:`register_media_ports`）+
    **LLM 类 5 个**（本函数下半段）。任一能力未配置就不注册：任务侧照旧抛
    ``PortNotConfiguredError``（E0007/503），运维能在启动日志里看到原因。

    :param transport: 只用于测试（``httpx.MockTransport`` 注入到 HTTP 适配器）
    """
    # 先媒体/平台段：它的「无条件注册」能力（文件导入解析）不依赖 LLM 配置，
    # 不能被下半段「LLM 未配置就提前 return」带走。
    register_media_ports(settings, transport=transport)

    llm_registered = _register_llm_ports(settings, transport=transport)
    return sorted(set(llm_registered) | set(registered_media_capabilities()))


def _register_llm_ports(settings: Settings, *, transport: Any = None) -> list[str]:
    """LLM 类 5 个（原 ``register_configured_ports`` 主体，行为不变）。"""
    problem = llm_config_problem(settings)
    if problem is not None:
        for capability in LLM_CAPABILITIES:
            # 幂等：配置变空时把旧注册摘掉，避免「指向已失效端点」的实现残留
            ports.unregister_port(capability)
        log.warning(
            "LLM 能力未配置：5 个能力保持未注册，调用时将显式 PortNotConfiguredError",
            extra=log_extra(
                event_name="provider.registry.llm_unconfigured",
                error_type="config_missing",
                safe_reason=problem,
            ),
        )
        return []

    registered: list[str] = []
    for capability, adapter in _build_adapters(settings, transport=transport):
        try:
            ports.register_port(capability, adapter)
        except Exception as exc:  # noqa: BLE001 - 单个能力装不上不该拖垮其余
            log.error(
                "外部能力注册失败（该能力保持未注册）",
                extra=log_extra(
                    event_name="provider.registry.failed",
                    error_type=type(exc).__name__,
                ),
            )
            continue
        registered.append(capability)

    log.info(
        "外部能力已注册（LLM 类）",
        extra=log_extra(event_name="provider.registry.ready"),
    )
    return sorted(registered)


def registered_llm_capabilities() -> list[str]:
    """当前**实际**已注册的 LLM 类能力（供自检/测试）。"""
    return sorted(c for c in LLM_CAPABILITIES if ports.get_port(c) is not None)


__all__ = [
    "LLM_CAPABILITIES",
    "MEDIA_CAPABILITIES",
    "media_capability_state",
    "register_configured_ports",
    "register_media_ports",
    "registered_llm_capabilities",
    "registered_media_capabilities",
]
