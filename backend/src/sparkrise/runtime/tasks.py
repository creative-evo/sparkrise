"""Celery 任务定义（薄同步入口 + 严格信封解包）。

依据 `31` §448（``TaskEnvelopeV3``）与 `24` §15.1（子进程串行、loop 复用）：

## 三层结构

::

    Celery task（本文件，同步）
      └─ 解包 TaskEnvelopeV3（严格校验，extra=forbid）
           └─ AsyncBridge.run(...)  ← 子进程长期 loop
                └─ application use case（async）

## 为什么任务体必须"薄"

- 任务体内**不写业务逻辑**——业务在 application 层，web/control/worker 共享
- 任务体只做三件事：解包 → 调 bridge → 回写结果/状态
- 这样同一 use case 可以被 HTTP 请求和后台任务调用，不复制状态机

## 为什么必须严格解包

Celery 的 ``**kwargs`` 会把任意 JSON 透传进来。若不校验，攻击者可以通过
构造任务消息注入未声明字段（如 ``tenant_id``）。所以：

- ``TaskEnvelopeV3`` 用 ``extra="forbid"``
- ``actor_context`` **不从消息里取**——它必须由 SQL 原意图重建
  （`31` §325：「context 由已认证请求或已验证任务+SQL 原意图创建，非客户 JSON」）
"""

from __future__ import annotations

import inspect
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from sparkrise.common.contracts.envelopes import ModuleName, Scope
from sparkrise.common.contracts.handler_context import HandlerContext
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.runtime.async_bridge import (
    BridgeError,
    TaskCancelled,
    get_bridge,
)
from sparkrise.runtime.celery_app import (
    EXTRA_TASK_SPECS,
    QUEUE_REGISTRY,
    celery_app,
    host_spec_for,
)

log = get_logger("runtime.tasks")


class TaskOutcome(StrEnum):
    """任务终态（写入 run 状态，不写入结果后端）。"""

    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"  # 状态未知，需 control 核对


