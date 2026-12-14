"""Redis key 命名与 Outbox/Inbox 合同。

依据：
- `24` §22：Celery ``global_keyprefix`` 固定 ``sr:celery:v1:{environment}:``
- `24` §16：``cache`` 与 ``work`` 分离，**不得混用**
- `31` §375：Outbox → ``event:{route_key}:{route_version}``
- `31` §325：本地 Inbox，跨模块只走 typed port
- 部署 §16.2：两 Redis 均 ``noeviction``

## 为什么 key 命名要集中管理

Redis 是**扁平命名空间**。如果各模块自己拼 key：

- 两个模块可能撞名（``asset:lock`` 与 ``asset:lock`` 是不同用途）
- 改环境时容易漏改前缀（``dev`` 的数据写进 ``production``）
- 无法做前缀级 ACL（不同 workload 只给自己前缀的权限）

所以：**所有 Redis key 必须经本模块生成**，禁止业务代码手写 ``redis.set("xxx")``。
"""

from __future__ import annotations

import hashlib
from enum import StrEnum

from sparkrise.common.config.settings import Environment, Workload

#: 全局根前缀。与 Celery 的 ``global_keyprefix`` 同层级但独立命名，
#: 避免业务 key 与 Celery 内部 key 混在一个命名空间。
ROOT_PREFIX = "sr"


class KeySpace(StrEnum):
    """两 Redis 的用途分工（`24` §16）。

    **不可混用**：cache 可重建（会话/限流/显示缓存），
    work 承载任务（队列/租约/Inbox），丢了会丢业务。
    """

    CACHE = "cache"
    WORK = "work"


class KeyKind(StrEnum):
    """key 的业务类型（决定 TTL 与淘汰容忍度）。"""

    # ---- cache ----
    SESSION = "sess"  # 会话（可重建：丢了重新登录）
    CSRF = "csrf"  # CSRF token
    NONCE = "nonce"  # OAuth nonce/state
    RATE_LIMIT = "rl"  # 限流计数
    VIEW_CACHE = "view"  # 显示缓存（可重建）

    # ---- work ----
    LEASE = "lease"  # control 租约
    IDEMPOTENCY = "idem"  # 幂等回执
    INBOX = "inbox"  # 本地 Inbox 去重
    DUE_LOCK = "duelock"  # 到期任务分布式锁
    PRIVACY_EPOCH = "pepoch"  # 隐私版本水位


#: kind → 归属的 Redis 实例（**硬映射，不可跨**）
KIND_TO_SPACE: dict[KeyKind, KeySpace] = {
    KeyKind.SESSION: KeySpace.CACHE,
    KeyKind.CSRF: KeySpace.CACHE,
    KeyKind.NONCE: KeySpace.CACHE,
    KeyKind.RATE_LIMIT: KeySpace.CACHE,
    KeyKind.VIEW_CACHE: KeySpace.CACHE,
    KeyKind.LEASE: KeySpace.WORK,
    KeyKind.IDEMPOTENCY: KeySpace.WORK,
    KeyKind.INBOX: KeySpace.WORK,
    KeyKind.DUE_LOCK: KeySpace.WORK,
    KeyKind.PRIVACY_EPOCH: KeySpace.WORK,
}


def key(
    kind: KeyKind,
    *parts: str,
    environment: Environment,
) -> str:
    """生成一个 Redis key。

    格式：``sr:{env}:{space}:{kind}:{part1}:{part2}...``

    ``parts`` 中的每段会做安全化：只保留 ``[a-zA-Z0-9_-]``，
    其它字符替换为 ``_``，防止注入 ``:*`` 或换行导致 key 结构破坏。
    """
    space = KIND_TO_SPACE[kind]
    safe = [_sanitize(p) for p in parts]
    segments = [ROOT_PREFIX, environment.value, space.value, kind.value, *safe]
    return ":".join(segments)


def _sanitize(part: str) -> str:
    """把动态段安全化为 ``[a-zA-Z0-9_-]``。

    **不**直接拒绝非法字符——调用方传入的是 ID/名称，转义比抛错更实用。
    但转义后长度限 64，防止超长 key。
    """
    out = "".join(c if (c.isalnum() or c in "-_") else "_" for c in part)
    if len(out) > 64:
        # 超长时用摘要替代，保证确定性且不丢唯一性
        out = "h" + hashlib.sha256(part.encode()).hexdigest()[:24]
    return out or "_"


