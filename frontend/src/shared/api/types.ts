/**
 * 手写 TypeScript 类型（**不是** OpenAPI 生成）。
 *
 * 为什么手写：
 * 后端 `app/main.py` 刻意关掉了 `openapi_url`（`openapi_url=None`，注释原文
 * 「生产不暴露交互式文档，避免泄露内部路径结构」），所以构建期拿不到
 * `/openapi.json`。`23` §1 写的是「OpenAPI 生成」，与后端的这个开关冲突；
 * 本次取后者，手写类型。
 *
 * 若将来后端在 dev 环境单独开 `openapi_url`，可改为
 * `openapi-typescript` 生成到 `shared/api/generated/`，本文件退化为 re-export。
 *
 * 事实来源**不是猜**，而是后端实现：
 * - `backend/src/sparkrise/modules/account/api/routes/auth.py`（SessionView）
 * - `backend/src/sparkrise/modules/account/api/routes/session_context.py`
 *   （CurrentSessionView / AuthorizedContextView / ContextSelectionResult）
 * - `backend/src/sparkrise/common/contracts/errors.py`（ErrorCode/ErrorData/ErrorEnvelope）
 * 契约文档：`03` §1/§2、`03` §19、`31` §17/§52-57。
 *
 * JSON 一律 snake_case（`03` §1），前端不转换成 camelCase——多一层映射就多
 * 一个与后端不一致的地方。
 */

// ---------------------------------------------------------------------------
// 统一错误信封（common/contracts/errors.py: ErrorEnvelope）
// ---------------------------------------------------------------------------

/** 11 个系统码（`03` §223）。业务码（E1001 等）也用同一个信封，值域放宽为 string。 */
export type ApiErrorCode =
  | 'E0001' // 参数/唯一性冲突
  | 'E0002' // 未登录
  | 'E0003' // 越权
  | 'E0004' // 不存在
  | 'E0005' // 状态/引用冲突
  | 'E0006' // 内部错误
  | 'E0007' // 依赖不可用
  | 'E0008' // 限流
  | 'E0009' // 修订冲突
  | 'E0010' // 幂等键异 hash
  | 'E0011' // 策略未配置
  | (string & {})

export interface ApiFieldError {
  path: string
  rule: string
}

export interface ApiErrorData {
  /** 白名单原因码（ReasonCode）。前端据此精确提示，不解析 message 文本。 */
  reason?: string
  field_errors?: ApiFieldError[]
  retry_after_seconds?: number
}

/**
 * 所有失败响应的形状：`{code, message, data, trace_id}`（`03` §1 原文）。
 *
 * **键名是 `code` 不是 `error`**。后端早期输出 `error`，前端整套错误分支
 * 都跟着按 `error` 解析；改成 `code` 时两边必须同步，否则所有错误都会
 * 退化成一个「未知错误」。
 */
export interface ApiErrorEnvelope {
  code: ApiErrorCode
  message: string
  data?: ApiErrorData
  trace_id: string
  /** @deprecated 旧后端键名，仅为滚动发布期的兼容解析保留。 */
  error?: ApiErrorCode
}

// ---------------------------------------------------------------------------
// 集合分页（`31` §1）
// ---------------------------------------------------------------------------

/** 集合统一 `{items, next_cursor}`；**没有 total**——不把当页长度当总数。 */
export interface Page<T> {
  items: T[]
  next_cursor: string | null
}

export interface PageQuery {
  cursor?: string | null
  limit?: number
}

// ---------------------------------------------------------------------------
// 会话 / 上下文（AC-01 ~ AC-06）
// ---------------------------------------------------------------------------

export type Realm = 'customer' | 'platform_admin'

/** `POST /api/v1/account/auth/login` 响应（auth.py: SessionView）。 */
export interface LoginResponse {
  account_id: string
  account_name: string
  display_name: string | null
  realm: Realm
  tenant_id: string | null
  tenant_name: string | null
  workspace_id: string | null
  library_id: string | null
  roles: string[]
  /** 已核验能力列表（服务端从 role_capability 展开），前端只读。 */
  capabilities: string[]
  /** 明文 CSRF token，**只在登录响应里出现一次**，必须留内存。 */
  csrf_token: string
  idle_expires_at: string
  absolute_expires_at: string
}

export interface LoginRequest {
  account_name: string
  password: string
  /** 防重放 nonce（8~128 字符）。前端本地生成。 */
  nonce: string
  tenant_id?: string
}

/** `GET /api/v1/account/sessions/current` 响应（AC-02）。 */
export interface CurrentSessionResponse {
  kind: 'customer' | 'anonymous'
  authenticated: boolean
  account?: { account_id: string; display_name: string | null } | null
  session_expires_at?: string | null
  csrf_token?: string | null
  notice?: string | null
}

/** `GET /api/v1/account/context` 响应（AC-04: AuthorizedContextView）。 */
export interface AuthorizedContext {
  tenant_id: string
  tenant_name: string | null
  workspace_id: string | null
  workspace_name: string | null
  library_id: string | null
  capabilities: string[]
  /** 权限矩阵版本；变了说明能力可能变化。 */
  permission_version: number
  /** 凭据版本；变过说明口令被改过（AC-18），旧会话应视为失效。 */
  credential_version: number
}

export interface TenantSummary {
  tenant_id: string
  name: string
  status: string
  revision: number
}

export interface WorkspaceBrief {
  workspace_id: string
  name: string
  status: string
  revision: number
}

export interface AvailableContexts {
  tenants: TenantSummary[]
  workspaces: WorkspaceBrief[]
}

/** `POST /api/v1/account/context-selections` 请求（AC-05）。 */
export interface ContextSelectionRequest {
  tenant_id: string
  workspace_id?: string | null
  library_id?: string | null
  business_node_id?: string | null
}

/** AC-05 响应 = AuthorizedContext + available。 */
export interface ContextSelectionResult extends AuthorizedContext {
  available: AvailableContexts
}

// ---------------------------------------------------------------------------
// 能力码（`03` §1.1 默认矩阵）——只用于**提示文案与导航可见性**，不是授权
// ---------------------------------------------------------------------------

export const CAPABILITY = {
  BRAND_PROFILE: 'brand_profile',
  ASSET_MANAGE: 'asset_manage',
  PLAN_MANAGE: 'plan_manage',
  CONTENT_EDIT: 'content_edit',
  PUBLISH: 'publish',
  DATA_VIEW_EXPORT: 'data_view_export',
  ACCOUNT_MANAGE: 'account_manage',
  CONVERSATION_USE: 'conversation_use',
} as const

export type Capability = (typeof CAPABILITY)[keyof typeof CAPABILITY]

// ---------------------------------------------------------------------------
// asset 模块：品牌 / 素材库 / 业务节点（AS-01~AS-05、AS-32/33/38）
//
// 字段来源不是猜，是后端模型：
// - `asset/api/routes/brands.py: BrandView / BrandUpsertRequest /
//   BrandRetirementRequest / RetirementAccepted`
// - `asset/api/routes/libraries.py: LibraryView / LibraryCreatedView`
// - `asset/api/routes/hierarchy.py: BusinessNodeView / BusinessContextView`
// 三个 View 都是 `extra="forbid"`，多一个字段都会 422——类型必须逐字段对齐。
// ---------------------------------------------------------------------------

/**
 * `AS-01/02` 品牌档案白名单。
 *
 * `brand_id` 就是品牌语义节点的 `node_id`（DDL 原文「profile 一对一，
 * 不是第二品牌身份」），所以它同时是业务树里的节点标识。
 *
 * `tree_revision`：**列表与详情恒为 `null`**（后端 `_brand_view(row, None)`），
 * 只有 upsert 响应才带值。要拿树版本必须走 `AS-38` `/business-context`——
 * 退役、改档案所需的 `If-Match` 都依赖它。
 */
export interface BrandView {
  brand_id: string
  slogan: string | null
  tone_tags: string[]
  target_audience: string | null
  /** 中文按子串匹配、英文按词边界匹配，所以后端分两个数组存（不合并）。 */
  banned_words_zh: string[]
  banned_words_en: string[]
  brand_colors: unknown[]
  font_spec: string | null
  logo_rules: Record<string, unknown>
  auth_channels: string[]
  industry: string | null
  revision: number
  tree_revision: number | null
  created_at: string
  updated_at: string
}

