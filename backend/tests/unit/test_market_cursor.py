"""W3 后端：有界校验 / 游标 / 翻页去重 / 榜单样本标注 / 低粉高互动分组（任务卡 C3）。

覆盖 F1 验收：
- 游标：第 1 页 ok（fake 返回 ``next_cursor="2"``）→ `next_cursor` 形如
  ``mkt_<24hex>.<16hex>`` 且 ≠ "2"；作 ``cursor_ref`` 同条件再 POST → 新 query
  ``params.page==2``、worker 收到 page=2；改 token/条件/actor/purpose/library/
  过期/前序非终态/缺 next_page → 409 ``CURSOR_EXPIRED`` 且不建 query 行；
- 去重：跨页/页内按 content_id 去重（保序）、``duplicates_dropped`` 计数、
  被剔除项不落新 evidence；
- 参数篡改：非法 filters 422、榜单带 sort/filters 422
  ``MARKET_CAPABILITY_UNSUPPORTED``、content_search 带 follower_band 422、
  benchmark_cohort 带 sort 422；
- 榜单标注：无 keyword 的 content_search（走 #83）→ warnings 含
  ``MARKET_SAMPLE_BIAS``、items.limitations 含"热门样本参考"、coverage
  ``sample_bias/total_known/provider_order``、响应顶层无 percentile/rank 类键；
- 分组：同粉丝档同龄 6 条 + 2 条缺 followers + 4 条缺 published_at（含 1 条
  缺 comments）→ 仅 1 组、n=6、高互动/中位数/缺失组件、excluded 计数；
  followers 全为 0 → interaction.available False + reason；n<5 不标高互动；
- 不外呼（ChanmamaClient.execute 0 调用）、GET 幂等不改 revision。
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from pydantic import ValidationError as PydanticValidationError

from sparkrise.common.contracts.errors import ConflictError, ReasonCode, ValidationError
from sparkrise.modules.insight.application.market import capabilities as caps
from sparkrise.modules.insight.application.market import groups as groups_mod
from sparkrise.modules.insight.application.market import tasks as market_tasks
from sparkrise.modules.insight.application.market.router import MarketDataService
from sparkrise.modules.insight.application.ports.market_data import MarketQueryInput, MarketQueryResult
from sparkrise.modules.insight.contracts.market.content import MarketContent
from sparkrise.modules.insight.contracts.market.creator import MarketCreator
from sparkrise.modules.insight.contracts.market.metrics import MarketMetricItem, MarketMetrics
from sparkrise.modules.insight.contracts.market.queries import MarketQueryRequest
from sparkrise.modules.insight.infrastructure.adapters.market.providers.chanmama import (
    adapter as chanmama_adapter,
)
from sparkrise.modules.insight.infrastructure.adapters.market.providers.chanmama.adapter import (
    ChanmamaAdapter,
)
from sparkrise.modules.insight.infrastructure.adapters.market.providers.chanmama.client import (
    ChanmamaClient,
)

TENANT = "t-cur"
WS = "w-cur"
LIB = "lib-cur"
ACTOR = "acc-cur"
CAPS = frozenset({"data_view_export", "plan_manage"})
CURSOR_RE = re.compile(r"^mkt_[0-9a-f]{24}\.[0-9a-f]{16}$")
WINDOW = {"start": "2026-12-01", "end": "2026-12-07"}


def _run(coro):
    return asyncio.run(coro)


def _db():
    from tests.unit._sqlite_session import SqliteDB

    return SqliteDB(
        (
            "insight_market_query",
            "insight_market_call",
            "insight_market_evidence",
            "insight_market_budget",
            "insight_outbox_event",
        )
    )


def _session(db):
    from tests.unit._sqlite_session import SqliteSession

    return SqliteSession(db.conn)


def _policy(**kw) -> caps.MarketPolicy:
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


def _body(**kw) -> MarketQueryRequest:
    base = dict(
        platform="douyin",
        purpose="discovery",
        kind="content_search",
        keyword="护肤",
        quote={"cost_points": 0, "quote_id": "q-1", "max_credits": "10"},
        confirmed=True,
    )
    base.update(kw)
    return MarketQueryRequest(**base)


def _metric(value: str | None) -> MarketMetricItem | None:
    if value is None:
        return None
    return MarketMetricItem(value=value, caliber_version="v1")


def _content(
    content_id: str,
    *,
    followers: int | None = 2000,
    published_at: datetime | None = None,
    likes: str | None = "10",
    comments: str | None = "2",
    shares: str | None = "1",
    limitations: list[str] | None = None,
) -> MarketContent:
    return MarketContent(
        platform="douyin",
        provider="chanmama",
        provider_version="chanmama-skill-v1.3",
        content_id=content_id,
        content_type="video",
        title=f"合成标题-{content_id}",
        creator=MarketCreator(creator_id=f"author-{content_id}", follower_count=followers),
        published_at=published_at,
        metrics=MarketMetrics(
            likes=_metric(likes),
            comments=_metric(comments),
            shares=_metric(shares),
        ),
        limitations=list(limitations or []),
    )


def _ok_result(
    items: list[MarketContent],
    *,
    next_cursor: str | None = None,
    warnings: list[str] | None = None,
) -> MarketQueryResult:
    return MarketQueryResult(
        items=list(items),
        next_cursor=next_cursor,
        warnings=list(warnings or []),
        session={"status": "available", "call_count": 1, "remind_at": 50, "notify": False},
        cost_credits="10",
    )


class _FakeAdapter:
    def __init__(self, results: list[MarketQueryResult]) -> None:
        self.results = list(results)
        self.calls = 0
        self.pages: list[int] = []
        self.inputs: list[MarketQueryInput] = []

    async def _call(self, query: MarketQueryInput) -> MarketQueryResult:
        self.calls += 1
        self.pages.append(query.page)
        self.inputs.append(query)
        index = min(self.calls - 1, len(self.results) - 1)
        return self.results[index]

    async def search_content(self, query: MarketQueryInput) -> MarketQueryResult:
        return await self._call(query)

    async def get_content(self, query: MarketQueryInput) -> MarketQueryResult:
        return await self._call(query)

    async def get_ranking(self, query: MarketQueryInput) -> MarketQueryResult:
        return await self._call(query)


def _accept(
    db,
    policy,
    body: MarketQueryRequest,
    key: str,
    *,
    actor: str = ACTOR,
    library_id: str | None = LIB,
):
    svc = MarketDataService(policy)
    return _run(
        svc.accept(
            _session(db),
            tenant_id=TENANT,
            workspace_id=WS,
            library_id=library_id,
            business_node_id=library_id,
            actor_account_id=actor,
            capabilities=CAPS,
            body=body,
            idempotency_key=key,
        )
    )


def _run_task(db, policy, query_id: str, adapter: _FakeAdapter):
    return _run(
        market_tasks.handle_market_query(
            _session(db),
            SimpleNamespace(scope=SimpleNamespace(tenant_id=TENANT), payload={"query_id": query_id}),
            ctx=SimpleNamespace(market_policy=policy, market_adapter=adapter),
        )
    )


def _view(db, policy, query_id: str, *, actor: str = ACTOR):
    return _run(
        MarketDataService(policy).get_view(
            _session(db),
            tenant_id=TENANT,
            query_id=query_id,
            actor_account_id=actor,
            workspace_id=WS,
        )
    )


def _query_row(db, query_id: str):
    row = db.fetch("insight_market_query", tenant_id=TENANT, query_id=query_id)
    assert row is not None
    return row


def _cursor_ref_of(db, query_id: str) -> dict:
    raw = _query_row(db, query_id)["cursor_ref"]
    return json.loads(raw) if isinstance(raw, str) and raw else {}


def _write_cursor_ref(db, query_id: str, payload: dict) -> None:
    db.conn.execute(
        "UPDATE insight_market_query SET cursor_ref = ? WHERE tenant_id = ? AND query_id = ?",
        (json.dumps(payload, sort_keys=True), TENANT, query_id),
    )


def _seed_page1():
    """第 1 页成功且适配器给出 next_cursor="2" 的基线库。"""
    db = _db()
    policy = _policy()
    q1 = _accept(db, policy, _body(), "k-seed-0001").query_id
    _run_task(db, policy, q1, _FakeAdapter([_ok_result([_content("P1")], next_cursor="2")]))
    view = _view(db, policy, q1)
    assert view.next_cursor is not None
    return db, policy, q1, view.next_cursor


class TestCursorFlow:
    def test_opaque_cursor_and_second_page_binds_page(self) -> None:
        db, policy, q1, _ = _seed_page1()
        view1 = _view(db, policy, q1)
        cursor = view1.next_cursor
        assert cursor is not None
        assert CURSOR_RE.match(cursor), cursor
        assert cursor != "2"
        assert cursor.startswith(q1 + ".")
        # 内部 cursor_ref：token 不落 result_items，只写 JSON
        ref = _cursor_ref_of(db, q1)
        assert ref["next_page"] == 2
        assert ref["page"] == 1
        assert ref["duplicates_dropped"] == 0
        assert CURSOR_RE.match(f"{q1}.{ref['token']}")
        assert view1.coverage["page"] == 1
        assert view1.coverage["items"] == 1
        assert view1.coverage["duplicates_dropped"] == 0
        assert view1.coverage["total_known"] is False
        assert view1.coverage["provider_order"] == "provider_default"
        assert view1.coverage["sample_bias"] is False

        accepted2 = _accept(db, policy, _body(cursor_ref=cursor), "k-seed-0002")
        q2 = accepted2.query_id
        assert q2 != q1
        params2 = json.loads(_query_row(db, q2)["params_snapshot"])
        assert params2["page"] == 2
        assert params2["cursor_binding"] == {"from_query": q1}
        assert params2["cursor_ref"] == cursor

        adapter2 = _FakeAdapter([_ok_result([_content("P2")], next_cursor=None)])
        result = _run_task(db, policy, q2, adapter2)
        assert result["status"] == "succeeded"
        assert adapter2.pages == [2]
        assert adapter2.inputs[0].page == 2
        view2 = _view(db, policy, q2)
        assert [item.content_id for item in view2.items] == ["P2"]
        assert view2.next_cursor is None
        assert view2.coverage["page"] == 2

    def test_no_next_cursor_yields_none(self) -> None:
        db = _db()
        policy = _policy()
        qid = _accept(db, policy, _body(), "k-cursor-0001").query_id
        _run_task(db, policy, qid, _FakeAdapter([_ok_result([_content("N1")], next_cursor=None)]))
        view = _view(db, policy, qid)
        assert view.next_cursor is None
        ref = _cursor_ref_of(db, qid)
        assert ref["token"] is None and ref["next_page"] is None

    def test_non_numeric_next_cursor_treated_as_no_next_page(self) -> None:
        db = _db()
        policy = _policy()
        qid = _accept(db, policy, _body(), "k-cursor-0002").query_id
        result = _run_task(
            db, policy, qid, _FakeAdapter([_ok_result([_content("N2")], next_cursor="not-a-number")])
        )
        assert result["status"] == "succeeded"
        view = _view(db, policy, qid)
        assert view.next_cursor is None
        assert _cursor_ref_of(db, qid)["next_page"] is None


class TestCursorRejections:
    def _expect_409(self, db, policy, body, key, *, actor: str = ACTOR, library_id: str | None = LIB):
        before = db.count("insight_market_query", tenant_id=TENANT)
        with pytest.raises(ConflictError) as exc:
            _accept(db, policy, body, key, actor=actor, library_id=library_id)
        assert exc.value.http_status == 409
        assert exc.value.data.reason == ReasonCode.CURSOR_EXPIRED
        # 不建 query 行（失败发生在写库/预占前）
        assert db.count("insight_market_query", tenant_id=TENANT) == before

    @pytest.mark.parametrize("bad", ["2", "abc", "mkt_deadbeef.deadbeef", "mkt_" + "0" * 24 + ".zzzzzzzzzzzzzzzz"])
    def test_malformed_cursor_rejected(self, bad: str) -> None:
        db, policy, q1, cursor = _seed_page1()
        self._expect_409(db, policy, _body(cursor_ref=bad), "k-bad-0001")

    def test_tampered_token_rejected(self) -> None:
        db, policy, q1, cursor = _seed_page1()
        tampered = cursor[:-1] + ("0" if cursor[-1] != "0" else "1")
        assert tampered != cursor
        self._expect_409(db, policy, _body(cursor_ref=tampered), "k-bad-0002")

    def test_unknown_prev_query_rejected(self) -> None:
        db, policy, q1, cursor = _seed_page1()
        forged = f"mkt_{'f' * 24}.{'a' * 16}"
        self._expect_409(db, policy, _body(cursor_ref=forged), "k-bad-0003")

    def test_changed_condition_rejected(self) -> None:
        db, policy, q1, cursor = _seed_page1()
        cases = [
            _body(cursor_ref=cursor, keyword="另一个词"),
            _body(cursor_ref=cursor, filters={"digg": "0-100"}),
            _body(cursor_ref=cursor, sort="comment_count"),
        ]
        for index, body in enumerate(cases):
            self._expect_409(db, policy, body, f"k-bad-01{index}")

    def test_changed_scope_or_actor_rejected(self) -> None:
        db, policy, q1, cursor = _seed_page1()
        self._expect_409(db, policy, _body(cursor_ref=cursor), "k-bad-0020", actor="acc-other")
        self._expect_409(db, policy, _body(cursor_ref=cursor), "k-bad-0021", library_id="lib-other")
        self._expect_409(db, policy, _body(cursor_ref=cursor, purpose="assistant"), "k-bad-0022")

    def test_provider_changed_rejected(self) -> None:
        db, policy, q1, cursor = _seed_page1()
        db.conn.execute(
            "UPDATE insight_market_query SET provider = 'other_provider' WHERE tenant_id = ? AND query_id = ?",
            (TENANT, q1),
        )
        self._expect_409(db, policy, _body(cursor_ref=cursor), "k-bad-0030")

    def test_expired_cursor_ref_rejected(self) -> None:
        db, policy, q1, cursor = _seed_page1()
        ref = _cursor_ref_of(db, q1)
        ref["expires_at"] = "2000-01-01T00:00:00+00:00"
        _write_cursor_ref(db, q1, ref)
        self._expect_409(db, policy, _body(cursor_ref=cursor), "k-bad-0040")

    def test_prev_not_succeeded_rejected(self) -> None:
        db, policy, q1, cursor = _seed_page1()
        db.conn.execute(
            "UPDATE insight_market_query SET status = 'failed' WHERE tenant_id = ? AND query_id = ?",
            (TENANT, q1),
        )
        self._expect_409(db, policy, _body(cursor_ref=cursor), "k-bad-0050")

    def test_missing_next_page_rejected(self) -> None:
        db, policy, q1, cursor = _seed_page1()
        ref = _cursor_ref_of(db, q1)
        ref["next_page"] = None
        _write_cursor_ref(db, q1, ref)
        self._expect_409(db, policy, _body(cursor_ref=cursor), "k-bad-0060")


class TestBoundValidation:
    def test_invalid_filter_shapes_rejected_at_422(self) -> None:
        # 模型层（FastAPI 422）：超 9 位 / 非数字
        with pytest.raises(PydanticValidationError):
            _body(filters={"follower_count": "9999999999-1"})
        with pytest.raises(PydanticValidationError):
            _body(filters={"follower_count": "abc"})
        with pytest.raises(PydanticValidationError):
            _body(filters={"digg": "abc"})
        with pytest.raises(PydanticValidationError):
            _body(filters={"durations": "99"})

    def test_filter_value_errors_422_validation_failed(self) -> None:
        db = _db()
        policy = _policy()
        for index, filters in enumerate([{"follower_count": "500-100"}, {"digg": "500-100"}]):
            with pytest.raises(ValidationError) as exc:
                _accept(db, policy, _body(filters=filters), f"k-val-00{index}")
            assert exc.value.http_status == 422
            assert exc.value.data.reason == ReasonCode.VALIDATION_FAILED
        assert db.count("insight_market_query", tenant_id=TENANT) == 0

    def test_ranking_rejects_sort_and_filters_422_capability_unsupported(self) -> None:
        db = _db()
        policy = _policy()
        cases = [
            _body(keyword=None, category_id="cat-1", sort="digg_count"),
            _body(keyword=None, category_id="cat-1", filters={"digg": "0-100"}),
        ]
        for index, body in enumerate(cases):
            with pytest.raises(ValidationError) as exc:
                _accept(db, policy, body, f"k-val-01{index}")
            assert exc.value.http_status == 422
            assert exc.value.data.reason == ReasonCode.MARKET_CAPABILITY_UNSUPPORTED
        assert db.count("insight_market_query", tenant_id=TENANT) == 0

    def test_content_search_rejects_follower_band_422(self) -> None:
        db = _db()
        policy = _policy()
        with pytest.raises(ValidationError) as exc:
            _accept(db, policy, _body(follower_band="1w-5w"), "k-val-0020")
        assert exc.value.http_status == 422
        assert exc.value.data.reason == ReasonCode.VALIDATION_FAILED
        assert db.count("insight_market_query", tenant_id=TENANT) == 0

    def test_benchmark_cohort_rejects_sort_422(self) -> None:
        db = _db()
        policy = _policy()
        body = _body(
            kind="benchmark_cohort",
            purpose="benchmark",
            keyword=None,
            category_id="cat-1",
            sort="digg_count",
        )
        with pytest.raises(ValidationError) as exc:
            _accept(db, policy, body, "k-val-0030")
        assert exc.value.http_status == 422
        assert exc.value.data.reason == ReasonCode.MARKET_CAPABILITY_UNSUPPORTED
        assert db.count("insight_market_query", tenant_id=TENANT) == 0

    def test_content_search_without_keyword_or_category_422(self) -> None:
        db = _db()
        policy = _policy()
        with pytest.raises(ValidationError) as exc:
            _accept(db, policy, _body(keyword=None, category_id=None), "k-val-0040")
        assert exc.value.http_status == 422
        assert exc.value.data.reason == ReasonCode.VALIDATION_FAILED

    def test_filters_normalized_and_sorted_in_params(self) -> None:
        db = _db()
        policy = _policy()
        accepted = _accept(
            db,
            policy,
            _body(filters={"follower_count": "0100-5000", "digg": "0-999"}),
            "k-val-0050",
        )
        params = json.loads(_query_row(db, accepted.query_id)["params_snapshot"])
        assert params["filters"] == {"digg": "0-999", "follower_count": "100-5000"}
        assert list(params["filters"]) == ["digg", "follower_count"]
        assert params["page"] == 1


class TestSampleBias:
    EXPECTED_TOP_KEYS = {
        "query_id",
        "platform",
        "provider",
        "capability",
        "status",
        "items",
        "next_cursor",
        "as_of",
        "coverage",
        "warnings",
        "session",
        "cost",
        "evidence_refs",
        "expires_at",
        "revision",
    }

    def test_ranking_query_marked_sample_bias_without_rank_keys(self) -> None:
        db = _db()
        policy = _policy()
        qid = _accept(db, policy, _body(keyword=None, category_id="cat-1"), "k-rank-0001").query_id
        items = [
            _content("R1", limitations=["数据为 T+1（截至昨日），非实时", "热门样本参考（非行业全量）"]),
            _content("R2", limitations=["数据为 T+1（截至昨日），非实时", "热门样本参考（非行业全量）"]),
        ]
        adapter = _FakeAdapter([_ok_result(items, next_cursor=None, warnings=[])])
        result = _run_task(db, policy, qid, adapter)
        assert result["status"] == "succeeded"

        stored = json.loads(_query_row(db, qid)["result_warnings"])
        assert [w["code"] for w in stored].count("MARKET_SAMPLE_BIAS") == 1
        assert any("不可推断行业分位" in w["message"] for w in stored)

        view = _view(db, policy, qid)
        codes = [w.code for w in view.warnings]
        assert codes.count("MARKET_SAMPLE_BIAS") == 1
        assert any(w.code == "MARKET_SAMPLE_BIAS" and "不可推断行业分位" in w.message for w in view.warnings)
        assert all(
            any("热门样本参考" in limitation for limitation in item.limitations) for item in view.items
        )
        assert view.coverage["sample_bias"] is True
        assert view.coverage["total_known"] is False
        assert view.coverage["provider_order"] == "provider_default"

        payload = view.model_dump(mode="json")
        assert set(payload) == self.EXPECTED_TOP_KEYS
        for key in list(payload) + list(view.coverage):
            lowered = key.lower()
            assert "percentile" not in lowered and "rank" not in lowered, key

    def test_sample_bias_warning_deduped_when_adapter_already_warned(self) -> None:
        db = _db()
        policy = _policy()
        qid = _accept(db, policy, _body(keyword=None, category_id="cat-1"), "k-rank-0010").query_id
        items = [_content("R3", limitations=["热门样本参考（非行业全量）"])]
        adapter = _FakeAdapter([_ok_result(items, warnings=["热门样本参考（非行业全量）"])])
        _run_task(db, policy, qid, adapter)
        stored = json.loads(_query_row(db, qid)["result_warnings"])
        assert [w["code"] for w in stored].count("MARKET_SAMPLE_BIAS") == 1
        view = _view(db, policy, qid)
        assert [w.code for w in view.warnings].count("MARKET_SAMPLE_BIAS") == 1
        assert view.coverage["sample_bias"] is True

    def test_keyword_search_with_hot_sample_limitation_is_marked(self) -> None:
        db = _db()
        policy = _policy()
        qid = _accept(db, policy, _body(keyword="护肤"), "k-rank-0020").query_id
        items = [_content("S1", limitations=["热门样本参考（非行业全量）"])]
        _run_task(db, policy, qid, _FakeAdapter([_ok_result(items, warnings=[])]))
        view = _view(db, policy, qid)
        assert any(w.code == "MARKET_SAMPLE_BIAS" for w in view.warnings)
        assert view.coverage["sample_bias"] is True
        assert view.coverage["provider_order"] == "provider_default"


class _StubClient:
    def __init__(self) -> None:
        self.apis: list[str] = []

    async def execute(self, *, api: str, query=None, session_id=None):
        self.apis.append(api)
        return SimpleNamespace(
            api=api,
            classification="ok",
            envelope_code=0,
            msg="ok",
            business_shape="list",
            http_status=200,
            session=None,
            business=[],
        )


class TestAdapterSampleWarning:
    def test_ranking_and_search_apis_add_sample_warning_only(self, monkeypatch) -> None:
        monkeypatch.setattr(ChanmamaAdapter, "_classify", lambda self, record: "ok")
        monkeypatch.setattr(chanmama_adapter.mapper, "map_rank_period", lambda business: [])
        monkeypatch.setattr(chanmama_adapter.mapper, "map_search_video", lambda business: ([], {}))
        monkeypatch.setattr(chanmama_adapter.mapper, "map_video_search", lambda business: [])
        client = _StubClient()
        adapter = ChanmamaAdapter(client)  # type: ignore[arg-type]

        async def go():
            ranking = await adapter.get_ranking(
                MarketQueryInput(platform="douyin", capability="get_ranking", kind="benchmark_cohort", category_id="cat-1")
            )
            search = await adapter.search_content(
                MarketQueryInput(platform="douyin", capability="search_content", kind="content_search", keyword="护肤")
            )
            resolved = await adapter.resolve_content(
                MarketQueryInput(platform="douyin", capability="resolve_content", kind="content_detail", keyword="https://x")
            )
            return ranking, search, resolved

        ranking, search, resolved = _run(go())
        assert ranking.warnings == ["热门样本参考（非行业全量）"]
        assert search.warnings == ["热门样本参考（非行业全量）"]
        assert resolved.warnings == []
        assert client.apis == ["video_rank_period", "video_library_custom_search_video", "video_search"]


class TestDedupe:
    def test_cross_page_duplicates_dropped_without_new_evidence(self) -> None:
        db = _db()
        policy = _policy()
        q1 = _accept(db, policy, _body(), "k-ded-0001").query_id
        _run_task(db, policy, q1, _FakeAdapter([_ok_result([_content("D1"), _content("D2")], next_cursor="2")]))
        view1 = _view(db, policy, q1)
        assert view1.next_cursor is not None
        q2 = _accept(db, policy, _body(cursor_ref=view1.next_cursor), "k-ded-0002").query_id
        adapter2 = _FakeAdapter([_ok_result([_content("D1"), _content("D2"), _content("D3")], next_cursor=None)])
        _run_task(db, policy, q2, adapter2)
        view2 = _view(db, policy, q2)
        assert [item.content_id for item in view2.items] == ["D3"]
        assert view2.coverage["duplicates_dropped"] == 2
        assert view2.coverage["items"] == 1
        assert view2.next_cursor is None
        # 被剔除的 D1/D2 不落新证据；D1/D2 各只在第 1 页落过一次
        assert db.count("insight_market_evidence", tenant_id=TENANT) == 3
        assert db.count("insight_market_evidence", tenant_id=TENANT, content_id="D1") == 1
        assert db.count("insight_market_evidence", tenant_id=TENANT, content_id="D2") == 1
        assert db.count("insight_market_evidence", tenant_id=TENANT, content_id="D3") == 1
        assert db.count("insight_market_evidence", tenant_id=TENANT, query_id=q2) == 1

    def test_in_page_duplicates_dropped_keeping_first(self) -> None:
        db = _db()
        policy = _policy()
        qid = _accept(db, policy, _body(), "k-ded-0010").query_id
        _run_task(
            db,
            policy,
            qid,
            _FakeAdapter([_ok_result([_content("S1"), _content("S1"), _content("S2")], next_cursor=None)]),
        )
        view = _view(db, policy, qid)
        assert [item.content_id for item in view.items] == ["S1", "S2"]
        assert view.coverage["duplicates_dropped"] == 1
        assert db.count("insight_market_evidence", tenant_id=TENANT) == 2
        assert db.count("insight_market_evidence", tenant_id=TENANT, content_id="S1") == 1


class TestGroups:
    def test_low_follower_high_interaction_group(self) -> None:
        db = _db()
        policy = _policy()
        qid = _accept(db, policy, _body(window=WINDOW), "k-grp-0001").query_id
        pub = datetime(2026, 12, 5, tzinfo=UTC)  # 相对 window_end 2026-12-07 为 2 天 → le3d
        items = [
            _content("G1", followers=2000, published_at=pub, likes="100", comments="10", shares="10"),
            _content("G2", followers=2000, published_at=pub, likes="200", comments="20", shares="20"),
            _content("G3", followers=2000, published_at=pub, likes="300", comments="30", shares="30"),
            _content("G4", followers=2000, published_at=pub, likes="400", comments="40", shares="40"),
            _content("G5", followers=2000, published_at=pub, likes="500", comments="50", shares="50"),
            _content("G6", followers=2000, published_at=pub, likes="600", comments=None, shares="60"),
            _content("U1", followers=None, published_at=pub),
            _content("U2", followers=None, published_at=pub),
            _content("P1", followers=2000, published_at=None),
            _content("P2", followers=2000, published_at=None),
            _content("P3", followers=2000, published_at=None),
            _content("P4", followers=2000, published_at=None),
        ]
        assert len(items) == 12
        _run_task(db, policy, qid, _FakeAdapter([_ok_result(items, next_cursor=None)]))
        coverage = _view(db, policy, qid).coverage
        assert coverage["groups_excluded"] == {"unknown_followers": 2, "unknown_published": 4}
        groups = coverage["groups"]
        assert len(groups) == 1
        group = groups[0]
        assert group["follower_band"] == "1k-5k"
        assert group["age_band"] == "le3d"
        assert group["n"] == 6
        assert group["n_authors"] == 6
        assert group["median"] == {"likes": "350", "comments": "30", "shares": "35"}
        interaction = group["interaction"]
        assert interaction["available"] is True
        assert interaction["formula"] == "(likes+comments+shares)/follower_count"
        assert interaction["components"] == ["likes", "comments", "shares"]
        assert interaction["missing_components"] == ["comments"]
        assert interaction["n_rateable"] == 5
        assert interaction["median_rate"] == "0.18"
        assert interaction["high_threshold_rate"] == "0.24"
        assert group["high_interaction_ids"] == ["G4", "G5"]
        assert any("上四分位" in note and "不代表行业水平" in note for note in group["notes"])

    def test_all_zero_followers_interaction_unavailable(self) -> None:
        db = _db()
        policy = _policy()
        qid = _accept(db, policy, _body(window=WINDOW), "k-grp-0010").query_id
        pub = datetime(2026, 12, 5, tzinfo=UTC)
        items = [_content(f"Z{i}", followers=0, published_at=pub) for i in range(5)]
        _run_task(db, policy, qid, _FakeAdapter([_ok_result(items, next_cursor=None)]))
        coverage = _view(db, policy, qid).coverage
        group = coverage["groups"][0]
        assert group["follower_band"] == "lt1k"
        assert group["n"] == 5
        interaction = group["interaction"]
        assert interaction["available"] is False
        assert interaction["n_rateable"] == 0
        assert "少于 5" in interaction["reason"]
        assert "median_rate" not in interaction
        assert "high_threshold_rate" not in interaction
        assert group["high_interaction_ids"] == []

    def test_missing_followers_excluded_from_groups(self) -> None:
        db = _db()
        policy = _policy()
        qid = _accept(db, policy, _body(window=WINDOW), "k-grp-0011").query_id
        pub = datetime(2026, 12, 5, tzinfo=UTC)
        items = [_content(f"N{i}", followers=None, published_at=pub) for i in range(5)]
        _run_task(db, policy, qid, _FakeAdapter([_ok_result(items, next_cursor=None)]))
        coverage = _view(db, policy, qid).coverage
        assert coverage["groups"] == []
        assert coverage["groups_excluded"] == {"unknown_followers": 5, "unknown_published": 0}

    def test_group_below_five_not_marked_high_interaction(self) -> None:
        db = _db()
        policy = _policy()
        qid = _accept(db, policy, _body(window=WINDOW), "k-grp-0020").query_id
        pub = datetime(2026, 12, 5, tzinfo=UTC)
        items = [
            _content(f"H{i}", followers=2000, published_at=pub, likes=str(100 * (i + 1)))
            for i in range(4)
        ]
        _run_task(db, policy, qid, _FakeAdapter([_ok_result(items, next_cursor=None)]))
        group = _view(db, policy, qid).coverage["groups"][0]
        assert group["n"] == 4
        assert group["interaction"]["available"] is False
        assert group["interaction"]["reason"] == groups_mod.INSUFFICIENT_REASON
        assert "median_rate" not in group["interaction"]
        assert group["high_interaction_ids"] == []

    def test_n_rateable_below_five_unavailable_and_max_groups(self) -> None:
        pub = datetime(2026, 12, 5, tzinfo=UTC)
        items = [
            _content(
                f"Q{i}",
                followers=2000,
                published_at=pub,
                comments=None if i < 2 else "5",
            )
            for i in range(6)
        ]
        out = groups_mod.summarize_groups(items, window_end=date(2026, 12, 7))
        group = out["groups"][0]
        assert group["n"] == 6
        assert group["interaction"]["n_rateable"] == 4
        assert group["interaction"]["missing_components"] == ["comments"]
        assert group["interaction"]["available"] is False
        assert group["high_interaction_ids"] == []
        assert "median_rate" not in group["interaction"]

        # 截断：max_groups=0 → 不给组，但 excluded 仍如实计数
        truncated = groups_mod.summarize_groups(items, window_end=date(2026, 12, 7), max_groups=0)
        assert truncated["groups"] == []
        assert truncated["excluded"] == {"unknown_followers": 0, "unknown_published": 0}


class TestNoOutboundAndPureRead:
    def test_no_provider_outbound_and_get_is_idempotent(self, monkeypatch) -> None:
        outbound: list[str] = []

        async def _forbidden_execute(self, **kwargs):
            outbound.append(str(kwargs.get("api")))
            raise AssertionError("市场查询测试中不得发生供应商外呼")

        monkeypatch.setattr(ChanmamaClient, "execute", _forbidden_execute)
        db = _db()
        policy = _policy()
        q1 = _accept(db, policy, _body(), "k-out-0001").query_id
        _run_task(db, policy, q1, _FakeAdapter([_ok_result([_content("O1")], next_cursor="2")]))

        before = _query_row(db, q1)
        calls_before = db.count("insight_market_call", tenant_id=TENANT)
        evidence_before = db.count("insight_market_evidence", tenant_id=TENANT)
        view1 = _view(db, policy, q1)
        view2 = _view(db, policy, q1)
        after = _query_row(db, q1)
        assert after["revision"] == before["revision"]
        assert db.count("insight_market_call", tenant_id=TENANT) == calls_before
        assert db.count("insight_market_evidence", tenant_id=TENANT) == evidence_before
        assert view1.revision == view2.revision
        assert view1.next_cursor == view2.next_cursor
        assert outbound == []