def celery_prefix(environment: Environment) -> str:
    """Celery 的 ``global_keyprefix``（`24` §22）。

    必须是 ``sr:celery:v1:{environment}:`` —— **不含** pool/workload/instance。
    """
    return f"sr:celery:v1:{environment.value}:"


class OutboxDestination:
    """Outbox 投递目标（`31` §375）。

    ``event:{route_key}:{route_version}``
    """

    __slots__ = ("route_key", "route_version")

    def __init__(self, route_key: str, route_version: str) -> None:
        import re

        if not re.fullmatch(r"[a-z0-9_.\-]{1,48}", route_key):
            raise ValueError(f"route_key 非法: {route_key!r}")
        if not re.fullmatch(r"[a-z0-9_.\-]{1,32}", route_version):
            raise ValueError(f"route_version 非法: {route_version!r}")
        self.route_key = route_key
        self.route_version = route_version

    def __str__(self) -> str:
        return f"event:{self.route_key}:{self.route_version}"

    @classmethod
    def parse(cls, s: str) -> OutboxDestination:
        if not s.startswith("event:"):
            raise ValueError(f"destination 必须以 event: 开头: {s!r}")
        body = s[len("event:") :]
        if ":" not in body:
            raise ValueError(f"destination 缺少 route_version: {s!r}")
        route_key, route_version = body.rsplit(":", 1)
        return cls(route_key, route_version)


class InboxKey:
    """本地 Inbox 去重键（`31` §325：本地 Inbox，不跨服务）。

    ``consumer`` + ``event_id`` 唯一确定「这条事件被该消费者处理过」。
    """

    __slots__ = ("consumer", "event_id")

    def __init__(self, consumer: str, event_id: str) -> None:
        if len(event_id) != 32 or any(
            c not in "0123456789abcdef" for c in event_id.lower()
        ):
            raise ValueError("event_id 必须是 32 位十六进制")
        self.consumer = consumer
        self.event_id = event_id.lower()

    def redis_key(self, environment: Environment) -> str:
        return key(KeyKind.INBOX, self.consumer, self.event_id, environment=environment)


#: 各 KeyKind 的建议 TTL（秒）。``None`` = 不设自动过期（靠业务清理）。
#:
#: 依据：
#: - 会话：`27` §14.2 会话有效期
#: - 限流：`31` §410 登录失败 15 分钟窗口
#: - 幂等：与 Outbox 保留期对齐（`31` §375）
#: - 租约：`24` §16 租约续期间隔的 3 倍
SUGGESTED_TTL: dict[KeyKind, int | None] = {
    KeyKind.SESSION: 24 * 3600,
    KeyKind.CSRF: 2 * 3600,
    KeyKind.NONCE: 10 * 60,
    KeyKind.RATE_LIMIT: 15 * 60,
    KeyKind.VIEW_CACHE: 60,
    KeyKind.LEASE: 30,
    KeyKind.IDEMPOTENCY: 24 * 3600,
    KeyKind.INBOX: 7 * 24 * 3600,
    KeyKind.DUE_LOCK: 60,
    KeyKind.PRIVACY_EPOCH: None,
}


def workload_key_prefixes(workload: Workload, environment: Environment) -> list[str]:
    """某 workload 应有的 key 前缀（供 Redis ACL 生成参考）。

    注意：**不用于实际 ACL 下发**——ACL 需按锁定 Kombu 真实命令生成
    （`24` §15.2 原文：「ACL 须按锁定 Kombu 真实命令/键和共享 unacked 实现生成与实测」）。
    这里只给出业务 key 的可见前缀。
    """
    env = environment.value
    # cache 类：web 与 control 可读写；worker 只读会话态的场景另审
    cache_prefix = f"{ROOT_PREFIX}:{env}:{KeySpace.CACHE.value}:"
    work_prefix = f"{ROOT_PREFIX}:{env}:{KeySpace.WORK.value}:"
    celery = celery_prefix(environment)

    if workload is Workload.WEB:
        return [cache_prefix, f"{work_prefix}{KeyKind.IDEMPOTENCY.value}:", celery]
    if workload is Workload.CONTROL:
        return [work_prefix, celery]
    return [f"{work_prefix}{KeyKind.INBOX.value}:", celery]
