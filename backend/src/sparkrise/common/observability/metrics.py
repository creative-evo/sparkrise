"""内存指标 registry 与 Prometheus 文本渲染。

依据：
- `31` §17：web `GET /internal/metrics` **只读内存**，单次 ≤256KiB / 1 秒
- `37` §13.3：指标只登记 name/type/unit/允许 labels/取值范围/敏感等级；
  `sr_` 前缀、秒/字节单位、累计 counter 用 `_total`、时长用 histogram
- `59` §3.6：下面的 ``METRIC_SPECS`` 就是登记表（M-01~M-21 逐行对应）

**不查业务表**：这里的值只能来自进程内计数或已有运维快照
（``logging.dropped_count()``、``control.stats``、``db.pool_stats``）。
抓取时不允许扫描模块库或跑聚合（`36` 查询预算）。

**未登记不得出现**：写值必须命中 ``METRIC_SPECS``，label 键集合必须与登记的
完全一致——否则拼错的指标名/多带一个 label 会变成不受管的无限基数序列。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

#: 单次响应体上限（`31` §17「≤256KiB」）
MAX_PAYLOAD_BYTES: Final[int] = 256 * 1024
#: 单次渲染时间预算（同上「1 秒」）
MAX_RENDER_SECONDS: Final[float] = 1.0

#: 非 worker workload 的 lane 取值。用固定枚举而不是空串：空 label 值在 PromQL
#: 里与"缺失"难区分，`-` 明确表示"该 workload 无 lane"。
NO_LANE: Final[str] = "-"

#: 直方图桶（秒/字节共用一套）。当前只有 `sr_metrics_render_duration_seconds`
#: 真正产生观测；HTTP/SSE 时长上线时若分位需求不同再回登记表批准，不在这里各写一份。
HISTOGRAM_BUCKETS: Final[tuple[float, ...]] = (
    0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0,
)


class MetricType(StrEnum):
    """登记表的 ``type`` 列。"""

    COUNTER = "counter"
    GAUGE = "gauge"
    HISTOGRAM = "histogram"


@dataclass(frozen=True, slots=True)
class MetricSpec:
    """登记表的一行（`37` §13.3 六列 + 裁剪顺序）。"""

    name: str
    kind: MetricType
    unit: str
    labels: tuple[str, ...]
    value_range: str
    sensitivity: str  # A=公开无敏感(仅枚举/计数) B=受控运维元数据(仅私网)
    source: str
    #: 渲染超预算时的裁剪顺序：0 = 不裁（健康判定要用），越大越先裁
    trim_rank: int = 0


#: **唯一指标登记表**（`59` §3.6 M-01~M-21 + 用户批准新增的连接池 4 条 M-22~M-25）。
METRIC_SPECS: Final[tuple[MetricSpec, ...]] = (
    MetricSpec("sr_http_requests_total", MetricType.COUNTER, "次",
               ("environment", "workload", "role", "operation", "safe_code"),
               "单调递增", "A", "web registry"),
    MetricSpec("sr_http_request_duration_seconds", MetricType.HISTOGRAM, "秒",
               ("environment", "workload", "role", "operation"),
               "≥0", "A", "web registry", trim_rank=1),
    MetricSpec("sr_app_ready", MetricType.GAUGE, "布尔",
               ("environment", "workload"), "0/1", "A", "web readiness（本地必要依赖）"),
    MetricSpec("sr_sse_active_connections", MetricType.GAUGE, "个",
               ("environment", "workload", "role"), "≥0", "A", "web"),
    MetricSpec("sr_sse_rejected_total", MetricType.COUNTER, "次",
               ("environment", "workload", "role", "safe_code"),
               "单调", "A", "web"),
    MetricSpec("sr_sse_first_event_wait_seconds", MetricType.HISTOGRAM, "秒",
               ("environment", "workload", "role"),
               "≥0", "A", "web（首个持久事件等待）", trim_rank=1),
    MetricSpec("sr_sse_heartbeat_interrupt_total", MetricType.COUNTER, "次",
               ("environment", "workload", "role"), "单调", "A", "web"),
    MetricSpec("sr_metrics_payload_bytes", MetricType.GAUGE, "字节",
               ("environment", "workload"), "0..262144", "B",
               "web registry（证明 ≤256KiB）"),
    MetricSpec("sr_metrics_render_duration_seconds", MetricType.HISTOGRAM, "秒",
               ("environment", "workload"), "≥0（≤1）", "B", "web registry"),
    MetricSpec("sr_log_dropped_total", MetricType.COUNTER, "条",
               ("environment", "workload", "level"), "单调", "A",
               "logging.dropped_count()"),
    MetricSpec("sr_workload_info", MetricType.GAUGE, "常量 1",
               ("environment", "workload", "owner", "role", "lane", "release"),
               "恒 1", "B", "textfile"),
    MetricSpec("sr_workload_sample_timestamp_seconds", MetricType.GAUGE, "秒",
               ("environment", "workload"), "Unix 秒", "B",
               "textfile（新鲜度判定唯一依据）"),
    MetricSpec("sr_workload_probe_status", MetricType.GAUGE, "常量 1",
               ("environment", "workload", "status"),
               "恒 1", "B", "textfile"),
    MetricSpec("sr_worker_child_alive", MetricType.GAUGE, "布尔",
               ("environment", "workload", "role"), "0/1", "B", "worker 父写"),
    MetricSpec("sr_worker_bootstrap_ready", MetricType.GAUGE, "布尔",
               ("environment", "workload", "role"), "0/1", "B", "worker 父写（子初始化证据）"),
    MetricSpec("sr_workload_execution_slots", MetricType.GAUGE, "个",
               ("environment", "workload", "lane"), "≥0", "B", "textfile"),
    MetricSpec("sr_textfile_write_failures_total", MetricType.COUNTER, "次",
               ("environment", "workload"), "单调", "A", "textfile"),
    MetricSpec("sr_outbox_pending_age_seconds", MetricType.GAUGE, "秒",
               ("environment", "workload", "owner"), "≥0", "B", "control 经 owner port"),
    MetricSpec("sr_outbox_dead_total", MetricType.COUNTER, "条",
               ("environment", "workload", "owner"), "单调", "A", "control"),
    MetricSpec("sr_sql_lease_renew_failures_total", MetricType.COUNTER, "次",
               ("environment", "workload", "owner"), "单调", "A", "control"),
    MetricSpec("sr_worker_restart_total", MetricType.COUNTER, "次",
               ("environment", "workload", "role"), "单调", "A", "worker 父"),
    # 以下 M-22~M-25 为**用户批准新增**（2026-12-15）：导出已有 `db.pool_stats`
    # 快照（`59` 初版登记表未含连接池行；快照本身已存在、无消费者）。
    # 四列键集合固定（pool_stats 键集合固定），不加 pool 名字 label——
    # 当前每 workload 只有一个池，加名字只会多一维无信息基数。
    # overflow 可能为负（未饱和），**不 clamp**：clamp 会掩盖池配置是否生效。
    MetricSpec("sr_db_pool_size", MetricType.GAUGE, "个",
               ("environment", "workload"), "≥0", "B", "db.pool_stats（已有快照）"),
    MetricSpec("sr_db_pool_checked_in", MetricType.GAUGE, "个",
               ("environment", "workload"), "≥0", "B", "db.pool_stats（已有快照）"),
    MetricSpec("sr_db_pool_checked_out", MetricType.GAUGE, "个",
               ("environment", "workload"), "≥0", "B", "db.pool_stats（已有快照）"),
    MetricSpec("sr_db_pool_overflow", MetricType.GAUGE, "个",
               ("environment", "workload"), "可负（未饱和）", "B",
               "db.pool_stats（已有快照）"),
    # ---- 66 §14.1 监控信号（用户 2026-12-25 批准）----
    # 外呼计数：operation 为 B00~B12 的动作名（含 B06/B07/B08/B09/B10）；
    # outcome 为 ok / error / unknown（值域有限枚举，不含租户/ID）。
    MetricSpec("sr_brandvault_requests_total", MetricType.COUNTER, "次",
               ("environment", "workload", "operation", "outcome"),
               "单调", "A", "BrandvaultClient._request"),
    # 采纳结果：adopted / permission_rejected / no_executor 等有限枚举
    MetricSpec("sr_brandvault_adoption_total", MetricType.COUNTER, "次",
               ("environment", "workload", "outcome"), "单调", "A", "asset.parse degrade"),
    # 未核对象积压（degrade 里 brandvault_status 非 done/failed 或未确认）
    MetricSpec("sr_brandvault_unknown_pending", MetricType.GAUGE, "个",
               ("environment", "workload"), "≥0", "B", "asset.parse degrade 汇总"),
    # 无执行器（66 §14.1「无执行器」）——run 被领取却没有执行器
    MetricSpec("sr_run_no_executor_total", MetricType.COUNTER, "次",
               ("environment", "workload"), "单调", "A", "run_dispatch"),
    # 跨范围/越权拒绝（66 §14.1「跨范围返回」）reason 为有限枚举
    MetricSpec("sr_scope_reject_total", MetricType.COUNTER, "次",
               ("environment", "workload", "reason"), "单调", "A", "asset 路由守卫"),
    # 未核验对象激活拦截（66 §14.1「未核验对象激活」）reason 有限枚举
    MetricSpec("sr_upload_unverified_total", MetricType.COUNTER, "次",
               ("environment", "workload", "reason"), "单调", "A", "AS-09 completion"),
)

SPEC_BY_NAME: Final[dict[str, MetricSpec]] = {s.name: s for s in METRIC_SPECS}

#: ``probe_status`` 有限枚举（`59` §3.2：unknown/stale 不填 0）
PROBE_STATUSES: Final[tuple[str, ...]] = ("ok", "degraded", "failed", "unknown")

#: 渲染超预算被裁掉的指标组次数（内部计数：登记表里没有这条指标，不新增指标名）
_trimmed = 0


def _escape(value: str) -> str:
    """Prometheus label 值转义（反斜杠、引号、换行三件）。"""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _label_key(name: str, labels: dict[str, str] | None) -> tuple[tuple[str, str], ...]:
    """校验并规范化 label：名字必须登记，键集合必须与登记表**完全一致**。"""
    spec = SPEC_BY_NAME.get(name)
    if spec is None:
        raise KeyError(f"指标 {name!r} 未登记（37 §13.3：未登记不得出现）")
    given = labels or {}
    if set(given) != set(spec.labels):
        raise ValueError(
            f"指标 {name} 的 label 键必须恰为 {spec.labels}，实际 {tuple(sorted(given))}"
        )
    return tuple((k, str(given[k])) for k in spec.labels)


def format_sample(name: str, labels: dict[str, str] | None, value: float) -> str:
    """渲染一行样本。供 registry 与 textfile 共用（转义/排序只有一份实现）。"""
    key = _label_key(name, labels)
    pairs = ",".join(f'{k}="{_escape(v)}"' for k, v in key)
    return f"{name}{{{pairs}}} {_format_value(value)}"


def type_line(name: str) -> str:
    """``# TYPE`` 行：未带类型时 Prometheus 会按 untyped 处理，counter 的 rate() 语义就丢了。"""
    return f"# TYPE {name} {SPEC_BY_NAME[name].kind.value}"


