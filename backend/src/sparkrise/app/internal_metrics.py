"""``GET /internal/metrics``：私网 mTLS 之后的只读内存指标。

合同（三条同时生效，`31` §17 / §22、`24` §21）：
- 只监控网 / mTLS ``telemetry-reader`` / **只读内存** ≤256KiB / ≤1 秒
- 公网 Nginx 不代理；私网 mTLS 由 Nginx 私网虚机终止，web 核固定**代理来源**
  与只读 Secret 生成的 **metrics-proxy 用途 header**
- 仅 ``GET`` 该路径；除此之外一律拒绝（业务/管理路径与此身份无关）

三件校验（缺一即 403/404，**不返回 200 空体**）：
1. 来源：TCP 对端必须落在受审 Nginx 白名单（**不看** ``X-Forwarded-For``）
2. 用途凭据：``metrics-proxy`` header 常量时间比较，值取自只读 Secret
3. 路由与方法：只有这一个 GET 路由；未启用或渲染不出内容即 404

不查业务表：只渲染内存 registry + 已有运维快照（`logging.dropped_count()`）。
``sr_app_ready`` 取 ``state.ready`` 而不是 ``readiness.is_ready()``——后者每次
会开 DB/Redis 连接，抓一次就探一次，违反"只读内存"（`31` §17）。
"""

from __future__ import annotations

import hmac
import ipaddress
import time

from fastapi import APIRouter, HTTPException, Request, Response

from sparkrise.common.config.settings import Settings, get_settings
from sparkrise.common.observability import metrics
from sparkrise.common.observability.logging import dropped_count, get_logger, log_extra
from sparkrise.runtime.heartbeat import Heartbeat

log = get_logger("app.internal_metrics")

router = APIRouter()

#: Prometheus 文本暴露格式的内容类型
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"

#: web 进程的心跳（首次抓取时惰性启动；见 :func:`_ensure_web_heartbeat`）
_web_heartbeat: Heartbeat | None = None


@router.get("/internal/metrics", include_in_schema=False)
async def internal_metrics(request: Request) -> Response:
    """只读内存指标。仅受审 Nginx 私网虚机可达。"""
    settings = _settings(request)
    if not settings.metrics_enabled:
        raise HTTPException(status_code=404)  # 未启用 = 路径不存在，不暴露存在性

    _verify_trusted_proxy(request, settings)  # 不通过即 403
    _ensure_web_heartbeat(settings, getattr(request.app.state, "sr", None))

    body = _render_bounded(settings)
    if not body:
        # 空 200 比错误更坏：抓取方会把"没数据"当成"指标正常"
        raise HTTPException(status_code=404)
    return Response(content=body, media_type=CONTENT_TYPE)


# ---------------------------------------------------------------------------
# 三件校验
# ---------------------------------------------------------------------------


def _settings(request: Request) -> Settings:
    """取当前进程的 Settings（lifespan 装配后走 ``app.state.sr``）。"""
    state = getattr(request.app.state, "sr", None)
    settings = getattr(state, "settings", None)
    return settings if isinstance(settings, Settings) else get_settings()


def _verify_trusted_proxy(request: Request, settings: Settings) -> None:
    """① 来源白名单 + ② 用途凭据。任一不满足即 403。"""
    peer = request.client.host if request.client else ""
    if not _peer_trusted(peer, settings.metrics_trusted_proxy_cidrs):
        _deny("source_not_trusted")

    expected = settings.metrics_proxy_header_value.get_secret_value()
    if not expected:
        # 没配凭据 = 一律拒（fail-closed），不是"没配就放行"
        _deny("credential_not_configured")
    supplied = request.headers.get(settings.metrics_proxy_header_name) or ""
    # 常量时间比较：普通 != 会在首个不同字节提前返回，泄漏"猜到几位"
    if not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
        _deny("credential_mismatch")


def _peer_trusted(peer: str, cidrs: str) -> bool:
    """对端地址是否在受审 Nginx 白名单内。空配置/解析失败一律不放行。"""
    if not peer or not cidrs.strip():
        return False
    for raw in cidrs.split(","):
        raw = raw.strip()
        if not raw:
            continue
        try:
            network = ipaddress.ip_network(raw, strict=False)
        except ValueError:
            continue  # 配错的条目忽略：写错不等于可以放行
        try:
            if ipaddress.ip_address(peer) in network:
                return True
        except ValueError:
            return False
    return False


def _deny(reason: str) -> None:
    log.warning(
        "metrics 请求被拒",
        extra=log_extra(event_name="metrics.rejected", safe_reason=reason),
    )
    raise HTTPException(status_code=403)


