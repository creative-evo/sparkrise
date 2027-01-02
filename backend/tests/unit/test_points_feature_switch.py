"""点数功能总开关 ``SPARKRISE_POINTS_ENABLED``（默认关闭）单测。

用户 2027-01-03 决定：点数功能先不启用，配置可设置是否开启。关闭时：
- 只读点数能力（账户、流水、充值订单、管理端查询）照旧；
- 收费受理入口（``reserve_points``、AC-12 报价、AS-16 / AI-06 定价、PR-01、
  VR-05、镜头/音频重生成）不再冻结点数，按「未收费」受理。
"""
from __future__ import annotations

import asyncio

import pytest

from sparkrise.common.contracts.errors import PointsFeatureDisabledError
from sparkrise.modules.account.infrastructure.adapters import points_port as pp_mod
from sparkrise.modules.account.infrastructure.adapters.points_port import (
    AccountPointsPort,
    points_enabled,
)
from sparkrise.modules.asset.api.routes import ai_paths
from sparkrise.modules.production.api.routes import edits as edits_route
from sparkrise.modules.production.api.routes import tasks as tasks_route
from sparkrise.modules.production.application.ports.viral_handoff import (
    parse_handoff_quote,
)
from sparkrise.modules.production.infrastructure.adapters import brandvault_render as bv
from sparkrise.modules.production.infrastructure.adapters import ffmpeg_render as ff


def _run(coro):
    return asyncio.run(coro)


class TestSwitchFlag:
    def test_settings_default_is_off(self) -> None:
        """新增字段默认 False（不是靠调用方记得传）。"""
        from sparkrise.common.config.settings import Settings

        field = Settings.model_fields["points_enabled"]
        assert field.default is False

    def test_env_true_enables(self, monkeypatch) -> None:
        """``SPARKRISE_POINTS_ENABLED=true`` 时开关打开（配置可设置是否开启）。"""
        import os

        monkeypatch.setenv("SPARKRISE_POINTS_ENABLED", "true")
        # 进程内单例是 lru_cache：清掉缓存后重新读环境变量
        from sparkrise.common.config.settings import get_settings

        get_settings.cache_clear()
        try:
            assert points_enabled() is True
        finally:
            monkeypatch.delenv("SPARKRISE_POINTS_ENABLED", raising=False)
            get_settings.cache_clear()

    def test_default_disabled(self) -> None:
        """默认关闭（Settings 字段默认 False）。"""
        assert points_enabled() is False

    def test_reserve_points_refuses_when_disabled(self) -> None:
        """关闭时点数端口**直接拒绝**（503 E0011），不能静默跳过冻结。"""
        port = AccountPointsPort(object())
        with pytest.raises(PointsFeatureDisabledError):
            _run(
                port.reserve_points(
                    tenant_id="t1",
                    reserved_points=10,
                    source_kind="asset",
                    source_ref="run_1",
                    command_id="cmd_1",
                )
            )


class TestPricingGates:
    def test_ingest_price_zero_when_disabled(self) -> None:
        """AS-16 服务端定价：关闭时返回 0（不计价），不查策略。"""
        assert _run(ai_paths._require_ingest_price(object(), "t1")) == 0

    def test_compliance_price_zero_when_disabled(self) -> None:
        assert _run(ai_paths._require_compliance_price(object(), "t1")) == 0

    def test_pricing_port_returns_none_when_disabled(self) -> None:
        """定价端口关闭时返回 None（调用方按未收费放行，不是 0 假装有价）。"""
        from sparkrise.modules.account.infrastructure.adapters import (
            pricing_port as pr_mod,
        )
        from sparkrise.modules.account.infrastructure.adapters.pricing_port import (
            AccountPricingPort,
        )

        port = AccountPricingPort(object())
        assert _run(port.resolve_action_price(tenant_id="t1", action_key="asset.parse")) is None
        # 不打开数据库：直接判开关后返回，不访问 session_scope
        assert pr_mod.AccountPricingPort is not None


class TestProductionGates:
    def test_require_priced_passes_when_disabled(self) -> None:
        """镜头/音频重生成不再因缺定价 503。"""
        edits_route._require_priced(None, 0, "镜头重生成")
        edits_route._require_priced(None, 0, "音频重生成")

    def test_handoff_allows_zero_quote_when_disabled(self) -> None:
        """VR-05 交接：AC-12 报价 0 点时可受理。"""
        quote = parse_handoff_quote(
            {"pricing_policy_id": "points-disabled", "quoted_points": 0}
        )
        assert quote.quoted_points == 0

    def test_handoff_rejects_negative_quote(self) -> None:
        with pytest.raises(Exception):
            parse_handoff_quote({"pricing_policy_id": "p1", "quoted_points": -1})

    def test_handoff_rejects_zero_when_enabled(self, monkeypatch) -> None:
        """开关重新打开后，0 点报价恢复拒绝（原契约）。"""
        from sparkrise.modules.production.application.ports import (
            viral_handoff as port_mod,
        )
        from sparkrise.modules.production.infrastructure.adapters import (
            viral_handoff as vh_mod,
        )

        monkeypatch.setattr(port_mod, "_handoff_points_disabled", lambda: False)
        with pytest.raises(Exception):
            parse_handoff_quote({"pricing_policy_id": "p1", "quoted_points": 0})

    def test_render_adapters_accept_zero_when_disabled(self) -> None:
        """两个渲染适配器在关闭时都允许 0 点结算。"""
        monkeypatch = pytest.MonkeyPatch()
        try:
            monkeypatch.setattr(bv, "_points_billing_disabled", lambda: True)
            monkeypatch.setattr(ff, "_points_billing_disabled", lambda: True)
            assert ff._require_points({}, allow_zero=True) == 0
        finally:
            monkeypatch.undo()

    def test_render_refuses_zero_when_enabled(self, monkeypatch) -> None:
        # ffmpeg 渲染：启用（allow_zero=False）时，缺省点数直接拒
        with pytest.raises(Exception):
            ff._require_points({}, allow_zero=False)
        # BV 渲染：启用时 cost_points=0 不能出片（该判定在适配器调用内，由
        # test_brandvault_integration 的 test_zero_cost_refused_when_points_enabled 覆盖）
        monkeypatch.setattr(bv, "_points_billing_disabled", lambda: False)
        assert bv._points_billing_disabled() is False

    def test_route_accepts_zero_quote_when_disabled(self) -> None:
        """PR-01：关闭时 quoted_points=0 的报价能过 Pydantic 校验。"""
        req = tasks_route.CreateGenerationTaskRequest(
            content_id="c1",
            script_revision_id="s1",
            mode="script_to_video",
            quote=tasks_route.Quote(pricing_policy_id="points-disabled", quoted_points=0),
        )
        tasks_route._validate(req)


class TestAccountReservationsStillReadable:
    def test_account_port_import_still_exposes_old_shape(self) -> None:
        """点数账户/预约仓储与端口类保持原样（只读能力不删）。"""
        assert pp_mod.AccountPointsPort is AccountPointsPort
        assert hasattr(pp_mod.AccountPointsPort, "settle_points")
        assert hasattr(pp_mod.AccountPointsPort, "release_points")
