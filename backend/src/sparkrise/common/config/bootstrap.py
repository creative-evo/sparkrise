"""生产启动引导：本地信任根 + 只读凭据（部署 §12.1/§12.2/§12.3）。

## 为什么必须先有一份本地 manifest

生产凭据与信任根**不能**来自 Nacos（§12.1：为取 Nacos 密码先要求登录 Nacos 是死结），
**也不能**来自环境变量（§12.3：ENV 只允许 FILE/alias 路径这类非敏感引用）。
所以启动的第一步只能是「读仓库外只读挂载的一份本地信任根」，由它钉死：
环境/application、Nacos 地址与 dataId、验签公钥的 kid 与 SecretRef、
允许读哪些 alias、以及出网 allowlist。之后才谈取配置与启用能力。

## 顺序（§12.2 原文）

    本地加载 Secret → 取/验签 Nacos 签署快照 → 版本/期限/失联检查 → 才启用业务能力

- 「本地加载 Secret」在本模块（:func:`production_settings`）
- 「取/验签快照」在 :func:`load_signed_config`（闸门实现在 ``nacos_client``）

## 硬边界

| 要求 | 实现 |
| --- | --- |
| 生产不得用明文 ENV 提供凭据 | ENV 里出现受保护字段直接拒绝 |
| 生产不得读 ``.env`` | 构造 Settings 时 ``_env_file=None`` |
| manifest 缺/坏/挂错 workload | 一律拒绝，无默认值 |
| 凭据字段不许自造 | ``credential_refs`` 键必须在固定白名单内 |
| Nacos 地址/namespace 不受 ENV 影响 | 这四个字段取自 manifest，不用 ENV |
| 生产 Nacos 无鉴权/HTTP 降级 | bootstrap 强制 https + 非 public namespace + 鉴权凭据必填 |
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from sparkrise.common.config.settings import Environment, Settings, Workload
from sparkrise.common.contracts.errors import (
    ForbiddenError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.common.secrets.file_ports import SecretRef

log = get_logger("config.bootstrap")

#: bootstrap manifest 大小上限：先 stat 再读，避免误挂巨型文件被读进内存
MAX_BOOTSTRAP_BYTES = 64 * 1024

#: 允许由只读挂载提供的**启动期**凭据：逻辑名即 ``Settings`` 字段名。
#: 用白名单而不是自由字典——本地 manifest 也不能塞进我们不认识的字段。
CREDENTIAL_FIELDS: frozenset[str] = frozenset(
    {
        "db_password",
        "redis_cache_password",
        "redis_work_password",
        "object_access_key",
        "object_secret_key",
        "nacos_username",
        "nacos_password",
        "llm_api_key",
        # brandvault AI 服务的调用令牌（可选：不配 = 不启用 brandvault）
        "brandvault_api_token",
    }
)

#: 生产启动必须齐的凭据：前三个是 ``Settings`` 的必填字段，
#: 后四个是 §12.1（Nacos 无鉴权不可）与生产强校验（对象存储缺则静默回落内存）要求。
REQUIRED_CREDENTIAL_FIELDS: frozenset[str] = frozenset(
    {
        "db_password",
        "redis_cache_password",
        "redis_work_password",
        "object_access_key",
        "object_secret_key",
        "nacos_username",
        "nacos_password",
    }
)

#: v2 扩展白名单（CHG-013 / 31 §29.12）：v1 字段表不变，仅新增 ``cmm_api_key``。
#: ``cmm_api_key`` 仅 worker-integration 可登记（由 ``BootstrapManifestV2`` 校验），
#: 不进 ``REQUIRED_CREDENTIAL_FIELDS``（仍为 7 项）。
V2_CREDENTIAL_FIELDS: frozenset[str] = CREDENTIAL_FIELDS | {"cmm_api_key"}


class NacosBinding(BaseModel):
    """Nacos 绑定（§12.1：生产没有 public namespace、没有无鉴权、没有 HTTP 降级）。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    server: str = Field(min_length=1)
    namespace: str = Field(min_length=1)
    group: str = Field(min_length=1)
    data_id: str = Field(min_length=1)
    #: Nacos 服务端证书的 CA（§12.1 Nacos TLS 信任同属本地信任根，不走系统默认库猜测）。
    #: 留空 = 用系统信任库；内网自签 CA 必须给这一项。
    tls_ca_ref: SecretRef | None = None

    @field_validator("server")
    @classmethod
    def _require_https(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("生产 Nacos 只接受 https:// 地址（§12.1 禁 HTTP 降级）")
        return v

    @field_validator("namespace")
    @classmethod
    def _reject_public(cls, v: str) -> str:
        if v.strip().lower() == "public":
            raise ValueError("不接受共享 public namespace（§12.1）")
        return v


class TrustBinding(BaseModel):
    """本地信任根（§12.2：kid 与公钥来自本地，绝不从 Nacos 或 URL 取）。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kid: str = Field(min_length=1, max_length=64)
    signing_public_key_ref: SecretRef


class BootstrapManifestV1(BaseModel):
    """本 workload 的启动信任根（``{secret_root}/{env}/{workload}/bootstrap.json``）。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["sparkrise-bootstrap.v1"]
    environment: Environment
    workload: Workload
    application: Literal["sparkrise"] = "sparkrise"
    nacos: NacosBinding
    trust: TrustBinding
    credential_refs: dict[str, SecretRef]
    #: 出网白名单（§12.1）。本轮只固化引用，实际网络强制在外部出口策略。
    egress_allowlist: list[str] = Field(default_factory=list)

    @field_validator("credential_refs")
    @classmethod
    def _check_credential_refs(cls, v: dict[str, SecretRef]) -> dict[str, SecretRef]:
        unknown = sorted(set(v) - CREDENTIAL_FIELDS)
        if unknown:
            raise ValueError(f"未批准的凭据字段：{unknown}")
        missing = sorted(REQUIRED_CREDENTIAL_FIELDS - set(v))
        if missing:
            raise ValueError(f"生产启动凭据不全：{missing}")
        return v


class BootstrapManifestV2(BaseModel):
    """v2 清单（CHG-013 / 31 §29.12）：v1 字段表不变，仅扩白名单 + 收紧校验。

    ``schema_version`` 新增 literal ``sparkrise-bootstrap.v2``；``credential_refs``
    白名单扩到 :data:`V2_CREDENTIAL_FIELDS`（v1 八项 + 可选 ``cmm_api_key``）。
    ``cmm_api_key`` 仅 ``worker-integration`` 可登记（web/control/其他 worker
    的 v2 清单出现该键即 400），不进必填 7 项。其余字段与 §29.2 完全一致。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["sparkrise-bootstrap.v2"]
    environment: Environment
    workload: Workload
    application: Literal["sparkrise"] = "sparkrise"
    nacos: NacosBinding
    trust: TrustBinding
    credential_refs: dict[str, SecretRef]
    #: 出网白名单（§12.1 / §29.12）：worker-integration 可增列 ai-api.chanmama.com。
    egress_allowlist: list[str] = Field(default_factory=list)

    @field_validator("credential_refs")
    @classmethod
    def _check_credential_refs_v2(cls, v: dict[str, SecretRef]) -> dict[str, SecretRef]:
        unknown = sorted(set(v) - V2_CREDENTIAL_FIELDS)
        if unknown:
            raise ValueError(f"未批准的凭据字段：{unknown}")
        missing = sorted(REQUIRED_CREDENTIAL_FIELDS - set(v))
        if missing:
            raise ValueError(f"生产启动凭据不全：{missing}")
        return v

    @model_validator(mode="after")
    def _cmm_only_on_integration(self) -> "BootstrapManifestV2":
        if "cmm_api_key" in self.credential_refs and self.workload is not Workload.WORKER_INTEGRATION:
            raise ValueError("cmm_api_key 仅 worker-integration 可登记")
        return self


def read_bootstrap(
    *, secret_root: str, environment: Environment, workload: Workload
) -> BootstrapManifestV1 | BootstrapManifestV2:
    """读本 workload 的本地 bootstrap manifest。**缺/坏/挂错一律拒绝**。

    reader-first 双读：按 ``schema_version`` 严格分派 v1/v2；未知版本一律拒启
    （不降级解析，旧 reader 遇 v2 按未知版本拒启，符合 31 §29.12）。
    """
    if not secret_root:
        raise ValidationError(
            message="secret_root 未配置", reason=ReasonCode.POLICY_MISSING
        )
    path = Path(secret_root).resolve() / environment.value / workload.value / "bootstrap.json"
    # 与 FileSecretPort 同一套判断：先查 symlink 再 resolve，只允许挂载点本身是软链
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        raise ForbiddenError(
            message="bootstrap manifest 不存在或为符号链接",
            reason=ReasonCode.POLICY_MISSING,
        )
    if path.stat().st_size > MAX_BOOTSTRAP_BYTES:
        raise ValidationError(
            message="bootstrap manifest 超过 64KiB 上限",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - 坏 JSON 也拒绝
        raise ValidationError(
            message="bootstrap manifest 不合规", reason=ReasonCode.VALIDATION_FAILED
        ) from exc
    version = raw.get("schema_version") if isinstance(raw, dict) else None
    if version == "sparkrise-bootstrap.v1":
        manifest_cls: type = BootstrapManifestV1
    elif version == "sparkrise-bootstrap.v2":
        manifest_cls = BootstrapManifestV2
    else:
        raise ValidationError(
            message="bootstrap manifest 不合规（未知 schema_version）",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    try:
        manifest = manifest_cls.model_validate(raw)
    except Exception as exc:  # noqa: BLE001 - 结构/字段任何一处坏都拒绝
        raise ValidationError(
            message="bootstrap manifest 不合规", reason=ReasonCode.VALIDATION_FAILED
        ) from exc

    # 挂错目录（或拿别的环境的 manifest）必须拒绝，否则等于跨环境复用信任根
    if manifest.environment is not environment or manifest.workload is not workload:
        raise ValidationError(
            message="bootstrap manifest 与当前 environment/workload 不匹配",
            reason=ReasonCode.AUTH_REALM_MISMATCH,
        )
    return manifest


def _reject_env_credentials() -> None:
    """生产不接受 ENV 里的凭据（§58-A 第 4 条：不能用明文 ENV 绕过后宣称 ready）。

    覆盖 v2 白名单全部键（含 ``cmm_api_key``），不再保留 v1「未登记键 ENV
    不被拒」的宽松点（31 §29.12）。
    """
    for field in sorted(V2_CREDENTIAL_FIELDS):
        if os.environ.get(f"SPARKRISE_{field.upper()}"):
            raise RuntimeError(
                f"生产环境不接受 ENV 提供的 {field}：凭据只能来自只读 Secret 挂载"
            )


def production_settings() -> Settings:
    """生产 ``Settings``：凭据只从只读挂载读，Nacos 绑定以本地 bootstrap 为准。

    非生产（dev/staging）不走这里——它们仍从 ENV 读，但那是非生产环境，
    不构成生产豁免（生产分支单独 fail-closed）。
    """
    from sparkrise.common.secrets.file_ports import FileSecretPort

    _reject_env_credentials()

    environment = Environment(os.environ.get("SPARKRISE_ENVIRONMENT", ""))
    # workload 必须显式给出：猜成 web 会去读 web 的 bootstrap（挂错目录也照跑）
    workload_name = os.environ.get("SPARKRISE_WORKLOAD", "").strip()
    if not workload_name:
        raise RuntimeError("生产启动必须显式给出 SPARKRISE_WORKLOAD（不猜默认值）")
    workload = Workload(workload_name)
    secret_root = os.environ.get("SPARKRISE_SECRET_ROOT", "")
    manifest = read_bootstrap(
        secret_root=secret_root, environment=environment, workload=workload
    )

    port = FileSecretPort(
        secret_root=secret_root, environment=environment, workload=workload
    )
    credentials = {
        field: port.read_registered_secret(ref)
        for field, ref in manifest.credential_refs.items()
    }
    empty = sorted(field for field, value in credentials.items() if not value.strip())
    if empty:
        raise ValidationError(
            message=f"只读挂载里的凭据为空：{empty}",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    # Nacos 四元组取自本地 bootstrap，ENV 改不动它（§12.1 地址/命名空间由受审引导固定）；
    # `_env_file=None`：生产不读工作目录的 .env（§12.3 禁进镜像/明文文件）
    settings = Settings(
        _env_file=None,
        nacos_server=manifest.nacos.server,
        nacos_namespace=manifest.nacos.namespace,
        nacos_group=manifest.nacos.group,
        nacos_data_id=manifest.nacos.data_id,
        **credentials,
    )
    log.info(
        "生产凭据已从只读挂载加载",
        extra=log_extra(
            event_name="config.bootstrap.secrets_loaded",
            safe_reason=f"{len(credentials)} fields",
        ),
    )
    return settings


async def load_signed_config(settings: Settings):
    """生产启动链第二步：取并验签 Nacos 整版快照，交给闸门。

    :raises: 验签失败/版本倒退/过期/失联 —— 全部向上抛，调用方必须拒启。
    """
    import ssl

    from sparkrise.common.config.nacos_client import SignedConfigGate
    from sparkrise.common.secrets.file_ports import FileSecretPort

    manifest = read_bootstrap(
        secret_root=settings.secret_root,
        environment=settings.environment,
        workload=settings.workload,
    )
    port = FileSecretPort(
        secret_root=settings.secret_root,
        environment=settings.environment,
        workload=settings.workload,
    )
    # 验签公钥走 SecretRef（必须被本地 manifest 注册），不接受路径或 URL
    public_key_pem = port.read_registered_secret(manifest.trust.signing_public_key_ref)
    verify = None
    if manifest.nacos.tls_ca_ref is not None:
        # 内网自签 CA 只认这份挂载的 CA，不放开校验、不退回明文 HTTP
        verify = ssl.create_default_context(
            cadata=port.read_registered_secret(manifest.nacos.tls_ca_ref)
        )
    # 续期周期用 ``SignedConfigGate`` 的默认值（5 分钟）：31 §29.11 把
    # ``sparkrise-bootstrap.v1`` 字段表冻结了，**不许单方面加字段**；若要按
    # workload 配置周期，须走 v2 + reader-first 的契约变更。
    gate = SignedConfigGate(
        settings,
        kid=manifest.trust.kid,
        public_key_pem=public_key_pem,
        verify=verify,
    )
    await gate.refresh()
    return gate
