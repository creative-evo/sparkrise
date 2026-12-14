"""``ACTIONS`` 表里「值域没人管」的四个参数：每个都要有闸门。

这类缺口**错了不会抛异常**，只会让一句没人定义的字符串一路走到审批回执，
而岗位、模型可见性、安全阻断与冻结的钱都跟着它走：

| 参数 | 错了会怎样 | 依据 |
| --- | --- | --- |
| ``role_codes`` | 自造岗位进 ``request_hash`` → 一条长得像正常的提权申请 | `31:699/700` |
| ``requested_status`` | 错值决定「模型能不能被看见」 | `31:702` |
| ``blocked_actions`` | 写个不存在的键：「看起来拦住了」其实什么都没拦 | `31:708` |
| ``reason_code`` | 空码/同形字让审批人看不到（或看错）动机 | `31:687` |

同时锁**不该拦的别拦**：合法参数必须照常通过，否则闸门会把正常申请也关掉。
"""

from __future__ import annotations

from typing import Any

import pytest

from sparkrise.common.contracts.errors import ValidationError
from sparkrise.modules.account.api import admin_operations
from sparkrise.modules.account.api.admin_catalog import ACTIONS, action_spec


def _check(action_key: str, parameters: dict[str, Any]) -> None:
    admin_operations._validate_parameters(action_spec(action_key), parameters)


def _require_422(action_key: str, parameters: dict[str, Any]) -> str:
    with pytest.raises(ValidationError) as exc:
        _check(action_key, parameters)
    assert exc.value.http_status == 422, exc.value
    return exc.value.message


def _bind_params(**overrides: Any) -> dict[str, Any]:
    """``operator.bind`` 的最小合法参数。"""
    base: dict[str, Any] = {
        "issuer": "https://idp.example.com",
        "subject": "sub-1",
        "display_name": "张三",
        "role_codes": ["platform_admin"],
        "reason_code": "OPS_ONBOARD",
        "evidence_ref": "ev_1",
    }
    base.update(overrides)
    return base


def _set_roles_params(**overrides: Any) -> dict[str, Any]:
    """``operator.set_roles`` 的最小合法参数。"""
    base: dict[str, Any] = {
        "expected_revision": "3",
        "role_codes": ["platform_auditor"],
        "reason_code": "OPS_ROLE_CHANGE",
        "evidence_ref": "ev_1",
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# P0：role_codes —— 直接通向提权
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("action_key", "builder"),
    [("operator.bind", _bind_params), ("operator.set_roles", _set_roles_params)],
)
def test_unregistered_role_is_rejected(action_key: str, builder) -> None:
    """自造岗位（``platform_root``）不能进申请。"""
    message = _require_422(action_key, builder(role_codes=["platform_root"]))
    assert "未注册岗位" in message


def test_mixed_valid_and_unknown_role_is_rejected() -> None:
    """掺一个合法的不等于合法：只要有一个未注册就整单拒。"""
    _require_422(
        "operator.bind",
        _bind_params(role_codes=["platform_admin", "superuser"]),
    )


@pytest.mark.parametrize(
    "role_codes",
    [[], "platform_admin", {"a": "platform_admin"}, None],
)
def test_role_codes_must_be_non_empty_array(role_codes: Any) -> None:
    _require_422("operator.bind", _bind_params(role_codes=role_codes))


def test_duplicate_role_codes_rejected() -> None:
    """契约要求「去重集合」：重复项说明前端在拼自己也没想清的东西。"""
    message = _require_422(
        "operator.set_roles",
        _set_roles_params(role_codes=["platform_auditor", "platform_auditor"]),
    )
    assert "重复" in message


def test_valid_role_codes_pass() -> None:
    _check(
        "operator.bind",
        _bind_params(role_codes=["platform_ops", "platform_finance"]),
    )
    _check("operator.set_roles", _set_roles_params())


# ---------------------------------------------------------------------------
# P0：requested_status —— 决定模型能不能被看见
# ---------------------------------------------------------------------------


def _model_params(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "requested_status": "active",
        "expected_revision": "1",
        "preview_token": "ptk_1",
        "reason_code": "MODEL_ROLLOUT",
    }
    base.update(overrides)
    return base


@pytest.mark.parametrize("status", ["visible", "PUBLISHED", "enabled", "", None])
def test_unregistered_model_status_rejected(status: Any) -> None:
    message = _require_422(
        "model_visibility.request_change",
        _model_params(requested_status=status),
    )
    assert "requested_status" in message


@pytest.mark.parametrize("status", ["active", "disabled", "retired"])
def test_registered_model_statuses_pass(status: str) -> None:
    _check(
        "model_visibility.request_change",
        _model_params(requested_status=status),
    )


# ---------------------------------------------------------------------------
# P1：blocked_actions —— 安全暂停必须真的拦住东西
# ---------------------------------------------------------------------------


