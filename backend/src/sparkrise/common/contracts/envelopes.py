"""跨模块命令与事件信封（``31`` §17 / §23）。

本模块是 ``common/contracts`` 的一部分，只放**通用合同**，不放业务真值
（`24` §1：``common`` 只通用合同）。

## 为什么信封要这么定义

模块间只允许「本地 typed port + 冻结 DTO」，不允许共享 Session / 跨模块 SQL。
信封就是这条边界的载体：

- ``actor_context`` **由已认证请求或已验任务构造**，不是客户自报（防伪造）
- ``input_hash`` 用于幂等：同键异 hash 必须拒绝（``E0010``）
- ``expected_revision`` 是可选的乐观锁，新意图才用 ``If-Match``
- ``deadline`` / ``causation`` / ``trace`` 让跨模块调用可追踪、可中止
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Realm(StrEnum):
    """两个 realm（`21` §3：客户域与 console 域固定隔离）。"""

    CUSTOMER = "customer"
    CONSOLE = "console"


class ProcessWorkload(StrEnum):
    """执行上下文里的 workload，与 `24` §15.1 的 8 个应用服务一致。"""

    WEB = "web"
    CONTROL = "control"
    WORKER_INTERACTIVE_COORDINATOR = "worker-interactive-coordinator"
    WORKER_INTERACTIVE_PROVIDER = "worker-interactive-provider"
    WORKER_BATCH_COORDINATOR = "worker-batch-coordinator"
    WORKER_BATCH_PROVIDER = "worker-batch-provider"
    WORKER_MEDIA = "worker-media"
    WORKER_INTEGRATION = "worker-integration"


class ModuleName(StrEnum):
    """九个逻辑模块 owner（`24` §2）。"""

    ACCOUNT = "account"
    ASSET = "asset"
    PLAN = "plan"
    PRODUCTION = "production"
    DISTRIBUTION = "distribution"
    INSIGHT = "insight"
    VIRAL = "viral"
    AI = "ai"
    CONVERSATION = "conversation"


class Scope(BaseModel):
    """租户/工作区/素材库三级范围。

    ``tenant_id`` 在平台域操作时可空（`31` §352「平台 scope tenant 可空」）。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: str | None = None
    workspace_id: str | None = None
    library_id: str | None = None


class ActorContext(BaseModel):
    """**受信**执行者上下文。

    只能由两种来源构造（`31` §325）：
    1. 已认证 HTTP 请求（middleware 校验 session/CSRF/realm 后生成）
    2. 已验证的任务（TaskEnvelopeV3 解包 + SQL 原意图核对后生成）

    **绝不能**从客户 JSON 直接反序列化——这是权限绕过的主要入口。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    realm: Realm
    actor_id: str = Field(description="账号 ID（不透明，非 email）")
    scope: Scope
    roles: tuple[str, ...] = Field(default_factory=tuple, description="角色键，非中文名")
    capabilities: tuple[str, ...] = Field(
        default_factory=tuple,
        description="能力键（`role_capability` 展开结果），权限判定只读此字段",
    )
    authenticated_at: datetime = Field(description="认证时间，用于 MFA 时效判定")
    mfa_verified_at: datetime | None = Field(
        default=None, description="最近一次 MFA 通过时间（`27` §14.2：有状态写需 ≤5 分钟）"
    )

    @field_validator("roles", "capabilities", mode="before")
    @classmethod
    def _to_tuple(cls, v: Any) -> Any:
        # 允许传 list（JSON），统一转 tuple 保持不可变
        if isinstance(v, list):
            return tuple(v)
        return v


class TrustedExecutionContext(BaseModel):
    """不可变执行上下文（`24` §3）。

    由 port 调用方构造，随每次跨模块调用传递。包含：

    - ``process_workload`` / ``module``：谁在调
    - ``actor``：代表谁
    - ``run_id`` / ``step_id`` / ``input_hash``：业务定位
    - ``lease_id``：任务租约（防重复执行）
    - ``privacy_epoch``：隐私版本（删除/撤权后 epoch 递增，旧上下文失效）
    - ``deadline`` / ``budget``：超时与预算
    - ``causation_id`` / ``trace_id``：因果链
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    process_workload: ProcessWorkload
    module: ModuleName
    actor: ActorContext

    run_id: str | None = None
    step_id: str | None = None
    input_hash: str | None = Field(default=None, description="sha256 hex（64 位）")

    lease_id: str | None = None
    privacy_epoch: int = Field(default=0, ge=0)

    deadline: datetime | None = None
    budget_tokens: int | None = Field(default=None, ge=0)

    causation_id: str | None = Field(default=None, description="32 hex")
    trace_id: str | None = Field(default=None, description="W3C trace-id，32 hex")

    @field_validator("input_hash")
    @classmethod
    def _check_sha256(cls, v: str | None) -> str | None:
        if v is not None and (len(v) != 64 or not _is_hex(v)):
            raise ValueError("input_hash 必须是 64 位十六进制 sha256")
        return v

    @field_validator("causation_id", "trace_id")
    @classmethod
    def _check_hex32(cls, v: str | None) -> str | None:
        if v is not None and (len(v) != 32 or not _is_hex(v)):
            raise ValueError("必须是 32 位十六进制")
        return v

    @model_validator(mode="after")
    def _check_deadline(self) -> TrustedExecutionContext:
        if self.deadline is not None and self.deadline.tzinfo is None:
            raise ValueError("deadline 必须带时区（UTC）")
        return self


