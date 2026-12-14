"""`UE-pay-01` ③′：退款出款确认（`confirm_refund_disbursed`）的行为测试。

## 为什么这些测试是给**真实现**补的

`refunding → refunded` 如果只做「改个状态」，这条链路就是假的。所以被测实现的
三个动作必须**同时发生**：写一条 `kind='refund'` 的现金分录、把分录 id 回填到
订单、CAS 只在 `refunding` 时成立。测试逐条钉住这三点，而不是只断言状态字符串。

## 用假 session 而不是真库

`CasSpec` 生成的 SQL 语义很窄（scope + revision + 状态字面量），假 session 能
**精确复现**「状态不相交 → 0 行」与 DDL 唯一键（`uk_cash_entry_transaction`、
`uk_cash_entry_command`、`uk_cash_entry_settlement`、`uk_cash_entry_refund_origin`）。
真库验证另在集成层；这里要的是「错的状态/重复的流水会不会被挡住」。

## 一条额外的硬约束

假 session 的 ``commit()`` 故意抛异常：**服务层不许自己提交事务**。谁提交谁负责
回滚边界，这一点写错就会留下「分录写了、订单没推进」的半成品。
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy.exc import IntegrityError

from sparkrise.common.contracts.errors import ConflictError, NotFoundError
from sparkrise.modules.account.application.refunds import confirm_refund_disbursed

TENANT = "tnt_pay"
ORDER_ID = "ord_refund_1"


class _Result:
    """``session.execute`` 返回值的最小面。"""

    def __init__(
        self,
        rowcount: int = 0,
        rows: list[dict[str, Any]] | None = None,
        scalar: Any = None,
    ) -> None:
        self.rowcount = rowcount
        self._rows = rows or []
        self._scalar = scalar

    def mappings(self) -> _Result:
        return self

    def first(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def all(self) -> list[dict[str, Any]]:
        return self._rows

    def scalar(self) -> Any:
        return self._scalar


class _FakeSession:
    """内存订单 + 现金分录，按 SQL 形状分派。

    关键：**DDL 的四条唯一键在这里都真生效**（撞了就抛 ``IntegrityError``，
    与 MySQL 行为一致），否则「重复记账」测不出来。
    """

    def __init__(
        self,
        order: dict[str, Any] | None,
        entries: list[dict[str, Any]] | None = None,
    ) -> None:
        self.order = order
        self.entries = list(entries or [])
        # `UE-notif-01`：通知表按 uk(tenant, account, source_service, source_event_id) 去重
        self.notifications: list[dict[str, Any]] = []

    # 服务层若自己提交事务，这里会炸——见模块 docstring
    async def commit(self) -> None:  # pragma: no cover - 触到即为缺陷
        raise AssertionError("服务层不得提交事务：事务边界属于调用方")

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> _Result:
        sql = " ".join(str(statement).split())
        up = sql.upper()
        p = params or {}

        if up.startswith("SELECT") and "FROM ACCOUNT_RECHARGE_ORDER" in up:
            return _Result(rows=[dict(self.order)] if self.order else [])

        if up.startswith("SELECT") and "FROM ACCOUNT_CASH_ENTRY" in up:
            if "MERCHANT_REF = :MR" in up:
                return _Result(scalar=self._by_channel(p["mr"], p["ext"]))
            if "COMMAND_ID = :C" in up:
                return _Result(scalar=self._by_command(p["t"], p["c"]))
            rows = [
                dict(e)
                for e in self.entries
                if e["tenant_id"] == p["t"] and e["order_id"] == p["o"]
            ]
            return _Result(rows=rows)

        if up.startswith("INSERT INTO ACCOUNT_CASH_ENTRY"):
            return _Result(rowcount=self._insert(p))

        if up.startswith("UPDATE ACCOUNT_RECHARGE_ORDER"):
            return _Result(rowcount=self._cas(sql, p))

        # `UE-notif-01`：退款成功后推一条通知（幂等键见 push 的 docstring）
        if up.startswith("SELECT") and "FROM ACCOUNT_NOTIFICATION" in up:
            for n in self.notifications:
                if (
                    n["tenant_id"] == p["t"]
                    and n["account_id"] == p["a"]
                    and n["source_service"] == p["ss"]
                    and n["source_event_id"] == p["se"]
                ):
                    return _Result(scalar=n["notification_id"])
            return _Result(scalar=None)

        if up.startswith("INSERT INTO ACCOUNT_NOTIFICATION"):
            # INSERT 的参数名与 SELECT 不同（ssvc/seid vs ss/se），统一存一份可断言的键
            self.notifications.append(
                {
                    "notification_id": p.get("nid"),
                    "tenant_id": p.get("t"),
                    "account_id": p.get("a"),
                    "source_service": p.get("ssvc"),
                    "source_event_id": p.get("seid"),
                    "ntype": p.get("ntype"),
                    "title": p.get("title"),
                }
            )
            return _Result(rowcount=1)

        raise AssertionError(f"未预期的 SQL：{sql[:120]}")

    # -- 唯一键 ---------------------------------------------------------

    def _by_channel(self, merchant_ref: str, ext: str) -> str | None:
        for e in self.entries:
            if e["merchant_ref"] == merchant_ref and e["external_transaction_id"] == ext:
                return str(e["entry_id"])
        return None

    def _by_command(self, tenant: str, command: str) -> str | None:
        for e in self.entries:
            if e["tenant_id"] == tenant and e["command_id"] == command:
                return str(e["entry_id"])
        return None

    def _insert(self, p: dict[str, Any]) -> int:
        assert p["kind"] in {"refund", "receipt"}, f"只允许资金分录，实际 {p['kind']}"
        for e in self.entries:
            if e["merchant_ref"] == p["mr"] and e["external_transaction_id"] == p["ext"]:
                raise IntegrityError("stmt", p, Exception("uk_cash_entry_transaction"))
            if e["tenant_id"] == p["t"] and e["command_id"] == p["cmd"]:
                raise IntegrityError("stmt", p, Exception("uk_cash_entry_command"))
            if (
                p["slot"] is not None
                and e["tenant_id"] == p["t"]
                and e["order_id"] == p["oid"]
                and e["settlement_slot"] == p["slot"]
            ):
                raise IntegrityError("stmt", p, Exception("uk_cash_entry_settlement"))
            if (
                p["origin"] is not None
                and e["tenant_id"] == p["t"]
                and e["origin_entry_id"] == p["origin"]
            ):
                raise IntegrityError("stmt", p, Exception("uk_cash_entry_refund_origin"))
        self.entries.append(
            {
                "entry_id": p["eid"],
                "tenant_id": p["t"],
                "order_id": p["oid"],
                "kind": p["kind"],
                "amount": p["amt"],
                "currency": p["cur"],
                "merchant_ref": p["mr"],
                "external_transaction_id": p["ext"],
                "origin_entry_id": p["origin"],
                "settlement_slot": p["slot"],
                "command_id": p["cmd"],
                "occurred_at": p["occ"],
                "confirmed_at": p["now"],
                "created_at": p["now"],
            }
        )
        return 1

    def _cas(self, sql: str, p: dict[str, Any]) -> int:
        if self.order is None:
            return 0
        if p.get("s_tenant_id") != self.order["tenant_id"]:
            return 0
        if p.get("s_order_id") != self.order["order_id"]:
            return 0
        if p.get("__rev") != self.order["revision"]:
            return 0
        for expected in re.findall(r"status = '(\w+)'", sql):
            if self.order["status"] != expected:
                return 0
        for column, key in re.findall(r"(\w+) = :(a\d+)", sql):
            self.order[column] = p[key]
        self.order["revision"] += 1
        return 1


class _RacingSession(_FakeSession):
    """读订单之后、CAS 之前被别人改了一版（并发变体）。"""

    def __init__(self, order: dict[str, Any]) -> None:
        super().__init__(order)
        self._raced = False

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> _Result:
        result = await super().execute(statement, params)
        up = " ".join(str(statement).split()).upper()
        if not self._raced and up.startswith("SELECT") and "FROM ACCOUNT_RECHARGE_ORDER" in up:
            self._raced = True
            assert self.order is not None
            self.order["revision"] += 1  # 别人抢先提交
        return result


def _order(status: str = "refunding", **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "order_id": ORDER_ID,
        "tenant_id": TENANT,
        "points_account_id": "pa_1",
        "buyer_account_id": "acc_1",
        "pricing_policy_id": "pol_1",
        "offer_id": "off_1",
        "offer_snapshot": {},
        "cash_amount": Decimal("100.00"),
        "currency": "CNY",
        "points": 100,
        "status": status,
        "expires_at": None,
        "paid_at": datetime(2026, 12, 1, tzinfo=UTC),
        "receipt_entry_id": "cash_receipt_1",
        "refund_source_entry_id": None,
        "refund_entry_id": None,
        "revision": 3,
        "created_at": datetime(2026, 12, 1, tzinfo=UTC),
    }
    base.update(over)
    return base


def _kwargs(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "tenant_id": TENANT,
        "order_id": ORDER_ID,
        "admin_operation_id": "aop_refund_1",
        "actor_operator_id": "op_finance_a",
        "approver_operator_id": "op_finance_b",
        "merchant_ref": "MERCHANT-CO-01",
        "external_transaction_id": "BANK-TXN-0001",
        "evidence_ref": "EV-BANK-SLIP-1",
        "evidence_payload": {"file": "bank-slip.pdf", "sha256": "abc"},
        "command_id": "cmd_refund_1",
        "occurred_at": datetime(2026, 12, 11, 10, 0, tzinfo=UTC),
    }
    base.update(over)
    return base


class TestHappyPath:
    async def test_refunding_to_refunded_writes_cash_entry(self) -> None:
        session = _FakeSession(_order())

        result = await confirm_refund_disbursed(session, **_kwargs())

        assert result["status"] == "refunded"
        assert result["idempotent"] is False
        entry_id = result["refund_entry_id"]
        assert entry_id

        # 订单侧：状态 + 回填的分录 id 指向同一条
        assert session.order is not None
        assert session.order["status"] == "refunded"
        assert session.order["refund_entry_id"] == entry_id
        assert session.order["revision"] == 4  # CAS 递增

        # 资金侧：恰好一条 refund 分录，且挂在原收款上
        assert len(session.entries) == 1
        entry = session.entries[0]
        assert entry["entry_id"] == entry_id
        assert entry["kind"] == "refund"
        assert entry["settlement_slot"] == "refund"
        assert entry["origin_entry_id"] == "cash_receipt_1", "退款必须指回原收款分录"
        assert entry["amount"] == Decimal("100.00")

        # `UE-notif-01`：通知必须真的产生。
        # 这条防的是「push 原语存在但零调用」——那种状态下通知表永远是空的，
        # 客户端未读数恒为 0，而且没有任何测试会红。
        assert len(session.notifications) == 1, "退款成功必须推一条通知给买家"
        note = session.notifications[0]
        assert note["account_id"] == session.order["buyer_account_id"], "通知要发给订单买家"
        assert note["source_service"] == "account"
        assert note["ntype"] == "billing"
        assert note["source_event_id"] == f"refund_disbursed:{session.order['order_id']}", (
            "source_event_id 必须按订单固定，重复调用才能被唯一键吞掉"
        )

    async def test_origin_prefers_refund_source_entry(self) -> None:
        """差异收款场景：`refund_source_entry_id` 优先于原收款分录。"""
        session = _FakeSession(_order(refund_source_entry_id="cash_diff_1"))

        await confirm_refund_disbursed(session, **_kwargs())

        assert session.entries[0]["origin_entry_id"] == "cash_diff_1"


class TestRejections:
    async def test_paid_order_is_rejected(self) -> None:
        session = _FakeSession(_order(status="paid"))

        with pytest.raises(ConflictError):
            await confirm_refund_disbursed(session, **_kwargs())

        assert session.order is not None
        assert session.order["status"] == "paid", "拒绝时不得改状态"
        assert session.order["refund_entry_id"] is None
        assert session.entries == [], "拒绝时不得写分录"

    async def test_unknown_order_is_not_found(self) -> None:
        session = _FakeSession(None)

        with pytest.raises(NotFoundError):
            await confirm_refund_disbursed(session, **_kwargs())

        assert session.entries == []

    async def test_refunded_without_entry_id_is_data_error(self) -> None:
        """状态已 refunded 却没有分录指针：不猜、不补，报冲突。"""
        session = _FakeSession(_order(status="refunded", refund_entry_id=None))

        with pytest.raises(ConflictError):
            await confirm_refund_disbursed(session, **_kwargs())

        assert session.entries == []


class TestIdempotency:
    async def test_second_call_same_txn_is_idempotent(self) -> None:
        session = _FakeSession(_order())
        first = await confirm_refund_disbursed(session, **_kwargs())
        second = await confirm_refund_disbursed(session, **_kwargs())

        assert second["idempotent"] is True
        assert second["refund_entry_id"] == first["refund_entry_id"]
        assert len(session.entries) == 1, "重复调用不得产生第二条分录（重复记账）"
        # `UE-notif-01`：幂等分支不重复推通知（用户不该收到两条「退款已完成」）
        assert len(session.notifications) == 1, "重复调用不得重复推通知"

    async def test_second_call_different_txn_conflicts(self) -> None:
        session = _FakeSession(_order())
        await confirm_refund_disbursed(session, **_kwargs())

        with pytest.raises(ConflictError):
            await confirm_refund_disbursed(
                session, **_kwargs(external_transaction_id="BANK-TXN-9999")
            )

        assert len(session.entries) == 1

    async def test_existing_refund_entry_blocks_second_registration(self) -> None:
        """订单还是 `refunding`，但已有一条 refund 分录（上次登记到一半）。

        `settlement_slot` 唯一键会挡住第二条——这正是「重复记账」的最后一道
        数据库闸门；撞了必须转成 409，不能当成成功。
        """
        stale = {
            "entry_id": "cash_stale_1",
            "tenant_id": TENANT,
            "order_id": ORDER_ID,
            "kind": "refund",
            "amount": Decimal("100.00"),
            "currency": "CNY",
            "merchant_ref": "MERCHANT-CO-01",
            "external_transaction_id": "BANK-TXN-OLD",
            "origin_entry_id": None,
            "settlement_slot": "refund",
            "command_id": "cmd_old",
            "occurred_at": datetime(2026, 12, 10, tzinfo=UTC),
            "confirmed_at": datetime(2026, 12, 10, tzinfo=UTC),
            "created_at": datetime(2026, 12, 10, tzinfo=UTC),
        }
        session = _FakeSession(_order(), entries=[stale])

        with pytest.raises(ConflictError):
            await confirm_refund_disbursed(session, **_kwargs())

        assert len(session.entries) == 1, "不得写入第二条 refund 分录"

    async def test_entry_from_other_order_is_not_reused(self) -> None:
        """同一银行流水若已登记到别的订单，不能挂到本单并标成已退款。"""
        other = {
            "entry_id": "cash_other_1",
            "tenant_id": TENANT,
            "order_id": "ord_other",
            "kind": "refund",
            "amount": Decimal("100.00"),
            "currency": "CNY",
            "merchant_ref": "MERCHANT-CO-01",
            "external_transaction_id": "BANK-TXN-0001",  # 与本次相同
            "origin_entry_id": None,
            "settlement_slot": "refund",
            "command_id": "cmd_other",
            "occurred_at": datetime(2026, 12, 10, tzinfo=UTC),
            "confirmed_at": datetime(2026, 12, 10, tzinfo=UTC),
            "created_at": datetime(2026, 12, 10, tzinfo=UTC),
        }
        session = _FakeSession(_order(), entries=[other])

        with pytest.raises(ConflictError):
            await confirm_refund_disbursed(session, **_kwargs())

        assert session.order is not None
        assert session.order["status"] == "refunding", "挂错分录比失败更糟，必须拒绝"


class TestConcurrency:
    async def test_revision_changed_between_read_and_cas_conflicts(self) -> None:
        """读后被别人改一版：CAS 必须失败并报冲突，不能静默成功。"""
        session = _RacingSession(_order())

        with pytest.raises(ConflictError):
            await confirm_refund_disbursed(session, **_kwargs())

        assert session.order is not None
        assert session.order["status"] == "refunding", "CAS 失败时订单不得被推进"