/** `POST /api/v1/ai/brands`（**绝对路径**，非 `/asset` 前缀）的请求体。 */
export interface BrandUpsertRequest {
  brand_id: string
  slogan?: string | null
  tone_tags?: string[]
  target_audience?: string | null
  banned_words_zh?: string[]
  banned_words_en?: string[]
  brand_colors?: unknown[]
  font_spec?: string | null
  logo_rules?: Record<string, unknown>
  auth_channels?: string[]
  industry?: string | null
  command_id?: string | null
}

/** `AS-03` 退役请求：`expected_tree_revision` 必带（`>=1`）。 */
export interface BrandRetirementRequest {
  expected_tree_revision: number
  /** 有活跃引用时必须显式选「连带退役」，不能由服务端替用户决定。 */
  reference_disposition: 'block' | 'retire_references'
  command_id?: string | null
}

/** `AS-03` 返回：已受理（202），**不代表节点已彻底消失**。 */
export interface BrandRetirementAccepted {
  brand_id: string
  status: string
  accepted: boolean
  note: string
}

/** `AS-04/05` 素材库白名单（不含归一后的 `active_name`）。 */
export interface LibraryView {
  library_id: string
  library_name: string
  description: string | null
  status: string
  revision: number
  created_at: string
  updated_at: string
}

/** `AS-04` POST 的返回：同事务建出的根节点 + 树版本。 */
export interface LibraryCreatedView extends LibraryView {
  root_node_id: string
  tree_revision: number
}

/** `AS-04` POST：**不接收 `brand_id`**——库不是品牌的子级。 */
export interface LibraryCreateRequest {
  library_name: string
  description?: string | null
  command_id?: string | null
}

/**
 * `AS-05` PATCH：只能改 `status` / `description`。
 *
 * `library_name` **不在模型里**——库名就是 `active_name` 唯一键的来源，
 * 改名等于换身份，没有对应接口（见本次回报的后端契约缺口）。
 */
export interface LibraryPatchRequest {
  status?: 'enabled' | 'disabled'
  description?: string | null
}

/** `AS-32/33` 业务节点。`revision` 是行修订号，不是库级 `tree_revision`。 */
export interface BusinessNodeView {
  node_id: string
  library_id: string
  parent_node_id: string | null
  node_type_code: string
  display_name: string | null
  /** 由「哪张档案表里有这行」现算，不是从 `node_type_code` 猜。 */
  profile_kind: string | null
  /**
   * 该节点**子树内**未删除素材数（含自身）。后端查询期现算，不是表列
   * （`26` DBT-079 禁止冗余计数列）。口径与 `GET /asset/assets?business_node_id=`
   * 的返回条数严格一致——列表数字和点进去看到的条数不会打架。
   */
  asset_count: number
  attributes: Record<string, unknown>
  sort_order: number
  revision: number
  tree_revision: number
}

/** `AS-38` 业务上下文：路径 + 语义/授权/配置三个版本。**不是授权凭据**。 */
export interface BusinessContextView {
  library_id: string
  node_id: string
  /** 闭包表祖先链，**含自身**，按距离升序。 */
  path_node_ids: string[]
  tree_revision: number
  authz_revision: number
  active_schema_id: string | null
  schema_definition_hash: string | null
  query_mode: 'path' | 'subtree'
}

// ---------------------------------------------------------------------------
// FE-02C：知识 / 数字人 / 模型（`03` AS-17 ~ AS-23）
// 字段逐个对齐后端 asset/api/routes/{knowledge,avatars,models}.py 的 View 模型。
// ---------------------------------------------------------------------------

/** `AS-17` KnowledgeView（列表接口把 `content` 置空串——是「这页没查正文」）。 */
export interface KnowledgeView {
  knowledge_id: string
  library_id: string
  business_node_id: string
  title: string
  source_type: string
  content: string
  /** 服务端递增，**客户端不可写**。 */
  source_revision: number
  source_hash: string | null
  parse_status: string
  index_status: string
  rights_status: string
  license_evidence_object_id: string | null
  tags: string[]
  error_code: string | null
  revision: number
  created_at: string
  updated_at: string
}

/** `AS-17` POST /knowledge（`extra="forbid"`：多传字段会被拒）。 */
export interface KnowledgeCreateRequest {
  business_node_id: string
  title: string
  content: string
  source_type?: string
  tags?: string[]
  object_id?: string | null
  license_evidence_object_id?: string | null
  license_snapshot?: Record<string, unknown>
  rights_status?: 'unknown' | 'cleared' | 'restricted' | 'expired'
}

/** `AS-17` PATCH /knowledge：只能改正文，`If-Match: <revision>` 必带。 */
export interface KnowledgePatchRequest {
  knowledge_id: string
  content: string
}

/** `AS-18` 退役结果：阻断新检索/引用，历史输入保留（软删）。 */
export interface KnowledgeRetiredView {
  knowledge_id: string
  status: string
  accepted: boolean
  note: string
}

/** `AS-19` AvatarView（独立资源，不混入 asset_type）。 */
export interface AvatarView {
  avatar_id: string
  library_id: string
  business_node_id: string
  avatar_name: string
  params: Record<string, unknown>
  params_schema_version: string
  params_hash: string | null
  /** 必填且带时区：肖像权有失效日，不允许「永久授权」。 */
  auth_expire: string
  channels: string[]
  copyright: string | null
  status: string
  rights_status: string
  license_evidence_object_id: string | null
  revision: number
  created_at: string
  updated_at: string
}

export interface AvatarCreateRequest {
  business_node_id: string
  avatar_name: string
  params?: Record<string, unknown>
  auth_expire: string
  channels?: string[]
  copyright?: string | null
  params_schema_version?: string
  rights_status?: 'unknown' | 'cleared' | 'restricted' | 'expired'
  license_evidence_object_id?: string | null
}

/** `AS-19` PATCH /avatars：`avatar_id` 只定位；未传的键不更新；`If-Match` 必带。 */
export interface AvatarPatchRequest {
  avatar_id: string
  avatar_name?: string
  params?: Record<string, unknown>
  auth_expire?: string
  channels?: string[]
}

/** `AS-20` 退役结果：已消费的参数快照保留。 */
export interface AvatarRetiredView {
  avatar_id: string
  status: string
  accepted: boolean
  note: string
}

/** `AS-21` 模型选项：目录能力 ∩ 选用权限，只含可公开字段。 */
export interface ModelOptionView {
  model_version_id: string
  display_name: string
  stage: string
  enabled: boolean
}

/**
 * `AS-21` 的完整响应（`31:403`：`{stage, items, default_model_version_id, revision}`）。
 *
 * 是**固定对象**，不是 `Page`：本接口按契约一次返回该阶段全部可选项，
 * 没有游标。`stage` 跟着响应回来，切阶段时才能区分「换了筛选」与「模型变少了」。
 */
export interface ModelOptionsView {
  stage: string
  items: ModelOptionView[]
  /** 交集内部的默认模型；没有任何可用模型时为 `null`。 */
  default_model_version_id: string | null
  /** 本作用域策略集合的修订号（并发标记，不是业务版本号）。 */
  revision: number
}

/** `AS-22` 准入策略。`default_stage` 是**阶段名**不是布尔。 */
export interface ModelAccessPolicyView {
  policy_id: string
  scope_key: string
  model_version_id: string
  stage: string
  enabled: boolean
  is_default: boolean
  default_stage: string | null
  budget_policy_ref: string | null
  revision: number
  created: boolean
}

/** `AS-23` 自定义字段定义（只列最新版本、status=active）。 */
export interface CustomFieldView {
  field_id: string
  field_name: string
  field_type: string
  required: boolean
  definition_version: number
  validation_schema: Record<string, unknown>
  status: string
}

// ---------------------------------------------------------------------------

/**
 * `AS-10/11/14` 素材逻辑元数据白名单。
 *
 * 注意**没有** `name`/`title`/`filename`：后端的文件名是注入面，
 * 扩展名由 MIME 推导（`uploads.py` 注释原文），前端不能自己编一个标题字段。
 * 也没有 `deleted_at`：回收站走 `AS-14`，详情里出现已删对象只会困惑。
 */
