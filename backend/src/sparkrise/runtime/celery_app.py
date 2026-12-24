"""Celery 应用（13 固定队列，Redis broker）。

依据 `24` §15.2 / §16.2 / §22：

**13 个固定队列**（12 个 logical owner/role 组合，不是 13 个 worker）::

    worker-media                  → asset.parse.media
    worker-batch-coordinator      → asset.index.batch
    worker-batch-coordinator      → plan.plan.batch
    worker-batch-coordinator      → production.generation.batch
    worker-media                  → production.render.media
    worker-integration            → distribution.publish.integration
    worker-integration            → insight.sync.integration
    worker-media                  → insight.import.media
    worker-batch-coordinator      → insight.report.batch
    worker-batch-coordinator      → viral.viral.batch
    worker-interactive-coordinator→ conversation.turn.interactive
    worker-interactive-provider   → ai.provider.interactive
    worker-batch-provider         → ai.provider.batch

**关键约束**
- 固定 direct exchange = ``sr.task.v1.{environment}``
- ``task_routes`` / ``task_queues`` 由本 registry **唯一生成**，不手写两份
- ``priority_steps=[0]``、``queue_order_strategy=round_robin``，不设消息优先级
- 父进程 0 连接、子进程 2 连接（`24` §15.1）
- **不**用 Beat / 结果后端 / Flower / DBOS（`24` §15 明确）
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum

from celery import Celery
from celery.signals import worker_process_init, worker_process_shutdown, worker_ready
from kombu import Exchange, Queue

from sparkrise.common.config.settings import Settings, Workload, get_settings


class Lane(StrEnum):
    """三条 lane（决定并发模型与超时策略）。"""

    INTERACTIVE = "interactive"
    BATCH = "batch"
    MEDIA = "media"
    INTEGRATION = "integration"


@dataclass(frozen=True, slots=True)
class QueueSpec:
    """单个队列的固定定义（`24` §15.2）。"""

    owner: str
    role: str
    lane: Lane
    workload: Workload

    @property
    def queue_name(self) -> str:
        """``sr.task.v1.{environment}.{owner}.{role}.{lane}``。"""
        return f"sr.task.v1.{{env}}.{self.owner}.{self.role}.{self.lane.value}"

    @property
    def routing_key(self) -> str:
        """与队列名同构（`24` §15.2 表里两者一致）。"""
        return self.queue_name

    def queue_name_for(self, environment: str) -> str:
        return self.queue_name.format(env=environment)

    def routing_key_for(self, environment: str) -> str:
        return self.routing_key.format(env=environment)

    def task_name(self) -> str:
        """Celery 任务名：``sr.{owner}.{role}.{lane}``（注册键，静态唯一）。

        ``ai.provider`` 有 interactive/batch 两条，靠 lane 区分，不会撞名。
        """
        return f"sr.{self.owner}.{self.role}.{self.lane.value}"


#: **唯一队列注册表**（`24` §15.2 全表 13 行，顺序与原文一致）。
#:
#: 12 个 logical owner/role 组合 → 13 个 role-lane，**不是 13 个 worker**。
#: 注意 ``ai/provider`` 出现两次（interactive 与 batch 各一个 workload）。
QUEUE_REGISTRY: tuple[QueueSpec, ...] = (
    QueueSpec("asset", "parse", Lane.MEDIA, Workload.WORKER_MEDIA),
    QueueSpec("asset", "index", Lane.BATCH, Workload.WORKER_BATCH_COORDINATOR),
    QueueSpec("plan", "plan", Lane.BATCH, Workload.WORKER_BATCH_COORDINATOR),
    QueueSpec("production", "generation", Lane.BATCH, Workload.WORKER_BATCH_COORDINATOR),
    QueueSpec("production", "render", Lane.MEDIA, Workload.WORKER_MEDIA),
    QueueSpec("distribution", "publish", Lane.INTEGRATION, Workload.WORKER_INTEGRATION),
    QueueSpec("insight", "sync", Lane.INTEGRATION, Workload.WORKER_INTEGRATION),
    QueueSpec("insight", "import", Lane.MEDIA, Workload.WORKER_MEDIA),
    QueueSpec("insight", "report", Lane.BATCH, Workload.WORKER_BATCH_COORDINATOR),
    QueueSpec("viral", "viral", Lane.BATCH, Workload.WORKER_BATCH_COORDINATOR),
    QueueSpec("conversation", "turn", Lane.INTERACTIVE,
              Workload.WORKER_INTERACTIVE_COORDINATOR),
    QueueSpec("ai", "provider", Lane.INTERACTIVE, Workload.WORKER_INTERACTIVE_PROVIDER),
    QueueSpec("ai", "provider", Lane.BATCH, Workload.WORKER_BATCH_PROVIDER),
)


def queues_for_workload(workload: Workload, environment: str) -> list[str]:
    """某 workload 应消费的队列名列表（``-Q`` 参数来源）。"""
    return [
        q.queue_name_for(environment)
        for q in QUEUE_REGISTRY
        if q.workload is workload
    ]


#: **非队列任务名**：复用已有队列，不新增队列（队列仍是 13 个）。
#:
#: ``{任务名: (宿主队列的 owner, role, lane)}`` —— 值是**宿主队列坐标**
#: （必须在 ``QUEUE_REGISTRY`` 里），任务名本身不受
#: ``sr.{owner}.{role}.{lane}`` 约束、单独指定。
#:
#: 为什么需要这一层：``ai`` 模块的下行通知 ``ai.call.finished`` 是
#: ``AiCallOrchestrator.finish_call`` 写进 outbox 的 destination（`orchestrator.py`
#: 常量 ``DESTINATION_CALL_FINISHED``），本意是「通知下游做后续处理」。
#: 但它不在 13 个队列名里 → Celery 不认这个任务名 → 消息被丢弃。
#: 换名字只是把问题藏起来（下游该做的事不会消失），所以给它在
#: ``ai.provider.batch`` 队列上开一个任务名。
#:
#: ``sr.run.dispatch.<module>`` 是 **run 派发**（`03` §3.1：``queued`` 必须被
#: 领走才可能 ``running``）。``WorkflowRunRepository.transition`` 在 run 进入
#: ``queued`` 的同一事务里写一条 ``RunStateChanged`` Outbox 事件，destination
#: 就是这些任务名；worker 侧由 ``common/run_dispatch.handle_run_dispatch``
#: 领租约并交给执行器。**每模块一个名字、宿主是模块自己的主队列**——
#: 只多任务名，不多队列（``24`` §15.2 的 13 队列不变）。
#:
#: **注意**：``CeleryTransport`` 会拿这里 + ``QUEUE_REGISTRY`` 的并集校验
#: destination（未注册名字直接转 dead），所以新增任务名必须同时加到这里。
EXTRA_TASK_SPECS: dict[str, tuple[str, str, str]] = {
    # ai.call.finished 复用 ai.provider.batch 队列（worker-batch-provider 已在消费）
    "ai.call.finished": ("ai", "provider", "batch"),
    # run 派发：宿主是模块自己的主队列（与 common/workflow.RUN_DISPATCH_TASKS 一致）
    "sr.run.dispatch.asset": ("asset", "parse", "media"),
    "sr.run.dispatch.plan": ("plan", "plan", "batch"),
    "sr.run.dispatch.production": ("production", "generation", "batch"),
    "sr.run.dispatch.distribution": ("distribution", "publish", "integration"),
    "sr.run.dispatch.insight": ("insight", "report", "batch"),
    "sr.run.dispatch.viral": ("viral", "viral", "batch"),
    "sr.run.dispatch.conversation": ("conversation", "turn", "interactive"),
    # 导出命令（`PL-08`）：路由把「导出请求」作为一条 Outbox 事件写下来，
    # 目的地是**这个任务名**而不是模块名 ``"asset"``。
    #
    # ## 为什么必须有这个名字
    #
    # ``CeleryTransport`` 只认「已注册的 Celery 任务名」，未注册的名字抛
    # ``UnroutableDestination`` → 投递器转 ``dead``（3 秒内）。原来写
    # ``destination="asset"``（模块名）就是这样死的：事件从未到达任何 worker。
    #
    # ## 为什么宿主是 ``plan.plan.batch``
    #
    # 它的处理动作是「领 plan 域的 run 并执行」（``common.run_dispatch``），
    # 与 ``sr.run.dispatch.plan`` 同一个宿主队列；**不新增队列**（仍是 13 个），
    # 只多一个任务名。导出不在 ``sr.run.dispatch.*`` 那组里，是因为那组不是
    # 独立队列名，只作 run 派发的固定后缀使用——把业务事件混进去会让人误以为
    # 每个 ``sr.run.dispatch.<module>`` 都能当 destination 随便用。
    "sr.plan.export": ("plan", "plan", "batch"),
    # 市场查询（CHG-013，IN-09）：复用 insight.sync.integration 单槽队列，
    # 不新增队列（13 队列不变）、不建 workflow_run；仅当真实外呼闸开启才写
    # 这个 destination 的 Outbox 事件。
    "sr.insight.market_query.integration": ("insight", "sync", "integration"),
    # 品牌异步同步到 BrandVault（66 §1.2，GAP-01）：品牌保存事务里写 Outbox，
    # 后台串行 POST /ai/brands。宿主建在 asset 主队列（不新增队列，仍 13 个）。
    "sr.asset.brand.sync": ("asset", "parse", "media"),
    # 对象 GC（66 §17.3 产物回收）：purge / 清空回收站把对象标 deleting 后，
    # 由 Outbox 投递该任务做二次复核 + 物理删除 + 清单置 deleted。
    "sr.asset.cleanup.media": ("asset", "parse", "media"),
    # 对象迁移 M3（66 §19）：旧驱动 → OSS 逐对象搬迁（同一资产 media 队列）。
    "sr.asset.migrate.objects": ("asset", "parse", "media"),
}


def extra_task_names() -> frozenset[str]:
    """非队列任务名集合（供 ``CeleryTransport`` 校验 destination）。"""
    return frozenset(EXTRA_TASK_SPECS)


def host_spec_for(task_name: str) -> QueueSpec | None:
    """非队列任务名的宿主队列（决定投到哪个 ``-Q``）。"""
    spec = EXTRA_TASK_SPECS.get(task_name)
    if spec is None:
        return None
    owner, role, lane = spec
    for q in QUEUE_REGISTRY:
        if q.owner == owner and q.role == role and q.lane.value == lane:
            return q
    raise KeyError(
        f"{task_name} 的宿主队列 ({owner}.{role}.{lane}) 不在 QUEUE_REGISTRY 里"
    )


def all_task_names() -> frozenset[str]:
    """**所有**已注册 Celery 任务名（13 个队列任务 + 非队列任务）。"""
    return frozenset(q.task_name() for q in QUEUE_REGISTRY) | extra_task_names()


def build_queues(settings: Settings) -> tuple[Exchange, list[Queue]]:
    """构造 Kombu Exchange 与 Queue 列表。

    固定 **direct** exchange：``sr.task.v1.{environment}``。
    不用 topic/fanout——13 条路由是一对一固定的，topic 会引入不必要的匹配开销。
    """
    env = settings.environment.value
    exchange = Exchange(f"sr.task.v1.{env}", type="direct", durable=True)
    queues = [
        Queue(
            q.queue_name_for(env),
            exchange=exchange,
            routing_key=q.routing_key_for(env),
            durable=True,
            # 不设 queue_arguments：24 §15.2 明确不做消息优先级
        )
        for q in QUEUE_REGISTRY
    ]
    return exchange, queues


def task_routes(settings: Settings) -> dict[str, dict[str, str]]:
    """``task_routes``：任务名 → 队列。**由 registry 唯一生成**。

    13 个队列任务各一条；外加 :data:`EXTRA_TASK_SPECS` 里的非队列任务名
    （如 ``ai.call.finished``）——它们**复用宿主队列**，所以队列数仍是 13。
    """
    env = settings.environment.value
    routes = {
        q.task_name(): {
            "queue": q.queue_name_for(env),
            "routing_key": q.routing_key_for(env),
        }
        for q in QUEUE_REGISTRY
    }
    for task_name in EXTRA_TASK_SPECS:
        host = host_spec_for(task_name)
        assert host is not None
        routes[task_name] = {
            "queue": host.queue_name_for(env),
            "routing_key": host.routing_key_for(env),
        }
    return routes


def create_celery(settings: Settings | None = None) -> Celery:
    """构造 Celery 应用。**每个进程一份**。

    worker 启动方式（`24` §15.1）::

        celery -A sparkrise.runtime.celery_app:celery_app worker \\
            -P prefork -c 1 -Q <本 workload 的队列> \\
            -n <environment>.<workload>.<instance>@%h
    """
    s = settings or get_settings()
    env = s.environment.value

    app = Celery(
        "sparkrise",
        broker=s.celery_broker_url,
        # 明确**不使用**结果后端（24 §15：默认无结果后端）
        backend=None,
    )

    _, queues = build_queues(s)

    app.conf.update(
        # ---- 任务注册表必须被 import ----
        # ``celery -A sparkrise.runtime.celery_app:celery_app worker`` 只 import
        # 本模块；13 个 ``@celery_app.task`` 定义在 ``runtime/tasks.py`` 里。
        # 没人 import 它 → 注册表空 → 每条消息都 ``KeyError``（worker 直接
        # reject，且日志只说「did you remember to import the module」）。
        # 交给 Celery 的 Tasks bootstep 显式加载，不依赖「谁碰巧 import 了它」，
        # 也保证在 Consumer 建 strategies **之前**完成注册。
        include=["sparkrise.runtime.tasks"],
        # ---- 序列化：只用 JSON（禁止 pickle，安全风险）----
        # `24` §16.2：task_protocol=2 / json / [json]；禁 pickle/yaml
        task_protocol=2,
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        # ---- 时区 ----
        timezone="UTC",
        enable_utc=True,
        # ---- 队列与路由 ----
        task_queues=queues,
        task_routes=task_routes(s),
        task_default_queue=None,  # 强制显式路由，不允许落到默认队列
        task_default_exchange=None,
        task_default_routing_key=None,
        # 不自动创建队列：队列由部署的 task_queues/ACL 固定，
        # 隐式创建会绕过 ACL 与 100000 待处理的准入预算（24 §16.4）
        task_create_missing_queues=False,
        # ---- 优先级与调度（24 §15.2）----
        task_queue_max_priority=None,
        task_default_priority=0,
        # ---- ACK 语义（24 §16.2，逐项照抄契约）----
        # 正常返回后 ACK；不保证异常/强杀前已经持久交接
        task_acks_late=True,
        # 已知错误/超时 ACK，避免毒任务无限 requeue；
        # 恢复由 SQL 控制器按持久事实有界执行。
        #
        # `24` §16.2 原文：「task_acks_on_failure_or_timeout | True；
        # **5.7 task_acks_on_failure/task_acks_on_timeout 均显式 True**」。
        # 三行都要写：前者是旧键（5.7 已弃用但仍被读取），后两者是 5.7 的
        # 实际生效键。只写旧键虽然行为等效，但契约要求显式，且将来移除旧键
        # 时不会突然丢失语义。实测 `app.conf.task_acks_on_failure_or_timeout
        # is None` —— 说明它其实没被读取，真正起作用的是下面两行。
        task_acks_on_failure_or_timeout=True,
        task_acks_on_failure=True,
        task_acks_on_timeout=True,
        # pool child 死亡可被父 ACK，**不假装自动重投**。
        # True 会让「毒消息」被反复重排（每次杀死子进程），
        # 而真正的恢复责任在 SQL controller（24 §16.2）
        task_reject_on_worker_lost=False,
        task_retry_on_worker_lost=False,
        # 不叠加三套重试：所有业务/恢复调度由 control + SQL 预算管理，
        # 任务内 max_retries=0
        task_publish_retry=False,
        # 预取 1：配合 -c 1，避免一个 worker 囤积消息
        worker_prefetch_multiplier=1,
        # 并发 1：`24` §16.2 要求 `worker_concurrency = 1`（late ACK 下
        # 每子进程最多 1 个未确认任务）。
        #
        # 之前只靠 `deploy/compose.app.yml` 的命令行 `-c 1` 兜着，
        # 直接起 worker（不经 compose，比如本地调试或别的编排）会拿到
        # Celery 默认值 = CPU 核数，**违反契约且会让 18 池预算被撞穿**
        # （每子进程 2 池 × CPU 数）。写在这里让约束跟着代码走。
        worker_concurrency=1,
        # 不用 rate limit（由 guard/预算控制，不在 Celery 层）
        worker_disable_rate_limits=True,
        # 硬/软时限：软 840s 抛异常让任务自己收尾，硬 900s 强杀兜底。
        # 必须小于 visibility_timeout(1800)，否则消息会在他处被重投时任务还在跑
        task_soft_time_limit=840,
        task_time_limit=900,
        # 断连终止 late-ACK 执行以收敛（不等于取消供应商，已提交外呼仍 unknown）
        worker_cancel_long_running_tasks_on_connection_loss=True,
        # ---- 路由与连接 ----
        broker_connection_retry_on_startup=True,
        broker_transport_options={
            # 可见性超时 1800s（`24` §16.2）：必须**大于**硬时限 900s 并留
            # 收尾裕量；broker 上所有进程必须同值
            "visibility_timeout": 1800,
            # 全局前缀（24 §22）：同一 broker 的所有进程必须同值，
            # 形如 sr:celery:v1:{environment}:，不含 pool/workload/instance
            "global_keyprefix": s.celery_global_keyprefix,
        },
        # 应用侧同一值（Kombu 从 broker_transport_options 读，Celery 从
        # app.conf 读；两处不一致会出现「应用认为还活着、broker 已重投」）
        visibility_timeout=1800,
        # ---- 关闭不需要的组件（24 §15/§16.2 明确默认关闭）----
        task_ignore_result=True,   # 无结果后端
        task_store_errors_even_if_ignored=False,  # 不把异常对象落 Redis
        worker_send_task_events=False,  # 不开 Flower 事件
        task_send_sent_event=False,
        # pidbox 远控（remote shutdown/revoke）默认关闭：
        # 撤销业务走 DB guard/取消版本，不靠 Celery revoke/terminate
        worker_enable_remote_control=False,
    )

    return app


#: 模块级实例（供 ``celery -A sparkrise.runtime.celery_app:celery_app`` 使用）
celery_app = create_celery()


def queues_for_current_workload() -> list[str]:
    """按当前进程的 workload 返回应消费的队列（供 entrypoint 拼 ``-Q``）。"""
    s = get_settings()
    return queues_for_workload(s.workload, s.environment.value)


# ---------------------------------------------------------------------------
# 子进程启动装配（部署侧 bootstrap 的唯一挂载点）
# ---------------------------------------------------------------------------
#
# ``celery -A sparkrise.runtime.celery_app:celery_app worker`` 只 **import 本模块**，
# 所以装配信号必须在这里 ``connect``；否则 ``bridge.set_engine_factory`` /
# ``runtime.tasks.set_ports_factory`` 永远是零调用，每个需要 DB 的任务都会
# 在 ``async_bridge.get_engine`` 抛 ``BridgeError("Engine 工厂未注册")``。
#
# ## 为什么必须是 worker_process_init，不是 worker_init
#
# ``worker_init`` 在 **prefork 父进程**触发：父进程建 Engine 会被 fork 继承，
# 多个子进程共享同一批 socket（MySQL 协议立即错乱），且 ``common/db.py``
# 的 ``_is_prefork_parent`` 会直接拒。``worker_process_init`` 在**每个** pool
# 子进程里触发（prefork 的 child、solo 的 inline TaskPool），正好对上
# ``async_bridge`` 的「一个子进程 = 一个长期 loop + 一个 Engine」。
#
# ## 为什么不在这里写装配逻辑
#
# ``runtime/`` 不依赖业务模块（架构测试 ``TestRuntimeIndependence``），而装端口
# 要 new account/production 的适配器。所以逻辑在 ``app/worker_bootstrap.py``，
# 这里只做「**延迟** import + 转发」：import 发生在子进程启动时，
# 静态依赖图上 runtime 仍然不认识 app/。


@worker_process_init.connect
def _bootstrap_worker_child(**kwargs: object) -> None:
    """``worker_process_init`` 接收器：装配本子进程的 Engine 与端口。

    装配失败**必须终止进程**。注意 Celery 的 ``Signal.send`` 只
    ``except Exception`` 然后记一条 "Signal handler ... raised" 就**继续跑**——
    实测（``-P solo``，2026-12-12）子进程会带着「没有 Engine」的状态消费队列，
    每个任务都失败但 worker 看着是 healthy 的。所以这里把装配异常转成
    ``SystemExit``（``BaseException``，不被 Celery 的信号发送器吞掉），
    让进程真正退出并由部署侧重启——配置错了就该炸，不该安静地全量失败。
    """
    from sparkrise.app.worker_bootstrap import bootstrap_worker_process

    try:
        bootstrap_worker_process()
    except Exception as exc:  # noqa: BLE001 - 任何装配异常都要变成进程退出
        raise SystemExit(1) from exc


@worker_process_shutdown.connect
def _shutdown_worker_child(**kwargs: object) -> None:
    """``worker_process_shutdown``：释放本子进程的 Engine 与 loop。"""
    from sparkrise.runtime.async_bridge import get_bridge

    get_bridge().shutdown()


@worker_ready.connect
def _start_parent_metrics(**kwargs: object) -> None:
    """``worker_ready``（**父进程**）：启动 10 秒心跳写自身 ``.prom``（`59` W-15）。

    为什么在 ``worker_ready`` 而不是 ``worker_init``：心跳要综合**子进程**存活，
    而此时 prefork 池已经建好（``sender.pool`` 可读）；逻辑仍在
    ``app/worker_bootstrap.py``，这里只做延迟 import + 转发（runtime 不静态依赖 app）。
    """
    from sparkrise.app.worker_bootstrap import start_parent_heartbeat

    try:
        start_parent_heartbeat(kwargs.get("sender"))
    except Exception as exc:  # noqa: BLE001 - 指标装配失败不得拦住 worker 启动
        logging.getLogger(__name__).warning(
            "worker 父进程指标心跳未启动（不影响消费队列）: %s", type(exc).__name__
        )
