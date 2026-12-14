/**
 * 生成页的纯逻辑（不碰 DOM、不发请求），单独放是为了能直接单测。
 *
 * 这里集中四件「错一次后果重」的事：
 * 1. **错误分类**：定价未配置（E0011）≠ 预算不足（E0005 + BUDGET_EXCEEDED）
 *    ≠ 系统错误。三者提示完全不同，混在一起用户会照着错的提示操作。
 * 2. **超时判定**：只有「网络层失败 / 504」才算结果未知；409/422 是明确失败。
 * 3. **超时查单**：拿任务列表按时间窗找回「可能已经建出来」的那条，
 *    避免用户看到「失败」又点一次（那就是两次任务、两次冻结点数）。
 * 4. **输入摘要**：报价要展示「选了哪个脚本版本/哪些素材/哪个模型」，
 *    并且要算一个客户端 `input_hash` 参与报价签名。
 */

import { ApiError } from '@/shared/api/errors'
import type { GenerationTaskSummary } from '@/shared/api/types'

// ---------------------------------------------------------------------------
// 与后端白名单同源的枚举（`production/.../repositories.py`）
// ---------------------------------------------------------------------------

export const GENERATE_MODES = [
  { value: 'script_to_video', label: '脚本成片' },
  { value: 'image_to_video', label: '图生视频' },
  { value: 'avatar_talk', label: '数字人讲解' },
  { value: 'mixed', label: '混合' },
] as const

export const RATIOS = ['9:16', '16:9', '1:1', '4:3', '3:4', '21:9'] as const

export const MATERIAL_PREFERENCES = [
  { value: 'real_first', label: '真实素材优先' },
  { value: 'ai_first', label: 'AI 素材优先' },
  { value: 'real_only', label: '只用真实素材' },
  { value: 'ai_only', label: '只用 AI 素材' },
] as const

export interface SummaryLine {
  label: string
  value: string
}

// ---------------------------------------------------------------------------
// 输入摘要 + 指纹
// ---------------------------------------------------------------------------

export interface GenerationSelectionSummary {
  contentTitle: string | null
  contentId: string
  scriptRevisionId: string
  mode: string
  ratio: string
  targetDuration: number
  materialPreference: string
  assetIds: readonly string[]
  avatarId: string | null
  knowledgeIds: readonly string[]
  modelVersionId: string | null
}

/**
 * 客户端输入指纹（16 位 hex）。
 *
 * **不是密码学摘要**：报价签名只把它当「这份报价绑的是哪组输入」的标记，
 * 不需要抗碰撞强度。用它而不用 `crypto.subtle`，是为了同步、在 jsdom 里
 * 也能逐字节复现（异步 WebCrypto 会让报价流程多一层 await 分支）。
 */
export function computeInputHash(selection: GenerationSelectionSummary): string {
  const payload = [
    selection.contentId,
    selection.scriptRevisionId,
    selection.mode,
    selection.ratio,
    String(selection.targetDuration),
    selection.materialPreference,
    [...selection.assetIds].sort().join(','),
    selection.avatarId ?? '',
    [...selection.knowledgeIds].sort().join(','),
    selection.modelVersionId ?? '',
  ].join('\u001f')

  // FNV-1a 的两条 32 位车道（拼成 16 位 hex）：同步、无依赖、结果稳定。
  let h1 = 0x811c9dc5
  let h2 = 0xcbf29ce4
  for (let i = 0; i < payload.length; i += 1) {
    const code = payload.charCodeAt(i)
    h1 = Math.imul(h1 ^ code, 0x01000193) >>> 0
    h2 = Math.imul(h2 ^ code, 0x85ebca6b) >>> 0
  }
  return h1.toString(16).padStart(8, '0') + h2.toString(16).padStart(8, '0')
}

/** 确认对话框里的「我到底要生成什么」——用户凭它校对，不靠记忆。 */
export function buildInputSummary(selection: GenerationSelectionSummary): SummaryLine[] {
  const modeLabel = GENERATE_MODES.find((item) => item.value === selection.mode)?.label ?? selection.mode
  const prefLabel =
    MATERIAL_PREFERENCES.find((item) => item.value === selection.materialPreference)?.label ??
    selection.materialPreference

  return [
    { label: '内容', value: `${selection.contentTitle ?? '未命名'}（${selection.contentId}）` },
    { label: '脚本版本', value: selection.scriptRevisionId },
    { label: '模式', value: `${modeLabel} · ${selection.ratio} · ${selection.targetDuration}s` },
    { label: '素材偏好', value: prefLabel },
    {
      label: '素材',
      value: selection.assetIds.length ? `${selection.assetIds.length} 个（${previewIds(selection.assetIds)}）` : '不使用',
    },
    { label: '数字人', value: selection.avatarId ?? '不使用' },
    {
      label: '知识来源',
      value: selection.knowledgeIds.length
        ? `${selection.knowledgeIds.length} 个（${previewIds(selection.knowledgeIds)}）`
        : '不使用',
    },
    { label: '模型', value: selection.modelVersionId ?? '未指定（用服务端默认）' },
  ]
}

