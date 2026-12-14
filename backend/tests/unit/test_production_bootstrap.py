"""生产启动引导与签署配置闸门（58 §4 D1 / 部署 §12.1-§12.3）。

只覆盖**本地代码路径**：只读挂载的 bootstrap manifest、凭据装配、
Nacos 快照的验签/版本水位/值域校验。真实挂载 UID/GID、真实 Nacos 失联与
轮换验收不在这里（T-CONF/T-SEC 仍 not_run）。
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from sparkrise.common.config.bootstrap import (
    REQUIRED_CREDENTIAL_FIELDS,
    BootstrapManifestV1,
    load_signed_config,
    production_settings,
    read_bootstrap,
)
from sparkrise.common.config.nacos_client import (
    RuntimeConfigReleaseV1,
    SignedConfigGate,
)
from sparkrise.common.config.settings import Environment, Workload, get_settings
from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ForbiddenError,
    ReasonCode,
    ValidationError,
)

REQUIRED = sorted(REQUIRED_CREDENTIAL_FIELDS)


# ---------------------------------------------------------------------------
# 只读挂载替身（真实目录树，不 mock 文件系统）
# ---------------------------------------------------------------------------


def _write_mount(
    root,
    *,
    environment: str = "production",
    workload: str = "web",
    bootstrap: dict | None = None,
    skip: tuple[str, ...] = (),
):
    """按 §12.3 的目录结构铺一份只读挂载：manifest + bootstrap + 各 alias 版本文件。"""
    base = root / environment / workload
    entries = []
    for field in REQUIRED:
        if field in skip:
            continue
        d = base / field
        d.mkdir(parents=True, exist_ok=True)
        (d / "v1").write_text(f"synthetic-{field}\n", encoding="utf-8")
        entries.append({"alias": field, "version": "v1", "purpose": field})
    # 验签公钥也按 SecretRef 注册（§12.2：公钥来自本地，不走 URL）
    public_dir = base / "runtime_config_signing"
    public_dir.mkdir(parents=True, exist_ok=True)
    (public_dir / "v1").write_text("-----BEGIN PUBLIC KEY-----\n", encoding="utf-8")
    entries.append(
        {"alias": "runtime_config_signing", "version": "v1", "purpose": "config-signing"}
    )
    manifest = {
        "schema_version": "secret-manifest.v1",
        "environment": environment,
        "workload": workload,
        "entries": entries,
    }
    (base / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    doc = bootstrap or _bootstrap_doc(environment=environment, workload=workload)
    (base / "bootstrap.json").write_text(json.dumps(doc), encoding="utf-8")
    return base


def _bootstrap_doc(*, environment: str = "production", workload: str = "web", **over) -> dict:
    doc = {
        "schema_version": "sparkrise-bootstrap.v1",
        "environment": environment,
        "workload": workload,
        "application": "sparkrise",
        "nacos": {
            "server": "https://sr-nacos:8848",
            "namespace": f"sparkrise-{environment}",
            "group": "DEFAULT_GROUP",
            "data_id": "sparkrise-runtime.v1",
        },
        "trust": {"kid": "kid-1", "signing_public_key_ref": {"alias": "runtime_config_signing", "version": "v1"}},
        "credential_refs": {field: {"alias": field, "version": "v1"} for field in REQUIRED},
        "egress_allowlist": ["api.example.com"],
    }
    doc.update(over)
    return doc


# ---------------------------------------------------------------------------
# bootstrap manifest 读取（缺/坏/越界一律拒绝）
# ---------------------------------------------------------------------------


def test_bootstrap_manifest_happy_path(tmp_path):
    _write_mount(tmp_path)
    manifest = read_bootstrap(
        secret_root=str(tmp_path),
        environment=Environment.PRODUCTION,
        workload=Workload.WEB,
    )
    assert isinstance(manifest, BootstrapManifestV1)
    assert manifest.nacos.namespace == "sparkrise-production"
    assert sorted(manifest.credential_refs) == REQUIRED


def test_bootstrap_missing_root_or_file_refuses(tmp_path):
    with pytest.raises(ValidationError):
        read_bootstrap(secret_root="", environment=Environment.PRODUCTION, workload=Workload.WEB)
    with pytest.raises(ForbiddenError):
        read_bootstrap(
            secret_root=str(tmp_path), environment=Environment.PRODUCTION, workload=Workload.WEB
        )


def test_bootstrap_other_workload_manifest_is_not_reusable(tmp_path):
    """挂错目录（拿 control 的信任根给 web）必须拒绝。"""
    _write_mount(tmp_path, workload="control")
    with pytest.raises(ForbiddenError):
        read_bootstrap(
            secret_root=str(tmp_path), environment=Environment.PRODUCTION, workload=Workload.WEB
        )


def test_bootstrap_environment_mismatch_refused(tmp_path):
    """文件位置对，但内容声明的环境/负载不是当前进程 → 拒绝（防跨环境复用信任根）。"""
    doc = _bootstrap_doc(environment="staging")
    _write_mount(tmp_path, bootstrap=doc)
    with pytest.raises(ValidationError, match="不匹配"):
        read_bootstrap(
            secret_root=str(tmp_path),
            environment=Environment.PRODUCTION,
            workload=Workload.WEB,
        )


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["nacos"].update(server="http://sr-nacos:8848"),
        lambda d: d["nacos"].update(namespace="public"),
        lambda d: d["credential_refs"].pop("nacos_password"),
        lambda d: d["credential_refs"].update(db_host={"alias": "db_host", "version": "v1"}),
        lambda d: d.update(schema_version="sparkrise-bootstrap.v9"),
        lambda d: d.update(extra_field="x"),
    ],
)
def test_bootstrap_rejects_unapproved_shape(tmp_path, mutate):
    doc = _bootstrap_doc()
    mutate(doc)
    _write_mount(tmp_path, bootstrap=doc)
    with pytest.raises(ValidationError):
        read_bootstrap(
            secret_root=str(tmp_path), environment=Environment.PRODUCTION, workload=Workload.WEB
        )


# ---------------------------------------------------------------------------
# 生产 Settings：凭据只从只读挂载读
# ---------------------------------------------------------------------------


def _production_env(monkeypatch, tmp_path):
    for key in list(__import__("os").environ):
        if key.startswith("SPARKRISE_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SPARKRISE_ENVIRONMENT", "production")
    monkeypatch.setenv("SPARKRISE_RELEASE_ID", "rel-prod-1")
    monkeypatch.setenv("SPARKRISE_DB_USER", "sr_web")
    monkeypatch.setenv("SPARKRISE_WORKLOAD", "web")
    monkeypatch.setenv("SPARKRISE_SECRET_ROOT", str(tmp_path))
    monkeypatch.setenv("SPARKRISE_KEY_ROOT", str(tmp_path / "keys"))


def test_production_settings_reads_credentials_from_mount(monkeypatch, tmp_path):
    _write_mount(tmp_path)
    _production_env(monkeypatch, tmp_path)
    settings = production_settings()
    assert settings.db_password.get_secret_value() == "synthetic-db_password"
    assert settings.redis_work_password.get_secret_value() == "synthetic-redis_work_password"
    # Nacos 四元组以本地 bootstrap 为准，ENV 改不动
    monkeypatch.setenv("SPARKRISE_NACOS_SERVER", "http://attacker:8848")
    assert production_settings().nacos_server == "https://sr-nacos:8848"


def test_production_rejects_plaintext_env_credentials(monkeypatch, tmp_path):
    """§58-A 第 4 条：不能用明文 ENV 绕过后宣称生产 ready。"""
    _write_mount(tmp_path)
    _production_env(monkeypatch, tmp_path)
    monkeypatch.setenv("SPARKRISE_DB_PASSWORD", "plaintext-shortcut")
    with pytest.raises(RuntimeError, match="db_password"):
        production_settings()


def test_production_refuses_when_mount_is_incomplete(monkeypatch, tmp_path):
    """manifest 少一个 alias → 拒绝，不回落到 ENV/默认值。"""
    _write_mount(tmp_path, skip=("db_password",))
    _production_env(monkeypatch, tmp_path)
    with pytest.raises(ForbiddenError):
        production_settings()


def test_get_settings_routes_production_to_mount(monkeypatch, tmp_path):
    """生产无挂载 → get_settings() 直接抛（不是回落到 ENV 默认值）。"""
    _production_env(monkeypatch, tmp_path)
    get_settings.cache_clear()
    try:
        with pytest.raises(ForbiddenError):
            get_settings()
    finally:
        get_settings.cache_clear()


def test_dev_path_still_reads_env(monkeypatch, tmp_path):
    """非生产不套用生产分支（但这不是生产豁免：生产分支单独 fail-closed）。"""
    for key in list(__import__("os").environ):
        if key.startswith("SPARKRISE_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SPARKRISE_ENVIRONMENT", "dev")
    monkeypatch.setenv("SPARKRISE_RELEASE_ID", "rel-dev-1")
    monkeypatch.setenv("SPARKRISE_DB_USER", "sr_web")
    monkeypatch.setenv("SPARKRISE_DB_PASSWORD", "p")
    monkeypatch.setenv("SPARKRISE_REDIS_CACHE_PASSWORD", "c")
    monkeypatch.setenv("SPARKRISE_REDIS_WORK_PASSWORD", "w")
    get_settings.cache_clear()
    try:
        assert get_settings().environment is Environment.DEV
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# 签署配置闸门
# ---------------------------------------------------------------------------

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUBLIC_PEM = (
    KEY.public_key()
    .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    .decode()
)


def _release(*, key=None, kid="kid-1", **over) -> RuntimeConfigReleaseV1:
    now = datetime.now(UTC)
    raw = {
        "schema_version": "sparkrise-runtime.v1",
        "environment": "production",
        "application": "sparkrise",
        "namespace": "sparkrise-production",
        "group": "DEFAULT_GROUP",
        "data_id": "sparkrise-runtime.v1",
        "release_id": "rel-1",
        "revision": "1",
        "issued_at": now.isoformat(),
        "valid_until": (now + timedelta(hours=1)).isoformat(),
        "content_hash": "a" * 64,
        "safe_config": {"log_level": "INFO"},
        "signature": {"alg": "RS256", "kid": kid, "value": "x"},
    }
    raw.update(over)
    probe = RuntimeConfigReleaseV1.model_validate(raw)
    # 规范载荷与 verify_release_signature 完全一致（含模型序列化后的时间格式）
    payload = probe.model_dump(mode="json")
    payload["signature"] = {"alg": probe.signature.alg, "kid": probe.signature.kid}
    canonical = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    signature = (key or KEY).sign(canonical, padding.PKCS1v15(), hashes.SHA256())
    raw["signature"] = {
        "alg": "RS256",
        "kid": kid,
        "value": base64.urlsafe_b64encode(signature).decode().rstrip("="),
    }
    return RuntimeConfigReleaseV1.model_validate(raw)


def _gate(monkeypatch, environment=Environment.PRODUCTION, *, client=None, refresh_interval=300):
    for key in list(__import__("os").environ):
        if key.startswith("SPARKRISE_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SPARKRISE_ENVIRONMENT", environment.value)
    monkeypatch.setenv("SPARKRISE_RELEASE_ID", "rel-prod-1")
    monkeypatch.setenv("SPARKRISE_DB_USER", "sr_web")
    monkeypatch.setenv("SPARKRISE_DB_PASSWORD", "p")
    monkeypatch.setenv("SPARKRISE_REDIS_CACHE_PASSWORD", "c")
    monkeypatch.setenv("SPARKRISE_REDIS_WORK_PASSWORD", "w")
    # 生产校验要求这两个根非空；闸门本身不读文件系统
    monkeypatch.setenv("SPARKRISE_SECRET_ROOT", "/srv/sparkrise/secrets")
    monkeypatch.setenv("SPARKRISE_KEY_ROOT", "/srv/sparkrise/keys")
    monkeypatch.setenv("SPARKRISE_OBJECT_ACCESS_KEY", "synthetic-ak")
    monkeypatch.setenv("SPARKRISE_OBJECT_SECRET_KEY", "synthetic-sk")
    from sparkrise.common.config.settings import Settings

    settings = Settings(_env_file=None)
    return SignedConfigGate(
        settings,
        kid="kid-1",
        public_key_pem=PUBLIC_PEM,
        client=client,
        refresh_interval=refresh_interval,
    )


def test_gate_accepts_signed_release_atomically(monkeypatch):
    gate = _gate(monkeypatch)
    assert gate.snapshot is None and not gate.is_usable()
    accepted = gate.accept(_release())
    assert gate.snapshot is accepted and gate.revision == 1
    assert gate.is_usable()


def test_gate_rejects_wrong_kid_and_bad_signature(monkeypatch):
    gate = _gate(monkeypatch)
    with pytest.raises(ValidationError):
        gate.accept(_release(kid="kid-2"))
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(ValidationError):
        gate.accept(_release(key=other))
    assert gate.snapshot is None


def test_gate_rejects_revision_regression_and_same_revision_conflict(monkeypatch):
    gate = _gate(monkeypatch)
    gate.accept(_release(revision="5", release_id="rel-5", content_hash="b" * 64))
    with pytest.raises(ValidationError, match="倒退"):
        gate.accept(_release(revision="4", release_id="rel-4", content_hash="c" * 64))
    # 同 revision 必须同 release/hash；否则视为伪造重放
    with pytest.raises(ValidationError, match="同 revision"):
        gate.accept(_release(revision="5", release_id="rel-5", content_hash="d" * 64))
    assert gate.revision == 5


def test_gate_same_revision_is_idempotent(monkeypatch):
    gate = _gate(monkeypatch)
    first = gate.accept(_release(revision="7", release_id="rel-7", content_hash="e" * 64))
    again = gate.accept(_release(revision="7", release_id="rel-7", content_hash="e" * 64))
    assert again is first


@pytest.mark.parametrize(
    "safe_config",
    [{"log_level": "INFO", "db_host": "attacker"}, {"log_level": "TRACE"}],
)
def test_gate_rejects_unapproved_safe_config(monkeypatch, safe_config):
    gate = _gate(monkeypatch)
    with pytest.raises(ValidationError, match="safe_config"):
        gate.accept(_release(safe_config=safe_config))


def test_gate_rejects_environment_mismatch(monkeypatch):
    gate = _gate(monkeypatch, environment=Environment.STAGING)
    with pytest.raises(ValidationError, match="environment"):
        gate.accept(_release())


def test_gate_snapshot_expires_without_extending(monkeypatch):
    gate = _gate(monkeypatch)
    release = gate.accept(_release())
    assert gate.is_usable(now=release.valid_until - timedelta(seconds=1))
    assert not gate.is_usable(now=release.valid_until)  # 到期即不可用，不延长


# ---------------------------------------------------------------------------
# 装配链：无有效快照 / 不可达 → 拒启
# ---------------------------------------------------------------------------


def _self_signed_pem() -> str:
    """测试用自签证书（只为本机验证 TLS 上下文能装上 CA，非任何真实信任根）。"""
    from datetime import timedelta

    from cryptography import x509
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "sr-nacos.test")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(UTC) - timedelta(days=1))
        .not_valid_after(datetime.now(UTC) + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode()


async def test_load_signed_config_uses_mounted_nacos_ca(monkeypatch, tmp_path):
    """§12.1：Nacos 的 TLS 信任也来自只读挂载，不放开校验、不退回明文。"""
    import ssl

    from sparkrise.common.config import nacos_client

    def _mount_with_ca():
        doc = _bootstrap_doc()
        doc["nacos"]["tls_ca_ref"] = {"alias": "nacos_ca", "version": "v1"}
        base = _write_mount(tmp_path, bootstrap=doc)
        (base / "nacos_ca").mkdir(parents=True, exist_ok=True)
        (base / "nacos_ca" / "v1").write_text(_self_signed_pem(), encoding="utf-8")
        manifest_path = base / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["entries"].append({"alias": "nacos_ca", "version": "v1", "purpose": "nacos-tls"})
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    _mount_with_ca()
    _production_env(monkeypatch, tmp_path)
    settings = production_settings()

    captured: dict[str, object] = {}

    class _Gate:
        def __init__(self, settings, *, kid, public_key_pem, verify=None, **_):
            captured["kid"] = kid
            captured["verify"] = verify

        async def refresh(self):
            return None

    monkeypatch.setattr(nacos_client, "SignedConfigGate", _Gate)
    await load_signed_config(settings)
    assert captured["kid"] == "kid-1"
    assert isinstance(captured["verify"], ssl.SSLContext)


async def test_load_signed_config_refuses_when_nacos_unreachable(monkeypatch, tmp_path):
    """取不到配置就拒启：不回落默认值、不给出「无快照也能用」的路径。"""
    _write_mount(tmp_path)
    _production_env(monkeypatch, tmp_path)
    settings = production_settings()
    # 把 Nacos 指到必然拒绝连接的地址：真实 fail-closed，不用假成功
    settings = settings.model_copy(update={"nacos_server": "https://127.0.0.1:1"})
    with pytest.raises(DependencyUnavailableError):
        await load_signed_config(settings)


def test_nacos_client_sends_access_token_when_auth_configured(monkeypatch):
    """§12.1：生产没有无鉴权这一档——配了账号就先登录取 accessToken 再取配置。"""
    import httpx

    from sparkrise.common.config.nacos_client import NacosConfigClient
    from sparkrise.common.config.settings import Settings

    for key in list(__import__("os").environ):
        if key.startswith("SPARKRISE_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SPARKRISE_RELEASE_ID", "rel-dev-1")
    monkeypatch.setenv("SPARKRISE_DB_USER", "sr_web")
    monkeypatch.setenv("SPARKRISE_DB_PASSWORD", "p")
    monkeypatch.setenv("SPARKRISE_REDIS_CACHE_PASSWORD", "c")
    monkeypatch.setenv("SPARKRISE_REDIS_WORK_PASSWORD", "w")
    monkeypatch.setenv("SPARKRISE_NACOS_SERVER", "https://sr-nacos:8848")
    monkeypatch.setenv("SPARKRISE_NACOS_USERNAME", "runtime-ro")
    monkeypatch.setenv("SPARKRISE_NACOS_PASSWORD", "nacos-pwd")
    settings = Settings(_env_file=None)

    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/auth/login"):
            seen["login"] = request.content.decode()
            return httpx.Response(200, json={"accessToken": "tok-1", "tokenTtl": 18000})
        seen["config"] = str(request.url)
        return httpx.Response(200, text="{}")

    client = NacosConfigClient(settings, transport=httpx.MockTransport(handler))
    import asyncio

    assert asyncio.run(client.fetch_raw()) == "{}"
    assert "username=runtime-ro" in str(seen["login"])
    assert "accessToken=tok-1" in str(seen["config"])


# ---------------------------------------------------------------------------
# readiness：生产必须有未过期的已验签快照
# ---------------------------------------------------------------------------


class _Conn:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, _statement):
        return None


class _Engine:
    def connect(self):
        return _Conn()


class _Cache:
    async def ping(self):
        return True


class _Gate:
    def __init__(self, usable: bool) -> None:
        self._usable = usable

    def is_usable(self) -> bool:
        return self._usable


def _ready_state(environment: Environment, gate) -> object:
    from types import SimpleNamespace

    return SimpleNamespace(
        ready=True,
        engine=_Engine(),
        cache=_Cache(),
        sessions=object(),
        limiter=object(),
        repo=object(),
        ports=object(),
        settings=SimpleNamespace(environment=environment),
        signed_config=gate,
    )


async def test_readiness_requires_usable_signed_config_in_production():
    from sparkrise.app.readiness import ReadinessProbe

    assert not await ReadinessProbe(_ready_state(Environment.PRODUCTION, None)).is_ready()
    assert not await ReadinessProbe(
        _ready_state(Environment.PRODUCTION, _Gate(usable=False))
    ).is_ready()
    assert await ReadinessProbe(_ready_state(Environment.PRODUCTION, _Gate(usable=True))).is_ready()
    # 非生产没有闸门，不受此项约束
    assert await ReadinessProbe(_ready_state(Environment.DEV, None)).is_ready()


# ---------------------------------------------------------------------------
# 周期续期（§12.2：快照在 valid_until 前换新；失败不采用、到期即失效）
# ---------------------------------------------------------------------------


class _FakeClient:
    """按序返回预置快照（或抛预置异常）的配置客户端替身。"""

    def __init__(self, *items):
        self._items = list(items)
        self.calls = 0

    async def fetch_release(self):
        self.calls += 1
        item = self._items[min(self.calls - 1, len(self._items) - 1)]
        if isinstance(item, Exception):
            raise item
        return item


def _soon(*, key=None, revision="2", release_id="rel-2", seconds=1, **over):
    """有效期只剩 ``seconds`` 的快照（用来模拟「马上要过期」）。"""
    now = datetime.now(UTC)
    return _release(
        key=key,
        revision=revision,
        release_id=release_id,
        issued_at=now.isoformat(),
        valid_until=(now + timedelta(seconds=seconds)).isoformat(),
        **over,
    )


async def test_refresh_renews_before_expiry_so_gate_stays_usable(monkeypatch):
    """续期成功后，旧快照到期时刻之后仍然可用（不再等重启）。"""
    old = _soon(revision="1", release_id="rel-1", content_hash="a" * 64, seconds=2)
    new = _release(revision="2", release_id="rel-2", content_hash="b" * 64)
    gate = _gate(monkeypatch, client=_FakeClient(new))
    gate.accept(old)
    after_old_expiry = old.valid_until + timedelta(seconds=30)
    assert not gate.is_usable(now=after_old_expiry)  # 不续期就在此停摆

    await gate.refresh()
    assert gate.revision == 2 and gate.snapshot is new
    assert gate.is_usable(now=after_old_expiry)
    assert gate.consecutive_failures == 0 and gate.last_error_kind is None


async def test_transient_failure_keeps_old_snapshot_and_backs_off_bounded(monkeypatch):
    """临时失败：旧快照用到 valid_until，退避有上界，到期照常失效。"""
    old = _soon(revision="1", release_id="rel-1", content_hash="a" * 64, seconds=60)
    client = _FakeClient(DependencyUnavailableError(message="down", reason=ReasonCode.DEPENDENCY_TIMEOUT))
    gate = _gate(monkeypatch, client=client, refresh_interval=300)
    gate.accept(old)

    with pytest.raises(DependencyUnavailableError):
        await gate.refresh()
    assert gate.last_error_kind == "transient" and gate.consecutive_failures == 1
    assert gate.revision == 1 and gate.snapshot is old

    # 退避 30 → 60 → 120 → 240 → 封顶 300（不随时间无限翻倍、不打爆配置中心）
    delays = []
    for failures in (1, 2, 3, 4, 5, 6):
        gate._failures = failures
        delays.append(gate._next_delay())
    assert delays == [30.0, 60.0, 120.0, 240.0, 300.0, 300.0]

    assert gate.is_usable(now=old.valid_until - timedelta(seconds=1))
    assert not gate.is_usable(now=old.valid_until)  # 不延长


async def test_security_failure_is_rejected_and_old_snapshot_lasts_to_expiry(monkeypatch):
    """安全失败（验签不过/版本倒退）：不采用，旧快照仍只到自己的 valid_until。"""
    old = _soon(revision="1", release_id="rel-1", content_hash="a" * 64, seconds=60)
    forged = _soon(
        key=rsa.generate_private_key(public_exponent=65537, key_size=2048),
        revision="2",
        release_id="rel-2",
        content_hash="b" * 64,
    )
    gate = _gate(monkeypatch, client=_FakeClient(forged))
    gate.accept(old)

    with pytest.raises(ValidationError):
        await gate.refresh()
    assert gate.last_error_kind == "security" and gate.consecutive_failures == 1
    assert gate.revision == 1 and gate.snapshot is old
    assert gate.is_usable(now=old.valid_until - timedelta(seconds=1))
    assert not gate.is_usable(now=old.valid_until)

    # revision 倒退同样按安全失败处理：不推进水位、不换快照
    gate.accept(_release(revision="9", release_id="rel-9", content_hash="f" * 64))
    regressed = _gate(monkeypatch, client=_FakeClient(_release(revision="3", release_id="rel-3")))
    regressed.accept(_release(revision="9", release_id="rel-9", content_hash="f" * 64))
    with pytest.raises(ValidationError, match="倒退"):
        await regressed.refresh()
    assert regressed.revision == 9
    assert regressed.last_error_kind == "security"


async def test_same_revision_refetch_is_idempotent_under_loop(monkeypatch):
    """同 revision 反复重取：不抛、不换对象、不推进水位。"""
    same = _release(revision="4", release_id="rel-4", content_hash="a" * 64)
    client = _FakeClient(same, same, same)
    gate = _gate(monkeypatch, client=client)
    first = await gate.refresh()
    second = await gate.refresh()
    assert second is first and gate.snapshot is first and gate.revision == 4


async def test_refresh_loop_runs_periodically_and_stops(monkeypatch):
    """后台任务：按周期续期，stop_refresh 取消（周期注入，不真等 5 分钟）。"""
    import asyncio

    client = _FakeClient(
        _release(revision="2", release_id="rel-2", content_hash="b" * 64),
        _release(revision="3", release_id="rel-3", content_hash="c" * 64),
    )
    gate = _gate(monkeypatch, client=client, refresh_interval=300)
    gate.accept(_release(revision="1", release_id="rel-1"))
    monkeypatch.setattr(gate, "_next_delay", lambda: 0.01)  # 周期注入：不等 300 秒

    task = gate.start_refresh()
    await asyncio.sleep(0.1)
    assert gate.revision == 3 and gate.is_usable()
    assert gate.start_refresh() is task  # 幂等：已有活任务就复用
    await gate.stop_refresh()
    assert task.cancelled()


async def test_ensure_usable_is_cooldown_bounded_then_recovers(monkeypatch):
    """入口按需续期：失败后冷却期内不再连 Nacos，冷却过后重试可恢复。"""
    gate = _gate(
        monkeypatch,
        client=_FakeClient(DependencyUnavailableError(message="down", reason=ReasonCode.DEPENDENCY_TIMEOUT)),
    )
    gate.accept(_soon(seconds=1))
    gate._snapshot = gate.snapshot.model_copy(update={"valid_until": datetime.now(UTC) - timedelta(seconds=1)})

    assert await gate.ensure_usable() is False  # 过期 + 续不上 → 不放行
    assert gate._client.calls == 1
    assert await gate.ensure_usable() is False  # 冷却期内：不再打 Nacos
    assert gate._client.calls == 1

    gate._last_attempt_at = datetime.now(UTC) - timedelta(seconds=120)  # 冷却结束
    gate._client = _FakeClient(_release(revision="5", release_id="rel-5", content_hash="e" * 64))
    assert await gate.ensure_usable() is True
    assert gate.revision == 5 and gate.is_usable()


async def test_concurrent_refresh_does_not_diverge(monkeypatch):
    """并发续期串行化：水位单调，最终快照与水位一致。"""
    import asyncio

    client = _FakeClient(
        _release(revision="2", release_id="rel-2", content_hash="b" * 64),
        _release(revision="3", release_id="rel-3", content_hash="c" * 64),
    )
    gate = _gate(monkeypatch, client=client)
    gate._snapshot = _release(revision="1", release_id="rel-1").model_copy(
        update={"valid_until": datetime.now(UTC) - timedelta(seconds=1)}
    )
    results = await asyncio.gather(
        gate.ensure_usable(), gate.ensure_usable(), return_exceptions=True
    )
    assert not [r for r in results if isinstance(r, Exception)]
    assert gate.revision == int(gate.snapshot.revision)
    assert gate.revision >= 2


async def test_lifespan_starts_and_stops_refresh_task(monkeypatch):
    """web 启停：lifespan 进入后周期性续期任务已起，退出时被取消。"""
    import asyncio

    from fastapi import FastAPI

    from sparkrise.app import lifespan as lifespan_mod
    from sparkrise.common.config import bootstrap as bootstrap_mod
    from sparkrise.common.config.settings import Settings

    _gate(monkeypatch)  # 先按生产环境铺好 ENV（_gate 会清掉其它 SPARKRISE_*）
    settings = Settings(_env_file=None)
    gate = SignedConfigGate(
        settings,
        kid="kid-1",
        public_key_pem=PUBLIC_PEM,
        client=_FakeClient(
            _release(revision="2", release_id="rel-2", content_hash="b" * 64),
            _release(revision="3", release_id="rel-3", content_hash="c" * 64),
        ),
    )
    gate.accept(_release(revision="1", release_id="rel-1"))
    monkeypatch.setattr(gate, "_next_delay", lambda: 0.01)

    async def _fake_load(_settings):
        return gate

    monkeypatch.setattr(lifespan_mod, "get_settings", lambda: settings)
    monkeypatch.setattr(bootstrap_mod, "load_signed_config", _fake_load)

    app = FastAPI()
    async with lifespan_mod.lifespan(app):
        assert app.state.sr.signed_config is gate
        task = gate._refresh_task
        assert task is not None and not task.done()
        await asyncio.sleep(0.1)
        assert gate.revision >= 2  # 任务真的在续期
    assert task.done()  # shutdown 已取消


def test_worker_admission_guard_blocks_expired_snapshot_only_in_production(monkeypatch):
    """worker 任务准入：生产过期且续不上就拒任务；非生产是空操作。

    同步函数：``require_signed_config`` 会把协程跑在**子进程长期 loop** 上，
    而测试本身若在另一个运行中的 loop 里就会冲突。
    """
    from sparkrise.app import worker_bootstrap as wb

    try:
        # 非生产：什么也不做（不改变 dev/test 的任务行为）
        wb.reset_worker_bootstrap()
        wb.require_signed_config()

        gate = _gate(
            monkeypatch,
            client=_FakeClient(
                DependencyUnavailableError(message="down", reason=ReasonCode.DEPENDENCY_TIMEOUT)
            ),
        )
        gate._snapshot = _release(revision="1", release_id="rel-1").model_copy(
            update={"valid_until": datetime.now(UTC) - timedelta(seconds=1)}
        )
        monkeypatch.setattr(wb, "_SIGNED_CONFIG", gate, raising=False)
        monkeypatch.setattr(wb, "_SIGNED_CONFIG_ENFORCED", True, raising=False)

        with pytest.raises(wb.SignedConfigUnavailable):
            wb.require_signed_config()

        # 续期成功就放行（不是永久封死）
        gate._last_attempt_at = None
        gate._client = _FakeClient(_release(revision="6", release_id="rel-6", content_hash="f" * 64))
        wb.require_signed_config()
        assert gate.revision == 6
    finally:
        wb.reset_worker_bootstrap()


async def test_control_pauses_outbox_dispatch_when_snapshot_unusable(monkeypatch):
    """control：快照不可用 → 停 Outbox 投递（新准入），扫描类维护照旧跑完。"""
    from sparkrise.runtime.control import ControlLoop

    class _Pump:
        def __init__(self) -> None:
            self.calls = 0

        async def pump_once(self):
            self.calls += 1
            return {"sent": 1, "failed": 0, "dead": 0}

    for key in list(__import__("os").environ):
        if key.startswith("SPARKRISE_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SPARKRISE_RELEASE_ID", "rel-dev-1")
    monkeypatch.setenv("SPARKRISE_DB_USER", "sr_control")
    monkeypatch.setenv("SPARKRISE_DB_PASSWORD", "p")
    monkeypatch.setenv("SPARKRISE_REDIS_CACHE_PASSWORD", "c")
    monkeypatch.setenv("SPARKRISE_REDIS_WORK_PASSWORD", "w")
    from sparkrise.common.config.settings import Settings

    settings = Settings(_env_file=None, workload="control", db_pool_size=2)

    paused = ControlLoop(settings=settings, signed_config=_Gate(usable=False), outbox=_Pump())
    await paused.run_once()
    assert paused.outbox.calls == 0

    running = ControlLoop(settings=settings, signed_config=_Gate(usable=True), outbox=_Pump())
    await running.run_once()
    assert running.outbox.calls == 1
    # 非生产（signed_config 为 None）不改变既有行为
    legacy = ControlLoop(settings=settings, outbox=_Pump())
    await legacy.run_once()
    assert legacy.outbox.calls == 1
