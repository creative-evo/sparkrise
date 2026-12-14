/**
 * 生成页（`/generate`）的纯逻辑：枚举映射、进度换算、请求体构造。
 *
 * 单独放一层的三个理由：
 *
 * 1. **中文化只在一处**。后端把 `mode` / `status` / `audit_status` 当裸 `str`
 *    返回（`production/infrastructure/.../repositories.py`），页面里任何
 *    `{{ task.status }}` 都会把 `generating` 漏到界面上。原型（
 *    `docs/materials/SparkRise(2).html:1504`）只出现中文。
 * 2. **UI 的两种模式 ≠ 后端四种模式**。原型只有「纯 AI 全生成 / AI + 实拍混剪」，
 *    后端 `GENERATE_MODES` 有四种。映射写在这里，页面不各写一份 `if`。
 * 3. **进度只能来自服务端**。`progressOf` 只做「取值 + 钳位」，**不造数**：
 *    没有快照就是 0，不按时间估算。
 *
 * 未知枚举一律落到「未识别…」，不回显英文原值，也不猜近义中文——
 * 猜错会把「生成失败」显示成「生成完成」，那是资金事故级别的静默错误。
 */

import type {
  AssetView,
  ContentItemView,
  CreateGenerationTaskRequest,
  GenerationQuote,
  GenerationTaskDetail,
  GenerationTaskSummary,
  RunSnapshot,
} from '@/shared/api/types'

const UNKNOWN = '未识别状态'

function pick(map: Record<string, string>, raw: string | null | undefined): string {
  if (!raw) {
    return UNKNOWN
  }
  return map[raw] ?? UNKNOWN
}

// ---------------------------------------------------------------------------
// 生成模式
// ---------------------------------------------------------------------------

/** UI 只有两档（原型 `:1504` 的 mini-seg）。 */
export type GenerationUiMode = 'pure' | 'mix'

export interface GenerationModeOption {
  value: GenerationUiMode
  label: string
  /** `PR-01` 接受的 `mode` 值（`production` 的 `GENERATE_MODES`）。 */
  apiMode: 'script_to_video' | 'mixed'
  /** 一句话说明，避免用户以为 mix 会「自动匹配」到不存在的素材。 */
  hint: string
}

export const GENERATION_MODE_OPTIONS: readonly GenerationModeOption[] = [
  {
    value: 'pure',
    label: '纯 AI 全生成',
    apiMode: 'script_to_video',
    hint: '按已确认脚本由模型直接出画面',
  },
  {
    value: 'mix',
    label: 'AI + 实拍混剪',
    apiMode: 'mixed',
    hint: 'AI 画面与品牌素材库片段混剪',
  },
]

export function apiModeFor(ui: GenerationUiMode): string {
  return GENERATION_MODE_OPTIONS.find((item) => item.value === ui)?.apiMode ?? 'script_to_video'
}

const API_MODE_LABEL: Record<string, string> = {
  script_to_video: '纯 AI 全生成',
  mixed: 'AI + 实拍混剪',
  image_to_video: '图生视频',
  avatar_talk: '数字人讲解',
}

/** 任务表里的「模式」列：后端四种都可能有，全部给中文。 */
export function apiModeLabel(raw: string): string {
  return pick(API_MODE_LABEL, raw)
}

// ---------------------------------------------------------------------------
// 画幅 / 配音 / BGM / 时长 / 素材偏好
// ---------------------------------------------------------------------------

/** 原型四个画幅；四个都在后端 `RATIOS` 白名单内。 */
export const RATIO_OPTIONS: readonly string[] = ['9:16', '3:4', '16:9', '1:1']

/**
 * 配音音色。
 *
 * 后端 `voice` 是自由字符串（不枚举、不映射到供应商 voice id），所以这里
 * **把中文标签原样提交**，不编造 `zh-CN-female-1` 这类看起来很像真值的 id。
 * 具体音色由执行器决定，页面把它写在字段说明里，不假装已经选定。
 */
