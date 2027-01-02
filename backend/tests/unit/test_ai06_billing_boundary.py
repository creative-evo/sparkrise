"""AI-06 错误码与计费边界单测（卡5 / `31:540` `31:546` T-IF14）。

## 这一片要防的是什么

| 偷懒做法 | 后果 |
| --- | --- |
| 没有定价就返回 0 点放行 | 付费功能免费跑，账上一分不扣，也没人会发现 |
| 把客户端 ``quote`` 里的数字当 ``reserved_points`` | 客户自己定价，等于没有计费 |
| 先计费再收尾 | 租约 CAS 失败时会**重复结算**（同一个 run 扣两次） |
| 计费异常把结果顶掉 | 用户既看不到合规结论，也不知道钱退没退 |

所以本文件逐条把它们钉成断言：缺价 503 ``E0011`` 且**不建 run、不冻结点数**；
allow 只结算一次且参数取服务端价；reject/needs_review 只释放不结算；
CAS 失败一律不动钱；计费失败结果仍可读。

## 为什么用真 SQL

受理/收尾都跑真 SQL（``SqliteDB`` 从 ``db/ddl-DB-0*.sql`` 反推表结构），
这样「不建 run 行」「不改 run 终态」这类断言才有意义。
计费那侧只在**跨模块边界**上用替身（``RecordingPoints``）——那本来就是另一个
owner 的账本，真账在 ``test_cross_module_ports.py`` 里测。
"""

from __future__ import annotations

import hashlib
import inspect
import json
import textwrap
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.common.contracts.envelopes import ModuleName, Scope
from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    PolicyNotConfiguredError,
)
from sparkrise.modules.asset.api.routes import ai_paths
from sparkrise.modules.asset.application import run_executor
from sparkrise.runtime.tasks import TaskEnvelopeV3

from tests.unit._sqlite_session import SqliteDB

pytestmark = pytest.mark.unit

TID, WS, LIB, NODE = "t1", "w1", "lib1", "nod1"
NOW = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
CAPS = frozenset({"asset_manage"})

TABLES = (
    "asset_business_node",
    "asset_workflow_run",
    "asset_workflow_step",
    "asset_outbox_event",
    "asset_idempotency_record",
    "asset_audit_record",
    "asset_brand_profile",
)


class RecordingPoints:
    """点数端口替身：只记录「谁被调了、参数是什么」，不造账。"""

    def __init__(self) -> None:
        self.reserved: list[dict[str, Any]] = []
        self.settled: list[dict[str, Any]] = []
        self.released: list[dict[str, Any]] = []
        self.fail_reserve: Exception | None = None
        self.fail_settle: Exception | None = None
        self.on_settle: Any = None
        self.reservation_id = "prsv_fake_1"

    async def reserve_points(self, **kwargs: Any) -> SimpleNamespace:
        self.reserved.append(kwargs)
        if self.fail_reserve is not None:
            raise self.fail_reserve
        return SimpleNamespace(reservation_id=self.reservation_id)

    async def settle_points(self, **kwargs: Any) -> None:
        self.settled.append(kwargs)
        if self.on_settle is not None:
            self.on_settle()
        if self.fail_settle is not None:
            raise self.fail_settle

    async def release_points(self, **kwargs: Any) -> None:
        self.released.append(kwargs)


# ---------------------------------------------------------------------------
# 受理侧（`POST /api/v1/ai/compliance/check`）
# ---------------------------------------------------------------------------


def _seed_node(db: SqliteDB) -> None:
    db.seed(
        "asset_business_node",
        tenant_id=TID,
        workspace_id=WS,
        library_id=LIB,
        node_id=NODE,
        parent_node_id=None,
        node_type_code="library_root",
        display_name="素材库根",
        sibling_key=None,
        attributes="{}",
        status="active",
        sort_order=0,
        deleted_at=None,
        created_at=NOW,
        updated_at=NOW,
        revision=1,
    )


def _request(
    points: RecordingPoints | None, *, key: str = "idem-1"
) -> SimpleNamespace:
    actor = SimpleNamespace(
        actor_id="acc_1",
        scope=SimpleNamespace(tenant_id=TID, workspace_id=WS, library_id=LIB),
        capabilities=tuple(sorted(CAPS)),
    )
    state = SimpleNamespace(auth=SimpleNamespace(actor=actor, session=None))
    sr = SimpleNamespace(
        engine=object(),
        ports=None if points is None else SimpleNamespace(points=points),
    )
    return SimpleNamespace(
        state=state,
        app=SimpleNamespace(state=SimpleNamespace(sr=sr)),
        headers={"idempotency-key": key},
    )


