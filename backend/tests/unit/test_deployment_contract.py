"""Offline release-contract checks; not a Docker or runtime readiness claim."""

import os
import re
from pathlib import Path

import pytest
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
    nginx = (ROOT / "deploy/nginx/nginx.conf").read_text(encoding="utf-8")
    assert "host.docker.internal" not in nginx
    assert "ssl_reject_handshake on" in nginx
    assert "${SR_CUSTOMER_HOST}" in nginx and "${SR_CONSOLE_HOST}" in nginx
    assert "/api/v1/.+/events$" in nginx
    assert "/api/stream/" not in nginx
    assert "proxy_pass http://sparkrise_console" in nginx
    log = re.search(r"log_format safe (.*?);", nginx, re.S)[1]
    assert not any(v in log for v in ("$uri", "$request_uri", "$http_referer", "$http_cookie"))
    for path in ("web-nginx/default.conf", "admin-nginx/default.conf"):
        static = (ROOT / "deploy" / path).read_text(encoding="utf-8")
        assert "try_files $uri $uri/ /index.html" in static
        assert "proxy_pass" not in static
    app = load("compose.app.yml")
    assert app["services"]["admin-frontend"]["build"]["context"] == "../admin-frontend"
    assert "HEALTHCHECK NONE" in (ROOT / "backend/Dockerfile").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# G04：八个应用服务的「口令入口」只在隔离叠加文件里，基础编排保持 fail-closed
# 本机无 Docker，这里只做静态断言，不等价于 `docker compose config`。
# ---------------------------------------------------------------------------

ROLE_COUNT = 8


def _roles(app: dict) -> set[str]:
    return set(app["services"]) - {"frontend", "admin-frontend"}


def test_base_compose_keeps_no_credential_entry():
    """基础编排不得下发口令，也不得整份 env_file 进容器（部署 §58-A 第 4 条）。"""
    app = load("compose.app.yml")
    roles = _roles(app)
    assert len(roles) == ROLE_COUNT
    for role in roles:
        svc = app["services"][role]
        assert "env_file" not in svc
        assert not [k for k in svc["environment"] if k.endswith("_PASSWORD")]


def test_isolated_override_gives_each_role_one_external_env_file():
    """G04：叠加后八个角色各有一个仓库外 env 文件入口，缺变量即报错、不共享。"""
    base = load("compose.app.yml")
    override = load("compose.app.isolated.env.yml")
    roles = _roles(base)
    assert set(override["services"]) == roles

    names = []
    for role in sorted(roles):
        svc = override["services"][role]
        assert set(svc) == {"env_file"}, f"{role} 的叠加只允许加口令入口"
        files = svc["env_file"]
        assert len(files) == 1
        # `${VAR:?msg}`：变量没给时 compose 直接报错，不静默用默认口令
        match = re.fullmatch(r"\$\{(SR_[A-Z_]+):\?[^}]*\}", files[0])
        assert match, f"{role} 的 env_file 必须是强校验插值：{files[0]!r}"
        names.append(match[1])
    assert len(set(names)) == ROLE_COUNT, "八个 workload 不得共用一个口令文件"

    # 静态合并（proxy）：叠加只新增 env_file，角色既有字段一个不丢
    for role in roles:
        merged = {**base["services"][role], **override["services"][role]}
        assert merged["env_file"] == override["services"][role]["env_file"]
        assert merged["environment"]["SPARKRISE_DB_MAX_OVERFLOW"] == "0"


def test_isolated_env_file_covers_exactly_the_required_settings():
    """对账：Settings 必填字段 - compose 下发字段 = env 文件必须补的键。

    增删 Settings 必填项却忘了同步隔离叠加文件时，这条会先失败。
    """
    from sparkrise.common.config.settings import Settings

    base = load("compose.app.yml")
    required = {
        f"SPARKRISE_{name.upper()}" for name, field in Settings.model_fields.items() if field.is_required()
    }
    header = (ROOT / "deploy/compose.app.isolated.env.yml").read_text(encoding="utf-8")
    for role in sorted(_roles(base)):
        provided = set(base["services"][role]["environment"]) | set(base["x-env"])
        missing = required - provided
        assert missing, "口令缺口已消失时也应同步本测试，而不是留着空口子"
        for key in sorted(missing):
            assert f"{key}=" in header, f"隔离叠加文件头部未列出必须提供的 {key}"