export interface AssetView {
  asset_id: string
  library_id: string
  business_node_id: string
  category_id: string | null
  asset_type: string
  file_key: string
  sha256_hex: string
  size_bytes: number
  duration_sec: number
  status: string
  version: number
  /** 上传者 account_id（后端给的是标识，不是显示名）。 */
  uploader: string
  /**
   * 权利状态（`unknown`/`cleared`/`restricted`/`expired`）。
   * 后端是裸 `str`，这里不臆造成枚举：出现新值时页面要能原样显示，
   * 而不是把它渲染成 undefined。
   */
  rights_status: string
  tags: string[]
  ai_tags: string[]
  license: string | null
  auth_expire: string | null
  channels: string[]
  commercial: boolean
  angles_3d: string[]
  project_tags: string[]
  degraded: boolean
  error_code: string | null
  current_version_id: string | null
  /** 行修订号，PATCH 的 `If-Match` 用它。 */
  revision: number
  created_at: string
  updated_at: string
}

/** `AS-39` 不可变版本（预览仍需 `AS-27` 重新授权，不能直接拿地址）。 */
export interface AssetVersionView {
  version_id: string
  asset_id: string
  version_no: number
  file_key: string
  sha256_hex: string
  size_bytes: number
  mime: string
  operator: string
  note: string | null
  source_revision: number
  revision: number
  created_at: string
}

/**
 * `AS-10` PATCH：只这 5 列可改。
 *
 * 语义陷阱：**键不存在 = 不动，键存在且为 null = 清空**（后端用
 * `model_fields_set` 区分）。所以类型里全部写成可选，且发请求前只放
 * 真正变过的键——把没改的键一起发，会把「只改标签」变成「顺手清空授权到期」。
 *
 * `project_tags` 与 `tags` / `channels` 同类（`JSON NOT NULL` 字符串数组），
 * 后端 DTO 与仓储白名单已于 2026-12-13 同步放开（台账 `UE-asset-02` 关闭）。
 * 清空只能发 `[]`：后端对 JSON 列统一做 `json.dumps([] if None else v)`。
 */
export interface AssetPatchRequest {
  category_id?: string | null
  tags?: string[] | null
  license?: string | null
  auth_expire?: string | null
  channels?: string[] | null
  project_tags?: string[] | null
}

/** `AS-13` 软删结果：`accepted` 表示是否受理「物理清理」，不是「已删除」。 */
export interface AssetDeletedView {
  asset_id: string
  status: string
  accepted: boolean
  note: string
}

/** `AS-12` 登记版本：`upload_intent_id` 必须是服务端已确认 ready 的对象。 */
export interface AssetVersionCreateRequest {
  upload_intent_id: string
  note?: string | null
  command_id?: string | null
}

/**
 * `AS-06` 分类。
 *
 * `GET /api/v1/asset/categories` 返回 `Page<CategoryView>`（`31:80`），
 * 每页最多 200 条，页面自己翻完再拼（见 `AssetsPage` 的 `fetchAllCategories`）。
 */
export interface CategoryView {
  category_id: string
  parent_id: string | null
  name: string
  type_hint: string | null
  sort_order: number
  depth: number
  path_revision: number
  business_node_id: string
  revision: number
  created_at: string
  updated_at: string
}

/**
 * `AS-07` 删分类（分类是**物理删**，DDL 里没有 `deleted_at`）。
 *
 * `force=true` 的语义是「子级上移一级 + 素材摘除对该分类的引用后再删」，
 * **不是**「连子级一起删」。界面上必须照这个说法写，否则删完发现子级还在
 * 会以为删漏了。
 */
export interface CategoryDeletedView {
  category_id: string
  deleted: boolean
  force: boolean
}

/**
 * `AS-16` 入库接单（`POST /api/v1/ai/assets/ingest`，202）。
 *
 * `/assets` 的「解析重试」**没有专用接口**：它重放这条接单——
 * 拿素材当前版本的 `object_key` + `sha256` + `version_no` 再发一次，
 * 服务端按新的幂等键建新的 run + 解析任务（已完成阶段由阶段缓存短路，
 * 不重复烧钱）。`status` 永远是受理态（`queued`），不是 `ready`。
 */
export interface IngestAcceptedView {
  task_id: string
  run_id: string
  owner_service: string
  status: string
  run_status: string
  asset_uid: string
  asset_id: string
  asset_version_id: string
  stages: string[]
  status_url: string
  events_url: string
}

/**
 * `AS-08` 申请上传。
 *
 * 字段名是 `mime` 而不是 `content_type`——后端模型就是这么定义的，
 * 按任务书里写的 `content_type` 发会直接 422。
 *
 * `sha256` 是**申请前**就要算好的 64 位小写 hex：后端拿它登记 pending
 * 清单，`AS-09` 再比对上报值，防止「同一个意图被拿去传了另一个文件」。
 */
export interface UploadIntentRequest {
  purpose: string
  mime: string
  size_bytes: number
  sha256: string
  command_id?: string | null
}

/** `AS-08` 返回：pending 清单 + 短签名上传地址（10 分钟 TTL）。 */
export interface UploadIntentView {
  upload_intent_id: string
  /** `upload_intent_id` 就是 pending manifest 的 `object_id`（库里没有单独意图表）。 */
  object_id: string
  object_key: string
  /** 含签名，**不可写日志/上报**（`37` §13.1）。 */
  upload_url: string
  expires_at: string
  content_type: string
  max_bytes: number
}

/**
 * `AS-09` 完成上报。
 *
 * `object_version` 必填（1~64 字符）：对象存储返回的版本标识（S3 的
 * `x-amz-version-id`，退化为 ETag）。它让「同名对象被覆盖」可被发现。
 */
export interface UploadCompletionRequest {
  object_version: string
  etag?: string | null
  size_bytes: number
  sha256: string
  command_id?: string | null
}

/**
 * `AS-09` 返回（202 受理，**不是「已解析」**）。
 *
 * `verified_source` 就是诚实的校验依据：
 * - `head`：服务端读到对象元数据、大小已比对
 * - `unknown`：`head_object` 返回 None（无法确认，不是「不存在」），
 *   按客户端声明登记但**明确标注未核实**
 */
export interface UploadCompletionView {
  upload_intent_id: string
  object_id: string
  /** 后端固定返回 `ready`（清单已 pending → active）。 */
  status: string
  verified_source: string
}

// ---------------------------------------------------------------------------
// plan 模块：计划 / 内容项 / 脚本修订 / 确认 / 回退（PL-01 ~ PL-10）
//
// 字段来源是后端白名单模型（`extra="forbid"`，多一个字段就 422）：
// - `plan/api/routes/plans.py`: PlanView / CreatePlanRequest /
//   UpdatePlanRequest / GenerationRequest / ExportRequest / RunAccepted
// - `plan/api/routes/contents.py`: ContentItemView / RevisionSummary /
//   CreateRevisionRequest / RevisionCreated / ConfirmationRequest /
//   ConfirmationResult / ReversionRequest / ReversionAccepted
// - `plan/api/routes/scripts.py`: ScriptRevisionView（PL-07 完整正文）
//
// 三个必须记住的事实（`03` PL-03/04/05/06）：
// 1. **`content_item` 上没有「脚本内容」字段**——正文只在 `script_revisions`。
//    所以「编辑脚本」= POST 一条新修订，不是 PATCH 内容项。
// 2. `date` 落 JSON 是 `YYYY-MM-DD` 字符串，`datetime` 是 ISO-8601。
// 3. `budget` 是十进制**字符串**（不转 float，避免精度丢失）。
// ---------------------------------------------------------------------------

export type PlanStatus = 'draft' | 'generating' | 'ready' | 'confirmed' | 'failed' | 'archived'

/** 后端仓储的 `PRODUCT_STAGES` 白名单。 */
export const PRODUCT_STAGES = ['launch', 'growth', 'mature', 'decline'] as const

/** 后端 `CONTENT_TYPES` 白名单（日历条目的内容形态）。 */
export const CONTENT_TYPES = ['video', 'image', 'article', 'audio', 'live', 'other'] as const

/** `PL-01` 计划视图。 */
export interface PlanView {
  plan_id: string
  product_stage: string
  audience: string
  scenes: string[]
  selling_points: string[]
  content_style: Record<string, unknown>
  platforms: string[]
  plan_period: string
  period_start: string | null
  period_end: string | null
  status: PlanStatus | string
  budget: string | null
  pricing_currency: string | null
  knowledge_ids: string[]
  brand_constraints: string | null
  custom_fields: Record<string, unknown>
  workflow_run_id: string | null
  /** CAS 版本号：所有写操作都要 `If-Match: <revision>`。 */
  revision: number
  confirmed_at: string | null
  created_at: string
  updated_at: string
}

