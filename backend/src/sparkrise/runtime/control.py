"""control 进程：唯一的 due / Outbox / 恢复调度器。

依据 `24` §16（`control` 行）：

- **唯一** due/Outbox/恢复调度——本期 1 个进程
- 按**固定模块注册表**轮询各 owner 的 ``Outbox``/``due``/未知调用/墓碑/保留/计费原单/配置清理
- **租约 + 唯一键 + CAS** 保证以后加副本不重复
- 交互 due 目标 ≤1 秒、其他 ≤5 秒（S7 测初值，非承诺）
- 扫描**有界分页/索引/本次处理预算**
- **异常模块退避不拖停全循环**
- 「调度准时不作付费 SLO 承诺」

## 与其他进程的边界

| 进程 | 做什么 | 不做什么 |
| --- | --- | --- |
| **control** | 到期扫描、Outbox 投递、未知状态恢复 | 不执行任务本身（那是 worker） |
| **worker** | 执行具体任务 | 不做全局调度 |
| **web** | 同步请求响应 | 不做后台扫描 |

## 为什么 control 单独一个进程

如果把扫描放进 web：请求高峰时扫描被饿死，空闲时又抢 CPU。
如果放进 worker：6 个 worker 各自扫会重复。所以**独立、单实例、带租约**。
"""

from __future__ import annotations

import asyncio
import signal
import time
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from sparkrise.common.config.settings import Environment, Settings, Workload, get_settings
from sparkrise.common.contracts.envelopes import ModuleName
from sparkrise.common.observability.logging import configure_logging, get_logger, log_extra
from sparkrise.common.observability.textfile import write_workload_prom
from sparkrise.runtime.async_bridge import get_bridge
from sparkrise.runtime.heartbeat import Heartbeat

if TYPE_CHECKING:
    from sparkrise.runtime.outbox_pump import OutboxPump

log = get_logger("runtime.control")

#: 轮询周期（`24` §16：交互 due ≤1s、其他 ≤5s，S7 待测初值）
INTERACTIVE_PERIOD_SECONDS = 1.0
DEFAULT_PERIOD_SECONDS = 5.0

#: 单轮扫描的处理预算（`24` §16：本次处理预算，防止一轮跑太久）
DEFAULT_BATCH_BUDGET = 100

#: 模块异常后的退避基数（指数退避上限）
BACKOFF_BASE_SECONDS = 2.0
BACKOFF_MAX_SECONDS = 120.0


class TaskKind(StrEnum):
    """control 需要扫描的七类工作（`24` §16 原文列举）。"""

    DUE = "due"  # 到期任务
    OUTBOX = "outbox"  # 待投递事件
    UNKNOWN_CALL = "unknown_call"  # 状态未知的外部调用核对
    TOMBSTONE = "tombstone"  # 墓碑清理
    RETENTION = "retention"  # 保留期清理
    BILLING_ORDER = "billing_order"  # 计费原单
    CONFIG_CLEANUP = "config_cleanup"  # 配置清理


#: 交互类任务（周期 1s）；其余用 5s
INTERACTIVE_KINDS: frozenset[TaskKind] = frozenset(
    {TaskKind.DUE, TaskKind.UNKNOWN_CALL}
)


@dataclass
class ModuleScanState:
    """单个模块的扫描状态（含退避）。"""

    module: ModuleName
    consecutive_failures: int = 0
    next_run_at: float = 0.0
    last_error_type: str | None = None

    def backoff_seconds(self) -> float:
        """指数退避：2, 4, 8, ... 上限 120 秒。"""
        if self.consecutive_failures <= 0:
            return 0.0
        return min(BACKOFF_BASE_SECONDS * (2 ** (self.consecutive_failures - 1)), BACKOFF_MAX_SECONDS)

    def record_success(self) -> None:
        self.consecutive_failures = 0
        self.last_error_type = None

    def record_failure(self, error_type: str) -> None:
        self.consecutive_failures += 1
        self.last_error_type = error_type


