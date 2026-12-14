/**
 * `AI-06` 服务端合规检查的客户端：`POST /api/v1/ai/compliance/check`（202 异步受理）
 * + `GET /api/v1/ai/tasks/{task_id}`（轮询取判定）。
 *
 * ## 与 `compliance.ts` 的分工（两者不可互相替代）
 *
 * - `compliance.ts`：**本地禁用词提示**。即时反馈，规则来自品牌档案里用户自己
 *   维护的词表，**不是**合规判定。
 * - 本文件：**服务端判定**。202 只表示「已受理」，结论只能来自轮询到的
 *   `SafetyReviewView.decision`（`allow` / `reject` / `needs_review`）。
 *
 * 所以调用方永远不能把「本地没命中」或「已受理」写成「合规通过」。
 *
 * ## 当前部署的现实：受理恒 503 `E0011`
 *
 * 后端 `ai_paths.SERVER_ACTION_POINTS` 为空（合规动作没有服务端定价），
 * 而缺价是在**建 run 之前**拦下的（`_require_compliance_price`）。所以现在
 * 每次提交都会拿到 503 `E0011`，一个 run 都不会建。调用方必须把它如实展示成
 * 「该能力尚未开通」，**不得**降级成本地通过、也不得静默跳过。
 *
 * ## 为什么 `reject` / `needs_review` 的 run 是 `failed`
 *
 * `run_executor._DECISION_TO_RUN`：`allow → succeeded`、
 * `reject → failed + E2002`、`needs_review → failed + E1002`。也就是说
 * **「合规判定不通过」在 run 状态上长得像「任务失败」**。所以轮询必须
 * **先看 `result` 再看终态**，否则会把明确判定报成基础设施故障，用户会以为
 * 「系统挂了，重试一下就好」。
 *
 * 关于 `reject` 的错误码（用户裁决，代码向契约对齐）：
 * `E2002` = 品牌禁用词/确定性规则命中（`03:212`），`E3003` = **已确认的**
 * 人工审核不通过（`03:215`）。AI-06 引擎是自动规则判定，所以走 `E2002`。
 * 本模块的终态判断只看 `status` / `run_status` 与 `result.decision`，
 * **不依赖 error_code 的取值**——码只是用来给人看原因。
 */

import { api } from '@/app/providers/http'
import { ApiError } from '@/shared/api/errors'
import { isTerminalStatus } from '@/shared/lib/statusLabels'

const COMPLIANCE_CHECK_PATH = '/api/v1/ai/compliance/check'
const TASK_PATH = '/api/v1/ai/tasks'

/** `TextComplianceTarget.text` 的字符上限（后端 `max_length=8000`）。 */
export const COMPLIANCE_TEXT_MAX = 8000

/**
 * 轮询节奏：首次 1s，逐次加重到 4s 封顶，最多 12 次（约 40 秒）。
 *
 * 为什么不无限轮询：合规只有一步（`_COMPLIANCE_STATUS` 里 `running` 即
 * `compliance`），正常几秒内就该终结；40 秒还没结论更可能是 runner 没消费，
 * 此时把「结果未知」如实告诉用户，比让页面无限转圈更有用。
 */
export const COMPLIANCE_POLL_BASE_MS = 1000
export const COMPLIANCE_POLL_MAX_MS = 4000
export const COMPLIANCE_POLL_MAX_ATTEMPTS = 12

/** 轮询总时长上限（秒），供界面写「约 N 秒没结论」——由上面的常量算出，不手写。 */
export const COMPLIANCE_POLL_TIMEOUT_SECONDS = Math.round(
  Array.from({ length: COMPLIANCE_POLL_MAX_ATTEMPTS - 1 }, (_, index) =>
    Math.min(COMPLIANCE_POLL_BASE_MS * (index + 1), COMPLIANCE_POLL_MAX_MS),
  ).reduce((total, ms) => total + ms, 0) / 1000,
)

// ---------------------------------------------------------------------------
// 请求 DTO（逐字段对齐 `ai_paths.py: ComplianceCheckRequest`，三选一判别联合）
// ---------------------------------------------------------------------------