/** `PL-01` POST：四必填（product_stage / audience / selling_points / plan_period）。 */
export interface CreatePlanRequest {
  product_stage: string
  audience: string
  selling_points: string[]
  plan_period: string
  scenes?: string[]
  content_style?: Record<string, unknown>
  platforms?: string[]
  period_start?: string | null
  period_end?: string | null
  /** 预算与币种**成对**，只给一个会被后端拒。 */
  budget?: string | null
  pricing_currency?: string | null
  knowledge_ids?: string[]
  brand_constraints?: string | null
  command_id?: string | null
}

/** `PL-01` PATCH：`plan_id` 在 body（契约就是 `PATCH /plans`，不带 `{id}`）。 */
export interface UpdatePlanRequest {
  plan_id: string
  audience?: string
  scenes?: string[]
  selling_points?: string[]
  content_style?: Record<string, unknown>
  platforms?: string[]
  plan_period?: string
  period_start?: string | null
  period_end?: string | null
  budget?: string | null
  pricing_currency?: string | null
  custom_fields?: Record<string, unknown>
  brand_constraints?: string | null
}

/** `PL-03` 内容项视图（**不含脚本正文**）。 */
export interface ContentItemView {
  content_id: string
  plan_id: string
  schedule_date: string
  content_type: string
  title: string | null
  status: string
  /** 当前生效版本（生产读的是它）。 */
  current_script_revision_id: string | null
  /** 用户最后一次确认的版本；与 current 不同即「需重新确认」。 */
  confirmed_script_revision_id: string | null
  requires_reconfirmation: boolean
  revision: number
  updated_at: string
}

/** `PL-03` PATCH：只开放排期/类型/标题，且必须带 `If-Match`。 */
export interface UpdateContentItemRequest {
  schedule_date?: string
  content_type?: string
  title?: string | null
}

/** `PL-09` POST：手动新增条目（服务端建 draft，不伪造确认、不触发生成）。 */
export interface CreateContentItemRequest {
  plan_id: string
  schedule_date: string
  content_type?: string
  title?: string | null
  command_id?: string | null
}

/** `PL-04` GET：修订列表项——**不含正文**（正文走 PL-07）。 */
export interface RevisionSummary {
  script_revision_id: string
  version_no: number
  title: string
  status: 'draft' | 'ready' | 'confirmed' | 'superseded' | string
  confirmed_by: string | null
  confirmed_at: string | null
  created_at: string
}

/** `PL-04` POST：新增修订。注意字段名是 `source_hash`/`input_payload`，不是 `input_hash`。 */
export interface CreateRevisionRequest {
  title: string
  script: string
  storyboard?: unknown[] | Record<string, unknown> | null
  bgm_suggestion?: string | null
  cover_suggestion?: string | null
  source_service?: string | null
  source_version_id?: string | null
  /** 上游来源指纹（如 AI 生成稿），落库 `input_hash`。 */
  source_hash?: string | null
  input_payload?: Record<string, unknown>
  command_id?: string | null
}

/** `PL-04` POST 结果：`status` 恒为 `draft`，**确认前不可生产**。 */
export interface RevisionCreated {
  content_id: string
  script_revision_id: string
  version_no: number
  status: string
  requires_reconfirmation: boolean
  note: string
  /** 本次创建的这一版的**内容**指纹（与 `PL-07` 重算值同源），可直接用于确认。 */
  content_hash: string
}

/** `PL-07` 完整修订（只读；GET 不会创建版本）。 */
export interface ScriptRevisionView {
  script_revision_id: string
  content_id: string
  version_no: number
  title: string
  script: string
  storyboard: unknown[] | Record<string, unknown> | null
  bgm_suggestion: string | null
  cover_suggestion: string | null
  /** **生成输入**指纹（这一版是用什么输入生成的），不是内容指纹。 */
  input_hash: string | null
  /**
   * **内容**指纹（`sha256(json({title,script,storyboard}))` 的 hex）。
   *
   * `PL-05` 确认时比对的就是它——**原样回传，不要自己算**：它依赖 Python
   * `json.dumps` 的浮点表示与键序，跨语言无法保证逐字节一致
   * （`3.0`/`1e16`/`1e-7` 实测分叉），自算会让含浮点分镜的脚本确认失败。
   */
  content_hash: string
  source_service: string | null
  source_version_id: string | null
  status: string
  confirmed_by: string | null
  confirmed_at: string | null
  revision: number
  created_at: string
  updated_at: string
}

/**
 * `PL-05` 确认请求。
 *
 * `input_hash` 是**内容指纹**（服务端重算 `sha256(title|script|storyboard)`
 * 与它比对，不一致直接 409）。它防的是「用户看到 A 版、点下去却批准 B 版」，
 * 所以前端必须用**屏幕上渲染的那一份内容**算出来，不能抄 PL-07 的
 * `input_hash`（那是生成输入指纹，语义不同，抄过来必然 409）。
 */
export interface ConfirmationRequest {
  script_revision_id: string
  input_hash?: string | null
}

/** `PL-05` 结果：`confirmed_hash` 是本次落库的内容指纹。 */
export interface ConfirmationResult {
  content_id: string
  script_revision_id: string
  confirmed_hash: string
  requires_reconfirmation: boolean
  status: string
}

/** `PL-06` 回退请求：只带原因，`If-Match` 在请求头。 */
export interface ReversionRequest {
  reason?: string | null
  command_id?: string | null
}

/** `PL-06` 结果：回退会**新建草稿**，`requires_reconfirmation` 恒为 true。 */
export interface ReversionAccepted {
  content_id: string
  script_revision_id: string
  requires_reconfirmation: boolean
  accepted: boolean
  note: string
}

/** `PL-02` / `PL-08`：202 受理（**只表示受理，不代表完成**）。 */
export interface RunAccepted {
  plan_id: string
  run_id: string
  run_type: string
  status: string
  accepted: boolean
  note: string
}

// ---------------------------------------------------------------------------
// run 观测（`03` §3 / §11）——FE-04B
//
// `GET /api/v1/{owner}/runs/{run_id}`            → RunSnapshot
// `GET /api/v1/{owner}/runs/{run_id}/events`     → text/event-stream
//
// 字段来源：`backend/src/sparkrise/common/contracts/run_refs.py: RunSnapshot`
// 与 `app/run_observation.py`（两者都是 `extra="forbid"`，多一个字段就 422）。
// ---------------------------------------------------------------------------

/** `{owner}`：有 workflow 五件套或资源型受理兜底的 5 个域。 */
export type RunOwner = 'plan' | 'production' | 'viral' | 'conversation' | 'account'

/**
 * 观测层快照：只回答「跑到哪了、成没成」。
 *
 * **不含业务结果**——结果去各自读接口取（`03` §11「不返回私有永久URL」）。
 * 所以这里没有 `output_url` 之类字段，页面也不能指望它。
 */
export interface RunSnapshot {
  owner_service: string
  run_id: string
  /** 原样透传后端状态串（还有 `awaiting_approval`/`reconciling` 等业务态）。 */
  status: string
  run_type: string | null
  /** run 型取最近一个已执行步骤的 `step_key`，不保证是白名单值。 */
  stage: string | null
  /** 0-100，按已消费步骤估算，**不是时间估算**。 */
  progress: number
  /** 续流游标：`events` 从 `seq > last_event_seq` 继续才不重复。 */
  last_event_seq: string | number
  revision: number
  error_code: string | null
  /** 终态后服务端发完最后一帧即关流。 */
  terminal: boolean
  created_at: string | null
  updated_at: string | null
}

/**
 * `PR-03` 产物详情（业务投影，和观测层分开取）。
 *
 * 来源：`production/api/routes/tasks.py: GenerationTaskDetail`。
 * 页面只用它补「成本/账单状态/来源版本」这类**观测层刻意不拼**的信息，
 * 取不到也不影响进度观测。
 */
export interface GenerationTaskDetail {
  task_id: string
  workflow_run_id: string
  content_id: string
  mode: string
  ratio: string
  voice: string | null
  bgm: string | null
  target_duration: number
  material_preference: string
  avatar_id: string | null
  knowledge_ids: string[]
  status: string
  stage: string
  progress: number
  error_code: string | null
  audit_status: string
  /** `reserved`（已冻结）/`settled`（已结算）/`released`（已释放）。 */
  billing_state: string
  cost_points: number
  artifact_id: string | null
  script_revision_ref: string | null
  input_hash: string | null
  model_version_id: string | null
  script_snapshot: Record<string, unknown>
  source_snapshot: Record<string, unknown>
  revision: number
  created_at: string
  finished_at: string | null
}

