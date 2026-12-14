"""`policy.activate` 的 **blocked 闸门**行为测试（MG-09 受理路径）。

## 为什么单独写这个文件

`TestPreviewUnknownBlocks`（`test_account_admin_routes.py:554`）只验证
**纯函数算出了** ``blocked=True``，完全没有验证**闸门是否消费它**。
于是把消费侧整段关掉（``if blocked:`` → ``if False:``），那条测试照样绿。

这是「绿着但没测到」的典型：断言对准了**计算**，没对准**闸门**。
本文件断言对准**行为**——调用真闸门函数，看它是否真的抛 409。

## 必须真调生产函数

被测符号是 ``admin_operations._reject_blocked_activation``（MG-09
``create_operation`` 在 ``:882`` 调用的就是它）。**不是**自己抄一份
``evaluate_preview_impacts`` 再断言它返回 True——那样测的是副本。

数据库用 ``_sqlite_session.SqliteDB``（表结构从 ``db/ddl-*.sql`` 转出）：
它**不解码 JSON 列**，``policy_body`` 取出来是字符串，正好顺带验证
仓储的 ``_json_out`` 有没有把字符串解析回 dict（``policy_cost_diff`` 要求 dict）。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from sparkrise.common.contracts.errors import ConflictError, ReasonCode
from sparkrise.modules.account.api.admin_operations import (
    OperationCreateRequest,
    _reject_blocked_activation,
)

from ._sqlite_session import SqliteDB

TABLES = ("account_business_policy",)

#: 与 active 一致的价格（→ 不应被拦）
BODY_SAME = {
    "schema_version": "points-pricing.v1",
    "actions": {
        "video.generate": {"cost_points": 60, "modes": {"mixed": {"cost_points": 140}}},
        "video.shot_regen": {"cost_points": 20},
    },
}
#: 价格被改过（→ 必须被拦：在途消费方数量查不到）
BODY_CHANGED = {
    "schema_version": "points-pricing.v1",
    "actions": {
        "video.generate": {"cost_points": 61, "modes": {"mixed": {"cost_points": 140}}},
        "video.shot_regen": {"cost_points": 20},
    },
}


def _row(
    policy_id: str,
    *,
    version_no: int,
    status: str,
    body: dict,
    active_key: str | None = None,
) -> dict:
    return dict(
        policy_id=policy_id,
        catalog_scope="platform",
        owner_tenant_id=None,
        scope_key="platform",
        policy_key="points_quote",
        version_no=version_no,
        schema_version="policy-document.v1",
        policy_body=json.dumps(body),
        status=status,
        active_key=active_key,
        activated_at=datetime.now(UTC) if status == "active" else None,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
        revision=1,
    )


@pytest.fixture()
def db() -> SqliteDB:
    d = SqliteDB(TABLES)
    d.seed("account_business_policy", **_row(
        "pol_active", version_no=1, status="active", body=BODY_SAME,
        active_key="points_quote",
    ))
    try:
        yield d
    finally:
        d.close()


def _body(policy_id: str) -> OperationCreateRequest:
    return OperationCreateRequest(
        action_key="policy.activate",
        target={"resource_type": "business_policy", "resource_id": policy_id},
        parameters={
            "expected_revision": "1",
            "preview_token": "pv_" + "0" * 48 + "deadbeef",
            "reason_code": "POLICY_ACTIVATE",
        },
    )


class TestBlockedGateConsumesImpact:
    """闸门必须**真的消费** `evaluate_preview_impacts` 的 blocked。

    两个方向都测：
    - 该拦的必须拦（`if False` 变异会让这条红）
    - 不该拦的必须放行（`if True` 变异会让这条红）
    """

    @pytest.mark.asyncio
    async def test_changed_price_is_rejected_with_409(self, db: SqliteDB) -> None:
        """价格有变动 + 在途消费方查不到 → 409 `POLICY_MISSING`，message 说要什么。"""
        db.seed("account_business_policy", **_row(
            "pol_draft_changed", version_no=2, status="draft", body=BODY_CHANGED
        ))
        async with db.session_factory()() as session:
            with pytest.raises(ConflictError) as ei:
                await _reject_blocked_activation(session, _body("pol_draft_changed"))
        err = ei.value
        assert err.http_status == 409, "必须是 409（E0005），不是 422/403"
        assert err.data.reason is ReasonCode.POLICY_MISSING
        # 断言到**具体原因**：只说「被拒了」区分不了「因为 blocked」还是「因为别的原因」
        assert "FINANCE_CONSUMERS_UNKNOWN" in err.message
        assert "production" in err.message, "必须说清缺哪个 typed port，而不是含糊的『未核实』"

    @pytest.mark.asyncio
    async def test_unchanged_price_is_accepted(self, db: SqliteDB) -> None:
        """价格与 active 完全一致 → 闸门**不得**抛（证明不是「一律拒绝」）。"""
        db.seed("account_business_policy", **_row(
            "pol_draft_same", version_no=3, status="draft", body=BODY_SAME
        ))
        async with db.session_factory()() as session:
            # 不抛异常即通过
            assert await _reject_blocked_activation(session, _body("pol_draft_same")) is None

    @pytest.mark.asyncio
    async def test_missing_version_is_404_not_silent_pass(self, db: SqliteDB) -> None:
        """目标版本不存在时**不能**当成「没 blocked」放行。"""
        from sparkrise.common.contracts.errors import NotFoundError

        async with db.session_factory()() as session:
            with pytest.raises(NotFoundError):
                await _reject_blocked_activation(session, _body("pol_not_exists"))

    @pytest.mark.asyncio
    async def test_non_activation_action_is_untouched(self, db: SqliteDB) -> None:
        """闸门只针对 `policy.activate`，别的动作原样放行（不做全站误伤）。"""
        body = OperationCreateRequest(
            action_key="tenant.create",
            target={"resource_type": "tenant"},
            parameters={},
        )
        async with db.session_factory()() as session:
            assert await _reject_blocked_activation(session, body) is None