class ScanPort(Protocol):
    """模块扫描端口。**由各模块 infrastructure 实现**，control 只依赖接口。

    这样 control 不会 import 任何模块内部实现，符合「禁止跨模块 SQL」。
    """

    async def scan(
        self, kind: TaskKind, *, limit: int, lease_id: str
    ) -> int:
        """扫描并处理一批，返回处理条数。**必须幂等**。"""
        ...


@dataclass
class ControlLoop:
    """control 主循环。

    - 每轮遍历模块注册表
    - 单模块失败只影响自己（退避），不拖停全循环
    - 每轮有处理预算上限
    """

    settings: Settings
    ports: dict[ModuleName, ScanPort] = field(default_factory=dict)
    #: Outbox 投递泵（``runtime/outbox_pump.py``）。``None`` = 不投递。
    #:
    #: **为什么挂在 control 上**：`24` §16 说 control 是唯一的 Outbox 调度器；
    #: 而 ``scan_ports._scan_outbox`` 只回收租约、不投递。没有这个字段时
    #: 全仓没有任何代码把 outbox 事件真正送出去（UE-port-24）。
    outbox: "OutboxPump | None" = None
    #: 生产签署配置闸门。快照过期即**停 Outbox 投递**（=停新准入），
    #: 但保留扫描类的原单/超时回收——那是「保已接受原单安全维护」，不能一起停。
    signed_config: Any | None = None
    states: dict[ModuleName, ModuleScanState] = field(default_factory=dict)
    lease_id: str = ""
    _stop: asyncio.Event | None = field(default=None, repr=False)
    _rounds: int = 0
    _total_processed: int = 0
    _outbox_sent: int = 0
    _outbox_failed: int = 0

    def __post_init__(self) -> None:
        import secrets

        if not self.lease_id:
            self.lease_id = secrets.token_hex(16)
        for m in ModuleName:
            self.states.setdefault(m, ModuleScanState(module=m))
        # 不在这里建 Event：dataclass 构造可能发生在无运行 loop 时，
        # asyncio.Event() 会绑定当时（或未来的）loop，Python 3.12 下跨 loop 会报错。
        # 惰性到首次使用时在**当前** loop 上创建。

    @property
    def stop_event(self) -> asyncio.Event:
        """惰性创建停止事件（绑定首次访问时的运行 loop）。"""
        if self._stop is None:
            self._stop = asyncio.Event()
        return self._stop

    # ---------------- 单轮 ----------------

    async def run_once(self, *, budget: int = DEFAULT_BATCH_BUDGET) -> int:
        """跑一轮。返回本轮处理总数。

        预算按模块均分；某模块失败不消耗别人的预算（各自独立计数）。
        """
        now = time.monotonic()
        processed_this_round = 0

        for module in ModuleName:
            state = self.states[module]

            # 退避中，跳过
            if now < state.next_run_at:
                continue

            port = self.ports.get(module)
            if port is None:
                # 该模块未注册扫描端口（S1 前全部如此），静默跳过
                continue

            for kind in TaskKind:
                if self.stop_event.is_set():
                    break
                try:
                    n = await port.scan(kind, limit=budget, lease_id=self.lease_id)
                    processed_this_round += n
                    state.record_success()
                except Exception as exc:  # noqa: BLE001
                    # 单模块/单类型失败：记退避，不中断其它模块
                    state.record_failure(type(exc).__name__)
                    state.next_run_at = time.monotonic() + state.backoff_seconds()
                    log.warning(
                        "模块扫描失败，已退避",
                        extra=log_extra(
                            event_name="control.scan.failed",
                            error_type=type(exc).__name__,
                            error_site=f"control.{module.value}.{kind.value}",
                        ),
                    )
                    break  # 该模块本轮放弃，转下一个模块

        self._rounds += 1
        self._total_processed += processed_this_round

        # ---- Outbox 投递（每轮一次，与扫描同一节拍）----
        # 放在扫描之后：本轮刚写的 outbox 事件下一轮才投（至少一次、可延迟），
        # 但"卡住的事件"每轮都有机会被送出，不会饿死。
        #
        # 签署快照过期就停投递（§12.2「过期停止受影响新准入」）：投递=把新任务
        # 送进 Celery，属新准入；上面那些扫描（原单/超时回收）必须继续。
        if self.signed_config is not None and not self.signed_config.is_usable():
            log.warning(
                "签署配置快照不可用，暂停 Outbox 投递（新准入已停，原单维护继续）",
                extra=log_extra(
                    event_name="control.outbox.paused",
                    safe_reason="signed_config_unusable",
                ),
            )
            return processed_this_round

        await self._pump_outbox()

        return processed_this_round

    async def _pump_outbox(self) -> None:
        """投一轮 Outbox。**异常绝不拖停扫描循环**。

        事件投递失败会让 ``mark_failed`` 自己记 attempts，超限转 ``dead``；
        但「泵本身坏了」（DB 断连、broker 不可达）不能连累
        「超时调用回收」这类救命扫描——所以这里只记日志。
        """
        if self.outbox is None or self.stop_event.is_set():
            return
        try:
            stats = await self.outbox.pump_once()
        except Exception as exc:  # noqa: BLE001 - 见 docstring
            self._outbox_failed += 1
            log.warning(
                "outbox 投递轮次失败",
                extra=log_extra(
                    event_name="control.outbox.failed",
                    error_type=type(exc).__name__,
                ),
            )
            return
        self._outbox_sent += int(stats.get("sent", 0))
        self._outbox_failed += int(stats.get("failed", 0)) + int(stats.get("dead", 0))

    # ---------------- 主循环 ----------------

    async def run_forever(self, *, period: float = DEFAULT_PERIOD_SECONDS) -> None:
        """主循环直到收到停止信号。"""
        log.info(
            "control 启动",
            extra=log_extra(event_name="control.startup"),
        )
        while not self.stop_event.is_set():
            started = time.monotonic()
            try:
                await self.run_once()
            except Exception as exc:  # noqa: BLE001
                # 单轮整体失败也不能让进程死掉
                log.error(
                    "control 轮次异常",
                    extra=log_extra(
                        event_name="control.round.failed",
                        error_type=type(exc).__name__,
                    ),
                )

            elapsed = time.monotonic() - started
            # 固定节拍：不足 period 就补睡；超了立刻下一轮（不累积）
            sleep_for = max(0.0, period - elapsed)
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=sleep_for)
            except TimeoutError:
                pass

        log.info(
            "control 停止",
            extra=log_extra(event_name="control.shutdown"),
        )

    def request_stop(self) -> None:
        self.stop_event.set()

    @property
    def stats(self) -> dict[str, int | str]:
        """状态快照（供 /internal/metrics）。键集合固定。"""
        return {
            "lease_id": self.lease_id,
            "rounds": self._rounds,
            "total_processed": self._total_processed,
            "modules_registered": len(self.ports),
            "modules_in_backoff": sum(
                1 for s in self.states.values() if s.consecutive_failures > 0
            ),
            "outbox_registered": 0 if self.outbox is None else 1,
            "outbox_sent": self._outbox_sent,
            "outbox_failed": self._outbox_failed,
        }