/** 当前业务节点的非公开检查快照（不写共享素材）。 */
export interface ComplianceTextTarget {
  kind: 'text'
  /** 最长 {@link COMPLIANCE_TEXT_MAX} 字符。 */
  text: string
}

/** 当前 scope 内已登记的不可变素材版本。 */
export interface ComplianceAssetTarget {
  kind: 'asset'
  asset_uid: string
  asset_version_id: string
}

/** 当前有权已保存的剪辑版本。 */
export interface ComplianceTimelineTarget {
  kind: 'timeline'
  edit_version_ref: string
}

export type ComplianceTarget = ComplianceTextTarget | ComplianceAssetTarget | ComplianceTimelineTarget

export interface ComplianceCheckRequest {
  target: ComplianceTarget
  brand_id?: string | null
  channels?: string[] | null
  usage_at?: string | null
  quote?: string | null
  purpose?: string
  command_id?: string | null
}

/** 202 受理回执（`ai_paths.py: ComplianceAccepted`）。**不代表检查通过**。 */
export interface ComplianceAccepted {
  owner_service: 'asset'
  run_id: string
  /** 合规任务的 `task_id` 就是 `run_id`（`31:536`）。 */
  task_id: string
  status: 'queued'
  run_status: string
  status_url: string
  events_url: string
  result_url: string
}

// ---------------------------------------------------------------------------
// 判定 DTO（对齐 `asset/application/compliance.py`）
// ---------------------------------------------------------------------------

export type ComplianceDecision = 'allow' | 'reject' | 'needs_review'
export type ComplianceCheckStatus = 'pass' | 'fail' | 'unknown' | 'not_applicable'

export interface ComplianceRuleCheck {
  rule_id: string
  status: ComplianceCheckStatus
  reason: string
}

/** 单条违规定位。`safe_message` / `remediation` 不含被检查正文（供应商文案不外泄）。 */
export interface ComplianceViolation {
  violation_id: string
  rule_id: string
  target_ref: string
  locator: { kind: 'text'; char_start: number; char_end: number }
  severity: string
  safe_message: string
  remediation: string
}

export interface SafetyReviewView {
  schema_version: 'safety-review.v1'
  source_ref: string
  context_hash: string
  rule_refs: string[]
  evaluated_at: string
  decision_hash: string
  decision: ComplianceDecision
  /** 可为 `null`（未配置评分方法时后端不给分，**不是 0 分**）。 */
  compliance_score: string | null
  score_method_ref: string | null
  checks: ComplianceRuleCheck[]
  violations: ComplianceViolation[]
  next_violation_cursor: string | null
}

/** `GET /api/v1/ai/tasks/{task_id}` 的合规分支（`ai_paths.py: ComplianceTaskView`）。 */
export interface ComplianceTaskView {
  task_id: string
  /** 任务状态：`queued` / `compliance` / `done` / `failed`（run 状态的投影）。 */
  status: string
  stage: string | null
  progress: number
  run_id: string
  run_status: string
  error_code: string | null
  retryable: boolean
  result_ref: string | null
  /** 未终结时为 `null`。 */
  result: SafetyReviewView | null
  reconcile_hint: string | null
}

/**
 * `GET /ai/tasks/{id}` 是 `TaskView | ComplianceTaskView` 联合。
 *
 * 只用 `updated_at` 作判别：它是 `TaskView` 的必填字段，合规分支没有
 * （`extra="forbid"`，两边不会互相混入）。这里**不**完整建模素材解析分支——
 * 本模块只会拿合规任务的 id 来查，遇到解析分支应当**报错而不是猜**。
 */
type AiTaskView = ComplianceTaskView | { updated_at: string }

function isComplianceTaskView(view: AiTaskView): view is ComplianceTaskView {
  return !('updated_at' in view)
}

// ---------------------------------------------------------------------------
// 提交
// ---------------------------------------------------------------------------

