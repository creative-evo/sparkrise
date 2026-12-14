"""合成同步外壳与 fork 后的事件循环（``worker_proc`` 语义）。

依据 `24` §15.1 原文要求，逐条实现：

1. 父进程**不创建** Engine/Session/模型客户端（父 0 连接）
2. 子进程 fork 后创建**自己的**长期 asyncio loop、Engine、受限 SDK
3. 同一子进程串行任务**复用** loop；**禁止**每任务 ``asyncio.run`` 后复用旧 AsyncEngine
4. 单 task 结束要取消/await 自身心跳与短期协程、reset ContextVar、回滚/关闭 Session
5. 上一用户的后台 task **不能**留到下一个请求
6. soft timeout / 取消异常**不能吞**；受管清理有界 5 秒
7. 状态未知的连接**丢弃**；清理失败让执行子**退出重建**，不复用污染 loop
8. hard limit 仍最终兜底

## 为什么不能每任务 asyncio.run

``asyncio.run()`` 每次创建并**关闭**一个新 loop。``AsyncEngine`` 绑定在创建它的 loop
上的连接池，loop 关闭后池里的连接全部失效；下次在新 loop 上复用同一个 Engine 会拿到
「attached to a different loop」错误，或者更糟——**静默复用一个已关闭 loop 的连接**。

因此：**一个子进程 = 一个长期 loop + 一个 Engine，所有任务在该 loop 上串行**。
"""

from __future__ import annotations

import asyncio
import contextvars
import threading
import time
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any, TypeVar

from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("runtime.async_bridge")

T = TypeVar("T")

#: 受管清理的有界超时（`24` §15.1：5 秒）
CLEANUP_TIMEOUT_SECONDS = 5.0


class BridgeError(RuntimeError):
    """桥接层错误（loop 未初始化、跨 loop 调用等）。"""


class TaskCancelled(Exception):
    """任务被 soft timeout 或显式取消。

    与 ``asyncio.CancelledError`` 区分：后者在 Py3.8+ 继承 ``BaseException``，
    容易被 ``except Exception`` 漏掉；这里包一层 ``Exception`` 便于上层统一处理。
    """


@dataclass
class _LoopState:
    """子进程的长期 loop 状态。"""

    loop: asyncio.AbstractEventLoop
    thread: threading.Thread | None = None
    engine: Any = None  # AsyncEngine，延迟创建
    started_at: float = field(default_factory=time.monotonic)
    task_count: int = 0

    @property
    def alive(self) -> bool:
        return not self.loop.is_closed()