# ---------------------------------------------------------------------------
# 内存快照与渲染
# ---------------------------------------------------------------------------


def build_web_snapshot(settings: Settings, state: object | None) -> None:
    """把 web 进程的内存快照写进 registry（心跳每 10 秒调一次，空闲也更新）。

    没有的指标不写、也没有的 series 不补 0（`49` §5）。
    """
    reg = metrics.get_registry()
    workload = settings.workload.value
    role, lane = metrics.role_and_lane(workload)
    base = {"environment": settings.environment.value, "workload": workload}
    ready = bool(getattr(state, "ready", False))

    reg.set(
        "sr_workload_info",
        1,
        {**base, "owner": settings.owner, "role": role, "lane": lane,
         "release": settings.release_id},
    )
    reg.set("sr_workload_sample_timestamp_seconds", int(time.time()), base)
    # 未 ready 时报 unknown，不谎称 failed、也不报 ok（unknown 不参与健康判定）
    reg.set(
        "sr_workload_probe_status",
        1,
        {**base, "status": "ok" if ready else "unknown"},
    )
    reg.set("sr_app_ready", 1 if ready else 0, base)
    # dropped_count() 只有总量、不按级别分桶（E-03），用 level="all" 如实上报总量
    reg.set("sr_log_dropped_total", dropped_count(), {**base, "level": "all"})

    # 连接池快照（`db.pool_stats`）：只读内存对象，不新查业务表（`31` §17）。
    # 没有 engine（DB 装配失败/直连单测）就不写这组 series——不补 0 假装池在。
    engine = getattr(state, "engine", None)
    if engine is not None:
        from sparkrise.common.db import pool_stats

        snap = pool_stats(engine)
        reg.set("sr_db_pool_size", snap["size"], base)
        reg.set("sr_db_pool_checked_in", snap["checked_in"], base)
        reg.set("sr_db_pool_checked_out", snap["checked_out"], base)
        # 保留原值（可能为负＝未饱和），不 clamp
        reg.set("sr_db_pool_overflow", snap["overflow"], base)


def _ensure_web_heartbeat(settings: Settings, state: object | None) -> None:
    """保证 web 心跳已起（幂等）：先立刻刷新一次快照，首次调用时启动 10 秒心跳。

    启动点在 lifespan（装配期）；这里保留惰性兜底：单测/直连 app 没走 lifespan
    时首次抓取仍能拿到新鲜快照，不会因为没起过心跳而永远返回旧值。
    """
    global _web_heartbeat
    build_web_snapshot(settings, state)
    if _web_heartbeat is None:
        _web_heartbeat = Heartbeat(
            settings, lambda: build_web_snapshot(settings, state)
        )
        _web_heartbeat.start()


def start_web_heartbeat(settings: Settings, state: object | None) -> None:
    """lifespan 装配期启动 web 心跳（`59` W-11 的 web 路径）。

    ``settings.metrics_enabled=False``（默认）时 ``Heartbeat.start()`` 不启线程，
    但快照仍刷新一次——关闭态不写任何对外可见内容。
    """
    _ensure_web_heartbeat(settings, state)


def stop_web_heartbeat() -> None:
    """lifespan 关闭时停掉 web 心跳线程（幂等）。"""
    global _web_heartbeat
    hb, _web_heartbeat = _web_heartbeat, None
    if hb is not None:
        hb.stop(timeout=2.0)


def _render_bounded(settings: Settings) -> str:
    """渲染并守住 ≤256KiB / ≤1 秒。观测值随**下一次**抓取可见（避免自我指涉的二次渲染）。"""
    reg = metrics.get_registry()
    base = {"environment": settings.environment.value, "workload": settings.workload.value}

    started = time.monotonic()
    text = metrics.render_bounded(reg)
    elapsed = time.monotonic() - started

    if elapsed > metrics.MAX_RENDER_SECONDS:
        log.warning(
            "metrics 渲染超过 1 秒预算",
            extra=log_extra(event_name="metrics.render.slow", duration_ms=int(elapsed * 1000)),
        )
    reg.observe("sr_metrics_render_duration_seconds", elapsed, base)
    size = len(text.encode("utf-8"))
    reg.set("sr_metrics_payload_bytes", size, base)
    if size > metrics.MAX_PAYLOAD_BYTES:
        # 裁剪后仍超限：宁可 503，也不返回超限响应体（31 §17）
        raise HTTPException(status_code=503)
    return text