function previewIds(ids: readonly string[]): string {
  const head = ids.slice(0, 3).join('、')
  return ids.length > 3 ? `${head} 等` : head
}

// ---------------------------------------------------------------------------
// 错误分类
// ---------------------------------------------------------------------------

/** 报价失败：只有 `E0011` 是「功能未开通」，其余按权限/其它分开。 */
export type QuoteFailure = 'policy_missing' | 'permission' | 'unauthenticated' | 'other'

export function classifyQuoteFailure(error: ApiError): QuoteFailure | null {
  if (error.kind === 'abort') {
    return null
  }
  if (error.code === 'E0011') {
    return 'policy_missing'
  }
  if (error.isForbidden) {
    return 'permission'
  }
  if (error.isUnauthenticated) {
    return 'unauthenticated'
  }
  return 'other'
}

/**
 * 提交失败。`unknown_outcome` 不是「失败」而是一个**待核对状态**：
 * 请求可能已经到达后端并建出了任务，只是响应没回来。
 */
export type SubmitFailure =
  | 'unknown_outcome'
  | 'budget'
  | 'policy_missing'
  | 'permission'
  | 'validation'
  | 'key_mismatch'
  | 'revision_conflict'
  | 'other'

/**
 * 是否「结果未知」。
 *
 * 只有**没拿到信封**的情况才算：网络异常（`kind=network`）与网关 504。
 * 后端回了 4xx/5xx 信封的都是**明确**结果，重试是安全的（同键重放）。
 * 这条判断直接决定「要不要先查单」——判宽了会多一次无谓读，判窄了会重复建任务。
 */
export function isUnknownOutcome(error: ApiError): boolean {
  if (error.kind === 'network') {
    return true
  }
  return error.httpStatus === 504
}

export function classifySubmitFailure(error: ApiError): SubmitFailure {
  if (isUnknownOutcome(error)) {
    return 'unknown_outcome'
  }
  // 预算不足归在 E0005（策略已配置，只是钱不够），必须与「未配置」区分开
  if (error.code === 'E0005' && error.reason === 'BUDGET_EXCEEDED') {
    return 'budget'
  }
  if (error.code === 'E0011') {
    return 'policy_missing'
  }
  if (error.code === 'E0010') {
    return 'key_mismatch'
  }
  // E0009 是乐观锁冲突；E0005 也可能带 REVISION_CONFLICT（如积分账户并发改）
  if (error.code === 'E0009' || error.reason === 'REVISION_CONFLICT') {
    return 'revision_conflict'
  }
  if (error.isForbidden) {
    return 'permission'
  }
  if (error.code === 'E0001') {
    return 'validation'
  }
  return 'other'
}

/** 失败后能否原样重试（同键重放）——只有明确失败且非业务终态才允许。 */
export function isRetryableSubmitFailure(failure: SubmitFailure): boolean {
  return failure === 'unknown_outcome' || failure === 'other'
}

// ---------------------------------------------------------------------------
// 超时查单
// ---------------------------------------------------------------------------

/**
 * 在任务列表里找回「本次提交可能建出来的那条」。
 *
 * 任务列表不返回幂等键，所以只能用**时间窗**匹配：提交开始前 2 分钟到现在的
 * 任务都算候选。窗口有意的宽一点，因为客户端时钟与服务端可能偏几秒。
 *
 * 命中后**只提示用户核对，不自动换键重发**——若同一内容被两个标签页同时提交，
 * 这里可能匹配到另一个标签页的任务；把选择权留给用户，比替用户猜安全。
 */
export function findTaskInWindow(
  tasks: readonly GenerationTaskSummary[],
  attemptStartedAtMs: number,
  skewMs = 120_000,
): GenerationTaskSummary | null {
  const floor = attemptStartedAtMs - skewMs
  let latest: GenerationTaskSummary | null = null
  for (const task of tasks) {
    const created = Date.parse(task.created_at)
    if (Number.isNaN(created) || created < floor) {
      continue
    }
    if (latest === null || Date.parse(latest.created_at) < created) {
      latest = task
    }
  }
  return latest
}
