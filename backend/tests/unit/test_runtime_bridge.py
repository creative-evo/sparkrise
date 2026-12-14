"""``runtime.role_registry`` 与 ``runtime.async_bridge`` 测试。

重点验证 `24` §15.1 的硬约束：

**role_registry**
- 6 个 worker、14 OS 进程、6 执行槽、18 DB 池
- 父进程池恒 0
- 每个 worker 消费的队列数正确

**async_bridge**
- 同进程复用同一 loop（不每任务 ``asyncio.run``）
- contextvars 不跨任务泄漏
- soft timeout → ``TaskCancelled``
- 残留任务被清理（上一用户的后台 task 留不到下一请求）
- 清理有界 5 秒
"""

from __future__ import annotations

import asyncio
import contextvars
import time

import pytest

from sparkrise.common.config.settings import Workload
from sparkrise.runtime.async_bridge import (
    CLEANUP_TIMEOUT_SECONDS,
    AsyncBridge,
    TaskCancelled,
)
from sparkrise.runtime.role_registry import (
    EXPECTED_DB_POOL_CEILING,
    EXPECTED_EXECUTION_SLOTS,
    EXPECTED_OS_PROCESSES,
    NON_WORKER_ROLES,
    WORKER_ROLES,
    celery_argv,
    role_for,
    total_db_pool,
    total_os_processes,
    total_slots,
)


class TestRoleRegistry:
    def test_six_workers(self) -> None:
        assert len(WORKER_ROLES) == 6

    def test_os_processes_14(self) -> None:
        """`24` §15.1：14 业务 OS 进程 = 2 + 6×2。"""
        assert total_os_processes() == EXPECTED_OS_PROCESSES == 14

    def test_execution_slots_6(self) -> None:
        assert total_slots() == EXPECTED_EXECUTION_SLOTS == 6

    def test_db_pool_ceiling_18(self) -> None:
        """18 = web 4 + control 2 + 6 worker × 2。"""
        assert total_db_pool() == EXPECTED_DB_POOL_CEILING == 18

    def test_parent_pool_always_zero(self) -> None:
        """`24` §15.1：父 worker 不创建 Engine/Session。"""
        for role in WORKER_ROLES:
            assert role.parent_db_pool == 0, f"{role.workload.value} 父池应为 0"

    def test_concurrency_always_one(self) -> None:
        """所有 worker 固定 ``-c 1``，不用 autoscale/threads。"""
        for role in WORKER_ROLES:
            assert role.concurrency == 1

    def test_child_pool_two(self) -> None:
        for role in WORKER_ROLES:
            assert role.child_db_pool == 2

    def test_each_worker_has_processes(self) -> None:
        """父 + 子 = 2。"""
        for role in WORKER_ROLES:
            assert role.total_os_processes == 2

    def test_non_worker_roles(self) -> None:
        assert NON_WORKER_ROLES[Workload.WEB] == 4
        assert NON_WORKER_ROLES[Workload.CONTROL] == 2

    @pytest.mark.parametrize(
        ("workload", "expected_queues"),
        [
            (Workload.WORKER_INTERACTIVE_COORDINATOR, 1),
            (Workload.WORKER_INTERACTIVE_PROVIDER, 1),
            (Workload.WORKER_BATCH_COORDINATOR, 5),
            (Workload.WORKER_BATCH_PROVIDER, 1),
            (Workload.WORKER_MEDIA, 3),
            (Workload.WORKER_INTEGRATION, 2),
        ],
    )
    def test_queues_per_worker(self, workload: Workload, expected_queues: int) -> None:
        role = role_for(workload)
        assert role is not None
        assert len(role.queues) == expected_queues

    def test_role_for_web_returns_none(self) -> None:
        assert role_for(Workload.WEB) is None
        assert role_for(Workload.CONTROL) is None

    def test_celery_argv_has_required_flags(self) -> None:
        role = role_for(Workload.WORKER_MEDIA)
        assert role is not None
        argv = celery_argv(role, environment="dev", instance_id="i1")
        assert "-P" in argv and argv[argv.index("-P") + 1] == "prefork"
        assert "-c" in argv and argv[argv.index("-c") + 1] == "1"
        # -Q 只列本 workload 的队列（3 个）
        q_idx = argv.index("-Q")
        queues = argv[q_idx + 1].split(",")
        assert len(queues) == 3
        assert all(q.startswith("sr.task.v1.dev.") for q in queues)

    def test_celery_argv_nodename_contains_env_and_workload(self) -> None:
        role = role_for(Workload.WORKER_INTEGRATION)
        assert role is not None
        argv = celery_argv(role, environment="production", instance_id="n1")
        nodename = argv[argv.index("-n") + 1]
        assert "production" in nodename
        assert "worker-integration" in nodename