def _metrics_heartbeat(settings: Settings, loop: ControlLoop) -> Heartbeat:
    """control 的 10 秒心跳：原子重写自身 ``.prom``（空闲也写）。

    ``probe_status`` 由 ``stats`` 派生而不是新造指标名：登记表（`59` §3.6）没有
    control 计数器行，未登记前不发明新指标名。
    """

    def _beat() -> None:
        stats = loop.stats
        if int(stats["modules_in_backoff"]):
            status = "degraded"
        elif int(stats["modules_registered"]) == 0:
            # 一个扫描端口都没装配 = 采样不出结论，报 unknown，不报 ok
            status = "unknown"
        else:
            status = "ok"
        write_workload_prom(settings, probe_status=status)

    return Heartbeat(settings, _beat)


async def _main() -> None:
    """control 进程入口（``python -m sparkrise.runtime.control``）。"""
    settings = get_settings()

    if settings.workload is not Workload.CONTROL:
        raise RuntimeError(
            f"control 只能以 control workload 启动，当前 {settings.workload.value}"
        )

    # 生产：先取并验签签署配置（§12.2 首次无有效快照拒业务启动），
    # 且在建 Engine/扫描端口之前——没有有效快照就不该调度任何原单。
    gate = None
    if settings.environment is Environment.PRODUCTION:
        from sparkrise.common.config.bootstrap import load_signed_config

        gate = await load_signed_config(settings)
        gate.start_refresh()  # 到期前自动续期；control 有自己的 async 主循环，挂得住

    # 显式配置了 log_dir（部署侧 /app/logs）→ 同时写 <workload>.log 供 Alloy 采；
    # 未配置只写 stdout（与 dev 兼容）。
    configure_logging(
        settings,
        log_dir=Path(settings.log_dir) if settings.log_dir else None,
    )

    loop = ControlLoop(settings=settings, signed_config=gate)
    # **装配各模块的 ScanPort**：由 scan_ports.build_ports 负责，
    # 本文件不 import 任何业务模块（保持依赖方向干净）。
    from sparkrise.common.db import build_engine
    from sparkrise.runtime.scan_ports import build_ports

    engine = build_engine(settings)
    loop.ports.update(build_ports(engine))
    log.info(
        "control 扫描端口已装配",
        extra=log_extra(
            event_name="control.ports.ready",
            safe_reason=str(len(loop.ports)),
        ),
    )

    # **Outbox 投递泵**：没有它，各模块写进 *_outbox_event 的事件永不投递
    # （UE-port-24）。构造失败不阻塞 control 启动——扫描与超时回收更重要。
    from sparkrise.runtime.outbox_pump import build_outbox_pump

    loop.outbox = build_outbox_pump(engine)
    log.info(
        "outbox 投递泵已装配" if loop.outbox is not None else "outbox 投递泵未装配（事件将停在 pending）",
        extra=log_extra(
            event_name="control.outbox.ready",
            safe_reason="on" if loop.outbox is not None else "off",
        ),
    )

    # 优雅停止：SIGTERM/SIGINT 后完成当前轮再退出
    stop_event = asyncio.Event()

    # 自身 .prom：`24` §20 要求 control 原子写自身 textfile，**不**新开
    # HTTP 暴露/Nacos 注册/诊断 DB 池——所以这里只在已有主循环旁边挂一个
    # 10 秒心跳（D-16），复用 `stats` 快照。
    heartbeat = _metrics_heartbeat(settings, loop)
    heartbeat.start()

    def _handle(sig: int) -> None:
        log.info(
            "收到停止信号",
            extra=log_extra(event_name="control.signal", http_status=sig),
        )
        loop.request_stop()
        stop_event.set()

    loop_ = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop_.add_signal_handler(sig, _handle, sig)
        except NotImplementedError:  # Windows 不支持
            signal.signal(sig, lambda s, _f: _handle(s))

    runner = asyncio.create_task(loop.run_forever())
    try:
        await stop_event.wait()
        await asyncio.wait_for(runner, timeout=30)
    finally:
        heartbeat.stop()
        if gate is not None:
            await gate.stop_refresh()

    # 释放 bridge 与 engine
    await engine.dispose()
    get_bridge().shutdown()


def main() -> None:
    asyncio.run(_main())


if __name__ == "__main__":
    main()