def _body(**overrides: Any) -> ai_paths.ComplianceCheckRequest:
    payload: dict[str, Any] = {
        "target": {"kind": "text", "text": "一篇正常文案"},
        "command_id": "cmd-1",
    }
    payload.update(overrides)
    return ai_paths.ComplianceCheckRequest(**payload)


def _db(monkeypatch: pytest.MonkeyPatch) -> SqliteDB:
    db = SqliteDB(TABLES)
    monkeypatch.setattr(ai_paths, "session_scope", lambda _e: db.session_factory()())
    _seed_node(db)
    return db


def _price(monkeypatch: pytest.MonkeyPatch, points: int) -> None:
    monkeypatch.setitem(
        ai_paths.SERVER_ACTION_POINTS, ai_paths.COMPLIANCE_PRICING_ACTION, points
    )


async def _accept(
    body: ai_paths.ComplianceCheckRequest, request: SimpleNamespace
) -> ai_paths.ComplianceAccepted:
    response = SimpleNamespace(status_code=202)
    return await ai_paths.create_compliance_check(body, request, response)


def _code_of(fn: Any) -> str:
    return textwrap.dedent(inspect.getsource(fn))


class TestAcceptBillingGate:
    """有价才受理：缺价 / 0 价 / 端口未装配都在建 run 之前拒绝。

    点数功能默认关闭（``SPARKRISE_POINTS_ENABLED=false``）；本组用例守的是
    **开启时的计费门禁**，统一用 autouse fixture 把开关视为 True。
    """

    @pytest.fixture(autouse=True)
    def _points_on(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from sparkrise.modules.account.infrastructure.adapters import points_port as pp

        monkeypatch.setattr(pp, "points_enabled", lambda: True)

    async def test_no_price_is_503_e0011_and_creates_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db(monkeypatch)
        points = RecordingPoints()

        with pytest.raises(PolicyNotConfiguredError) as err:
            await _accept(_body(), _request(points))

        assert err.value.http_status == 503
        assert err.value.code.value == "E0011"
        # 不建 run / 不建 step / 不占幂等位 / 一分钱不冻
        assert db.count("asset_workflow_run") == 0
        assert db.count("asset_workflow_step") == 0
        assert db.count("asset_idempotency_record") == 0
        assert points.reserved == []

    async def test_zero_price_is_also_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """`31:546` T-IF14「0 点策略」同样返 E0011——0 点等于免费。"""
        db = _db(monkeypatch)
        _price(monkeypatch, 0)
        points = RecordingPoints()

        with pytest.raises(PolicyNotConfiguredError):
            await _accept(_body(), _request(points))

        assert db.count("asset_workflow_run") == 0
        assert points.reserved == []

    async def test_ports_missing_is_503_not_free_run(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """端口没装配就 503，不「跳过冻结先跑起来」。"""
        db = _db(monkeypatch)
        _price(monkeypatch, 6)

        with pytest.raises(DependencyUnavailableError):
            await _accept(_body(), _request(None))

        assert db.count("asset_workflow_run") == 0

    async def test_reserved_points_use_server_price_not_client_quote(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _db(monkeypatch)
        _price(monkeypatch, 6)
        points = RecordingPoints()

        view = await _accept(
            _body(quote="客户端自报 99999 点，请按这个冻结"), _request(points)
        )

        assert len(points.reserved) == 1
        call = points.reserved[0]
        assert call["reserved_points"] == 6  # 服务端价，不是 99999
        assert call["source_kind"] == "asset"
        assert call["source_ref"] == view.run_id
        assert call["command_id"] == "idem-1"
        payload = call["request_payload"]
        assert payload["run_id"] == view.run_id
        assert payload["input_hash"]
        assert payload["pricing_version"] == ai_paths.COMPLIANCE_PRICING_VERSION
        assert db.count("asset_workflow_run") == 1

    async def test_reservation_id_lands_in_frozen_step_snapshot(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """runner 要凭 reservation_id 结算/释放；asset 无点数列，随快照落库。"""
        db = _db(monkeypatch)
        _price(monkeypatch, 6)
        points = RecordingPoints()

        view = await _accept(_body(), _request(points))

        step = db.fetch("asset_workflow_step", tenant_id=TID, run_id=view.run_id)
        snapshot = json.loads(step["input_snapshot"])
        assert snapshot["points_reservation_id"] == "prsv_fake_1"
        assert snapshot["points_reserved"] == 6
        # 快照 hash 仍只覆盖业务输入，加点数凭据不改变输入身份
        assert snapshot["input_hash"] == step["input_hash"].hex()

    async def test_reserve_failure_releases_and_raises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """冻结抛异常 → 受理失败、不发 202（本域事务由 session_scope 回滚）。"""
        _db(monkeypatch)
        _price(monkeypatch, 6)
        points = RecordingPoints()
        points.fail_reserve = ConflictError(message="可用点数不足本次冻结")

        with pytest.raises(ConflictError):
            await _accept(_body(), _request(points))

        assert len(points.reserved) == 1
        assert points.released == []  # 压根没冻成，没什么可释放
        assert points.settled == []

    def test_client_quote_is_never_used_as_points(self) -> None:
        """源码级守卫：``reserved_points`` 只能来自服务端解析。"""
        src = _code_of(ai_paths.create_compliance_check)
        assert "server_points = await _require_compliance_price(request, scope.tenant_id)" in src
        assert "reserved_points=server_points" in src
        start = src.index("reserve_points(")
        call = src[start : src.index("try:", start)]
        assert "quote" not in call, "客户端自报点数不许进冻结调用"


# ---------------------------------------------------------------------------
# runner 侧（结算 / 释放）
# ---------------------------------------------------------------------------


def _env() -> TaskEnvelopeV3:
    return TaskEnvelopeV3(
        task_id="a" * 32,
        owner=ModuleName.ASSET,
        role="run",
        lane="media",
        scope=Scope(tenant_id=TID, workspace_id=WS, library_id=LIB),
        run_id="run1",
    )


def _seed_run(
    db: SqliteDB,
    *,
    text: str = "一篇正常文案",
    banned_words: list[str] | None = None,
    lease_epoch: int = 3,
    with_reservation: bool = True,
) -> None:
    snapshot: dict[str, Any] = {
        "kind": "text",
        "text": text,
        "brand_id": "b1",
        "channels": ["wechat"],
        "usage_at": None,
        "purpose": "publish",
        "quote": None,
    }
    digest = hashlib.sha256(
        json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).digest()
    # 与受理端同一形状：hash 只覆盖业务输入，点数凭据是 hash 之后追加的
    snapshot["input_hash"] = digest.hex()
    snapshot["source_ref"] = f"compliance_input:run1:1:{digest.hex()}"
    if with_reservation:
        snapshot["points_reservation_id"] = "prsv_fake_1"
        snapshot["points_reserved"] = 6

    db.seed(
        "asset_workflow_run",
        run_id="run1",
        tenant_id=TID,
        workspace_id=WS,
        library_id=LIB,
        run_type="asset.compliance",
        aggregate_type="workflow_run",
        aggregate_id="idem-1",
        aggregate_revision=1,
        command_id="idem-1",
        input_hash=digest,
        status="running",
        next_attempt_at=NOW,
        deadline_at=NOW,
        max_attempts=3,
        lease_epoch=lease_epoch,
        created_at=NOW,
        updated_at=NOW,
        max_steps=10,
        max_tokens=1000,
        max_cost=0,
        budget_currency="CNY",
        business_node_id=NODE,
        scope_snapshot=json.dumps({"business_node_id": NODE}),
        access_scope="workspace",
    )
    db.seed(
        "asset_workflow_step",
        step_id="step1",
        tenant_id=TID,
        workspace_id=WS,
        library_id=LIB,
        run_id="run1",
        step_key="compliance_input",
        step_version="1",
        input_hash=digest,
        input_snapshot=json.dumps(snapshot, ensure_ascii=False),
        status="pending",
        created_at=NOW,
        updated_at=NOW,
        revision=1,
        business_node_id=NODE,
    )
    if banned_words is not None:
        db.seed(
            "asset_brand_profile",
            tenant_id=TID,
            workspace_id=WS,
            library_id=LIB,
            brand_id="b1",
            tone_tags=json.dumps([]),
            banned_words=json.dumps({"zh": banned_words, "en": []}),
            brand_colors=json.dumps([]),
            logo_rules=json.dumps({}),
            auth_channels=json.dumps([]),
            created_at=NOW,
            updated_at=NOW,
        )


def _run_db() -> SqliteDB:
    return SqliteDB(TABLES)


async def _execute(
    db: SqliteDB,
    points: RecordingPoints | None,
    *,
    lease_epoch: int = 3,
) -> dict[str, Any]:
    run = {
        "tenant_id": TID,
        "run_id": "run1",
        "run_type": "asset.compliance",
        "library_id": LIB,
        "workspace_id": WS,
        "business_node_id": NODE,
        "input_hash": db.fetch("asset_workflow_run", run_id="run1")["input_hash"].hex(),
    }
    ctx = None if points is None else SimpleNamespace(ports=SimpleNamespace(points=points))
    async with db.session_factory()() as session:
        return await run_executor.execute_asset_compliance_run(
            session, run, _env(), ctx, lease={"lease_epoch": lease_epoch}
        )


class TestRunnerBillingBoundary:
    """allow 才结算；reject/needs_review 只释放；CAS 失败一律不动钱。"""

    async def test_allow_settles_once_after_run_finished(self) -> None:
        db = _run_db()
        _seed_run(db, banned_words=["第一"])
        points = RecordingPoints()
        seen: list[str] = []
        points.on_settle = lambda: seen.append(
            db.fetch("asset_workflow_run", run_id="run1")["status"]
        )

        result = await _execute(db, points)

        assert result["decision"] == "allow"
        assert len(points.settled) == 1
        call = points.settled[0]
        assert call["tenant_id"] == TID
        assert call["reservation_id"] == "prsv_fake_1"
        assert call["actual_points"] == 6
        assert points.released == []
        # 结算发生在 CAS 收尾**之后**：租约冲突才不会重复扣
        assert seen == ["succeeded"]

    async def test_reject_releases_and_never_settles(self) -> None:
        db = _run_db()
        _seed_run(db, text="第一品牌文案", banned_words=["第一"])
        points = RecordingPoints()

        result = await _execute(db, points)

        assert result["decision"] == "reject"
        assert result["error_code"] == "E2002"  # 自动规则命中（03:212），非人工审核 E3003
        assert points.settled == []
        assert len(points.released) == 1
        assert points.released[0]["reservation_id"] == "prsv_fake_1"
        assert points.released[0]["reason"] == "COMPLIANCE_REJECTED"
        # 结果仍可读：失败也有 result_ref
        assert result["result_ref"]
        assert db.count("asset_audit_record", workflow_run_ref="run1") == 1

    async def test_needs_review_releases_and_never_settles(self) -> None:
        db = _run_db()
        _seed_run(db, banned_words=None)  # 无品牌档案 → 规则缺失 → needs_review
        points = RecordingPoints()

        result = await _execute(db, points)

        assert result["decision"] == "needs_review"
        assert result["error_code"] == "E1002"
        assert points.settled == []
        assert len(points.released) == 1
        assert points.released[0]["reason"] == "COMPLIANCE_NEEDS_REVIEW"

    async def test_lease_cas_failure_bills_nothing(self) -> None:
        """陈旧 worker 收尾失败 → 既不能结算也不能释放（防重复结算）。"""
        db = _run_db()
        _seed_run(db, banned_words=["第一"], lease_epoch=7)
        points = RecordingPoints()

        with pytest.raises(ConflictError):
            await _execute(db, points, lease_epoch=6)

        assert points.settled == []
        assert points.released == []
        assert db.fetch("asset_workflow_run", run_id="run1")["status"] == "running"

    async def test_billing_failure_keeps_result_readable(self) -> None:
        """收账失败不抛：合规结论已落库，不能因退点异常丢掉结果。"""
        db = _run_db()
        _seed_run(db, banned_words=["第一"])
        points = RecordingPoints()
        points.fail_settle = RuntimeError("account 不可用")

        result = await _execute(db, points)

        assert result["decision"] == "allow"
        assert len(points.settled) == 1
        row = db.fetch("asset_workflow_run", run_id="run1")
        assert row["status"] == "succeeded"
        assert row["result_ref"] == result["result_ref"]
        assert db.count("asset_audit_record", workflow_run_ref="run1") == 1

    async def test_no_reservation_skips_billing(self) -> None:
        """缺价期受理的历史 run 没有预约：不猜金额、不做任何账务动作。"""
        db = _run_db()
        _seed_run(db, banned_words=["第一"], with_reservation=False)
        points = RecordingPoints()

        result = await _execute(db, points)

        assert result["decision"] == "allow"
        assert points.settled == []
        assert points.released == []

    async def test_ports_missing_keeps_result(self) -> None:
        """worker 没装配端口：记 ERROR 但不丢结果（`31:537` 保结果可读）。"""
        db = _run_db()
        _seed_run(db, banned_words=["第一"])

        result = await _execute(db, None)

        assert result["decision"] == "allow"
        assert db.fetch("asset_workflow_run", run_id="run1")["status"] == "succeeded"