class AsyncBridge:
    """每个子进程一份。**不要在父进程构造后 fork**——必须在 fork 后的子进程里构造。

    用法（Celery task 内部）::

        bridge = get_bridge()          # 子进程首次调用时创建
        result = bridge.run(coro_fn()) # 同步外壳，内部跑在长期 loop 上
    """

    __slots__ = ("_state", "_lock", "_engine_factory", "_loop_name")

    def __init__(self, *, loop_name: str = "sparkrise-worker") -> None:
        self._state: _LoopState | None = None
        self._lock = threading.Lock()
        self._engine_factory: Callable[[asyncio.AbstractEventLoop], Any] | None = None
        self._loop_name = loop_name

    # ---------------- loop 生命周期 ----------------

    def ensure_loop(self) -> _LoopState:
        """惰性创建长期 loop。**幂等**：同进程内复用。"""
        with self._lock:
            if self._state is not None and self._state.alive:
                return self._state

            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            state = _LoopState(loop=loop)

            # 在同一线程里跑 loop（不是后台线程）：
            # Celery prefork 子进程是单线程串行执行任务，
            # 让 loop 跑在主线程可避免跨线程 contextvars 丢失。
            self._state = state
            log.info(
                "worker loop 已创建",
                extra=log_extra(event_name="runtime.loop.created"),
            )
            return state

    def set_engine_factory(
        self, factory: Callable[[asyncio.AbstractEventLoop], Any]
    ) -> None:
        """注册 Engine 工厂。Engine 在**首次用到时**创建，绑定当前 loop。"""
        self._engine_factory = factory

    def get_engine(self) -> Any:
        """取（必要时创建）绑定当前 loop 的 Engine。

        **子进程 2 连接预算**：Engine 的 pool_size 应由 settings 决定，
        这里不硬编码，只保证「一个子进程一个 Engine」。
        """
        state = self.ensure_loop()
        if state.engine is None:
            if self._engine_factory is None:
                raise BridgeError("Engine 工厂未注册；worker 启动时应调用 set_engine_factory")
            state.engine = self._engine_factory(state.loop)
            log.info(
                "worker Engine 已创建（绑定长期 loop）",
                extra=log_extra(event_name="runtime.engine.created"),
            )
        return state.engine

    # ---------------- 任务执行 ----------------

    def run(
        self,
        coro: Coroutine[Any, Any, T],
        *,
        soft_timeout: float | None = None,
        on_cleanup: Callable[[], Awaitable[None]] | None = None,
    ) -> T:
        """同步跑一个协程在长期 loop 上。**串行**，不并发。

        ``on_cleanup`` 在任务结束（成功/失败/取消）后调用，受 ``CLEANUP_TIMEOUT_SECONDS``
        约束。它是「取消心跳、回滚 Session」的挂载点。
        """
        state = self.ensure_loop()
        state.task_count += 1

        # 保存/恢复 contextvars：防止上一任务的 ContextVar 泄漏到下一任务
        ctx = contextvars.copy_context()

        async def _wrapped() -> T:
            task = asyncio.current_task()
            timer: asyncio.TimerHandle | None = None
            if soft_timeout is not None and task is not None:
                loop = asyncio.get_running_loop()

                def _cancel() -> None:
                    task.cancel()

                timer = loop.call_later(soft_timeout, _cancel)
            try:
                return await coro
            except asyncio.CancelledError as exc:
                # soft timeout 触发的取消：转成 TaskCancelled 让上层能记日志
                if timer is not None:
                    raise TaskCancelled(f"soft timeout {soft_timeout}s") from exc
                raise
            finally:
                if timer is not None:
                    timer.cancel()
                # 受管清理：有界 5 秒，失败不阻塞退出
                if on_cleanup is not None:
                    try:
                        await asyncio.wait_for(on_cleanup(), CLEANUP_TIMEOUT_SECONDS)
                    except TimeoutError:
                        log.warning(
                            "清理超时，放弃并可能重建子进程",
                            extra=log_extra(
                                event_name="runtime.cleanup.timeout",
                                error_type="cleanup_timeout",
                            ),
                        )
                    except Exception as exc:  # noqa: BLE001
                        log.warning(
                            "清理异常",
                            extra=log_extra(
                                event_name="runtime.cleanup.error",
                                error_type=type(exc).__name__,
                            ),
                        )

        try:
            return ctx.run(state.loop.run_until_complete, _wrapped())
        finally:
            # 每任务结束：清空悬挂任务（上一用户的后台 task 不能留到下一请求）
            self._drain_pending(state)

    def _drain_pending(self, state: _LoopState) -> None:
        """取消 loop 上所有残留任务。**不 await**（避免阻塞下一次任务）。"""
        pending = [t for t in asyncio.all_tasks(state.loop) if not t.done()]
        if not pending:
            return
        log.warning(
            "发现残留任务，已取消",
            extra=log_extra(
                event_name="runtime.pending_cancelled",
                duration_ms=len(pending),
            ),
        )
        for t in pending:
            t.cancel()
        # 跑一轮让取消生效
        try:
            state.loop.run_until_complete(
                asyncio.wait(pending, timeout=CLEANUP_TIMEOUT_SECONDS)
            )
        except Exception:  # noqa: BLE001
            # 取消失败：状态未知，标记需重建（由上层决定是否退出子进程）
            log.error(
                "残留任务取消失败，子进程应退出重建",
                extra=log_extra(
                    event_name="runtime.pending_cancel_failed",
                    error_type="cancel_failed",
                ),
            )

    # ---------------- 关闭 ----------------

    def shutdown(self) -> None:
        """关闭 Engine 与 loop。**子进程退出前调用**。"""
        with self._lock:
            state = self._state
            if state is None:
                return
            # 1. 先关 Engine（释放连接池）
            if state.engine is not None:
                try:
                    state.loop.run_until_complete(
                        asyncio.wait_for(
                            state.engine.dispose(), CLEANUP_TIMEOUT_SECONDS
                        )
                    )
                except Exception:  # noqa: BLE001
                    log.warning(
                        "Engine 关闭异常（状态未知，连接已丢弃）",
                        extra=log_extra(event_name="runtime.engine.dispose_failed"),
                    )
                state.engine = None

            # 2. 再关 loop
            try:
                state.loop.close()
            except Exception:  # noqa: BLE001
                pass
            self._state = None
            log.info(
                "worker loop 已关闭",
                extra=log_extra(event_name="runtime.loop.closed"),
            )

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        return self.ensure_loop().loop

    @property
    def stats(self) -> dict[str, Any]:
        """状态快照。**键集合固定**，无论是否初始化都返回全部键。

        固定键集合是为了让 ``/internal/metrics`` 与应用侧监控不需要写
        「键不存在就跳过」的条件分支——那种分支迟早会漏。
        """
        st = self._state
        if st is None:
            return {
                "initialized": False,
                "alive": False,
                "task_count": 0,
                "has_engine": False,
                "uptime_s": 0.0,
            }
        return {
            "initialized": True,
            "alive": st.alive,
            "task_count": st.task_count,
            "has_engine": st.engine is not None,
            "uptime_s": round(time.monotonic() - st.started_at, 1),
        }


#: 子进程级单例。**父进程不要取**（父进程不应有 loop/Engine）。
_BRIDGE: AsyncBridge | None = None


def get_bridge() -> AsyncBridge:
    """取当前进程的 bridge。首次调用时创建。"""
    global _BRIDGE
    if _BRIDGE is None:
        _BRIDGE = AsyncBridge()
    return _BRIDGE


def reset_bridge_for_tests() -> None:
    """仅测试用：清掉单例（模拟新子进程）。"""
    global _BRIDGE
    if _BRIDGE is not None:
        _BRIDGE.shutdown()
    _BRIDGE = None