class TestAsyncBridgeLoopReuse:
    """核心：**不能**每任务 ``asyncio.run`` 后复用旧 AsyncEngine。"""

    @pytest.fixture()
    def bridge(self) -> object:
        b = AsyncBridge()
        yield b
        b.shutdown()

    def test_same_loop_reused(self, bridge: AsyncBridge) -> None:
        assert bridge.ensure_loop().loop is bridge.ensure_loop().loop

    def test_tasks_run_on_same_loop(self, bridge: AsyncBridge) -> None:
        main_loop = bridge.ensure_loop().loop

        async def which_loop() -> object:
            return asyncio.get_running_loop()

        assert bridge.run(which_loop()) is main_loop
        assert bridge.run(which_loop()) is main_loop

    def test_task_count_increments(self, bridge: AsyncBridge) -> None:
        async def noop() -> None:
            return None

        assert bridge.stats["task_count"] == 0
        bridge.run(noop())
        bridge.run(noop())
        assert bridge.stats["task_count"] == 2

    def test_shutdown_clears_state(self, bridge: AsyncBridge) -> None:
        bridge.ensure_loop()
        bridge.shutdown()
        assert bridge.stats["initialized"] is False


class TestAsyncBridgeContextVars:
    def test_contextvar_does_not_leak(self) -> None:
        """上一任务设的 ContextVar 不能污染下一任务。"""
        bridge = AsyncBridge()
        cv: contextvars.ContextVar[str] = contextvars.ContextVar("t", default="clean")

        async def pollute() -> str:
            cv.set("polluted")
            return cv.get()

        async def read() -> str:
            return cv.get()

        assert bridge.run(pollute()) == "polluted"
        assert bridge.run(read()) == "clean"
        bridge.shutdown()


class TestAsyncBridgeTimeout:
    def test_soft_timeout_raises_task_cancelled(self) -> None:
        bridge = AsyncBridge()

        async def slow() -> None:
            await asyncio.sleep(5)

        with pytest.raises(TaskCancelled, match="soft timeout"):
            bridge.run(slow(), soft_timeout=0.2)
        bridge.shutdown()

    def test_no_timeout_completes(self) -> None:
        bridge = AsyncBridge()

        async def quick() -> str:
            return "ok"

        assert bridge.run(quick(), soft_timeout=5.0) == "ok"
        bridge.shutdown()


class TestAsyncBridgePendingCleanup:
    """上一用户的后台 task 不能留到下一个请求（`24` §15.1）。"""

    def test_leaked_task_cancelled(self) -> None:
        bridge = AsyncBridge()

        async def spawn() -> None:
            asyncio.create_task(asyncio.sleep(100), name="LEAKED")
            return None

        async def inspect() -> list[str]:
            cur = asyncio.current_task()
            return [
                t.get_name()
                for t in asyncio.all_tasks()
                if not t.done() and t is not cur
            ]

        bridge.run(spawn())
        assert bridge.run(inspect()) == [], "残留任务未被清理"
        bridge.shutdown()


class TestAsyncBridgeBoundedCleanup:
    def test_cleanup_bounded_to_5s(self) -> None:
        """清理有界 5 秒，不阻塞退出（`24` §15.1）。"""
        bridge = AsyncBridge()

        async def noop() -> None:
            return None

        async def never_finishes() -> None:
            await asyncio.sleep(100)

        t0 = time.monotonic()
        bridge.run(noop(), on_cleanup=never_finishes)
        elapsed = time.monotonic() - t0

        assert elapsed < CLEANUP_TIMEOUT_SECONDS + 2.0, f"耗时 {elapsed:.1f}s 超界"
        assert elapsed >= CLEANUP_TIMEOUT_SECONDS - 0.5, "应等满超时才放弃"
        bridge.shutdown()

    def test_cleanup_error_does_not_raise(self) -> None:
        """清理异常不能吞掉任务结果，也不能抛给调用方。"""
        bridge = AsyncBridge()

        async def ok() -> str:
            return "result"

        async def bad_cleanup() -> None:
            raise RuntimeError("cleanup broke")

        assert bridge.run(ok(), on_cleanup=bad_cleanup) == "result"
        bridge.shutdown()