export const VOICE_OPTIONS: readonly string[] = ['自然女声', '沉稳男声', '活力少女', '原声保留']

export const BGM_OPTIONS: readonly string[] = ['轻快氛围', '科技感', '温暖治愈', '无 BGM']

export const DURATION_OPTIONS: readonly { value: number; label: string }[] = [
  { value: 15, label: '15 秒' },
  { value: 30, label: '30 秒' },
  { value: 60, label: '60 秒' },
]

export const MATERIAL_PREFERENCE_OPTIONS: readonly { value: string; label: string }[] = [
  { value: 'real_first', label: '优先使用实拍片段' },
  { value: 'ai_first', label: '优先使用 AI 画面' },
]

/** 无 BGM 不该把字符串「无 BGM」当曲目提交：它是「不带 BGM」的开关。 */
export function bgmPayload(label: string): string | null {
  return label === '无 BGM' ? null : label
}

// ---------------------------------------------------------------------------
// 任务 / 审核 / run / 账单状态
// ---------------------------------------------------------------------------

const TASK_STATUS: Record<string, string> = {
  generating: '生成中',
  ready: '生成完成',
  failed: '生成失败',
  cancelled: '已取消',
  expired: '已过期',
}

export function taskStatusLabel(raw: string | null | undefined): string {
  return pick(TASK_STATUS, raw)
}

/** 只有 `ready` 才代表「真实产物已登记」。 */
export function hasRealArtifact(task: GenerationTaskSummary | GenerationTaskDetail | null): boolean {
  return Boolean(task && task.status === 'ready' && task.artifact_id)
}

const AUDIT_STATUS: Record<string, string> = {
  pending: '审核中',
  approved: '审核通过',
  rejected: '审核未通过',
  skipped: '免审核',
}

export function auditStatusLabel(raw: string | null | undefined): string {
  return pick(AUDIT_STATUS, raw)
}

const RUN_STATUS: Record<string, string> = {
  queued: '排队中',
  pending: '排队中',
  accepted: '已受理',
  running: '模型生成中',
  retrying: '重试中',
  succeeded: '执行完成',
  failed: '执行失败',
  cancelled: '已取消',
  canceled: '已取消',
  awaiting_approval: '等待确认',
  reconciling: '对账中',
  timeout: '已超时',
}

export function runStatusLabel(raw: string | null | undefined): string {
  return pick(RUN_STATUS, raw)
}

/**
 * run 的 `stage` 是 `step_key` 原样透传，**不在白名单**（见 `RunSnapshot` 注释）。
 *
 * 所以这里只映射已知的几个键，其他值不翻译（翻译不了就交给 `status`），
 * 但绝不把 `step_key` 直接印到界面上。
 */
const RUN_STAGE: Record<string, string> = {
  plan: '脚本核对',
  script: '脚本核对',
  model: '模型生成',
  generate: '模型生成',
  render: '画面生成',
  subtitles: '字幕合成',
  subtitle: '字幕合成',
  audio: '配音合成',
  bgm: 'BGM 合成',
  finalize: '封装与标识',
}

export function runStageLabel(stage: string | null | undefined): string | null {
  return stage ? RUN_STAGE[stage] ?? null : null
}

const BILLING_OPERATION: Record<string, string> = {
  grant: '点数发放',
  deduct: '点数扣减',
  refund: '点数退回',
  adjust: '余额调整',
  reserve: '冻结点数',
  settle: '结算扣点',
}

export function billingOperationLabel(raw: string | null | undefined): string {
  return pick(BILLING_OPERATION, raw)
}

const POINTS_SCOPE: Record<string, string> = {
  tenant: '租户',
  workspace: '工作空间',
}

export function pointsScopeLabel(raw: string | null | undefined): string {
  return pick(POINTS_SCOPE, raw)
}

// ---------------------------------------------------------------------------
// 进度（只做取值 + 钳位，绝不造数）
// ---------------------------------------------------------------------------

