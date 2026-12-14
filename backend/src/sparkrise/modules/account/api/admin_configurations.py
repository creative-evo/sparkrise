"""console realm：配置目录与受控变更（MG-14 ~ MG-18）。

依据 `28` §5/§8、`27` §14.5、`31` §18.4 末段。

## 这一族最容易做错的三件事

1. **不是「万能 JSON 编辑器」**：每个 key 有 ``object_kind``，能不能
   draft/seal/binding 由目录决定（`27` §14.5）。``005/006`` 没有 MG-16，
   ``business_policy`` 没有 sealed 状态——这两条错了会让「保存成功」变成
   假象。
2. **预览不能把未知影响填 0**（MG-17）：算不出影响时标 ``unknown`` 并
   阻断。把未知当「无影响」是这套系统里第二贵的 bug（第一是「批准当完成」）。
3. **不建跨域原子假象**（MG-18）：本接口只给本域版本历史 + owner 回执；
   真正的发布/回退仍是 MG-09/11/12，不能在读接口里假装一次跨域事务。

## 为什么非 account 自有的 key 返回 503

`27` §14.5：``004`` 归 ai、``006`` 归 asset、``009~026`` 归各 owner 的
``configuration_version/binding``。**跨模块直写别人的表是硬禁止**
（`AGENTS.md` 边界）。所以这些 key 在目录里可见（``wired=false``），
但读取/写入明确 503，而不是返回空数据冒充「没有配置」。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict

from sparkrise.common.contracts.errors import (
    ConflictError,
    DependencyUnavailableError,
    ForbiddenError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.modules.account.api.admin_catalog import (
    CAP_CONFIGURATION,
    CONFIG_CATALOG,
    OPERATION_TTL_SECONDS,
    PREVIEW_TTL_SECONDS,
    ROLE_ADMIN,
    ROLE_FINANCE,
    ConfigKeySpec,
    action_spec,
    config_spec,
    draft_action_for,
)
from sparkrise.modules.account.api.admin_deps import (
    AdminPrincipal,
    Page,
    check_mfa_fresh,
    current_operator,
    db_session_factory,
    decode_cursor,
    encode_cursor,
    filter_fingerprint,
    idempotency_key,
    require_admin_csrf,
)
from sparkrise.modules.account.infrastructure.persistence import admin_queries as q
from sparkrise.modules.account.infrastructure.persistence.billing_repositories import (
    AdminOperationRepository,
    BusinessPolicyRepository,
)

router = APIRouter(prefix="/admin-api/v1", tags=["account-admin"])

#: 通用配置文档 schema 版本（JS-20 受限结构化配置）
CONFIG_SCHEMA_VERSION = "cfg-document.v1"

#: business_policy 的 schema 版本（原生策略文档）
POLICY_SCHEMA_VERSION = "policy-document.v1"


# ---------------------------------------------------------------------------
# DTO
# ---------------------------------------------------------------------------


class ApprovalRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    apply_roles: list[str]
    approve_roles: list[str]
    dual_control: bool


class ConfigurationCatalog(BaseModel):
    """``MG-14``：``Page<ConfigurationCatalog>``。

    只返回**有权**注册 key 的元数据：key/owner/object_kind/允许 scope/
    字段白名单/审批/生效方式。**不是任意接口代理**（`03` §9.1）。
    """

    model_config = ConfigDict(extra="forbid")

    cfg_id: str
    config_key: str
    owner_code: str
    object_kind: str
    scope_kinds: list[str]
    draft_actions: list[str]
    fields: list[str]
    schema_version: str
    approval: ApprovalRule
    effect_mode: str
    phase: str
    #: adapter 是否已在本仓接线（false = 明确 503，不假空）
    wired: bool
    requires_binding_revision: bool
    finance_projection: bool


class ConfigurationVersionSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version_id: str
    version_no: int
    schema_version: str | None
    status: str
    document_hash: str | None
    sealed_at: str | None
    activated_at: str | None
    created_by_actor_type: str | None
    created_by_actor_id: str | None
    source_operation_id: str | None
    created_at: str
    revision: str


class ConfigurationView(BaseModel):
    """``MG-15``/``MG-16``：配置实体视图。

    ``document`` 按岗位投影：财务字段只有 F/A 能看原值，
    其他岗位只看到 ``document_redacted=true`` + hash（`27` §14.5）。
    """

    model_config = ConfigDict(extra="forbid")

    config_key: str
    owner_code: str
    object_kind: str
    scope_kind: str
    scope_key: str
    binding_revision: str | None
    active_version_id: str | None
    active_version_no: int | None
    version_id: str | None
    version_no: int | None
    status: str | None
    document: dict[str, Any] | None
    document_redacted: bool
    document_hash: str | None
    activated_at: str | None
    operation_id: str | None
    versions: list[ConfigurationVersionSummary]
    next_cursor: str | None = None


class PreviewImpact(BaseModel):
    """单项影响。``status=unknown`` 表示**算不出来**，不是「没影响」。"""

    model_config = ConfigDict(extra="forbid")

    name: str
    status: str
    detail: str


class ConfigurationPreview(BaseModel):
    """``MG-17``：10 分钟预览 / 风险 / 依赖 / 影响。"""

    model_config = ConfigDict(extra="forbid")

    preview_token: str
    config_key: str
    scope_key: str
    risk_level: str
    expires_at: str
    impacts: list[PreviewImpact]
    #: 存在未知影响时为 true——**不能填 0 后通过**
    blocked: bool
    blocked_reason: str | None


class ConfigurationChange(BaseModel):
    """``MG-18``：安全 diff/历史/owner 回执（无正文原文）。"""

    model_config = ConfigDict(extra="forbid")

    version_id: str
    version_no: int
    status: str
    document_hash: str | None
    changed_fields: list[str]
    actor_type: str | None
    actor_id: str | None
    operation_id: str | None
    created_at: str
    note: str


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value else None


def _hex(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    return str(value)


def _can_read_document(spec: ConfigKeySpec, principal: AdminPrincipal) -> bool:
    """财务/成本字段只有 F/A 能看原值（`27` §14.5「Secret 一律不出」）。"""
    if not spec.finance_projection:
        return True
    return bool(set(principal.role_codes) & {ROLE_FINANCE, ROLE_ADMIN})


def _visible_in_catalog(spec: ConfigKeySpec, principal: AdminPrincipal) -> bool:
    """目录可见性：F 只看财务键，非财务岗位不看财务键。"""
    roles = set(principal.role_codes)
    if ROLE_ADMIN in roles:
        return True
    if spec.finance_projection:
        return ROLE_FINANCE in roles
    if roles == {ROLE_FINANCE}:
        return False
    return True


def _resolve_scope(
    *, scope_kind: str, tenant_id: str | None, workspace_id: str | None,
    library_id: str | None,
) -> str:
    """scope → ``scope_key``（与 DDL 生成列一致）。"""
    return q.scope_key_for(
        scope_kind,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        library_id=library_id,
    )


def _require_wired(spec: ConfigKeySpec) -> None:
    if not spec.wired:
        raise DependencyUnavailableError(
            message=(
                f"{spec.config_key} 的 owner（{spec.owner_code}）配置适配器未接线："
                "跨域直写他人表被禁止，请在该 owner 实现后开放"
            ),
            reason=ReasonCode.NOT_IMPLEMENTED,
        )


def _draft_parameter_names(spec: ConfigKeySpec) -> list[str]:
    """MG-14 的 ``fields``：**草稿动作的参数名**，不是 ``document`` 内部字段。

    ## 名字为什么必须是这个（`UE-cfg-04`）

    原名 ``_fields_of`` 会让下一个实现者以为它给的是「``document`` 内部字段白名单」
    ——毕竟 MG-14 的响应字段就叫 ``fields``，而 `28:123`/`26:5672` 要求目录注册
    「字段/控件白名单、默认与合成规则、硬上限」。**它给的完全不是那个东西**：
    它给的是 ``config.create_draft`` / ``edit_draft`` / ``seal_draft`` 的
    ``parameters`` 键（``document``/``expected_revision``/``reason_code``）。

    当时的误读已经发生过一次：前端把它当字段白名单展示。已改为展示
    「草稿参数」并注明「document 内部字段/硬界尚未注册」。

    ## 为什么不直接改契约字段名

    ``fields`` 是 `31:296` 写死的响应字段名，改它要动契约；而按 `26` JS-20 的
    本意，这个位置**将来应该装真正的 document 字段白名单**。所以现在：
    契约字段名不动（``fields``），实现函数改名说清它装的是什么，
    ``document`` 真正的 schema 缺口留在 ``UE-cfg-03``（已按交付边界声明处理）。
    """
    keys: list[str] = []
    for action in spec.draft_actions:
        action_key = draft_action_for(spec, action)
        if not action_key:
            continue
        for name in action_spec(action_key).parameters:
            if name not in keys:
                keys.append(name)
    return keys


def _effect_mode(spec: ConfigKeySpec) -> str:
    if spec.object_kind == "business_policy":
        return "native_policy_activate"
    if spec.object_kind == "configuration":
        return "version_binding_pointer"
    if spec.object_kind == "budget_account":
        return "native_budget_command"
    if spec.object_kind == "model_access_policy":
        return "native_model_access_policy"
    return "native_version_activate"


# ---------------------------------------------------------------------------
# MG-14：configuration catalog
# ---------------------------------------------------------------------------


@router.get("/configuration-catalog", response_model=Page[ConfigurationCatalog])
async def list_configuration_catalog(
    owner_code: str | None = Query(default=None, max_length=32),
    object_kind: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=512),
    principal: AdminPrincipal = Depends(current_operator),
) -> Page[ConfigurationCatalog]:
    """``MG-14``：当前 operator 与目录过滤。

    目录是**静态注册**（`28` §215），游标只是偏移语义的稳定切片：
    按 ``config_key`` 字典序，过滤指纹绑定 owner/kind。
    """
    principal.require(CAP_CONFIGURATION)
    filters = filter_fingerprint(
        "config-catalog", principal.operator_id, owner_code, object_kind
    )
    after = decode_cursor(cursor, filters=filters)

    specs = [
        s
        for s in sorted(CONFIG_CATALOG.values(), key=lambda x: x.config_key)
        if (owner_code is None or s.owner_code == owner_code)
        and (object_kind is None or s.object_kind == object_kind)
        and _visible_in_catalog(s, principal)
    ]

    start = 0
    if after is not None:
        # 游标以 config_key 为位置标记
        start = next(
            (i for i, s in enumerate(specs) if s.config_key > after[1]),
            len(specs),
        )
    window = specs[start : start + limit + 1]
    has_more = len(window) > limit
    window = window[:limit]
    next_cursor = None
    if has_more and window:
        last = window[-1]
        next_cursor = encode_cursor(
            datetime.now(UTC), last.config_key, filters=filters
        )

    return Page[ConfigurationCatalog](
        items=[
            ConfigurationCatalog(
                cfg_id=s.cfg_id,
                config_key=s.config_key,
                owner_code=s.owner_code,
                object_kind=s.object_kind,
                scope_kinds=sorted(s.scope_kinds),
                draft_actions=sorted(s.draft_actions),
                fields=_draft_parameter_names(s),
                schema_version=(
                    POLICY_SCHEMA_VERSION
                    if s.object_kind == "business_policy"
                    else CONFIG_SCHEMA_VERSION
                ),
                approval=ApprovalRule(
                    apply_roles=sorted(s.apply_roles),
                    approve_roles=sorted(s.approve_roles),
                    dual_control=bool(s.approve_roles),
                ),
                effect_mode=_effect_mode(s),
                phase=s.phase,
                wired=s.wired,
                requires_binding_revision=s.requires_binding_revision,
                finance_projection=s.finance_projection,
            )
            for s in window
        ],
        next_cursor=next_cursor,
    )


# ---------------------------------------------------------------------------
# MG-15：单个配置读取
# ---------------------------------------------------------------------------


@router.get("/configurations/{config_key}", response_model=ConfigurationView)
async def get_configuration(
    config_key: str,
    request: Request,
    scope: str = Query(default="platform", max_length=16),
    tenant_id: str | None = Query(default=None, max_length=150),
    workspace_id: str | None = Query(default=None, max_length=150),
    library_id: str | None = Query(default=None, max_length=150),
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=512),
    principal: AdminPrincipal = Depends(current_operator),
) -> ConfigurationView:
    """``MG-15``：按目录 adapter 读取专属实体或通用版本/绑定/有效来源。"""
    principal.require(CAP_CONFIGURATION)
    spec = config_spec(config_key)
    _require_wired(spec)
    if scope not in spec.scope_kinds:
        raise ValidationError(
            message=f"{config_key} 不支持 scope={scope}",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    scope_key = _resolve_scope(
        scope_kind=scope,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        library_id=library_id,
    )
    filters = filter_fingerprint("config", principal.operator_id, config_key, scope_key)
    after = decode_cursor(cursor, filters=filters)
    redact = not _can_read_document(spec, principal)

    async with db_session_factory(request) as db:
        if spec.object_kind == "business_policy":
            active = await q.fetch_active_policy(
                db, policy_key=config_key.split(".", 1)[1], scope_key=scope_key
            )
            rows = await q.page_policy_changes(
                db, policy_key=config_key.split(".", 1)[1],
                scope_key=scope_key, limit=limit, after=after,
            )
            return _policy_view(
                spec, scope, scope_key, active, rows, limit, filters, redact
            )

        binding = await q.fetch_binding(
            db, owner_code=spec.owner_code, config_key=config_key,
            scope_key=scope_key,
        )
        active = None
        if binding and binding.get("active_version_id"):
            active = await q.fetch_version(
                db, config_version_id=binding["active_version_id"]
            )
        rows = await q.page_config_versions(
            db, owner_code=spec.owner_code, config_key=config_key,
            scope_key=scope_key, limit=limit, after=after,
        )

    page = rows[:limit]
    has_more = len(rows) > limit
    next_cursor = None
    if has_more and page:
        last = page[-1]
        next_cursor = encode_cursor(
            last["created_at"], last["config_version_id"], filters=filters
        )
    return ConfigurationView(
        config_key=config_key,
        owner_code=spec.owner_code,
        object_kind=spec.object_kind,
        scope_kind=scope,
        scope_key=scope_key,
        binding_revision=str(binding["revision"]) if binding else None,
        active_version_id=(str(binding["active_version_id"])
                           if binding and binding.get("active_version_id") else None),
        active_version_no=(int(active["version_no"]) if active else None),
        version_id=None,
        version_no=None,
        status=None,
        document=None if redact or not active else active["document"],
        document_redacted=redact,
        document_hash=_hex(active.get("document_hash")) if active else None,
        activated_at=_iso(binding.get("activated_at")) if binding else None,
        operation_id=(binding.get("source_operation_id") if binding else None),
        versions=[_version_summary(r) for r in page],
        next_cursor=next_cursor,
    )


def _policy_view(
    spec: ConfigKeySpec,
    scope: str,
    scope_key: str,
    active: dict | None,
    rows: list[dict],
    limit: int,
    filters: str,
    redact: bool,
) -> ConfigurationView:
    page = rows[:limit]
    next_cursor = None
    if len(rows) > limit and page:
        last = page[-1]
        next_cursor = encode_cursor(
            last["created_at"], last["policy_id"], filters=filters
        )
    return ConfigurationView(
        config_key=spec.config_key,
        owner_code=spec.owner_code,
        object_kind=spec.object_kind,
        scope_kind=scope,
        scope_key=scope_key,
        # business_policy 没有 binding（27 §14.5）
        binding_revision=None,
        active_version_id=(str(active["policy_id"]) if active else None),
        active_version_no=(int(active["version_no"]) if active else None),
        version_id=None,
        version_no=None,
        status="active" if active else None,
        document=(None if redact or not active else active.get("policy_body")),
        document_redacted=redact,
        document_hash=None,
        activated_at=_iso(active.get("activated_at")) if active else None,
        operation_id=None,
        versions=[
            ConfigurationVersionSummary(
                version_id=r["policy_id"],
                version_no=int(r["version_no"]),
                schema_version=r.get("schema_version"),
                status=r["status"],
                document_hash=None,
                sealed_at=None,
                activated_at=_iso(r.get("activated_at")),
                created_by_actor_type=None,
                created_by_actor_id=None,
                source_operation_id=None,
                created_at=_iso(r["created_at"]) or "",
                revision=str(r.get("revision") or 1),
            )
            for r in page
        ],
        next_cursor=next_cursor,
    )


def _version_summary(row: dict) -> ConfigurationVersionSummary:
    return ConfigurationVersionSummary(
        version_id=row["config_version_id"],
        version_no=int(row["version_no"]),
        schema_version=row.get("schema_version"),
        status=row["status"],
        document_hash=None,
        sealed_at=_iso(row.get("sealed_at")),
        activated_at=None,
        created_by_actor_type=row.get("created_by_actor_type"),
        created_by_actor_id=row.get("created_by_actor_id"),
        source_operation_id=row.get("source_operation_id"),
        created_at=_iso(row["created_at"]) or "",
        revision=str(row.get("revision") or 1),
    )


# ---------------------------------------------------------------------------
# MG-16：configuration drafts
# ---------------------------------------------------------------------------


class ConfigurationDraftRequest(BaseModel):
    """``key!``/``scope!``/``action!(create|edit|seal)``/``document?``…"""

    model_config = ConfigDict(extra="forbid")

    key: str
    scope: str
    action: str
    document: dict[str, Any] | None = None
    resource_id: str | None = None
    expected_revision: str | None = None
    tenant_id: str | None = None
    workspace_id: str | None = None
    library_id: str | None = None


@router.post("/configuration-drafts", response_model=ConfigurationView)
async def create_configuration_draft(
    body: ConfigurationDraftRequest,
    request: Request,
    principal: AdminPrincipal = Depends(current_operator),
    idem: str = Depends(idempotency_key),
    _csrf: None = Depends(require_admin_csrf),
) -> ConfigurationView:
    """``MG-16``：记录低风险 admin_operation 并路由 owner 草稿动作。

    `27` §14.5：``001~003`` 的 create/edit 映射
    ``policy.create_draft`` / ``policy.edit_draft``；
    ``business_policy`` 的 ``action=seal`` **必须 422**（没有 sealed 状态）。
    """
    principal.require(CAP_CONFIGURATION)
    spec = config_spec(body.key)
    if body.scope not in spec.scope_kinds:
        raise ValidationError(
            message=f"{body.key} 不支持 scope={body.scope}",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    if not principal.has_any_role(spec.apply_roles):
        raise ForbiddenError(
            message=f"当前岗位不能准备 {body.key}",
            reason=ReasonCode.AUTH_SCOPE_MISSING,
        )
    check_mfa_fresh(principal, action=f"configuration-drafts:{spec.config_key}")
    _require_wired(spec)

    action_key = draft_action_for(spec, body.action)
    if action_key is None:
        # 005/006 没有 MG-16；business_policy 没有 seal——都不能「假装成功」
        raise ValidationError(
            message=f"{body.key} 不支持 action={body.action}",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )

    if body.action in ("create", "edit") and not body.document:
        raise ValidationError(
            message="create/edit 必须提供 document",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    if body.action == "edit" and not body.expected_revision:
        raise ValidationError(
            message="edit 必须提供 expected_revision",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )

    scope_key = _resolve_scope(
        scope_kind=body.scope,
        tenant_id=body.tenant_id,
        workspace_id=body.workspace_id,
        library_id=body.library_id,
    )

    request_body: dict[str, Any] = {
        "action_key": action_key,
        "target": {
            "resource_type": "configuration",
            "config_key": spec.config_key,
            "scope": scope_key,
            **({"tenant_id": body.tenant_id} if body.tenant_id else {}),
            **({"resource_id": body.resource_id} if body.resource_id else {}),
        },
        "parameters": {
            "reason_code": "CONFIG_DRAFT_SAVED",
            **({"document": body.document} if body.document else {}),
            **(
                {"expected_revision": body.expected_revision}
                if body.expected_revision
                else {}
            ),
        },
    }

    async with db_session_factory(request) as db:
        repo = AdminOperationRepository()
        result = await repo.request(
            db,
            action_key=action_key,
            target_service=spec.owner_code,
            target_resource_type="configuration"
            if spec.object_kind == "configuration"
            else "business_policy",
            requester_operator_id=principal.operator_id,
            request_body=request_body,
            idempotency_key=idem,
            command_id="cmd_" + secrets.token_hex(12),
            authentication_context={
                "schema_version": "admin-auth.v1",
                "requester": {
                    "operator_id": principal.operator_id,
                    "role_codes": list(principal.role_codes),
                    "permission_version": str(principal.permission_version),
                    "auth_time": principal.auth_time.astimezone(UTC).isoformat(),
                    "acr": principal.acr,
                    "amr": list(principal.amr),
                },
                "low_risk_draft": True,
            },
            ttl_seconds=OPERATION_TTL_SECONDS,
            target_tenant_id=body.tenant_id,
            target_resource_id=body.resource_id,
            approval_required=False,  # 低风险草稿：目录固定，不接受客户端传
        )
        op_id = str(result["operation_id"])

        if spec.object_kind == "business_policy":
            if body.action == "edit":
                # active/retired 不可原地改（27 §14.2），edit 也是**新草稿**；
                # 先核 expected_revision，防止基于旧版本改出「覆盖别人刚发布」。
                current = await q.fetch_active_policy(
                    db,
                    policy_key=spec.config_key.split(".", 1)[1],
                    scope_key=scope_key,
                )
                if current is None:
                    raise NotFoundError(message="策略不存在，无法编辑")
                if body.expected_revision and int(body.expected_revision) != int(
                    current["revision"]
                ):
                    raise ConflictError(
                        message="策略已被修改，请重新预览后再编辑",
                        reason=ReasonCode.REVISION_CONFLICT,
                    )
            published = await BusinessPolicyRepository().publish(
                db,
                tenant_id=body.tenant_id,
                policy_key=spec.config_key.split(".", 1)[1],
                policy_body=body.document or {},
                schema_version=POLICY_SCHEMA_VERSION,
            )
            version_id = published["policy_id"]
            version_no = int(published["version_no"])
        else:
            from sparkrise.common.ops import ConfigurationRepository

            cfg_repo = ConfigurationRepository("account")
            if body.action == "seal":
                sealed = await q.seal_config_version(
                    db,
                    owner_code=spec.owner_code,
                    config_key=spec.config_key,
                    scope_key=scope_key,
                    expected_revision=int(body.expected_revision or 0),
                    operation_id=op_id,
                )
                version_id = sealed["config_version_id"]
                version_no = int(sealed["version_no"])
            else:
                published = await cfg_repo.publish_version(
                    db,
                    owner_code=spec.owner_code,
                    config_key=spec.config_key,
                    document=body.document or {},
                    schema_version=CONFIG_SCHEMA_VERSION,
                    created_by_actor_type="platform",
                    created_by_actor_id=principal.operator_id,
                    scope_kind=body.scope,
                    tenant_id=body.tenant_id,
                    workspace_id=body.workspace_id,
                    library_id=body.library_id,
                    source_operation_id=op_id,
                )
                version_id = published["config_version_id"]
                version_no = int(published["version_no"])
        await db.commit()

        binding = await q.fetch_binding(
            db, owner_code=spec.owner_code, config_key=spec.config_key,
            scope_key=scope_key,
        )

    return ConfigurationView(
        config_key=spec.config_key,
        owner_code=spec.owner_code,
        object_kind=spec.object_kind,
        scope_kind=body.scope,
        scope_key=scope_key,
        binding_revision=str(binding["revision"]) if binding else None,
        active_version_id=(
            str(binding["active_version_id"])
            if binding and binding.get("active_version_id")
            else None
        ),
        active_version_no=None,
        version_id=version_id,
        version_no=version_no,
        status=(
            "draft" if body.action != "seal" else "sealed"
        ),
        document=None if not _can_read_document(spec, principal) else body.document,
        document_redacted=not _can_read_document(spec, principal),
        document_hash=None,
        activated_at=None,
        operation_id=op_id,
        versions=[],
    )


# ---------------------------------------------------------------------------
# MG-17：configuration previews
# ---------------------------------------------------------------------------


class ConfigurationPreviewRequest(BaseModel):
    """``key!``/``scope!``/``resource_id!``/``expected_revision!``…

    `31` §18.4：generic 必须 ``expected_binding_revision``，native 必须省略；
    ``document`` 只有 005/006 必填。
    """

    model_config = ConfigDict(extra="forbid")

    key: str
    scope: str
    resource_id: str | None = None
    expected_revision: str
    expected_binding_revision: str | None = None
    document: dict[str, Any] | None = None
    tenant_id: str | None = None
    workspace_id: str | None = None
    library_id: str | None = None


@router.post("/configuration-previews", response_model=ConfigurationPreview)
async def create_configuration_preview(
    body: ConfigurationPreviewRequest,
    request: Request,
    principal: AdminPrincipal = Depends(current_operator),
    _csrf: None = Depends(require_admin_csrf),
) -> ConfigurationPreview:
    """``MG-17``：返回 10 分钟预览/风险/依赖/影响。

    `31` §18.4：「未知高风险影响不可填 0 后通过」——算不出的影响一律
    ``status=unknown`` 并置 ``blocked=true``，绝不写成「影响 0」。
    """
    principal.require(CAP_CONFIGURATION)
    spec = config_spec(body.key)
    if body.scope not in spec.scope_kinds:
        raise ValidationError(
            message=f"{body.key} 不支持 scope={body.scope}",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    if spec.requires_binding_revision and not body.expected_binding_revision:
        raise ValidationError(
            message=f"{body.key} 是通用配置，必须提供 expected_binding_revision",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    if not spec.requires_binding_revision and body.expected_binding_revision:
        raise ValidationError(
            message=f"{body.key} 没有 binding，不能提供 expected_binding_revision",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    if not principal.has_any_role(spec.apply_roles):
        raise ForbiddenError(
            message=f"当前岗位不能预检 {body.key}",
            reason=ReasonCode.AUTH_SCOPE_MISSING,
        )

    scope_key = _resolve_scope(
        scope_kind=body.scope,
        tenant_id=body.tenant_id,
        workspace_id=body.workspace_id,
        library_id=body.library_id,
    )

    binding_revision: str | None = None
    active_policy_version: int | None = None
    async with db_session_factory(request) as db:
        if spec.object_kind == "configuration":
            binding = await q.fetch_binding(
                db, owner_code=spec.owner_code, config_key=spec.config_key,
                scope_key=scope_key,
            )
            if binding:
                binding_revision = str(binding["revision"])
        if spec.object_kind == "business_policy":
            active = await q.fetch_active_policy(
                db, policy_key=spec.config_key.split(".", 1)[1],
                scope_key=scope_key,
            )
            if active:
                active_policy_version = int(active["version_no"])
            # 价格差异要拿「草稿体 vs active 体」比：激活预览时客户端不传 document，
            # 草稿体只能从库里按 resource_id 取。
            if body.document is not None:
                draft_body = body.document
            elif body.resource_id:
                _row = await BusinessPolicyRepository().get_version(
                    db, policy_id=body.resource_id
                )
                draft_body = _row["policy_body"] if _row else None
            else:
                draft_body = None
            policy_cost_changes = policy_cost_diff(
                active["policy_body"] if active else None, draft_body
            )

    impacts, blocked, reason = evaluate_preview_impacts(
        spec,
        binding_revision=binding_revision,
        expected_binding_revision=body.expected_binding_revision,
        active_policy_version=active_policy_version,
        policy_cost_changes=policy_cost_changes,
        inflight_consumers=None,  # 见 UE-auth-oidc-06：缺 production 在途消费方 port
    )

    vector = build_preview_vector(
        spec=spec,
        scope_key=scope_key,
        resource_id=body.resource_id,
        expected_revision=body.expected_revision,
        expected_binding_revision=body.expected_binding_revision,
        document=body.document,
        impacts=impacts,
    )
    # 确定性前缀由**纯函数**生成：MG-17 与 `policy.activate` 执行器共用同一份
    # 实现，执行器才能重算并比对（内容绑定，无需服务端存储）。
    # 末 8 位随机后缀**不参与比对**：它只为「同一内容重复预览得到不同 token」。
    token = compute_preview_token(vector) + secrets.token_hex(4)

    return ConfigurationPreview(
        preview_token=token,
        config_key=spec.config_key,
        scope_key=scope_key,
        risk_level="high" if blocked else "low",
        expires_at=(datetime.now(UTC) + timedelta(seconds=PREVIEW_TTL_SECONDS)).isoformat(),
        impacts=impacts,
        blocked=blocked,
        blocked_reason=reason,
    )


def compute_preview_token(vector: dict[str, Any]) -> str:
    """预览向量的**确定性** token 前缀（``pv_`` + sha256 前 48 位）。

    `31` §18.4 要求「预检」与「执行」绑定同一份意图。token 里除了这段确定性
    前缀还带 8 位随机后缀（防同内容重复预览复用同一 token），所以比对时
    **只比前缀**：``token[:51]``（3 位 ``pv_`` + 48 位）。

    做成纯函数是为了让执行器能**重算**：不需要 Redis、不需要额外表，
    也就没有 TTL 竞态和「预览记录丢了」这类新失败点。
    """
    digest = hashlib.sha256(
        json.dumps(vector, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()[:48]
    return "pv_" + digest


def build_preview_vector(
    *,
    spec: ConfigKeySpec,
    scope_key: str,
    resource_id: str | None,
    expected_revision: str | None,
    expected_binding_revision: str | None,
    document: dict[str, Any] | None,
    impacts: list[PreviewImpact],
) -> dict[str, Any]:
    """`31` §18.4 的预览向量。**MG-17 与执行器共用这一处**。

    只要有一处各写一份，执行器重算出的 token 就会系统性不匹配（或更糟：
    为了「让它对上」而放宽比对）。所以向量构造也只有这一个函数。
    """
    return {
        "schema_version": "cfg-preview.v1",
        "config_key": spec.config_key,
        "scope_key": scope_key,
        "resource_id": resource_id,
        "expected_revision": expected_revision,
        "expected_binding_revision": expected_binding_revision,
        "document_hash": hashlib.sha256(
            json.dumps(
                document or {}, sort_keys=True, ensure_ascii=False,
                separators=(",", ":"),
            ).encode()
        ).hexdigest(),
        "impacts": [[i.name, i.status] for i in impacts],
    }


def preview_token_prefix(token: str | None) -> str:
    """取出可比对的前缀；非法形态返回空串（调用方据此拒绝）。"""
    if not isinstance(token, str) or not token.startswith("pv_") or len(token) < 51:
        return ""
    return token[:51]


def policy_cost_diff(
    active_body: dict[str, Any] | None, draft_body: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """比较两份策略体的**计费点**差异（``actions[].cost_points`` / ``modes[].cost_points``）。

    **只比价格字段**，不比 ``_note``/``_seed_version`` 这类注释——那是种子脚本的
    幂等标记，拿来比会把「内容没变」误判成「有变更」，进而把一次无害激活
    卡成 blocked（假阳性比不拦更糟：会训练人绕过闸门）。

    返回 ``[{path, before, after}]``，``path`` 形如
    ``actions.video.generate.cost_points``；**空列表 = 价格无变化**。
    """
    def flatten(body: dict[str, Any] | None) -> dict[str, int]:
        out: dict[str, int] = {}
        actions = (body or {}).get("actions")
        if not isinstance(actions, dict):
            return out
        for action, spec_ in actions.items():
            if not isinstance(spec_, dict):
                continue
            cost = spec_.get("cost_points")
            if isinstance(cost, int) and not isinstance(cost, bool):
                out[f"actions.{action}.cost_points"] = cost
            modes = spec_.get("modes")
            if isinstance(modes, dict):
                for mode, mode_spec in modes.items():
                    if not isinstance(mode_spec, dict):
                        continue
                    mcost = mode_spec.get("cost_points")
                    if isinstance(mcost, int) and not isinstance(mcost, bool):
                        out[f"actions.{action}.modes.{mode}.cost_points"] = mcost
        return out

    before, after = flatten(active_body), flatten(draft_body)
    diff: list[dict[str, Any]] = []
    for path in sorted(set(before) | set(after)):
        if before.get(path) != after.get(path):
            diff.append({"path": path, "before": before.get(path), "after": after.get(path)})
    return diff


def evaluate_preview_impacts(
    spec: ConfigKeySpec,
    *,
    binding_revision: str | None,
    expected_binding_revision: str | None,
    active_policy_version: int | None,
    policy_cost_changes: list[dict[str, Any]] | None = None,
    inflight_consumers: int | None = None,
) -> tuple[list[PreviewImpact], bool, str | None]:
    """纯函数：算影响。（**未知不是 0**）

    `31` §18.4：「未知高风险影响不可填 0 后通过」。
    所以每一项只能是 ``known`` 或 ``unknown``，且 ``unknown`` 一律
    ``blocked=True``——宁可挡住一次正常发布，也不能放一次「以为没影响」
    的变更上线（例如价格改动实际影响全部在售商品）。
    """
    impacts: list[PreviewImpact] = []
    blocked = False
    reason: str | None = None

    # 1) 绑定版本一致性（并发发布检测）
    if spec.requires_binding_revision:
        if binding_revision is None:
            impacts.append(
                PreviewImpact(
                    name="binding", status="known",
                    detail="尚无 binding，将新建（next_version_no=1）",
                )
            )
        elif binding_revision != expected_binding_revision:
            blocked = True
            reason = "BINDING_REVISION_CHANGED"
            impacts.append(
                PreviewImpact(
                    name="binding", status="known",
                    detail="binding revision 已变化，旧预览失效",
                )
            )
        else:
            impacts.append(
                PreviewImpact(
                    name="binding", status="known",
                    detail=f"binding revision={binding_revision} 未变",
                )
            )

    # 2) 原生对象的当前 active（business_policy 无 binding，但要核 active）
    if spec.object_kind == "business_policy":
        impacts.append(
            PreviewImpact(
                name="active_policy",
                status="known",
                detail=(
                    f"当前 active 版本 {active_policy_version}"
                    if active_policy_version is not None
                    else "当前无 active 版本（首次激活）"
                ),
            )
        )

    # 3) 依赖：跨域 owner 的实际影响算不出来 → unknown，不填 0
    if spec.owner_code != "account":
        blocked = True
        reason = reason or "OWNER_IMPACT_UNKNOWN"
        impacts.append(
            PreviewImpact(
                name="owner_dependency",
                status="unknown",
                detail=(
                    f"{spec.owner_code} 的实际消费方影响无法在本域计算，"
                    "需该 owner 适配器给出依赖/影响"
                ),
            )
        )
    elif spec.finance_projection:
        # 「未知」只能来自**真的查不到**，不能来自「我没实现查」。
        #
        # 判据分三层：
        # 1) 价格字段没有任何变化 → 影响确定为空（known），与在途消费方无关
        # 2) 有价格变化 + 查到 0 个在途消费方 → known（附证据）
        # 3) 有价格变化 + 在途消费方查不到（缺 port）→ blocked，reason 必须说清缺什么
        # ``None`` = 调用方没给差异（算不出来）→ 按未知处理（保守）；
        # ``[]`` = 算过且无差异 → 已知无影响。两者绝不能混为一谈。
        if policy_cost_changes is None:
            blocked = True
            reason = reason or "FINANCE_CONSUMERS_UNKNOWN"
            impacts.append(
                PreviewImpact(
                    name="finance_impact",
                    status="unknown",
                    detail="无法计算计费点差异（未提供草稿体），不能判断价格影响",
                )
            )
            return impacts, blocked, reason
        changes = list(policy_cost_changes)
        if not changes:
            impacts.append(
                PreviewImpact(
                    name="finance_impact",
                    status="known",
                    detail="计费点与当前 active 版本完全一致，价格无变化",
                )
            )
        elif inflight_consumers == 0:
            impacts.append(
                PreviewImpact(
                    name="finance_impact",
                    status="known",
                    detail=(
                        f"价格变化 {len(changes)} 处，但当前无在途消费方，"
                        "不影响已受理单据"
                    ),
                )
            )
        elif inflight_consumers is not None and inflight_consumers > 0:
            blocked = True
            reason = reason or "FINANCE_INFLIGHT_CONSUMERS"
            impacts.append(
                PreviewImpact(
                    name="finance_impact",
                    status="unknown",
                    detail=(
                        f"价格变化 {len(changes)} 处，且存在 {inflight_consumers} 个"
                        "在途消费方，需要逐一核算补差/退差"
                    ),
                )
            )
        else:
            blocked = True
            reason = reason or "FINANCE_CONSUMERS_UNKNOWN"
            impacts.append(
                PreviewImpact(
                    name="finance_impact",
                    status="unknown",
                    detail=(
                        f"价格变化 {len(changes)} 处，但无法确定在途消费方数量："
                        "缺 production 侧「在途 run/已受理报价」typed port"
                    ),
                )
            )
    else:
        impacts.append(
            PreviewImpact(
                name="owner_dependency", status="known",
                detail="本域自有配置，影响范围仅本域读取方",
            )
        )
    return impacts, blocked, reason


# ---------------------------------------------------------------------------
# MG-18：configuration changes
# ---------------------------------------------------------------------------


@router.get("/configuration-changes", response_model=Page[ConfigurationChange])
async def list_configuration_changes(
    request: Request,
    key: str = Query(min_length=1, max_length=96),
    scope: str = Query(default="platform", max_length=16),
    tenant_id: str | None = Query(default=None, max_length=150),
    workspace_id: str | None = Query(default=None, max_length=150),
    library_id: str | None = Query(default=None, max_length=150),
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=512),
    principal: AdminPrincipal = Depends(current_operator),
) -> Page[ConfigurationChange]:
    """``MG-18``：安全 diff/历史/owner 回执。

    本接口**只读**：发布/回退仍走 MG-09/11/12——不在读接口里
    制造「一次跨域原子发布」的假象。
    """
    principal.require(CAP_CONFIGURATION)
    spec = config_spec(key)
    _require_wired(spec)
    if scope not in spec.scope_kinds:
        raise ValidationError(
            message=f"{key} 不支持 scope={scope}",
            reason=ReasonCode.VALIDATION_FAILED,
            http_status=422,
        )
    scope_key = _resolve_scope(
        scope_kind=scope,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        library_id=library_id,
    )
    filters = filter_fingerprint("config-changes", principal.operator_id, key, scope_key)
    after = decode_cursor(cursor, filters=filters)

    async with db_session_factory(request) as db:
        if spec.object_kind == "business_policy":
            rows = await q.page_policy_changes(
                db, policy_key=key.split(".", 1)[1], scope_key=scope_key,
                limit=limit, after=after,
            )
            items = [
                ConfigurationChange(
                    version_id=r["policy_id"],
                    version_no=int(r["version_no"]),
                    status=r["status"],
                    document_hash=None,
                    changed_fields=[],
                    actor_type="platform",
                    actor_id=None,
                    operation_id=None,
                    created_at=_iso(r["created_at"]) or "",
                    note="business_policy 原生版本；发布仍走 policy.activate",
                )
                for r in rows[:limit]
            ]
            next_cursor = (
                encode_cursor(
                    rows[limit - 1]["created_at"], rows[limit - 1]["policy_id"],
                    filters=filters,
                )
                if len(rows) > limit
                else None
            )
            return Page[ConfigurationChange](items=items, next_cursor=next_cursor)

        rows = await q.page_config_versions(
            db, owner_code=spec.owner_code, config_key=key, scope_key=scope_key,
            limit=limit, after=after,
        )

    items = [
        ConfigurationChange(
            version_id=r["config_version_id"],
            version_no=int(r["version_no"]),
            status=r["status"],
            document_hash=None,
            # 安全 diff：只给字段名级信息，不给私有值
            changed_fields=[],
            actor_type=r.get("created_by_actor_type"),
            actor_id=r.get("created_by_actor_id"),
            operation_id=r.get("source_operation_id"),
            created_at=_iso(r["created_at"]) or "",
            note="通用配置版本链；binding 指针由发布操作移动",
        )
        for r in rows[:limit]
    ]
    next_cursor = (
        encode_cursor(
            rows[limit - 1]["created_at"], rows[limit - 1]["config_version_id"],
            filters=filters,
        )
        if len(rows) > limit
        else None
    )
    return Page[ConfigurationChange](items=items, next_cursor=next_cursor)


__all__ = [
    "ConfigurationCatalog",
    "ConfigurationChange",
    "ConfigurationPreview",
    "ConfigurationView",
    "Page",
    "evaluate_preview_impacts",
    "router",
]