// ---------------------------------------------------------------------------
// account 报价（AC-12）+ production 生成任务提交（PR-01 ~ PR-02）——FE-04A
//
// 字段来源是后端 `extra="forbid"` 的模型，不是猜：
// - `account/api/routes/points_quotes.py`: PointsQuoteRequest / QuoteView
// - `production/api/routes/tasks.py`: Quote / CreateGenerationTaskRequest /
//   GenerationTaskAccepted（`07b90fc` 起含 owner_service/run_id/status_url/
//   events_url）/ GenerationTaskSummary / GenerationTaskListResponse
//
// `GenerationTaskDetail` 已由 FE-04B 的 run 观测段追加，这里不重复定义。
// ---------------------------------------------------------------------------

/** AC-12 请求：`input_hash` 参与签名，换输入就是另一份报价。 */
export interface PointsQuoteRequest {
  action: string
  mode?: string | null
  /** 客户端对本次输入做的摘要（1~128 字符）。 */
  input_hash: string
  model_version_id?: string | null
  parameters?: Record<string, unknown> | null
}

/** AC-12 响应：`cost_points` / `pricing_policy_id` **只由服务端填**。 */
export interface PointsQuoteView {
  quote_id: string
  action: string
  cost_points: number
  pricing_policy_id: string
  input_hash: string
  model_version_id: string | null
  expires_at: string
  signature: string
}

/**
 * PR-01 的报价确认片段——**不是** AC-12 的签名报价。
 *
 * 后端 `tasks.py: Quote` 只认这三个键；把 AC-12 的 `signature` 塞进来会被
 * `extra="forbid"` 直接 422。
 */
export interface GenerationQuote {
  pricing_policy_id: string
  quoted_points: number
  quote_id?: string | null
}

/** PR-01 创建生成任务（`tenant/workspace/library` 一律不从 body 取）。 */
export interface CreateGenerationTaskRequest {
  content_id: string
  /** 必填：显式 Prompt 也不能绕过已确认脚本版本。 */
  script_revision_id: string
  explicit_prompt?: string | null
  script_snapshot?: Record<string, unknown>
  source_snapshot?: Record<string, unknown>
  mode: string
  ratio?: string
  voice?: string | null
  bgm?: string | null
  target_duration?: number
  material_preference?: string
  avatar_id?: string | null
  knowledge_ids?: string[]
  asset_refs?: Array<Record<string, unknown>>
  model_version_id?: string | null
  prompt_version_id?: string | null
  workflow_version_id?: string | null
  quote: GenerationQuote
  command_id?: string | null
}

/**
 * PR-01 已受理（202）。**只表示已排队，不代表视频已生成。**
 *
 * `status_url` / `events_url` 由服务端给（`03` §11）——前端**不拼**
 * `/runs/{id}`：那样后端一改路由就会静默失效。
 */
export interface GenerationTaskAccepted {
  task_id: string
  workflow_run_id: string
  status: string
  cost_points: number
  points_reservation_id: string | null
  revision: number
  accepted: boolean
  note: string
  owner_service: string
  run_id: string
  status_url: string
  events_url: string
}

/** PR-02 任务列表投影（**不含任何私有 URL**）。 */
export interface GenerationTaskSummary {
  task_id: string
  content_id: string
  mode: string
  ratio: string
  status: string
  progress: number
  cost_points: number
  artifact_id: string | null
  has_output: boolean
  error_code: string | null
  created_at: string
  finished_at: string | null
  revision: number
}

/** PR-02 游标分页：`next_cursor === null` 即到底。 */
export interface GenerationTaskListResponse {
  items: GenerationTaskSummary[]
  next_cursor: string | null
}

// ---------------------------------------------------------------------------
// production 编辑版本 / asset 产物（FE-05B `/products` 成品页）
//
// 字段来源（不是猜）：
// - `production/api/routes/edits.py`: EditVersionSummary / EditVersionListResponse
// - `asset/api/routes/artifacts.py`: ArtifactView / DownloadGrantView / ExportAcceptedView
// 四个 View 都是 `extra="forbid"`，多一个字段就 422——逐字段对齐。
// ---------------------------------------------------------------------------

/**
 * PR-09 编辑版本**列表投影**（不含 `tracks`/`subtitles` 等大字段）。
 *
 * `artifact_id` 可能是 `null`：草稿版本尚未渲染出片，所以它不能当主键用。
 * `timeline_hash` 由后端把二进制哈希转成 hex 后才给（前端拿到的是字符串）。
 */
export interface EditVersionSummary {
  edit_id: string
  task_id: string
  version_no: number
  status: string
  is_draft: boolean
  parent_edit_id: string | null
  timeline_hash: string | null
  artifact_id: string | null
  created_at: string
}

/** PR-09 游标分页：`next_cursor === null` 即到底。 */
export interface EditVersionListResponse {
  items: EditVersionSummary[]
  next_cursor: string | null
}

/**
 * AS-26 产物（成品的对象元数据）。
 *
 * `revision` 是 PATCH 的 `If-Match` 依据，**必须每次现取**：拿列表里的旧
 * 值去归档，并发下会被 409 REVISION_CONFLICT 拒绝。
 * 注意这里**没有**任何 URL——下载地址只能由 AS-27 现签（见 `DownloadGrantView`）。
 */
export interface ArtifactView {
  artifact_id: string
  library_id: string
  business_node_id: string
  content_id: string | null
  task_id: string | null
  version_no: number
  status: string
  archived: boolean
  file_key: string
  cover_key: string | null
  ai_label: boolean
  model_version_id: string | null
  producer_service: string
  producer_run_id: string | null
  producer_attempt_id: string | null
  edit_version_ref: string | null
  object_id: string | null
  revision: number
  created_at: string
  updated_at: string
}

/**
 * AS-27 短签名下载授权（201）。
 *
 * **只返回、不落库**（`03` §2「每次重新授权和许可校验后签名，URL 不写业务表」）。
 * 所以前端也**不缓存**它：存进 localStorage 等于把临时凭据变成永久凭据。
 * `expires_at` 由签名器给；不要自己推算 TTL，也不要展示倒计时。
 */
export interface DownloadGrantView {
  download_url: string
  object_key: string
  expires_at: string
  purpose: string
}

/**
 * AS-28 导出已受理（202，`status='pending'`）。
 *
 * **没有** `status_url`：后端尚未提供导出记录查询接口，所以前端只能显示
 * 「导出中」，不能显示「已导出」——也就不能把 `record_id` 当成结果地址。
 */
export interface ExportAcceptedView {
  record_id: string
  status: string
  accepted: boolean
  idempotent: boolean
  formats: string[]
}

/** `AC-11` 积分账户（`total / reserved / available`，单位点）。 */
export interface PointsAccountView {
  points_account_id: string
  scope_kind: string
  scope_key: string
  total_points: number
  reserved_points: number
  available_points: number
  revision: number
}

// ---------------------------------------------------------------------------
// production 编辑版本详情 / 写请求（`PR-04`~`PR-09`）——FE-05A
//
// 列表投影 `EditVersionSummary` / `EditVersionListResponse` 由 FE-05B 段落
// 先定义（同一契约），此处**不重复声明**，只补详情与写请求。
//
// 字段来源：`backend/src/sparkrise/modules/production/api/routes/edits.py`
// （全部 `extra="forbid"`，多一个字段就 422）。
//
// `tracks` 在后端是 `list[Any]`：**没有固定 JSON schema 声明**（DDL 只要求
// 「版本化 JSON schema 验证」）。所以前端只读它认识的少量键（见
// `features/edit-timeline/timeline.ts`），其余字段原样透传、不丢。
// ---------------------------------------------------------------------------

/** `PR-05` GET/PATCH 响应：编辑版本全量（**GET 不会创建版本**）。 */
export interface EditVersionView {
  edit_id: string
  task_id: string
  version_no: number
  status: string
  is_draft: boolean
  edited_script: string | null
  tracks: unknown[]
  style_params: Record<string, unknown>
  subtitles: unknown[]
  voice: string | null
  bgm: string | null
  timeline_hash: string | null
  parent_edit_id: string | null
  artifact_id: string | null
  has_output: boolean
  /** CAS 修订号：PATCH/确认都要用它做 `If-Match`。 */
  revision: number
  created_at: string
  updated_at: string
}

