"""市场查询 worker 任务与会话提醒（T-MKT04/06/08）。

覆盖：
- 真实外呼闸关闭 → 任务抛 PolicyNotConfiguredError，不外呼、不写状态；
- 闸开（注入假适配器）+ 正常返回 → 写 evidence、query succeeded、call 收尾、预算结算；
- 明确失败（permission）→ query failed、释放预占、call done；
- unknown/timeout → query unknown、**保留预占**、不写空缓存、reconcile pending；
- notify=true → query awaiting_confirmation 并带提示 warning；再次执行 no-op；
- 重复投递终态不重跑。
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from sparkrise.common.contracts.errors import (
    ConflictError,
    PolicyNotConfiguredError,
    ReasonCode,
)
from sparkrise.modules.insight.application.market import capabilities as caps
from sparkrise.modules.insight.application.market import tasks as market_tasks
from sparkrise.modules.insight.application.market.router import MarketDataService
from sparkrise.modules.insight.application.ports.market_data import MarketQueryResult
from sparkrise.modules.insight.contracts.market.content import MarketContent
from sparkrise.modules.insight.contracts.market.queries import MarketQueryRequest

TENANT = "t-task"
WS = "w-task"
LIB = "lib-task"
ACTOR = "acc-task"
KEY = "idem-key-000000000010"


def _run(coro):
    return asyncio.run(coro)


def _db():
    from tests.unit._sqlite_session import SqliteDB

    return SqliteDB(
        ("insight_market_query", "insight_market_call", "insight_market_evidence", "insight_market_budget", "insight_outbox_event")
    )


def _session(db):
    from tests.unit._sqlite_session import SqliteSession

    return SqliteSession(db.conn)


def _policy(**kw):
    base = dict(
        data_enabled=True,
        chanmama_enabled=True,
        real_calls_enabled=True,
        pilot_tenant_ids=frozenset({TENANT}),
        pilot_purposes=frozenset({"discovery", "benchmark", "assistant"}),
        total_credits="500",
        tenant_daily_credits="100",
        query_max_credits="30",
        max_execute_per_query=1,
        max_polls=10,
    )
    base.update(kw)
    return caps.MarketPolicy(**base)


def _body():
    return MarketQueryRequest(
        platform="douyin",
        purpose="discovery",
        kind="content_search",
        keyword="合成词",
        quote={"cost_points": 0, "quote_id": "q-1", "max_credits": "10"},
        confirmed=True,
    )


def _envelope(query_id: str):
    return SimpleNamespace(
        scope=SimpleNamespace(tenant_id=TENANT),
        payload={"query_id": query_id},
    )


class _FakeAdapter:
    def __init__(self, result=None, exc=None):
        self._result = result
        self._exc = exc
        self.calls = 0

    async def search_content(self, query):
        self.calls += 1
        if self._exc is not None:
            raise self._exc
        return self._result

    async def get_content(self, query):
        return await self.search_content(query)

    async def get_ranking(self, query):
        return await self.search_content(query)


def _content(content_id="AWEME_TASK_1"):
    from sparkrise.modules.insight.contracts.market.metrics import MarketMetricItem, MarketMetrics

    return MarketContent(
        platform="douyin",
        provider="chanmama",
        provider_version="chanmama-skill-v1.3",
        content_id=content_id,
        content_type="video",
        title="合成标题",
        metrics=MarketMetrics(likes=MarketMetricItem(value="10", caliber_version="v1")),
    )


def _ok_result(**kw):
    base = dict(items=[_content()], next_cursor=None, warnings=["热门样本参考（非行业全量）"], session={"status": "available", "call_count": 1, "remind_at": 50, "notify": False}, cost_credits="10")
    base.update(kw)
    return MarketQueryResult(**base)


async def _accept(db, policy):
    svc = MarketDataService(policy)
    s = _session(db)
    accepted = await svc.accept(
        s,
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        business_node_id=LIB,
        actor_account_id=ACTOR,
        capabilities=frozenset({"data_view_export", "plan_manage"}),
        body=_body(),
        idempotency_key=KEY,
    )
    return accepted.query_id


class TestRealCallsGate:
    def test_gate_off_refuses_without_calling_adapter(self) -> None:
        db = _db()
        policy = _policy(real_calls_enabled=False)
        query_id = _run(_accept(db, policy))
        adapter = _FakeAdapter(result=_ok_result())
        s = _session(db)
        with pytest.raises(PolicyNotConfiguredError):
            _run(
                market_tasks.handle_market_query(
                    s,
                    _envelope(query_id),
                    ctx=SimpleNamespace(market_policy=policy, market_adapter=adapter),
                )
            )
        assert adapter.calls == 0
        assert db.fetch("insight_market_query", tenant_id=TENANT)["status"] == "accepted"


class TestHappyPath:
    def test_success_writes_evidence_and_settles(self) -> None:
        db = _db()
        policy = _policy()
        query_id = _run(_accept(db, policy))
        adapter = _FakeAdapter(result=_ok_result())
        s = _session(db)
        result = _run(
            market_tasks.handle_market_query(
                s, _envelope(query_id), ctx=SimpleNamespace(market_policy=policy, market_adapter=adapter)
            )
        )
        assert result["status"] == "succeeded"
        assert result["items"] == 1
        assert db.count("insight_market_evidence", tenant_id=TENANT) == 1
        ev = db.fetch("insight_market_evidence", tenant_id=TENANT)
        assert ev["content_id"] == "AWEME_TASK_1" and ev["expires_at"] is not None
        call = db.fetch("insight_market_call", tenant_id=TENANT)
        assert call["classification"] == "ok" and call["reconcile_state"] == "done"
        budget = db.fetch("insight_market_budget", tenant_id=TENANT)
        # 预算 30 预占、结算回 reserved=0/used=30（settle 用的是预算行金额）
        assert Decimal(str(budget["reserved_credits"])) == Decimal("0")

    def test_redelivery_of_terminal_is_unchanged(self) -> None:
        db = _db()
        policy = _policy()
        query_id = _run(_accept(db, policy))
        adapter = _FakeAdapter(result=_ok_result())
        s = _session(db)
        ctx = SimpleNamespace(market_policy=policy, market_adapter=adapter)
        _run(market_tasks.handle_market_query(s, _envelope(query_id), ctx=ctx))
        again = _run(market_tasks.handle_market_query(s, _envelope(query_id), ctx=ctx))
        assert again.get("unchanged") is True
        assert adapter.calls == 1

    def test_notify_true_pauses_for_confirmation(self) -> None:
        db = _db()
        policy = _policy()
        query_id = _run(_accept(db, policy))
        adapter = _FakeAdapter(
            result=_ok_result(session={"status": "available", "call_count": 50, "remind_at": 50, "notify": True, "reminder_text": "合成提醒"})
        )
        s = _session(db)
        ctx = SimpleNamespace(market_policy=policy, market_adapter=adapter)
        result = _run(market_tasks.handle_market_query(s, _envelope(query_id), ctx=ctx))
        assert result["status"] == "awaiting_confirmation"
        q = db.fetch("insight_market_query", tenant_id=TENANT)
        assert q["status"] == "awaiting_confirmation"
        # 暂停后再次执行 no-op，不再外呼
        again = _run(market_tasks.handle_market_query(s, _envelope(query_id), ctx=ctx))
        assert again.get("unchanged") is True
        assert adapter.calls == 1


class TestSessionAcknowledgeGate:
    """P1-3：暂停闸按 (tenant, actor) 生效，换新幂等键无法绕过。"""

    def _accept(self, db, policy, body, key: str):
        svc = MarketDataService(policy)
        return _run(
            svc.accept(
                _session(db),
                tenant_id=TENANT,
                workspace_id=WS,
                library_id=LIB,
                business_node_id=LIB,
                actor_account_id=ACTOR,
                capabilities=frozenset({"data_view_export", "plan_manage"}),
                body=body,
                idempotency_key=key,
            )
        )

    def _paused(self, db, policy) -> str:
        query_id = _run(_accept(db, policy))
        db.conn.execute(
            "UPDATE insight_market_query SET status = 'awaiting_confirmation' "
            "WHERE tenant_id = ? AND query_id = ?",
            (TENANT, query_id),
        )
        db.conn.commit()
        return query_id

    def test_new_key_without_acknowledge_blocked_409(self) -> None:
        db = _db()
        policy = _policy()
        self._paused(db, policy)
        with pytest.raises(ConflictError) as err:
            self._accept(db, policy, _body(), "idem-key-new-0001")
        assert err.value.data.reason is ReasonCode.MARKET_SESSION_CONFIRMATION_REQUIRED
        assert db.count("insight_market_query", tenant_id=TENANT) == 1
        budget = db.fetch("insight_market_budget", tenant_id=TENANT)
        assert Decimal(str(budget["reserved_credits"])) == Decimal("10")

    def test_new_key_with_acknowledge_allowed_and_old_pause_closed(self) -> None:
        db = _db()
        policy = _policy()
        paused = self._paused(db, policy)
        ack_body = _body().model_copy(update={"session_acknowledge": True})

        accepted = self._accept(db, policy, ack_body, "idem-key-new-0002")
        assert accepted.query_id != paused and accepted.status == "accepted"
        old = db.fetch("insight_market_query", tenant_id=TENANT, query_id=paused)
        assert old is not None and old["status"] == "expired"
        assert db.count("insight_market_query", tenant_id=TENANT) == 2

        # 确认后闸解除：后续未带 session_acknowledge 的新键可正常受理
        again = self._accept(db, policy, _body(), "idem-key-new-0003")
        assert again.status == "accepted"
        assert db.count("insight_market_query", tenant_id=TENANT) == 3

    def test_same_key_with_acknowledge_resumes_paused_query(self) -> None:
        db = _db()
        policy = _policy()
        paused = self._paused(db, policy)
        outbox_before = db.count("insight_outbox_event", tenant_id=TENANT)
        ack_body = _body().model_copy(update={"session_acknowledge": True})

        resumed = self._accept(db, policy, ack_body, KEY)
        assert resumed.query_id == paused
        assert resumed.status == "accepted"
        row = db.fetch("insight_market_query", tenant_id=TENANT, query_id=paused)
        assert row is not None and row["status"] == "accepted"
        assert db.count("insight_market_query", tenant_id=TENANT) == 1
        # 真实外呼闸开：恢复时补写一条 MarketQueryRequested（worker 沿原 query 继续）
        assert db.count("insight_outbox_event", tenant_id=TENANT) == outbox_before + 1


class TestFailurePaths:
    def test_permission_failure_releases_reservation(self) -> None:
        db = _db()
        policy = _policy()
        query_id = _run(_accept(db, policy))
        result_obj = MarketQueryResult(items=[], warnings=["供应商拒绝了本次调用"])
        object.__setattr__(result_obj, "classification", "permission")
        adapter = _FakeAdapter(result=result_obj)
        s = _session(db)
        result = _run(
            market_tasks.handle_market_query(
                s, _envelope(query_id), ctx=SimpleNamespace(market_policy=policy, market_adapter=adapter)
            )
        )
        assert result["status"] == "failed"
        budget = db.fetch("insight_market_budget", tenant_id=TENANT)
        assert Decimal(str(budget["reserved_credits"])) == Decimal("0")
        assert Decimal(str(budget["used_credits"])) == Decimal("0")

    def test_unknown_keeps_reservation_and_no_cache(self) -> None:
        from sparkrise.modules.insight.infrastructure.adapters.market.providers.chanmama.client import (
            ProviderTransportError,
        )

        db = _db()
        policy = _policy()
        query_id = _run(_accept(db, policy))
        adapter = _FakeAdapter(exc=ProviderTransportError(timed_out=True))
        s = _session(db)
        result = _run(
            market_tasks.handle_market_query(
                s, _envelope(query_id), ctx=SimpleNamespace(market_policy=policy, market_adapter=adapter)
            )
        )
        assert result["status"] == "unknown"
        assert db.count("insight_market_evidence", tenant_id=TENANT) == 0
        budget = db.fetch("insight_market_budget", tenant_id=TENANT)
        # 预占额 = min(quote.max_credits=10, query_max=30, daily=100) = 10；unknown 保留不释放
        assert Decimal(str(budget["reserved_credits"])) == Decimal("10")
        call = db.fetch("insight_market_call", tenant_id=TENANT)
        assert call["reconcile_state"] == "pending" and call["classification"] == "timeout"

    def test_unknown_50000_does_not_become_empty_success(self) -> None:
        db = _db()
        policy = _policy()
        query_id = _run(_accept(db, policy))
        result_obj = MarketQueryResult(items=[], warnings=["供应商响应未知"])
        object.__setattr__(result_obj, "classification", "unknown")
        adapter = _FakeAdapter(result=result_obj)
        s = _session(db)
        result = _run(
            market_tasks.handle_market_query(
                s, _envelope(query_id), ctx=SimpleNamespace(market_policy=policy, market_adapter=adapter)
            )
        )
        assert result["status"] == "unknown"
        q = db.fetch("insight_market_query", tenant_id=TENANT)
        assert q["status"] == "unknown"
