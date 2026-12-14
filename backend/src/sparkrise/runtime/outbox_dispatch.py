"""Outbox 投递器：把待发事件真正送出去。

`common/outbox.py` 提供了 ``claim_batch`` / ``mark_sent`` / ``mark_failed``，
但**没有投递实现**——事件永远停在 ``pending``。本文件补上投递环节。

## 为什么投递器是「注入」而不是内置

投递目标可能是 Celery（Redis broker）、HTTP、Kafka……`24` §15 明确
broker 是 Redis，但测试要能替换成内存队列。所以：

```
OutboxDispatcher(transport=...)   # transport 由调用方给
```

## 三步不可省

| 步骤 | 为什么 |
| --- | --- |
| ``claim_batch`` | 写租约，防两个 control 副本投同一条 |
| ``transport.send`` | 真正送达 |
| ``mark_sent`` / ``mark_failed`` | 释放租约或转 dead |

**漏 ``mark_sent`` 的后果**：事件停在 ``sending``，租约过期后被
``scan_ports._scan_outbox`` 收回 ``pending``，于是**重复投递**。
所以投递成功必须立刻标记。

## 至少一次，不是恰好一次

投递成功但 ``mark_sent`` 前进程崩 → 租约过期 → 重新投递 → 消费方
收到两次。这是设计选择：**宁可重复投递也不能丢**，
消费方必须用 Inbox（`common/outbox.py` 的 ``InboxRepository``）去重。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.outbox import OutboxRepository
from sparkrise.runtime.control import ModuleName

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("runtime.outbox")


class OutboxTransport(Protocol):
    """投递通道。**实现方负责真正的网络/队列调用**。"""

    async def send(self, *, destination: str, payload: dict[str, Any]) -> None:
        """发送一条。**失败必须抛异常**——不要吞掉返回 False。"""
        ...


@dataclass
class InMemoryTransport:
    """测试用内存通道：记录收到的消息，可配置失败。"""

    sent: list[dict[str, Any]] = field(default_factory=list)
    fail_times: int = 0
    fail_destination: str | None = None

    async def send(self, *, destination: str, payload: dict[str, Any]) -> None:
        if self.fail_times > 0 and (
            self.fail_destination is None or destination == self.fail_destination
        ):
            self.fail_times -= 1
            raise RuntimeError(f"投递失败（{destination}）")
        self.sent.append({"destination": destination, "payload": payload})


@dataclass
class DispatchResult:
    """一轮投递的统计。"""

    claimed: int = 0
    sent: int = 0
    failed: int = 0
    dead: int = 0
    skipped: int = 0


class OutboxDispatcher:
    """按模块投递 Outbox 事件。

    **每个模块一个实例**（表名由模块前缀决定），但 transport 可共享。
    """

    def __init__(
        self,
        module: ModuleName,
        *,
        transport: OutboxTransport,
        lease_seconds: int = 60,
    ) -> None:
        self.module = module
        self.repo = OutboxRepository(module.value)
        self.transport = transport
        self.lease_seconds = lease_seconds

    async def dispatch_once(
        self, session: AsyncSession, *, limit: int = 50
    ) -> DispatchResult:
        """领取一批 → 逐条投递 → 逐条标记。

        ## 单条失败不影响其它条

        某条投递失败只 ``mark_failed`` 它自己，继续处理后面。
        一条毒消息不能阻塞整个队列。

        ## ``mark_failed`` 内部会判断是否超 ``max_attempts``

        超了就转 ``dead``，不再无限重试。这是 `common/outbox.py` 已有逻辑。
        """
        result = DispatchResult()
        batch = await self.repo.claim_batch(
            session, limit=limit, lease_seconds=self.lease_seconds
        )
        result.claimed = len(batch)
        if not batch:
            return result

        for msg in batch:
            event_id = msg["event_id"]
            # **字段名是 ``lease_token``**（claim_batch 的返回约定），
            # 不是 ``delivery_lease_token``（那是列名）
            token = msg.get("lease_token")
            payload = msg.get("payload") or {}
            # payload 在库里是 JSON 文本或已解析的 dict
            if isinstance(payload, (str, bytes)):
                import json

                try:
                    payload = json.loads(payload)
                except Exception:  # noqa: BLE001
                    payload = {}

            try:
                await self.transport.send(
                    destination=msg["destination"], payload=payload
                )
            except Exception as exc:  # noqa: BLE001
                result.failed += 1
                # **永久失败不重试**：destination 不是已注册任务名，重试一万次
                # 也不会有消费者。直接转 dead（mark_failed 的判定是
                # ``attempts >= max_attempts``，传 1 就是"一次即 dead"）。
                permanent = isinstance(exc, UnroutableDestination)
                if permanent:
                    result.dead += 1
                # **必须带 lease token**：否则可能标记掉别人领取的那条
                # mark_failed 返回新状态：'failed' 或 'dead'
                new_status = await self.repo.mark_failed(
                    session,
                    event_id=event_id,
                    lease_token=token,
                    error=f"{type(exc).__name__}: {exc}",
                    **({"max_attempts": 1} if permanent else {}),
                )
                if new_status == "dead" and not permanent:
                    result.dead += 1
                log.warning(
                    "事件投递失败",
                    extra=log_extra(
                        event_name="outbox.dispatch.failed",
                        event_id=event_id,
                        error_type=type(exc).__name__,
                    ),
                )
                continue

            await self.repo.mark_sent(
                session, event_id=event_id, lease_token=token
            )
            result.sent += 1

        return result

    async def dispatch_until_empty(
        self,
        session: AsyncSession,
        *,
        batch: int = 50,
        max_batches: int = 20,
    ) -> DispatchResult:
        """循环投递直到没有待发事件或达到批次上限。

        **必须有 ``max_batches``**：否则一个持续生产事件的系统
        会让这一轮永不结束，饿死其它扫描类型。
        """
        total = DispatchResult()
        for _ in range(max_batches):
            r = await self.dispatch_once(session, limit=batch)
            total.claimed += r.claimed
            total.sent += r.sent
            total.failed += r.failed
            total.dead += r.dead
            if r.claimed == 0:
                break
        return total


@dataclass
class MultiModuleDispatcher:
    """跨模块投递（control 每轮调用一次）。

    **模块间顺序不重要**：各模块 Outbox 互不依赖，先投哪个都行。
    但一个有问题的模块不该拖停其它模块，所以逐个 try。
    """

    transport: OutboxTransport
    modules: tuple[ModuleName, ...] = tuple(ModuleName)

    async def dispatch_all(
        self, session: AsyncSession, *, batch: int = 50
    ) -> dict[str, DispatchResult]:
        out: dict[str, DispatchResult] = {}
        for m in self.modules:
            d = OutboxDispatcher(m, transport=self.transport)
            try:
                out[m.value] = await d.dispatch_once(session, limit=batch)
            except Exception as exc:  # noqa: BLE001
                # 单模块失败只记日志，继续下一个
                log.warning(
                    "模块投递失败",
                    extra=log_extra(
                        event_name="outbox.module.failed",
                        operation_id=m.value,
                        error_type=type(exc).__name__,
                    ),
                )
                out[m.value] = DispatchResult()
        return out


class UnroutableDestination(RuntimeError):
    """``destination`` 不是任何**已注册的 Celery 任务名**（永久失败）。

    与 ``RuntimeError``（broker 抖动）严格区分：
    - broker 抖动 → 重试有意义（``failed`` → 下一轮再试）
    - 名字不存在 → 重试一万次也没有消费者（``dead``，要人改代码或改名字）

    ## 为什么必须显式失败，而不是「投出去就算送达」

    ``send_task("不存在的任务名")`` 不会报错：消息进了 Redis，
    没有 worker 消费它，**outbox 却被打成 ``sent``**。于是
    「事件没人消费」这个真问题被伪装成「投递成功」——
    本仓已经因为同类问题踩过一次坑
    （``production/api/routes/tasks.py`` 那句「那条事件全仓没有消费者，
    于是任务可以免费无限跑」）。
    """

    def __init__(self, destination: str, registered: int) -> None:
        super().__init__(
            f"destination {destination!r} 不是已注册的 Celery 任务名"
            f"（当前注册 {registered} 个）；该事件不会有任何消费者"
        )
        self.destination = destination


class CeleryTransport:
    """Celery（Redis broker）投递实现。

    ## 只做 ``send_task``，不等结果

    ``apply_async`` 会返回 AsyncResult 并可能阻塞等结果；
    Outbox 是「投出去就行」，结果由下一层自己回写。

    ## ``destination`` 直接当任务名（**且必须是已注册的**）

    ``common/outbox.py`` 的 ``destination`` 是 128 字符内短串，
    约定就是 Celery task 名。Celery **不会**对未知名字报错——它只是把消息
    丢进一个没人消费的队列。所以这里先校验名字在 ``QUEUE_REGISTRY`` 里，
    不在就抛 :class:`UnroutableDestination`（投递器会把它转 ``dead``）。
    """

    def __init__(self, celery_app: Any, *, registered: Any = None) -> None:
        self.app = celery_app
        # 延迟到需要时才 import（celery_app 顶层会构造 Celery 应用）
        if registered is None:
            # **不能只取 QUEUE_REGISTRY**：还有非队列任务名
            # （``EXTRA_TASK_SPECS``，如 ``ai.call.finished``）。只按队列名校验
            # 会把合法的下行通知判成不可路由 → 直接 dead。
            from sparkrise.runtime.celery_app import all_task_names

            registered = all_task_names()
        self._registered: frozenset[str] = frozenset(registered)

    async def send(self, *, destination: str, payload: dict[str, Any]) -> None:
        if destination not in self._registered:
            raise UnroutableDestination(destination, len(self._registered))
        # Celery 的 apply_async 是同步的，用 to_thread 避免阻塞事件循环
        await asyncio.to_thread(
            self.app.send_task, destination, kwargs=payload
        )


async def dispatch_module(
    session: AsyncSession,
    module: ModuleName,
    transport: OutboxTransport,
    *,
    limit: int = 50,
) -> DispatchResult:
    """便捷入口：投递单个模块。"""
    return await OutboxDispatcher(module, transport=transport).dispatch_once(
        session, limit=limit
    )


def _now() -> datetime:
    return datetime.now(UTC)