/** `PR-04` 建版本请求。**只有用户点「创建版本」时才发**。 */
export interface CreateEditVersionRequest {
  task_id: string
  parent_edit_id?: string | null
  edited_script?: string | null
  replaced_clips?: unknown[]
  subtitles?: unknown[]
  tracks?: unknown[]
  style_params?: Record<string, unknown>
  voice?: string | null
  bgm?: string | null
  timeline_schema_version?: string
  source_snapshot?: Record<string, unknown>
  command_id?: string | null
}

/** `PR-05` PATCH 只接受这三项（轨道/样式/字幕同一次 CAS）。 */
export interface UpdateEditVersionRequest {
  tracks?: unknown[]
  style_params?: Record<string, unknown>
  subtitles?: unknown[]
}

/** `PR-06` 确认：`input_hash` 就是 `timeline_hash`（服务端算的，前端原样回传）。 */
export interface EditConfirmationRequest {
  input_hash: string
  command_id?: string | null
}

/** `PR-07` 镜头重生成：`parent_edit_revision` 必须是**用户当前看到的那一版**。 */
export interface ShotRegenerationRequest {
  shot_id: string
  parent_edit_revision: number
  regen_prompt?: string | null
  model_version_id?: string | null
  pricing_policy_id?: string | null
  quoted_points?: number
  command_id?: string | null
}

/** `PR-08` 音频重生成：`expected_revision` 是 worker 应用前的闸门。 */
export interface AudioRegenerationRequest {
  kind: 'voice' | 'bgm'
  expected_revision: number
  voice?: string | null
  bgm?: string | null
  pricing_policy_id?: string | null
  quoted_points?: number
  command_id?: string | null
}

/** `edits.py: RunAccepted`：子 run 已受理（202），**不代表画面/音频已更新**。 */
export interface EditRunAccepted {
  edit_id: string
  run_id: string
  run_type: string
  status: string
  accepted: boolean
  note: string
  owner_service: string
  status_url: string
  events_url: string
}

// ---------------------------------------------------------------------------
// distribution 模块：平台账号 / 发布任务 / 查单 / 转导出 / 候选文案（FE-06A）
//
// 字段来源不是猜，而是后端模型（2026-12-11 实读）：
// - `distribution/api/routes/platforms.py`：PlatformAccountView / BindRequest /
//   BindView / RevokeRequest / RevokeView / SyncPolicyRequest
// - `distribution/api/routes/publishing.py`：PublishTarget / PublishBatchRequest /
//   PublishTaskView / PublishBatchResponse / PublishTaskListResponse /
//   ReconciliationRequest|View / ManualExportRequest|View / CaptionRequest|View
//
// 两处与 `03` 文字不同，按实现为准：
// 1. `GET /platform-accounts` 返回 `{items}`（**裸列表**，不是 Page、无 cursor）；
// 2. `POST /publish-tasks` 返回一批 `tasks`，每个平台**一条**独立子任务。
// ---------------------------------------------------------------------------

/** DS-01 平台账号视图。**没有 secret_ref / key_id / ciphertext**（后端列白名单）。 */
export interface PlatformAccountView {
  pa_id: string
  platform: string
  /** 平台侧账号标识（不是本系统账号） */
  external_account_id: string
  /** unauthorized / authorized / expired / revoked */
  auth_status: string
  auth_expire: string | null
  sync_frequency: string
  sync_status: string
  /** HH:MM（后端把 TIME 列统一成字符串） */
  sync_time_of_day: string
  timezone: string
  api_available: boolean
  rpa_enabled: boolean
  scopes: string[]
  credential_version: number
  /** CAS 修订号：撤权 / 改策略都要回传 `If-Match` */
  revision: number
  created_at: string
}

/** DS-01 GET：裸列表（后端 `PlatformAccountListResponse`）。 */
export interface PlatformAccountListResponse {
  items: PlatformAccountView[]
}

/**
 * DS-01 POST：受控授权启动。
 *
 * `secret_ref` / `key_id` 是**只写**的「凭据引用」，不是凭据本身：
 * 平台 token 存进密钥系统，前端只提交「去哪取」。
 */
export interface BindPlatformAccountRequest {
  platform: string
  external_account_id: string
  secret_ref: string
  key_id: string
  auth_expire?: string | null
  scopes?: string[]
  sync_frequency?: string
  sync_time_of_day?: string
  timezone?: string
  api_available?: boolean
  rpa_enabled?: boolean
}

/** DS-01 POST 响应（202：授权校验在后台执行）。 */
export interface BindPlatformAccountView {
  pa_id: string
  auth_status: string
  status: string
  note: string
}

/** DS-02 撤权请求：`confirm` 必须为 true（后端否则 422）。 */
export interface RevokePlatformAccountRequest {
  confirm: boolean
  reason_code?: string | null
}

/** DS-02 撤权响应（200 表示此前已撤销、未重复执行）。 */
export interface PlatformAccountRevocationView {
  pa_id: string
  auth_status: string
  accepted: boolean
  note: string
}

/** DS-07 同步策略（只登记频率，不排产）。 */
export interface SyncPolicyRequest {
  sync_frequency: string
  sync_time_of_day: string
  timezone: string
}

/** DS-03 单平台发布目标：账号 + 冻结的产物版本 + 文案 + 排期。 */
export interface PublishTarget {
  platform_account_id: string
  artifact_id: string
  artifact_revision: number
  title?: string | null
  description?: string | null
  tags?: string[]
  cover_key?: string | null
  ratio?: string | null
  schedule_time?: string | null
  schedule_tz?: string
  /** 批准时的输入指纹（max 64）：证明外发内容与批准内容一致 */
  approved_hash: string
}

/** DS-03 一次外发意图（`confirmed` 必须 true，后端否则 422）。 */
export interface PublishBatchRequest {
  content_id: string
  batch_id: string
  batch_input_hash: string
  confirmed: boolean
  targets: PublishTarget[]
  command_id?: string | null
}

/**
 * DS-04 单平台子任务。
 *
 * `outcome_state` 是**平台侧真实结果**：unknown/confirmed/failed/rejected。
 * 初始值就是 `unknown`——入队不等于发出去了。
 */
export interface PublishTaskView {
  publish_id: string
  platform: string
  platform_account_id: string
  /** 被外发的规划内容条目（`03` DS-03 的 `content_id`）。 */
  content_id: string
  batch_id: string
  /** 任务携带的标题（没填就是 null，不代表「无标题作品」）。 */
  title: string | null
  /** 发布命令号：`DS-05` 对账的 `original_command_id` 就是它。 */
  publish_command_id: string
  /** 工作流状态（queued/publishing/succeeded/failed…） */
  status: string
  /** 平台结果（unknown/confirmed/failed/rejected） */
  outcome_state: string
  artifact_id: string
  artifact_revision: number
  revision: number | null
  published_url: string | null
  /** 平台适配器/执行器给出的真实错误码（可能是类名，如 `PortNotConfiguredError`）。 */
  error_code: string | null
  /** 本平台独立 run 的观测句柄（`GET /api/v1/distribution/runs/{id}`）。 */
  workflow_run_id: string
  created_at: string | null
}

/** DS-03 响应：每平台一条 tasks。 */
export interface PublishBatchResponse {
  batch_id: string
  batch_input_hash: string
  tasks: PublishTaskView[]
  accepted: boolean
  note: string
}

/** DS-04 列表：`summary` 含聚合的部分成功与是否允许整批重发。 */
export interface PublishTaskListResponse {
  items: PublishTaskView[]
  summary: {
    total: number
    by_status: Record<string, number>
    by_outcome: Record<string, number>
    partial_success: boolean
    resend_allowed: boolean
  }
  next_cursor: string | null
}

/** DS-05 查单请求：只对账，不重发。 */
export interface ReconciliationRequest {
  original_command_id: string
  reason_code: string
}

/** DS-05 响应（202，status 恒为 reconciling）。 */
export interface ReconciliationView {
  publish_id: string
  status: string
  accepted: boolean
  note: string
}

/** DS-06 转手动导出（导出成功 ≠ 平台已发布）。 */
export interface ManualExportRequest {
  artifact_revision: number
  format: 'mp4' | 'zip' | 'pdf'
}

