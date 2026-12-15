"""结构化日志（``log.v1``）。

依据 `37` §13.1 逐条实现：

**必填字段（11 个）**
    ts / level / environment / release_id / workload / owner / instance_id /
    event_name / trace_id / span_id / safe_code

**可选字段**
    request_id / origin_trace_id / error_type / error_site / safe_reason /
    operation_id / query_plan_id / duration_ms / http_status /
    command_id / run_id / dispatch_id / event_id / causation_id

**硬性约束**
- 每行 UTF-8 JSON ≤ 4096 字节
- 不提供任意 ``message``/``body``/``dict`` 扩展
- 禁入：tenant_id/account_id/姓名/email/IP/会话ID/URL查询/文件名/
  业务正文/Prompt/回答/思维链/body/Cookie/CSRF/Auth/签名/OAuth code/
  Secret/口令/DSN/签名URL/原始异常字符串/stack/locals/SQL参数
- 内存队列 ≤256 条；满时可丢 debug/info 并累加 drop 计数
- 单文件 20MiB × 3 代

**为什么这么严**：日志一旦泄漏正文/口令，等于把数据库和私聊内容复制到
一个更容易被读的地方（Loki/磁盘/备份）。所以这里**不给**自由文本入口，
所有值必须是枚举、注册键或经验证的技术 ID。
"""

from __future__ import annotations

import json
import logging
import sys
import time
from contextvars import ContextVar
from datetime import UTC, datetime
from enum import StrEnum
from logging.handlers import RotatingFileHandler, QueueHandler, QueueListener
from pathlib import Path
from queue import Queue
from typing import Any, Final

from sparkrise.common.config.settings import Settings


class Level(StrEnum):
    """`37` §13.1 允许的 5 个级别。"""

    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


#: 级别语义（`37` §13.1，避免滥用 error）
#: - info：启动/接受/已确认完成等有限状态
#: - debug：仅隔离环境，且仍脱敏
#: - warning：受控退避/超时/临时失联/限流聚合
#: - error：**确认执行失败**或应处理的依赖失败
#: - critical：越权/重复费用/签名破坏/账本差额等红线
#: 合法 4xx 不每次打 error。

#: 禁入字段名（大小写不敏感子串匹配）。出现在 ``extra`` 里直接拒绝该字段。
FORBIDDEN_KEYS: Final[frozenset[str]] = frozenset(
    {
        # 身份与隐私
        "tenant_id", "account_id", "operator_name", "email", "ip",
        "session_id", "url", "query", "filename", "file_name",
        # 正文与模型内容
        "message", "body", "prompt", "completion", "answer", "reference",
        "chain_of_thought", "content", "text", "payload",
        # 凭据
        "cookie", "csrf", "auth", "signature", "token", "secret",
        "password", "passwd", "dsn", "apikey", "api_key", "credential",
        "oauth_code", "oauth_state", "nonce",
        # 异常细节（只记注册 error_type/error_site/safe_reason）
        "exception", "stack", "traceback", "locals", "sql", "params",
        "signed_url",
    }
)

#: 允许的扩展键（`37` §13.1 的可选字段白名单）。不在此列表的一律丢弃并计数。
ALLOWED_EXTRA_KEYS: Final[frozenset[str]] = frozenset(
    {
        "request_id", "origin_trace_id", "error_type", "error_site", "safe_reason",
        "operation_id", "query_plan_id", "duration_ms", "http_status",
        "command_id", "run_id", "dispatch_id", "event_id", "causation_id",
    }
)

#: 必须是 32 位十六进制的键（受控随机技术 ID）
_HEX32_KEYS: Final[frozenset[str]] = frozenset(
    {"trace_id", "span_id", "origin_trace_id"}
)


class _DropCounter:
    """队列满时的丢弃计数（`37` §13.1：可丢 debug/info 并累加计数）。"""

    __slots__ = ("dropped",)

    def __init__(self) -> None:
        self.dropped = 0

    def incr(self) -> None:
        self.dropped += 1


_drop_counter = _DropCounter()

#: 当前请求的 trace 上下文（由 middleware 注入）
_trace_id_var: ContextVar[str | None] = ContextVar("trace_id", default=None)
_span_id_var: ContextVar[str | None] = ContextVar("span_id", default=None)
_request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)


def set_trace_context(
    *,
    trace_id: str | None,
    span_id: str | None = None,
    request_id: str | None = None,
) -> None:
    """中间件在请求入口调用，注入当前 trace 上下文。"""
    _trace_id_var.set(trace_id)
    _span_id_var.set(span_id)
    _request_id_var.set(request_id)


def clear_trace_context() -> None:
    _trace_id_var.set(None)
    _span_id_var.set(None)
    _request_id_var.set(None)


