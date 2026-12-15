"""worker 子进程启动装配：DB Engine + 跨模块端口（部署侧 bootstrap）。

## 修的缺陷

`deploy/compose.app.yml` 用 ``celery -A sparkrise.runtime.celery_app:celery_app
worker`` 起 worker —— Celery 只 **import 模块** 就开工，仓内没有任何代码在
启动时执行装配：

| 注入点 | 缺陷期 | 后果 |
| --- | --- | --- |
| ``AsyncBridge.set_engine_factory`` | 零调用 | 每个需要 DB 的任务抛 ``BridgeError("Engine 工厂未注册")`` |
| ``runtime.tasks.set_ports_factory`` | 零调用 | 生成任务成功后拿不到点数端口 → 结算显式 503 |

本文件补上这段装配，由 ``runtime/celery_app.py`` 在 ``worker_process_init``
信号上转发（为什么在那个信号上，见该文件里的注释）。

## 为什么装配放 app/ 而不是 runtime/

``AGENTS.md``：``runtime/`` 不得依赖业务模块（架构测试
``tests/architecture/test_module_boundary.py::TestRuntimeIndependence``）。
装端口要 ``new`` account / production 的适配器，那是**装配层**的活。所以
``runtime/`` 只暴露 ``set_engine_factory`` / ``set_ports_factory`` 两个注入点，
接线在本文件——与 ``app/lifespan.py`` 给 web 进程做的同一件事。

## 失败必须显式

``AGENTS.md``「不用 stub 冒验」。装配失败（Engine 造不出来、端口适配器
构造不出来、配置缺失）时**抛** :class:`WorkerBootstrapError` 让子进程退出，
而不是带着「没有 Engine」的状态去消费队列——那种状态下每个任务都会失败，
但没有任何一处说明原因（正是本次要修的缺陷）。运维看得到 crash，才能修配置。

DB *可达性* 是另一回事：探测失败只记 ERROR，不退出子进程。理由与
``app/lifespan.py`` 一致——DB 短暂不可用不该变成崩溃循环；此时任务会以真实
连接错误失败（依然显式，不会静默成功），DB 恢复后 worker 自愈。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sparkrise.common.config.settings import Environment, Settings, Workload, get_settings
from sparkrise.common.db import build_engine
from sparkrise.common.observability.logging import (
    get_logger,
    log_extra,
)
from sparkrise.common.observability.textfile import (
    child_bootstrap_pid,
    mark_child_bootstrapped,
    write_workload_prom,
)
from sparkrise.runtime.heartbeat import Heartbeat

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.ext.asyncio import AsyncEngine

    from sparkrise.app.ports import Ports

log = get_logger("app.worker_bootstrap")

#: DB 可达性探测的超时（秒）。子进程启动不该被一个不可达的库挂住。
DB_PROBE_TIMEOUT_SECONDS = 5.0


class WorkerBootstrapError(RuntimeError):
    """worker 子进程装配失败。

    与「某个任务失败」区分：这是**进程级**装配错误，重试同一个任务不会好，
    必须修配置/发布。所以不吞、不降级，直接让子进程退出。
    """


@dataclass(frozen=True, slots=True)
class WorkerBootstrapState:
    """一次成功装配的结果（供日志/自检/测试断言）。"""

    pid: int
    workload: str
    environment: str
    #: ``ok`` / ``unreachable`` / ``skipped``
    db_probe: str
    elapsed_ms: int


#: 当前进程的装配结果；``None`` 表示**未装配**（每个 DB 任务都会失败）。
_STATE: WorkerBootstrapState | None = None

#: 最近一次装配失败的原因（只用于日志/自检，不参与判断）。
_LAST_ERROR: str | None = None

#: 生产签署配置闸门（§12.2）。``_SIGNED_CONFIG_ENFORCED`` 只有生产装配成功才置真，
#: 非生产保持 False —— 任务准入闸门不改变 dev/test 的既有行为。
_SIGNED_CONFIG: Any | None = None
_SIGNED_CONFIG_ENFORCED = False


class SignedConfigUnavailable(RuntimeError):
    """没有可用的已验签配置快照：**拒新任务**（§12.2 过期停新准入）。"""


def bootstrap_state() -> WorkerBootstrapState | None:
    """当前子进程的装配结果；``None`` = 没装过（任务会显式失败）。"""
    return _STATE


def last_bootstrap_error() -> str | None:
    """最近一次装配失败的原因（运维排查用）。"""
    return _LAST_ERROR


def signed_config() -> Any | None:
    """当前子进程的生产签署配置闸门（非生产为 None）。"""
    return _SIGNED_CONFIG


# ---------------------------------------------------------------------------
# 接线（可注入：单测用替身，生产用 build_engine + build_ports）
# ---------------------------------------------------------------------------


def install_worker_assembly(
    engine_factory: Callable[[asyncio.AbstractEventLoop], Any],
    *,
    ports_builder: Callable[[Any], Ports] | None = None,
    settings: Settings | None = None,
) -> AsyncEngine:
    """把 Engine 工厂与端口工厂装进 ``runtime`` 的两个注入点。

    这是**唯一**的接线点：web、worker、单测都走这里，避免出现
    「一份装配逻辑写两遍，改了一处漏了另一处」。

    ``ports_builder`` 缺省是 :func:`sparkrise.app.ports.build_ports`。

    ``settings`` 给出时**顺带注册 LLM 类外部能力**（``ai.provider`` /
    ``plan.generate`` / ``production.generate`` / ``viral.analyze`` /
    ``insight.report``，见 :mod:`sparkrise.app.provider_registry`）。缺省
    ``None`` = 不注册（单测里只关心 Engine/点数端口时不必造一份完整配置）。
    未配置时**不注册**，任务照旧抛 ``PortNotConfiguredError``——不是降级。

    返回**已创建但尚未连接**的 Engine（``create_async_engine`` 不做 I/O）：
    构造它就等于把「workload → 池大小」的预算校验跑了一遍，池参数配错
    在启动期就暴露，而不是在第一个任务里。

    端口在这里**立刻构造一次**：适配器构造是纯内存操作，但 import 路径、
    Protocol 实现、依赖注入都可能坏——在启动期坏掉是运维看得见的一条日志，
    在任务里坏掉是用户看到的一次 503。
    """
    from sparkrise.runtime import tasks as runtime_tasks
    from sparkrise.runtime.async_bridge import get_bridge

    builder = ports_builder
    if builder is None:
        from sparkrise.app.ports import build_ports

        builder = build_ports

    bridge = get_bridge()
    # ① Engine 工厂：先注册再取，取的过程就是「造一个锁死在本进程 loop 上的 Engine」
    bridge.set_engine_factory(engine_factory)
    engine = bridge.get_engine()

    # ② 端口：本进程只有一个 Engine，所以 Ports 是进程级单例，
    #    绑定这个 engine 构造一次即可（适配器无状态）。
    ports = builder(engine)
    runtime_tasks.set_ports_factory(lambda _engine: ports)

    # ③ 外部能力（LLM 类 5 个）：**按配置注册**，未配置就不注册。
    #    单独 try：外部能力缺失不是进程级故障（核心 CRUD 不依赖它），
    #    而 register_configured_ports 内部已按能力隔离异常，这里只是兜底。
    if settings is not None:
        try:
            from sparkrise.app.provider_registry import register_configured_ports

            register_configured_ports(settings)
        except Exception as exc:  # noqa: BLE001 - 不失联、不静默：记 ERROR 后继续
            log.error(
                "外部能力注册失败（相关能力保持未注册，调用时显式 PortNotConfiguredError）",
                extra=log_extra(
                    event_name="worker.bootstrap.providers_failed",
                    error_type=type(exc).__name__,
                ),
            )
    return engine


# ---------------------------------------------------------------------------
# worker 父进程：自身 .prom（`24` §20 / `59` §3.2 W-15）
# ---------------------------------------------------------------------------

#: 父进程心跳（模块级持有，避免被 GC；每进程只有一个）
_PARENT_HEARTBEAT: Heartbeat | None = None


def _alive_child_pids(worker: Any) -> set[int]:
    """父进程视角的子进程存活集合。

    Celery 的 prefork ``TaskPool`` 自身没有 ``processes`` 属性：真正的子进程列表在
    ``worker.pool._pool._pool``（billiard ``Pool._pool`` 是 ``WorkerProcess`` 列表，
    每个有 ``pid`` 与 ``is_alive()``）。只读这一层的旧实现永远拿到空集，会把
    正常 worker 误报成 ``child_alive=0`` / ``probe_status=failed``。

    兼容测试替身：也接受 ``worker.pool.processes``（dict 或可迭代）与
    ``worker.pool._pool`` 直接是进程列表的简化模型。
    """
    pool = getattr(worker, "pool", None)
    processes = getattr(pool, "processes", None)
    if processes is None:
        # billiard Pool._pool 才是进程列表；再套一层兼容测试替身
        processes = getattr(getattr(pool, "_pool", None), "_pool", None)
    if processes is None:
        processes = getattr(pool, "_pool", None)
    items = processes.items() if isinstance(processes, dict) else (
        (getattr(p, "pid", None), p) for p in (processes or [])
    )
    alive: set[int] = set()
    for pid, proc in items:
        if pid is None:
            continue
        try:
            if proc.is_alive():
                alive.add(int(pid))
        except Exception:  # noqa: BLE001 - 取不到的进程按"不可证存活"处理
            continue
    return alive


def start_parent_heartbeat(
    worker: Any, *, settings: Settings | None = None
) -> Heartbeat:
    """worker **父进程**的 10 秒心跳：原子重写自身 ``.prom``。

    - ``sr_worker_child_alive``：父综合 prefork 池的子进程存活（父是唯一能看到
      全部子进程的地方，不另把子进程当 workload）
    - ``sr_worker_bootstrap_ready``：子进程装配成功后写的 pid 证据是否落在存活
      集合里——**活着 ≠ 装配好了**
    - 父进程仍为 0 DB 连接（`24` §15.1）：这里只读内存里的池进程对象与一个
      pid 文件，不建 Engine/Session
    """
    global _PARENT_HEARTBEAT
    if _PARENT_HEARTBEAT is not None:
        return _PARENT_HEARTBEAT

    s = settings or get_settings()
    from sparkrise.runtime.role_registry import role_for

    role = role_for(s.workload)
    execution_slots = role.concurrency if role is not None else None

    def _beat() -> None:
        alive = _alive_child_pids(worker)
        bootstrapped = child_bootstrap_pid(s)
        child_alive = 1 if alive else 0
        bootstrap_ready = 1 if (bootstrapped is not None and bootstrapped in alive) else 0
        if not child_alive:
            # 停执行子但父存活：父心跳不得把这种情况盖成"健康"（`49` §7 验收点）
            status = "failed"
        elif not bootstrap_ready:
            status = "degraded"
        else:
            status = "ok"
        write_workload_prom(
            s,
            probe_status=status,
            child_alive=child_alive,
            bootstrap_ready=bootstrap_ready,
            execution_slots=execution_slots,
        )

    hb = Heartbeat(s, _beat)
    hb.start()
    _PARENT_HEARTBEAT = hb
    return hb


# ---------------------------------------------------------------------------
# worker 日志文件输出（`37` §13.1 / `59` D-13）
# ---------------------------------------------------------------------------

#: 当前进程是否已配置过 log.v1 文件输出（configure_logging 每进程只调一次）
_WORKER_FILE_LOGGING_READY = False


def _ensure_worker_file_logging(s: Settings) -> None:
    """配置了 ``log_dir`` 时，给 worker 的 root logger 挂一个 log.v1 文件 handler。

    ⚠️ 这里**不**调用 ``configure_logging``：它会把 root 的 handler 换成
    ``QueueHandler`` + ``StreamHandler(sys.stdout)``，而 Celery 的
    ``worker_redirect_stdouts`` 会把 ``sys.stdout`` 换成 logging 写入 →
    写 stdout 的 StreamHandler 又触发 celery.redirected 记录 → **无限自
    循环**（实测 worker 日志卷 5 万条 celery.redirected / 几十 MB）。
    所以只**增**一个 ``RotatingFileHandler``（log.v1 formatter）到 root，
    保留 Celery 自己的 stdout handler 不动。
    """
    global _WORKER_FILE_LOGGING_READY
    if _WORKER_FILE_LOGGING_READY or not s.log_dir:
        return
    from pathlib import Path

    from sparkrise.common.observability.logging import LogV1Formatter

    try:
        log_dir = Path(s.log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        from logging.handlers import RotatingFileHandler

        file_handler = RotatingFileHandler(
            log_dir / f"{s.workload.value}.log",
            maxBytes=s.log_file_size,
            backupCount=s.log_backup_count,
            encoding="utf-8",
        )
        file_handler.setFormatter(LogV1Formatter(s))
        root = logging.getLogger()
        # 幂等：绝不重复加同一路径的 handler（子进程重启/force 重装时）
        for h in list(root.handlers):
            if isinstance(h, RotatingFileHandler) and getattr(h, "baseFilename", None) == str(
                log_dir / f"{s.workload.value}.log"
            ):
                _WORKER_FILE_LOGGING_READY = True
                return
        root.addHandler(file_handler)
        if root.level > logging.INFO:
            root.setLevel(logging.INFO)
    except OSError:  # 日志目录不可写不得拦住 worker 装配
        return
    _WORKER_FILE_LOGGING_READY = True


# ---------------------------------------------------------------------------
# 生产入口：worker_process_init 调用
# ---------------------------------------------------------------------------


def bootstrap_worker_process(
    *,
    settings: Settings | None = None,
    probe_db: bool = True,
    force: bool = False,
) -> WorkerBootstrapState:
    """装配当前子进程。**幂等**：同进程重复调用只做第一次。

    :param probe_db: 是否做一次 ``SELECT 1`` 探测（单测关掉，避免等超时）
    :param force: 忽略已有结果再装一次（测试/热重连用）

    :raises WorkerBootstrapError: 装配失败（Engine/端口造不出来、workload 错）
    """
    global _STATE, _LAST_ERROR

    if _STATE is not None and not force:
        return _STATE

    started = time.monotonic()
    s = settings or get_settings()

    # 配置了 log_dir（部署侧 /app/logs）→ 启用 log.v1 文件输出（<workload>.log），
    # 供 Alloy loki.source.file 采受控 JSON 行（`59` D-13 不采 stdout）。
    # 每个子进程只配置一次（configure_logging 必须只调一次）。
    _ensure_worker_file_logging(s)

    # worker 只能以 worker workload 启动：以 web 装配会把池预算算成 4，
    # 六个 worker × 4 直接撞穿 MySQL max_connections（`24` §15.1）。
    if s.workload is Workload.WEB:
        msg = (
            f"worker 不能以 {s.workload.value} workload 装配："
            f"池预算与队列消费都不对，请检查 SPARKRISE_WORKLOAD"
        )
        _LAST_ERROR = msg
        log.error(
            "worker 装配拒绝执行",
            extra=log_extra(
                event_name="worker.bootstrap.rejected", error_type="workload_web"
            ),
        )
        raise WorkerBootstrapError(msg)

    # 生产：先取并验签签署配置（§12.2：首次无有效快照拒业务启动）。
    # 顺序在 Engine/端口之前——快照过不了，就不该先建连接池再开始消费队列。
    if s.environment is Environment.PRODUCTION:
        try:
            gate = _load_signed_config_blocking(s)
        except Exception as exc:  # noqa: BLE001 - 验签/失联/过期都是进程级错误
            _LAST_ERROR = f"{type(exc).__name__}: {exc}"
            log.error(
                "worker 签署配置校验失败：拒绝消费队列",
                extra=log_extra(
                    event_name="worker.bootstrap.signed_config_failed",
                    error_type=type(exc).__name__,
                ),
            )
            raise WorkerBootstrapError(
                f"worker 签署配置校验失败（{type(exc).__name__}）；"
                f"没有有效快照不允许消费队列（§12.2 fail-closed）"
            ) from exc
        _enable_signed_config(gate)

    try:
        engine = install_worker_assembly(
            lambda loop: build_engine(s, loop=loop),
            settings=s,
        )
    except Exception as exc:  # noqa: BLE001 - 任何装配异常都要转成显式的进程级错误
        _LAST_ERROR = f"{type(exc).__name__}: {exc}"
        log.error(
            "worker 子进程装配失败：需要 DB 的任务无法执行，子进程将退出",
            extra=log_extra(
                event_name="worker.bootstrap.failed",
                error_type=type(exc).__name__,
            ),
        )
        raise WorkerBootstrapError(
            f"worker 子进程装配失败（{type(exc).__name__}: {exc}）；"
            f"需要 DB 的任务一律无法执行，拒绝带病消费队列"
        ) from exc

    db_probe = _probe_db(engine) if probe_db else "skipped"
    elapsed_ms = int((time.monotonic() - started) * 1000)
    _STATE = WorkerBootstrapState(
        pid=os.getpid(),
        workload=s.workload.value,
        environment=s.environment.value,
        db_probe=db_probe,
        elapsed_ms=elapsed_ms,
    )
    _LAST_ERROR = None
    # 子进程的初始化证据：父进程据此区分"子活着"和"子已装配好"（`59` §3.2）
    mark_child_bootstrapped(s)
    log.info(
        f"worker 子进程装配完成（workload={s.workload.value}, db={db_probe}）",
        extra=log_extra(event_name="worker.bootstrap.ready", duration_ms=elapsed_ms),
    )
    return _STATE


def _load_signed_config_blocking(settings: Settings) -> Any:
    """在子进程的长期 loop 上跑一次签署配置校验（同步入口用）。"""
    from sparkrise.common.config.bootstrap import load_signed_config

    return _worker_loop().run_until_complete(load_signed_config(settings))


def _enable_signed_config(gate: Any) -> None:
    global _SIGNED_CONFIG, _SIGNED_CONFIG_ENFORCED
    _SIGNED_CONFIG, _SIGNED_CONFIG_ENFORCED = gate, True


def require_signed_config() -> None:
    """任务准入闸门：生产下没有可用签署快照就不许执行新任务（§12.2）。

    **为什么是「入口按需续期」而不是常驻后台任务**：``AsyncBridge.run`` 每次
    任务结束都会清空 loop 上的残留任务（防上一个用户的后台任务留到下一个请求），
    所以这个 loop 挂不住常驻刷新任务；另起守护线程又要在 prefork 子进程里新开
    并发面。折中就是这里：快照过期时**带冷却地试一次**续期，续不上就拒任务
    （到期即停新准入，不在过期快照上继续接活）。
    """
    if not _SIGNED_CONFIG_ENFORCED:
        return
    gate = _SIGNED_CONFIG
    if gate is None:
        raise SignedConfigUnavailable("生产 worker 未装配签署配置闸门")
    if gate.is_usable():
        return
    if not _worker_loop().run_until_complete(gate.ensure_usable()):
        raise SignedConfigUnavailable(
            "签署配置快照已过期且续期失败，拒绝执行新任务（§12.2 fail-closed）"
        )


def _probe_db(engine: Any) -> str:
    """跑一次 ``SELECT 1``。**失败只记 ERROR，不退出子进程**（见模块 docstring）。"""
    from sqlalchemy import text

    async def _query() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    try:
        loop = _worker_loop()
        loop.run_until_complete(
            asyncio.wait_for(_query(), DB_PROBE_TIMEOUT_SECONDS)
        )
    except Exception as exc:  # noqa: BLE001 - 探测失败不影响装配结论
        log.error(
            "worker 子进程 DB 探测失败（任务会以真实连接错误失败，DB 恢复后自愈）",
            extra=log_extra(
                event_name="worker.bootstrap.db_unreachable",
                error_type=type(exc).__name__,
            ),
        )
        return "unreachable"
    return "ok"


def _worker_loop() -> asyncio.AbstractEventLoop:
    """子进程长期 loop（与 ``AsyncBridge`` 同一个，禁止另起一个）。"""
    from sparkrise.runtime.async_bridge import get_bridge

    return get_bridge().loop


# ---------------------------------------------------------------------------
# 仅测试用
# ---------------------------------------------------------------------------


def reset_worker_bootstrap() -> None:
    """清掉装配结果与注入点，模拟「新子进程」或「未装配」。"""
    global _STATE, _LAST_ERROR, _SIGNED_CONFIG, _SIGNED_CONFIG_ENFORCED
    global _PARENT_HEARTBEAT
    from sparkrise.runtime import tasks as runtime_tasks
    from sparkrise.runtime.async_bridge import reset_bridge_for_tests

    runtime_tasks.reset_ports_factory()
    reset_bridge_for_tests()
    _STATE = None
    _LAST_ERROR = None
    _SIGNED_CONFIG = None
    _SIGNED_CONFIG_ENFORCED = False
    if _PARENT_HEARTBEAT is not None:
        _PARENT_HEARTBEAT.stop()
        _PARENT_HEARTBEAT = None