/** DS-06 响应（202）。 */
export interface ManualExportView {
  publish_id: string
  mode: string
  status: string
  accepted: boolean
  note: string
}

/** DS-08 候选文案请求（只读候选，不外发）。 */
export interface CaptionRequest {
  artifact_id: string
  artifact_revision: number
  platforms: string[]
  style: string
  model_version_id: string
  quote_id: string
}

/**
 * 候选文案。后端字段是 `list[Any]`，当前实现恒为空数组（异步 run 产出），
 * 所以这里按「可能带 platform/title/description」做**防御性**读取，
 * 不假定结构、也不伪造候选。
 */
export interface CaptionCandidate {
  platform?: string
  title?: string
  description?: string
  [key: string]: unknown
}

/** DS-08 响应（202，`candidates` 可能为空）。 */
export interface CaptionView {
  request_id: string
  status: string
  candidates: CaptionCandidate[]
  note: string
}

// ---------------------------------------------------------------------------
// insight 模块：指标导入 / 同步 / 观察 / 报告 / 建议（IN-01 ~ IN-07）
//
// 字段来源是后端白名单，不是猜：
// - `insight/api/routes/metrics.py`（ImportRequest / ImportView / RowErrorView /
//   RowErrorListResponse / SyncRequest / SyncView / ObservationView /
//   ObservationListResponse）
// - `insight/api/routes/reports.py`（ReportRequest / ReportCreatedView /
//   ReportView / ApplyRequest / ApplyView）
// 全部 `extra="forbid"`，多一个字段就 422。
// ---------------------------------------------------------------------------

/** IN-05 `report_type` 的合法值（后端 `Literal[...]` 逐字抄）。 */
export const REPORT_TYPE = {
  CONTENT_PERFORMANCE: 'content_performance',
  ACCOUNT_DIAGNOSIS: 'account_diagnosis',
  COMPETITOR_ANALYSIS: 'competitor_analysis',
  TREND_FORECAST: 'trend_forecast',
  ATTRIBUTION: 'attribution',
  CUSTOM: 'custom',
} as const

export type ReportType = (typeof REPORT_TYPE)[keyof typeof REPORT_TYPE]

export const REPORT_TYPE_VALUES: readonly ReportType[] = Object.values(REPORT_TYPE)

export const REPORT_TYPE_LABEL: Readonly<Record<ReportType, string>> = {
  content_performance: '单条内容效果',
  account_diagnosis: '账号诊断',
  competitor_analysis: '竞品对比',
  trend_forecast: '趋势预测',
  attribution: '归因分析',
  custom: '自定义',
}

/** 重导模式：只有 `correction` 表示「同 hash 也允许再导」。 */
export type MetricImportMode = 'incremental' | 'full' | 'correction'

export type MetricImportFormat = 'csv' | 'xlsx' | 'json'

/** IN-01 请求体。`file_key`/`object_id` 来自私有直传（AS-08/09）。 */
export interface MetricImportRequest {
  file_key: string
  object_id: string
  format: MetricImportFormat
  schema_version: string
  source_platform: string
  source_account_ref?: string | null
  caliber_version: string
  mode?: MetricImportMode
  command_id?: string | null
}

/**
 * IN-01 响应（202 受理 / 200 去重命中）。
 *
 * **没有成功行数**：`success_rows`/`error_rows` 在库里，但接口没暴露。
 * 所以页面不能编一个「成功 N 行」，只能读 `deduplicated` 与行错误。
 */
export interface MetricImportView {
  import_id: string
  status: string
  revision: number
  deduplicated: boolean
  note: string
}

/** IN-02 行错误：只回 `safe_detail`（不含原始数据值）。 */
export interface MetricRowErrorView {
  row_error_id: string
  row_no: number
  column_name: string
  error_code: string
  safe_detail: string
  status: string
  created_at: string
}

/** IN-02 是**游标分页**：`next_cursor` 是上一页最后的 `row_no`。 */
export interface MetricRowErrorList {
  items: MetricRowErrorView[]
  next_cursor: number | null
}

/** IN-03 同步意图（窗口 `end > start`，否则后端 400）。 */
export interface MetricSyncRequest {
  platform: string
  platform_account_ref: string
  sync_type: string
  window_start: string
  window_end: string
  cursor_ref?: string | null
  command_id?: string | null
}

export interface MetricSyncView {
  sync_id: string
  status: string
  revision: number
}

/**
 * IN-04 一条指标观察。
 *
 * `counts` 是**自由结构**（后端 `dict[str, Any]`，没有固定键名），所以比率
 * 的分子/分母只能由前端按真实出现的键去选，不能假定 `impressions` 一定在。
 * 金额是十进制字符串（不是浮点），币种可能为空。
 */
export interface MetricObservationView {
  observation_id: string
  content_id: string
  platform: string
  platform_account_ref: string
  data_source: string
  metric_date: string
  window_start: string
  window_end: string
  caliber_version: string
  counts: Record<string, unknown>
  spend: string | null
  revenue: string | null
  currency: string | null
  public_metrics: Record<string, unknown> | null
}

/** IN-04 响应：**没有游标**（只有 `items` + `caliber_version`）。 */
export interface MetricObservationList {
  items: MetricObservationView[]
  caliber_version: string | null
}

/** IN-05 请求体。 */
export interface InsightReportRequest {
  report_type: ReportType
  target_id: string
  content_id?: string | null
  date_from: string
  date_to: string
  caliber_version?: string | null
  model_version_id?: string | null
  prompt_version_id?: string | null
  template_id?: string | null
  command_id?: string | null
}

/** IN-05 响应（202）：`evidence_status=insufficient` 时结论留空。 */
export interface InsightReportCreatedView {
  report_id: string
  status: string
  evidence_status: string
  data_hash: string
  note: string
}

/**
 * IN-06 报告详情。
 *
 * `evidence` 后端是 `list[Any]`（AI 回填，结构不固定），前端只做防御式展示；
 * `conclusion` 为 null 就是「没有结论」（数据不足），不能编一句话顶上。
 */
export interface InsightReportView {
  report_id: string
  report_type: string
  target_id: string
  conclusion: string | null
  evidence_status: string
  evidence: unknown[]
  data_hash: string | null
  model_version_id: string | null
  prompt_version_id: string | null
  result_schema_version: string
  revision: number
  created_at: string
}

/** IN-07 采纳建议（跨域命令：改的是 plan）。 */
export interface SuggestionApplyRequest {
  target_plan_id: string
  expected_plan_revision: number
  command_id?: string | null
  reason?: string | null
}

/** IN-07 响应（202）：`accepted=true` 但 `applied=false`——plan 确认后才算应用。 */
export interface SuggestionApplyView {
  suggestion_id: string
  status: string
  accepted: boolean
  applied: boolean
  command_id: string
  note: string
}

// ---------------------------------------------------------------------------
// viral 模块：爆款导入 / 结构分析 / 仿写版本 / 确认 / 交接生产（`VR-01`~`VR-09`）
//
// 字段来源不是猜，是后端实现：
// `backend/src/sparkrise/modules/viral/api/routes/viral.py`（全部
// `extra="forbid"`，多一个字段就 422；响应也不含 `rights_declaration` 原文，
// 只含 `rights_declared` 布尔）。
//
// 注意两处**不能想当然**：
// - `ViralVersionPage.next_cursor` 是 `version_no`（整数），与素材列表的
//   不透明字符串游标**不是同一种游标**，所以这里不复用 `Page<T>`。
// - `ViralVersionSummaryView` **没有 `viral_id`**（列表按 viral_id 查，不必重复），
//   全量字段只在 `ViralVersionView` 里。
// ---------------------------------------------------------------------------

/** `ImportItemRequest.import_type`。`object` 需要服务端已存在的对象 ID。 */
export type ViralImportType = 'url' | 'text' | 'object'

/** `VR-01` / `VR-02`：爆款素材 + 结构拆解结果。 */
export interface ViralItemView {
  viral_id: string
  library_id: string
  business_node_id: string
  import_type: string
  source_url: string | null
  /** 结构拆解结果（异步 run 产出）；未就绪时是 `{status:'pending_analysis'}`。 */
  structure: Record<string, unknown>
  /** 钩子列表（结构自由，前端只做结构化展示）。 */
  hooks: unknown[]
  adapted_script: string | null
  status: string
  /** 降级说明（哪些分析步骤没跑成）。 */
  degrades: unknown[]
  compliance_confirmed: boolean
  infringement_risk: boolean
  rights_declared: boolean
  source_revision: number
  source_hash: string | null
  current_version_id: string | null
  error_code: string | null
  deleted_at: string | null
  created_at: string
  revision: number
}

