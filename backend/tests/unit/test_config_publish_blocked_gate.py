"""config.publish / config.revert 的 blocked 闸门（UE-auth-oidc-07）。

## 测的是闸门不是纯函数

MG-17 会算出 ``blocked=true``（跨域 owner 配置的 ``OWNER_IMPACT_UNKNOWN``），
但 MG-09 受理前原先只在 ``policy.activate`` 消费它。本文件真调
``admin_operations._reject_blocked_config_publish``，断言跨域配置**受理即拒**、
本域配置放行，且错误码复用契约已有的 ``POLICY_MISSING``。

把 gate 调用从受理路径删掉、或把 ``if not blocked: return`` 改成无条件放行，
`test_cross_owner_publish_is_rejected` 都会红。
"""

from __future__ import annotations

import pytest

from sparkrise.common.contracts.errors import ConflictError, ReasonCode
from sparkrise.modules.account.api.admin_operations import (
    OperationCreateRequest,
    OperationCreateTarget,
    _reject_blocked_activation,
    _reject_blocked_config_publish,
)


def _body(action: str, config_key: str) -> OperationCreateRequest:
    return OperationCreateRequest(
        action_key=action,
        target=OperationCreateTarget(
            resource_type="configuration",
            resource_id="cfg_ver_1",
            config_key=config_key,
            scope="platform",
        ),
        parameters={
            "expected_revision": "1",
            "preview_token": "pv_" + "0" * 48 + "deadbeef",
            "reason_code": "CONFIG_PUBLISH",
        },
    )


class TestConfigPublishBlockedGate:
    @pytest.mark.asyncio
    async def test_cross_owner_publish_is_rejected(self) -> None:
        """跨域 owner 配置发布：blocked → 409 POLICY_MISSING，不进审批流。"""
        with pytest.raises(ConflictError) as caught:
            await _reject_blocked_config_publish(None, _body("config.publish", "asset.upload_policy"))
        assert caught.value.data.reason == ReasonCode.POLICY_MISSING
        assert "OWNER_IMPACT_UNKNOWN" in caught.value.message

    @pytest.mark.asyncio
    async def test_cross_owner_revert_is_rejected(self) -> None:
        """回滚同样受闸门约束，不能只挡发布。"""
        with pytest.raises(ConflictError):
            await _reject_blocked_config_publish(None, _body("config.revert", "ai.prompt_bindings"))

    @pytest.mark.asyncio
    async def test_own_domain_publish_is_allowed(self) -> None:
        """本域自有配置不 blocked，必须放行（假阳性比不拦更糟）。"""
        await _reject_blocked_config_publish(None, _body("config.publish", "account.site_profile"))

    @pytest.mark.asyncio
    async def test_create_operation_routes_config_publish_to_gate(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """受理入口 _reject_blocked_activation 必须把 config.publish 交给 gate。

        这条守的是「调用点」：光有 helper 没人调等于没闸门。
        把 config.publish 分支删掉（退回 `if action != policy.activate: return`），
        本条红。
        """
        called: list[str] = []

        async def _fake(db: object, body: OperationCreateRequest) -> None:
            called.append(body.target.config_key or "")

        monkeypatch.setattr(
            "sparkrise.modules.account.api.admin_operations._reject_blocked_config_publish",
            _fake,
        )
        await _reject_blocked_activation(None, _body("config.publish", "asset.upload_policy"))
        assert called == ["asset.upload_policy"]