class LogV1Formatter(logging.Formatter):
    """把 ``LogRecord`` 转成 ``log.v1`` JSON 行。

    只输出必填字段 + 白名单扩展键；超长直接**丢弃该行**（不截断后继续记）。
    """

    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self._settings = settings
        self._max_bytes = settings.log_max_bytes
        self._base: dict[str, Any] = {
            "schema_version": "log.v1",
            "environment": settings.environment.value,
            "release_id": settings.release_id,
            "workload": settings.workload.value,
            "owner": settings.owner,
            "instance_id": settings.instance_id,
        }

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": self._map_level(record.levelno),
            **self._base,
            # event_name 是静态注册键（调用方通过 extra 传入，或用 logger name 兜底）
            "event_name": getattr(record, "event_name", record.name),
            "trace_id": getattr(record, "trace_id", None) or _trace_id_var.get(),
            "span_id": getattr(record, "span_id", None) or _span_id_var.get(),
            # safe_code：注册的安全码（如 03 §223 的 E0007），无则 null
            "safe_code": getattr(record, "safe_code", None),
        }

        # 白名单扩展键
        for key in ALLOWED_EXTRA_KEYS:
            val = getattr(record, key, None)
            if val is not None:
                payload[key] = val

        # request_id 兜底取上下文
        if "request_id" not in payload:
            rid = _request_id_var.get()
            if rid:
                payload["request_id"] = rid

        # 丢弃禁入键（不报错，静默剔除——但计入 drop）
        for key in list(payload):
            low = key.lower()
            if key in ALLOWED_EXTRA_KEYS or key in {
                "ts", "level", "environment", "release_id", "workload",
                "owner", "instance_id", "event_name", "trace_id", "span_id",
                "safe_code", "schema_version",
            }:
                continue
            if any(bad in low for bad in FORBIDDEN_KEYS):
                payload.pop(key, None)
                _drop_counter.incr()

        # trace/span 必须是 32 hex；不合法就置 null（不伪造）
        for key in _HEX32_KEYS:
            val = payload.get(key)
            if val is not None and not _is_hex32(val):
                payload[key] = None

        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

        # 超长：直接丢弃整行 + 计数，绝不截断后继续记（37 §13.1）
        if len(line.encode("utf-8")) > self._max_bytes:
            _drop_counter.incr()
            return ""
        return line

    @staticmethod
    def _map_level(levelno: int) -> str:
        if levelno >= logging.CRITICAL:
            return Level.CRITICAL.value
        if levelno >= logging.ERROR:
            return Level.ERROR.value
        if levelno >= logging.WARNING:
            return Level.WARNING.value
        if levelno >= logging.INFO:
            return Level.INFO.value
        return Level.DEBUG.value


def _is_hex32(v: object) -> bool:
    if not isinstance(v, str) or len(v) != 32:
        return False
    return all(c in "0123456789abcdef" for c in v.lower())


class _DroppingQueueHandler(QueueHandler):
    """队列满时丢 debug/info 并计数，warning 以上阻塞等待（有界）。"""

    def __init__(self, queue: Queue[Any], settings: Settings) -> None:
        super().__init__(queue)
        self._queue = queue
        self._settings = settings

    def enqueue(self, record: logging.LogRecord) -> None:
        try:
            self._queue.put_nowait(record)
        except Exception:  # noqa: BLE001 - QueueFull 或其它
            if record.levelno < logging.WARNING:
                _drop_counter.incr()
                return
            # warning 以上：有界等待，仍失败则计数后丢弃（不递归记日志）
            try:
                self._queue.put(record, timeout=0.5)
            except Exception:  # noqa: BLE001
                _drop_counter.incr()


def configure_logging(settings: Settings, *, log_dir: Path | None = None) -> QueueListener | None:
    """装配 root logger。**每个进程只调用一次**（在 lifespan 或 worker 启动时）。

    返回 ``QueueListener`` 供关闭时 ``stop()``；``log_dir=None`` 时只输出 stdout。
    """
    root = logging.getLogger()
    root.setLevel(settings.log_level)

    # 清掉默认 handler，避免重复输出
    for h in list(root.handlers):
        root.removeHandler(h)

    formatter = LogV1Formatter(settings)

    # 输出端（真实写盘/写 stdout）
    sinks: list[logging.Handler] = []

    stdout_handler = logging.StreamHandler(sys.stdout)
    if settings.log_format == "console":
        # 仅开发用；仍不含正文
        stdout_handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
        )
    else:
        stdout_handler.setFormatter(formatter)
    sinks.append(stdout_handler)

    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_dir / f"{settings.workload.value}.log",
            maxBytes=settings.log_file_size,
            backupCount=settings.log_backup_count,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        sinks.append(file_handler)

    # 异步队列：37 §13.1 要求不阻塞事件循环
    q: Queue[Any] = Queue(maxsize=settings.log_queue_size)
    queue_handler = _DroppingQueueHandler(q, settings)
    root.addHandler(queue_handler)

    listener = QueueListener(q, *sinks, respect_handler_level=True)
    listener.start()
    return listener


def get_logger(event_name: str) -> logging.Logger:
    """取 logger。

    ``event_name`` 是**静态注册键**（如 ``app.startup``/``http.request``），
    不是自由文本。它同时作为 logger name，确保日志可聚合。
    """
    return logging.getLogger(event_name)


def log_extra(**kwargs: Any) -> dict[str, Any]:
    """构造 ``extra`` 的辅助函数，只允许白名单键。

    用法：``logger.info("...", extra=log_extra(error_type="timeout"))``
    """
    bad = set(kwargs) - ALLOWED_EXTRA_KEYS - {"event_name", "safe_code"}
    if bad:
        raise ValueError(
            f"log extra 含不允许的键 {sorted(bad)}；"
            f"允许：{sorted(ALLOWED_EXTRA_KEYS | {'event_name', 'safe_code'})}"
        )
    return kwargs


def dropped_count() -> int:
    """被丢弃的日志条数（供 /internal/metrics 暴露）。"""
    return _drop_counter.dropped


def _monotonic_ms() -> int:
    """便捷计时（配 duration_ms 字段用）。"""
    return int(time.monotonic() * 1000)
