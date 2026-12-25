"""硬预算预占/结算/释放（T-MKT05，sqlite 真 SQL 走 MarketBudgetRepository）。"""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal

from sparkrise.modules.insight.infrastructure.persistence.market_queries import (
    MarketBudgetRepository,
)

TENANT = "t-budget"


def _run(coro):
    return asyncio.run(coro)


def _db():
    from tests.unit._sqlite_session import SqliteDB

    return SqliteDB(("insight_market_budget",))


class TestBudgetReserve:
    def test_reserve_within_limit_then_reject_over(self) -> None:
        db = _db()

        async def go():
            repo = MarketBudgetRepository()
            from tests.unit._sqlite_session import SqliteSession

            s = SqliteSession(db.conn)
            budget = await repo.get_or_create(
                s, tenant_id=TENANT, purpose="discovery", window_date=date(2026, 12, 21), limit_credits=Decimal("100")
            )
            bid = str(budget["budget_id"])
            assert await repo.reserve(s, tenant_id=TENANT, budget_id=bid, amount=Decimal("30")) is True
            assert await repo.reserve(s, tenant_id=TENANT, budget_id=bid, amount=Decimal("30")) is True
            # 100 - 60 = 40 剩余；再要 41 拒绝
            assert await repo.reserve(s, tenant_id=TENANT, budget_id=bid, amount=Decimal("41")) is False
            assert await repo.reserve(s, tenant_id=TENANT, budget_id=bid, amount=Decimal("40")) is True
            row = db.fetch("insight_market_budget", tenant_id=TENANT)
            assert Decimal(str(row["reserved_credits"])) == Decimal("100")

        _run(go())

    def test_settle_moves_reserved_to_used_once(self) -> None:
        db = _db()

        async def go():
            repo = MarketBudgetRepository()
            from tests.unit._sqlite_session import SqliteSession

            s = SqliteSession(db.conn)
            budget = await repo.get_or_create(
                s, tenant_id=TENANT, purpose="discovery", window_date=date(2026, 12, 21), limit_credits=Decimal("50")
            )
            bid = str(budget["budget_id"])
            await repo.reserve(s, tenant_id=TENANT, budget_id=bid, amount=Decimal("20"))
            assert await repo.settle(s, tenant_id=TENANT, budget_id=bid, amount=Decimal("20")) is True
            # 已结算的不能再结算一次（预留已归零，且走同一条件）
            assert await repo.settle(s, tenant_id=TENANT, budget_id=bid, amount=Decimal("20")) is False
            row = db.fetch("insight_market_budget", tenant_id=TENANT)
            assert Decimal(str(row["used_credits"])) == Decimal("20")
            assert Decimal(str(row["reserved_credits"])) == Decimal("0")

        _run(go())

    def test_release_only_up_to_reserved(self) -> None:
        db = _db()

        async def go():
            repo = MarketBudgetRepository()
            from tests.unit._sqlite_session import SqliteSession

            s = SqliteSession(db.conn)
            budget = await repo.get_or_create(
                s, tenant_id=TENANT, purpose="discovery", window_date=date(2026, 12, 21), limit_credits=Decimal("50")
            )
            bid = str(budget["budget_id"])
            await repo.reserve(s, tenant_id=TENANT, budget_id=bid, amount=Decimal("10"))
            assert await repo.release(s, tenant_id=TENANT, budget_id=bid, amount=Decimal("10")) is True
            # 再释放一次拒绝（不会把 reserved 变负）
            assert await repo.release(s, tenant_id=TENANT, budget_id=bid, amount=Decimal("10")) is False
            row = db.fetch("insight_market_budget", tenant_id=TENANT)
            assert Decimal(str(row["reserved_credits"])) == Decimal("0")

        _run(go())

    def test_unknown_timeout_keeps_reservation(self) -> None:
        """unknown/timeout 不得释放预占（本层只提供 release；调用方决定）。"""
        db = _db()

        async def go():
            repo = MarketBudgetRepository()
            from tests.unit._sqlite_session import SqliteSession

            s = SqliteSession(db.conn)
            budget = await repo.get_or_create(
                s, tenant_id=TENANT, purpose="discovery", window_date=date(2026, 12, 21), limit_credits=Decimal("50")
            )
            bid = str(budget["budget_id"])
            await repo.reserve(s, tenant_id=TENANT, budget_id=bid, amount=Decimal("15"))
            row = db.fetch("insight_market_budget", tenant_id=TENANT)
            assert Decimal(str(row["reserved_credits"])) == Decimal("15")
            assert Decimal(str(row["used_credits"])) == Decimal("0")

        _run(go())

    def test_zero_limit_rejects_any_reserve(self) -> None:
        db = _db()

        async def go():
            repo = MarketBudgetRepository()
            from tests.unit._sqlite_session import SqliteSession

            s = SqliteSession(db.conn)
            budget = await repo.get_or_create(
                s, tenant_id=TENANT, purpose="discovery", window_date=date(2026, 12, 21), limit_credits=Decimal("0")
            )
            bid = str(budget["budget_id"])
            assert await repo.reserve(s, tenant_id=TENANT, budget_id=bid, amount=Decimal("1")) is False

        _run(go())