export interface GenerationProgress {
  percent: number
  label: string
  /** 0 = 未开始，1 = 排队，2 = 模型生成，3 = 字幕 / BGM 合成，4 = 已结束 */
  stageIndex: number
}

/**
 * 由**真实快照**换算进度。
 *
 * `snapshot` 为 null 时返回 `percentOrigin: 0`，`label: '等待提交'`——
 * 不做任何「按时间爬到 90%」的估算（原型 `:1540` 的 `setInterval` 就是假进度，
 * 明确不复刻）。`fallbackProgress` 用来在页面刷新后（没有 run 快照时）
 * 沿用任务行里服务端存的 `progress`。
 */
export function generationProgress(
  snapshot: RunSnapshot | null,
  fallbackProgress = 0,
  fallbackStatus: string | null = null,
): GenerationProgress {
  const raw = snapshot ? snapshot.progress : fallbackProgress
  const percent = Number.isFinite(raw) ? Math.min(100, Math.max(0, Math.round(raw))) : 0
  const status = snapshot ? snapshot.status : fallbackStatus

  if (!snapshot && !fallbackStatus) {
    return { percent: 0, label: '等待提交', stageIndex: 0 }
  }
  if (status === 'succeeded' || fallbackStatus === 'ready') {
    return { percent, label: '生成完成', stageIndex: 4 }
  }
  if (status === 'failed' || fallbackStatus === 'failed') {
    return { percent, label: '生成失败', stageIndex: 4 }
  }
  if (status === 'cancelled' || status === 'canceled' || fallbackStatus === 'cancelled') {
    return { percent, label: '已取消', stageIndex: 4 }
  }
  if (status === 'running') {
    const stage = runStageLabel(snapshot?.stage ?? null)
    const subtitleLike = stage === '字幕合成' || stage === 'BGM 合成' || stage === '配音合成'
    return {
      percent,
      label: stage ? `模型生成 · ${stage}` : '模型生成中',
      stageIndex: subtitleLike ? 3 : 2,
    }
  }
  if (status === 'queued' || status === 'pending' || status === 'accepted' || status === 'retrying') {
    return { percent, label: '排队中', stageIndex: 1 }
  }
  // 页面刷新后没有 run 快照，`status` 来自任务行（`generating`/`expired`）。
  if (fallbackStatus === 'generating' && !snapshot) {
    return { percent, label: '模型生成中', stageIndex: percent > 0 ? 2 : 1 }
  }
  if (fallbackStatus === 'expired' && !snapshot) {
    return { percent, label: '已过期', stageIndex: 4 }
  }
  return { percent, label: runStatusLabel(status ?? null), stageIndex: percent > 0 ? 2 : 0 }
}

// ---------------------------------------------------------------------------
// 内容条目 / 素材
// ---------------------------------------------------------------------------

/** 只保留已确认条目（`content_item.status === 'confirmed'`）。 */
export function confirmedOnly(items: readonly ContentItemView[]): ContentItemView[] {
  const seen = new Set<string>()
  const out: ContentItemView[] = []
  for (const item of items) {
    if (item.status !== 'confirmed' || seen.has(item.content_id)) {
      continue
    }
    seen.add(item.content_id)
    out.push(item)
  }
  return out.sort((a, b) => {
    if (a.schedule_date === b.schedule_date) {
      return (a.title ?? '').localeCompare(b.title ?? '', 'zh-CN')
    }
    return a.schedule_date < b.schedule_date ? -1 : 1
  })
}

/** 素材能不能进混剪：只要图片 / 视频。 */
export function isMixableAsset(asset: AssetView): boolean {
  return asset.asset_type === 'image' || asset.asset_type === 'video'
}

/** 混剪提示条里的素材按钮：最多 4 个（原型 `slice(0,4)`）。 */
export function pickMixAssets(assets: readonly AssetView[], limit = 4): AssetView[] {
  return assets.filter(isMixableAsset).slice(0, limit)
}

