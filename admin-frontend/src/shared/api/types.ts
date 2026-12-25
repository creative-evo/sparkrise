/**
 * 管理端（console realm）手写类型。**事实来源是后端实现，不是猜**：
 *
 * - `backend/.../account/api/admin_routes.py`（AdminSessionView / OperatorBrief /
 *   TenantSummary / AuditSummary / Page）
 * - `backend/.../account/api/admin_operations.py`（OperationView / RequestPreview）
 * - `backend/.../common/contracts/errors.py`（ErrorEnvelope / ReasonCode）
 *
 * 为什么手写而不是生成：后端 `app/main.py` 把 `openapi_url` 关掉了
 * （生产不暴露交互式文档）。`23` §15/§19.1 的「从 OpenAPI 生成」在本仓
 * 无法成立，所以与客户前端一样手写，且字段名保持后端 snake_case
 * （多一层 camelCase 映射就多一处会与后端不一致的地方）。
 */

// ---------------------------------------------------------------------------
// 行修订号 / 序号（`31:8` §1、`31:27`、`26`）
// ---------------------------------------------------------------------------

/**
 * `revision` / `*_revision` 的线格式：十进制字符串（`BIGINT UNSIGNED`）。
 *
 * `26` 各表修订号是 BIGINT（上限 2^64-1），`31:8` §1 禁止前端 `Number()`
 * 丢精度：超过 2^53-1 的相邻修订号经 IEEE-754 会塌成同一个值，CAS 的
 * `If-Match` / `expected_revision` 就无法区分。前端只原样透传字符串，
 * 确需比较时用 `shared/api/revision.ts` 的 BigInt helper。
 */
export type Revision = string

// ---------------------------------------------------------------------------
// 统一错误信封（03 §19）
// ---------------------------------------------------------------------------

export type ApiErrorCode =
  | 'E0001'
  | 'E0002'
  | 'E0003'
  | 'E0004'
  | 'E0005'
  | 'E0006'
  | 'E0007'
  | 'E0008'
  | 'E0009'
  | 'E0010'
  | 'E0011'
  | (string & {})

export interface ApiFieldError {
  path: string
  rule: string
}

export interface ApiErrorData {
  /** 白名单原因码（后端 ReasonCode）。前端据此精确提示，**不解析 message 文案**。 */
  reason?: string
  field_errors?: ApiFieldError[]
  retry_after_seconds?: number
}

export interface ApiErrorEnvelope {
  /** `03` §1：顶层键名是 `code`，不是 `error`。 */
  code: ApiErrorCode
  message: string
  data?: ApiErrorData
  trace_id: string
  /** @deprecated 旧后端键名，仅为滚动发布期的兼容解析保留。 */
  error?: ApiErrorCode
}

/**
 * 管理端会用到的 reason 码（`admin_deps.py` 顶部表格原文）。
 *
 * 同一个 403/409 有五种来源，**提示对象不同**：让审批人去重验还是让申请人
 * 去重验，搞错会把人指去找错人；所以这里逐条列出，而不是一律「权限不足」。
 */
export const REASON = {
  authSessionExpired: 'AUTH_SESSION_EXPIRED',
  authRealmMismatch: 'AUTH_REALM_MISMATCH',
  authScopeMissing: 'AUTH_SCOPE_MISSING',
  authCsrfInvalid: 'AUTH_CSRF_INVALID',
  authMfaRequired: 'AUTH_MFA_REQUIRED',
  approverReauthRequired: 'APPROVER_REAUTH_REQUIRED',
  authSelfApprovalDenied: 'AUTH_SELF_APPROVAL_DENIED',
  operationChanged: 'OPERATION_CHANGED',
  revisionConflict: 'REVISION_CONFLICT',
  cursorExpired: 'CURSOR_EXPIRED',
  notImplemented: 'NOT_IMPLEMENTED',
  idempotencyKeyHashMismatch: 'IDEMPOTENCY_KEY_HASH_MISMATCH',
} as const

