"""Offline release-contract checks; not a Docker or runtime readiness claim."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]


def load(name):
    return yaml.safe_load((ROOT / "deploy" / name).read_text(encoding="utf-8"))


def test_shared_network_and_eight_roles_pool_budget():
    app = load("compose.app.yml")
    for name in ("compose.app.yml", "compose.infra.yml", "compose.redis-target.yml"):
        net = load(name)["networks"]["default"]
        assert net["external"] is True
        assert net["name"] == "${SR_APP_NETWORK:?explicit shared network required}"
    roles = {k: v for k, v in app["services"].items() if k not in {"frontend", "admin-frontend"}}
    assert len(roles) == 8
    assert sum(int(v["environment"]["SPARKRISE_DB_POOL_SIZE"]) for v in roles.values()) == 18
    for role, value in roles.items():
        assert "env_file" not in value
        assert value["environment"]["SPARKRISE_DB_MAX_OVERFLOW"] == "0"
        binds = {v["target"]: v for v in value["volumes"] if isinstance(v, dict)}
        assert binds["/run/sparkrise/keys"]["read_only"]
        assert binds["/run/sparkrise/secrets"]["read_only"]
        if role != "web":
            assert value["healthcheck"]["disable"] is True


def test_realm_static_tls_and_private_edges():
    infra = load("compose.infra.yml")
    mounts = infra["services"]["nginx"]["volumes"]
    assert any("SR_TLS_ROOT" in v and v.endswith(":/etc/nginx/certs:ro") for v in mounts)
    nginx = (ROOT / "deploy/nginx/nginx.conf").read_text()
    assert "host.docker.internal" not in nginx
    assert "ssl_reject_handshake on" in nginx
    assert "${SR_CUSTOMER_HOST}" in nginx and "${SR_CONSOLE_HOST}" in nginx
    assert "/api/v1/.+/events$" in nginx
    assert "/api/stream/" not in nginx
    assert "proxy_pass http://sparkrise_console" in nginx
    log = re.search(r"log_format safe (.*?);", nginx, re.S)[1]
    assert not any(v in log for v in ("$uri", "$request_uri", "$http_referer", "$http_cookie"))
    for path in ("web-nginx/default.conf", "admin-nginx/default.conf"):
        static = (ROOT / "deploy" / path).read_text()
        assert "try_files $uri $uri/ /index.html" in static
        assert "proxy_pass" not in static
    app = load("compose.app.yml")
    assert app["services"]["admin-frontend"]["build"]["context"] == "../admin-frontend"
    assert "HEALTHCHECK NONE" in (ROOT / "backend/Dockerfile").read_text(encoding="utf-8")
