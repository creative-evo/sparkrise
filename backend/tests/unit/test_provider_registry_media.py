"""``app/provider_registry.py`` 媒体/平台段的注册行为测试。

## 守什么

1. **`registered_capabilities()` 不再是 []**：仓库原来的缺陷是「12 个能力
   一个都没注册」。这里断言媒体段会真的往注册表里写东西
   （``insight.import.read`` 无条件、``production.render`` 有 ffmpeg 时）。
2. **未配置 → 不注册 → 任务层显式失败**：对每个未配置的能力断言
   ``get_port(...) is None`` 且 ``require_port`` 抛 ``PortNotConfiguredError``
   且 ``.capability`` 正确（错误信息点名是哪一个）。
3. **只有 base_url 没有 key → 也不注册**：半配状态不能算「可用」。
4. **幂等 + 摘除**：先按全配置注册，再按空配置注册，旧注册必须消失
   （否则启动自检会误报「能力就绪」）。
5. **真跑一遍经过注册表的链路**：``get_port("production.render")`` 拿到的
   适配器真能出片；``get_port("insight.import.read")`` 真能读 CSV。
   这是「注册」与「契约」之间唯一真正的连接处。
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Any

import pytest

from sparkrise.app import provider_registry as registry
from sparkrise.common.config.settings import Settings
from sparkrise.common.external_ports import (
    CAP_ASSET_EMBED,
    CAP_ASSET_TRANSCRIBE,
    CAP_CONVERSATION_TURN,
    CAP_DISTRIBUTION_PUBLISH,
    CAP_INSIGHT_IMPORT_READ,
    CAP_INSIGHT_SYNC,
    CAP_PRODUCTION_RENDER,
    PortNotConfiguredError,
    get_port,
    registered_capabilities,
    require_port,
    reset_ports,
)
from sparkrise.modules.production.application.tasks import StepResult

SENTINEL_KEY = "sk-REGISTRY-must-not-be-logged-7c1d"
FFMPEG_AVAILABLE = shutil.which("ffmpeg") is not None


@pytest.fixture(autouse=True)
def _clean_ports() -> Any:
    """每个用例前后都清空注册表：注册是**进程级全局状态**，不清理会互相污染。"""
    reset_ports()
    yield
    reset_ports()


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "release_id": "test-release",
        "db_user": "sr_web",
        "db_password": "pwd",
        "redis_cache_password": "pwd",
        "redis_work_password": "pwd",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def _full(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "asr_base_url": "https://asr.local/v1",
        "asr_api_key": SENTINEL_KEY,
        "embed_base_url": "https://e.local/v1",
        "embed_api_key": SENTINEL_KEY,
        "embed_model": "bge-m3",
        "distribution_base_url": "https://gw.local",
        "distribution_api_key": SENTINEL_KEY,
        "insight_sync_base_url": "https://sync.local",
        "insight_sync_api_key": SENTINEL_KEY,
        "conversation_base_url": "https://llm.local/v1",
        "conversation_api_key": SENTINEL_KEY,
        "conversation_model": "gpt-x",
    }
    base.update(overrides)
    return _settings(**base)


#: 需要外部服务/凭据的 5 个（不含 import.read 与 render）
EXTERNAL_CAPS = (
    CAP_ASSET_TRANSCRIBE,
    CAP_ASSET_EMBED,
    CAP_DISTRIBUTION_PUBLISH,
    CAP_INSIGHT_SYNC,
    CAP_CONVERSATION_TURN,
)


# ---------------------------------------------------------------------------
# 未配置：不注册，且任务层显式失败
# ---------------------------------------------------------------------------


class TestUnconfigured:
    def test_import_reader_registered_without_any_config(self) -> None:
        """纯文件解析不需要任何配置——这是「本机真能跑」的那个。"""
        registry.register_configured_ports(_settings())
        assert CAP_INSIGHT_IMPORT_READ in registered_capabilities()
        assert get_port(CAP_INSIGHT_IMPORT_READ) is not None

    @pytest.mark.parametrize("capability", EXTERNAL_CAPS)
    def test_unconfigured_capabilities_are_not_registered(
        self, capability: str
    ) -> None:
        registry.register_configured_ports(_settings())
        assert get_port(capability) is None
        # 任务层就是这样失败的：require_port / get_port → None
        with pytest.raises(PortNotConfiguredError) as err:
            require_port(capability, task_name="test.task")
        assert err.value.capability == capability

    def test_registry_is_no_longer_empty(self) -> None:
        """回归原来的缺陷：全仓 0 处 register_port → registered_capabilities() == []。"""
        registry.register_configured_ports(_settings())
        registered = registered_capabilities()
        assert registered, "注册表仍为空：装配没生效"
        assert CAP_INSIGHT_IMPORT_READ in registered

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("asr_base_url", "https://asr.local/v1"),  # 有基址没 key
            ("embed_base_url", "https://e.local/v1"),
            ("distribution_base_url", "https://gw.local"),
            ("insight_sync_base_url", "https://sync.local"),
            ("conversation_base_url", "https://llm.local/v1"),
        ],
    )
    def test_half_configured_is_not_registered(self, field: str, value: str) -> None:
        """「只配了基址、没配 Key」**不算可用**（否则会一直 401，被误判为网络故障）。"""
        registry.register_configured_ports(_settings(**{field: value}))
        assert not set(EXTERNAL_CAPS) & set(registered_capabilities())

    def test_ffmpeg_missing_means_render_not_registered(self) -> None:
        """找不到 ffmpeg → 不注册（而不是注册一个「一调用就抛错」的壳）。"""
        registry.register_configured_ports(
            _settings(ffmpeg_path="definitely-not-ffmpeg-9f2a")
        )
        assert get_port(CAP_PRODUCTION_RENDER) is None


# ---------------------------------------------------------------------------
# 配置齐全：7 个都注册
# ---------------------------------------------------------------------------


class TestFullyConfigured:
    def test_all_media_capabilities_registered(self) -> None:
        registry.register_configured_ports(_full())
        registered = set(registered_capabilities())
        expected = set(registry.MEDIA_CAPABILITIES)
        if not FFMPEG_AVAILABLE:
            expected.discard(CAP_PRODUCTION_RENDER)
        assert expected <= registered, f"缺：{expected - registered}"

    def test_state_matches_registration(self) -> None:
        """``media_capability_state`` 的判定必须与真实注册结果一致。

        这是防「诊断说可用、实际没注册」的那类不一致。
        """
        settings = _full()
        state = registry.media_capability_state(settings)
        registry.register_configured_ports(settings)
        registered = set(registered_capabilities())
        for capability, ready in state.items():
            assert (capability in registered) is ready, f"{capability} 状态不一致"

    def test_returned_list_includes_both_groups(self) -> None:
        """返回值 = 媒体段 ∪ LLM 段（LLM 未配置时只有媒体段）。"""
        returned = registry.register_configured_ports(_full())
        assert set(returned) == set(registered_capabilities())
        assert CAP_INSIGHT_IMPORT_READ in returned

    def test_llm_capabilities_untouched(self) -> None:
        """媒体段不得注册/摘除 LLM 段的 5 个能力（owner 边界）。"""
        registry.register_configured_ports(_full())
        for capability in registry.LLM_CAPABILITIES:
            assert get_port(capability) is None


# ---------------------------------------------------------------------------
# 幂等与摘除
# ---------------------------------------------------------------------------


class TestIdempotence:
    def test_second_registration_with_empty_config_removes_ports(self) -> None:
        """配置改空后再注册：旧实现必须被摘掉（否则自检永远报「就绪」）。"""
        registry.register_configured_ports(_full())
        assert get_port(CAP_ASSET_TRANSCRIBE) is not None

        registry.register_configured_ports(_settings())
        for capability in EXTERNAL_CAPS:
            assert get_port(capability) is None, f"{capability} 残留了旧注册"

    def test_repeated_registration_is_stable(self) -> None:
        registry.register_configured_ports(_full())
        first = registered_capabilities()
        registry.register_configured_ports(_full())
        assert registered_capabilities() == first


# ---------------------------------------------------------------------------
# 不泄漏 Key
# ---------------------------------------------------------------------------


class TestNoSecretLeak:
    def test_registration_does_not_log_keys(self, caplog: pytest.LogCaptureFixture) -> None:
        caplog.set_level(logging.DEBUG)
        settings = _full()
        registry.register_configured_ports(settings)
        registry.register_configured_ports(settings)  # 幂等路径也走一遍
        assert SENTINEL_KEY not in caplog.text


# ---------------------------------------------------------------------------
# 经过注册表的真跑（注册 → 取端口 → 契约）
# ---------------------------------------------------------------------------


class TestRealRunThroughRegistry:
    @pytest.mark.skipif(not FFMPEG_AVAILABLE, reason="本机没有 ffmpeg")
    async def test_render_port_from_registry_produces_real_mp4(
        self, tmp_path: Path
    ) -> None:
        registry.register_configured_ports(
            _full(render_output_dir=str(tmp_path / "out"))
        )
        port = get_port(CAP_PRODUCTION_RENDER)
        assert port is not None

        # 造一张图（用 ffmpeg 自己生成）
        image = tmp_path / "in.png"
        import subprocess

        subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "color=c=red:s=320x240:d=1",
                "-frames:v", "1", str(image),
            ],
            check=True,
        )

        result = await port(
            task_id="task_registry",
            tenant_id="tenant_1",
            stage="render",
            source_snapshot={
                "images": [str(image)],
                "duration_per_image": 0.5,
                "resolution": "320x240",
                "actual_points": 3,
            },
            payload={"task_id": "task_registry"},
        )
        step = StepResult.model_validate(result)
        assert step.progress == 100
        out = Path((step.settle.output_key or "").removeprefix("file://"))
        assert out.is_file() and out.stat().st_size > 500

    async def test_import_reader_from_registry_reads_real_csv(
        self, tmp_path: Path
    ) -> None:
        registry.register_configured_ports(_settings())
        port = get_port(CAP_INSIGHT_IMPORT_READ)
        assert port is not None

        path = tmp_path / "in.csv"
        path.write_bytes(
            (
                "content_id,platform,platform_account_ref,metric_date,"
                "window_start,window_end,counts\n"
                "c_1,douyin,acc_1,2026-12-01,2026-12-01T00:00:00,"
                '2026-12-02T00:00:00,"{""views"": 7}"\n'
            ).encode("utf-8")
        )
        rows = await port(file_key=str(path), file_format="csv")
        assert rows[0]["counts"] == {"views": 7}


# ---------------------------------------------------------------------------
# 变异靶点（说明用测试）
# ---------------------------------------------------------------------------


def test_missing_config_must_raise_not_return_empty() -> None:
    """变异验证锚点：把「未配置就抛」改成「未配置返回 {}」→ 本用例必须红。

    这里断言的是**行为契约**：未注册时 ``require_port`` 一定抛，
    不是返回 ``None`` 让调用方静默继续。
    """
    reset_ports()
    with pytest.raises(PortNotConfiguredError):
        require_port(CAP_ASSET_TRANSCRIBE, task_name="sr.asset.parse.media")