/** 系统码 E0007 = 依赖不可用（本仓 MG-01/02、MG-12 都以它 + NOT_IMPLEMENTED 表达「未接线」）。 */
export const CODE_DEPENDENCY_UNAVAILABLE = 'E0007'

// ---------------------------------------------------------------------------
// 分页（31 §1：`{items, next_cursor}`，**没有 total**）
// ---------------------------------------------------------------------------

export interface Page<T> {
  items: T[]
  next_cursor: string | null
}

// ---------------------------------------------------------------------------
// MG-03 当前后台会话
// ---------------------------------------------------------------------------

export interface AdminOperatorBrief {
  operator_id: string
  display_name: string
  /** 平台岗位码（A/O/F/R）。**仅用于展示**，判断走 capabilities 或后端 actions。 */
  role_codes: string[]
  /** 十进制字符串：只用于「会话是否过期」判定，不参与算术。 */
  permission_version: string
  /** 后端按岗位表展开的读取能力（27 §14.1）。 */
  capabilities: string[]
}

export interface AdminSessionView {
  realm: string
  operator: AdminOperatorBrief
  authenticated_at: string
  idle_expires_at: string
  absolute_expires_at: string
  mfa_within_window: boolean
  /** 登录时下发、刷新页面后由 MG-03 补发；旧会话解不出为 null。 */
  csrf_token: string | null
}

// ---------------------------------------------------------------------------
// MG-05 租户摘要
// ---------------------------------------------------------------------------

export interface TenantSummary {
  tenant_id: string
  name: string
  status: string
  /**
   * `account_tenant.revision`（行修订号）。`tenant.suspend/resume` 的
   * `expected_revision` **直接取这个值**，不由客户端手填（与客户侧
   * `TenantSummaryView` 同源同义）。
   */
  revision: Revision
  settings_version: string
  created_at: string
  updated_at: string
}

// ---------------------------------------------------------------------------
// MG-04 平台工作人员（只读摘要；无 IdP token / 无 issuer）
// ---------------------------------------------------------------------------

export interface OperatorSummary {
  operator_id: string
  display_name: string
  /** 岗位码（A/O/F/R）。只用于展示。 */
  role_codes: string[]
  status: string
  permission_version: string
  /**
   * 行乐观锁版本（`account_platform_operator.revision`）。
   *
   * `operator.set_roles` / `operator.suspend` 的必填 `expected_revision`
   * 直接取它。**不是** `permission_version`：后者是「岗位/停用变更版本」
   * （后台会话复核用），拿它当 CAS 版本等于猜。
   */
  revision: Revision
  last_login_at: string | null
  created_at: string
}

// ---------------------------------------------------------------------------
// MG-13 运行摘要（只读安全摘要：可加阻断，不可改 guard/触发重启）
// ---------------------------------------------------------------------------

export interface RuntimeSummary {
  scope: string
  alerts_by_severity: Record<string, number>
  dead_letters_pending: number
  operations_by_status: Record<string, number>
  operations_expired_unreconciled: number
  /** CFG-031 当前生效版本的安全投影；未配置时为 null。 */
  runtime_guard: Record<string, unknown> | null
  observed_at: string
}

// ---------------------------------------------------------------------------
// MG-06 策略版本（只读；草稿/激活走 MG-09/11）
// ---------------------------------------------------------------------------

export type PolicyKey = 'feature_access' | 'pricing' | 'model_budget'

/**
 * 策略版本摘要。**不含策略体**（`document`）——这是后端的刻意投影，
 * 所以版本对照只能比元数据；正文只看得到「当前生效版本」（MG-15）。
 */
export interface PolicyAdminSummary {
  policy_id: string
  policy_key: string
  scope_key: string
  catalog_scope: string
  version_no: number
  schema_version: string
  status: string
  activated_at: string | null
  created_at: string
  /** 乐观锁版本号（`policy.activate` 的 `expected_revision` 取它）。 */
  revision: Revision
}