def _format_value(value: float) -> str:
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return repr(float(value))


@dataclass(slots=True)
class _Histogram:
    """累计型直方图（桶 + count + sum）。"""

    buckets: list[int]
    count: int = 0
    total: float = 0.0

    def observe(self, value: float) -> None:
        for i, bound in enumerate(HISTOGRAM_BUCKETS):
            if value <= bound:
                self.buckets[i] += 1
        self.count += 1
        self.total += value


class Registry:
    """进程内指标值。**只存数值**：不做聚合查询，不碰数据库。"""

    def __init__(self) -> None:
        self._values: dict[str, dict[tuple[tuple[str, str], ...], float]] = {}
        self._hists: dict[str, dict[tuple[tuple[str, str], ...], _Histogram]] = {}

    # ---------------- 写入 ----------------

    def set(self, name: str, value: float, labels: dict[str, str] | None = None) -> None:
        """写 gauge 绝对值；counter 也可用（镜像已有单调计数快照时）。"""
        key = _label_key(name, labels)
        if SPEC_BY_NAME[name].kind is MetricType.HISTOGRAM:
            raise ValueError(f"{name} 是 histogram，只能用 observe()")
        self._values.setdefault(name, {})[key] = float(value)

    def inc(self, name: str, amount: float = 1.0, labels: dict[str, str] | None = None) -> None:
        key = _label_key(name, labels)
        spec = SPEC_BY_NAME[name]
        if spec.kind is not MetricType.COUNTER:
            raise ValueError(f"{name} 不是 counter（{spec.kind.value}），不能 inc()")
        series = self._values.setdefault(name, {})
        series[key] = series.get(key, 0.0) + float(amount)

    def observe(self, name: str, value: float, labels: dict[str, str] | None = None) -> None:
        key = _label_key(name, labels)
        if SPEC_BY_NAME[name].kind is not MetricType.HISTOGRAM:
            raise ValueError(f"{name} 不是 histogram，不能 observe()")
        series = self._hists.setdefault(name, {})
        hist = series.get(key)
        if hist is None:
            hist = _Histogram(buckets=[0] * len(HISTOGRAM_BUCKETS))
            series[key] = hist
        hist.observe(float(value))

    def clear(self) -> None:
        self._values.clear()
        self._hists.clear()

    # ---------------- 渲染 ----------------

    def render(self, *, exclude: frozenset[str] = frozenset()) -> str:
        """按登记表顺序输出 Prometheus 文本格式（顺序固定 → 同一状态字节相同）。"""
        out: list[str] = []
        for spec in METRIC_SPECS:
            if spec.name in exclude:
                continue
            if spec.kind is MetricType.HISTOGRAM:
                out.extend(self._render_histogram(spec))
            else:
                out.extend(self._render_scalar(spec))
        return "\n".join(out) + "\n" if out else ""

    def _render_scalar(self, spec: MetricSpec) -> list[str]:
        series = self._values.get(spec.name)
        if not series:
            return []
        lines = [f"# HELP {spec.name} {spec.unit} {spec.value_range}", type_line(spec.name)]
        for key, value in sorted(series.items()):
            labels = ",".join(f'{k}="{_escape(v)}"' for k, v in key)
            lines.append(f"{spec.name}{{{labels}}} {_format_value(value)}")
        return lines

    def _render_histogram(self, spec: MetricSpec) -> list[str]:
        series = self._hists.get(spec.name)
        if not series:
            return []
        lines = [f"# HELP {spec.name} {spec.unit} {spec.value_range}", type_line(spec.name)]
        for key, hist in sorted(series.items()):
            base = ",".join(f'{k}="{_escape(v)}"' for k, v in key)
            # buckets 在 observe() 里已按"≤ 上界"累加，这里直接输出
            for bound, bucket in zip(HISTOGRAM_BUCKETS, hist.buckets, strict=True):
                lines.append(f'{spec.name}_bucket{{{base},le="{bound}"}} {bucket}')
            lines.append(f'{spec.name}_bucket{{{base},le="+Inf"}} {hist.count}')
            lines.append(f"{spec.name}_sum{{{base}}} {repr(hist.total)}")
            lines.append(f"{spec.name}_count{{{base}}} {hist.count}")
        return lines