/**
 * 素材展示名：`file_key` 的 basename。
 *
 * 上传器用内容指纹当对象键，basename 是一串十六进制时显示指纹等于给用户看
 * 乱码，退回「类型素材 · 首个标签」。
 */
export function assetChipLabel(asset: AssetView): string {
  const key = (asset.file_key ?? '').split('?')[0] ?? ''
  const base = key.split('/').filter(Boolean).pop() ?? ''
  const stem = base.replace(/\.[^.]+$/, '')
  const type = asset.asset_type === 'video' ? '视频' : asset.asset_type === 'image' ? '图片' : '素材'
  if (base !== '' && !/^[0-9a-f]{16,}$/i.test(stem)) {
    return base
  }
  const tag = asset.ai_tags[0] ?? asset.tags[0]
  return tag ? `${type}素材 · ${tag}` : `${type}素材`
}

/** 脚本首 40 字（换行换成空格），原型 `String(...).slice(0,40).replace(/\n/g,' ')`。 */
export function scriptExcerpt(text: string | null | undefined, max = 40): string {
  const flat = (text ?? '').replace(/\s*\n+\s*/g, ' ').trim()
  return flat.length > max ? `${flat.slice(0, max)}…` : flat
}

// ---------------------------------------------------------------------------
// 请求体
// ---------------------------------------------------------------------------

export interface GenerationFormInput {
  contentId: string
  scriptRevisionId: string
  uiMode: GenerationUiMode
  ratio: string
  voice: string
  bgm: string
  targetDuration: number
  materialPreference: string
  /** 混剪模式匹配到的素材 id（仅当用户实际看到的素材用于混剪）。 */
  assetIds: readonly string[]
  assets: readonly AssetView[]
}

/**
 * 构造 `PR-01` 请求体。
 *
 * 两条**不能省**的约束：
 * - `script_revision_id` 必填（显式 Prompt 也不能绕过已确认脚本，后端 422）；
 * - `quote` 只能是 AC-12 那份的 `pricing_policy_id/quoted_points/quote_id`，
 *   把 `signature` 塞进来会被 `extra="forbid"` 判 422。
 */
export function buildGenerationRequest(
  input: GenerationFormInput,
  quote: GenerationQuote,
): CreateGenerationTaskRequest {
  const assetRefs = input.assetIds.map((assetId) => {
    const asset = input.assets.find((item) => item.asset_id === assetId)
    return {
      asset_id: assetId,
      sha256_hex: asset?.sha256_hex ?? null,
      rights_status: asset?.rights_status ?? null,
      commercial: asset?.commercial ?? null,
      channels: asset?.channels ?? null,
    }
  })

  return {
    content_id: input.contentId,
    script_revision_id: input.scriptRevisionId,
    mode: apiModeFor(input.uiMode),
    ratio: input.ratio,
    voice: input.voice.trim() || null,
    bgm: bgmPayload(input.bgm),
    target_duration: Math.round(input.targetDuration),
    material_preference: input.materialPreference,
    asset_refs: assetRefs,
    source_snapshot: {
      asset_ids: [...input.assetIds],
      ui_mode: input.uiMode,
      mode: apiModeFor(input.uiMode),
      ratio: input.ratio,
      voice: input.voice,
      bgm: bgmPayload(input.bgm),
      target_duration: Math.round(input.targetDuration),
      material_preference: input.materialPreference,
    },
    quote,
  }
}

/** 任务时间列：当天只显示时分，跨天带月日。 */
export function formatTaskTime(raw: string | null | undefined, now = new Date()): string {
  if (!raw) {
    return '—'
  }
  const date = new Date(raw)
  if (Number.isNaN(date.getTime())) {
    return '—'
  }
  const pad = (value: number) => String(value).padStart(2, '0')
  const hm = `${pad(date.getHours())}:${pad(date.getMinutes())}`
  const sameDay =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate()
  return sameDay ? hm : `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${hm}`
}
