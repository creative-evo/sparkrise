"""应用生命周期：启动校验、资源装配、优雅关闭。

依据：
- `24` §15.1：web 是**单 ASGI 进程**，DB 池上限 4
- 部署 §7：启动 → readiness → 升级/停机的顺序
- 部署 §12.2：配置取不到时 **fail-closed**（不启动业务能力）
- `27` §5：Redis 不可用则拒绝新认证

**启动即失败原则**：配置缺失、密钥未挂载时，进程应当**启动失败**
而不是带病运行。

**例外**：DB/Redis 不可达时**不阻止启动**，而是让 readiness 探针失败。
理由：滚动重启时 DB 可能短暂不可用，若进程直接退出会形成崩溃循环。
readiness 失败让负载均衡摘流量，进程活着等依赖恢复即可。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI

from sparkrise.common.config.settings import Environment, Settings, Workload, get_settings
from sparkrise.common.observability.logging import configure_logging, get_logger

if TYPE_CHECKING:
    from logging.handlers import QueueListener

    from redis.asyncio.client import Redis
    from sqlalchemy.ext.asyncio import AsyncEngine

    from sparkrise.modules.account.application.login_limiter import LoginRateLimiter
    from sparkrise.modules.account.application.session_service import SessionService
    from sparkrise.modules.account.infrastructure.persistence.repositories import (
        AccountRepository,
    )

log = get_logger("app.lifespan")


class AppState:
    """挂在 ``app.state.sr`` 上的运行时对象。

    只放**进程级单例**。**不**放业务状态（`24` §1：common 无业务真值）。
    """

    __slots__ = (
        "settings",
        "log_listener",
        "ready",
        "engine",
        "cache",
        "work_redis",
        "sessions",
        "limiter",
        "repo",
        "ports",
        "startup_errors",
        "readiness",
        "private_event_cursors",
        "sse_quota",
        "stream_auth_loader",
        "signed_config",
    )

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.log_listener: QueueListener | None = None
        self.ready = False
        #: 生产签署配置闸门（§12.2）；非生产为 None。
        #: readiness 据此判断「有效配置」是否还成立——过期即不 ready。
        self.signed_config: Any | None = None
        self.engine: AsyncEngine | None = None
        self.cache: Redis | None = None
        self.work_redis: Redis | None = None
        self.sessions: SessionService | None = None
        self.limiter: LoginRateLimiter | None = None
        self.repo: AccountRepository | None = None
        #: 跨模块 typed port 的装配结果（`app/ports.py`）；DB 未就绪时为 None。
        #:
        #: 路由**必须**经它拿端口，不得自己 ``new`` 适配器：装配点只有一个，
        #: 换实现不改业务代码。
        self.ports: Any | None = None
        #: 启动时遇到的非致命错误（供 readiness 报告）
        self.startup_errors: list[str] = []
        from sparkrise.app.readiness import ReadinessProbe

        self.readiness = ReadinessProbe(self)
        from functools import partial

        from sparkrise.app.middleware.auth import load_auth_state
        from sparkrise.common.auth.private_events import PrivateEventCursors
        from sparkrise.common.secrets.file_ports import FileKeyPort, FileSecretPort, KeyPurpose
        from sparkrise.common.transport.sse import MemorySseQuota

        self.private_event_cursors = PrivateEventCursors(
            lambda: FileKeyPort(FileSecretPort(settings)).load_key(KeyPurpose.PRIVATE_EVENTS), settings.environment.value,
        )
        self.sse_quota = MemorySseQuota()
        self.stream_auth_loader = partial(load_auth_state, self)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """启动/关闭钩子。

    启动顺序（与部署 §7 一致）：
    1. 读配置（缺失即抛错，进程退出）
    2. 装配日志（之后所有日志都走 log.v1）
    3. 装配 DB / cache / work / 服务对象
    4. 标记 ready（readiness 探针据此返回）
    5. 关闭时逆序释放
    """
    # 1. 配置（get_settings 有缓存，缺失必填项会抛 ValidationError）
    settings = get_settings()

    # web 必须是单进程；如果配置的 workload 不是 web，说明起错了 entrypoint
    if settings.workload is not Workload.WEB:
        raise RuntimeError(
            f"app.main 只能以 web workload 启动，当前为 {settings.workload.value}；"
            f"worker 请用 runtime.celery_app，control 请用 runtime.control"
        )

    # 2. 日志
    from pathlib import Path

    # 日志文件目录：显式配置 ``log_dir`` 优先（生产/staging 由部署设置为
    # /app/logs，对应每 workload 独立日志卷，供 Alloy 采 .log）；未配置时
    # 仅 dev 写本地 ./logs 兼容旧行为，其余只写 stdout。
    if settings.log_dir:
        log_dir = Path(settings.log_dir)
    else:
        log_dir = Path("logs") if settings.environment.value == "dev" else None

    # 2.5 生产：取并验签 Nacos 整版快照（§12.2 首次无有效快照拒业务启动）。
    #     **在装配任何资源之前**做：快照过不了，就不该先建连接池再被别人调用。
    #     放在 configure_logging 之前是因为签署的 log_level 要参与日志装配，
    #     而 configure_logging 只能调一次；代价是这一步失败的异常走默认 stderr。
    #     非生产不取（本地没有 Nacos），但生产分支没有任何豁免。
    gate = None
    if settings.environment is Environment.PRODUCTION:
        from sparkrise.common.config.bootstrap import load_signed_config

        gate = await load_signed_config(settings)
        # 受审的 log_level 是 boot 期可应用项（值域已在闸门里校验过）；
        # 连接/池/地址类改动按 §12.2 属重启型，不在运行中热改。
        signed_level = gate.snapshot.safe_config.get("log_level")
        if signed_level:
            settings = settings.model_copy(update={"log_level": signed_level})
        # 到期前自动续期（§12.2）：不续就只能在 valid_until 到期后全站停摆等重启
        gate.start_refresh()

    listener = configure_logging(settings, log_dir=log_dir)

    state = AppState(settings)
    state.log_listener = listener
    state.signed_config = gate
    app.state.sr = state

    # 3. 装配资源。**DB/Redis 失败不阻止启动**，只记录到 startup_errors。
    state.engine = _try("db_engine", state, _build_engine, settings)
    state.cache = _try("redis_cache", state, _build_cache, settings)
    state.work_redis = _try("redis_work", state, _build_work, settings)

    if state.cache is not None:
        from sparkrise.modules.account.application.login_limiter import LoginRateLimiter
        from sparkrise.modules.account.application.session_service import SessionService

        state.sessions = SessionService(state.cache, settings)
        state.limiter = LoginRateLimiter(state.cache, settings)

    if state.engine is not None:
        from sparkrise.modules.account.infrastructure.persistence.repositories import (
            AccountRepository,
        )

        state.repo = AccountRepository()

        # 跨模块 typed port（点数冻结/结算/释放、viral 交接）
        #
        # DB 就绪才装配：适配器都要 engine 开自己的 UoW。装配失败**不阻止启动**
        # （登录/素材等核心能力不依赖它们），但真正用到时是显式 503，
        # 不会静默跳过——静默跳过曾经让「点数预约」变成一条没人消费的事件。
        try:
            from sparkrise.app.ports import build_ports

            state.ports = build_ports(state.engine)
        except Exception as exc:  # noqa: BLE001 - 端口装配失败不阻止启动
            state.startup_errors.append(f"ports: {type(exc).__name__}")
            log.error(
                "跨模块端口装配失败（点数/交接相关接口将显式 503）",
                extra={
                    "event_name": "app.ports.failed",
                    "error_type": type(exc).__name__,
                },
            )

    log.info(
        "web 启动",
        extra={"event_name": "app.startup", "duration_ms": 0},
    )

    # 3.4 外部能力注册（LLM 类 5 个；`UE-port-20` 的另一半）
    #
    # ## 为什么 web 也要注册
    #
    # 真正外呼的是 worker。但**启动自检在 web 进程里跑**：web 不注册，
    # 自检就会一直报「12 个全缺」——即使 worker 那边配好了。那种日志会让
    # 运维以为配置没生效。所以 web 侧也按同一份配置注册一遍，
    # 让「启动日志里的 missing 列表」等于「部署的真实缺什么」。
    #
    # 未配置 → 不注册（不是注册假实现）：5 个能力照旧显式
    # PortNotConfiguredError，自检如实列为 missing。
    try:
        from sparkrise.app.provider_registry import register_configured_ports

        registered = register_configured_ports(settings)
        if registered:
            log.info(
                "外部能力已注册（LLM 类）",
                extra={
                    "event_name": "app.external_ports.registered",
                    "registered_count": len(registered),
                },
            )
    except Exception as exc:  # noqa: BLE001 - 注册失败不阻止启动（用到时显式 503）
        state.startup_errors.append(f"providers: {type(exc).__name__}")
        log.error(
            "外部能力注册失败（相关能力调用时将显式 503）",
            extra={"event_name": "app.external_ports.register_failed",
                   "error_type": type(exc).__name__},
        )

    # 3.5 外部能力端口自检（`UE-port-20`）
    #
    # ## 为什么必须在启动时说出来
    #
    # `common/external_ports.py` 的设计是「没注册就显式失败」——这比假成功好。
    # 但**失败发生在运行时**：用户点了「生成」、等了几十秒，才看到
    # `PortNotConfiguredError`。运维部署完是不知道的。
    #
    # 更糟的是**全仓生产侧 0 处 `register_port()`**：12 个能力全部未注册，
    # 而启动过程一言不发。于是「部署成功」和「能力可用」被混为一谈。
    #
    # 所以这里在启动日志里如实报出：
    # - 已注册几个 / 共定义几个
    # - 缺哪些（按能力名列出）
    #
    # **不改启动流程**（不阻止启动）：外部能力是可选的，缺了只是对应功能
    # 不可用，核心的登录/素材元数据/规划 CRUD 仍能跑。但必须**可见**。
    try:
        from sparkrise.common.external_ports import (
            CAPABILITIES,
            registered_capabilities,
        )

        registered = registered_capabilities()
        missing = [c for c in CAPABILITIES if c not in registered]
        if missing:
            log.warning(
                "外部能力端口未注册：以下功能将在运行时报 PortNotConfiguredError",
                extra={
                    "event_name": "app.external_ports.missing",
                    "registered": registered,
                    "missing": missing,
                    "registered_count": len(registered),
                    "total_count": len(CAPABILITIES),
                },
            )
        else:
            log.info(
                "外部能力端口已全部注册",
                extra={
                    "event_name": "app.external_ports.ready",
                    "registered_count": len(registered),
                },
            )
    except Exception as exc:  # noqa: BLE001 - 自检失败不得阻止启动
        log.warning(
            "外部能力端口自检失败（不影响启动）",
            extra={"event_name": "app.external_ports.check_failed", "error": str(exc)},
        )

    # 4. ready
    state.ready = True

    # 4.5 监控心跳：web 的 10 秒心跳在装配期起（`59` W-11）；metrics_enabled=False
    #     时 Heartbeat 不启线程，只刷一次内存快照，无对外可见内容。
    #     启动失败不阻止 web 就绪（观测不得进入业务关键路径，`49` §7 末）。
    try:
        from sparkrise.app.internal_metrics import start_web_heartbeat

        start_web_heartbeat(settings, state)
    except Exception as exc:  # noqa: BLE001 - 指标装配失败不影响业务启动
        log.warning(
            "web 指标心跳未启动（不影响业务）",
            extra={"event_name": "app.metrics.start_failed",
                   "error_type": type(exc).__name__},
        )

    try:
        yield
    finally:
        # 5. 关闭：先摘 ready，让 readiness 立刻失败，再释放资源
        state.ready = False
        try:
            from sparkrise.app.internal_metrics import stop_web_heartbeat

            stop_web_heartbeat()
        except Exception:  # noqa: BLE001 - 关闭阶段不因指标清理抛异常
            pass
        log.info("web 关闭", extra={"event_name": "app.shutdown"})

        if state.signed_config is not None:
            await _quiet("signed_config_refresh", state.signed_config.stop_refresh())

        from sparkrise.common.db import dispose as dispose_db
        from sparkrise.common.redis_client import close as close_redis

        if state.work_redis is not None:
            await _quiet("redis_work", close_redis(state.work_redis))
        if state.cache is not None:
            await _quiet("redis_cache", close_redis(state.cache))
        if state.engine is not None:
            await _quiet("db_engine", dispose_db(state.engine))
        if state.log_listener is not None:
            state.log_listener.stop()


def _try(name: str, state: AppState, fn, settings: Settings):
    """尝试装配一个资源；失败记录但不中断启动。"""
    try:
        return fn(settings)
    except Exception as exc:  # noqa: BLE001
        state.startup_errors.append(f"{name}: {type(exc).__name__}")
        log.error(
            "资源装配失败（readiness 将不可用）",
            extra={
                "event_name": "app.resource.failed",
                "error_type": type(exc).__name__,
                "error_site": name,
            },
        )
        return None


async def _quiet(site: str, coro) -> None:
    """等待一个清理协程；异常只记录不抛。"""
    try:
        await coro
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "资源释放异常",
            extra={
                "event_name": "app.resource.dispose_failed",
                "error_type": type(exc).__name__,
                "error_site": site,
            },
        )


def _build_engine(settings: Settings):
    """延迟导入，避免无 DB 场景（如单测）导入 SQLAlchemy。"""
    from sparkrise.common.db import build_engine

    return build_engine(settings)


def _build_cache(settings: Settings):
    from sparkrise.common.redis_client import build_cache_client

    if not settings.redis_cache_password.get_secret_value():
        raise RuntimeError("redis_cache_password 未配置")
    return build_cache_client(settings)


def _build_work(settings: Settings):
    from sparkrise.common.redis_client import build_work_client

    if not settings.redis_work_password.get_secret_value():
        raise RuntimeError("redis_work_password 未配置")
    return build_work_client(settings)
