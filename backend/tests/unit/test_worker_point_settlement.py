"""worker 侧点数结算/释放（点数三段式的第三段）。

## 这条链原来的缺口

`PR-01` 冻结点数后，**没有任何生产代码调用 ``settle_points``**：
任务成功只写生产侧的 ``cost_points``，account 侧的冻结靠 TTL 过期释放
→ 生成成功但平台没收到钱（资金漏损，且完全静默）。
失败更糟：客户为一次失败付了点数，直到 TTL 到期才退回。

本文件守两件事：

| 时机 | 断言 |
| --- | --- |
| 任务成功（末段带 settle） | ``account_points_reservation.status = settled``、账户 ``reserved`` 归零、``total`` 扣掉实际点数 |
| 任务失败 | 状态 ``released``、``total`` 不变（不扣钱） |

## 怎么跑

与 ``test_runtime_task_handlers.py`` 同一套办法：真表结构（``db/ddl-*.sql``
转 sqlite）+ **真仓储/真处理器**，只把 ``session_scope`` 与端口工厂换成替身。
任务走 Celery eager 投递（``task.apply``），而不是直接调处理器——因为
``HandlerContext`` 是在 ``runtime.tasks._run_handler`` 里构造的，
绕过它就测不到「worker 真的把端口交给了处理器」。
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.exc import SQLAlchemyError

from sparkrise.common.contracts.envelopes import ModuleName, Scope
from sparkrise.modules.account.infrastructure.adapters import points_port as pp_mod
from sparkrise.modules.account.infrastructure.adapters.points_port import (
    AccountPointsPort,
)
from sparkrise.runtime import tasks as runtime_tasks
from sparkrise.runtime.celery_app import QUEUE_REGISTRY

from tests.unit._sqlite_session import SqliteDB

TID = "t1"
NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
RENDER_TASK = "sr.production.render.media"

_TABLES = (
    "production_generate_task",
    "account_points_account",
    "account_points_reservation",
)


@pytest.fixture(autouse=True)
def _isolate() -> Any:
    runtime_tasks.reset_session_factory()
    runtime_tasks.reset_ports_factory()
    yield
    runtime_tasks.reset_session_factory()
    runtime_tasks.reset_ports_factory()


# ---------------------------------------------------------------------------
# 造数据
# ---------------------------------------------------------------------------


def _db(tables: tuple[str, ...] = _TABLES) -> SqliteDB:
    """建库并把 ``session_scope`` 指向它（account 适配器与 runtime 共用）。

    sqlite 没有 ``GREATEST``（account 释放冻结时用），这里注册等价实现，
    让被测 SQL 原样执行而不是被替身改写。
    """
    db = SqliteDB(tuple(tables))
    db.conn.create_function("GREATEST", -1, lambda *xs: max(xs))
    db.conn.commit()
    return db


def _seed_account(
    db: SqliteDB, *, total: int, reserved: int, with_reservation: bool = True
) -> None:
    db.seed(
        "account_points_account",
        tenant_id=TID,
        workspace_id=None,
        updated_at=NOW.isoformat(),
        created_at=NOW.isoformat(),
        revision=1,
        points_account_id="pacc_1",
        scope_kind="tenant",
        scope_key=TID,
        total_points=total,
        reserved_points=reserved,
    )
    if not with_reservation:
        db.conn.commit()
        return
    db.seed(
        "account_points_reservation",
        reservation_id="prsv_1",
        tenant_id=TID,
        points_account_id="pacc_1",
        owner_service="production",
        owner_run_id="run_1",
        command_id="cmd_1",
        request_hash=b"\x00" * 32,
        reserved_points=reserved,
        settled_points=0,
        status="reserved",
        expires_at=None,
        resolved_at=None,
        created_at=NOW.isoformat(),
        updated_at=NOW.isoformat(),
        revision=1,
    )
    db.conn.commit()


def _seed_task(db: SqliteDB, *, reservation_id: str | None = "prsv_1") -> None:
    db.seed(
        "production_generate_task",
        tenant_id=TID,
        workspace_id="w1",
        task_id="tk1",
        library_id="lib1",
        content_id="c1",
        mode="script_to_video",
        ratio="9:16",
        voice="",
        bgm="",
        target_duration=30,
        material_preference="real_first",
        avatar_id=None,
        status="generating",
        progress=0,
        cost_points=100,
        knowledge_ids="[]",
        asset_refs="[]",
        idempotency_key="idem1",
        created_at=NOW.isoformat(),
        updated_at=NOW.isoformat(),
        revision=1,
        model_snapshot="{}",
        workflow_run_id="wf1",
        last_run_version=1,
        script_snapshot="{}",
        input_hash=b"\x01" * 32,
        source_snapshot="{}",
        points_reservation_id=reservation_id,
        business_node_id="n1",
    )
    db.conn.commit()


def _envelope(task_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    spec = next(q for q in QUEUE_REGISTRY if q.task_name() == task_name)
    return {
        "task_id": "a" * 32,
        "owner": ModuleName(spec.owner),
        "role": spec.role,
        "lane": spec.lane.value,
        "scope": Scope(tenant_id=TID),
        "payload": payload,
        "run_id": "run_1",
    }


def _dispatch(task_name: str, payload: dict[str, Any], db: SqliteDB) -> Any:
    """像 worker 一样投递（Celery eager）。失败会被 re-raise。"""
    runtime_tasks.set_session_factory(db.session_factory())
    task = runtime_tasks.REGISTERED_TASKS[task_name]
    return task.apply(kwargs=_envelope(task_name, payload))


def _wire_ports(monkeypatch: pytest.MonkeyPatch, db: SqliteDB) -> None:
    """把「真」的 account 点数端口接到 worker 的端��工厂上。"""
    monkeypatch.setattr(
        pp_mod, "session_scope", lambda _engine: db.session_factory()()
    )
    points = AccountPointsPort(object())
    runtime_tasks.set_ports_factory(
        lambda _engine: SimpleNamespace(points=points)
    )


def _settle_payload(actual: int = 87) -> dict[str, Any]:
    return {
        "task_id": "tk1",
        "progress": 100,
        "settle": {
            "actual_points": actual,
            "billing_command_id": "bill_1",
            "artifact_id": "art_1",
            "output_key": "s3://out/1.mp4",
        },
    }


def _reservation(db: SqliteDB) -> dict:
    row = db.fetch("account_points_reservation", tenant_id=TID, reservation_id="prsv_1")
    assert row is not None
    return row


# ---------------------------------------------------------------------------
# 成功：冻结 → 真结算
# ---------------------------------------------------------------------------


class TestSuccessSettles:
    def test_success_settles_reservation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """任务成功 → 预约 ``settled``，账户扣掉**实际**点数。"""
        db = _db()
        _seed_account(db, total=1000, reserved=100)
        _seed_task(db)
        _wire_ports(monkeypatch, db)

        result = _dispatch(RENDER_TASK, _settle_payload(actual=87), db)
        assert result.state == "SUCCESS", result.result

        row = _reservation(db)
        assert row["status"] == "settled"
        assert int(row["settled_points"]) == 87
        acct = db.fetch("account_points_account", tenant_id=TID)
        assert acct is not None
        # 冻结释放 + 实际消耗扣除（该表没有独立 consumed 列，total 减少即消耗）
        assert int(acct["reserved_points"]) == 0
        assert int(acct["total_points"]) == 1000 - 87
        # 生产侧仍是 ready（结算不该回退任务状态）
        task = db.fetch("production_generate_task", task_id="tk1")
        assert task is not None and task["status"] == "ready"
        assert int(task["cost_points"]) == 87

    def test_settle_is_idempotent_on_redelivery(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """重复投递（已 ready）直接返回，不再扣第二次。"""
        db = _db()
        _seed_account(db, total=1000, reserved=100)
        _seed_task(db)
        _wire_ports(monkeypatch, db)

        _dispatch(RENDER_TASK, _settle_payload(actual=87), db)
        again = _dispatch(RENDER_TASK, _settle_payload(actual=87), db)

        assert again.state == "SUCCESS"
        assert int(_reservation(db)["settled_points"]) == 87
        acct = db.fetch("account_points_account", tenant_id=TID)
        assert int(acct["total_points"]) == 1000 - 87

    def test_no_reservation_means_no_charge(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """没冻结过（历史任务/免点任务）不许凭空扣点。"""
        db = _db()
        _seed_account(db, total=1000, reserved=0, with_reservation=False)
        _seed_task(db, reservation_id=None)
        _wire_ports(monkeypatch, db)

        result = _dispatch(RENDER_TASK, _settle_payload(actual=87), db)

        assert result.state == "SUCCESS"
        acct = db.fetch("account_points_account", tenant_id=TID)
        assert int(acct["total_points"]) == 1000
        assert db.count("account_points_reservation") == 0


# ---------------------------------------------------------------------------
# 失败：冻结 → 真释放
# ---------------------------------------------------------------------------


class TestFailureReleases:
    def test_failure_releases_reservation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """结算前置条件不满足（progress<100）→ 任务失败 → 退点而不是扣点。"""
        db = _db()
        _seed_account(db, total=1000, reserved=100)
        _seed_task(db)
        _wire_ports(monkeypatch, db)

        result = _dispatch(
            RENDER_TASK,
            {
                "task_id": "tk1",
                "progress": 80,
                "settle": {"actual_points": 10, "billing_command_id": "b1"},
            },
            db,
        )
        assert result.state == "FAILURE"

        row = _reservation(db)
        assert row["status"] == "released"
        assert int(row["settled_points"]) == 0
        acct = db.fetch("account_points_account", tenant_id=TID)
        assert acct is not None
        assert int(acct["reserved_points"]) == 0
        assert int(acct["total_points"]) == 1000  # 失败不扣钱
        task = db.fetch("production_generate_task", task_id="tk1")
        assert task is not None
        assert task["status"] == "failed"
        assert task["points_reservation_id"] is None
        assert int(task["cost_points"]) == 0

    def test_failure_without_port_still_fails_loudly(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """端口没装配时失败路径**不静默**：任务失败 + 冻结留在 reserved（等 TTL）。

        这里刻意不断言「已退回」——退不了就必须让状态可见，
        而不是假装退过。真正的退款由 control 的过期回收完成。
        """
        db = _db()
        _seed_account(db, total=1000, reserved=100)
        _seed_task(db)
        # 只把 account 的 session_scope 指向 sqlite，**不**注入端口工厂

        result = _dispatch(
            RENDER_TASK,
            {
                "task_id": "tk1",
                "progress": 80,
                "settle": {"actual_points": 10, "billing_command_id": "b1"},
            },
            db,
        )
        assert result.state == "FAILURE"
        assert _reservation(db)["status"] == "reserved"


# ---------------------------------------------------------------------------
# 装配缺失：显式失败，不假装扣过
# ---------------------------------------------------------------------------


class TestPortNotWired:
    def test_success_without_ports_is_explicit_failure(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """有冻结但端口没装配 → 任务失败（不能「假装已结算」）。"""
        db = _db()
        _seed_account(db, total=1000, reserved=100)
        _seed_task(db)

        result = _dispatch(RENDER_TASK, _settle_payload(actual=87), db)

        assert result.state == "FAILURE"
        # 生产侧先提交（顺序设计），account 侧仍是 reserved → 钱不会被吞
        task = db.fetch("production_generate_task", task_id="tk1")
        assert task is not None and task["status"] == "ready"
        assert _reservation(db)["status"] == "reserved"


class TestContextPlumbing:
    """``HandlerContext`` 的分派规则（不动 13 个既有处理器）。"""

    def test_arity_detection(self) -> None:
        def two(session, envelope):  # noqa: ANN001, ARG001
            ...

        async def three(session, envelope, ctx):  # noqa: ANN001, ARG001
            ...

        assert runtime_tasks._handler_takes_context(two) is False
        assert runtime_tasks._handler_takes_context(three) is True

    def test_context_is_none_safe_without_factory(self) -> None:
        ctx = runtime_tasks._build_handler_context()
        assert ctx.ports is None

    def test_ports_factory_is_used(self) -> None:
        runtime_tasks.set_ports_factory(lambda _engine: "PORTS")
        assert runtime_tasks._build_handler_context().ports == "PORTS"

    def test_existing_handlers_keep_two_arg_signature(self) -> None:
        """13 个既有处理器仍可 2 参调用（向后兼容承诺）。"""
        import inspect

        from sparkrise.modules.asset.application import tasks as asset_tasks

        sig = inspect.signature(asset_tasks.handle_parse)
        required = [
            p for p in sig.parameters.values() if p.default is inspect.Parameter.empty
        ]
        assert len(required) == 2
