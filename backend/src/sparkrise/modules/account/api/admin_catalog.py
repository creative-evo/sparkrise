"""console realm（``/admin-api/v1``）的**静态注册目录**。

依据：

- `27` §14.1：九类读取能力键与允许岗位
- `27` §14.2：21 个变更动作的申请/审批岗位与参数白名单
- `27` §14.5 / `28` §5：31 项 CFG 的 adapter 能力（draft/seal/binding 语义不同）
- `31` §18.4：``AdminTargetV1`` 与 21 个写动作的参数注册

## 为什么目录是代码而不是表

`28` §215 原文：「配置目录为静态注册，单 key View 只调用该 owner」。
`28` §99：「未实现的 key 明确拒绝创建/发布」——需要与 adapter 代码同时存在，
目录若放数据库就会出现「目录里有 key 但没有执行器」的假开通。
所以目录与代码同源：新增 key = 新增代码（字段 schema + adapter 动作）。

## 三个硬约束

1. **未注册即拒绝**：``action_spec`` / ``config_spec`` 找不到就 422，
   不给「未知 key 静默存进去」的路径。
2. **岗位不取客户端自报**：申请/审批岗位从这里推导，body 里的 role
   一律不采信（`27` §14.2「client 不能指定审批人/跳过 MFA」）。
3. **不是每个 key 都支持 draft/seal**：``object_kind`` 决定 MG-16/17/18
   可用动作，``005/006`` 没有 MG-16，``business_policy`` 没有 seal
   （`27` §14.5 原文）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sparkrise.common.contracts.errors import ReasonCode, ValidationError

#: 高危动作的 MFA 新鲜窗口（`27` §14.2：≤5 分钟内已验证 MFA）
MFA_WINDOW_SECONDS = 300

#: 配置预览有效期（`31` §18.4：预检 proof 绑定 10 分钟期限）
PREVIEW_TTL_SECONDS = 600

#: 运维操作默认期限（`27` §14.3：默认 expires_at = 创建后 30 分钟）
OPERATION_TTL_SECONDS = 1800

#: 平台四种岗位（`31` §14：A/O/F/R）
ROLE_ADMIN = "platform_admin"
ROLE_OPS = "platform_ops"
ROLE_FINANCE = "platform_finance"
ROLE_AUDITOR = "platform_auditor"

PLATFORM_ROLES: frozenset[str] = frozenset(
    {ROLE_ADMIN, ROLE_OPS, ROLE_FINANCE, ROLE_AUDITOR}
)

#: 读取能力键（`27` §14.1 第一列）
CAP_SESSION = "session.read"
CAP_OPERATOR = "operator.read"
CAP_TENANT = "tenant.read"
CAP_POLICY = "policy.read"
CAP_LEDGER = "ledger.read"
CAP_AUDIT = "audit.read"
CAP_OPERATION = "operation.read"
CAP_RUNTIME = "runtime.read"
CAP_CONFIGURATION = "configuration.read"

#: 岗位 → 读取能力（`27` §14.1 逐行）。
#: 多岗位取并集；**没有「万能超管」**，A 也不自动获得 ledger.read。
READ_CAPABILITIES: dict[str, frozenset[str]] = {
    ROLE_ADMIN: frozenset(
        {
            CAP_SESSION,
            CAP_OPERATOR,
            CAP_TENANT,
            CAP_POLICY,
            CAP_LEDGER,
            CAP_AUDIT,
            CAP_OPERATION,
            CAP_RUNTIME,
            CAP_CONFIGURATION,
        }
    ),
    ROLE_OPS: frozenset(
        {
            CAP_SESSION,
            CAP_TENANT,
            CAP_POLICY,
            CAP_AUDIT,
            CAP_OPERATION,
            CAP_RUNTIME,
            CAP_CONFIGURATION,
        }
    ),
    ROLE_FINANCE: frozenset(
        {
            CAP_SESSION,
            CAP_POLICY,
            CAP_LEDGER,
            CAP_AUDIT,
            CAP_OPERATION,
            CAP_CONFIGURATION,
        }
    ),
    ROLE_AUDITOR: frozenset(
        {
            CAP_SESSION,
            CAP_OPERATOR,
            CAP_TENANT,
            CAP_POLICY,
            CAP_LEDGER,
            CAP_AUDIT,
            CAP_OPERATION,
            CAP_RUNTIME,
            CAP_CONFIGURATION,
        }
    ),
}


def capabilities_for(role_codes: tuple[str, ...] | list[str]) -> frozenset[str]:
    """多岗位取并集（`27` §14.2：「多岗位取允许集合并集」）。"""
    out: set[str] = set()
    for r in role_codes:
        out |= READ_CAPABILITIES.get(r, frozenset())
    return frozenset(out)


# ---------------------------------------------------------------------------
# 变更动作目录（27 §14.2，21 项）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ActionSpec:
    """一个已注册的写动作。

    ``parameters`` 的键即白名单：**未列字段一律 422**（`31` §18.4
    「未列字段一律禁止」）。布尔表示是否必需。
    """

    action_key: str
    resource_type: str
    apply_roles: frozenset[str]
    approve_roles: frozenset[str]
    #: 是否必须第二人批准。false 仅限「仅草稿/仅加阻断」这类低风险动作。
    approval_required: bool
    parameters: dict[str, bool] = field(default_factory=dict)
    #: 目标为「新建」时 resource_id 必须省略（`31` §18.4）
    creates_resource: bool = False
    #: 财务动作额外要求：申请人/审批人都要有 ledger 域资格
    finance: bool = False

    @property
    def required_parameters(self) -> tuple[str, ...]:
        return tuple(k for k, req in self.parameters.items() if req)


_A = frozenset({ROLE_ADMIN})
_O_A = frozenset({ROLE_OPS, ROLE_ADMIN})
_F = frozenset({ROLE_FINANCE})
_F_A = frozenset({ROLE_FINANCE, ROLE_ADMIN})
_A_DIFF = frozenset({ROLE_ADMIN})

ACTIONS: dict[str, ActionSpec] = {
    a.action_key: a
    for a in (
        ActionSpec(
            "tenant.create",
            "tenant",
            _O_A,
            _A_DIFF,
            True,
            {"name": True, "initial_workspace_name": True, "reason_code": True},
            creates_resource=True,
        ),
        ActionSpec(
            "tenant.suspend",
            "tenant",
            _O_A,
            _A_DIFF,
            True,
            {"expected_revision": True, "reason_code": True},
        ),
        ActionSpec(
            "tenant.resume",
            "tenant",
            _O_A,
            _A_DIFF,
            True,
            {"expected_revision": True, "reason_code": True},
        ),
        ActionSpec(
            "policy.create_draft",
            "business_policy",
            _F_A | _O_A,
            frozenset(),
            False,
            {
                "document": True,
                "reason_code": True,
                "based_on_policy_id": False,
            },
            creates_resource=True,
        ),
        ActionSpec(
            "policy.edit_draft",
            "business_policy",
            _F_A | _O_A,
            frozenset(),
            False,
            {"expected_revision": True, "document": True, "reason_code": True},
        ),
        ActionSpec(
            "policy.activate",
            "business_policy",
            _F_A | _O_A,
            _A_DIFF,
            True,
            {"expected_revision": True, "preview_token": True, "reason_code": True},
        ),
        ActionSpec(
            "points.grant",
            "points_account",
            _F,
            _F_A,
            True,
            {
                "expected_revision": True,
                "points": True,
                "reason_code": True,
                "evidence_ref": True,
            },
            finance=True,
        ),
        ActionSpec(
            "points.adjustment",
            "points_account",
            _F,
            _F_A,
            True,
            {
                "expected_revision": True,
                "delta_points": True,
                "reason_code": True,
                "evidence_ref": True,
            },
            finance=True,
        ),
        ActionSpec(
            "operator.bind",
            "platform_operator",
            _A,
            _A_DIFF,
            True,
            {
                "issuer": True,
                "subject": True,
                "display_name": True,
                "role_codes": True,
                "reason_code": True,
                "evidence_ref": True,
            },
            creates_resource=True,
        ),
        ActionSpec(
            "operator.set_roles",
            "platform_operator",
            _A,
            _A_DIFF,
            True,
            {
                "expected_revision": True,
                "role_codes": True,
                "reason_code": True,
                "evidence_ref": True,
            },
        ),
        ActionSpec(
            "operator.suspend",
            "platform_operator",
            _A,
            _A_DIFF,
            True,
            {"expected_revision": True, "reason_code": True, "evidence_ref": True},
        ),
        ActionSpec(
            "model_visibility.request_change",
            "model_version",
            _O_A,
            _A_DIFF,
            True,
            {
                "expected_revision": True,
                "requested_status": True,
                "preview_token": True,
                "reason_code": True,
            },
        ),
        ActionSpec(
            "config.create_draft",
            "configuration",
            _O_A | _F_A,
            frozenset(),
            False,
            {
                "document": True,
                "reason_code": True,
                "based_on_resource_id": False,
            },
            creates_resource=True,
        ),
        ActionSpec(
            "config.edit_draft",
            "configuration",
            _O_A | _F_A,
            frozenset(),
            False,
            {"expected_revision": True, "document": True, "reason_code": True},
        ),
        ActionSpec(
            "config.seal_draft",
            "configuration",
            _O_A | _F_A,
            frozenset(),
            False,
            {"expected_revision": True, "reason_code": True},
        ),
        ActionSpec(
            "config.publish",
            "configuration",
            _O_A | _F_A,
            _A_DIFF,
            True,
            {
                "expected_revision": True,
                "preview_token": True,
                "reason_code": True,
                "expected_binding_revision": False,
                "document": False,
            },
        ),
        ActionSpec(
            "config.revert",
            "configuration",
            _O_A | _F_A,
            _A_DIFF,
            True,
            {
                "expected_revision": True,
                "preview_token": True,
                "reason_code": True,
                "expected_binding_revision": False,
                "document": False,
            },
        ),
        # 031：只允许「加阻断」，所以单人即可（27 §14.2 明确「无第二人、仅加阻断」）
        ActionSpec(
            "safety.pause_new_actions",
            "configuration",
            _O_A,
            frozenset(),
            False,
            {
                "expected_revision": True,
                "reason_code": True,
                "pause_new_work": False,
                "pause_new_external_effects": False,
                "blocked_actions": False,
            },
        ),
        ActionSpec(
            "payment.confirm_receipt",
            "recharge_order",
            _F,
            _F_A,
            True,
            {
                "expected_revision": True,
                "expected_account_revision": True,
                "merchant_ref": True,
                "external_transaction_id": True,
                "amount": True,
                "currency": True,
                "occurred_at": True,
                "evidence_ref": True,
                "evidence_hash": True,
                "classification": True,
                "late_payment_accepted": False,
                "reason_code": True,
            },
            finance=True,
        ),
        ActionSpec(
            "payment.authorize_refund",
            "recharge_order",
            _F,
            _F_A,
            True,
            {
                "expected_revision": True,
                "expected_account_revision": True,
                "source_entry_id": True,
                "reason_code": True,
            },
            finance=True,
        ),
        ActionSpec(
            "payment.reconcile_refund",
            "recharge_order",
            _F,
            _F_A,
            True,
            {
                "expected_revision": True,
                "source_entry_id": True,
                "outcome": True,
                "reason_code": True,
                "merchant_ref": False,
                "external_transaction_id": False,
                "amount": False,
                "currency": False,
                "occurred_at": False,
                "evidence_ref": False,
                "evidence_hash": False,
            },
            finance=True,
        ),
    )
}

#: ``AdminTargetV1.resource_type`` 允许值（`31` §18.4）
TARGET_RESOURCE_TYPES: frozenset[str] = frozenset(
    {
        "tenant",
        "points_account",
        "platform_operator",
        "business_policy",
        "model_version",
        "configuration",
        "recharge_order",
    }
)


def action_spec(action_key: str) -> ActionSpec:
    """按 key 取动作。**未注册即 422**（`27` §14.2 末段）。"""
    spec = ACTIONS.get(action_key)
    if spec is None:
        raise ValidationError(
            message=f"未注册的管理动作 {action_key}",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    return spec


# ---------------------------------------------------------------------------
# 配置目录（28 §5，31 项 CFG）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConfigKeySpec:
    """一个已注册的配置键（`28` §5）。

    ``object_kind`` 决定 MG-16/17/18 的可用动作与「有多少状态机」：

    - ``business_policy``：原生 draft/active/retired，**没有 seal/binding**
    - ``budget_account`` / ``model_access_policy``：没有 draft，MG-16 一律拒
    - ``prompt_version`` / ``workflow_definition``：原生 draft，无 seal
    - ``configuration``：通用 ``configuration_version`` + ``binding``
    """

    cfg_id: str
    config_key: str
    owner_code: str
    object_kind: str
    scope_kinds: frozenset[str]
    #: MG-16 允许的 action（create/edit/seal）
    draft_actions: frozenset[str]
    apply_roles: frozenset[str]
    approve_roles: frozenset[str]
    phase: str
    #: 财务/成本字段：只有 F/A 能读原值（27 §14.5）
    finance_projection: bool = False
    #: adapter 是否已在本仓接线（account 自有 key 才为 True）
    wired: bool = False

    @property
    def requires_binding_revision(self) -> bool:
        """只有通用 configuration 有 binding revision（`31` §18.4）。"""
        return self.object_kind == "configuration"


_PT = frozenset({"platform", "tenant"})
_PT_WL = frozenset({"platform", "tenant", "workspace", "library"})

CONFIG_CATALOG: dict[str, ConfigKeySpec] = {
    s.config_key: s
    for s in (
        ConfigKeySpec(
            "CFG-001", "account.feature_access", "account", "business_policy", _PT,
            frozenset({"create", "edit"}), frozenset({ROLE_OPS, ROLE_ADMIN}),
            _A_DIFF, "P0", wired=True,
        ),
        ConfigKeySpec(
            "CFG-002", "account.pricing", "account", "business_policy", _PT,
            frozenset({"create", "edit"}), _F_A, _A_DIFF, "P0",
            finance_projection=True, wired=True,
        ),
        ConfigKeySpec(
            "CFG-003", "account.model_budget_limits", "account", "business_policy",
            _PT, frozenset({"create", "edit"}), _F_A, _A_DIFF, "P0",
            finance_projection=True, wired=True,
        ),
        # 客户侧积分报价定价（``routes/points_quotes.py`` 读的 ``points_quote``）。
        #
        # 键名必须是 ``account.points_quote``：管理端一律按
        # ``config_key.split(".", 1)[1]`` 派生落库的 ``policy_key``，
        # 只有这样才能得到 ``points_quote``，与报价路由对上。
        # 与 ``account.pricing``（CFG-002）并列，不改后者（它另有引用）。
        ConfigKeySpec(
            "CFG-032", "account.points_quote", "account", "business_policy", _PT,
            frozenset({"create", "edit"}), _F_A, _A_DIFF, "P0",
            finance_projection=True, wired=True,
        ),
        ConfigKeySpec(
            "CFG-004", "ai.model_catalog", "ai", "model_version", frozenset(
                {"global", "tenant"}
            ),
            frozenset({"create", "edit"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-005", "ai.provider_budget", "ai", "budget_account", _PT_WL,
            frozenset(), _F_A, _A_DIFF, "P0", finance_projection=True,
        ),
        ConfigKeySpec(
            "CFG-006", "asset.model_access", "asset", "model_access_policy",
            frozenset({"workspace", "library"}), frozenset(),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-007", "ai.prompt_versions", "ai", "prompt_version",
            frozenset({"global", "tenant"}), frozenset({"create", "edit"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-008", "ai.workflow_versions", "ai", "workflow_definition",
            frozenset({"global", "tenant"}), frozenset({"create", "edit"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-009", "ai.prompt_bindings", "ai", "configuration", _PT,
            frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-010", "ai.routing_policy", "ai", "configuration", _PT,
            frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P1",
        ),
        ConfigKeySpec(
            "CFG-011", "asset.upload_policy", "asset", "configuration", _PT,
            frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-012", "asset.ingestion_policy", "asset", "configuration", _PT,
            frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-013", "asset.retrieval_policy", "asset", "configuration", _PT,
            frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-014", "asset.retention_policy", "asset", "configuration", _PT,
            frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-015", "asset.hierarchy_defaults", "asset", "configuration", _PT,
            frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-016", "plan.form_defaults", "plan", "configuration", _PT,
            frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-017", "production.generation_defaults", "production",
            "configuration", _PT, frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-018", "production.timeline_templates", "production",
            "configuration", _PT, frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-019", "production.export_policy", "production", "configuration",
            _PT, frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-020", "production.safety_policy", "production", "configuration",
            _PT, frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-021", "production.task_limits", "production", "configuration",
            _PT, frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-022", "distribution.integration_defaults", "distribution",
            "configuration", _PT, frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-023", "distribution.publish_defaults", "distribution",
            "configuration", _PT, frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-024", "insight.sync_policy", "insight", "configuration", _PT,
            frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-025", "insight.report_template", "insight", "configuration", _PT,
            frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P1",
        ),
        ConfigKeySpec(
            "CFG-026", "viral.rewrite_defaults", "viral", "configuration", _PT,
            frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-027", "account.notification_templates", "account",
            "configuration", _PT, frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0", wired=True,
        ),
        ConfigKeySpec(
            "CFG-028", "account.site_profile", "account", "configuration",
            frozenset({"platform"}), frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0", wired=True,
        ),
        ConfigKeySpec(
            "CFG-029", "conversation.reply_limits", "conversation",
            "configuration", _PT, frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-030", "conversation.retention_policy", "conversation",
            "configuration", _PT, frozenset({"create", "edit", "seal"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0",
        ),
        ConfigKeySpec(
            "CFG-031", "account.runtime_guard", "account", "configuration", _PT,
            frozenset({"create", "edit"}),
            frozenset({ROLE_OPS, ROLE_ADMIN}), _A_DIFF, "P0", wired=True,
        ),
    )
}


def config_spec(config_key: str) -> ConfigKeySpec:
    """按 key 取目录项。**未注册即 422**。"""
    spec = CONFIG_CATALOG.get(config_key)
    if spec is None:
        raise ValidationError(
            message=f"未注册的配置键 {config_key}",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    return spec


def draft_action_for(spec: ConfigKeySpec, action: str) -> str | None:
    """MG-16 的 ``action`` → 注册动作键。

    `27` §14.5：``001~003`` 的 create/edit 分别映射
    ``policy.create_draft`` / ``policy.edit_draft``；
    ``business_policy`` 没有 sealed 状态，``action=seal`` 必须拒。
    """
    if action not in spec.draft_actions:
        return None
    if spec.object_kind == "business_policy":
        return "policy.create_draft" if action == "create" else "policy.edit_draft"
    if action == "create":
        return "config.create_draft"
    if action == "edit":
        return "config.edit_draft"
    return "config.seal_draft"


# ---------------------------------------------------------------------------
# 审计可见性（27 §14.4 末段）
# ---------------------------------------------------------------------------

#: A/R 可见的已注册审计动作（`27` §14.4：允许全部已注册 audit 动作）
_AUDIT_ACTIONS_ALL: frozenset[str] = frozenset(
    {
        "account.login.success",
        "account.login.failed",
        "account.login.rate_limited",
        # 登录限流依赖故障（503 E0007）：写了必须能在审计查询里看见
        "account.login.limiter_unavailable",
        "account.registration.rate_limited",
        # 注册失败/限流依赖不可用/开户后建库失败：写了必须能在审计查询里看见
        "account.registration.failed",
        "account.registration.limiter_unavailable",
        "account.registration.library_failed",
        "account.logout",
        "account.session.revoked",
        "account.password.changed",
        "account.invitation.issued",
        "account.invitation.claimed",
        # 自助注册：与邀请领取并列的开户路径，写了必须能查出来
        "account.registered",
        "account.csrf.rejected",
        # `AC-21` 退款申请（`UE-audit-02` 补）：资金动作必须对 A/R 可见，
        # 否则写进审计表也查不出来——「写了但看不见」等于没写。
        "account.refund.requested",
        "platform.operation.requested",
        "platform.operation.approved",
        "platform.operation.rejected",
        "platform.operation.executed",
        "platform.operation.expired",
    }
)

#: O 可见：租户/配置/运行类动作（feature_access 策略）
_AUDIT_ACTIONS_OPS: frozenset[str] = frozenset(
    {
        "tenant.create",
        "tenant.suspend",
        "tenant.resume",
        "config.create_draft",
        "config.edit_draft",
        "config.seal_draft",
        "config.publish",
        "config.revert",
        "model_visibility.request_change",
        "safety.pause_new_actions",
        "policy.create_draft",
        "policy.edit_draft",
        "policy.activate",
    }
)

#: F 可见：点数/价格类动作
_AUDIT_ACTIONS_FINANCE: frozenset[str] = frozenset(
    {
        "points.grant",
        "points.adjustment",
        "policy.create_draft",
        "policy.edit_draft",
        "policy.activate",
        "payment.confirm_receipt",
        "payment.authorize_refund",
        "payment.reconcile_refund",
    }
)

#: 本人安全事件（O/F 额外可见自己的 auth.* 记录）
_SELF_SECURITY_ACTIONS: frozenset[str] = frozenset(
    {
        "account.login.success",
        "account.login.failed",
        "account.login.rate_limited",
        "account.logout",
        "account.session.revoked",
    }
)


def audit_action_scope(
    role_codes: tuple[str, ...] | list[str],
) -> tuple[frozenset[str], frozenset[str]]:
    """返回 ``(职责域可见动作, 仅本人可见动作)``。

    `27` §14.4：**行过滤必须下推到 SQL**，不能取一页再删行
    （否则 total 与分页会假）。所以这里只产出可下推的谓词白名单。

    第二项非空表示这些动作**只允许看自己（actor_id = 当前 operator）**的
    记录——O/F 能看到自己的登录/登出，但不能看别人的。
    """
    roles = set(role_codes)
    if roles & {ROLE_ADMIN, ROLE_AUDITOR}:
        return _AUDIT_ACTIONS_ALL, frozenset()

    team: set[str] = set()
    if ROLE_OPS in roles:
        team |= _AUDIT_ACTIONS_OPS
    if ROLE_FINANCE in roles:
        team |= _AUDIT_ACTIONS_FINANCE
    return frozenset(team), _SELF_SECURITY_ACTIONS
