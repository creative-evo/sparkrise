"""W-17/W-18：私网 mTLS 指标虚机与观测制品的**静态**合同（`59` §3.1/§3.3、`31` §22）。

只做离线断言：不是 `nginx -t`、不是真实 mTLS、不是 `promtool` 验收
（这些在隔离环境另跑，见 `deploy/observability/README.md` §九）。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]

NGINX_CONF = ROOT / "deploy/nginx/nginx.conf"
METRICS_CONF = ROOT / "deploy/nginx/metrics-internal.conf"


@pytest.fixture(scope="module")
def nginx_text() -> str:
    return NGINX_CONF.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def metrics_vhost() -> str:
    return METRICS_CONF.read_text(encoding="utf-8")


def _active_lines(text: str) -> list[str]:
    """去掉注释与空行后的配置行（nginx 注释是 `#`）。"""
    out = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            out.append(line)
    return out


class TestPublicVhostsUnchanged:
    """不得破坏现有公网两虚机的 404 拒绝。"""

    def test_both_public_vhosts_still_deny_internal_and_metrics(self, nginx_text) -> None:
        deny = r"location ~ \^/\(\?:internal\|healthz\|readyz\|metrics\)\(\?:/\|\$\) \{ return 404; \}"
        assert len(re.findall(deny, nginx_text)) == 2, "客户/console 两虚机都要保留 404 拒绝"

    def test_public_edge_guards_intact(self, nginx_text) -> None:
        assert "ssl_reject_handshake on" in nginx_text
        assert "listen 80 default_server" in nginx_text
        assert "return 444" in nginx_text
        assert "host.docker.internal" not in nginx_text

    def test_safe_log_format_still_has_no_uri_or_cookie(self, nginx_text) -> None:
        log_format = re.search(r"log_format safe (.*?);", nginx_text, re.S)[1]
        for forbidden in ("$uri", "$request_uri", "$http_referer", "$http_cookie"):
            assert forbidden not in log_format

    def test_private_vhost_is_included_by_glob(self, nginx_text) -> None:
        """glob include：目录为空时 nginx 照常启动，公网行为不变。"""
        assert "include /etc/nginx/conf.d/metrics-internal.d/*.conf;" in nginx_text


class TestPrivateMetricsVhost:
    def test_separate_listen_not_public_ports(self, metrics_vhost) -> None:
        listens = re.findall(r"^\s*listen\s+([^;]+);", metrics_vhost, re.M)
        assert listens == ["8443 ssl"], listens
        assert listens[0].split()[0] not in {"80", "443"}

    def test_client_certificate_required(self, metrics_vhost) -> None:
        assert "ssl_verify_client on;" in metrics_vhost
        assert "ssl_client_certificate /etc/nginx/certs/telemetry-ca.pem;" in metrics_vhost
        assert "ssl_verify_depth" in metrics_vhost

    def test_only_one_endpoint_and_rest_404(self, metrics_vhost) -> None:
        locations = re.findall(r"^\s*location\s+([^{]+)\{", metrics_vhost, re.M)
        assert [loc.strip() for loc in locations] == ["= /internal/metrics", "/"]

    def test_proxy_pass_only_for_metrics(self, metrics_vhost) -> None:
        active = _active_lines(metrics_vhost)
        proxy_passes = [ln for ln in active if ln.startswith("proxy_pass")]
        assert proxy_passes == ["proxy_pass http://sparkrise_web;"]
        assert "location / { return 404; }" in " ".join(active)

    def test_get_only(self, metrics_vhost) -> None:
        assert "limit_except GET { deny all; }" in metrics_vhost

    def test_incoming_proxy_auth_headers_are_cleared(self, metrics_vhost) -> None:
        """外来代理认证头先清除/覆盖，客户端自带的同名头不可能到 web。"""
        for header in ("Authorization", "Cookie", "X-Forwarded-User", "X-Authenticated-User"):
            assert f'proxy_set_header {header} "";' in metrics_vhost, header

    def test_metrics_proxy_header_injected_from_placeholder(self, metrics_vhost) -> None:
        """值来自只读 Secret：仓库里只能是占位符，不能是真实值。"""
        match = re.search(r'proxy_set_header x-metrics-proxy "([^"]*)";', metrics_vhost)
        assert match, "必须注入 metrics-proxy 用途 header"
        assert match[1] == "__SR_METRICS_PROXY_VALUE__"
        # 占位符不进 envsubst 白名单 → 未渲染时按字面量比较失败，抓取被 403（fail-closed）

    def test_source_is_tcp_peer_not_forwarded_chain(self, metrics_vhost) -> None:
        """XFF 只做覆盖不追加：web 侧只看 TCP 对端。"""
        assert "proxy_set_header X-Forwarded-For $remote_addr;" in metrics_vhost
        assert "$proxy_add_x_forwarded_for" not in metrics_vhost

    def test_timeouts_bounded_within_scrape_budget(self, metrics_vhost) -> None:
        for directive in ("proxy_connect_timeout", "proxy_send_timeout", "proxy_read_timeout"):
            match = re.search(rf"{directive}\s+(\d+)s;", metrics_vhost)
            assert match and int(match[1]) <= 10, directive
        assert "proxy_cache off;" in metrics_vhost
        assert "proxy_next_upstream off;" in metrics_vhost

    def test_access_log_reuses_safe_format(self, metrics_vhost) -> None:
        assert "access_log /var/log/nginx/metrics-access.log safe;" in metrics_vhost


@pytest.fixture(scope="module")
def compose() -> dict:
    return yaml.safe_load(
        (ROOT / "deploy/compose.observability.yml").read_text(encoding="utf-8")
    )


class TestObservabilityCompose:
    def test_own_network_not_business_default(self, compose) -> None:
        net = compose["networks"]["default"]
        assert net["external"] is True
        assert "SR_OBSERVABILITY_NETWORK" in net["name"]

    def test_every_service_is_read_only_and_unprivileged(self, compose) -> None:
        for name, svc in compose["services"].items():
            assert svc["read_only"] is True, name
            assert "no-new-privileges:true" in svc["security_opt"], name
            assert "privileged" not in svc, name

    def test_no_docker_socket_or_host_root(self) -> None:
        """注释里可以提到"无 docker.sock"，但**生效行**里不许出现。"""
        active = "\n".join(
            ln.split("#", 1)[0]
            for ln in (ROOT / "deploy/compose.observability.yml").read_text(
                encoding="utf-8"
            ).splitlines()
        )
        for forbidden in ("docker.sock", "/:/", "/etc/shadow"):
            assert forbidden not in active, forbidden

    def test_prometheus_binds_loopback_and_keeps_capacity_limits(self, compose) -> None:
        prom = compose["services"]["prometheus"]
        assert any("retention.time=7d" in c for c in prom["command"])
        assert any("retention.size=" in c for c in prom["command"])
        assert not any("remote-write-receiver" in c for c in prom["command"])
        assert prom["ports"][0].startswith("${SR_PROMETHEUS_BIND:-127.0.0.1}")

    def test_phase3_and_phase2_services_are_not_enabled_by_default(self, compose) -> None:
        for name in ("alertmanager", "loki", "grafana"):
            assert compose["services"][name]["profiles"], name

    def test_log_volumes_are_readonly_external_refs(self, compose) -> None:
        alloy_vols = compose["services"]["alloy"]["volumes"]
        log_mounts = [v for v in alloy_vols if v.endswith(":ro") and "/app/logs/" in v]
        assert len(log_mounts) == 8, "8 个 workload 日志卷各只读一处"
        assert compose["volumes"]["web-logs"]["external"] is True


class TestPrometheusAndAlloy:
    def test_scrape_interval_and_path(self) -> None:
        cfg = yaml.safe_load(
            (ROOT / "deploy/observability/prometheus/prometheus.yml").read_text(encoding="utf-8")
        )
        interval = cfg["global"]["scrape_interval"]
        assert interval in {"15s", "20s", "30s"}  # `59` D-06：15~30s 候选
        jobs = {j["job_name"]: j for j in cfg["scrape_configs"]}
        web = jobs["web-internal-metrics"]
        assert web["metrics_path"] == "/internal/metrics"
        assert web["scheme"] == "https"
        assert web["tls_config"]["cert_file"].endswith("telemetry-reader.crt")
        # 不启用 remote_write receiver（候选 A 是 pull）
        raw = (ROOT / "deploy/observability/prometheus/prometheus.yml").read_text(encoding="utf-8")
        assert "remote_write" not in raw

    def test_alloy_reads_textfile_and_app_log_volumes_only(self) -> None:
        """阶段 3：textfile 用 block 形式（`textfile { directory = ... }`），
        日志采集开始（`loki.source.file`）——但只读批准目录/卷、不碰 docker.sock、
        不读容器 stdout（`59` D-13）。"""
        alloy = (ROOT / "deploy/observability/alloy/config.alloy").read_text(encoding="utf-8")
        assert 'textfile {' in alloy and 'directory = "/run/sparkrise/metrics"' in alloy
        assert "docker.sock" not in alloy
        assert "localhost:9100" not in alloy
        assert "/var/lib/docker/containers" not in alloy, "不得采容器 stdout（D-13）"
        active = [ln for ln in _active_lines(alloy) if not ln.startswith("//")]
        assert any("loki.source.file" in ln for ln in active), "阶段 3 已开日志采集"
        assert any('url = "http://loki:3100/loki/api/v1/push"' in ln for ln in active)
