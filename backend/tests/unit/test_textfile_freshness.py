"""textfile 原子写 / 新鲜度字段 / 心跳测试（`24` §20、`49` §4、`59` §3.2）。

钉住的契约：
- 原子替换：同目录临时文件 + ``os.replace``，目录里不留半写/临时残留
- 文件自带 来源（workload/owner/role/lane）、观测时间、版本、新鲜度
- 停更后 ``sr_workload_sample_timestamp_seconds`` 停住 —— stale 由**规则**按
  ``time() - ts`` 判定（这里不做"过期删文件"）
- 写失败只累计 ``sr_textfile_write_failures_total``，**不抛、不阻塞业务**
"""

from __future__ import annotations

import os
import time

import pytest

from sparkrise.common.observability import metrics, textfile
from sparkrise.runtime.heartbeat import Heartbeat


@pytest.fixture(autouse=True)
def _clean():
    textfile.reset_write_failures()
    metrics.reset_registry()
    yield
    textfile.reset_write_failures()
    metrics.reset_registry()


@pytest.fixture()
def base_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """最小可用环境变量集合（同 test_config_and_logging 的口径）。"""
    env = {
        "SPARKRISE_RELEASE_ID": "test-release-1",
        "SPARKRISE_DB_USER": "sr_web",
        "SPARKRISE_DB_PASSWORD": "test-db-pwd",
        "SPARKRISE_REDIS_CACHE_PASSWORD": "test-cache-pwd",
        "SPARKRISE_REDIS_WORK_PASSWORD": "test-work-pwd",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    for key in list(os.environ):
        if key.startswith("SPARKRISE_") and key not in env:
            monkeypatch.delenv(key, raising=False)


@pytest.fixture()
def settings(base_env: None, tmp_path):
    """启用 metrics、写到 tmp 目录的最小配置。"""
    from sparkrise.common.config.settings import Settings

    return Settings(
        metrics_enabled=True,
        metrics_textfile_dir=str(tmp_path / "metrics"),
        workload="control",
        db_pool_size=2,  # 24 §15.1：control 池预算 2
        release_id="rel-test-1",
    )


def _samples(text: str) -> dict[str, str]:
    """把 .prom 文本解析成 {指标名: 数值字符串}（不含 label 值里的数字干扰）。"""
    out: dict[str, str] = {}
    for line in text.splitlines():
        if line.startswith("#") or not line.strip():
            continue
        name = line.split("{", 1)[0].split(" ", 1)[0]
        out[name] = line.rsplit(" ", 1)[1]
    return out


class TestAtomicWrite:
    def test_writes_all_freshness_fields(self, settings) -> None:
        assert textfile.write_workload_prom(settings, probe_status="ok")
        text = textfile.prom_path(settings).read_text(encoding="utf-8")
        values = _samples(text)
        assert values["sr_workload_info"] == "1"
        assert values["sr_workload_probe_status"] == "1"
        assert float(values["sr_workload_sample_timestamp_seconds"]) > 0
        assert values["sr_textfile_write_failures_total"] == "0"
        # 来源/版本/新鲜度标签
        assert 'workload="control"' in text
        assert 'owner="runtime"' in text
        assert 'release="rel-test-1"' in text
        assert 'role="control"' in text
        assert f'lane="{metrics.NO_LANE}"' in text
        assert 'status="ok"' in text

    def test_no_temp_file_left_behind(self, settings) -> None:
        textfile.write_workload_prom(settings)
        names = sorted(p.name for p in textfile.prom_path(settings).parent.iterdir())
        assert names == ["control.prom"], names

    def test_rewrite_replaces_content_not_appends(self, settings) -> None:
        textfile.write_workload_prom(settings, observed_at=1000.0)
        textfile.write_workload_prom(settings, observed_at=1001.0)
        text = textfile.prom_path(settings).read_text(encoding="utf-8")
        series = [ln for ln in text.splitlines() if ln.startswith("sr_workload_sample_timestamp_seconds{")]
        assert len(series) == 1, "全量重写不是追加"
        assert _samples(text)["sr_workload_sample_timestamp_seconds"] == "1001"

    def test_disabled_does_not_touch_disk(self, base_env: None, tmp_path) -> None:
        from sparkrise.common.config.settings import Settings

        s = Settings(metrics_enabled=False, metrics_textfile_dir=str(tmp_path / "m"))
        assert textfile.write_workload_prom(s) is False
        assert not (tmp_path / "m").exists()

    def test_empty_dir_setting_does_not_touch_disk(self, base_env: None) -> None:
        from sparkrise.common.config.settings import Settings

        s = Settings(metrics_enabled=True, metrics_textfile_dir="")
        assert textfile.write_workload_prom(s) is False


class TestFreshness:
    """`49` §7「停止更新 textfile」验收点的判定基础。"""

    def test_timestamp_is_the_only_freshness_basis(self, settings) -> None:
        textfile.write_workload_prom(settings, observed_at=1_700_000_000.0)
        text = textfile.prom_path(settings).read_text(encoding="utf-8")
        observed = float(_samples(text)["sr_workload_sample_timestamp_seconds"])
        # 停更后时间戳不动 → time()-ts 单调变大 → 由规则判 stale
        now = 1_700_000_000.0 + settings.metrics_stale_seconds + 1
        assert now - observed > settings.metrics_stale_seconds
        # 文件里没有"age/健康分"（不许把陈旧值固化成新观测）
        assert "age" not in text and "health" not in text

    def test_stale_threshold_is_3_heartbeats(self, base_env: None) -> None:
        """`59` D-07：stale = 3 × 10 秒心跳 = 30 秒。"""
        from sparkrise.common.config.settings import Settings
        from sparkrise.runtime.heartbeat import HEARTBEAT_INTERVAL_SECONDS

        s = Settings()
        assert s.metrics_stale_seconds == 30
        assert s.metrics_stale_seconds == 3 * HEARTBEAT_INTERVAL_SECONDS

    def test_timestamp_advances_when_written_again(self, settings) -> None:
        """心跳 10 秒一拍：每次重写时间戳前进（A7 / D-16）。"""
        textfile.write_workload_prom(settings, observed_at=1_700_000_000.0)
        first = float(_samples(textfile.prom_path(settings).read_text(encoding="utf-8"))[
            "sr_workload_sample_timestamp_seconds"
        ])
        textfile.write_workload_prom(settings, observed_at=1_700_000_010.0)
        second = float(_samples(textfile.prom_path(settings).read_text(encoding="utf-8"))[
            "sr_workload_sample_timestamp_seconds"
        ])
        assert second == first + 10.0

    def test_probe_status_must_be_known_enum(self, settings) -> None:
        with pytest.raises(ValueError):
            textfile.render_workload_prom(settings, observed_at=1.0, probe_status="healthy")


class TestWorkerParentEvidence:
    def test_child_marker_round_trip(self, settings) -> None:
        assert textfile.child_bootstrap_pid(settings) is None
        textfile.mark_child_bootstrapped(settings)
        assert textfile.child_bootstrap_pid(settings) == os.getpid()
        # 证据文件不是 .prom，不会进 textfile 采集
        assert textfile.child_pid_path(settings).suffix != ".prom"

    def test_child_marker_garbage_is_none(self, settings) -> None:
        path = textfile.child_pid_path(settings)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("not-a-pid", encoding="utf-8")
        assert textfile.child_bootstrap_pid(settings) is None

    def test_worker_prom_carries_child_evidence(self, base_env: None, tmp_path) -> None:
        """强杀执行子后父必须能量出 child_alive=0 且 probe_status≠ok（T-1）。"""
        from sparkrise.common.config.settings import Settings

        s = Settings(
            metrics_enabled=True,
            metrics_textfile_dir=str(tmp_path / "m"),
            workload="worker-media",
            db_pool_size=2,  # 24 §15.1：worker 子进程池预算 2
        )
        textfile.write_workload_prom(
            s, probe_status="failed", child_alive=0, bootstrap_ready=0, execution_slots=1
        )
        values = _samples(textfile.prom_path(s).read_text(encoding="utf-8"))
        assert values["sr_worker_child_alive"] == "0"
        assert values["sr_worker_bootstrap_ready"] == "0"
        assert values["sr_workload_execution_slots"] == "1"
        assert 'status="failed"' in textfile.prom_path(s).read_text(encoding="utf-8")
        assert 'role="media"' in textfile.prom_path(s).read_text(encoding="utf-8")


class TestWorkerParentAggregation:
    """T-1：停执行子但父存活 → `sr_worker_child_alive==0` 且 probe_status≠ok。"""

    def _settings(self, tmp_path):
        from sparkrise.common.config.settings import Settings

        return Settings(
            metrics_enabled=True,
            metrics_textfile_dir=str(tmp_path / "m"),
            workload="worker-media",
            db_pool_size=2,  # 24 §15.1
        )

    @staticmethod
    def _worker(pids_alive: dict[int, bool]):
        from types import SimpleNamespace

        class _Proc:
            def __init__(self, alive: bool) -> None:
                self._alive = alive

            def is_alive(self) -> bool:
                return self._alive

        return SimpleNamespace(
            pool=SimpleNamespace(
                processes={pid: _Proc(alive) for pid, alive in pids_alive.items()}
            )
        )

    def test_child_alive_and_bootstrapped_is_ok(self, base_env, tmp_path) -> None:
        from sparkrise.app import worker_bootstrap as wb

        wb.reset_worker_bootstrap()
        settings = self._settings(tmp_path)
        textfile.mark_child_bootstrapped(settings)  # 子进程装配成功写的证据
        hb = wb.start_parent_heartbeat(self._worker({os.getpid(): True}), settings=settings)
        try:
            hb.beat()
        finally:
            hb.stop()
        # Wait for the background writer to finish its atomic replace on Windows.
        text = textfile.prom_path(settings).read_text(encoding="utf-8")
        assert _samples(text)["sr_worker_child_alive"] == "1"
        assert _samples(text)["sr_worker_bootstrap_ready"] == "1"
        assert 'status="ok"' in text

    def test_alive_child_without_bootstrap_evidence_is_degraded(self, base_env, tmp_path) -> None:
        from sparkrise.app import worker_bootstrap as wb

        wb.reset_worker_bootstrap()
        settings = self._settings(tmp_path)
        hb = wb.start_parent_heartbeat(self._worker({4242: True}), settings=settings)
        try:
            hb.beat()
        finally:
            hb.stop()
        # Wait for the background writer to finish its atomic replace on Windows.
        text = textfile.prom_path(settings).read_text(encoding="utf-8")
        assert _samples(text)["sr_worker_child_alive"] == "1"
        assert _samples(text)["sr_worker_bootstrap_ready"] == "0"
        assert 'status="degraded"' in text

    def test_killed_child_with_live_parent_is_failed(self, base_env, tmp_path) -> None:
        from sparkrise.app import worker_bootstrap as wb

        wb.reset_worker_bootstrap()
        settings = self._settings(tmp_path)
        textfile.mark_child_bootstrapped(settings)  # 旧证据仍在盘上
        hb = wb.start_parent_heartbeat(self._worker({os.getpid(): False}), settings=settings)
        try:
            hb.beat()
        finally:
            hb.stop()
        # Wait for the background writer to finish its atomic replace on Windows.
        text = textfile.prom_path(settings).read_text(encoding="utf-8")
        assert _samples(text)["sr_worker_child_alive"] == "0"
        assert _samples(text)["sr_worker_bootstrap_ready"] == "0"
        assert 'status="failed"' in text, "父心跳不得把'子死父活'盖成健康"

    def test_billiard_pool_structure_is_recognised(self, base_env, tmp_path) -> None:
        """Celery prefork 的真实结构：``worker.pool``(TaskPool) → ``_pool``(billiard Pool)
        → ``_pool``(WorkerProcess 列表)。旧实现只读 ``pool.processes`` 永远拿到空集，
        会把正常 worker 误报 child_alive=0 —— 这条测试钉住回来。"""
        from types import SimpleNamespace

        from sparkrise.app import worker_bootstrap as wb

        class _Proc:
            def __init__(self, pid: int, alive: bool) -> None:
                self.pid = pid
                self._alive = alive

            def is_alive(self) -> bool:
                return self._alive

        wb.reset_worker_bootstrap()
        settings = self._settings(tmp_path)
        worker = SimpleNamespace(
            pool=SimpleNamespace(
                _pool=SimpleNamespace(_pool=[_Proc(4242, True), _Proc(4243, True)])
            )
        )
        assert wb._alive_child_pids(worker) == {4242, 4243}
        dead = SimpleNamespace(
            pool=SimpleNamespace(_pool=SimpleNamespace(_pool=[_Proc(4242, False)]))
        )
        assert wb._alive_child_pids(dead) == set()


class TestWriteFailures:
    def test_failure_is_counted_not_raised(self, base_env: None, tmp_path) -> None:
        from sparkrise.common.config.settings import Settings

        # 把目录路径占成一个普通文件 → mkdir 必然失败
        blocked = tmp_path / "blocked"
        blocked.write_text("x", encoding="utf-8")
        s = Settings(metrics_enabled=True, metrics_textfile_dir=str(blocked))

        assert textfile.write_workload_prom(s) is False
        assert textfile.write_failures() == 1
        assert textfile.write_workload_prom(s) is False
        assert textfile.write_failures() == 2

    def test_failure_count_is_exported_in_prom(self, settings) -> None:
        textfile.reset_write_failures()
        textfile.write_workload_prom(settings)
        assert _samples(textfile.prom_path(settings).read_text(encoding="utf-8"))[
            "sr_textfile_write_failures_total"
        ] == "0"


class TestHeartbeat:
    def test_beat_runs_on_interval_even_when_idle(self, settings) -> None:
        ticks: list[float] = []
        hb = Heartbeat(settings, lambda: ticks.append(time.time()), interval=0.01)
        hb.start()
        try:
            deadline = time.time() + 2.0
            while len(ticks) < 3 and time.time() < deadline:
                time.sleep(0.01)
        finally:
            hb.stop()
        assert len(ticks) >= 3, "空闲也要持续更新，不是只在有请求时更新"

    def test_beat_exception_is_isolated(self, settings) -> None:
        def boom() -> None:
            raise RuntimeError("boom")

        hb = Heartbeat(settings, boom, interval=0.01)
        assert hb.beat() is False
        assert hb.failures == 1
        assert hb.beat() is False
        assert hb.failures == 2

    def test_disabled_settings_never_start_thread(self, base_env: None) -> None:
        from sparkrise.common.config.settings import Settings

        s = Settings(metrics_enabled=False)
        hb = Heartbeat(s, lambda: pytest.fail("未启用时不应有任何节拍"))
        hb.start()
        assert hb._thread is None  # noqa: SLF001 - 直接验证"没起线程"

    def test_heartbeat_interval_is_10_seconds(self) -> None:
        """`31` §16.5 / D-16：心跳 10 秒，不随抓取间隔变化。"""
        from sparkrise.runtime.heartbeat import HEARTBEAT_INTERVAL_SECONDS

        assert HEARTBEAT_INTERVAL_SECONDS == 10.0

    def test_stop_is_bounded(self, settings) -> None:
        hb = Heartbeat(settings, lambda: None, interval=5.0)
        hb.start()
        started = time.monotonic()
        hb.stop(timeout=1.0)
        assert time.monotonic() - started < 2.0


class TestControlSnapshot:
    """control 的 .prom 由现有 ``stats`` 派生，不新造指标名。"""

    def _loop(self, settings):
        from sparkrise.runtime.control import ControlLoop

        return ControlLoop(settings=settings)

    def test_unknown_when_no_scan_ports(self, settings) -> None:
        from sparkrise.runtime.control import _metrics_heartbeat

        hb = _metrics_heartbeat(settings, self._loop(settings))
        assert hb.beat() is True
        assert 'status="unknown"' in textfile.prom_path(settings).read_text(encoding="utf-8")

    def test_degraded_when_module_in_backoff(self, settings) -> None:
        from sparkrise.common.contracts.envelopes import ModuleName
        from sparkrise.runtime.control import _metrics_heartbeat

        loop = self._loop(settings)
        loop.ports[ModuleName.ACCOUNT] = object()  # 只为了 modules_registered>0  # type: ignore[assignment]
        loop.states[ModuleName.ACCOUNT].record_failure("TimeoutError")
        hb = _metrics_heartbeat(settings, loop)
        assert hb.beat() is True
        assert 'status="degraded"' in textfile.prom_path(settings).read_text(encoding="utf-8")
