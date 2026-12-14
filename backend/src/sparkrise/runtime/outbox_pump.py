"""Outbox 投递泵：把 ``outbox_dispatch`` 真正接到进程里（UE-port-24）。

## 问题：投递器写好了，但全仓没有实例化过

``runtime/outbox_dispatch.py`` 有 ``OutboxDispatcher`` /
``MultiModuleDispatcher`` / ``CeleryTransport``，但**除了单测没有任何地方
new 它们**。而 ``scan_ports._scan_outbox`` 只做租约回收（它的注释写着
"投递是 worker 的职责"）。

结果：任何模块写进 ``*_outbox_event`` 的事件都**永远停在 pending**，
租约回收再放回去也是 pending。这不是"延迟大"，是**永不投递**。

## 为什么放在 control

`24` §16 明确 control 是"唯一的 due / Outbox / 恢复调度器"。worker 不该
轮询 outbox（6 个 worker 各自轮询会重复投递，虽然消费侧有 Inbox 去重，
但会白白浪费配额）。

## 一个轮次一个事务

``dispatch_all`` 内部逐条 ``claim → send → mark_sent/mark_failed``，
全部在同一个会话里；这里**提交一次**就够——单条失败已经由它自己
``mark_failed`` 记下来了，不需要为每条开事务。

## 单模块失败不影响别人

``MultiModuleDispatcher.dispatch_all`` 已经按模块 try/except。本类只负责
（a）开会话（b）提交（c）把统计汇总成扁平数字，供 control 的 metrics 用。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sparkrise.common.contracts.envelopes import ModuleName
from sparkrise.common.db import session_scope
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.runtime.outbox_dispatch import MultiModuleDispatcher

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from sparkrise.runtime.outbox_dispatch import OutboxTransport

log = get_logger("runtime.outbox_pump")


class OutboxPump:
    """一轮投递：所有模块的 pending 事件各投一批。"""

    def __init__(
        self,
        engine: AsyncEngine,
        transport: OutboxTransport,
        *,
        modules: tuple[ModuleName, ...] | None = None,
        batch: int = 50,
    ) -> None:
        self.engine = engine
        self.transport = transport
        self.dispatcher = MultiModuleDispatcher(
            transport=transport,
            modules=modules or tuple(ModuleName),
        )
        self.batch = batch

    async def pump_once(self, *, batch: int | None = None) -> dict[str, int]:
        """投一轮，返回合计统计（``claimed/sent/failed/dead``）。"""
        async with session_scope(self.engine) as session:
            results = await self.dispatcher.dispatch_all(
                session, batch=batch or self.batch
            )
            await session.commit()

        total = {"claimed": 0, "sent": 0, "failed": 0, "dead": 0}
        for module, result in results.items():
            total["claimed"] += result.claimed
            total["sent"] += result.sent
            total["failed"] += result.failed
            total["dead"] += result.dead
            if result.failed or result.dead:
                log.warning(
                    "模块事件投递有失败",
                    extra=log_extra(
                        event_name="outbox.pump.module_failed",
                        operation_id=module.value,
                        safe_reason=f"failed={result.failed},dead={result.dead}",
                    ),
                )
        if total["sent"]:
            log.info(
                "事件已投递",
                extra=log_extra(
                    event_name="outbox.pump.sent",
                    safe_reason=str(total["sent"]),
                ),
            )
        return total


def build_outbox_pump(engine: AsyncEngine, *, batch: int = 50) -> OutboxPump | None:
    """按配置构造投递泵；**拿不到 Celery app 时返回 None**（不阻塞 control）。

    control 的核心职责是扫描与恢复；broker 配置坏掉时让它整进程起不来，
    会连带丢掉"超时调用回收"这类救命功能。所以这里降级为"不投递 + ERROR 日志"，
    而不是抛出去。
    """
    try:
        from sparkrise.runtime.celery_app import celery_app
        from sparkrise.runtime.outbox_dispatch import CeleryTransport
    except Exception as exc:  # noqa: BLE001 - 见 docstring
        log.error(
            "Celery 装配失败，control 不投递 outbox（事件会停在 pending）",
            extra=log_extra(
                event_name="outbox.pump.no_transport",
                error_type=type(exc).__name__,
            ),
        )
        return None
    return OutboxPump(engine, CeleryTransport(celery_app), batch=batch)


__all__ = ["OutboxPump", "build_outbox_pump"]
