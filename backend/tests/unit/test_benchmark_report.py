"""W4 C2：IN-05 ``industry_benchmark`` 接线 + 证据前置校验 + 只解释数字 + 去默认 sufficient。

覆盖（任务卡 C2 验收）：
- 请求模型：缺 ``cohort_ref/quote/target_ids/window`` → 422；21 个 target / 重复 → 422；
  新旧字段混传 → 422；``timezone`` / ``observation_age`` 白名单与缺省；
- 路由（sqlite 真表 + 真仓储 SQL）：cohort 不存在/他人/未完成/证据过期/非 benchmark_cohort
  → 409 ``REPORT_EVIDENCE_MISSING``，**run 数/报告行数/观测行数不变、0 outbound**；
  无自有观测 target → 422 不建 run；样本不足 → 202 + ``insufficient`` 无 run；
  达标偏样本（R4）→ 202 ``partial`` 有 run；``observation_age``（R5）体现在
  ``sample_summary/limitations``；
- worker ``handle_report``：快照外数字 → ``invalid``（conclusion 保持 NULL、不写模型文字、
  run failed + 安全 ``error_code``）；通过 → evidence_status 取快照（忽略模型自报）、
  evidence 由服务端确定性生成；旧类型缺 ``evidence_status`` → ``insufficient``；
- ``ReportView`` 只投影 ``cohort_ref/evidence_refs/sample_summary``，旧类型为默认值。
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from starlette.responses import Response

from sparkrise.common import db as common_db
from sparkrise.common.contracts.errors import (
    ConflictError,
    ErrorCode,
    ReasonCode,
    ValidationError,
)
from sparkrise.modules.insight.api.routes import reports
from sparkrise.modules.insight.application.market.router import MarketDataService
from sparkrise.modules.insight.application.tasks import handle_report
from sparkrise.modules.insight.application.run_executor import execute_insight_report_run
from sparkrise.modules.insight.contracts.market.content import MarketContent
from sparkrise.modules.insight.contracts.market.creator import MarketCreator
from sparkrise.modules.insight.contracts.market.metrics import (
    MarketMetricItem,
    MarketMetrics,
)
from sparkrise.modules.insight.infrastructure.adapters.market.providers.chanmama.client import (
    ChanmamaClient,
)
from tests.unit._sqlite_session import SqliteDB, SqliteSession

TENANT = "t1"
WS = "wsp_1"
LIB = "lib_1"
ACCOUNT = "acc_1"
OTHER_ACTOR = "acc_other"
CALIBER = "chanmama-video-interaction-v1"
COHORT_REF = "mkt_0123456789abcdef01234567"
TARGET = "own_video_001"
WIN_START = date(2026, 12, 1)
WIN_END = date(2026, 12, 7)
NOW = datetime(2026, 12, 12, 0, 0, tzinfo=UTC)
QUOTE = {
    "quote_id": "insight.industry_benchmark",
    "action": "insight.industry_benchmark",
    "cost_points": 0,
}
TABLES = (
    "insight_metric_observation",
    "insight_market_query",
    "insight_market_call",
    "insight_market_evidence",
    "insight_report",
    "insight_workflow_run",
    "insight_workflow_attempt",
    "insight_workflow_event",
    "insight_outbox_event",
)


# ---------------------------------------------------------------------------
# 夹具 / 造数据
# ---------------------------------------------------------------------------


def _db() -> SqliteDB:
    return SqliteDB(TABLES)


def _run(coro):
    return asyncio.run(coro)


def _patch_session(monkeypatch: pytest.MonkeyPatch, db: SqliteDB) -> None:
    monkeypatch.setattr(
        common_db, "session_scope", lambda _engine: db.session_factory()()
    )


class _OutboundGuard:
    """断言 0 外呼：真客户端/受理入口被调用即失败。"""

    def __init__(self) -> None:
        self.client_calls = 0
        self.accept_calls = 0

    def patch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        guard = self

        async def _no_client(*_a, **_k):
            guard.client_calls += 1
            raise AssertionError("industry_benchmark 不得外呼供应商")

        async def _no_accept(*_a, **_k):
            guard.accept_calls += 1
            raise AssertionError("industry_benchmark 不得调用 MarketDataService.accept")

        monkeypatch.setattr(ChanmamaClient, "execute", _no_client)
        monkeypatch.setattr(MarketDataService, "accept", _no_accept)


def _request(*caps: str) -> SimpleNamespace:
    scope = SimpleNamespace(tenant_id=TENANT, workspace_id=WS, library_id=LIB)
    actor = SimpleNamespace(
        actor_id=ACCOUNT, scope=scope, capabilities=tuple(caps or ("data_view_export", "plan_manage"))
    )
    return SimpleNamespace(
        state=SimpleNamespace(auth=SimpleNamespace(actor=actor)),
        app=SimpleNamespace(
            state=SimpleNamespace(
                sr=SimpleNamespace(engine=object(), settings=None, ports=None)
            )
        ),
        headers={},
    )


def _observe(
    db: SqliteDB,
    content_id: str,
    *,
    likes=10,
    comments=2,
    shares=2,
    obs_id: str | None = None,
    metric_date: str = "2026-12-05",
    data_source: str = "manual_csv",
) -> None:
    db.seed(
        "insight_metric_observation",
        observation_id=obs_id or f"obs_{content_id}",
        tenant_id=TENANT,
        workspace_id=WS,
        library_id=LIB,
        content_id=content_id,
        platform="douyin",
        platform_account_ref="acc_platform_1",
        data_source=data_source,
        metric_date=metric_date,
        window_start=datetime(2026, 12, 1, 0, 0, 0),
        window_end=datetime(2026, 12, 7, 23, 59, 59),
        caliber_version=CALIBER,
        source_batch_id="imp_1",
        counts=json.dumps({"likes": likes, "comments": comments, "shares": shares}),
        source_row_hash=b"\x01" * 32,
        public_metrics="{}",
        created_at=NOW,
        updated_at=NOW,
        revision=1,
        source_batch_type="import",
        observed_at=NOW,
        caliber_snapshot="{}",
        business_node_id=LIB,
        scope_snapshot="{}",
    )


def _make_content(
    index: int,
    *,
    likes="5",
    comments="1",
    shares="1",
    limitations=None,
    published_at: datetime | None = None,
) -> MarketContent:
    return MarketContent(
        platform="douyin",
        provider="chanmama",
        provider_version="chanmama-skill-v1.3",
        content_id=f"700000000000000{index:04d}",
        title=f"样本 {index}",
        creator=MarketCreator(
            creator_id=f"creator_{index}",
            display_name=f"作者{index}",
            follower_count=1000 + index,
        ),
        published_at=published_at or datetime(2026, 12, 5, 0, 0, tzinfo=UTC),
        metrics=MarketMetrics(
            likes=_metric(likes),
            comments=_metric(comments),
            shares=_metric(shares),
        ),
        limitations=list(limitations or []),
    )


def _metric(raw: str | None) -> MarketMetricItem | None:
    if raw is None:
        return None
    return MarketMetricItem(value=raw, caliber_version=CALIBER)


def _seed_query(
    db: SqliteDB,
    *,
    query_id: str = COHORT_REF,
    status: str = "succeeded",
    kind: str = "benchmark_cohort",
    purpose: str = "benchmark",
    capability: str = "get_ranking",
    actor: str = ACCOUNT,
    workspace: str = WS,
    library: str = LIB,
    node: str = LIB,
    items: list[MarketContent] | None = None,
    as_of: datetime | None = None,
) -> None:
    db.seed(
        "insight_market_query",
        tenant_id=TENANT,
        workspace_id=workspace,
        library_id=library,
        business_node_id=node,
        query_id=query_id,
        command_id="idem-mkt-1",
        actor_account_id=actor,
        purpose=purpose,
        platform="douyin",
        provider="chanmama",
        capability=capability,
        kind=kind,
        request_hash=b"\x02" * 32,
        params_snapshot="{}",
        provider_version="",
        status=status,
        attempt=1,
        quote_ref="{}",
        result_items=(
            json.dumps([item.model_dump(mode="json") for item in items])
            if items is not None
            else None
        ),
        as_of=as_of,
        expires_at=None,
        created_at=NOW,
        updated_at=NOW,
        revision=1,
    )


def _seed_evidence(
    db: SqliteDB,
    *,
    evidence_id: str = "mev_1",
    query_id: str = COHORT_REF,
    expires_at: datetime | None = None,
    workspace: str = WS,
) -> None:
    db.seed(
        "insight_market_evidence",
        tenant_id=TENANT,
        workspace_id=workspace,
        library_id=LIB,
        business_node_id=LIB,
        evidence_id=evidence_id,
        query_id=query_id,
        call_id=None,
        platform="douyin",
        provider="chanmama",
        content_id="7000000000000000001",
        content_type="video",
        metrics="{}",
        observed_at=NOW,
        window_start=datetime(2026, 12, 1, 0, 0, 0),
        window_end=datetime(2026, 12, 7, 23, 59, 59),
        caliber_version=CALIBER,
        provider_version="",
        license_version="",
        expires_at=expires_at or datetime(2030, 1, 1, tzinfo=UTC),
        created_at=NOW,
        updated_at=NOW,
        revision=1,
    )


def _ready_cohort(db: SqliteDB, items: list[MarketContent] | None = None, **query_kw) -> None:
    items = items if items is not None else [_make_content(i) for i in range(4)]
    _seed_query(db, items=items, **query_kw)
    _seed_evidence(db)
    _observe(db, TARGET)


def _body(**over) -> reports.ReportRequest:
    base = dict(
        report_type="industry_benchmark",
        target_ids=[TARGET],
        window_start=WIN_START,
        window_end=WIN_END,
        caliber_version=CALIBER,
        cohort_ref=COHORT_REF,
        quote=dict(QUOTE),
        command_id="cmd-1",
    )
    base.update(over)
    return reports.ReportRequest(**base)


def _post(body: reports.ReportRequest, request: SimpleNamespace | None = None) -> tuple[reports.ReportCreatedView, Response]:
    response = Response()
    out = _run(
        reports.create_report_request(
            body, request or _request(), response, idempotency_key=None
        )
    )
    return out, response


# ---------------------------------------------------------------------------
# 1. 请求模型校验
# ---------------------------------------------------------------------------


class TestReportRequestValidation:
    @pytest.mark.parametrize(
        "drop",
        ["target_ids", "window_start", "window_end", "caliber_version", "quote", "cohort_ref"],
    )
    def test_missing_benchmark_field_rejected(self, drop: str) -> None:
        raw = _body().model_dump()
        raw.pop(drop)
        with pytest.raises(Exception):
            reports.ReportRequest(**raw)

    def test_target_ids_rejects_21_and_duplicates(self) -> None:
        with pytest.raises(Exception):
            _body(target_ids=[f"c{i}" for i in range(21)])
        with pytest.raises(Exception):
            _body(target_ids=[TARGET, TARGET])
        with pytest.raises(Exception):
            _body(target_ids=[])

    def test_mixing_old_fields_into_benchmark_rejected(self) -> None:
        for extra in (
            {"target_id": TARGET},
            {"date_from": WIN_START},
            {"date_to": WIN_END},
        ):
            with pytest.raises(Exception):
                _body(**extra)

    def test_old_type_rejects_benchmark_only_fields(self) -> None:
        base = dict(
            report_type="content_performance",
            target_id=TARGET,
            date_from=WIN_START,
            date_to=WIN_END,
        )
        for extra in (
            {"target_ids": [TARGET]},
            {"window_start": WIN_START},
            {"window_end": WIN_END},
            {"quote": dict(QUOTE)},
            {"cohort_ref": COHORT_REF},
            {"timezone": "UTC"},
            {"observation_age": "le3d"},
        ):
            with pytest.raises(Exception):
                reports.ReportRequest(**{**base, **extra})

    def test_old_type_defaults_still_work(self) -> None:
        body = reports.ReportRequest(
            report_type="content_performance",
            target_id=TARGET,
            date_from=WIN_START,
            date_to=WIN_END,
        )
        assert body.target_id == TARGET
        assert body.date_from == WIN_START

    def test_timezone_and_observation_age_defaults_and_whitelist(self) -> None:
        body = _body()
        assert body.timezone == "Asia/Shanghai"
        assert body.observation_age == "all"
        assert _body(timezone="UTC", observation_age="le3d").timezone == "UTC"
        for age in ("all", "le3d", "4-7d", "8-14d", "15-30d", "gt30d"):
            assert _body(observation_age=age).observation_age == age
        with pytest.raises(Exception):
            _body(timezone="America/New_York")
        with pytest.raises(Exception):
            _body(observation_age="le2d")

    def test_window_order_rejected(self) -> None:
        with pytest.raises(Exception):
            _body(window_start=WIN_END, window_end=WIN_START)


# ---------------------------------------------------------------------------
# 2. 证据前置校验（409 / 422 不建 run、不写表、0 外呼）
# ---------------------------------------------------------------------------


class TestEvidenceGate:
    def _call(self, monkeypatch, db, body=None):
        _patch_session(monkeypatch, db)
        guard = _OutboundGuard()
        guard.patch(monkeypatch)
        report_before = db.count("insight_report")
        run_before = db.count("insight_workflow_run")
        obs_before = db.count("insight_metric_observation")
        with pytest.raises(ConflictError) as err:
            _post(body or _body(), _request())
        assert err.value.code == ErrorCode.CONFLICT and err.value.http_status == 409
        assert err.value.data.reason is ReasonCode.REPORT_EVIDENCE_MISSING
        assert db.count("insight_report") == report_before
        assert db.count("insight_workflow_run") == run_before
        assert db.count("insight_metric_observation") == obs_before
        assert db.count("insight_outbox_event") == 0
        assert guard.client_calls == 0 and guard.accept_calls == 0
        return err.value

    def test_missing_cohort_409(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _observe(db, TARGET)
        self._call(monkeypatch, db)

    def test_other_actor_or_workspace_409(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for kw in (
            {"actor": OTHER_ACTOR},
            {"workspace": "wsp_other"},
            {"library": "lib_other"},
            {"node": "node_other"},
        ):
            db = _db()
            _ready_cohort(db, **kw)
            self._call(monkeypatch, db)

    def test_unfinished_query_409(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for status in ("accepted", "running", "failed", "awaiting_confirmation", "expired"):
            db = _db()
            _ready_cohort(db, status=status)
            self._call(monkeypatch, db)

    def test_not_benchmark_cohort_or_wrong_purpose_409(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for kw in (
            {"kind": "content_search", "capability": "search_content"},
            {"purpose": "discovery"},
        ):
            db = _db()
            _ready_cohort(db, **kw)
            self._call(monkeypatch, db)

    def test_expired_or_missing_evidence_409(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _seed_query(db, items=[_make_content(i) for i in range(4)])
        _seed_evidence(db, expires_at=datetime(2020, 1, 1, tzinfo=UTC))
        _observe(db, TARGET)
        self._call(monkeypatch, db)

        db2 = _db()
        _seed_query(db2, items=[_make_content(i) for i in range(4)])
        _observe(db2, TARGET)
        self._call(monkeypatch, db2)

    def test_empty_items_409(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _ready_cohort(db, items=[])
        self._call(monkeypatch, db)

    def test_bad_quote_422_no_run(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _ready_cohort(db)
        _patch_session(monkeypatch, db)
        body = _body(quote={"quote_id": "q1", "cost_points": 100})
        with pytest.raises(ValidationError) as err:
            _post(body, _request())
        assert err.value.http_status == 422
        assert err.value.data.reason is ReasonCode.VALIDATION_FAILED
        assert db.count("insight_report") == 0
        assert db.count("insight_workflow_run") == 0

    def test_target_without_own_observation_422_no_run(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _ready_cohort(db)
        _patch_session(monkeypatch, db)
        _observe(db, "other_video")
        obs_before = db.count("insight_metric_observation")
        body = _body(target_ids=[TARGET, "no_obs_video"])
        with pytest.raises(ValidationError) as err:
            _post(body, _request())
        assert err.value.http_status == 422
        assert err.value.data.reason is ReasonCode.VALIDATION_FAILED
        assert db.count("insight_report") == 0
        assert db.count("insight_workflow_run") == 0
        assert db.count("insight_metric_observation") == obs_before


# ---------------------------------------------------------------------------
# 3. 状态分流：insufficient（无 run）/ partial 偏样本（有 run）/ R5
# ---------------------------------------------------------------------------


class TestBenchmarkFlow:
    def test_insufficient_sample_creates_report_without_run(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        _ready_cohort(db, items=[_make_content(i) for i in range(4)])
        _patch_session(monkeypatch, db)
        guard = _OutboundGuard()
        guard.patch(monkeypatch)
        obs_before = db.count("insight_metric_observation")

        view, response = _post(_body(), _request())
        assert response.status_code == 202
        assert view.status == "insufficient"
        assert view.evidence_status == "insufficient"
        assert view.run_id is None and view.status_url is None
        assert "样本不足" in view.note
        assert db.count("insight_workflow_run") == 0
        assert db.count("insight_outbox_event") == 0
        assert db.count("insight_metric_observation") == obs_before
        row = db.fetch("insight_report", report_id=view.report_id)
        assert row is not None
        assert row["report_type"] == "industry_benchmark"
        assert row["evidence_status"] == "insufficient"
        assert row["conclusion"] is None
        assert row["workflow_run_id"] is None
        snapshot = json.loads(row["data_snapshot"])
        assert snapshot["kind"] == "industry_benchmark" and snapshot["schema_version"] == 32
        assert snapshot["status"] == "insufficient"
        detail = json.loads(row["detail"])
        assert detail["cohort_ref"] == COHORT_REF
        assert detail["sample_summary"]["n_works"] == 4
        assert detail["evidence_refs"][0]["evidence_id"] == "mev_1"
        assert guard.client_calls == 0 and guard.accept_calls == 0

    def test_biased_sufficient_sample_capped_to_partial_with_run(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        items = [_make_content(i) for i in range(30)]
        _ready_cohort(db, items=items, capability="get_ranking")
        _patch_session(monkeypatch, db)
        obs_before = db.count("insight_metric_observation")

        view, response = _post(_body(), _request())
        assert response.status_code == 202
        assert view.evidence_status == "partial"  # R4：偏样本封顶 partial
        assert view.run_id is not None and view.status_url is not None
        assert db.count("insight_workflow_run") == 1
        assert db.count("insight_metric_observation") == obs_before
        row = db.fetch("insight_report", report_id=view.report_id)
        assert row["evidence_status"] == "partial"
        assert row["workflow_run_id"] == view.run_id
        snapshot = json.loads(row["data_snapshot"])
        assert snapshot["status"] == "partial"
        assert snapshot["sample"]["sample_bias"] is True
        assert snapshot["sample"]["source_label"] == "热门样本参考（非行业全量）"
        run = db.fetch("insight_workflow_run", run_id=view.run_id)
        assert run is not None and run["run_type"] == "insight_report"

    def test_observation_age_default_and_explicit(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for age, expected_text in ((None, "样本观察时长分档"), ("le3d", "观察时长分档 le3d")):
            db = _db()
            _ready_cohort(db, items=[_make_content(i) for i in range(4)])
            _patch_session(monkeypatch, db)
            body = _body() if age is None else _body(observation_age=age)
            view, _ = _post(body, _request())
            row = db.fetch("insight_report", report_id=view.report_id)
            snapshot = json.loads(row["data_snapshot"])
            detail = json.loads(row["detail"])
            assert snapshot["sample"]["observation_age"] == (age or "all")
            assert detail["sample_summary"]["observation_age"] == (age or "all")
            joined = " ".join(detail["sample_summary"]["limitations"])
            assert expected_text in joined
            # R5：分档只是标签，不改变取数窗口
            assert snapshot["window"] == {
                "start": "2026-12-01",
                "end": "2026-12-07",
                "timezone": "Asia/Shanghai",
            }


class TestReportIdempotencyReplay:
    """P1-1：同一 command_id/Idempotency-Key 重放不新建报告行 / 孤儿 run。"""

    def test_sufficient_or_partial_replay_reuses_report_and_run(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        items = [_make_content(i) for i in range(30)]
        _ready_cohort(db, items=items, capability="get_ranking")
        _patch_session(monkeypatch, db)

        first, resp1 = _post(_body(), _request())
        assert resp1.status_code == 202
        assert first.evidence_status == "partial" and first.run_id is not None
        assert db.count("insight_report") == 1
        assert db.count("insight_workflow_run") == 1

        second, resp2 = _post(_body(), _request())
        assert resp2.status_code == 202
        assert second.report_id == first.report_id
        assert second.run_id == first.run_id
        assert second.evidence_status == first.evidence_status
        assert second.data_hash == first.data_hash
        assert db.count("insight_report") == 1
        assert db.count("insight_workflow_run") == 1
        row = db.fetch("insight_report", report_id=first.report_id)
        assert row is not None and row["workflow_run_id"] == first.run_id

    def test_legacy_report_replay_reuses_report_and_run(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        _patch_session(monkeypatch, db)
        body = reports.ReportRequest(
            report_type="content_performance",
            target_id=TARGET,
            date_from=WIN_START,
            date_to=WIN_END,
            command_id="cmd-legacy-1",
        )

        first, resp1 = _post(body, _request())
        assert resp1.status_code == 202 and first.run_id is not None
        assert first.evidence_status == "insufficient"
        second, resp2 = _post(body, _request())
        assert resp2.status_code == 202
        assert second.report_id == first.report_id
        assert second.run_id == first.run_id
        assert second.data_hash == first.data_hash
        assert second.evidence_status == "insufficient"
        assert db.count("insight_report") == 1
        assert db.count("insight_workflow_run") == 1

    def test_insufficient_replay_returns_same_report_without_new_row(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        _ready_cohort(db, items=[_make_content(i) for i in range(4)])
        _patch_session(monkeypatch, db)

        first, resp1 = _post(_body(), _request())
        assert resp1.status_code == 202
        assert first.status == "insufficient" and first.run_id is None
        assert db.count("insight_report") == 1
        assert db.count("insight_workflow_run") == 0

        second, resp2 = _post(_body(), _request())
        assert resp2.status_code == 202
        assert second.report_id == first.report_id
        assert second.status == "insufficient"
        assert second.evidence_status == "insufficient"
        assert second.data_hash == first.data_hash
        assert second.note == first.note
        assert db.count("insight_report") == 1
        assert db.count("insight_workflow_run") == 0


# ---------------------------------------------------------------------------
# 4. ReportView 投影
# ---------------------------------------------------------------------------


class TestReportViewProjection:
    def test_benchmark_report_projects_three_fields(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        _ready_cohort(db, items=[_make_content(i) for i in range(4)])
        _patch_session(monkeypatch, db)
        created, _ = _post(_body(), _request())

        view = _run(reports.get_report(created.report_id, _request("data_view_export")))
        assert view.cohort_ref == COHORT_REF
        assert view.evidence_refs and view.evidence_refs[0]["evidence_id"] == "mev_1"
        assert view.sample_summary is not None
        assert view.sample_summary["n_works"] == 4
        assert "limitations" in view.sample_summary
        assert not hasattr(view, "detail")

    def test_old_report_fields_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        db = _db()
        _patch_session(monkeypatch, db)
        db.seed(
            "insight_report",
            tenant_id=TENANT,
            workspace_id=WS,
            report_id="rpt_old",
            library_id=LIB,
            report_type="content_performance",
            target_id=TARGET,
            conclusion="旧报告结论",
            evidence="[]",
            detail="{}",
            created_at=NOW,
            updated_at=NOW,
            revision=1,
            model_version_id=None,
            model_snapshot="{}",
            data_snapshot="{}",
            data_hash=b"\x03" * 32,
            prompt_version_id=None,
            workflow_version_id=None,
            result_schema_version="v1",
            evidence_status="sufficient",
            workflow_run_id=None,
            last_run_version=1,
            business_node_id=LIB,
        )
        view = _run(reports.get_report("rpt_old", _request("data_view_export")))
        assert view.conclusion == "旧报告结论"
        assert view.cohort_ref is None
        assert view.evidence_refs == []
        assert view.sample_summary is None


# ---------------------------------------------------------------------------
# 5. worker handle_report：只解释数字 / 去默认 sufficient
# ---------------------------------------------------------------------------


def _envelope(payload: dict) -> SimpleNamespace:
    return SimpleNamespace(
        scope=SimpleNamespace(tenant_id=TENANT, workspace_id=WS, library_id=LIB),
        payload=payload,
    )


class TestHandleReport:
    def _partial_report(self, monkeypatch: pytest.MonkeyPatch):
        db = _db()
        items = [_make_content(i) for i in range(30)]
        _ready_cohort(db, items=items, capability="get_ranking")
        _patch_session(monkeypatch, db)
        created, _ = _post(_body(), _request())
        return db, created

    def test_fabricated_number_marks_invalid_without_model_text(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db, created = self._partial_report(monkeypatch)
        session = SqliteSession(db.conn)
        out = _run(
            handle_report(
                session,
                _envelope(
                    {
                        "report_id": created.report_id,
                        "result": {
                            "conclusion": "你的点赞比样本中位数提升 999%，行业排名第一",
                            "evidence": [{"metric": "likes", "value": "999"}],
                            "evidence_status": "sufficient",
                        },
                    }
                ),
            )
        )
        assert out["status"] == "invalid"
        assert out["error_code"] == "REPORT_NUMERIC_MISMATCH"
        row = db.fetch("insight_report", report_id=created.report_id)
        assert row["evidence_status"] == "invalid"
        assert row["conclusion"] is None
        assert "999" not in str(row["conclusion"]) and json.loads(row["evidence"]) == []
        assert row["revision"] == 2

    def test_valid_output_uses_snapshot_status_and_deterministic_evidence(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db, created = self._partial_report(monkeypatch)
        session = SqliteSession(db.conn)
        out = _run(
            handle_report(
                session,
                _envelope(
                    {
                        "report_id": created.report_id,
                        "result": {
                            "conclusion": "点赞样本中位数 5，你的作品 10，相对差 +100%",
                            "evidence": [
                                {"metric": "likes", "value": "5", "comparison": "模型自写"}
                            ],
                            "evidence_status": "sufficient",
                        },
                    }
                ),
            )
        )
        assert out["status"] == "completed"
        row = db.fetch("insight_report", report_id=created.report_id)
        assert row["conclusion"].startswith("点赞样本中位数")
        # 忽略模型自报状态：取快照 status（偏样本 → partial）
        assert row["evidence_status"] == "partial"
        evidence = json.loads(row["evidence"])
        assert [e["metric"] for e in evidence] == ["likes", "comments", "shares", "sample"]
        assert evidence[0]["median"] == "5" and evidence[0]["rel_change"] == "1"
        assert evidence[-1]["sample_bias"] is True
        assert "模型自写" not in json.dumps(evidence, ensure_ascii=False)

    def test_old_report_missing_status_lands_insufficient(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db()
        db.seed(
            "insight_report",
            tenant_id=TENANT,
            workspace_id=WS,
            report_id="rpt_old",
            library_id=LIB,
            report_type="content_performance",
            target_id=TARGET,
            conclusion=None,
            evidence="[]",
            detail="{}",
            created_at=NOW,
            updated_at=NOW,
            revision=1,
            model_version_id=None,
            model_snapshot="{}",
            data_snapshot="{}",
            data_hash=b"\x04" * 32,
            prompt_version_id=None,
            workflow_version_id=None,
            result_schema_version="v1",
            evidence_status="insufficient",
            workflow_run_id=None,
            last_run_version=1,
            business_node_id=LIB,
        )
        session = SqliteSession(db.conn)
        out = _run(
            handle_report(
                session,
                _envelope(
                    {
                        "report_id": "rpt_old",
                        "result": {"conclusion": "本周播放量 18000，主要来自 12/09 那条"},
                    }
                ),
            )
        )
        assert out["status"] == "completed"
        row = db.fetch("insight_report", report_id="rpt_old")
        assert row["evidence_status"] == "insufficient"  # 不是 sufficient
        assert row["conclusion"].startswith("本周播放量")

    def test_invalid_run_fails_with_safe_error_code(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db, created = self._partial_report(monkeypatch)
        run = db.fetch("insight_workflow_run", run_id=created.run_id)
        db.conn.execute(
            "UPDATE insight_workflow_run SET status='running', lease_epoch=1 WHERE run_id=?",
            (created.run_id,),
        )
        db.conn.commit()

        class _Port:
            def __call__(self, **_kwargs):
                async def _result():
                    return {
                        "conclusion": "领先同行 888%",
                        "evidence": [],
                        "evidence_status": "sufficient",
                    }

                return _result()

        monkeypatch.setattr(
            "sparkrise.modules.insight.application.tasks.get_port", lambda _cap: _Port()
        )
        session = SqliteSession(db.conn)
        out = _run(
            execute_insight_report_run(
                session,
                run,
                _envelope({}),
                lease={"lease_epoch": 1},
            )
        )
        assert out["run_status"] == "failed"
        run_after = db.fetch("insight_workflow_run", run_id=created.run_id)
        assert run_after["status"] == "failed"
        assert run_after["error_code"] == "REPORT_NUMERIC_MISMATCH"
        row = db.fetch("insight_report", report_id=created.report_id)
        assert row["evidence_status"] == "invalid"
        assert row["conclusion"] is None


class TestMarkInvalidCAS:
    def test_stale_revision_or_filled_conclusion_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sparkrise.modules.insight.infrastructure.persistence.repositories import (
            ReportRepository,
        )

        db = _db()
        db.seed(
            "insight_report",
            tenant_id=TENANT,
            workspace_id=WS,
            report_id="rpt_1",
            library_id=LIB,
            report_type="industry_benchmark",
            target_id=TARGET,
            conclusion=None,
            evidence="[]",
            detail="{}",
            created_at=NOW,
            updated_at=NOW,
            revision=1,
            model_version_id=None,
            model_snapshot="{}",
            data_snapshot="{}",
            data_hash=b"\x05" * 32,
            prompt_version_id=None,
            workflow_version_id=None,
            result_schema_version="v1",
            evidence_status="partial",
            workflow_run_id=None,
            last_run_version=1,
            business_node_id=LIB,
        )
        repo = ReportRepository()
        session = SqliteSession(db.conn)
        with pytest.raises(ConflictError):
            _run(
                repo.mark_invalid(
                    session,
                    tenant_id=TENANT,
                    report_id="rpt_1",
                    expected_revision=99,
                    expected_run_version=1,
                    reason_code="REPORT_NUMERIC_MISMATCH",
                )
            )
        _run(
            repo.mark_invalid(
                session,
                tenant_id=TENANT,
                report_id="rpt_1",
                expected_revision=1,
                expected_run_version=1,
                reason_code="REPORT_NUMERIC_MISMATCH",
            )
        )
        row = db.fetch("insight_report", report_id="rpt_1")
        assert row["evidence_status"] == "invalid" and row["conclusion"] is None
        # conclusion 已非空 → mark_invalid 被拒（与 complete 同构，不覆盖已回填报告）
        db.conn.execute(
            "UPDATE insight_report SET conclusion='已回填' WHERE report_id='rpt_1'"
        )
        db.conn.commit()
        with pytest.raises(ConflictError):
            _run(
                repo.mark_invalid(
                    session,
                    tenant_id=TENANT,
                    report_id="rpt_1",
                    expected_revision=2,
                    expected_run_version=1,
                    reason_code="REPORT_NUMERIC_MISMATCH",
                )
            )