def _pause_params(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "expected_revision": "4",
        "reason_code": "INCIDENT",
        "pause_new_work": True,
    }
    base.update(overrides)
    return base


def test_unregistered_blocked_action_rejected() -> None:
    message = _require_422(
        "safety.pause_new_actions",
        _pause_params(blocked_actions=["points.grant", "nonexistent.action"]),
    )
    assert "未注册动作键" in message


@pytest.mark.parametrize("blocked", [[], "points.grant", None])
def test_blocked_actions_must_be_non_empty_array(blocked: Any) -> None:
    _require_422(
        "safety.pause_new_actions",
        _pause_params(blocked_actions=blocked),
    )


@pytest.mark.parametrize("flag", ["pause_new_work", "pause_new_external_effects"])
def test_pause_flags_cannot_be_false(flag: str) -> None:
    """「不暂停」不能伪装成一条暂停记录（`31:708`）。"""
    params = _pause_params()
    params.pop("pause_new_work")
    params[flag] = False
    message = _require_422("safety.pause_new_actions", params)
    assert "只能为 true" in message


def test_registered_blocked_actions_pass() -> None:
    _check(
        "safety.pause_new_actions",
        _pause_params(blocked_actions=["points.grant", "tenant.suspend"]),
    )
    assert {"points.grant", "tenant.suspend"} <= set(ACTIONS)


def test_empty_pause_is_rejected() -> None:
    """**什么都不暂停的暂停申请**必须拒（`31:708`「至少一个 true 或非空阻断」）。

    放过去就是：一份什么都没暂停的申请走完双人审批、落一条审计事件，
    审计上看起来平台被保护了，实际没有——**审计撒谎**。
    """
    params = {"expected_revision": "4", "reason_code": "INCIDENT"}
    message = _require_422("safety.pause_new_actions", params)
    assert "必须真的暂停点东西" in message


def test_empty_pause_with_empty_blocklist_is_rejected() -> None:
    """两条 pause 都不给、blocked_actions 给了个空数组，同样是空暂停。"""
    _require_422(
        "safety.pause_new_actions",
        {"expected_revision": "4", "reason_code": "INCIDENT", "blocked_actions": []},
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"pause_new_work": True},
        {"pause_new_external_effects": True},
        {"blocked_actions": ["points.grant"]},
        {"pause_new_work": True, "blocked_actions": ["tenant.suspend"]},
    ],
)
def test_any_one_pause_form_passes(overrides: dict[str, Any]) -> None:
    """三选一任一成立就该放行——闸门不能把合法暂停也关掉。"""
    params: dict[str, Any] = {
        "expected_revision": "6",
        "reason_code": "INCIDENT",
    }
    params.update(overrides)
    _check("safety.pause_new_actions", params)


# ---------------------------------------------------------------------------
# P2：reason_code —— 只校验格式，**不**校验值域
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("code", ["", None, 123])
def test_reason_code_must_be_non_empty_string(code: Any) -> None:
    _require_422("tenant.suspend", {"expected_revision": "2", "reason_code": code})


def test_overlong_reason_code_rejected() -> None:
    message = _require_422(
        "tenant.suspend", {"expected_revision": "2", "reason_code": "A" * 65}
    )
    assert "64" in message


@pytest.mark.parametrize("code", ["停用租户", "SUSPEND\x00", "SUSPEND\u2028"])
def test_non_ascii_reason_code_rejected(code: str) -> None:
    """非 ASCII 能靠同形字伪装成另一个码，审批人看不出来。"""
    message = _require_422(
        "tenant.suspend", {"expected_revision": "2", "reason_code": code}
    )
    assert "ASCII" in message


@pytest.mark.parametrize("code", ["OPS_REQUEST", "FIN_RECONCILE", "a" * 64])
def test_ascii_reason_codes_pass(code: str) -> None:
    """**值域不做校验**：契约没给清单，代码不能自己发明枚举。"""
    _check("tenant.suspend", {"expected_revision": "2", "reason_code": code})


def test_no_invented_reason_code_enum() -> None:
    """证明我们只挡格式、没塞私货：不存在任何 reason 值域常量。"""
    assert admin_operations._REASON_CODE_MAX == 64
    assert not hasattr(admin_operations, "_REASON_CODES")


# ---------------------------------------------------------------------------
# 已注册的两项（回归保护：别被后续改动悄悄放宽）
# ---------------------------------------------------------------------------


def test_registered_enums_unchanged() -> None:
    assert admin_operations._RECONCILE_OUTCOMES == {
        "confirmed",
        "unknown",
        "not_sent",
    }
    assert admin_operations._RECEIPT_CLASSIFICATIONS == {"matched", "unmatched"}
    assert admin_operations._MODEL_STATUSES == {"active", "disabled", "retired"}
    assert admin_operations._BLOCKABLE_ACTIONS == frozenset(ACTIONS)
