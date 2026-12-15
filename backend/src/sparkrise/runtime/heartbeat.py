"""8 workload 的 10 秒心跳 timer。

依据：
- `31` §16.5：「8 服务各 10 秒发布一项」；`source_kind=process_heartbeat` 时 owner=runtime
- `24` §20：「心跳**有界** timer **空闲也更新**」；fresh 不等 ready（采样健康不代表 DB/模型 ready）
- `49` §6 / `59` D-16：心跳 10 秒**不因抓取间隔 15~30 秒改成 30 秒**

## 为什么用线程而不是 asyncio 任务

web/control 有事件循环，Celery **父进程**没有（主线程 + prefork 池）。一套实现
覆盖三种进程；单次节拍只做内存计算 + 一次 ``os.replace``，不会占住事件循环。

## 有界

固定间隔节拍（先算一次再等下一拍），不做补跑、不排队；单次异常只累计
``failures`` 并记日志，**不拖停业务主循环**（同 `control.py` 的退避原则）。
"""

from __future__ import annotations

import threading
from collections.abc import Callable

from sparkrise.common.config.settings import Settings
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("runtime.heartbeat")

#: 心跳节拍（秒）。冻结值：`31` §16.5 的 10 秒，不与抓取间隔联动。
HEARTBEAT_INTERVAL_SECONDS = 10.0


class Heartbeat:
    """按固定间隔调用 ``beat`` 的后台 timer。

    ``beat`` 由调用点组装（web 更新内存 registry；control/worker 父写 ``.prom``），
    本类只管节拍与失败隔离。``settings.metrics_enabled=False`` 时 :meth:`start`
    直接不启线程——默认关闭就不该有后台线程跑起来。
    """

    def __init__(
        self,
        settings: Settings,
        beat: Callable[[], None],
        *,
        interval: float = HEARTBEAT_INTERVAL_SECONDS,
    ) -> None:
        self._settings = settings
        self._beat_fn = beat
        self._interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        #: 单次节拍失败次数（登记表未登记该指标，只做内部计数 + 日志）
        self.failures = 0

    def beat(self) -> bool:
        """跑一次节拍。返回是否成功（失败只计数 + 记日志）。"""
        try:
            self._beat_fn()
            return True
        except Exception as exc:  # noqa: BLE001 - 心跳坏了也不能拖停业务
            self.failures += 1
            log.warning(
                "心跳节拍失败（已计数，继续下一拍）",
                extra=log_extra(
                    event_name="heartbeat.beat.failed",
                    error_type=type(exc).__name__,
                ),
            )
            return False

    def _run(self) -> None:
        while not self._stop.is_set():
            self.beat()  # 立即一拍：文件/时间戳不该等第一个 10 秒
            self._stop.wait(self._interval)

    def start(self) -> None:
        """启动。重复调用无副作用；未启用 metrics 时不启线程。"""
        if not self._settings.metrics_enabled:
            return
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run,
            name=f"sr-heartbeat-{self._settings.workload.value}",
            daemon=True,
        )
        self._thread.start()

    def stop(self, *, timeout: float = 2.0) -> None:
        """停止并等线程退出（有界等待，不让停机被监控挂住）。"""
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout)
