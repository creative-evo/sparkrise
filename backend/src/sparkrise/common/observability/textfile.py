"""workload 自身 ``.prom`` 的原子写入（textfile）。

依据：
- `24` §20：control/六 worker **各自**原子写自身 prom textfile，不另开 HTTP/Nacos 注册/诊断 DB 池
- `49` §4：采集文件带 **来源/观测时间/版本/新鲜度**，原子替换
- `37` §13.3：仅原子替换自身 ``.prom``；心跳缺失显示缺失，**不补 0**

## 为什么"保留文件 + 时间戳停滞"而不是"过期删文件"

写方停写后文件内容与 `sr_workload_sample_timestamp_seconds` 一起停住，
Prometheus 每轮仍抓到同样的值——所以 stale 必须由规则按
``time() - ts`` 判定（`59` §3.2）。在这里写"age/健康分"会把陈旧值固化成
新观测；过期就删文件又会让 series 消失、只能靠 ``absent()`` 兜底。

## 原子性

同目录临时文件 → ``os.replace()``（同目录 rename 是原子的）→ 目录内不留半写
文件。失败只累计 ``sr_textfile_write_failures_total`` 并记日志，**不阻塞业务**
（`49` §7 末：监控不得进入业务同步关键路径）。
"""

from __future__ import annotations

import contextlib
import os
import threading
import time
from pathlib import Path

from sparkrise.common.config.settings import Settings
from sparkrise.common.observability import metrics
from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("observability.textfile")

#: 单文件上限。文件是全量重写（非追加），正常只有几十行；超限说明有 bug，宁可不写。
MAX_TEXTFILE_BYTES = 64 * 1024

#: 写失败累计（M-17 `sr_textfile_write_failures_total`）
_failures = 0


def write_failures() -> int:
    """累计写失败次数（进程内单调；被自己写进 .prom）。"""
    return _failures


def prom_path(settings: Settings) -> Path:
    """本 workload 的 ``.prom`` 路径。"""
    return Path(settings.metrics_textfile_dir) / f"{settings.workload.value}.prom"


def child_pid_path(settings: Settings) -> Path:
    """worker 子进程的初始化证据文件（**不是** ``.prom``，不进 textfile 采集）。"""
    return Path(settings.metrics_textfile_dir) / f"{settings.workload.value}.child.pid"


def write_atomic(path: Path, content: str) -> None:
    """同目录临时文件 + ``os.replace``。异常向上抛，由调用方决定计数时机。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    # 临时文件名带 pid+线程 id：同进程里心跳线程与手动触发同时写时不会互相
    # 覆盖同一个临时文件（第二个 replace 会因前者已移走而失败）
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def render_workload_prom(
    settings: Settings,
    *,
    observed_at: float,
    probe_status: str,
    child_alive: int | None = None,
    bootstrap_ready: int | None = None,
    execution_slots: int | None = None,
) -> str:
    """构造 ``.prom`` 正文（`59` §3.2 骨架）。

    ``child_alive``/``bootstrap_ready``/``execution_slots`` 只有对应 workload 才给：
    没有的东西不出 series，**不补 0**（`49` §5）。
    """
    if probe_status not in metrics.PROBE_STATUSES:
        raise ValueError(f"probe_status 必须是 {metrics.PROBE_STATUSES} 之一")

    env = settings.environment.value
    workload = settings.workload.value
    role, lane = metrics.role_and_lane(workload)
    base = {"environment": env, "workload": workload}

    samples: list[tuple[str, dict[str, str], float]] = [
        (
            "sr_workload_info",
            {**base, "owner": settings.owner, "role": role, "lane": lane,
             "release": settings.release_id},
            1,
        ),
        # 秒级足够判 30 秒新鲜度；取整避免 .prom 里出现浮点噪声
        ("sr_workload_sample_timestamp_seconds", base, int(observed_at)),
        ("sr_workload_probe_status", {**base, "status": probe_status}, 1),
        ("sr_textfile_write_failures_total", base, write_failures()),
    ]
    if execution_slots is not None:
        samples.append(("sr_workload_execution_slots", {**base, "lane": lane}, execution_slots))
    if child_alive is not None:
        samples.append(("sr_worker_child_alive", {**base, "role": role}, child_alive))
    if bootstrap_ready is not None:
        samples.append(("sr_worker_bootstrap_ready", {**base, "role": role}, bootstrap_ready))

    # 每个 family 只有一条 series，所以 TYPE 与样本相邻即已满足"同族连续"
    lines: list[str] = ["# 全量重写（非追加）：来源/观测时间/版本/新鲜度随身携带"]
    for name, labels, value in samples:
        lines.append(metrics.type_line(name))
        lines.append(metrics.format_sample(name, labels, value))
    return "\n".join(lines) + "\n"


def write_workload_prom(
    settings: Settings,
    *,
    observed_at: float | None = None,
    probe_status: str = "ok",
    child_alive: int | None = None,
    bootstrap_ready: int | None = None,
    execution_slots: int | None = None,
) -> bool:
    """原子重写自身 ``.prom``。返回是否写入成功（失败只计数，不抛）。"""
    global _failures
    if not settings.metrics_enabled or not settings.metrics_textfile_dir:
        return False  # 默认关闭：未启用就不碰磁盘
    try:
        content = render_workload_prom(
            settings,
            observed_at=time.time() if observed_at is None else observed_at,
            probe_status=probe_status,
            child_alive=child_alive,
            bootstrap_ready=bootstrap_ready,
            execution_slots=execution_slots,
        )
        if len(content.encode("utf-8")) > MAX_TEXTFILE_BYTES:
            raise ValueError("textfile 超过单文件上限")
        write_atomic(prom_path(settings), content)
        return True
    except Exception as exc:  # noqa: BLE001 - 监控失败不得进入业务关键路径
        _failures += 1
        log.warning(
            "textfile 写入失败（已计数，不阻塞业务）",
            extra=log_extra(
                event_name="metrics.textfile.write_failed",
                error_type=type(exc).__name__,
            ),
        )
        return False


def mark_child_bootstrapped(settings: Settings) -> None:
    """子进程装配成功后写自己的 pid，作为父进程侧的初始化证据。"""
    global _failures
    if not settings.metrics_enabled or not settings.metrics_textfile_dir:
        return
    try:
        write_atomic(child_pid_path(settings), str(os.getpid()))
    except Exception as exc:  # noqa: BLE001 - 同上，不阻塞子进程消费队列
        _failures += 1
        log.warning(
            "子进程初始化证据写入失败",
            extra=log_extra(
                event_name="metrics.textfile.child_marker_failed",
                error_type=type(exc).__name__,
            ),
        )


def child_bootstrap_pid(settings: Settings) -> int | None:
    """父进程读子进程的初始化证据 pid；文件缺失/内容非法返回 ``None``。"""
    if not settings.metrics_textfile_dir:
        return None
    try:
        return int(child_pid_path(settings).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def reset_write_failures() -> None:
    """清空写失败累计（单测用）。"""
    global _failures
    _failures = 0
