"""``BootstrapManifestV1`` 的结构校验与规范化哈希（`25` §20.1 / §24）。

依据：

- `25` §20.1：「``BootstrapManifestV1`` 是受控部署输入，不是公共 API 或业务
  JSON 列。全部字段为 ``schema_version``（bootstrap-manifest.v1）、
  ``seed_version``（固定发布版本）、``environment``、``release_id``、
  ``schema_heads``（本次依赖闭合 profile 所需 owner 的真实迁移版本映射）、
  ``registry_hashes``（角色/动作/配置/模型工作流目录 hash）、``guard_profiles``、
  ``operator_bindings``、``customer_bootstrap``（可 null）、``seed_objects``、
  ``approvals``（两独立人/可信身份核验与签署摘要）、``expires_at``。
  规范 UTF8 ≤256KiB / extra 禁止；**所有 ID 为真实预分配不透明 ID**，
  值/引用受类型 schema 验证，**不能含密码/token/Secret 值/任意 SQL/
  动态函数或 URL**。引用只本次受控制品中的不可变文件别名/hash，
  **不下载 manifest 任意外链**。初始化 Secret/IdP 客户端配置通过独立受控
  引用，**manifest 不是认证凭据**。」
- `25` §24：「运维构造**限时** BootstrapManifestV1（**无 Token/密码**）……
  两独立人核同 manifest hash 签署」

## 三个实现决定（契约没写死，这里怎么定的）

1. **签署哈希覆盖什么**：manifest 里每一份 ``approval_digest`` 本身就是
   「对 manifest 的签名」。若把 ``approval_digest`` 也算进被签内容，
   就成了自指方程。所以规范化载荷**剔除 ``approvals[].approval_digest``**
   再求 SHA256——与「先签文档、再附签名」一致，签名可被独立复核。
2. **时间一律折成 UTC 再哈希**：否则同一时刻写 ``Z`` 和 ``+08:00`` 会算出
   两个 hash，签署与 apply 必然对不上。
3. **URL 只允许出现在 IdP 身份字段**：``oidc_issuer``/``approver_issuer``
   按 OIDC 规范必须是 https URL，这是**身份值**不是下载引用。其余字段出现
   任何 scheme 一律拒绝——契约禁的是「manifest 引用外链去下载东西」。

## 一份最小 manifest（占位处必须是真实值，不要照抄）

```json
{
  "schema_version": "bootstrap-manifest.v1",
  "seed_version": "s0-2026.12.12",
  "environment": "prod",
  "release_id": "rel-2026-12-12-a",
  "schema_heads": {"account": "0001_baseline"},
  "registry_hashes": {"role_action_catalog": "<sha256 hex>"},
  "guard_profiles": [
    {"profile_key": "account.runtime_guard", "scope_key": "platform",
     "pause_new_work": true, "pause_new_external_effects": true,
     "blocked_actions": []}
  ],
  "operator_bindings": [
    {"operator_id": "op_...", "oidc_issuer": "https://idp.example/oidc",
     "oidc_subject": "<真实 subject>", "display_name": "…",
     "role_codes": ["platform_admin"]}
  ],
  "customer_bootstrap": null,
  "seed_objects": [],
  "approvals": [ … 恰好两份 … ],
  "expires_at": "2026-12-12T09:00:00Z"
}
```

**缺真实 ``oidc_issuer``/``oidc_subject``/批准摘要时不要生成假值**：
本模块只校验格式，校验失败就是让运维停下来补齐（`25` §24「缺真实人或
IdP/MFA 任一项不得伪造 ID 继续」）。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

#: 唯一受支持的 schema 版本（`25` §20.1）
SCHEMA_VERSION: Literal["bootstrap-manifest.v1"] = "bootstrap-manifest.v1"

#: 规范 UTF8 上限：256KiB（`25` §20.1）
MAX_MANIFEST_BYTES = 256 * 1024

#: 首两位 admin 的人数（`25` §20.2 I2 / §24）
REQUIRED_OPERATORS = 2
#: 独立批准份数（`25` §24）
REQUIRED_APPROVALS = 2

#: 「0 点 guard 暂停」必须由 bootstrap 声明的 profile（`25` §20.2 I1/§24）
RUNTIME_GUARD_PROFILE = "account.runtime_guard"

#: 密码/密钥类字段名——**manifest 里一个都不许有**
_SECRET_KEY_RE = re.compile(
    r"(pass(word|wd|phrase)|secret|token|api[_-]?key|private[_-]?key"
    r"|credential|client[_-]?secret|access[_-]?key)",
    re.I,
)

#: 任何 scheme 都算「外链引用」，只对 IdP 身份字段豁免
_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]*://", re.I)

#: 身份字段（OIDC issuer 天然是 https URL）。
#:
#: `25:215` 原文「不能含……任意 SQL/动态函数或**URL**。**引用只本次受控制品中
#: 的不可变文件别名/hash，不下载 manifest 任意外链**」——「URL」被后半句限定为
#: **外链引用**（要下载/访问的目标）。``oidc_issuer`` 是 IdP 的签发者标识，
#: 按 OIDC 规范本身就是 ``https://`` 前缀的固定字符串，不是取数目标。
#: 所以这里只豁免这两个字段的 https 值；其余任何 scheme 一律拒，
#: 且 issuer 用 ``http://`` 单独报错（明文 issuer 等于允许降级认证）。
#: 见台账 ``UE-bootstrap-21``（争议点 1）。
_ISSUER_KEYS = frozenset({"oidc_issuer", "approver_issuer"})

#: JWT / PEM / bearer 形态的值——「不存原 JWT」
_JWT_RE = re.compile(r"^ey[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")
_PEM_RE = re.compile(r"-----BEGIN [A-Z ]+-----")
#: 任意 SQL 语句形态
_SQL_RE = re.compile(
    r"\b(DROP\s+TABLE|ALTER\s+TABLE|INSERT\s+INTO|DELETE\s+FROM|UNION\s+SELECT"
    r"|EXEC\s*\(|TRUNCATE\s+TABLE)\b",
    re.I,
)
#: 动态函数/模板求值
_TEMPLATE_RE = re.compile(r"\$\{|#\{|\{\{")

#: 不透明 ID：可打印 ASCII、无空格、有界长度
_OPAQUE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{2,149}$")
#: OIDC subject：case-sensitive ASCII，无空格/控制字符
_SUBJECT_RE = re.compile(r"^[!-~]{1,255}$")
#: release / seed / environment 等短标识
_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+-]{0,127}$")
#: SHA256 hex
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


class ManifestInvalid(ValueError):
    """manifest 不合规。``code`` 供 CLI 原样输出，便于运维检索。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _Forbid(BaseModel):
    """``extra=forbid``（`25` §20.1「extra 禁止」）——多余字段即失败。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class GuardProfileV1(_Forbid):
    """guard profile（`25` §20.1 ``guard_profiles``）。

    bootstrap 只**声明**初始暂停姿态，不负责发布配置：发布走
    ``config.create_draft → seal → publish`` 双人审批（`27` §14.5）。
    """

    profile_key: str
    scope_key: str = "platform"
    pause_new_work: bool
    pause_new_external_effects: bool
    blocked_actions: list[str] = Field(default_factory=list)

    @field_validator("profile_key", "scope_key")
    @classmethod
    def _short_token(cls, value: str) -> str:
        if not _TOKEN_RE.match(value):
            raise ValueError(f"非法标识 {value!r}")
        return value

    @field_validator("blocked_actions")
    @classmethod
    def _actions(cls, value: list[str]) -> list[str]:
        for key in value:
            if not _TOKEN_RE.match(key):
                raise ValueError(f"blocked_actions 含非法动作键 {key!r}")
        return value


class OperatorBindingV1(_Forbid):
    """一条 ``operator_bindings``（`25` §20.2 I2）。

    ``operator_id`` 必须**预分配**（`25` §20.1「ID 在 manifest 先固定，
    断电不重新生成另一套租户/模型」），CLI 不会新建 ID。
    """

    operator_id: str
    oidc_issuer: str
    oidc_subject: str
    display_name: str
    role_codes: list[str]

    @field_validator("operator_id")
    @classmethod
    def _op_id(cls, value: str) -> str:
        if not _OPAQUE_ID_RE.match(value):
            raise ValueError(
                "operator_id 必须是不透明 ID（字母数字 + ._:- ，3..150 字符，无空格）"
            )
        return value

    @field_validator("oidc_issuer")
    @classmethod
    def _issuer(cls, value: str) -> str:
        if not value.lower().startswith("https://"):
            raise ValueError(
                "oidc_issuer 必须是已配置受信 IdP 的 https issuer"
                "（OIDC 规范要求 https；填不出来说明运维还没给真实 IdP 值）"
            )
        if len(value) > 512:
            raise ValueError("oidc_issuer 超过 512 字符（列宽上限）")
        return value

    @field_validator("oidc_subject")
    @classmethod
    def _subject(cls, value: str) -> str:
        if not _SUBJECT_RE.match(value):
            raise ValueError(
                "oidc_subject 必须是真实 IdP 的稳定 subject"
                "（1..255 可打印 ASCII，无空格）；不要用邮箱猜或用占位值"
            )
        return value

    @field_validator("display_name")
    @classmethod
    def _display(cls, value: str) -> str:
        if not value:
            raise ValueError("display_name 不能为空")
        if len(value) > 255:
            raise ValueError("display_name 超过 255 字符")
        return value

    @field_validator("role_codes")
    @classmethod
    def _roles(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("role_codes 不能为空")
        for code in value:
            if not _TOKEN_RE.match(code):
                raise ValueError(f"role_codes 含非法岗位 {code!r}")
        return value


class CustomerBootstrapV1(_Forbid):
    """``customer_bootstrap``（可 null）。本 CLI 不执行 I5，只做结构校验。"""

    tenant_id: str
    tenant_name: str
    workspace_id: str
    workspace_name: str

    @field_validator("tenant_id", "workspace_id")
    @classmethod
    def _ids(cls, value: str) -> str:
        if not _OPAQUE_ID_RE.match(value):
            raise ValueError(f"非法 ID {value!r}")
        return value

    @field_validator("tenant_name", "workspace_name")
    @classmethod
    def _names(cls, value: str) -> str:
        if not value or len(value) > 255:
            raise ValueError("名称必须非空且不超过 255 字符")
        return value


class SeedObjectV1(_Forbid):
    """``seed_objects``：只引用「本次受控制品中的不可变别名/hash」。"""

    owner: str
    object_key: str
    content_hash: str

    @field_validator("owner", "object_key")
    @classmethod
    def _keys(cls, value: str) -> str:
        if not _OPAQUE_ID_RE.match(value):
            raise ValueError(f"非法标识 {value!r}")
        return value

    @field_validator("content_hash")
    @classmethod
    def _hash(cls, value: str) -> str:
        if not _HEX64_RE.match(value.lower()):
            raise ValueError("content_hash 必须是 sha256 hex（64 位）")
        return value.lower()


class ApprovalV1(_Forbid):
    """一份批准（`25` §24「各自核验人/审批摘要」）。

    ``verified_via`` 固定 ``oidc_mfa``：bootstrap 只承认「受信 IdP + MFA」。
    如果有人用口令登录过 IdP、或 IdP 没开 MFA，**这里没有第二个取值**——
    填不进来就要停下来补齐，而不是降级。
    """

    approval_id: str
    approver_issuer: str
    approver_subject: str
    verified_via: Literal["oidc_mfa"] = "oidc_mfa"
    acr: str
    amr: list[str]
    identity_verified_by: str
    verified_at: datetime
    approved_at: datetime
    approval_digest: str

    @field_validator("approval_id", "identity_verified_by")
    @classmethod
    def _ids(cls, value: str) -> str:
        if not _OPAQUE_ID_RE.match(value):
            raise ValueError(f"非法 ID {value!r}")
        return value

    @field_validator("approver_issuer")
    @classmethod
    def _issuer(cls, value: str) -> str:
        if not value.lower().startswith("https://"):
            raise ValueError("approver_issuer 必须是受信 IdP 的 https issuer")
        if len(value) > 512:
            raise ValueError("approver_issuer 超过 512 字符")
        return value

    @field_validator("approver_subject")
    @classmethod
    def _subject(cls, value: str) -> str:
        if not _SUBJECT_RE.match(value):
            raise ValueError("approver_subject 必须是真实 IdP subject（可打印 ASCII）")
        return value

    @field_validator("acr")
    @classmethod
    def _acr(cls, value: str) -> str:
        if not value or len(value) > 255:
            raise ValueError("acr 必须非空且不超过 255 字符（IdP 返回的认证上下文类）")
        return value

    @field_validator("amr")
    @classmethod
    def _amr(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("amr 不能为空（IdP 的认证方法，至少含 mfa）")
        if "mfa" not in [v.strip().lower() for v in value]:
            raise ValueError(
                "amr 必须含 mfa：`25` §24 要求身份/MFA 双验证，"
                "不给 mfa 就不是这一步的证据"
            )
        return value

    @field_validator("verified_at", "approved_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("时间必须带时区（建议 UTC，例如 2026-12-12T00:00:00Z）")
        return value.astimezone(UTC)

    @field_validator("approval_digest")
    @classmethod
    def _digest(cls, value: str) -> str:
        if not _HEX64_RE.match(value.lower()):
            raise ValueError(
                "approval_digest 必须是 sha256 hex（64 位）——即该人对 "
                "manifest 规范化 hash 的签署值；空着说明还没签"
            )
        return value.lower()


class BootstrapManifestV1(_Forbid):
    """受控部署输入（**不是**公共 API、**不是**业务 JSON 列）。"""

    schema_version: Literal["bootstrap-manifest.v1"]
    seed_version: str
    environment: str
    release_id: str
    schema_heads: dict[str, str]
    registry_hashes: dict[str, str]
    guard_profiles: list[GuardProfileV1]
    operator_bindings: list[OperatorBindingV1]
    customer_bootstrap: CustomerBootstrapV1 | None = None
    seed_objects: list[SeedObjectV1] = Field(default_factory=list)
    approvals: list[ApprovalV1]
    expires_at: datetime

    @field_validator("seed_version", "environment", "release_id")
    @classmethod
    def _short(cls, value: str) -> str:
        if not _TOKEN_RE.match(value):
            raise ValueError(f"非法标识 {value!r}（字母数字 + ._:+- ，≤128 字符）")
        return value

    @field_validator("expires_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("expires_at 必须带时区（限时 manifest）")
        return value.astimezone(UTC)

    @field_validator("schema_heads")
    @classmethod
    def _heads(cls, value: dict[str, str]) -> dict[str, str]:
        if not value:
            raise ValueError("schema_heads 不能为空（要声明实际 migration head）")
        for owner, head in value.items():
            if not _TOKEN_RE.match(owner) or not _TOKEN_RE.match(head):
                raise ValueError(f"schema_heads 含非法项 {owner!r}: {head!r}")
        return value

    @field_validator("registry_hashes")
    @classmethod
    def _hashes(cls, value: dict[str, str]) -> dict[str, str]:
        if not value:
            raise ValueError("registry_hashes 不能为空（角色/动作/配置目录 hash）")
        for key, digest in value.items():
            if not _TOKEN_RE.match(key):
                raise ValueError(f"registry_hashes 含非法键 {key!r}")
            if not _HEX64_RE.match(digest.lower()):
                raise ValueError(f"registry_hashes[{key}] 必须是 sha256 hex")
            value[key] = digest.lower()
        return value

    @model_validator(mode="after")
    def _semantics(self) -> BootstrapManifestV1:
        if len(self.operator_bindings) != REQUIRED_OPERATORS:
            raise ValueError(
                f"operator_bindings 必须恰好 {REQUIRED_OPERATORS} 条"
                "（`25` §20.2 I2：两个不同 (issuer,subject) 的 active platform_admin）"
            )
        ids = [b.operator_id for b in self.operator_bindings]
        if len(set(ids)) != len(ids):
            raise ValueError(f"operator_bindings 的 operator_id 重复：{ids}")
        identities = [(b.oidc_issuer, b.oidc_subject) for b in self.operator_bindings]
        if len(set(identities)) != len(identities):
            raise ValueError(
                "operator_bindings 的 (oidc_issuer, oidc_subject) 重复："
                "同一人不能占两个 admin 位"
            )

        if len(self.approvals) != REQUIRED_APPROVALS:
            raise ValueError(
                f"approvals 必须恰好 {REQUIRED_APPROVALS} 份"
                "（`25` §24：两独立人核同 manifest hash 签署）"
            )
        approval_ids = [a.approval_id for a in self.approvals]
        if len(set(approval_ids)) != len(approval_ids):
            raise ValueError(f"approvals 的 approval_id 重复：{approval_ids}")
        approvers = [(a.approver_issuer, a.approver_subject) for a in self.approvals]
        if len(set(approvers)) != len(approvers):
            raise ValueError("两个批准人的 (issuer,subject) 相同：同一人签两次不算双人批准")
        if set(approvers) != set(identities):
            raise ValueError(
                "批准人身份与 operator_bindings 不一致："
                f"批准 {sorted(set(approvers))} vs 绑定 {sorted(set(identities))}。"
                "`25` §24 的顺序是「两人各自过 IdP/MFA → 核同一 manifest hash 签署」，"
                "签名人必须就是被建立的那两个身份"
            )
        for approval in self.approvals:
            others = [a.approval_id for a in self.approvals if a is not approval]
            if approval.identity_verified_by not in others:
                raise ValueError(
                    f"批准 {approval.approval_id} 的 identity_verified_by="
                    f"{approval.identity_verified_by!r} 不是另一份批准的 approval_id"
                    f"（应为 {others}）：`25` §24 要求「各自核验人」，"
                    "自核自签不构成独立核验"
                )

        if not self.guard_profiles:
            raise ValueError("guard_profiles 不能为空：I1 必须声明初始 guard 暂停")
        profile = next(
            (g for g in self.guard_profiles if g.profile_key == RUNTIME_GUARD_PROFILE),
            None,
        )
        if profile is None:
            raise ValueError(
                f"guard_profiles 缺少 {RUNTIME_GUARD_PROFILE}："
                "`25` §20.2 I1 要求 CFG-031 platform sealed guard 初始为暂停"
            )
        if not (profile.pause_new_work and profile.pause_new_external_effects):
            raise ValueError(
                f"{RUNTIME_GUARD_PROFILE} 的 pause_new_work / "
                "pause_new_external_effects 必须都为 true："
                "初始化阶段不允许放流（`25` §20.2 I1「缺配置仍关闭」）"
            )
        if profile.scope_key != "platform":
            raise ValueError("CFG-031 guard 只能是 platform 作用域")
        return self


# ---------------------------------------------------------------- 规范化哈希


def _canonical_datetime(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _normalize(node: Any) -> Any:
    """递归归一：datetime → UTC ISO，其余保持。"""
    if isinstance(node, datetime):
        return _canonical_datetime(node)
    if isinstance(node, dict):
        return {k: _normalize(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_normalize(v) for v in node]
    return node


# TODO(S0-未定)：`25:376` 要求「签名/核验格式在 S0 实现计划固定」，
# 但 S0 计划尚未给出该规范。当前实现为：剔除 approval_digest 后对
# 规范化 JSON 取 SHA256、时间统一折 UTC。S0 正式规范落地后，
# 若此处需变更，须同步迁移已生成的 manifest（旧 hash 不再可验）。
def canonical_payload(manifest: BootstrapManifestV1) -> dict[str, Any]:
    """被签署的规范化载荷：**剔除** ``approvals[].approval_digest``。

    签名是对「除签名本身以外的全部内容」的摘要，否则 hash 依赖自身。
    """
    dumped = manifest.model_dump(mode="python", exclude_none=False)
    dumped["approvals"] = [
        {k: v for k, v in approval.items() if k != "approval_digest"}
        for approval in dumped["approvals"]
    ]
    return _normalize(dumped)


def canonical_bytes(manifest: BootstrapManifestV1) -> bytes:
    """规范 UTF8（排序键、无空白），用于求 hash 与判定「内容是否同一份」。"""
    return json.dumps(
        canonical_payload(manifest),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def manifest_hash(manifest: BootstrapManifestV1) -> str:
    """规范化 SHA256（hex）。两人签的就是这个值，apply 用 ``--expect-hash`` 固定。"""
    return hashlib.sha256(canonical_bytes(manifest)).hexdigest()


# ---------------------------------------------------------------- 禁用项扫描


def _iter_nodes(node: Any, path: tuple[str, ...] = ()):
    if isinstance(node, dict):
        for key, value in node.items():
            child = (*path, str(key))
            yield child, key, value
            yield from _iter_nodes(value, child)
    elif isinstance(node, list):
        for idx, value in enumerate(node):
            yield from _iter_nodes(value, (*path, str(idx)))


def _assert_no_forbidden_content(payload: dict[str, Any]) -> None:
    """契约级黑名单：Secret 值、外链、原 JWT、SQL、动态函数。"""
    for path, key, value in _iter_nodes(payload):
        dotted = ".".join(path)
        if _SECRET_KEY_RE.search(str(key)):
            raise ManifestInvalid(
                "manifest_forbidden_key",
                f"{dotted}：字段名像密码/密钥/令牌。`25` §20.1 明确 manifest "
                "不能含 Secret 值（初始化 Secret 走独立受控引用）",
            )
        if not isinstance(value, str):
            continue
        if _PEM_RE.search(value):
            raise ManifestInvalid(
                "manifest_forbidden_secret",
                f"{dotted}：像 PEM 私钥/证书块。原样材料不得进 manifest",
            )
        if _JWT_RE.match(value) or "bearer " in value.lower():
            raise ManifestInvalid(
                "manifest_forbidden_token",
                f"{dotted}：像 JWT/Bearer 令牌。`25` §24「不存原 JWT」",
            )
        if _TEMPLATE_RE.search(value):
            raise ManifestInvalid(
                "manifest_forbidden_dynamic",
                f"{dotted}：含模板求值语法（${{ }} / #{{ }} / {{{{ }}}}）。"
                "`25` §20.1 禁止动态函数",
            )
        if _SQL_RE.search(value):
            raise ManifestInvalid(
                "manifest_forbidden_sql",
                f"{dotted}：含 SQL 语句形态。`25` §20.1 禁止任意 SQL",
            )
        if _SCHEME_RE.match(value):
            last = path[-1] if path else ""
            if last in _ISSUER_KEYS and value.lower().startswith("https://"):
                continue
            if last in _ISSUER_KEYS:
                raise ManifestInvalid(
                    "manifest_forbidden_url",
                    f"{dotted}：IdP issuer 必须是 https（OIDC 规范），"
                    f"实际 {value.split('://')[0]}://。明文 issuer 等于允许降级认证",
                )
            raise ManifestInvalid(
                "manifest_forbidden_url",
                f"{dotted}：含 URI/URL。`25` §20.1 禁止 manifest 引用外链"
                "（唯一豁免是 IdP issuer 的 https 身份值）",
            )


# ------------------------------------------------------------------ 载入入口


def parse_manifest_text(raw: bytes | str) -> BootstrapManifestV1:
    """解析并校验 manifest（字节或文本）。

    先做**字节级**检查（≤256KiB、合法 UTF8），再走 pydantic 结构校验，
    最后扫禁用内容——顺序很重要：超过 256KiB 的文件不该先被 json 解析。
    """
    if isinstance(raw, str):
        data = raw.encode("utf-8")
    else:
        data = raw
    if len(data) > MAX_MANIFEST_BYTES:
        raise ManifestInvalid(
            "manifest_too_large",
            f"manifest 大小 {len(data)} 字节超过上限 {MAX_MANIFEST_BYTES}（256KiB，"
            "`25` §20.1 规范 UTF8 ≤256KiB）",
        )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ManifestInvalid(
            "manifest_not_utf8", f"manifest 不是合法 UTF-8：{exc}"
        ) from exc
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ManifestInvalid(
            "manifest_not_json", f"manifest 不是合法 JSON：{exc}"
        ) from exc
    if not isinstance(payload, dict):
        raise ManifestInvalid(
            "manifest_not_object", "manifest 顶层必须是 JSON 对象"
        )

    _assert_no_forbidden_content(payload)

    try:
        manifest = BootstrapManifestV1.model_validate(payload)
    except Exception as exc:  # pydantic.ValidationError
        raise ManifestInvalid("manifest_invalid", _format_pydantic(exc)) from exc

    canonical = canonical_bytes(manifest)
    if len(canonical) > MAX_MANIFEST_BYTES:
        raise ManifestInvalid(
            "manifest_too_large",
            f"规范化后 {len(canonical)} 字节超过 256KiB（`25` §20.1）",
        )
    return manifest


def load_manifest(path: str | Path) -> BootstrapManifestV1:
    """从文件读 manifest。"""
    file_path = Path(path)
    try:
        raw = file_path.read_bytes()
    except OSError as exc:
        raise ManifestInvalid(
            "manifest_unreadable", f"读不到 manifest 文件 {file_path}：{exc}"
        ) from exc
    return parse_manifest_text(raw)


def _format_pydantic(exc: Exception) -> str:
    """把 pydantic 的错误整理成人能照着改的列表。"""
    errors = getattr(exc, "errors", None)
    if not callable(errors):
        return str(exc)
    lines: list[str] = []
    for err in errors():
        loc = ".".join(str(p) for p in err.get("loc", ())) or "<root>"
        lines.append(f"  {loc}: {err.get('msg')}")
    return "manifest 校验失败：\n" + "\n".join(lines)


__all__ = [
    "ApprovalV1",
    "BootstrapManifestV1",
    "CustomerBootstrapV1",
    "GuardProfileV1",
    "MAX_MANIFEST_BYTES",
    "ManifestInvalid",
    "OperatorBindingV1",
    "REQUIRED_APPROVALS",
    "REQUIRED_OPERATORS",
    "RUNTIME_GUARD_PROFILE",
    "SCHEMA_VERSION",
    "SeedObjectV1",
    "canonical_bytes",
    "canonical_payload",
    "load_manifest",
    "manifest_hash",
    "parse_manifest_text",
]
