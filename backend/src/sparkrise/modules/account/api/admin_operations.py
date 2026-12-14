"""console realm：运维操作一族（MG-09 / 10 / 11 / 12）。

依据 `03` §9.1、`27` §14.2-14.4、`31` §18.1/18.2/18.4、`31` §20.2。

## 这一族的四条铁律

1. **``approved`` ≠ ``executed``**（MG-10）：状态原样透出，
   连 ``unknown`` 也不猜。把「已批准」显示成「已完成」是这套系统里
   最贵的 bug——操作员会以为租户已经停用而不再盯。
2. **不能自己审批自己**（MG-11）：同一个人既发起又批准，等于没有复核。
   底座 SQL 有 ``requester <> approver`` 条件，但那只保证「写不进」；
   这里先判一次，给出精确的 ``AUTH_SELF_APPROVAL_DENIED``。
3. **审批绑定参数 hash**（MG-11）：防「批准 A、执行 B」。审批人提交的
   ``request_hash`` 必须等于库里存储 body 的规范 hash。
4. **执行前再核验**（MG-12）：批准与执行之间可能隔了很久（权限被撤、
   操作过期），所以执行入口重新校验双方权限/认证/期限，不只信「已批准」。

## MG-12 的执行面（已接线一个动作）

`03` §9.3：「跨模块 AdminCommandPort 仅接受 account 已认证/独立批准的
operation_id/command_id/参数 hash…」。

执行体在 ``application/operation_executors.py`` 的注册表里：
**只有注册过的 action_key 才会真的执行**，其它一律返回 503 并保持
``approved``——**不写 ``executed`` 假装成功**。

当前注册：

| action_key | 行为 |
| --- | --- |
| ``tenant.create`` | 建租户 + 默认工作空间 + 32 角色能力 + 0 点 + 默认素材库 |

其余 20 个动作（``tenant.suspend`` / ``points.grant`` / ``operator.bind`` …）
仍未接线，仍返回 503。
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict

from sparkrise.common.contracts.errors import (
    AppError,
    ConflictError,
    DependencyUnavailableError,
    ErrorCode,
    ForbiddenError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.jsoncol import json_dict
from sparkrise.modules.account.infrastructure.persistence import admin_queries as q
from sparkrise.modules.account.api.admin_catalog import (
    CAP_LEDGER,
    CAP_OPERATION,
    CONFIG_CATALOG,
    OPERATION_TTL_SECONDS,
    PLATFORM_ROLES,
    ROLE_ADMIN,
    ROLE_AUDITOR,
    TARGET_RESOURCE_TYPES,
    ACTIONS,
    ActionSpec,
    action_spec,
)
from sparkrise.modules.account.api.admin_deps import (
    AdminPrincipal,
    Page,
    canonical_hash,
    check_approval_hash,
    check_mfa_fresh,
    check_not_self_approval,
    current_operator,
    db_session_factory,
    decode_cursor,
    encode_cursor,
    filter_fingerprint,
    idempotency_key,
    is_expired,
    normalize_status,
    operation_actions,
    require_admin_csrf,
)
from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
    AdminOperationRepository,
)

router = APIRouter(prefix="/admin-api/v1", tags=["account-admin"])

#: 详情 ``request_preview`` 最多 30 个安全字段（`31` §18.1）
MAX_PREVIEW_FIELDS = 30

#: 允许的排序（`31` §18.1：只 ``created_at_desc``）
ALLOWED_SORTS = ("created_at_desc",)

#: 允许的可见范围（`31` §18.1）
ALLOWED_VIEWS = ("mine", "approvable", "visible")


# ---------------------------------------------------------------------------
# DTO
# ---------------------------------------------------------------------------


class OperationTargetView(BaseModel):
    """``AdminTargetV1`` 的安全回显（不回 URL/SQL/自定义 owner）。"""

    model_config = ConfigDict(extra="forbid")

    resource_type: str
    resource_id: str | None = None
    tenant_id: str | None = None
    config_key: str | None = None
    scope: str | None = None


class PreviewField(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    value: str | bool | None


class RequestPreview(BaseModel):
    """有权申请/审批者可见的受控参数预览（`31` §18.1）。"""

    model_config = ConfigDict(extra="forbid")

    schema_version: str
    request_hash: str
    target_revision: str | None
    fields: list[PreviewField]


class OperationView(BaseModel):
    """``Page<OperationView>`` / 单条详情（`31` §18.1）。

    **不含** ``request_body`` / ``authentication_context`` / IdP 标识。
    """

    model_config = ConfigDict(extra="forbid")

    operation_id: str
    action_key: str
    target: OperationTargetView
    requester_operator_id: str
    approver_operator_id: str | None
    status: str
    approval_required: bool
    request_hash: str
    expires_at: str
    approved_at: str | None
    executed_at: str | None
    revision: str
    error_code: str | None
    result_summary: dict[str, Any] | None
    created_at: str
    actions: dict[str, bool]
    safe_reasons: list[str]
    request_preview: RequestPreview | None = None


class OperationCreateTarget(BaseModel):
    """``AdminTargetV1``（`31` §18.4）。``extra`` 禁止。"""

    model_config = ConfigDict(extra="forbid")

    resource_type: str
    resource_id: str | None = None
    tenant_id: str | None = None
    config_key: str | None = None
    scope: str | None = None


class OperationCreateRequest(BaseModel):
    """``action_key!``/``target!``/``parameters!``/``supersedes_operation_id?``。"""

    model_config = ConfigDict(extra="forbid")

    action_key: str
    target: OperationCreateTarget
    parameters: dict[str, Any]
    supersedes_operation_id: str | None = None


class ApprovalRequest(BaseModel):
    """``request_hash!``/``decision!(approve|reject)``/``reason?``。"""

    model_config = ConfigDict(extra="forbid")

    request_hash: str
    decision: str
    reason: str | None = None
    expected_revision: str | None = None


# ---------------------------------------------------------------------------
# 投影
# ---------------------------------------------------------------------------


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value else None


def _target_of(body: dict[str, Any], row: dict[str, Any]) -> OperationTargetView:
    target = dict(body.get("target") or {})
    return OperationTargetView(
        resource_type=str(
            target.get("resource_type") or row.get("target_resource_type") or ""
        ),
        resource_id=target.get("resource_id") or row.get("target_resource_id"),
        tenant_id=target.get("tenant_id") or row.get("target_tenant_id"),
        config_key=target.get("config_key"),
        scope=target.get("scope"),
    )


def _safe_reasons(
    row: dict[str, Any], principal: AdminPrincipal, spec: ActionSpec | None
) -> list[str]:
    """最多 8 个注册 reason，供前端解释「为什么按钮是灰的」。"""
    out: list[str] = []
    status = normalize_status(row.get("status"))
    if status == "pending_approval":
        out.append("AWAITING_APPROVAL")
    if status == "approved":
        out.append("AWAITING_EXECUTION")
    if status == "unknown":
        out.append("EXECUTION_UNKNOWN")
    if is_expired(row):
        out.append("OPERATION_EXPIRED")
    if not principal.mfa_within():
        out.append("MFA_REQUIRED")
    if spec is not None and not principal.has_any_role(spec.apply_roles):
        out.append("APPLY_ROLE_REQUIRED")
    return out[:8]


def _preview(
    row: dict[str, Any], spec: ActionSpec | None
) -> RequestPreview | None:
    """按动作目录的字段白名单投影参数（最多 30 个）。

    `31` §18.1：「敏感字段只显示类型/变更存在，不能以 hash 一项冒称
    看过参数」。所以这里只回显**已注册的**标量参数，其余一律不出现。
    """
    if spec is None:
        return None
    body = json_dict(
        row.get("request_body"), column="account_admin_operation.request_body"
    )
    params = dict(body.get("parameters") or {})
    fields: list[PreviewField] = []
    for key in spec.parameters:
        if key not in params:
            continue
        value = params[key]
        if isinstance(value, (str, bool)) or value is None:
            fields.append(PreviewField(key=key, value=value))
        elif isinstance(value, (int, float)):
            fields.append(PreviewField(key=key, value=str(value)))
        else:
            # 嵌套结构（document 等）不整包回显，只标存在
            fields.append(PreviewField(key=key, value="<structured>"))
        if len(fields) >= MAX_PREVIEW_FIELDS:
            break
    return RequestPreview(
        schema_version="operation-preview.v1",
        request_hash=canonical_hash(body),
        target_revision=(
            str(params["expected_revision"])
            if params.get("expected_revision") is not None
            else None
        ),
        fields=fields,
    )


def _view(
    row: dict[str, Any],
    principal: AdminPrincipal,
    *,
    with_preview: bool,
    spec: ActionSpec | None = None,
) -> OperationView:
    body = json_dict(
        row.get("request_body"), column="account_admin_operation.request_body"
    )
    if spec is None:
        spec = ACTIONS.get(str(row.get("action_key")))
    preview = None
    if with_preview:
        preview = _preview(row, spec)
    return OperationView(
        operation_id=row["operation_id"],
        action_key=row["action_key"],
        target=_target_of(body, row),
        requester_operator_id=row["requester_operator_id"],
        approver_operator_id=row.get("approver_operator_id"),
        # 状态原样：approved 不写成 executed，unknown 不猜
        status=normalize_status(row.get("status")),
        approval_required=bool(row.get("approval_required")),
        request_hash=canonical_hash(body),
        expires_at=_iso(row.get("expires_at")) or "",
        approved_at=_iso(row.get("approved_at")),
        executed_at=_iso(row.get("executed_at")),
        revision=str(row.get("revision")),
        error_code=row.get("error_code"),
        result_summary=(
            json_dict(
                row.get("result_summary"),
                column="account_admin_operation.result_summary",
            )
            or None
        ),
        created_at=_iso(row.get("created_at")) or "",
        actions=operation_actions(row, principal, spec),
        safe_reasons=_safe_reasons(row, principal, spec),
        request_preview=preview,
    )


def _can_see(row: dict[str, Any], principal: AdminPrincipal) -> bool:
    """可见范围：本人申请/审批，或 A/R 的安全审计范围（`31` §18.1）。"""
    if str(row.get("requester_operator_id")) == principal.operator_id:
        return True
    if str(row.get("approver_operator_id")) == principal.operator_id:
        return True
    return bool(set(principal.role_codes) & {ROLE_ADMIN, ROLE_AUDITOR})


def _approvable_actions(principal: AdminPrincipal) -> tuple[str, ...]:
    """当前岗位**有审批资格**的动作键集合（下推到 SQL）。"""
    return tuple(
        key
        for key, spec in ACTIONS.items()
        if principal.has_any_role(spec.approve_roles)
    )


# ---------------------------------------------------------------------------
# 参数校验（MG-09 POST）
# ---------------------------------------------------------------------------


#: `31` §20.2 注册的退款对账结论。**不是** succeeded/failed：
#: ``confirmed`` = 已证退款；``not_sent`` = 已证未转账；``unknown`` = 不知道，
#: 保冻结不重付。未注册值一律拒——把 unknown 写成 failed 会释放冻结。
_RECONCILE_OUTCOMES = frozenset({"confirmed", "unknown", "not_sent"})
#: ``confirmed`` 另需的银行证据；``not_sent`` 需 ``evidence_ref``/``evidence_hash``。
_RECONCILE_EVIDENCE = (
    "merchant_ref",
    "external_transaction_id",
    "amount",
    "currency",
    "occurred_at",
    "evidence_ref",
    "evidence_hash",
)
#: `31:750` / `25:268-270` 注册的收款分类：matched 入点，unmatched 不进点。
_RECEIPT_CLASSIFICATIONS = frozenset({"matched", "unmatched"})
#: `31:702` 注册的模型可见性目标状态，**只有这三个值**。
#: 错值不是「显示小问题」：`active` 与 `disabled` 决定模型能不能被看见，
#: 认下第四个值就等于让「上线/下线」由一个没人定义的字符串决定。
#: （取值之间的**合法转换**由 owner 按能力证据判，这里只管值域。）
_MODEL_STATUSES = frozenset({"active", "disabled", "retired"})
#: `31:687` 只规定 ``reason_code`` 是「注册安全码 ≤64 ASCII」，
#: **全仓没有注册值清单**。所以这里只校验格式，**不校验值域**：
#: 在实现里发明一份枚举，等于把私货当契约，比不校验更糟。
_REASON_CODE_MAX = 64
#: 可阻断键 = 已注册的 console 变更动作键（`ACTIONS`，21 项）。
#: 契约只写「按注册」（`25:226`），没有单独的可阻断键清单；单列成常量是
#: 为了让将来契约补一份跨域清单时只改这一处。
_BLOCKABLE_ACTIONS: frozenset[str] = frozenset(ACTIONS)


def _validate_parameters(spec: ActionSpec, provided: dict[str, Any]) -> None:
    """白名单校验：未列字段一律 422（`31` §18.4）。

    值域闸门也在这里：``_validate_*`` 各管一个「错了不会抛异常、只会静静
    越权/静静生效」的参数。漏一个，审批人看到的就是一句没人定义的结论，
    而钱、岗位、模型可见性都跟着它走。
    """
    unknown = set(provided) - set(spec.parameters)
    if unknown:
        raise ValidationError(
            message=f"动作 {spec.action_key} 不接受参数 {sorted(unknown)}",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    missing = sorted(set(spec.required_parameters) - set(provided))
    if missing:
        raise ValidationError(
            message=f"动作 {spec.action_key} 缺少必需参数 {missing}",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    if spec.action_key == "payment.reconcile_refund":
        _validate_reconcile_outcome(provided)
    elif spec.action_key == "payment.confirm_receipt":
        _validate_receipt_classification(provided)
    elif spec.action_key == "model_visibility.request_change":
        _validate_model_status(provided)
    elif spec.action_key == "safety.pause_new_actions":
        _validate_blocked_actions(provided)
    # 这两个参数跨动作出现，按「有没有传」校验，不按动作分支
    if "role_codes" in provided:
        _validate_role_codes(provided)
    if "reason_code" in provided:
        _validate_reason_code_format(provided)


def _validate_role_codes(provided: dict[str, Any]) -> None:
    """``operator.bind``/``operator.set_roles`` 的岗位集合（`31:699/700`）。

    契约原文「四岗位非空去重集合」。这里必须自己校验：登录侧
    （``admin_session_service``）只校验**当前会话**的岗位，管不到一份
    **待审批的申请**。漏这道，``platform_root`` 这种自造岗位会原样进
    ``request_hash``——审批人看到的就是一条提权申请，而它长得和正常的一样。
    """
    role_codes = provided.get("role_codes")
    if not isinstance(role_codes, (list, tuple)) or not role_codes:
        raise ValidationError(
            message="role_codes 必须是非空的岗位数组",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    codes = [str(code) for code in role_codes]
    unknown = sorted(set(codes) - PLATFORM_ROLES)
    if unknown:
        raise ValidationError(
            message=f"role_codes 含未注册岗位 {unknown}，只接受 {sorted(PLATFORM_ROLES)}",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    if len(set(codes)) != len(codes):
        raise ValidationError(
            message="role_codes 不允许重复（契约要求去重集合）",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )


def _validate_model_status(provided: dict[str, Any]) -> None:
    """``model_visibility.request_change`` 的 ``requested_status``（`31:702`）。

    ``active/disabled/retired`` 三值，少一个都不认。转换是否合法留给 owner，
    但**目标状态本身**没有第四个值。
    """
    requested = provided.get("requested_status")
    if requested not in _MODEL_STATUSES:
        raise ValidationError(
            message=(
                "model_visibility.request_change 的 requested_status 只接受 "
                f"{sorted(_MODEL_STATUSES)}"
            ),
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )


def _validate_blocked_actions(provided: dict[str, Any]) -> None:
    """``safety.pause_new_actions`` 的阻断集合（`31:708`）。

    ``blocked_actions`` 只认**已注册动作键**：写得进一个不存在的键，
    安全暂停就会「看起来拦住了某个东西」而实际什么都没拦。
    ``pause_new_work``/``pause_new_external_effects`` 契约写明「若提供只能
    ``true``」——传 ``false`` 是把「不暂停」伪装成一条暂停记录。

    还要拦**空暂停**：契约要求「至少一个 true 或非空新增阻断」。少了这一句，
    ``{expected_revision, reason_code}`` 就能提交一份什么都不暂停的暂停申请，
    走完双人审批、落一条审计事件——**审计上看起来平台被保护了，实际没有**。
    """
    for flag in ("pause_new_work", "pause_new_external_effects"):
        if flag in provided and provided[flag] is not True:
            raise ValidationError(
                message=f"{flag} 若提供只能为 true（暂停不能声明为 false）",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
    blocked: list[str] = []
    if "blocked_actions" in provided:
        raw = provided.get("blocked_actions")
        if not isinstance(raw, (list, tuple)) or not raw:
            raise ValidationError(
                message="blocked_actions 必须是非空的动作键数组",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
        keys = [str(key) for key in raw]
        unknown = sorted(set(keys) - _BLOCKABLE_ACTIONS)
        if unknown:
            raise ValidationError(
                message=f"blocked_actions 含未注册动作键 {unknown}",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
        blocked = keys
    if not blocked and not any(
        provided.get(flag) is True
        for flag in ("pause_new_work", "pause_new_external_effects")
    ):
        raise ValidationError(
            message=(
                "safety.pause_new_actions 必须真的暂停点东西："
                "pause_new_work/pause_new_external_effects 至少一个 true，"
                "或给出非空的 blocked_actions"
            ),
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )


def _validate_reason_code_format(provided: dict[str, Any]) -> None:
    """``reason_code`` 只校验**格式**，不校验值域（`31:687`）。

    契约只说「注册安全码 ≤64 ASCII」，而注册清单在 docs 与代码里都不存在。
    所以这里只挡两种会真的出事的情况：**空码**（审批人看不到动机）与
    **非 ASCII**（UTF-8 里的同形字/控制字符能伪装成另一个码）。
    加一份自造枚举是发明契约，比不校验更糟——留给契约补清单。
    """
    reason_code = provided.get("reason_code")
    if not isinstance(reason_code, str) or not reason_code:
        raise ValidationError(
            message="reason_code 必须是非空字符串",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    if len(reason_code) > _REASON_CODE_MAX:
        raise ValidationError(
            message=f"reason_code 不得超过 {_REASON_CODE_MAX} 字符",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    if not all(0x20 <= ord(ch) <= 0x7E for ch in reason_code):
        raise ValidationError(
            message="reason_code 只接受可打印 ASCII（注册安全码）",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )


def _validate_receipt_classification(provided: dict[str, Any]) -> None:
    """``payment.confirm_receipt`` 的 ``classification``（`31:750`、`25:268-270`）。

    注册值只有 ``matched``/``unmatched``：前者同 UoW 入点，后者记
    ``unmatched_receipt`` 差异款、订单转人工复核、**不入点**。
    认下第三个值，就等于让「这笔记不记点」由一个没人定义的字符串决定。
    """
    classification = provided.get("classification")
    if classification not in _RECEIPT_CLASSIFICATIONS:
        raise ValidationError(
            message=(
                "payment.confirm_receipt 的 classification 只接受 "
                f"{sorted(_RECEIPT_CLASSIFICATIONS)}"
            ),
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )


def _validate_reconcile_outcome(provided: dict[str, Any]) -> None:
    """``payment.reconcile_refund`` 的判别参数（`31` §20.2）。

    缺这一道，未注册的 ``outcome`` 会原样进 ``request_hash`` 与审批回执——
    审批人看到的是一句没人定义的结论，而冻结的钱还要不要放，取决于它。
    """
    outcome = provided.get("outcome")
    if outcome not in _RECONCILE_OUTCOMES:
        raise ValidationError(
            message=(
                "payment.reconcile_refund 的 outcome 只接受 "
                f"{sorted(_RECONCILE_OUTCOMES)}"
            ),
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    if outcome == "confirmed":
        need = _RECONCILE_EVIDENCE
    elif outcome == "not_sent":
        need = ("evidence_ref", "evidence_hash")
    else:  # unknown：只允许原意图安全说明码，不凭它释放冻结
        return
    missing = [k for k in need if not provided.get(k)]
    if missing:
        raise ValidationError(
            message=(
                f"payment.reconcile_refund outcome={outcome} 缺少证据 {missing}"
            ),
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )


def _validate_target(
    spec: ActionSpec, target: OperationCreateTarget
) -> None:
    """目标类型/ID 规则（`31` §18.4）。

    - ``resource_type`` 必须在注册集合内且与动作一致
    - 新建动作**必须省略** ``resource_id``（服务端生成，避免重放时
      意向 hash 每次不同）
    - 租户对象必须带可信 ``tenant_id``，例外见下方注释（平台级对象、
      ``tenant.create``、``scope=platform`` 的配置）
    """
    if target.resource_type not in TARGET_RESOURCE_TYPES:
        raise ValidationError(
            message=f"未知 target.resource_type {target.resource_type}",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    if target.resource_type != spec.resource_type:
        raise ValidationError(
            message=(
                f"动作 {spec.action_key} 的目标类型必须是 "
                f"{spec.resource_type}"
            ),
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    if spec.creates_resource:
        if target.resource_id:
            raise ValidationError(
                message=f"{spec.action_key} 是新建动作，resource_id 必须省略",
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
    elif not target.resource_id:
        raise ValidationError(
            message=f"{spec.action_key} 需要已有对象的 resource_id",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    # 配置挂在「哪一层」由 ``target.scope`` 决定，不是由动作决定：
    # - ``scope=platform`` 的平台配置**没有租户可填**（``028``
    #   ``account.site_profile`` 只有 platform 一个作用域），要它带
    #   ``tenant_id`` 等于让这类配置永远发不出去（必 422）；
    # - ``scope=tenant`` 的配置仍然必须带可信 ``tenant_id``，
    #   否则「拿 A 租户的 ID 发 B 租户的配置」就没人拦——保护不能一起丢。
    # 所以配置**按 scope 条件豁免**，而不是整个 resource_type 豁免。
    target_scope = (target.scope or "").strip()
    if spec.resource_type == "configuration" and target.config_key:
        cfg = CONFIG_CATALOG.get(target.config_key)
        if cfg is not None and target_scope and target_scope not in cfg.scope_kinds:
            # 别让平台配置被按租户作用域发布（反向也不行）
            raise ValidationError(
                message=(
                    f"{target.config_key} 不支持 scope={target_scope}，"
                    f"可选 {sorted(cfg.scope_kinds)}"
                ),
                reason=ReasonCode.VALIDATION_FAILED,
                http_status=422,
            )
    # 可信目标租户的例外只有三类：
    # - platform_operator / business_policy：平台级对象，本就不挂在租户下；
    # - tenant.create：被创建的租户此刻还不存在，`31` §18.4 写明
    #   「tenant.create 新建 ID 服务端生成、重放从原回执取」，
    #   若要求客户端先填 tenant_id，等于让它自造一个 ID 再交给服务端，
    #   既与契约冲突，也会让重放/审批绑定错对象；
    # - configuration 且 ``scope=platform``：平台作用域的配置同上无租户可填。
    tenant_exempt = (
        spec.resource_type in {"platform_operator", "business_policy"}
        or (spec.creates_resource and spec.resource_type == "tenant")
        or (spec.resource_type == "configuration" and target_scope == "platform")
    )
    if not tenant_exempt and not target.tenant_id:
        raise ValidationError(
            message="租户对象必须带可信 target.tenant_id",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )


def _owner_service(spec: ActionSpec) -> str:
    """目标 owner 由动作固定推导（`31` §18.4「不接受 target_service」）。"""
    if spec.resource_type == "model_version":
        return "ai"
    return "account"



async def _reject_blocked_config_publish(
    db: Any, body: OperationCreateRequest
) -> None:
    """``config.publish``/``config.revert`` 的 blocked 闸门（UE-auth-oidc-07）。

    跨域 owner 的配置（如 ``ai.prompt_bindings`` / ``asset.upload_policy``）
    实际消费方影响无法在本域算出——MG-17 预览会标 ``blocked=true``。若受理
    不重算，审批人批的就是一个「影响未知」的变更。这里按同一纯函数重算，
    与 ``policy.activate`` 同口径拒绝（复用 ``POLICY_MISSING``，不新增码）。
    """
    from sparkrise.modules.account.api.admin_catalog import config_spec
    from sparkrise.modules.account.api.admin_configurations import (
        evaluate_preview_impacts,
    )

    cfg_key = str(body.target.config_key or "")
    spec = config_spec(cfg_key)
    impacts, blocked, reason = evaluate_preview_impacts(
        spec,
        binding_revision=None,
        expected_binding_revision=body.parameters.get("expected_binding_revision"),
        active_policy_version=None,
    )
    if not blocked:
        return
    detail = next(
        (i.detail for i in impacts if i.status == "unknown" and i.detail), ""
    )
    raise ConflictError(
        message=(
            f"配置 {cfg_key} 的预检影响未确认（{reason}），不能发起审批；"
            f"{detail or '需先由该 owner 适配器给出依赖/影响'}"
        ),
        reason=ReasonCode.POLICY_MISSING,
    )


async def _reject_blocked_activation(db: Any, body: OperationCreateRequest) -> None:
    """**blocked 闸门**（受理阶段就挡，不等执行）。

    `31` §18.4 原文「未知高风险影响不可填 0 后通过」。MG-17 算出
    ``blocked=true``（如 ``FINANCE_*`` / ``OWNER_IMPACT_UNKNOWN``），但 MG-09
    原先照样受理 → 审批 → 直到执行才发现不该放行。**那是安全漏洞**：
    审批人会以为自己批的是一个「已确认影响」的变更。

    覆盖两类经 MG-17 预览的动作（其余动作不要求 preview_token，不适用）：
    - ``policy.activate``：策略激活（本域 business_policy，价格影响）
    - ``config.publish`` / ``config.revert``：配置发布/回滚

    都按同一套纯函数重算影响（不依赖预览时的内存状态），blocked 即拒。
    `policy.activate` 的执行器里还有第二道同样的闸（纵深防御）。
    """
    if body.action_key in ("config.publish", "config.revert"):
        await _reject_blocked_config_publish(db, body)
        return
    if body.action_key != "policy.activate":
        return
    from sparkrise.modules.account.api.admin_catalog import CONFIG_CATALOG
    from sparkrise.modules.account.api.admin_configurations import (
        evaluate_preview_impacts,
        policy_cost_diff,
    )
    from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
        BusinessPolicyRepository,
    )

    repo = BusinessPolicyRepository()
    row = await repo.get_version(db, policy_id=str(body.target.resource_id or ""))
    if row is None:
        raise NotFoundError(message="策略版本不存在")
    policy_key = str(row["policy_key"])
    candidates = [
        spec
        for spec in CONFIG_CATALOG.values()
        if spec.object_kind == "business_policy"
        and spec.config_key.split(".", 1)[1] == policy_key
    ]
    if len(candidates) != 1:
        raise ValidationError(
            message=f"policy_key={policy_key} 在配置目录里不唯一或未注册",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    active = await repo.get_active(db, policy_key=policy_key, tenant_id=None)
    impacts, blocked, blocked_reason = evaluate_preview_impacts(
        candidates[0],
        binding_revision=None,
        expected_binding_revision=None,
        active_policy_version=int(active["version_no"]) if active else None,
        policy_cost_changes=policy_cost_diff(
            active["policy_body"] if active else None, row["policy_body"]
        ),
        inflight_consumers=None,
    )
    if blocked:
        # message 里带上**具体哪一项未知、缺什么**：只说「未核实」等于让人
        # 自己猜该去补什么证据，最后就会变成「绕过闸门」的动机。
        detail = next(
            (i.detail for i in impacts if i.status == "unknown" and i.detail), ""
        )
        raise ConflictError(
            message=(
                f"该变更的预检影响未确认（{blocked_reason}），不能发起审批；"
                f"{detail}" if detail else
                f"该变更的预检影响未确认（{blocked_reason}），不能发起审批；"
                "需先补齐可核实证据"
            ),
            reason=ReasonCode.POLICY_MISSING,
        )


# ---------------------------------------------------------------------------
# MG-09 GET /operations
# ---------------------------------------------------------------------------


@router.get("/operations", response_model=Page[OperationView])
async def list_operations(
    request: Request,
    principal: AdminPrincipal = Depends(current_operator),
    view: str = Query(default="mine"),
    status: str | None = Query(default=None, max_length=24),
    action_key: str | None = Query(default=None, max_length=96),
    target_tenant_id: str | None = Query(default=None, max_length=150),
    sort: str = Query(default="created_at_desc"),
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=512),
) -> Page[OperationView]:
    """``MG-09`` GET：注册过滤 + 行级可见范围（`31` §18.1）。

    ``view=approvable`` 只返回「待审批 + 当前岗位有审批资格 + 非本人 +
    未过期」；这个范围**下推到 SQL**，不能取一页再删行。
    """
    principal.require(CAP_OPERATION)
    if sort not in ALLOWED_SORTS:
        raise ValidationError(
            message="只支持 created_at_desc 排序",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    if view not in ALLOWED_VIEWS:
        raise ValidationError(
            message=f"未知 view {view}", reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    if action_key and action_key not in ACTIONS:
        raise ValidationError(
            message=f"未注册的动作 {action_key}",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )

    filters = filter_fingerprint(
        "operations", principal.operator_id, view, status, action_key,
        target_tenant_id,
    )
    after = decode_cursor(cursor, filters=filters)

    async with db_session_factory(request) as db:
        rows = await q.page_operations(
            db,
            limit=limit,
            after=after,
            view=view,
            operator_id=principal.operator_id,
            role_actions=_approvable_actions(principal),
            status=status,
            action_key=action_key,
            target_tenant_id=target_tenant_id,
        )

    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = None
    if has_more and page:
        last = page[-1]
        next_cursor = encode_cursor(
            last["created_at"], last["operation_id"], filters=filters
        )
    return Page[OperationView](
        items=[_view(r, principal, with_preview=False) for r in page],
        next_cursor=next_cursor,
    )


# ---------------------------------------------------------------------------
# MG-09 POST /operations
# ---------------------------------------------------------------------------


@router.post("/operations", response_model=OperationView, status_code=201)
async def create_operation(
    body: OperationCreateRequest,
    request: Request,
    principal: AdminPrincipal = Depends(current_operator),
    idem: str = Depends(idempotency_key),
    _csrf: None = Depends(require_admin_csrf),
) -> OperationView:
    """``MG-09`` POST：发起受审运维操作。

    服务端决定的三件事，客户端**无法**影响（`31` §18.1）：

    - ``approval_required``（由动作目录推导，不接受 body 传 false）
    - ``expires_at``（30 分钟，或更早的必需证明期限）
    - ``request_hash``（服务端按规范意图计算，不接受自报）
    """
    principal.require(CAP_OPERATION)
    spec = action_spec(body.action_key)

    if not principal.has_any_role(spec.apply_roles):
        raise ForbiddenError(
            message=f"当前岗位不能申请 {spec.action_key}",
            reason=ReasonCode.AUTH_SCOPE_MISSING,
        )
    if spec.finance:
        # 财务动作只 F 发起（27 §14.2），且必须有财务域读取资格
        principal.require(CAP_LEDGER)
    check_mfa_fresh(principal, action=spec.action_key)

    _validate_target(spec, body.target)
    _validate_parameters(spec, body.parameters)

    target_dict = body.target.model_dump(exclude_none=True)
    request_body: dict[str, Any] = {
        "action_key": spec.action_key,
        "target": target_dict,
        "parameters": body.parameters,
    }
    if body.supersedes_operation_id:
        # 只作受审追溯元数据，**不复用旧 command/批准**（31 §18.1）
        request_body["supersedes_operation_id"] = body.supersedes_operation_id

    command_id = "cmd_" + secrets.token_hex(12)
    auth_ctx = {
        "schema_version": "admin-auth.v1",
        "requester": {
            "operator_id": principal.operator_id,
            "role_codes": list(principal.role_codes),
            "permission_version": str(principal.permission_version),
            "auth_time": principal.auth_time.astimezone(UTC).isoformat(),
            "acr": principal.acr,
            "amr": list(principal.amr),
        },
        "mfa_within_seconds": 300,
    }

    async with db_session_factory(request) as db:
        # blocked 闸门：受理前就挡（预检说「影响未知」时不许进审批流）
        await _reject_blocked_activation(db, body)
        repo = AdminOperationRepository()
        result = await repo.request(
            db,
            action_key=spec.action_key,
            target_service=_owner_service(spec),
            target_resource_type=spec.resource_type,
            requester_operator_id=principal.operator_id,
            request_body=request_body,
            idempotency_key=idem,
            command_id=command_id,
            authentication_context=auth_ctx,
            ttl_seconds=OPERATION_TTL_SECONDS,
            target_tenant_id=body.target.tenant_id,
            target_resource_id=body.target.resource_id,
            approval_required=spec.approval_required,
        )
        op_id = str(result["operation_id"])
        if not result.get("created", True):
            # 同键异 hash 必须 409（E0010）：不能把另一份意图当重放
            existing = await q.fetch_operation(db, operation_id=op_id)
            if existing is None:
                raise NotFoundError(message="操作不存在")
            if canonical_hash(
                json_dict(
                    existing.get("request_body"),
                    column="account_admin_operation.request_body",
                )
            ) != canonical_hash(request_body):
                raise ConflictError(
                    message="同一 Idempotency-Key 提交了不同参数",
                    reason=ReasonCode.IDEMPOTENCY_KEY_HASH_MISMATCH,
                )
        await db.commit()
        row = await q.fetch_operation(db, operation_id=op_id)

    if row is None:  # pragma: no cover - 刚写入即读不到属真实故障
        raise NotFoundError(message="操作不存在")
    return _view(row, principal, with_preview=True, spec=spec)


# ---------------------------------------------------------------------------
# MG-10 GET /operations/{id}
# ---------------------------------------------------------------------------


@router.get("/operations/{operation_id}", response_model=OperationView)
async def get_operation(
    operation_id: str,
    request: Request,
    principal: AdminPrincipal = Depends(current_operator),
) -> OperationView:
    """``MG-10``：真实状态/结果。**不把已批准当已完成**。"""
    principal.require(CAP_OPERATION)
    async with db_session_factory(request) as db:
        row = await q.fetch_operation(db, operation_id=operation_id)
    if row is None or not _can_see(row, principal):
        # 不可见与不存在同样 404，不泄露他人操作的存在性
        raise NotFoundError(message="操作不存在")
    return _view(row, principal, with_preview=True)


# ---------------------------------------------------------------------------
# MG-11 POST /operations/{id}/approvals
# ---------------------------------------------------------------------------


@router.post("/operations/{operation_id}/approvals", response_model=OperationView)
async def decide_approval(
    operation_id: str,
    body: ApprovalRequest,
    request: Request,
    principal: AdminPrincipal = Depends(current_operator),
    _csrf: None = Depends(require_admin_csrf),
) -> OperationView:
    """``MG-11``：审批（approve/reject）。

    校验顺序刻意如此——先判「是不是自己」，再判 hash，再判 MFA：
    自审是**最严重的越权**，应该先被最明确地拒掉，
    而不是混在「状态冲突」里。
    """
    principal.require(CAP_OPERATION)
    if body.decision not in ("approve", "reject"):
        raise ValidationError(
            message="decision 只能是 approve 或 reject",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    if body.decision == "reject" and not body.reason:
        raise ValidationError(
            message="拒绝必须给注册安全原因码",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )

    async with db_session_factory(request) as db:
        row = await q.fetch_operation(db, operation_id=operation_id)
        if row is None:
            raise NotFoundError(message="操作不存在")

        spec = ACTIONS.get(str(row["action_key"]))
        if spec is None:
            raise ValidationError(
                message="操作引用了未注册的动作", reason=ReasonCode.VALIDATION_FAILED
            )
        if not principal.has_any_role(spec.approve_roles):
            raise ForbiddenError(
                message=f"当前岗位不能审批 {spec.action_key}",
                reason=ReasonCode.AUTH_SCOPE_MISSING,
            )
        if normalize_status(row.get("status")) != "pending_approval":
            raise ConflictError(
                message="操作不是待审批状态",
                reason=ReasonCode.REVISION_CONFLICT,
            )
        if is_expired(row):
            raise ConflictError(
                message="操作已过期，需重新申请",
                reason=ReasonCode.REVISION_CONFLICT,
            )

        # 1. 不能自审（职责分离）
        check_not_self_approval(row, principal)
        # 2. 批准同一参数 hash（防「批准 A 执行 B」）
        check_approval_hash(row, body.request_hash)
        # 3. 新鲜 MFA（**审批人**超窗给 APPROVER_REAUTH_REQUIRED，31 §18.2）
        check_mfa_fresh(
            principal,
            action=spec.action_key,
            reason=ReasonCode.APPROVER_REAUTH_REQUIRED,
        )

        revision = (
            int(body.expected_revision)
            if body.expected_revision
            else int(row["revision"])
        )
        repo = AdminOperationRepository()
        if body.decision == "approve":
            await repo.approve(
                db,
                operation_id=operation_id,
                approver_operator_id=principal.operator_id,
                expected_revision=revision,
            )
        else:
            await repo.reject(
                db,
                operation_id=operation_id,
                approver_operator_id=principal.operator_id,
                expected_revision=revision,
                error_code=body.reason,
            )
        await db.commit()
        updated = await q.fetch_operation(db, operation_id=operation_id)

    if updated is None:  # pragma: no cover
        raise NotFoundError(message="操作不存在")
    return _view(updated, principal, with_preview=True)


# ---------------------------------------------------------------------------
# MG-12 POST /operations/{id}/execution-requests
# ---------------------------------------------------------------------------


@router.post(
    "/operations/{operation_id}/execution-requests",
    response_model=OperationView,
)
async def request_execution(
    operation_id: str,
    request: Request,
    principal: AdminPrincipal = Depends(current_operator),
    _csrf: None = Depends(require_admin_csrf),
) -> OperationView:
    """``MG-12``：人工执行请求。

    **再核验四件事**（`03` §9.1「再核验双方权限/认证/过期」）：

    1. 申请人是原申请人（人工执行限原申请人）
    2. 申请人当前仍有该动作申请权限（期间可能被撤）
    3. 双方 MFA 都在 5 分钟内
    4. 操作未过期、状态为 ``approved``

    核验通过后仍需 owner 适配器才产生副作用。当前**未注册任何 owner
    执行适配器**，所以返回 503 且**保持 ``approved``**——不能写
    ``executed`` 把「已批准」伪装成「已完成」。
    """
    principal.require(CAP_OPERATION)
    async with db_session_factory(request) as db:
        row = await q.fetch_operation(db, operation_id=operation_id)
        if row is not None and is_expired(row):
            # `UE-op-exec-01`：**先把状态推进到 expired 再报错**。
            # 只做读时判断（原先那样）会让过期的 approved 永远停在 approved，
            # `RuntimeSummary.operations_by_status` 长期虚高，
            # 运维看到「一堆待处理」实际全是过期垃圾。
            await AdminOperationRepository().expire_stale(db)
            await db.commit()
            raise ConflictError(
                message="操作已过期，需重新申请",
                reason=ReasonCode.REVISION_CONFLICT,
            )

    if row is None:
        raise NotFoundError(message="操作不存在")
    spec = ACTIONS.get(str(row["action_key"]))
    if spec is None:
        raise ValidationError(
            message="操作引用了未注册的动作", reason=ReasonCode.VALIDATION_FAILED
        )
    if str(row["requester_operator_id"]) != principal.operator_id:
        raise ForbiddenError(
            message="人工执行只能由原申请人发起",
            reason=ReasonCode.AUTH_SCOPE_MISSING,
        )
    if not principal.has_any_role(spec.apply_roles):
        # 期间岗位被撤：已批准的操作不再可执行，要求重新申请
        raise ForbiddenError(
            message="申请岗位已变更，请重新申请",
            reason=ReasonCode.AUTH_SCOPE_MISSING,
        )
    status = normalize_status(row.get("status"))
    if status == "executing":
        # 已在进行中：**不是过期**，不能标 expired（那会把「正在跑」说成「过期」）
        raise ConflictError(
            message="操作正在执行中，请勿重复发起",
            reason=ReasonCode.REVISION_CONFLICT,
        )
    if status != "approved":
        raise ConflictError(
            message=f"操作状态 {status} 不允许执行",
            reason=ReasonCode.REVISION_CONFLICT,
        )
    check_mfa_fresh(principal, action=spec.action_key)

    # ---- 真正执行：只有注册了 owner 执行适配器的动作才会走到这里 ----
    from sparkrise.modules.account.application.operation_executors import (
        ExecutionRequest,
        executor_for,
    )

    executor = executor_for(spec.action_key)
    if executor is None:
        # 未注册执行器：**保持 approved**，不写 executed 假装成功
        raise DependencyUnavailableError(
            message=(
                f"{spec.action_key} 的 owner 执行适配器未接线：操作保持 approved，"
                "未产生任何副作用；接线后按原 command_id 幂等执行"
            ),
            reason=ReasonCode.NOT_IMPLEMENTED,
        )

    state = getattr(request.app.state, "sr", None)
    engine = getattr(state, "engine", None)
    if engine is None:
        raise DependencyUnavailableError(
            message="数据库未就绪", reason=ReasonCode.DEPENDENCY_TIMEOUT
        )

    # 执行器自己管事务：account 侧一个 UoW，asset 侧另一个 UoW
    # （`25` §20.2「多个owner不是一个事务」）。
    try:
        outcome = await executor(
            ExecutionRequest(
                action_key=spec.action_key,
                body=json_dict(
                    row.get("request_body"),
                    column="account_admin_operation.request_body",
                ),
                engine=engine,
                operator_id=principal.operator_id,
                trace_id=getattr(request.state, "trace_id", None),
            )
        )
    except AppError as exc:
        # 执行失败必须落 failed，否则操作永停 approved、状态与真实结果长期不符。
        # 落库异常不得掩盖原始执行异常，故单独 UoW 且失败仅记录、原异常仍上抛。
        try:
            async with db_session_factory(request) as db:
                await AdminOperationRepository().mark_executed(
                    db,
                    operation_id=operation_id,
                    expected_revision=int(row["revision"]),
                    ok=False,
                    error_code=exc.code.value,
                )
                await db.commit()
        except Exception:  # noqa: BLE001 - 落库失败不能吞掉原始执行异常
            pass
        raise

    # 两步都成功后才写 executed（先写 executed 再补库，会在失败时留下假回执）
    async with db_session_factory(request) as db:
        await AdminOperationRepository().mark_executed(
            db,
            operation_id=operation_id,
            expected_revision=int(row["revision"]),
            result_summary=outcome.summary,
        )
        await db.commit()
        updated = await q.fetch_operation(db, operation_id=operation_id)

    if updated is None:  # pragma: no cover - 刚写成功即读不到属真实故障
        raise NotFoundError(message="操作不存在")
    return _view(updated, principal, with_preview=True, spec=spec)


__all__ = [
    "ApprovalRequest",
    "OperationCreateRequest",
    "OperationView",
    "Page",
    "router",
]
