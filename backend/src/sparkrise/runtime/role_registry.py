"""Worker 角色注册表（6 个 worker 的槽位、队列、连接预算）。

依据 `24` §15.1 表格逐行实现：

| workload | 进程/执行槽 | 应用DB池上限 |
| --- | --- | --- |
| web | 1 ASGI 进程 | 4 |
| control | 1 进程 | 2 |
| worker-interactive-coordinator | 1父＋1子，协调槽1 | 子2、父0 |
| worker-interactive-provider | 1父＋1子，模型槽1 | 子2、父0 |
| worker-batch-coordinator | 1父＋1子，协调槽1 | 子2、父0 |
| worker-batch-provider | 1父＋1子，模型槽1 | 子2、父0 |
| worker-media | 1父＋1子，Job协调槽1 | 子2、父0 |
| worker-integration | 1父＋1子，外部集成槽1 | 子2、父0 |

**硬约束（`24` §15.1）**
- 所有 worker 固定 ``-c 1``，**不用** autoscale/threads/gevent/eventlet/solo
- 父进程**不创建** Engine/Session/模型客户端（父 0 连接）
- 子进程 fork 后创建**自己的**长期 asyncio loop、Engine、受限 SDK
- 同一子进程串行任务**复用** loop；禁止每任务 ``asyncio.run`` 后复用旧 AsyncEngine
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from sparkrise.common.config.settings import Workload
from sparkrise.runtime.celery_app import QUEUE_REGISTRY, QueueSpec


class SlotKind(StrEnum):
    """执行槽类型（`24` §15.1「执行槽」列）。"""

    COORDINATION = "coordination"  # 协调槽：编排跨模块步骤
    MODEL = "model"  # 模型槽：占 AI 供应商配额
    JOB = "job"  # Job 槽：媒体/长任务
    INTEGRATION = "integration"  # 外部集成槽：平台调用


@dataclass(frozen=True, slots=True)
class WorkerRole:
    """单个 worker 的完整运行规格。"""

    workload: Workload
    slot_kind: SlotKind
    concurrency: int  # 恒为 1（24 §15.1）
    child_db_pool: int  # 子进程池；父进程恒 0
    parent_db_pool: int  # 恒 0（父不建 Engine）
    graceful_timeout: int  # 优雅关闭秒数
    description: str

    @property
    def queues(self) -> tuple[QueueSpec, ...]:
        """本 worker 消费的队列（由 registry 派生，不手写第二份）。"""
        return tuple(q for q in QUEUE_REGISTRY if q.workload is self.workload)

    @property
    def total_os_processes(self) -> int:
        """父 + 子 = 2（`24` §15.1：14 业务 OS 进程 = 2 + 6×2）。"""
        return 1 + self.concurrency


#: **唯一角色注册表**（`24` §15.1 六个 worker，逐行对照）。
#:
#: 注意不含 web 与 control——它们不是 Celery worker，见 ``NON_WORKER_ROLES``。
WORKER_ROLES: tuple[WorkerRole, ...] = (
    WorkerRole(
        workload=Workload.WORKER_INTERACTIVE_COORDINATOR,
        slot_kind=SlotKind.COORDINATION,
        concurrency=1,
        child_db_pool=2,
        parent_db_pool=0,
        graceful_timeout=90,
        description="conversation.turn 编排；不持模型 Key",
    ),
    WorkerRole(
        workload=Workload.WORKER_INTERACTIVE_PROVIDER,
        slot_kind=SlotKind.MODEL,
        concurrency=1,
        child_db_pool=2,
        parent_db_pool=0,
        graceful_timeout=60,
        description="ai.provider.interactive；持模型 Key、受预算约束",
    ),
    WorkerRole(
        workload=Workload.WORKER_BATCH_COORDINATOR,
        slot_kind=SlotKind.COORDINATION,
        concurrency=1,
        child_db_pool=2,
        parent_db_pool=0,
        graceful_timeout=300,
        description="asset.index/plan.plan/production.generation/insight.report/viral.viral 编排；不持模型 Key",
    ),
    WorkerRole(
        workload=Workload.WORKER_BATCH_PROVIDER,
        slot_kind=SlotKind.MODEL,
        concurrency=1,
        child_db_pool=2,
        parent_db_pool=0,
        graceful_timeout=300,
        description="ai.provider.batch；批量模型调用",
    ),
    WorkerRole(
        workload=Workload.WORKER_MEDIA,
        slot_kind=SlotKind.JOB,
        concurrency=1,
        child_db_pool=2,
        parent_db_pool=0,
        graceful_timeout=600,
        description="asset.parse/production.render/insight.import；Job 协调，不在进程内跑任意媒体代码",
    ),
    WorkerRole(
        workload=Workload.WORKER_INTEGRATION,
        slot_kind=SlotKind.INTEGRATION,
        concurrency=1,
        child_db_pool=2,
        parent_db_pool=0,
        graceful_timeout=120,
        description="distribution.publish/insight.sync 及固定 token_refresh",
    ),
)

#: 非 Celery worker 的两个服务（`24` §15.1 前两行）。
NON_WORKER_ROLES: dict[Workload, int] = {
    Workload.WEB: 4,  # 单 ASGI 进程，池 4
    Workload.CONTROL: 2,  # 单进程，池 2
}

#: 全局预算（`24` §15.1 末段：8 服务 / 14 OS 进程 / 6 执行槽 / 18 池）。
EXPECTED_APP_SERVICES = 8
EXPECTED_OS_PROCESSES = 14
EXPECTED_EXECUTION_SLOTS = 6
EXPECTED_DB_POOL_CEILING = 18


def role_for(workload: Workload) -> WorkerRole | None:
    """按 workload 取 worker 规格；web/control 返回 ``None``。"""
    for r in WORKER_ROLES:
        if r.workload is workload:
            return r
    return None


def total_db_pool() -> int:
    """全系统应用 DB 池上限（应 = 18）。"""
    web_control = sum(NON_WORKER_ROLES.values())
    workers = sum(r.child_db_pool for r in WORKER_ROLES)
    return web_control + workers


def total_slots() -> int:
    """执行槽总数（应 = 6：每个 worker 1 个槽）。"""
    return sum(r.concurrency for r in WORKER_ROLES)


def total_os_processes() -> int:
    """业务 OS 进程数（应 = 14 = web 1 + control 1 + 6×2）。"""
    return 2 + sum(r.total_os_processes for r in WORKER_ROLES)


def queue_coverage() -> dict[str, str]:
    """队列 → 消费它的 workload，用于校验 13 队列全覆盖。"""
    return {
        q.queue_name: q.workload.value
        for q in QUEUE_REGISTRY
    }


def celery_argv(role: WorkerRole, *, environment: str, instance_id: str) -> list[str]:
    """生成该 worker 的 Celery 启动参数（供 compose entrypoint 使用）。

    ``-P prefork -c 1`` 固定；``-Q`` 只列本 workload 的队列。
    """
    queues = ",".join(q.queue_name_for(environment) for q in role.queues)
    nodename = f"{environment}.{role.workload.value}.{instance_id}@%h"
    return [
        "celery",
        "-A",
        "sparkrise.runtime.celery_app:celery_app",
        "worker",
        "-P",
        "prefork",
        "-c",
        str(role.concurrency),
        "-Q",
        queues,
        "-n",
        nodename,
        "--loglevel=INFO",
        # 优雅关闭：等待在跑任务完成
        f"--time-limit={role.graceful_timeout}",
        "--without-gossip",
        "--without-mingle",
        "--without-heartbeat",
    ]