def render_bounded(registry: Registry) -> str:
    """渲染并守住 ≤256KiB：超限时先裁低优先组并计数，绝不返回超限响应体。"""
    global _trimmed
    text = registry.render()
    if len(text.encode("utf-8")) <= MAX_PAYLOAD_BYTES:
        return text
    ranks = sorted({s.trim_rank for s in METRIC_SPECS if s.trim_rank > 0})
    excluded: set[str] = set()
    for rank in ranks:
        dropped = [s.name for s in METRIC_SPECS if s.trim_rank >= rank and s.name not in excluded]
        excluded.update(dropped)
        _trimmed += len(dropped)
        text = registry.render(exclude=frozenset(excluded))
        if len(text.encode("utf-8")) <= MAX_PAYLOAD_BYTES:
            break
    return text


def trimmed_count() -> int:
    """超预算被裁掉的指标组次数（供自测/排查；登记表没有这条指标名）。"""
    return _trimmed


_REGISTRY = Registry()
_LOCK = threading.Lock()


def get_registry() -> Registry:
    """进程内唯一 registry（web/control/worker 各一份，互不共享）。"""
    return _REGISTRY


def reset_registry() -> None:
    """清空进程内 registry（单测用，避免用例间相互污染）。"""
    global _trimmed
    with _LOCK:
        _REGISTRY.clear()
        _trimmed = 0


def role_and_lane(workload_value: str) -> tuple[str, str]:
    """workload → (role, lane)。

    取值来自 `24` §15.1 的六 worker 槽位表（coordinator / provider / media /
    integration）与三条 lane；web/control 不是 Celery worker，lane 用
    :data:`NO_LANE`。写死成映射表而不从 workload 字符串切片，避免以后改枚举名
    时 label 静默变化。
    """
    return _ROLE_LANE[workload_value]


_ROLE_LANE: Final[dict[str, tuple[str, str]]] = {
    "web": ("web", NO_LANE),
    "control": ("control", NO_LANE),
    "worker-interactive-coordinator": ("coordinator", "interactive"),
    "worker-interactive-provider": ("provider", "interactive"),
    "worker-batch-coordinator": ("coordinator", "batch"),
    "worker-batch-provider": ("provider", "batch"),
    "worker-media": ("media", "media"),
    "worker-integration": ("integration", "integration"),
}