/** `VR-06`：素材历史（游标 `after_seq` 是不透明串，原样回传）。 */
export interface ViralItemPage {
  items: ViralItemView[]
  next_cursor: string | null
}

/** `VR-07` 列表项：**没有 viral_id**，也**没有 adapted_script**（正文要读详情）。 */
export interface ViralVersionSummaryView {
  version_id: string
  version_no: number
  status: string
  write_style: string
  producible: boolean
  confirmed_at: string | null
  created_at: string
}

/** `VR-07`：`next_cursor` 就是本批最后一行的 `version_no`。 */
export interface ViralVersionPage {
  items: ViralVersionSummaryView[]
  next_cursor: number | null
}

/** `VR-04` / `VR-08`：不可变仿写版本（含生成证据快照）。 */
export interface ViralVersionView {
  version_id: string
  viral_id: string
  version_no: number
  adapted_script: string
  write_style: string
  target_platform: string
  producible: boolean
  status: string
  confirmed_by: string | null
  confirmed_at: string | null
  model_version_id: string | null
  knowledge_ids: string[]
  /** 「这一版用什么输入生成的」不可变证据（含 rewrite_output 摘要）。 */
  source_snapshot: Record<string, unknown>
  created_at: string
  revision: number
}

/** `VR-01` 请求。`rights_declaration` **必填**（后端空字典直接 400）。 */
export interface ImportViralItemRequest {
  import_type: ViralImportType
  business_node_id: string
  rights_declaration: Record<string, unknown>
  source_url?: string | null
  source_key?: string | null
  source_text?: string | null
  source_object_id?: string | null
  compliance_confirmed?: boolean
}

/** `VR-03` 请求。`input_hash` 是客户端对本次改写输入的摘要（审计/幂等）。 */
export interface ViralRewriteRequest {
  write_style: string
  target_platform: string
  variants_count?: number
  knowledge_ids?: string[]
  model_version_id?: string | null
  input_hash: string
}

/** `VR-03` 202 回执：**「已受理」而不是「已生成」**。 */
export interface ViralRewriteAccepted {
  viral_id: string
  request_id: string
  status: string
  variants_count: number
  item_url: string
  versions_url: string
  owner_service: string
  run_id: string
  status_url: string
  events_url: string
}

/** `VR-04` 请求：`version_hash` 与服务端重算的文案指纹比对（允许前缀）。 */
export interface ViralConfirmationRequest {
  version_hash: string
  compliance_confirmed: boolean
}

/** `VR-05` 请求：`quote` 必须是服务端下发的有效报价，前端不自己造点数。 */
export interface ViralHandoffRequest {
  quote: Record<string, unknown>
  confirmed: boolean
}

/** `VR-05` 202 回执：交接**已受理**，生产任务由 production 域派生。 */
export interface ViralHandoffAccepted {
  vv_id: string
  viral_id: string
  version_id: string | null
  status: string
  task_id: string | null
  item_url: string
  owner_service: string
  run_id: string
  status_url: string
  events_url: string
}

// ---------------------------------------------------------------------------
// account 邀请领取（AC-17）——FE-07A
//
// 字段来源：`backend/src/sparkrise/modules/account/api/routes/invitations.py`
// （`InvitationClaimRequest` / `InvitationClaimResult`，两者都是
// `extra="forbid"`，多一个字段就 422）。
// ---------------------------------------------------------------------------

/**
 * `AC-17` 请求。
 *
 * `proof_kind` 只有两种，且**不是客户端选角色**：
 * - `password`：邀请对应的是一个**新账号**，带着新口令来，服务端同事务建号
 * - `session`：邀请对应的是一个**既有账号**，用当前会话证明「我就是那个人」
 *
 * 没有 `account_id` / `tenant_id` / `role_code`：邀请对象、租户、角色
 * 全部以邀请行里的记录为准（`31` §171）。
 */
export interface InvitationClaimRequest {
  token: string
  proof_kind: 'password' | 'session'
  password?: string | null
}

/**
 * `AC-17` 回执。
 *
 * `requires_login=true` 是**正常分支不是错误**：邀请对应既有账号但当前未
 * 登录（或登录的不是那个人），服务端什么都没建，邀请保持 pending，
 * 前端应引导登录后重试（`27` §5「不出链接把他人账号自动绑入团队」）。
 */
export interface InvitationClaimResult {
  membership_id: string | null
  tenant_id: string
  account_name: string
  status: string
  requires_login: boolean
}

// ---------------------------------------------------------------------------
// conversation 私有对话（CH-01~CH-07）——FE-07A
//
// 字段来源：`backend/src/sparkrise/modules/conversation/api/routes/conversation.py`
// （`ConversationView` / `ConversationPage` / `MessageView` / `MessagePage` /
// `TurnView` / `TurnAcceptedResponse` / `CancelResponse`，全部 `extra="forbid"`）。
//
// 没有 `owner_account_id`：会话永远是本人的，服务端按认证上下文过滤，
// 回传它没有意义（也省得前端误以为自己可以「选 owner」）。
// ---------------------------------------------------------------------------

/** `CH-01`/`CH-02` 会话。 */
export interface ConversationView {
  conversation_id: string
  title: string
  status: string
  workspace_id: string
  library_id: string
  business_node_id: string
  created_at: string
  revision: number
}

/** `CH-01` GET：本人会话列表。`next_cursor` 是**不透明串**，只能原样回传。 */
export interface ConversationPage {
  items: ConversationView[]
  next_cursor: string | null
}

/** `CH-01` POST：新建会话（库/节点由服务端按当前范围固定，不接受客户端指定库）。 */
export interface ConversationCreateRequest {
  title: string
  business_node_id: string
}

/** `CH-03` 已提交消息。`role` 只会是 `user` / `assistant`（无 system/tool）。 */
export interface ConversationMessageView {
  message_id: string
  turn_id: string
  seq: string | number
  message_revision?: string | number
  revision?: string | number
  role: string
  status: string
  content_text: string
  citations: unknown[]
  redacted_at: string | null
  created_at: string
}

/** `CH-03` 消息页。`next_cursor` 是本批最后一行的 `seq`。 */
export interface ConversationMessagePage {
  items: ConversationMessageView[]
  next_cursor: string | number | null
  has_more: boolean
}

/** `CH-05` 轮次安全状态（**不含**工具栈/上下文 hash）。 */
export interface ConversationTurnView {
  turn_id: string
  conversation_id: string
  turn_no: number
  status: string
  failure_code: string | null
  created_at: string
  revision: number
}

/**
 * `CH-08` 对话报价。
 *
 * 后端当前**恒不返回**（一律 503 `E0011` / `POLICY_MISSING`：`conversation.reply`
 * 尚未定价）。类型按契约保留，前端不得自己造点数。
 */
export interface ConversationQuotationView {
  action_key: string
  model_version_id: string
  points: string
  currency: string
  expires_at: string
}

/** `CH-04` 202 回执：`accepted` ≠ 模型已回答。 */
export interface ConversationTurnAccepted {
  turn_id: string
  conversation_id: string
  turn_no: number
  status: string
  turn_url: string
  owner_service: string
  run_id: string
  status_url: string
  events_url: string
}

/** `CH-06` 停止回执：只说本域状态，**不伪报退款/未计费**。 */
export interface ConversationTurnCancelled {
  turn_id: string
  status: string
  note: string
}

// ---------------------------------------------------------------------------
// 自助注册（`POST /api/v1/account/registrations`，后端 `registrations.py`）
// ---------------------------------------------------------------------------

/**
 * 注册请求。`password` 只在请求体里出现一次，不写任何存储。
 *
 * 没有 `tenant_id` / `role_code` / `account_id`：租户与角色由服务端决定。
 */
export interface RegistrationRequest {
  account_name: string
  password: string
  tenant_name: string
  workspace_name?: string | null
  display_name?: string | null
  command_id?: string | null
}

/**
 * 注册结果。**不发会话**（`requires_login` 恒为 `true`）：
 * 前端提示成功后跳登录页，由用户用刚设的口令登录。
 */
export interface RegistrationResult {
  account_name: string
  tenant_id: string
  workspace_id: string
  library_id: string | null
  requires_login: boolean
  notes: string[]
}
