"""``sparkrise-bootstrap.v2`` reader-first 双读（CHG-013 / 31 §29.12）。

覆盖：
- v2 清单 worker-integration 登记 cmm_api_key → 通过，返回 ``BootstrapManifestV2``；
- v2 清单 web 登记 cmm_api_key → 拒（仅 worker-integration 可登记）；
- v1 清单登记 cmm_api_key → 拒（v1 白名单不变）；
- 未知 schema_version → 拒启（reader-first 不降级解析）；
- 生产 ``_reject_env_credentials`` 命中 ``SPARKRISE_CMM_API_KEY`` → 拒启。
"""

from __future__ import annotations

import json
import os

import pytest
from pydantic import ValidationError as PydanticValidationError

from sparkrise.common.config.bootstrap import (
    BootstrapManifestV1,
    BootstrapManifestV2,
    REQUIRED_CREDENTIAL_FIELDS,
    _reject_env_credentials,
    read_bootstrap,
)
from sparkrise.common.config.settings import Environment, Workload
from sparkrise.common.contracts.errors import ValidationError

REQUIRED = sorted(REQUIRED_CREDENTIAL_FIELDS)


def _doc(*, workload: str, schema_version: str, with_cmm: bool) -> dict:
    credential_refs = {field: {"alias": field, "version": "v1"} for field in REQUIRED}
    if with_cmm:
        credential_refs["cmm_api_key"] = {"alias": "cmm_api_key", "version": "v1"}
    return {
        "schema_version": schema_version,
        "environment": "production",
        "workload": workload,
        "application": "sparkrise",
        "nacos": {
            "server": "https://sr-nacos:8848",
            "namespace": "sparkrise-production",
            "group": "DEFAULT_GROUP",
            "data_id": "sparkrise-runtime.v1",
        },
        "trust": {
            "kid": "kid-1",
            "signing_public_key_ref": {"alias": "runtime_config_signing", "version": "v1"},
        },
        "credential_refs": credential_refs,
        "egress_allowlist": ["ai-api.chanmama.com"],
    }


def _write_mount(
    root,
    *,
    workload: str = "worker-integration",
    schema_version: str = "sparkrise-bootstrap.v2",
    with_cmm: bool = False,
):
    """铺一份只读挂载（manifest + bootstrap + 各 alias 版本文件）。"""
    base = root / "production" / workload
    entries = []
    for field in REQUIRED:
        d = base / field
        d.mkdir(parents=True, exist_ok=True)
        (d / "v1").write_text(f"synthetic-{field}\n", encoding="utf-8")
        entries.append({"alias": field, "version": "v1", "purpose": field})
    public_dir = base / "runtime_config_signing"
    public_dir.mkdir(parents=True, exist_ok=True)
    (public_dir / "v1").write_text("-----BEGIN PUBLIC KEY-----\n", encoding="utf-8")
    entries.append(
        {"alias": "runtime_config_signing", "version": "v1", "purpose": "config-signing"}
    )
    if with_cmm:
        d = base / "cmm_api_key"
        d.mkdir(parents=True, exist_ok=True)
        (d / "v1").write_text("ak_test_value\n", encoding="utf-8")
        entries.append({"alias": "cmm_api_key", "version": "v1", "purpose": "cmm_api_key"})
    (base / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "secret-manifest.v1",
                "environment": "production",
                "workload": workload,
                "entries": entries,
            }
        ),
        encoding="utf-8",
    )
    (base / "bootstrap.json").write_text(
        json.dumps(
            _doc(workload=workload, schema_version=schema_version, with_cmm=with_cmm)
        ),
        encoding="utf-8",
    )
    return base


def test_v2_integration_with_cmm_api_key_accepted(tmp_path):
    _write_mount(tmp_path, workload="worker-integration", with_cmm=True)
    manifest = read_bootstrap(
        secret_root=str(tmp_path),
        environment=Environment.PRODUCTION,
        workload=Workload.WORKER_INTEGRATION,
    )
    assert isinstance(manifest, BootstrapManifestV2)
    assert "cmm_api_key" in manifest.credential_refs
    assert sorted(manifest.credential_refs) == sorted(REQUIRED + ["cmm_api_key"])


def test_v2_model_rejects_cmm_on_web_directly():
    """直测：v2 清单里 web 登记 cmm_api_key → 具体报错（cmm_api_key 仅 integration）。"""
    doc = _doc(workload="web", schema_version="sparkrise-bootstrap.v2", with_cmm=True)
    with pytest.raises(PydanticValidationError, match="cmm_api_key"):
        BootstrapManifestV2.model_validate(doc)


def test_v2_web_with_cmm_api_key_rejected(tmp_path):
    """read_bootstrap 层：细节回显被统一包成「不合规」（§29.8）。"""
    _write_mount(tmp_path, workload="web", with_cmm=True)
    with pytest.raises(ValidationError, match="不合规"):
        read_bootstrap(
            secret_root=str(tmp_path),
            environment=Environment.PRODUCTION,
            workload=Workload.WEB,
        )


def test_v1_model_rejects_cmm_directly():
    """直测：v1 白名单不含 cmm_api_key，出现即「未批准的凭据字段」。"""
    doc = _doc(
        workload="worker-integration", schema_version="sparkrise-bootstrap.v1", with_cmm=True
    )
    with pytest.raises(PydanticValidationError, match="未批准"):
        BootstrapManifestV1.model_validate(doc)


def test_v1_with_cmm_api_key_rejected(tmp_path):
    """v1 字段表冻结：read_bootstrap 层统一 400「不合规」。"""
    _write_mount(
        tmp_path,
        workload="worker-integration",
        schema_version="sparkrise-bootstrap.v1",
        with_cmm=True,
    )
    with pytest.raises(ValidationError, match="不合规"):
        read_bootstrap(
            secret_root=str(tmp_path),
            environment=Environment.PRODUCTION,
            workload=Workload.WORKER_INTEGRATION,
        )


def test_unknown_schema_version_rejected(tmp_path):
    """reader-first：未知版本拒启，不降级按 v1 解析。"""
    _write_mount(tmp_path, schema_version="sparkrise-bootstrap.v9")
    with pytest.raises(ValidationError, match="schema_version"):
        read_bootstrap(
            secret_root=str(tmp_path),
            environment=Environment.PRODUCTION,
            workload=Workload.WORKER_INTEGRATION,
        )


def test_reject_env_credentials_covers_cmm_api_key(monkeypatch):
    """§29.12：生产拒绝明文 ENV 注入 SPARKRISE_CMM_API_KEY（不再保留宽松点）。"""
    for key in list(os.environ):
        if key.startswith("SPARKRISE_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SPARKRISE_CMM_API_KEY", "leak")
    with pytest.raises(RuntimeError, match="cmm_api_key"):
        _reject_env_credentials()


def test_v1_manifest_still_returns_v1(tmp_path):
    """reader-first 双读：v1 清单仍按 v1 解析（回归保护）。"""
    _write_mount(tmp_path, schema_version="sparkrise-bootstrap.v1")
    manifest = read_bootstrap(
        secret_root=str(tmp_path),
        environment=Environment.PRODUCTION,
        workload=Workload.WORKER_INTEGRATION,
    )
    assert isinstance(manifest, BootstrapManifestV1)