/** MG-15 配置/策略实体视图（`document` 仅当前生效版本、且按岗位投影）。 */
export interface ConfigurationView {
  config_key: string
  owner_code: string
  object_kind: string
  scope_kind: string
  scope_key: string
  binding_revision: Revision | null
  active_version_id: string | null
  active_version_no: number | null
  version_id: string | null
  version_no: number | null
  status: string | null
  document: Record<string, unknown> | null
  document_redacted: boolean
  document_hash: string | null
  activated_at: string | null
  operation_id: string | null
  versions: ConfigurationVersionSummary[]
  next_cursor: string | null
}

export interface ConfigurationVersionSummary {
  version_id: string
  version_no: number
  schema_version: string | null
  status: string
  document_hash: string | null
  sealed_at: string | null
  activated_at: string | null
  created_by_actor_type: string | null
  created_by_actor_id: string | null
  source_operation_id: string | null
  created_at: string
  revision: Revision
}

// ---------------------------------------------------------------------------
// MG-14 ~ MG-18 配置目录与版本（31 项 CFG 静态注册目录驱动）
// ---------------------------------------------------------------------------

export interface ApprovalRule {
  apply_roles: string[]
  approve_roles: string[]
  dual_control: boolean
}

/**
 * MG-14 目录项。`wired=false` 表示该 owner 的 adapter **未接线**：
 * 后端会明确 503，所以页面必须标「不可编辑」，而不是给一个点了才报错的按钮。
 */
export interface ConfigurationCatalogItem {
  cfg_id: string
  config_key: string
  owner_code: string
  /** `business_policy` / `configuration` / `budget_account` / `model_access_policy` / `prompt_version` / `workflow_definition` */
  object_kind: string
  scope_kinds: string[]
  draft_actions: string[]
  fields: string[]
  schema_version: string
  approval: ApprovalRule
  effect_mode: string
  phase: string
  wired: boolean
  requires_binding_revision: boolean
  finance_projection: boolean
}

export interface PreviewImpact {
  name: string
  /** `ok` / `unknown` / …：`unknown` 表示**算不出来**，不是「没影响」。 */
  status: string
  detail: string
}

/** MG-17 十分钟预览凭证。`blocked=true` 时不可发布（不能填 0 影响蒙过去）。 */
export interface ConfigurationPreview {
  preview_token: string
  config_key: string
  scope_key: string
  risk_level: string
  expires_at: string
  impacts: PreviewImpact[]
  blocked: boolean
  blocked_reason: string | null
}

/** MG-18 变更历史（安全 diff：只有字段名，没有正文）。 */
export interface ConfigurationChange {
  version_id: string
  version_no: number
  status: string
  document_hash: string | null
  changed_fields: string[]
  actor_type: string | null
  actor_id: string | null
  operation_id: string | null
  created_at: string
  note: string
}

// ---------------------------------------------------------------------------
// MG-08 / MG-19 / MG-20 点数与资金（全部只读；写只能走 operations 申请）
// ---------------------------------------------------------------------------

/**
 * 点数账单（MG-08）。`change_points`/`balance_after` 是整数点数，不用浮点。
 *
 * 一行是**流水**，流水不可变、没有版本号；点数账户的 `revision` 不在这里，
 * 只由 MG-21 `PointsSummary` 提供（见下）。
 */
export interface BillingSummary {
  bill_id: string
  points_account_id: string
  operation: string
  change_points: number
  balance_after: number
  owner_service: string
  refund_kind: string | null
  created_at: string
}

/**
 * MG-21 点数账户只读摘要（`31` §277 `PointsSummary` 同形状）。
 *
 * 存在的理由：MG-08 一行是流水，新账户 0 流水时返回空数组，
 * 而「新客户第一次赠点」恰恰就是那个场景。`revision` 是 CAS 的**唯一可信来源**。
 */