class TaskEnvelopeV3(BaseModel):
    """任务信封（`31` §448）。

    严格 ``extra=forbid``：任何未声明字段直接拒，防止注入。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["task.v3"] = "task.v3"
    task_id: str = Field(description="32 hex，与 Celery request.id 一致时可用于对账")
    owner: ModuleName
    role: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    lane: str = Field(pattern=r"^(interactive|batch|media|integration)$")

    scope: Scope
    run_id: str | None = None
    step_id: str | None = None

    #: 幂等键（`31` §325：同键异 hash 拒绝）
    idempotency_key: str | None = Field(default=None, max_length=128)
    input_hash: str | None = Field(default=None, description="64 hex sha256")

    #: 隐私版本（删除/撤权后递增，旧消息失效）
    privacy_epoch: int = Field(default=0, ge=0)

    #: 截止时间（UTC，带时区）
    deadline: datetime | None = None

    #: 业务载荷。**由具体 task 的 schema 校验**，此处只保证是 dict。
    payload: dict[str, Any] = Field(default_factory=dict)

    causation_id: str | None = None
    trace_id: str | None = None

    @field_validator("task_id")
    @classmethod
    def _check_task_id(cls, v: str) -> str:
        if len(v) != 32 or any(c not in "0123456789abcdef" for c in v.lower()):
            raise ValueError("task_id 必须是 32 位十六进制")
        return v

    @field_validator("input_hash")
    @classmethod
    def _check_input_hash(cls, v: str | None) -> str | None:
        if v is not None and (len(v) != 64 or any(c not in "0123456789abcdef" for c in v.lower())):
            raise ValueError("input_hash 必须是 64 位十六进制")
        return v

    @field_validator("deadline")
    @classmethod
    def _require_tz(cls, v: datetime | None) -> datetime | None:
        if v is not None and v.tzinfo is None:
            raise ValueError("deadline 必须带时区")
        return v

    def is_expired(self, *, now: datetime | None = None) -> bool:
        if self.deadline is None:
            return False
        return (now or datetime.now(UTC)) >= self.deadline


# ---------------------------------------------------------------------------
# 任务注册表：13 个队列各对应一个 Celery task 名
# ---------------------------------------------------------------------------
#
# 命名规则与 QUEUE_REGISTRY.task_name() 一致：sr.{owner}.{role}.{lane}
#
# 每个 Celery task 都是**薄分发壳**：
#
#     解包 TaskEnvelopeV3 → 查处理器注册表 → AsyncBridge 上跑 async 处理器 → 提交
#
# 业务逻辑在 ``modules/<m>/application/tasks.py`` 里，由
# ``runtime.task_handlers`` 在导入时装配（模块侧实现，runtime 只认关联表）。


def _make_task_name(owner: str, role: str, lane: str) -> str:
    return f"sr.{owner}.{role}.{lane}"


#: 处理器签名。**两种都支持**（按参数个数自动分派）：
#:
#: - ``async def handler(session, envelope)``            —— 13 个既有处理器
#: - ``async def handler(session, envelope, ctx)``       —— 需要 engine/端口的新处理器
#:
#: 用「参数个数」而不是「让所有人改签名」：改 13 个处理器 + 全部测试
#: 的收益只是统一，代价是波及面极大；而多一个可选参数是**局部可读**的
#: （看函数签名就知道它要不要 ctx）。
Handler = Callable[..., Awaitable[Any]]


class TaskNotRegisteredError(RuntimeError):
    """队列的 Celery 任务存在，但**没有注册业务处理器**。

    与「处理器内部报错」严格区分：

    | 情况 | 异常 | 含义 |
    | --- | --- | --- |
    | 没有处理器 | 本异常 | 代码里根本没人实现，投递是配置/发布错误 |
    | 处理器报错 | 原异常 | 实现存在但这次执行失败（可重试/需排查） |

    两种情况都是**失败**，绝不返回成功——`AGENTS.md`「不用 stub 冒验」。
    """

    def __init__(self, task_name: str) -> None:
        super().__init__(
            f"{task_name} 尚未注册业务处理器：该队列的任务无法执行，"
            f"已拒绝返回成功（请在模块 application/tasks.py 里实现并装配）"
        )
        self.task_name = task_name


#: 已注册处理器：Celery 任务名 → async 处理器
_HANDLERS: dict[str, Handler] = {}


def register_handler(task_name: str, handler: Handler) -> None:
    """把模块侧处理器装到某个队列上。

    ``task_name`` 必须是 13 个已注册任务之一——拼错名字会让任务
    永远「未注册」，而拼错是静默的，所以这里直接拒。
    """
    if task_name not in REGISTERED_TASKS:
        raise KeyError(
            f"未知任务名 {task_name}；必须是 13 个队列任务"
            "或 EXTRA_TASK_SPECS 里的非队列任务之一"
        )
    if not callable(handler):
        raise TypeError(f"{task_name} 的处理器不可调用：{handler!r}")
    _HANDLERS[task_name] = handler


def unregister_handler(task_name: str) -> None:
    _HANDLERS.pop(task_name, None)


def has_handler(task_name: str) -> bool:
    return task_name in _HANDLERS


def registered_handlers() -> list[str]:
    """已装配业务处理器的任务名（供测试与 /internal/metrics）。"""
    return sorted(_HANDLERS)


# ---------------------------------------------------------------------------
# Session 工厂（注入点：单测用 sqlite 替身，worker 用 bridge 的 Engine）
# ---------------------------------------------------------------------------


@asynccontextmanager
async def _default_session_factory() -> AsyncIterator[Any]:
    """默认工厂：取子进程长期 loop 上绑定的 Engine，开一个 UoW。

    Engine 未装配时**显式失败**——不能开一个「没有连接」的会话假装成功。
    """
    from sparkrise.common.contracts.errors import (
        DependencyUnavailableError,
        ReasonCode,
    )
    from sparkrise.common.db import session_scope

    bridge = get_bridge()
    try:
        engine = bridge.get_engine()
    except BridgeError as exc:
        raise DependencyUnavailableError(
            message=(
                "worker 未装配 DB Engine（bridge.set_engine_factory 未调用）："
                "需要落库的任务拒绝执行，也不会返回伪造结果"
            ),
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        ) from exc
    async with session_scope(engine) as session:
        yield session


_SESSION_FACTORY: Callable[[], Any] | None = None


def set_session_factory(factory: Callable[[], Any] | None) -> None:
    """注入会话工厂（无参可调用，返回异步上下文管理器）。"""
    global _SESSION_FACTORY
    _SESSION_FACTORY = factory


def reset_session_factory() -> None:
    set_session_factory(None)


#: 端口工厂（注入点：worker 启动时给 ``build_ports``，单测给内存替身）
_PORTS_FACTORY: Callable[[Any], Any] | None = None


def set_ports_factory(factory: Callable[[Any], Any] | None) -> None:
    """注入「engine → 跨模块端口集合」的工厂。

    与 ``set_session_factory`` 同一个套路：``runtime`` 只认「给我一个对象」，
    不 import 任何业务模块（架构测试 ``TestRuntimeIndependence``）。

    ## 为什么不装配就必须显式失败

    生成任务成功后要 ``settle`` 已冻结的点数。没装配端口时若静默跳过，
    用户跑成功了但**永远不扣点**——正是「点数三段式」要防的那类漏损。
    所以需要结算的处理器在「有冻结但无端口」时抛
    ``DependencyUnavailableError``，让运维看到，而不是安静地少收钱。
    """
    global _PORTS_FACTORY
    _PORTS_FACTORY = factory


def reset_ports_factory() -> None:
    set_ports_factory(None)


def _build_handler_context() -> HandlerContext:
    """构造本次任务执行的 ``HandlerContext``。**取不到就是 None，不抛**。

    取不到 engine 不该让「不需要 DB」的任务失败（例如只做校验的处理器）；
    需要 engine 的处理器自己有 ``session``，需要端口的处理器自己判 None。
    """
    engine: Any | None = None
    ports: Any | None = None
    try:
        engine = _engine_or_none()
    except Exception:  # noqa: BLE001 - 上下文是可选增强，不能因此失败
        engine = None
    if _PORTS_FACTORY is not None:
        try:
            ports = _PORTS_FACTORY(engine)
        except Exception:  # noqa: BLE001 - 同上：装配问题由处理器显式报
            ports = None
    return HandlerContext(engine=engine, ports=ports)


def _engine_or_none() -> Any | None:
    """取 worker 的 Engine；**未装配返回 None**（不抛）。"""
    try:
        return get_bridge().get_engine()
    except BridgeError:
        return None


def _handler_takes_context(handler: Handler) -> bool:
    """处理器是否接受第 3 个位置参数（``ctx``）。

    用 ``inspect.signature`` 判断，失败时按「不接受」处理——
    ``functools.partial``/C 扩展函数这类拿不到签名的对象退回旧的 2 参调用，
    比猜错（传 3 个参数导致 TypeError）安全。
    """
    try:
        params = list(inspect.signature(handler).parameters.values())
    except (TypeError, ValueError):
        return False
    positional = [
        p
        for p in params
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
    ]
    return len(positional) >= 3


def _run_handler(
    handler: Handler,
    envelope: TaskEnvelopeV3,
    *,
    task_name: str,
) -> Any:
    """在子进程长期 loop 上跑处理器，成功才提交。

    异常**不吞**：Celery 据此把任务记成失败（control 的 unknown 核对能看到）。
    """
    # 生产：没有可用签署快照就不许执行新任务（§12.2 过期停新准入）。
    # 非生产这项是空操作（不改变 dev/test 行为）。延迟导入避免模块级循环依赖。
    from sparkrise.app.worker_bootstrap import require_signed_config

    require_signed_config()

    factory = _SESSION_FACTORY or _default_session_factory
    # 上下文在**loop 内**构造：engine 绑定的是子进程长期 loop，
    # 在 Celery 的工作线程里取会拿到另一个 loop 的 Engine。
    takes_ctx = _handler_takes_context(handler)

    async def _body() -> Any:
        async with factory() as session:
            if takes_ctx:
                result = await handler(session, envelope, _build_handler_context())
            else:
                result = await handler(session, envelope)
            commit = getattr(session, "commit", None)
            if commit is not None:
                await commit()
            return result

    bridge = get_bridge()
    outcome = bridge.run(_body())
    log.info(
        "任务完成",
        extra=log_extra(event_name="task.succeeded", operation_id=envelope.run_id),
    )
    return outcome


def _build_dispatch_task(owner: str, role: str, lane: str, *, name: str | None = None):
    """生成一个分发任务（薄壳，无业务逻辑）。

    ``name`` 给出时用它当 Celery 任务名（非队列任务，如 ``ai.call.finished``）；
    缺省按 ``sr.{owner}.{role}.{lane}`` 生成。
    

    执行顺序（顺序本身是语义）：

    1. 记结构日志（不记 payload，`37` §13.1）
    2. **查处理器**——没有就抛 :class:`TaskNotRegisteredError`（不假装成功）
    3. 严格解包 ``TaskEnvelopeV3``（``extra=forbid``，防消息注入）
    4. 过期信封直接判 cancelled（不执行）
    5. 跑处理器 → 成功才 commit
    """

    task_name = name or _make_task_name(owner, role, lane)

    @celery_app.task(name=task_name, bind=True, max_retries=0)
    def _task(self, **kwargs: Any) -> dict[str, Any]:  # type: ignore[no-untyped-def]
        # 只记结构信息，不记 payload（37 §13.1 禁入业务正文）
        log.info(
            "任务收到",
            extra=log_extra(
                event_name="task.received",
                operation_id=kwargs.get("run_id"),
            ),
        )

        handler = _HANDLERS.get(task_name)
        if handler is None:
            raise TaskNotRegisteredError(task_name)

        # 严格解包：未声明字段（如伪造的 tenant_id）在这里被拒
        envelope = TaskEnvelopeV3(**kwargs)

        if envelope.is_expired():
            log.warning(
                "任务已过期，跳过",
                extra=log_extra(event_name="task.expired", operation_id=envelope.run_id),
            )
            return {"task": task_name, "outcome": TaskOutcome.CANCELLED.value}

        result = _run_handler(handler, envelope, task_name=task_name)
        return {
            "task": task_name,
            "outcome": TaskOutcome.SUCCEEDED.value,
            "result": result,
        }

    # 注意：Celery task 的 __name__ 是只读 property，不能赋值。
    # 注册名已由 @celery_app.task(name=...) 指定，无需改 __name__。
    return _task


#: 为 13 个队列各注册一个任务（名称与队列一一对应）
REGISTERED_TASKS: dict[str, Any] = {}
for _q in QUEUE_REGISTRY:
    _name = _q.task_name()
    REGISTERED_TASKS[_name] = _build_dispatch_task(_q.owner, _q.role, _q.lane.value)

#: **非队列任务**（如 ``ai.call.finished``）：复用已有队列，任务名单独指定。
#: 不加这一段的话，``finish_call`` 写的下行通知会被 Celery 当"未知任务"丢弃
#: （或被我加的 ``CeleryTransport`` 校验判成不可路由 → dead）。
for _extra in EXTRA_TASK_SPECS:
    _host = host_spec_for(_extra)
    assert _host is not None
    REGISTERED_TASKS[_extra] = _build_dispatch_task(
        _host.owner, _host.role, _host.lane.value, name=_extra
    )


def registered_task_names() -> list[str]:
    """已注册任务名（供测试与 /internal/metrics）。"""
    return sorted(REGISTERED_TASKS)


def run_async_task(
    coro_factory: Any,
    *,
    envelope: TaskEnvelopeV3,
    soft_timeout: float | None = None,
) -> TaskOutcome:
    """在子进程长期 loop 上跑一个 async use case。

    ``coro_factory`` 是**无参可调用**，返回协程——延迟到 loop 内部创建，
    避免协程对象在错误的 loop 上被 await。
    """
    if envelope.is_expired():
        log.warning(
            "任务已过期，跳过",
            extra=log_extra(event_name="task.expired", operation_id=envelope.run_id),
        )
        return TaskOutcome.CANCELLED

    bridge = get_bridge()
    try:
        coro = coro_factory()
        bridge.run(coro, soft_timeout=soft_timeout)
        return TaskOutcome.SUCCEEDED
    except TaskCancelled:
        log.warning(
            "任务被取消",
            extra=log_extra(event_name="task.cancelled", operation_id=envelope.run_id),
        )
        return TaskOutcome.CANCELLED
    except Exception as exc:  # noqa: BLE001
        log.error(
            "任务失败",
            extra=log_extra(
                event_name="task.failed",
                error_type=type(exc).__name__,
            ),
        )
        return TaskOutcome.FAILED


# ---------------------------------------------------------------------------
# 装配：把各模块的业务处理器装到 13 个队列上
# ---------------------------------------------------------------------------


def install_module_handlers() -> list[str]:
    """装配 ``modules/*/application/tasks.py`` 的处理器。

    **惰性 import**（函数体内）：``runtime`` 顶层不静态依赖业务模块，
    保持 `AGENTS.md` 的依赖方向；同时「导入 runtime.tasks 即完成装配」，
    单测与 worker 无需记得手动调一次。
    """
    from sparkrise.runtime.task_handlers import install_handlers

    return install_handlers()


def reset_handlers_for_tests() -> None:
    """仅测试用：清空处理器（避免用例之间相互污染）。"""
    _HANDLERS.clear()


install_module_handlers()
