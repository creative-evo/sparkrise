"""数据库引擎与 Session 管理（唯一入口）。

依据：
- `24` §15.1：**父进程不创建 Engine**；子进程 fork 后建自己的 Engine，池 2
- `24` §3：模块 port 返回安全投影，**不返回 ORM/Session/连接**
- `25` §2：禁止跨模块 SQL/ORM/Session；每模块独立 UoW
- `31` §325：源 UoW 结束后目标独立 UoW

## 三条硬约束

1. **一个进程一个 Engine**（绑定该进程的长期 loop）
   → 由 `runtime.async_bridge.AsyncBridge` 保证

2. **父进程 0 连接**
   → Celery prefork 的父进程**不调用** ``get_engine()``；
     子进程首次用时才创建

3. **禁止跨模块共享 Session**
   → ``session_scope()`` 每次调用产生独立 Session；
     不同模块的 port 各自开自己的 UoW

## 为什么 pool_size 必须严格

`24` §15.1：18 = web 4 + control 2 + 6 worker 子进程 2。
若 worker 子进程按默认 pool_size=5 建 Engine，18 会变成 30+，
超过 MySQL `max_connections` 就会连锁失败。

所以：**池大小由 workload 推导，不从环境变量随便取**。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from sparkrise.common.config.settings import DB_POOL_BY_WORKLOAD, Settings, Workload
from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ReasonCode,
)
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("common.db")


class EngineNotAllowed(RuntimeError):
    """在父进程中尝试创建 Engine。

    `24` §15.1 明确：父 worker 不创建 Engine/Session/模型客户端。
    这是硬约束——父进程若有连接，fork 后子进程会继承已打开的连接，
    这是 PostgreSQL/MySQL 都禁止的模式，会导致协议错乱。
    """


def _is_prefork_parent() -> bool:
    """判断当前进程是否是 Celery prefork 的父进程。

    Celery prefork：父子关系是 ``billiard`` 的 fork。
    这里用简单但可靠的判定：环境变量 ``SPARKRISE_ROLE=parent`` 由
    `runtime.role_registry` 的 entrypoint 在父进程设置。
    """
    import os

    return os.environ.get("SPARKRISE_PROCESS_ROLE", "").lower() == "parent"


def build_engine(settings: Settings, *, loop: Any = None) -> AsyncEngine:
    """创建 AsyncEngine。**只能由子进程/单进程服务调用**。

    ``loop`` 参数仅用于确认绑定关系（SQLAlchemy 2.0 的 async Engine
    在首次使用时绑定运行 loop，不需要显式传入）。
    """
    from sqlalchemy.ext.asyncio import create_async_engine

    if _is_prefork_parent():
        raise EngineNotAllowed(
            "父 worker 进程不得创建 Engine（24 §15.1）。"
            "子进程应在首次处理任务时调用 build_engine()"
        )

    # 池大小由 workload 推导，**不读环境变量的任意值**
    pool_size = DB_POOL_BY_WORKLOAD[settings.workload]

    engine = create_async_engine(
        settings.db_url,
        # ---- 池参数（24 §15.1）----
        pool_size=pool_size,
        max_overflow=0,  # 不借连接：宁可变慢也不超预算
        pool_timeout=settings.db_pool_timeout,
        pool_recycle=settings.db_pool_recycle,
        pool_pre_ping=True,  # 断连自动重建，避免陈旧连接
        # ---- 隔离级别 ----
        # READ COMMITTED：MySQL 默认，配合行级锁做乐观并发
        isolation_level="READ COMMITTED",
        # ---- 其它 ----
        echo=False,
        future=True,
    )

    log.info(
        "Engine 已创建",
        extra=log_extra(
            event_name="db.engine.created",
            # 不记 DSN（37 §13.1）
        ),
    )
    return engine


@asynccontextmanager
async def session_scope(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """一个 UoW（Unit of Work）范围。

    **每个调用独立 Session**，不跨模块共享。用法::

        async with session_scope(engine) as s:
            await repo.create(s, ...)     # 同一模块的多次写
            await s.commit()              # 显式提交

    异常时自动 rollback。

    ## 为什么需要显式 commit

    隐式 commit 会让「忘记提交」和「故意不提交（只读）」无法区分。
    显式写出来，读代码时就知道事务边界在哪。
    """
    from sqlalchemy.ext.asyncio import AsyncSession

    session = AsyncSession(engine, expire_on_commit=False)
    try:
        yield session
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


async def ping(engine: AsyncEngine) -> None:
    """连通性检查（供 readiness 探针）。"""
    from sqlalchemy import text

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        raise DependencyUnavailableError(
            message="数据库不可达",
            reason=ReasonCode.DEPENDENCY_TIMEOUT,
        ) from exc


@asynccontextmanager
async def read_snapshot(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """One owner UoW, stable read view for snapshot + committed event watermark.

    Uses the existing pool, restores connection isolation on close, and never
    lends this session to another module. No lock or external call is held.
    """
    from sqlalchemy.ext.asyncio import AsyncSession

    async with engine.connect() as connection:
        connection = await connection.execution_options(isolation_level="REPEATABLE READ")
        async with AsyncSession(bind=connection, expire_on_commit=False) as session:
            async with session.begin():
                yield session


async def dispose(engine: AsyncEngine) -> None:
    """释放连接池。子进程退出前必须调用。"""
    try:
        await engine.dispose()
        log.info("Engine 已释放", extra=log_extra(event_name="db.engine.disposed"))
    except Exception as exc:  # noqa: BLE001
        # 状态未知连接直接丢弃（24 §15.1）
        log.warning(
            "Engine 释放异常（连接已丢弃）",
            extra=log_extra(
                event_name="db.engine.dispose_failed",
                error_type=type(exc).__name__,
            ),
        )


def pool_stats(engine: AsyncEngine) -> dict[str, int]:
    """池状态快照（供 /internal/metrics）。键集合固定。

    **注意 overflow 可能为负**：SQLAlchemy 的 ``overflow()`` 返回
    ``checkedout - size + checkedin``，当池尚未满载时会是负数
    （例：size=4, checkedin=1, checkedout=0 → -3）。
    这**不是错误**，是池的"未饱和"程度。因此这里保留原值并加注释，
    不要 clamp 到 0——那会掩盖池配置是否真的生效。
    """
    p = engine.pool
    try:
        return {
            "size": p.size(),
            "checked_in": p.checkedin(),
            "checked_out": p.checkedout(),
            "overflow": p.overflow(),
        }
    except Exception:  # noqa: BLE001
        return {"size": 0, "checked_in": 0, "checked_out": 0, "overflow": 0}


def ensure_utc(value: datetime | None) -> datetime | None:
    """把 MySQL 读回的 ``DATETIME(6)`` 补上 UTC 时区。

    ## 为什么必须做

    `26` §2.1 规定所有 ``DATETIME(6)`` 存 UTC，但 MySQL **不存时区**——
    读回来是 naive ``datetime``。直接与 ``datetime.now(UTC)``（aware）比较会抛::

        TypeError: can't compare offset-naive and offset-aware datetimes

    这个错误只在**真实数据库**上出现，单测用内存对象时发现不了。

    约定：**库里的 DATETIME 一律视为 UTC**。因此读取边界统一补 ``UTC``。
    """
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def to_db_naive(value: datetime) -> datetime:
    """写入前转成 naive UTC（MySQL DATETIME 不接收带时区的值）。

    与 :func:`ensure_utc` 配对：写 naive、读补 UTC，全链路语义一致。
    """
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)