/**
 * 提交合规检查。**202 只表示受理**，判定要等 {@link getComplianceTask}。
 *
 * 幂等键由 `api` 层现生成：一次点击就是一次业务意图；`E0011`（未开通）不会
 * 建 run，重试更不会留下孤儿记录，所以不需要跨次复用同一个键。
 */
export function submitComplianceCheck(body: ComplianceCheckRequest): Promise<ComplianceAccepted> {
  return api.post<ComplianceAccepted>(COMPLIANCE_CHECK_PATH, body, { idempotencyKey: true })
}

// ---------------------------------------------------------------------------
// 轮询
// ---------------------------------------------------------------------------

/**
 * 轮询结果。
 *
 * 三种「不是通过」都必须可区分——把它们统一成布尔值，界面就只能说谎：
 * - `decided`：拿到权威判定（`reject` / `needs_review` 也算拿到）；
 * - `inconclusive`：任务已终结但没有判定（runner 失败 / 结果未投影）；
 * - `timeout`：到上限还没终结，结果未知。
 */
export type ComplianceOutcome =
  | { kind: 'decided'; task: ComplianceTaskView; review: SafetyReviewView }
  | { kind: 'inconclusive'; task: ComplianceTaskView }
  | { kind: 'timeout'; lastTask: ComplianceTaskView | null; attempts: number }

export interface CompliancePollOptions {
  /** 服务端 202 里给的 `result_url`；缺省按契约路径拼。 */
  resultUrl?: string | null
  signal?: AbortSignal
}

/** 终态判定：任务状态是 run 状态的投影，run 侧走全仓唯一的 `isTerminalStatus`。 */
function isFinishedTask(view: ComplianceTaskView): boolean {
  return view.status === 'done' || view.status === 'failed' || isTerminalStatus(view.run_status)
}

function backoffMs(attempt: number): number {
  return Math.min(COMPLIANCE_POLL_BASE_MS * (attempt + 1), COMPLIANCE_POLL_MAX_MS)
}

function wait(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new ApiError({ kind: 'abort', message: '请求已取消' }))
      return
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    function onAbort(): void {
      clearTimeout(timer)
      reject(new ApiError({ kind: 'abort', message: '请求已取消' }))
    }
    signal?.addEventListener('abort', onAbort, { once: true })
  })
}

async function fetchTask(
  taskId: string,
  resultUrl: string | null | undefined,
  signal?: AbortSignal,
): Promise<ComplianceTaskView> {
  const path = resultUrl ?? `${TASK_PATH}/${encodeURIComponent(taskId)}`
  const view = await api.get<AiTaskView>(path, { signal })
  if (!isComplianceTaskView(view)) {
    // 拿素材解析任务冒充合规任务会让界面把「解析进度」当合规结论，必须报错
    throw new ApiError({ kind: 'parse', code: 'E0006', message: '该任务不是合规检查任务' })
  }
  return view
}

/**
 * 轮询合规任务直到**有判定** / 终结 / 超时。
 *
 * 顺序是刻意的：先看 `result`（判定），再看终态。`reject` / `needs_review` 的
 * run 是 `failed`，反过来判会把明确判定误报成任务失败。
 */
export async function getComplianceTask(
  taskId: string,
  options: CompliancePollOptions = {},
): Promise<ComplianceOutcome> {
  let lastTask: ComplianceTaskView | null = null
  for (let attempt = 0; attempt < COMPLIANCE_POLL_MAX_ATTEMPTS; attempt += 1) {
    const view = await fetchTask(taskId, options.resultUrl, options.signal)
    lastTask = view
    if (view.result) {
      return { kind: 'decided', task: view, review: view.result }
    }
    if (isFinishedTask(view)) {
      return { kind: 'inconclusive', task: view }
    }
    // 最后一次不再等待，避免「等完 4 秒才发现已经到上限」
    if (attempt < COMPLIANCE_POLL_MAX_ATTEMPTS - 1) {
      await wait(backoffMs(attempt), options.signal)
    }
  }
  return { kind: 'timeout', lastTask, attempts: COMPLIANCE_POLL_MAX_ATTEMPTS }
}
