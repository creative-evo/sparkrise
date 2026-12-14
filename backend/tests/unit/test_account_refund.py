"""`AC-21` 退款申请链路（WL-180 修复的「永远 409」缺陷）。

## 缺陷本体

路由先用 ``status != 'paid'`` 拦一道，然后又去调
``mark_cancelled``——它的 CAS 条件是 ``status = 'awaiting_payment'``。
``paid`` 与 ``awaiting_payment`` **永不相交**，所以 ``rowcount == 0``
→ ``ConflictError`` → 409，退款一次都不可能成功。

这里用一个极简的内存 CAS 模拟器复现真实 SQL 语义（``extra_where``
里的状态字面量对不上就返回 0 行），因此**修前必失败、修后成功**
都能被这条测试看到，而不只是断言源码里出现了某个字符串。
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.common.contracts.errors import ConflictError, ValidationError
from sparkrise.modules.account.api.routes import billing
from sparkrise.modules.account.api.routes.billing import RefundRequest, request_refund
from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
    RechargeOrderRepository,
)

_TENANT = "tnt_test"


class _Result:
    """``session.execute`` 的返回值最小面。"""

    def __init__(self, rowcount: int = 0, row: dict[str, Any] | None = None) -> None:
        self.rowcount = rowcount
        self._row = row

    def mappings(self) -> _Result:
        return self

    def first(self) -> dict[str, Any] | None:
        return self._row


class _FakeSession:
    """单行订单表的 CAS 模拟器。

    只做三件事：SELECT 取行、UPDATE 校验 ``scope/revision/extra_where``、
    命中后写 assignments 并递增 revision。**这正是 ``CasSpec.build``
    产出的 SQL 的语义**，所以用它测「状态不相交导致 0 行」是可信的。
    """

    def __init__(self, order: dict[str, Any]) -> None:
        self.order = order
        self.committed = False
        #: 审计 INSERT 的参数快照（`UE-audit-02`：退款申请必须落审计）
        self.audits: list[dict[str, Any]] = []

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> _Result:
        sql = str(statement)
        params = params or {}
        if "account_security_audit" in sql:
            self.audits.append(dict(params))
            return _Result(rowcount=1)
        if sql.lstrip().upper().startswith("SELECT"):
            return _Result(row=dict(self.order))
        return _Result(rowcount=self._apply(sql, params))

    def _apply(self, sql: str, params: dict[str, Any]) -> int:
        if params.get("s_tenant_id") != self.order["tenant_id"]:
            return 0
        if params.get("s_order_id") != self.order["order_id"]:
            return 0
        if params.get("__rev") != self.order["revision"]:
            return 0
        # extra_where 里的状态字面量：这就是「状态不相交」的判定点
        for expected in re.findall(r"status = '(\w+)'", sql):
            if self.order["status"] != expected:
                return 0
        for column, key in re.findall(r"(\w+) = :(a\d+)", sql):
            self.order[column] = params[key]
        self.order["revision"] += 1
        return 1

    async def commit(self) -> None:
        self.committed = True


def _order(status: str) -> dict[str, Any]:
    return {
        "order_id": "ord_refund_1",
        "tenant_id": _TENANT,
        "status": status,
        "revision": 3,
        "paid_at": datetime(2026, 12, 1, tzinfo=UTC),
        "refund_entry_id": None,
        "cash_amount": "100.00",
        "offer_snapshot": {},
        "currency": "CNY",
        "points": 100,
    }


def _request(idempotency_key: str | None = None) -> Any:
    auth = SimpleNamespace(
        actor=SimpleNamespace(
            actor_id="acc_1",
            scope=SimpleNamespace(tenant_id=_TENANT, workspace_id=None),
            capabilities=("account_manage",),
        )
    )
    sr = SimpleNamespace(engine=object())
    headers = {} if idempotency_key is None else {"X-Idempotency-Key": idempotency_key}
    return SimpleNamespace(
        state=SimpleNamespace(auth=auth),
        app=SimpleNamespace(state=SimpleNamespace(sr=sr)),
        # 真 Request 一定有 headers（Starlette 是 Mapping）。
        # 假 request 之前没给，所以「审计读 X-Idempotency-Key」这条路径
        # 在单测里根本走不到——补上，否则就是拿假对象掩盖真缺陷。
        headers=headers,
    )


@pytest.fixture()
def patched_scope(monkeypatch):
    """把 ``session_scope`` 换成就地返回假 session 的上下文管理器。"""
    holder: dict[str, _FakeSession] = {}

    def _install(order: dict[str, Any]) -> _FakeSession:
        session = _FakeSession(order)
        holder["session"] = session

        class _Ctx:
            async def __aenter__(self) -> _FakeSession:
                return session

            async def __aexit__(self, *exc: object) -> bool:
                return False

        monkeypatch.setattr("sparkrise.common.db.session_scope", lambda _e: _Ctx())
        return session

    return _install


class TestRefundFromPaid:
    async def test_refund_from_paid_order_succeeds(self, patched_scope) -> None:
        """**已支付订单能申请退款**（WL-180 修的真实缺陷）。

        修前 ``mark_cancelled`` 的 CAS 条件是 ``status = 'awaiting_payment'``，
        与 ``paid`` 不相交 → 永远 409。修后 ``mark_refund_requested``
        从 ``paid`` 出发，命中 1 行。
        """
        session = patched_scope(_order("paid"))

        resp = await request_refund(
            "ord_refund_1", RefundRequest(reason_code="duplicate_charge"), _request()
        )

        assert resp.status == "refunding", "退款是「申请中」，不是 refunded"
        assert resp.accepted is True
        assert "回调" in resp.note, "AC-21：真实出款以支付渠道回调为准"
        assert session.order["status"] == "refunding"
        assert session.order["status"] != "cancelled"
        assert session.order["status"] != "refunded"
        assert session.order["refund_reason_code"] == "duplicate_charge"
        assert session.order["refund_entry_id"] is None, (
            "AC-21「只申请退款，不表示银行已出款」：资金分录指针必须仍为空"
        )
        assert session.committed is True

    async def test_refund_request_carries_idempotency_key_into_audit(
        self, patched_scope
    ) -> None:
        """`UE-audit-02`：退款申请的审计必须带上幂等命令 id。

        `trace_id` 跨重试复用，替代不了 `command_id`——没有它，
        「一次退款申请产生三条审计」判不出是三次点击还是一次重试。
        """
        session = patched_scope(_order("paid"))

        await request_refund(
            "ord_refund_1",
            RefundRequest(reason_code="duplicate_charge"),
            _request(idempotency_key="cmd-refund-abc"),
        )

        assert len(session.audits) == 1, (
            "AC-21 退款申请必须写一条审计——资金动作不能只在订单状态里留痕"
        )
        audit = session.audits[0]
        assert audit["cmd"] == "cmd-refund-abc", "审计没带 command_id"
        assert audit["action"] == "account.refund.requested"
        assert audit["tid_target"] == "ord_refund_1", "审计要指向被退款的订单"
        assert session.committed is True

    def test_route_is_202(self) -> None:
        """只受理不出款 → 202。"""
        route = next(
            r for r in billing.router.routes if r.path.endswith("/refund-requests")
        )
        assert route.status_code == 202


class TestRefundFromUnpaid:
    async def test_refund_from_unpaid_order_rejected(self) -> None:
        """未支付订单不能退款——这才是 409 / 422 的正确用法。"""
        session = _FakeSession(_order("awaiting_payment"))
        repo = RechargeOrderRepository()
        with pytest.raises(ConflictError):
            await repo.mark_refund_requested(
                session,  # type: ignore[arg-type]
                tenant_id=_TENANT, order_id="ord_refund_1",
                expected_revision=3, reason_code="duplicate_charge",
            )
        assert session.order["status"] == "awaiting_payment"

    async def test_route_refuses_unpaid_order(self, patched_scope) -> None:
        patched_scope(_order("awaiting_payment"))
        with pytest.raises(ValidationError):
            await request_refund(
                "ord_refund_1", RefundRequest(reason_code="duplicate_charge"), _request()
            )


class TestNoRegressionOnCancel:
    async def test_mark_cancelled_still_cannot_touch_paid(self) -> None:
        """**缺陷复现锚点**：旧实现（复用 ``mark_cancelled``）对 paid 单必失败。

        这条测试锁住「修前必 409」——如果有人把路由改回 ``mark_cancelled``，
        上面的成功用例会立刻失败，这条则因为 ``paid`` 永远对不上
        ``awaiting_payment`` 而继续通过。
        """
        session = _FakeSession(_order("paid"))
        repo = RechargeOrderRepository()
        with pytest.raises(ConflictError):
            await repo.mark_cancelled(
                session,  # type: ignore[arg-type]
                tenant_id=_TENANT, order_id="ord_refund_1",
                expected_revision=3, reason_code="duplicate_charge",
            )
        assert session.order["status"] == "paid", "取消未支付单的 CAS 不该动 paid 单"

    def test_mark_cancelled_unchanged(self) -> None:
        """``mark_cancelled`` 保持「取消未支付订单」的原始语义。"""
        import inspect

        src = inspect.getsource(RechargeOrderRepository.mark_cancelled)
        assert "status = 'awaiting_payment'" in src
        assert '"cancelled"' in src
