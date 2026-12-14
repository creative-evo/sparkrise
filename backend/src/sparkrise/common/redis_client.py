"""Redis 客户端（两实例，**不可混用**）。

依据：
- `24` §16：cache 可重建（会话/限流/显示缓存），work 承载任务（丢失即丢业务）
- 部署 §16.2：两实例均 `noeviction`，work 开 AOF everysec
- `26` §3.3：会话键 ``sr:session:v1:{sha256(token)}``
- `27` §5：Redis 不可用则 **fail-closed**，拒绝新认证而非降级

## 为什么不用连接池共享

cache 与 work 是两个独立实例、独立认证、独立 ACL。
共用一个客户端会导致：

- 会话写进 work（D 盘满时任务也丢）
- ACL 失效（一个账号同时能读会话和队列）
- 故障扩散（cache 慢拖死任务队列）

所以：**两个客户端，各自池，各自用途**。
"""

from __future__ import annotations

from redis.asyncio import Redis
from redis.asyncio.client import Redis as AsyncRedis

from sparkrise.common.config.settings import Settings
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("common.redis")

#: 连接池上限。cache 与 work 分别计。
#:
#: 依据 `24` §16：web 是主要 cache 消费者（会话/CSRF/限流），
#: 给 20 足够；worker 只用 work（Inbox 去重），给 10。
CACHE_POOL_MAX = 20
WORK_POOL_MAX = 10


def build_cache_client(settings: Settings) -> Redis:
    """cache 实例客户端（会话/CSRF/nonce/限流/显示缓存）。"""
    from redis.asyncio import Redis
    from redis.asyncio.retry import Retry
    from redis.backoff import NoBackoff

    client = Redis(
        host=settings.redis_cache_host,
        port=settings.redis_cache_port,
        password=settings.redis_cache_password.get_secret_value(),
        db=0,
        decode_responses=True,
        max_connections=CACHE_POOL_MAX,
        socket_timeout=2.0,
        socket_connect_timeout=2.0,
        # cache 不可用时**快速失败**，不长时间重试拖死请求。
        # redis-py 6 起 ``retry_on_timeout`` 已废弃（TimeoutError 默认包含在
        # Retry.supported_errors 里），用 ``retry`` 显式表达「一次都不重试」。
        retry=Retry(NoBackoff(), 0),
        health_check_interval=30,
    )
    log.info("cache 客户端已创建", extra=log_extra(event_name="redis.cache.created"))
    return client


def build_work_client(settings: Settings) -> Redis:
    """work 实例客户端（Inbox 去重/租约/幂等回执）。

    **不用于 Celery**——Celery 走自己的 Kombu 连接（`runtime/celery_app.py`）。
    这个客户端只给业务读写 work 命名空间下的 key。
    """
    from redis.asyncio import Redis
    from redis.asyncio.retry import Retry
    from redis.backoff import NoBackoff

    client = Redis(
        host=settings.redis_work_host,
        port=settings.redis_work_port,
        password=settings.redis_work_password.get_secret_value(),
        db=0,
        decode_responses=True,
        max_connections=WORK_POOL_MAX,
        socket_timeout=5.0,
        socket_connect_timeout=2.0,
        # work 是业务关键路径，允许一次重试。
        # redis-py 6 起 ``retry_on_timeout`` 已废弃，改由 Retry 表达：
        # retries=1 且 supported_errors 默认含 ConnectionError/TimeoutError，
        # 与旧的 retry_on_timeout=True 语义一致。
        retry=Retry(NoBackoff(), 1),
        health_check_interval=30,
    )
    log.info("work 客户端已创建", extra=log_extra(event_name="redis.work.created"))
    return client


async def ping(client: AsyncRedis) -> bool:
    """连通性检查（供 readiness）。失败返回 False，不抛。"""
    try:
        return bool(await client.ping())
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "redis 不可达",
            extra=log_extra(
                event_name="redis.ping.failed",
                error_type=type(exc).__name__,
            ),
        )
        return False


async def close(client: AsyncRedis) -> None:
    """关闭客户端（释放连接池）。"""
    try:
        await client.aclose()  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        try:
            await client.close()  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