export interface PointsSummary {
  points_account_id: string
  total_points: number
  reserved_points: number
  available_points: number
  revision: Revision
}

export interface RechargeOrderView {
  order_id: string
  tenant_id: string
  points_account_id: string
  offer_id: string
  pricing_policy_ref: string
  points: number
  /** **十进制字符串**（CNY 精确到分）：原样显示，绝不 parseFloat。 */
  cash_amount: string
  currency: string
  status: string
  refund_status: string
  expires_at: string
  paid_at: string | null
  revision: Revision
  created_at: string
}

export interface CashEntryView {
  entry_id: string
  order_id: string
  kind: string
  /** **十进制字符串**：不可变资金账，原样显示。 */
  amount: string
  currency: string
  occurred_at: string
  confirmed_at: string
  origin_entry_id: string | null
  billing_record_id: string | null
  evidence_status: string
}

// ---------------------------------------------------------------------------
// MG-07 审计（最小脱敏：无 actor_id / IP / 正文）
// ---------------------------------------------------------------------------

export interface AuditSummary {
  audit_event_id: string
  time: string
  owner: string
  action: string
  decision: string
  safe_code: string
  trace_id: string
  target_tenant_id: string | null
  operation_id: string | null
}

// ---------------------------------------------------------------------------
// MG-09~12 运维操作
// ---------------------------------------------------------------------------

export interface OperationTarget {
  resource_type: string
  resource_id?: string | null
  tenant_id?: string | null
  config_key?: string | null
  scope?: string | null
}

export interface PreviewField {
  key: string
  value: string | boolean | null
}

export interface RequestPreview {
  schema_version: string
  request_hash: string
  target_revision: Revision | null
  fields: PreviewField[]
}

export type OperationStatus =
  | 'pending_approval'
  | 'approved'
  | 'rejected'
  | 'expired'
  | 'executing'
  | 'executed'
  | 'failed'
  | 'unknown'

/**
 * 后端逐条下发的按钮提示。**前端不自己判断「我能审批吗」**：
 * 岗位、MFA 新鲜度、是否本人、是否过期四条都在服务端算（`operation_actions`），
 * 前端复制一份就必然与后端漂移，且会在 MFA 过期后仍显示可点。
 */
export interface OperationActions {
  can_approve: boolean
  can_reject: boolean
  can_execute: boolean
  can_refresh_approval: boolean
}

export interface OperationView {
  operation_id: string
  action_key: string
  target: OperationTarget
  requester_operator_id: string
  approver_operator_id: string | null
  status: OperationStatus | string
  approval_required: boolean
  request_hash: string
  expires_at: string
  approved_at: string | null
  executed_at: string | null
  revision: Revision
  error_code: string | null
  result_summary: Record<string, unknown> | null
  created_at: string
  actions: OperationActions
  safe_reasons: string[]
  request_preview?: RequestPreview | null
}

/** MG-09 列表的可见范围（`31` §18.1），范围**下推到 SQL**，不由前端删行。 */
export type OperationScope = 'mine' | 'approvable' | 'visible'

/**
 * 管理端的读取能力码（`27` §14.1 契约键，与后端 `READ_CAPABILITIES` 同源）。
 *
 * 注意：这里**不是角色名**。用它只做「导航是否显示入口」的体验判断，
 * 真正的授权在服务端逐请求判定（`23` §19.2 末段「route meta 只决定体验」）。
 */
export const ADMIN_CAPABILITY = {
  session: 'session.read',
  operator: 'operator.read',
  tenant: 'tenant.read',
  policy: 'policy.read',
  ledger: 'ledger.read',
  audit: 'audit.read',
  operation: 'operation.read',
  runtime: 'runtime.read',
  configuration: 'configuration.read',
} as const