def _resolve(value: str, interp: dict[str, str]) -> str:
    """解析 compose 用到的插值子集（``${V}`` / ``${V:-d}`` / ``${V:?m}``，自内向外）。"""
    for _ in range(10):
        match = re.search(r"\$\{([^{}]*)\}", value)
        if not match:
            return value
        name, _, rest = match.group(1).partition(":")
        if rest.startswith("-"):
            replacement = interp.get(name) or rest[1:]
        elif rest.startswith("?"):
            if not interp.get(name):
                raise AssertionError(f"插值变量 {name} 缺失：{rest[1:]}")
            replacement = interp[name]
        else:
            replacement = interp.get(name, "")
        value = value[: match.start()] + replacement + value[match.end() :]
    raise AssertionError(f"插值未收敛：{value}")


def test_eight_roles_boot_settings_with_isolated_env_file(monkeypatch):
    """G04 解除的直接证据：八角色 + 隔离 env 文件的三项口令 → ``Settings()`` 全通过。

    用 compose 真实下发的 environment 还原容器环境，再把隔离 env 文件里那三项
    口令补上；缺任何一项这里就会像容器启动时一样报 ValidationError。
    """
    from sparkrise.common.config.settings import Settings

    base = load("compose.app.yml")
    override = load("compose.app.isolated.env.yml")
    interp = {"SPARKRISE_ENVIRONMENT": "dev", "SPARKRISE_RELEASE_ID": "isolated-test-1"}
    for role in sorted(_roles(base)):
        merged = {**base["services"][role], **override["services"][role]}
        raw = {**base["x-env"], **merged["environment"]}
        env = {k: _resolve(str(v), interp) for k, v in raw.items()}
        env.update(
            SPARKRISE_DB_PASSWORD="synthetic-db",
            SPARKRISE_REDIS_CACHE_PASSWORD="synthetic-cache",
            SPARKRISE_REDIS_WORK_PASSWORD="synthetic-work",
        )
        for key in list(os.environ):
            if key.startswith("SPARKRISE_"):
                monkeypatch.delenv(key, raising=False)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        assert Settings(_env_file=None).workload.value == role, role


def test_production_mode_needs_object_credentials_too(monkeypatch):
    """G04 的第二处缺口：production 校验还要对象存储凭据，compose 里没有。

    生产实际由只读挂载的 bootstrap 供（D1），本用例只钉住「这两个字段必须有」，
    所以仍用 compose 的 environment 造环境来看缺口在哪。
    """
    from sparkrise.common.config.settings import Settings

    base = load("compose.app.yml")
    header = (ROOT / "deploy/compose.app.isolated.env.yml").read_text(encoding="utf-8")
    interp = {"SPARKRISE_ENVIRONMENT": "production", "SPARKRISE_RELEASE_ID": "isolated-test-1"}
    raw = {**base["x-env"], **base["services"]["web"]["environment"]}
    env = {k: _resolve(str(v), interp) for k, v in raw.items()}
    env.update(
        SPARKRISE_DB_PASSWORD="synthetic-db",
        SPARKRISE_REDIS_CACHE_PASSWORD="synthetic-cache",
        SPARKRISE_REDIS_WORK_PASSWORD="synthetic-work",
    )

    def boot(values: dict[str, str]) -> None:
        for key in list(os.environ):
            if key.startswith("SPARKRISE_"):
                monkeypatch.delenv(key, raising=False)
        for key, value in values.items():
            monkeypatch.setenv(key, value)
        Settings(_env_file=None)

    with pytest.raises(ValueError, match="object_access_key"):
        boot(env)
    for key in ("SPARKRISE_OBJECT_ACCESS_KEY", "SPARKRISE_OBJECT_SECRET_KEY"):
        assert f"{key}=" in header
    boot({**env, "SPARKRISE_OBJECT_ACCESS_KEY": "synthetic-ak", "SPARKRISE_OBJECT_SECRET_KEY": "synthetic-sk"})