class LocalModuleCommand(BaseModel):
    """跨模块命令信封（`31` §325）。

    仅用于**本地 typed port**（``LocalModulePort(owner, command_key)``）。
    本期**不用**内部 HTTP、不用 Nacos 服务发现。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["local-command.v1"] = "local-command.v1"
    command_id: str = Field(description="32 hex，非幂等键")
    owner: ModuleName
    command_key: str = Field(
        description="固定注册键，如 `asset.create_version`；须在 registry 中",
        pattern=r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$",
    )
    actor_context: ActorContext
    action: str = Field(description="语义动作名，用于审计")
    aggregate_ref: str = Field(description="目标聚合根引用")
    expected_revision: int | None = Field(default=None, ge=0)
    input_hash: str = Field(description="64 hex，幂等判重依据")
    payload: dict[str, Any] = Field(
        description="严格 DTO；由 command_key 对应的 schema 校验，**不是任意 dict 透传**"
    )
    deadline: datetime | None = None
    causation_id: str | None = None
    trace_id: str | None = None

    @field_validator("command_id")
    @classmethod
    def _check_command_id(cls, v: str) -> str:
        if len(v) != 32 or not _is_hex(v):
            raise ValueError("command_id 必须是 32 位十六进制")
        return v

    @field_validator("input_hash")
    @classmethod
    def _check_input_hash(cls, v: str) -> str:
        if len(v) != 64 or not _is_hex(v):
            raise ValueError("input_hash 必须是 64 位十六进制 sha256")
        return v


class DomainEvent(BaseModel):
    """领域事件信封（`31` §352 / §375）。

    - 单 event ≤ **64 KiB**（超限必须改用受控 ``ref`` + hash）
    - ``source_service`` 是**数据拥有域 owner**（不是网络服务名）
    - 不含 Secret / 永久签名 URL / 私聊原文
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: str = Field(
        description="事件类型对应的版本，如 `asset.version.created.v1`",
        pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+\.v\d+$",
    )
    event_id: str = Field(description="32 hex")
    source_service: ModuleName = Field(description="拥有该数据的模块 owner")
    scope: Scope
    payload: dict[str, Any]
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    causation_id: str | None = None
    trace_id: str | None = None

    @field_validator("event_id")
    @classmethod
    def _check_event_id(cls, v: str) -> str:
        if len(v) != 32 or not _is_hex(v):
            raise ValueError("event_id 必须是 32 位十六进制")
        return v

    def size_bytes(self) -> int:
        """序列化后字节数，用于 64 KiB 上限校验。"""
        return len(
            json.dumps(self.model_dump(mode="json"), ensure_ascii=False).encode("utf-8")
        )

    @model_validator(mode="after")
    def _check_size(self) -> DomainEvent:
        size = self.size_bytes()
        if size > 64 * 1024:
            raise ValueError(
                f"event 大小 {size} B 超过 64 KiB 上限；"
                f"大结果应改用受控稳定 ref + hash（31 §352）"
            )
        return self


class EventRoute(BaseModel):
    """Outbox → 事件路由（`31` §375）。

    ``destination`` 格式：``event:{route_key}:{route_version}``
    例：``event:asset.version.created:1``
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    route_key: str = Field(pattern=r"^[a-z0-9_.\-]{1,48}$")
    route_version: str = Field(pattern=r"^[a-z0-9_.\-]{1,32}$")

    @property
    def destination(self) -> str:
        return f"event:{self.route_key}:{self.route_version}"


def _is_hex(v: str) -> bool:
    return all(c in "0123456789abcdef" for c in v.lower())


def compute_input_hash(payload: dict[str, Any]) -> str:
    """计算 ``input_hash``（sha256 hex）。

    **规范化规则**：键排序 + 紧凑分隔符 + UTF-8，保证同语义同 hash。
    幂等判定依赖这一点——同键异 hash 会返回 ``E0010``。
    """
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
