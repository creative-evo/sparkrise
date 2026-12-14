"""worker 启动装配（Engine 工厂 + 跨模块端口）的回归测试。

## 这条链修的缺陷

`deploy/compose.app.yml` 用 ``celery -A sparkrise.runtime.celery_app:celery_app
worker`` 起 worker——Celery 只 import 模块就开工，仓内**没有任何代码**在启动时
执行装配：``bridge.set_engine_factory`` 与 ``runtime.tasks.set_ports_factory``
都是零调用。于是每个需要 DB 的任务在 ``async_bridge.get_engine`` 抛
``BridgeError("Engine 工厂未注册")``，生成任务拿不到点数端口 → 结算 503。

## 本文件守什么

| 断言 | 对应缺陷 |
| --- | --- |
| 未装配时任务以「Engine 未装配」失败 | 缺陷现状（**对照**，不能悄悄变成别的错） |
| 装配后 ``get_engine()`` 就是注入的 Engine | Engine 工厂真的接到 bridge 上 |
| 装配后同一个任务成功且**结算真发生** | 端口真的交到处理器手里 |
| 变异：去掉 ``set_engine_factory`` → 上面两条变红 | 证明测试不是空转 |
| 变异：去掉 ``set_ports_factory`` → 成功结算变红 | 同上 |
| 装配失败抛 ``WorkerBootstrapError`` | 不许静默降级 |
| 信号挂在 ``worker_process_init`` | fork 安全（父进程不建 Engine） |

## 为什么用 sqlite 替身而不是真 MySQL

与 ``test_worker_point_settlement.py`` 同一套 harness：DDL 从
``db/ddl-DB-0*.sql`` 转出来的真表结构，只把「Engine → Session」这一步换成
sqlite。被装配注入的 Engine 对象在这里是替身，但**装配链路本身是真的**
（``install_worker_assembly`` → ``get_bridge().get_engine()`` →
``build_ports`` → ``set_ports_factory`` → ``HandlerContext.ports``）。
真 MySQL + 真 celery worker 的端到端另见交付报告。
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from sparkrise.app import worker_bootstrap as wb
from sparkrise.common.contracts.envelopes import ModuleName, Scope
from sparkrise.modules.account.infrastructure.adapters import points_port as pp_mod
from sparkrise.runtime import tasks as runtime_tasks
from sparkrise.runtime.async_bridge import BridgeError, get_bridge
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
    """每个用例从「新子进程」开始：装配结果、bridge、注入点全清。"""
    wb.reset_worker_bootstrap()
    yield
    wb.reset_worker_bootstrap()


# ---------------------------------------------------------------------------
# 数据准备
# ---------------------------------------------------------------------------


def _db() -> SqliteDB:
    db = SqliteDB(_TABLES)
    # account 释放冻结时用 GREATEST（MySQL 函数），sqlite 没有
    db.conn.create_function("GREATEST", -1, lambda *xs: max(xs))
    db.conn.commit()
    return db


def _seed(db: SqliteDB, *, total: int = 1000, reserved: int = 100) -> None:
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
        points_reservation_id="prsv_1",
        business_node_id="n1",
    )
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


def _dispatch(task_name: str, payload: dict[str, Any]) -> Any:
    """像 worker 一样投递（Celery eager）。

    Celery 的 ``apply()`` **不** 把异常抛给调用方（``Task.throw`` 默认 False）：
    它走 ``trace_task``，把异常记进 ``EagerResult.result``。所以失败用
    ``state == "FAILURE"`` + ``result`` 断言，而不是 ``pytest.raises``——
    这也更贴近真 worker 的行为（子进程里任务失败，父进程只看到日志/状态）。
    """
    task = runtime_tasks.REGISTERED_TASKS[task_name]
    return task.apply(kwargs=_envelope(task_name, payload))


def _dispatch_failure(task_name: str, payload: dict[str, Any]) -> BaseException:
    """投递并断言**失败**，返回那个异常对象。"""
    result = _dispatch(task_name, payload)
    assert result.state == "FAILURE", f"期望失败，实际 {result.state}: {result.result}"
    assert isinstance(result.result, BaseException)
    return result.result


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


def _stub_db(monkeypatch: pytest.MonkeyPatch, db: SqliteDB) -> None:
    """把 UoW 与点数适配器的 session 都指向同一个 sqlite 库。

    只替换「Engine → Session」这一步：被测的装配链路（Engine 工厂、
    ``build_ports``、端口工厂、处理器）全部是真的。
    """
    runtime_tasks.set_session_factory(db.session_factory())
    monkeypatch.setattr(pp_mod, "session_scope", lambda _engine: db.session_factory()())


def _reservation(db: SqliteDB) -> dict[str, Any]:
    row = db.fetch("account_points_reservation", tenant_id=TID, reservation_id="prsv_1")
    assert row is not None
    return row


# ---------------------------------------------------------------------------
# 1. 信号注册（fork 安全）
# ---------------------------------------------------------------------------


class TestSignalRegistration:
    def test_bootstrap_listens_to_worker_process_init(self) -> None:
        """必须挂在 ``worker_process_init``（子进程），不是 ``worker_init``（父）。

        父进程建 Engine 会被 fork 继承 → MySQL 协议错乱；且
        ``common/db.py::_is_prefork_parent`` 明确拒绝。
        """
        import weakref

        from celery import signals

        from sparkrise.runtime import celery_app as mod

        def _names(sig: Any) -> list[str]:
            out = []
            for _, r in sig.receivers:
                if isinstance(r, weakref.ref):
                    r = r()
                out.append(getattr(r, "__name__", ""))
            return out

        assert "_bootstrap_worker_child" in _names(signals.worker_process_init)
        assert "_shutdown_worker_child" in _names(signals.worker_process_shutdown)
        # 父进程钩子（worker_init）里不能有它
        assert "_bootstrap_worker_child" not in _names(signals.worker_init)

    def test_child_hook_calls_bootstrap(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sparkrise.runtime import celery_app as mod

        calls: list[str] = []
        monkeypatch.setattr(
            wb, "bootstrap_worker_process", lambda **kw: calls.append("booted")
        )
        mod._bootstrap_worker_child(sender="w1@host")
        assert calls == ["booted"]

    def test_bootstrap_failure_exits_the_child(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """装配失败必须让进程退出，而不是继续消费队列。

        Celery 的 ``Signal.send`` 只 ``except Exception``：直接抛
        ``WorkerBootstrapError`` 会被它记一行日志后**继续跑**，整台 worker
        进入「每个任务都失败但进程 healthy」的状态（实测于 ``-P solo``）。
        所以接收器转成 ``SystemExit``。
        """
        from sparkrise.runtime import celery_app as mod

        def _boom(**_kw: Any) -> Any:
            raise wb.WorkerBootstrapError("装配失败")

        monkeypatch.setattr(wb, "bootstrap_worker_process", _boom)
        with pytest.raises(SystemExit):
            mod._bootstrap_worker_child(sender="w1@host")

    def test_shutdown_hook_releases_bridge(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sparkrise.runtime import celery_app as mod
        from sparkrise.runtime import async_bridge

        called: list[int] = []
        monkeypatch.setattr(
            async_bridge,
            "get_bridge",
            lambda: SimpleNamespace(shutdown=lambda: called.append(1)),
        )
        mod._shutdown_worker_child(sender="w1@host")
        assert called == [1]


# ---------------------------------------------------------------------------
# 2. 不装配 → 显式失败（对照，缺陷现状）
# ---------------------------------------------------------------------------


class TestWithoutAssembly:
    def test_db_task_rejected_with_engine_not_wired(self) -> None:
        """没装配 Engine 工厂时，需要 DB 的任务**必须**失败并说清原因。

        这是对照用例：缺陷期就是这个表现。改完之后它仍然要红——因为
        「未装配 = 拒绝执行」是契约，不是被修掉的东西。
        """
        from sparkrise.common.contracts.errors import DependencyUnavailableError

        exc = _dispatch_failure(RENDER_TASK, _settle_payload())

        assert isinstance(exc, DependencyUnavailableError)
        assert "未装配 DB Engine" in str(exc)
        assert isinstance(exc.__cause__, BridgeError)
        assert "Engine 工厂未注册" in str(exc.__cause__)
        assert wb.bootstrap_state() is None


# ---------------------------------------------------------------------------
# 3. 装配 → 真能用
# ---------------------------------------------------------------------------


class TestAfterAssembly:
    def test_engine_comes_from_injected_factory(self) -> None:
        fake = object()
        wb.install_worker_assembly(lambda _loop: fake)
        assert get_bridge().get_engine() is fake

    def test_default_ports_builder_is_build_ports(self) -> None:
        """缺省 ``ports_builder`` 必须是 ``app.ports.build_ports``（同 web 一份实现）。"""
        fake = object()
        wb.install_worker_assembly(lambda _loop: fake)
        ctx = runtime_tasks._build_handler_context()
        assert ctx.engine is fake
        assert ctx.ports is not None
        assert ctx.ports.points is not None
        assert ctx.ports.viral_handoff is not None

    def test_bootstrapped_worker_settles_points(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """装配后同一个任务成功，且**点数真的结算**（不是只返回 200）。"""
        db = _db()
        _seed(db, total=1000, reserved=100)
        _stub_db(monkeypatch, db)

        wb.install_worker_assembly(lambda _loop: object())

        result = _dispatch(RENDER_TASK, _settle_payload(actual=87))
        assert result.state == "SUCCESS", result.result

        row = _reservation(db)
        assert row["status"] == "settled"
        assert int(row["settled_points"]) == 87
        acct = db.fetch("account_points_account", tenant_id=TID)
        assert acct is not None
        assert int(acct["reserved_points"]) == 0
        assert int(acct["total_points"]) == 1000 - 87

    def test_bootstrap_worker_process_is_idempotent(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        s = _settings_env(monkeypatch)

        first = wb.bootstrap_worker_process(settings=s, probe_db=False)
        second = wb.bootstrap_worker_process(settings=s, probe_db=False)

        assert first is second
        assert first.db_probe == "skipped"
        assert first.workload == "worker-media"
        assert get_bridge().get_engine() is not None


# ---------------------------------------------------------------------------
# 4. 变异验证：把装配里的两行注释掉，上面的用例必须红
# ---------------------------------------------------------------------------


class TestMutation:
    def test_without_set_engine_factory_assembly_cannot_run(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """变异：``install_worker_assembly`` 里删掉 ``set_engine_factory``。

        期望：连装配都跑不完（``get_engine()`` 直接抛 BridgeError）——
        这正是缺陷期每个任务遇到的那条错误。
        """
        from sparkrise.runtime.async_bridge import AsyncBridge

        monkeypatch.setattr(
            AsyncBridge, "set_engine_factory", lambda self, factory: None
        )
        with pytest.raises(BridgeError, match="Engine 工厂未注册"):
            wb.install_worker_assembly(lambda _loop: object())

    def test_without_ports_factory_settlement_fails(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """变异：``install_worker_assembly`` 里删掉 ``set_ports_factory``。

        期望：任务不再「成功但漏收钱」，而是显式失败。
        """
        from sparkrise.common.contracts.errors import DependencyUnavailableError

        db = _db()
        _seed(db, total=1000, reserved=100)
        _stub_db(monkeypatch, db)

        wb.install_worker_assembly(lambda _loop: object())
        runtime_tasks.reset_ports_factory()  # ← 模拟漏掉这一行

        exc = _dispatch_failure(RENDER_TASK, _settle_payload(actual=87))
        assert "set_ports_factory" in str(exc)

        # 点数一分没动：宁可显式失败，也不能「成功但没扣钱」
        assert _reservation(db)["status"] == "reserved"


# ---------------------------------------------------------------------------
# 5. 装配失败必须显式
# ---------------------------------------------------------------------------


def _settings_env(monkeypatch: pytest.MonkeyPatch, **over: str) -> Any:
    """造一份最小可用配置（worker-media，池 2 在预算内）。"""
    import os

    from sparkrise.common.config.settings import Settings

    env = {
        "SPARKRISE_RELEASE_ID": "test-release-1",
        "SPARKRISE_DB_USER": "sr_worker",
        "SPARKRISE_DB_PASSWORD": "pwd",
        "SPARKRISE_REDIS_CACHE_PASSWORD": "pwd",
        "SPARKRISE_REDIS_WORK_PASSWORD": "pwd",
        "SPARKRISE_WORKLOAD": "worker-media",
        "SPARKRISE_DB_POOL_SIZE": "2",
    }
    env.update(over)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    # extra=forbid：shell 里继承来的其它 SPARKRISE_* 会让 Settings() 报错
    for k in list(os.environ):
        if k.startswith("SPARKRISE_") and k not in env:
            monkeypatch.delenv(k, raising=False)
    return Settings()


class TestExplicitFailure:
    def test_web_workload_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        s = _settings_env(
            monkeypatch, SPARKRISE_WORKLOAD="web", SPARKRISE_DB_POOL_SIZE="4"
        )
        with pytest.raises(wb.WorkerBootstrapError, match="workload"):
            wb.bootstrap_worker_process(settings=s, probe_db=False)
        assert wb.bootstrap_state() is None

    def test_engine_failure_raises_not_degrades(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _boom(*_a: Any, **_kw: Any) -> Any:
            raise RuntimeError("DSN 不可用")

        monkeypatch.setattr(wb, "build_engine", _boom)
        with pytest.raises(wb.WorkerBootstrapError, match="装配失败"):
            wb.bootstrap_worker_process(settings=_settings_env(monkeypatch), probe_db=False)
        assert wb.bootstrap_state() is None
        assert wb.last_bootstrap_error() is not None
        # 失败后不能留半截装配：端口工厂必须仍是 None，
        # 否则下一个任务会拿到「没 Engine 的端口」去结算
        assert runtime_tasks._PORTS_FACTORY is None


# ---------------------------------------------------------------------------
# 6. 任务注册表必须被 worker 启动流程 import
# ---------------------------------------------------------------------------


class TestTaskRegistryLoaded:
    """``celery -A`` 只 import ``celery_app``：13 个任务在 ``runtime/tasks.py``。

    没人 import 它 → 注册表空 → 每条消息 ``KeyError``（worker 直接 reject）。
    这是与「装配」并列的第二个启动缺口，用 ``conf.include`` 声明补齐。
    """

    def test_app_declares_task_module(self) -> None:
        from sparkrise.runtime.celery_app import celery_app

        assert "sparkrise.runtime.tasks" in list(celery_app.conf.include or [])

    def test_worker_import_default_modules_registers_tasks(self) -> None:
        from sparkrise.runtime.celery_app import celery_app

        # worker 启动的 Tasks bootstep 做的就是这件事
        celery_app.loader.import_default_modules()
        assert "sr.production.render.media" in celery_app.tasks
