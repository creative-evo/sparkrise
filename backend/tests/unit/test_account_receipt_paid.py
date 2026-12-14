"""`UE-pay-06`：充值入账确认（`confirm_receipt_paid`）的行为测试。

## 这条链路为什么必须真的走通

`mark_paid` 是全仓**唯一**把订单写成 `status='paid'` 的地方，但它零生产调用。
后果是整条资金链路从起点就不存在：

```
客户付款 → 无人调 mark_paid → 订单永远 awaiting_payment
        → AC-21 退款要求 status='paid'（billing.py:691）→ 退款入口永不可达
```

所以这里测的不是「状态字符串变了」，而是三个动作**同时发生**：
写一条 `kind='receipt'` 的现金分录、把分录 id 回填到订单、CAS 只在
`awaiting_payment` 时成立。

复用 `test_account_refund_disbursed` 的假 session（它精确复现了 DDL 四条唯一键
与 CAS 语义），只把 `kind` 断言从 `refund` 放开到 `receipt`。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from sparkrise.common.contracts.errors import ConflictError, NotFoundError
from sparkrise.modules.account.application.receipts import confirm_receipt_paid
from tests.unit.test_account_refund_disbursed import (
    ORDER_ID,
    TENANT,
    _FakeSession,
    _kwargs,
    _order,
)


class _ReceiptSession(_FakeSession):
    """收款场景的假 session：允许 `kind='receipt'`，其余唯一键语义不变。"""


def _receipt_kwargs(**over: Any) -> dict[str, Any]:
    base = _kwargs(**over)
    # 收款与退款是两笔不同的银行流水，命令 id 也不同
    base.setdefault("merchant_ref", "MERCHANT-CO-RECEIPT")
    base.setdefault("external_transaction_id", "BANK-TXN-RECEIPT-1")
    base.setdefault("command_id", "cmd-receipt-1")
    base.update(over)
    return base


def _awaiting(**over: Any) -> dict[str, Any]:
    """待支付订单：receipt_entry_id 尚未回填。"""
    return _order(status="awaiting_payment", receipt_entry_id=None, **over)


class TestHappyPath:
    async def test_awaiting_to_paid_writes_receipt_entry(self) -> None:
        session = _ReceiptSession(_awaiting())

        result = await confirm_receipt_paid(session, **_receipt_kwargs())

        assert result["status"] == "paid"
        assert result["idempotent"] is False
        entry_id = result["receipt_entry_id"]
        assert entry_id

        # 订单侧：状态 + 回填的分录 id 指向同一条
        assert session.order is not None
        assert session.order["status"] == "paid"
        assert session.order["receipt_entry_id"] == entry_id
        assert session.order["revision"] == 4, "CAS 应递增 revision"
        assert session.order["paid_at"] is not None, "paid_at 必须写，否则对账查不到到账时间"

        # 资金侧：恰好一条 receipt 分录
        assert len(session.entries) == 1
        entry = session.entries[0]
        assert entry["entry_id"] == entry_id
        assert entry["kind"] == "receipt"
        assert entry["settlement_slot"] == "receipt"
        assert entry["amount"] == Decimal("100.00")

        # 通知：入账成功推一条给买家
        assert len(session.notifications) == 1
        note = session.notifications[0]
        assert note["account_id"] == session.order["buyer_account_id"]
        assert note["source_event_id"] == f"receipt_paid:{ORDER_ID}"

    async def test_no_origin_entry_for_receipt(self) -> None:
        """收款分录没有「原分录」——它是链条的起点。"""
        session = _ReceiptSession(_awaiting())

        await confirm_receipt_paid(session, **_receipt_kwargs())

        assert session.entries[0]["origin_entry_id"] is None


class TestIdempotency:
    async def test_second_call_same_txn_is_idempotent(self) -> None:
        session = _ReceiptSession(_awaiting())
        first = await confirm_receipt_paid(session, **_receipt_kwargs())
        second = await confirm_receipt_paid(session, **_receipt_kwargs())

        assert second["idempotent"] is True
        assert second["receipt_entry_id"] == first["receipt_entry_id"]
        assert len(session.entries) == 1, "重复调用不得产生第二条分录（重复记账）"
        assert len(session.notifications) == 1, "重复调用不得重复推通知"

    async def test_second_call_different_txn_conflicts(self) -> None:
        session = _ReceiptSession(_awaiting())
        await confirm_receipt_paid(session, **_receipt_kwargs())

        with pytest.raises(ConflictError):
            await confirm_receipt_paid(
                session,
                **_receipt_kwargs(external_transaction_id="BANK-TXN-OTHER-9999"),
            )


class TestRejections:
    async def test_non_awaiting_status_is_rejected(self) -> None:
        """已过期/已取消的订单不能直接激活——渠道晚到的回调要走人工。"""
        session = _ReceiptSession(_order(status="expired", receipt_entry_id=None))

        with pytest.raises(ConflictError):
            await confirm_receipt_paid(session, **_receipt_kwargs())

    async def test_refunding_order_is_rejected(self) -> None:
        session = _ReceiptSession(_order(status="refunding"))

        with pytest.raises(ConflictError):
            await confirm_receipt_paid(session, **_receipt_kwargs())

    async def test_unknown_order(self) -> None:
        session = _ReceiptSession(None)

        with pytest.raises(NotFoundError):
            await confirm_receipt_paid(session, **_receipt_kwargs())

    async def test_paid_without_pointer_is_data_error(self) -> None:
        session = _ReceiptSession(_order(status="paid", receipt_entry_id=None))

        with pytest.raises(ConflictError, match="数据异常"):
            await confirm_receipt_paid(session, **_receipt_kwargs())


class TestNoSelfCommit:
    async def test_service_never_commits(self) -> None:
        """假 session 的 commit() 会抛——服务层若自己提交就会炸。

        事务边界属于调用方：只有这样「分录写了、订单没推进」的半成品才能被回滚。
        """
        session = _ReceiptSession(_awaiting())
        await confirm_receipt_paid(session, **_receipt_kwargs())
