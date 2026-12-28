/**
 * `/publish` 的展示规则（纯函数，可单测）。
 *
 * ## 三条不能违反的判定
 *
 * 1. **`unknown` 不判成功也不判失败**：平台回执丢了，可能已发出也可能没发出。
 *    说「成功」= 少发；说「失败」= 用户重发造成重复外发（平台侧删不掉）。
 *    所以只有「待确认 + 查单」这一条路（`03` DS-05）。
 * 2. **重试只给「已确定失败」的单条子任务**：`DS-04` 禁止整批重发成功项，
 *    页面上不存在「全部重试」，`confirmed` 行也没有重试入口。
 * 3. **状态文案全中文**：`queued/publishing/published/failed/dead/unknown`
 *    是后端枚举，直接印在界面上等于把内部实现丢给用户。
 *
 * ## 「成品」与「内容确认」是两件事
 *
 * - 内容确认 = 脚本修订被确认（`confirmed_script_revision_id === current`），
 *   它决定「能不能拿去生产」；
 * - 成品 = `asset_artifact` 里有该内容的、未归档的 `ready` 产物，它决定
 *   「有没有东西可以外发」。
 *
 * 两者都满足才允许「模拟一键发布」；缺哪个就在按钮上写清缺哪个。
 */

import type {
  ArtifactView,
  ContentItemView,
  PublishOutboundState,
  PublishPlatformState,
  PublishTaskView,
  PublishTargetV2,
  RunSnapshot,
} from '@/shared/api/types'
import { approvalFingerprint } from '@/features/schedule-publish/rules'
import { platformMeta } from '@/shared/platforms/meta'

// ---------------------------------------------------------------------------
// 平台图标（原型 `.picon`：色块 + 单字简称）
// ---------------------------------------------------------------------------

export interface PlatformSkin {
  label: string
  short: string
  color: string
}

/** 顺序即展示顺序（抖音/小红书/视频号是 MVP 三个主力平台）。 */
export const PLATFORM_ORDER: readonly string[] = [
  'douyin',
  'xiaohongshu',
  'shipinhao',
  'bilibili',
  'kuaishou',
  'weibo',
  'youtube',
]

/** 配色属于发布页的视觉皮肤，不放进共享元数据；单字简称取自 `meta.ts`。 */
const PLATFORM_COLORS: Record<string, string> = {
  douyin: '#161823',
  xiaohongshu: '#ff2442',
  shipinhao: '#07c160',
  bilibili: '#00a1d6',
  kuaishou: '#ff5000',
  weibo: '#e6162d',
  youtube: '#ff0000',
}

/** 未知平台（后端白名单新增、原型未设计）的回退配色与单字。 */
const FALLBACK_SKIN_COLOR = '#6c4cf6'

// ---------------------------------------------------------------------------
// 平台特有发布字段白名单（与后端 `publish_rules.py` 逐字对齐）
// ---------------------------------------------------------------------------

/** 各平台允许的可见性枚举（发布权限设置）。 */
export const PLATFORM_VISIBILITY: Readonly<Record<string, readonly string[]>> = {
  douyin: ['public', 'private', 'friends'],
  xiaohongshu: ['public', 'private'],
  shipinhao: ['public', 'only_fans'],
  bilibili: ['public', 'private'],
  kuaishou: ['public', 'private'],
  weibo: ['public', 'fans', 'friends'],
  youtube: ['public', 'unlisted', 'private'],
}

/** 各平台允许的 `platform_options` 键（未列出的平台不允许任何键）。 */
export const PLATFORM_OPTIONS_KEYS: Readonly<Record<string, readonly string[]>> = {
  douyin: ['poi_name'],
  bilibili: ['tid'],
  youtube: ['category_id'],
}

/** 各平台 `platform_options` 的必填键（发布时强制客户填写）。 */
export const REQUIRED_PLATFORM_OPTIONS: Readonly<Record<string, readonly string[]>> = {
  bilibili: ['tid'],
  youtube: ['category_id'],
}

/** 某平台是否允许某个可见性值。 */
export function visibilityAllowed(platform: string, value: string | null | undefined): boolean {
  if (!value) {
    return true // 未选择：允许（visibility 可选）
  }
  const allowed = PLATFORM_VISIBILITY[platform]
  return !!allowed && allowed.includes(value)
}

/** 某平台是否有必填的 platform_options 键未填。返回缺失的键名（为空表示齐了）。 */
export function missingRequiredPlatformOptions(
  platform: string,
  options: Record<string, string> | null | undefined,
): string[] {
  const required = REQUIRED_PLATFORM_OPTIONS[platform] ?? []
  const values = options ?? {}
  return required.filter((key) => !(values[key] ?? '').trim())
}

export function platformSkin(platform: string, label: string): PlatformSkin {
  const meta = platformMeta(platform)
  return {
    label,
    short: meta?.icon?.short ?? platform.slice(0, 1).toUpperCase(),
    color: PLATFORM_COLORS[platform] ?? FALLBACK_SKIN_COLOR,
  }
}

// ---------------------------------------------------------------------------
// 内容 / 成品
// ---------------------------------------------------------------------------

/** 脚本已确认且没有「需重新确认」标记。 */
export function isContentConfirmed(content: ContentItemView | null): boolean {
  if (!content) {
    return false
  }
  return (
    content.status === 'confirmed' &&
    !content.requires_reconfirmation &&
    content.confirmed_script_revision_id !== null &&
    content.confirmed_script_revision_id === content.current_script_revision_id
  )
}

/** 可外发的成品：`ready` 且未归档。 */
export function pickUsableArtifact(artifacts: ArtifactView[]): ArtifactView | null {
  return artifacts.find((item) => item.status === 'ready' && !item.archived) ?? null
}

export interface PublishReadiness {
  ready: boolean
  /** 不满足的第一条原因（面向用户，含「缺什么」） */
  reason: string | null
  contentConfirmed: boolean
  artifact: ArtifactView | null
}

/**
 * 外发前置条件。顺序故意是「内容 → 成品 → 平台 → 能力」：
 * 用户从上往下解决，先补齐「有没有内容」再谈「发到哪」。
 */
export function publishReadiness(input: {
  content: ContentItemView | null
  artifacts: ArtifactView[]
  platformCount: number
  canPublish: boolean
  canPlanManage: boolean
  /** 成品根本取不到时的原因（缺 asset_manage / 解析不到业务节点） */
  artifactBlocker?: string | null
}): PublishReadiness {
  const contentConfirmed = isContentConfirmed(input.content)
  const artifact = pickUsableArtifact(input.artifacts)
  const base = { contentConfirmed, artifact }
  if (!input.content) {
    return { ...base, ready: false, reason: '先选择要发布的内容条目' }
  }
  if (!contentConfirmed) {
    return {
      ...base,
      ready: false,
      reason: '该内容的脚本还没确认（或已改动待重新确认），请先到剪辑台确认成品',
    }
  }
  if (input.artifactBlocker) {
    return { ...base, ready: false, reason: input.artifactBlocker }
  }
  if (!artifact) {
    return {
      ...base,
      ready: false,
      reason:
        '该内容还没有可外发的成品（还没有渲染完成、可用的成片）；先到剪辑台出片，或走「素材导出」人工上传',
    }
  }
  if (input.platformCount === 0) {
    return { ...base, ready: false, reason: '至少选择一个已授权平台' }
  }
  if (!input.canPublish || !input.canPlanManage) {
    return { ...base, ready: false, reason: '外发需要 publish 与 plan_manage 能力（DS-03 后端校验）' }
  }
  return { ...base, ready: true, reason: null }
}

// ---------------------------------------------------------------------------
// 发布任务状态
// ---------------------------------------------------------------------------

/** 本地工作流状态 → 中文。 */
export function taskStatusLabel(status: string): string {
  switch (status) {
    case 'queued':
      return '排队中'
    case 'publishing':
      return '发布中'
    case 'published':
      return '已发布'
    case 'failed':
      return '失败'
    case 'cancelled':
      return '已取消'
    case 'dead':
      return '执行器未完成'
    default:
      return '状态未知'
  }
}

/** run 状态 → 中文（`dead` 是「执行器抛错后终止」，不是「已取消」）。 */
export function runStatusLabel(status: string): string {
  switch (status) {
    case 'queued':
      return '排队中'
    case 'running':
      return '执行中'
    case 'succeeded':
      return '执行完成'
    case 'failed':
      return '执行失败'
    case 'retrying':
      return '失败重试中'
    case 'dead':
      return '执行失败（已终止）'
    case 'cancelled':
      return '已取消'
    default:
      return '执行状态未知'
  }
}

/** 常见错误码 → 人话（未知码原样显示，不猜）。 */
export function errorCodeHint(code: string): string {
  switch (code) {
    case 'PortNotConfiguredError':
      return '发布适配器端口未注册（当前环境未配置平台凭据/LLM 端口），run 直接终止，未向平台发送任何内容'
    case 'E3001':
      return '生成链路的模型端口未配置'
    default:
      return '错误码由后端返回，含义以其日志为准'
  }
}

/**
 * 状态单元格的第二行（本地状态）。
 *
 * `outcome_state=unknown` 时后端会把 `status` 置为 `failed`（`tasks.py` 单向映射），
 * 若照直写「失败」，就会和上面「待确认」的 chip 自相矛盾——用户会读到
 * 「待确认 / 失败」，进而以为可以重试。这里把这种组合改写成
 * 「已终止（平台结果未知）」，不让本地状态机伪装成平台结论。
 */
export function statusMeta(task: PublishTaskView, run?: RunSnapshot | null): string {
  if (run && run.terminal && (run.status === 'failed' || run.status === 'dead')) {
    return '本地状态：已终止（run 未完成）'
  }
  if (task.outcome_state === 'unknown' && (task.status === 'failed' || task.status === 'dead')) {
    return '本地状态：已终止（平台结果未知）'
  }
  return `本地状态：${taskStatusLabel(task.status)}`
}

/** 表格「说明」列用的短句（长句留给详情对话框，否则一行挤成小作文）。 */
export function shortErrorHint(code: string): string {
  switch (code) {
    case 'PortNotConfiguredError':
      return '发布适配器端口未注册，未向平台发送内容'
    default:
      return errorCodeHint(code)
  }
}

export type RowAction = 'view' | 'reconcile' | 'retry'

export interface TaskPresentation {
  /** 状态 chip 文案（中文，不含英文枚举） */
  label: string
  tone: 'pending' | 'running' | 'ok' | 'bad'
  /** 说明列的一句话 */
  note: string
  /** 该行允许的动作（顺序即按钮顺序） */
  actions: RowAction[]
  canExport: boolean
}

function reasonSuffix(task: PublishTaskView, run?: RunSnapshot | null): string {
  const code = task.error_code ?? run?.error_code ?? null
  return code ? `（${shortErrorHint(code)}）` : ''
}

function derivedActions(task: PublishTaskView, outbound: PublishOutboundState): RowAction[] {
  const next = task.next_action ?? null
  const actions: RowAction[] = ['view']
  if (next === 'reconcile' || (next === null && outbound === 'unknown')) {
    actions.push('reconcile')
  }
  const wantsRetry =
    next === 'retry_single_or_export' ||
    (next === null && (outbound === 'rejected' || outbound === 'failed'))
  // resend_allowed 必须显式为 true（unknown 恒 false；缺省=false 不放行重试）
  if (wantsRetry && task.resend_allowed === true) {
    actions.push('retry')
  }
  return actions
}

function derivedCanExport(task: PublishTaskView, outbound: PublishOutboundState): boolean {
  const next = task.next_action ?? null
  if (next === 'retry_single_or_export' || next === 'download_or_verify') {
    return true
  }
  if (next === null && (outbound === 'rejected' || outbound === 'failed')) {
    return true
  }
  // unknown / 已受理 / 已接收 一律不引导转导出或手工补发
  return false
}

/**
 * 新契约（D3 派生字段）下的行展示。
 *
 * 文案对齐 63 §C1.4：
 * - `not_called` → 「已受理、待排期或上传中」（按 `progress_stage` 细化）
 * - `submitted` + `unverified` → 「平台已接收，公开状态未核验」（不称已发布）
 * - `under_review` → 「审核中」；`public` → 「已公开」
 * - `rejected` → 「平台拒收」+ 原因；`failed` → 「发布失败（平台未创建）」
 * - `unknown` → 「结果待核实，暂勿重复发布」，动作只有 view/reconcile，禁止重发
 * - `resend_allowed=false` 时即使 rejected/failed 也不给 retry
 */
function presentDerived(
  task: PublishTaskView,
  outbound: PublishOutboundState,
  run?: RunSnapshot | null,
): TaskPresentation {
  const platform: PublishPlatformState = task.platform_state ?? 'unverified'
  const stage = task.progress_stage ?? null
  const actions = derivedActions(task, outbound)
  const canExport = derivedCanExport(task, outbound)

  if (outbound === 'not_called') {
    if (stage === 'cancelled') {
      return {
        label: '已取消',
        tone: 'pending',
        note: '任务已取消，未向平台发送任何内容',
        actions: ['view'],
        canExport: false,
      }
    }
    if (stage === 'pending_approval') {
      return {
        label: '待批准',
        tone: 'pending',
        note: '任务尚未批准外发，未调用平台接口',
        actions: ['view'],
        canExport: false,
      }
    }
    if (stage === 'uploading' || stage === 'submitting') {
      return {
        label: stage === 'uploading' ? '上传中' : '提交中',
        tone: 'running',
        note: '正在上传/提交素材，尚未得到平台结论；此时不要重复提交',
        actions: ['view'],
        canExport: false,
      }
    }
    const manual = task.next_action === 'download_or_verify'
    return {
      label: '已受理、待排期或上传中',
      tone: 'pending',
      note: manual
        ? '该目标走导出/手机辅助：导出素材后到平台手动发布；导出不等于已发布'
        : '已受理，尚未调用平台接口；入队不等于已发出',
      actions: ['view'],
      canExport,
    }
  }

  if (outbound === 'unknown') {
    /*
     * unknown 是「可能已发出、也可能没发出」：只说结果待核实 + 查单，
     * 不给重试、不给转导出（63 §C1.4 明确禁止引导手工补发）。
     */
    if (
      run &&
      run.error_code &&
      (run.status === 'failed' || run.status === 'dead' || run.status === 'retrying')
    ) {
      return {
        label: '结果待核实，暂勿重复发布',
        tone: 'pending',
        note:
          run.status === 'retrying'
            ? '执行器报错重试中，平台结果仍待核实：先按原命令查单，别重复发布'
            : '执行器带着错误码终止，平台结果仍待核实：先按原命令查单，别重复发布',
        actions,
        canExport: false,
      }
    }
    return {
      label: '结果待核实，暂勿重复发布',
      tone: 'pending',
      note: '外发可能已发生但平台回执缺失：先按原命令查单，别重复发布',
      actions,
      canExport: false,
    }
  }

  if (outbound === 'submitted') {
    if (platform === 'rejected') {
      return {
        label: '平台拒收',
        tone: 'bad',
        note: `平台审核未通过${reasonSuffix(task, run)}：仅可单目标处理，不自动重试`,
        actions,
        canExport,
      }
    }
    if (platform === 'under_review') {
      return {
        label: '审核中',
        tone: 'ok',
        note: '平台已接收，作品审核中；公开状态尚未核验',
        actions,
        canExport,
      }
    }
    if (platform === 'public') {
      return {
        label: '已公开',
        tone: 'ok',
        note: task.published_url
          ? '平台已核验公开（已返回作品地址）'
          : '平台已核验公开（核验时间以平台回执为准）',
        actions,
        canExport,
      }
    }
    return {
      label: '平台已接收，公开状态未核验',
      tone: 'ok',
      note: task.published_url
        ? '平台已返回作品地址，公开状态未核验'
        : '平台已返回受理回执，公开状态未核验',
      actions,
      canExport,
    }
  }

  if (outbound === 'rejected') {
    return {
      label: '平台拒收',
      tone: 'bad',
      note: `平台明确拒收${reasonSuffix(task, run)}：改文案后仅可重试此目标或转导出`,
      actions,
      canExport,
    }
  }

  // outbound === 'failed'：明确未创建（如鉴权失效），可修配置后单目标重试
  return {
    label: '发布失败（平台未创建）',
    tone: 'bad',
    note: `平台明确返回失败、未创建作品${reasonSuffix(task, run)}：仅可重试此目标或转导出`,
    actions,
    canExport,
  }
}

/** 旧响应（无派生字段）的回退展示：仍遵守「unknown 不给重试/不转导出」。 */
function presentLegacy(task: PublishTaskView, run?: RunSnapshot | null): TaskPresentation {
  switch (task.outcome_state) {
    case 'confirmed':
      // D3：confirmed 不再叫「已发布」，公开状态未核验
      return {
        label: '平台已接收，公开状态未核验',
        tone: 'ok',
        note: task.published_url
          ? '平台已返回作品地址，公开状态未核验'
          : '平台已返回受理回执，公开状态未核验',
        actions: ['view'],
        canExport: false,
      }
    case 'failed':
    case 'rejected':
      return {
        label: task.outcome_state === 'rejected' ? '平台拒收' : '发布失败（平台未创建）',
        tone: 'bad',
        note:
          task.outcome_state === 'rejected'
            ? '平台按规则拒收（如内容违规）：改文案后仅可重试这一条，或转导出'
            : '平台明确返回失败、未创建作品：可只重试这一条，或转导出',
        actions: ['retry'],
        canExport: true,
      }
    case 'unknown':
      if (
        run &&
        run.error_code &&
        (run.status === 'failed' || run.status === 'dead' || run.status === 'retrying')
      ) {
        return {
          label:
            run.status === 'retrying'
              ? '外发未完成（适配器报错·重试中）'
              : '外发未完成（执行器已终止）',
          tone: 'pending',
          note: '执行器带着错误码停下（可能还在自动重试）；平台结果仍未确认，先查单再决定是否重发',
          actions: ['view', 'reconcile'],
          canExport: false,
        }
      }
      if (task.status === 'queued' || task.status === 'publishing') {
        return {
          label: task.status === 'queued' ? '排队中（结果未定）' : '发布中（结果未定）',
          tone: 'running',
          note: '已入队，平台结果尚未回执；入队不等于已发出',
          actions: ['view'],
          canExport: false,
        }
      }
      return {
        label: '结果待核实，暂勿重复发布',
        tone: 'pending',
        note: '可能已发出，也可能没发出：先按原命令查单，别直接重发或引导手工补发',
        actions: ['view', 'reconcile'],
        canExport: false,
      }
    default:
      return {
        label: '结果待核实（未识别结果）',
        tone: 'pending',
        note: '结果值不在已知范围内，按「结果待核实」处理：先查单',
        actions: ['view', 'reconcile'],
        canExport: false,
      }
  }
}

/**
 * 单行子任务的展示语义与可用动作。
 *
 * 判定顺序：**优先用后端按证据派生的 `outbound_state` / `platform_state` /
 * `progress_stage` / `next_action` / `resend_allowed`**；旧响应缺派生字段时
 * 回退旧逻辑（但仍不把 `confirmed` 说成已发布、`unknown` 不给重试/转导出）。
 */
export function presentTask(
  task: PublishTaskView,
  run?: RunSnapshot | null,
): TaskPresentation {
  const outbound = task.outbound_state ?? null
  if (outbound) {
    return presentDerived(task, outbound, run)
  }
  return presentLegacy(task, run)
}

/** 汇总：永远分开说，不折叠成单一结论。 */
export function summarize(
  tasks: PublishTaskView[],
  runs?: Record<string, RunSnapshot | null>,
): string {
  let ok = 0
  let pending = 0
  let running = 0
  let bad = 0
  for (const task of tasks) {
    const tone = presentTask(task, runs?.[task.publish_id]).tone
    if (tone === 'ok') {
      ok += 1
    } else if (tone === 'bad') {
      bad += 1
    } else if (tone === 'running') {
      running += 1
    } else {
      pending += 1
    }
  }
  const parts = [`${ok} 平台已接收`]
  if (running > 0) {
    parts.push(`${running} 进行中`)
  }
  if (pending > 0) {
    parts.push(`${pending} 待核实`)
  }
  if (bad > 0) {
    parts.push(`${bad} 失败`)
  }
  return parts.join(' / ')
}

/** 批次里是否「部分成功」（有平台已接收也有待核实/失败）。 */
export function isPartialSuccess(tasks: PublishTaskView[]): boolean {
  const tones = tasks.map((task) => presentTask(task).tone)
  return tones.includes('ok') && (tones.includes('pending') || tones.includes('bad'))
}

/** 任务是否已经到终态（终态不再轮询 run）。 */
export function isTerminalTask(task: PublishTaskView): boolean {
  if (task.progress_stage) {
    return (
      task.progress_stage === 'finished' ||
      task.progress_stage === 'stopped' ||
      task.progress_stage === 'cancelled'
    )
  }
  if (task.outcome_state === 'confirmed' || task.outcome_state === 'rejected') {
    return true
  }
  if (task.outcome_state === 'failed') {
    return task.status === 'failed' || task.status === 'dead'
  }
  // legacy unknown 仍要看 run 是否终结（让调用方拉一次 run 快照）
  return task.status === 'cancelled'
}

export interface TaskBatchGroup {
  batchId: string
  tasks: PublishTaskView[]
  /** 组内最新一条的 created_at（批次排序用） */
  latestCreatedAt: string | null
  /** 该批次的汇总句（如「1 平台已接收 / 1 待核实」） */
  summary: string
}

/**
 * 按 `batch_id` 聚合成批次（历史记录按批次展开账号行；不把不同批次混算）。
 *
 * 批次按组内最新 `created_at` 倒序排列（新的在上），组内保持原始顺序。
 */
export function groupTasksByBatch(
  tasks: PublishTaskView[],
  runs?: Record<string, RunSnapshot | null>,
): TaskBatchGroup[] {
  const map = new Map<string, PublishTaskView[]>()
  for (const task of tasks) {
    const list = map.get(task.batch_id)
    if (list) {
      list.push(task)
    } else {
      map.set(task.batch_id, [task])
    }
  }
  const groups: TaskBatchGroup[] = []
  for (const [batchId, list] of map) {
    let latest: string | null = null
    for (const task of list) {
      if (task.created_at && (!latest || task.created_at > latest)) {
        latest = task.created_at
      }
    }
    groups.push({
      batchId,
      tasks: list,
      latestCreatedAt: latest,
      summary: summarize(list, runs),
    })
  }
  groups.sort((a, b) => (b.latestCreatedAt ?? '').localeCompare(a.latestCreatedAt ?? ''))
  return groups
}

/**
 * 外部链接安全判断（只用于 `published_url` 这类平台返回的作品地址）。
 *
 * 只放行 `http(s)`，拒绝 `javascript:` / `data:` 等伪协议以及带
 * `user:pass@` 的 URL；不通过时不渲染成可点击链接（只展示纯文本或省略）。
 */
export function isSafeExternalUrl(raw: string | null | undefined): boolean {
  if (!raw) {
    return false
  }
  let parsed: URL
  try {
    parsed = new URL(raw)
  } catch {
    return false
  }
  if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') {
    return false
  }
  if (parsed.username || parsed.password) {
    return false
  }
  return true
}

/** 任务的可安全外链地址：不安全时返回 null（调用方不渲染链接）。 */
export function safePublishedUrl(task: PublishTaskView): string | null {
  return isSafeExternalUrl(task.published_url) ? task.published_url : null
}

/** `datetime-local` 的本地值 → 带时区偏移的 ISO（空值＝立即发布）。 */
export function scheduleToIso(local: string): string | null {
  if (!local.trim()) {
    return null
  }
  const parsed = new Date(local)
  if (Number.isNaN(parsed.getTime())) {
    return null
  }
  return parsed.toISOString()
}

/** 展示用时间：`YYYY-MM-DD HH:mm`（后端给的是无时区串，按原值展示不换算）。 */
export function formatTime(value: string | null): string {
  if (!value) {
    return '—'
  }
  const normalized = value.replace('T', ' ')
  return normalized.length >= 16 ? normalized.slice(0, 16) : normalized
}

// ---------------------------------------------------------------------------
// 摘要与 31 对齐：`compute_batch_input_hash`（与后端 `publish_rules.py` 逐字对齐）
// ---------------------------------------------------------------------------

const SHA256_K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4,
  0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe,
  0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f,
  0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
  0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc,
  0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
  0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116,
  0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7,
  0xc67178f2,
])

function rotr(value: number, shift: number): number {
  return (value >>> shift) | (value << (32 - shift))
}

/** 同步 SHA-256（UTF-8 输入，小写 64 位 hex）——浏览器无同步 WebCrypto，故自带实现。 */
export function sha256Hex(input: string): string {
  const bytes = new TextEncoder().encode(input)
  const bitLen = bytes.length * 8
  const paddedLength = ((bytes.length + 9 + 63) >> 6) << 6
  const padded = new Uint8Array(paddedLength)
  padded.set(bytes)
  padded[bytes.length] = 0x80
  const view = new DataView(padded.buffer)
  const high = Math.floor(bitLen / 0x100000000)
  view.setUint32(paddedLength - 8, high, false)
  view.setUint32(paddedLength - 4, bitLen >>> 0, false)

  const hash = new Uint32Array([
    0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab,
    0x5be0cd19,
  ])
  const w = new Uint32Array(64)
  for (let offset = 0; offset < paddedLength; offset += 64) {
    for (let i = 0; i < 16; i += 1) {
      w[i] = view.getUint32(offset + i * 4, false)
    }
    for (let i = 16; i < 64; i += 1) {
      const w15 = w[i - 15]
      const w2 = w[i - 2]
      const s0 = rotr(w15, 7) ^ rotr(w15, 18) ^ (w15 >>> 3)
      const s1 = rotr(w2, 17) ^ rotr(w2, 19) ^ (w2 >>> 10)
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0
    }
    let [a, b, c, d, e, f, g, h] = hash
    for (let i = 0; i < 64; i += 1) {
      const S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)
      const ch = (e & f) ^ (~e & g)
      const temp1 = (h + S1 + ch + SHA256_K[i] + w[i]) >>> 0
      const S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)
      const maj = (a & b) ^ (a & c) ^ (b & c)
      const temp2 = (S0 + maj) >>> 0
      h = g
      g = f
      f = e
      e = (d + temp1) >>> 0
      d = c
      c = b
      b = a
      a = (temp1 + temp2) >>> 0
    }
    hash[0] = (hash[0] + a) >>> 0
    hash[1] = (hash[1] + b) >>> 0
    hash[2] = (hash[2] + c) >>> 0
    hash[3] = (hash[3] + d) >>> 0
    hash[4] = (hash[4] + e) >>> 0
    hash[5] = (hash[5] + f) >>> 0
    hash[6] = (hash[6] + g) >>> 0
    hash[7] = (hash[7] + h) >>> 0
  }
  return Array.from(hash, (v) => v.toString(16).padStart(8, '0')).join('')
}

function pad(value: number, width = 2): string {
  return String(value).padStart(width, '0')
}

/**
 * 把 ISO 时间串规范成 UTC 串，与 Python `publish_rules._utc_iso` 逐字一致：
 * 无时区按 UTC；毫秒为 0 时不带小数（`...:00Z`），否则 6 位微秒（`.123000Z`）。
 * 解析失败时原样返回（与 Python 对无法解析的字符串的处理一致）。
 */
export function canonicalUtcIso(value: string | null | undefined): string | null {
  if (value === null || value === undefined) {
    return null
  }
  const original = String(value)
  const text = original.trim()
  if (!text) {
    return original
  }
  // 空格分隔 → T；无时区标记按 UTC（与 Python 对 naive datetime 的处理一致）
  let normalized = text.replace(' ', 'T')
  if (!/(?:Z|[+-]\d{2}:?\d{2})$/i.test(normalized)) {
    normalized = `${normalized}Z`
  } else {
    normalized = normalized.replace(/([+-]\d{2})(\d{2})$/, '$1:$2')
  }
  const ms = Date.parse(normalized)
  if (Number.isNaN(ms)) {
    return original
  }
  const d = new Date(ms)
  const base = `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}T${pad(
    d.getUTCHours(),
  )}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())}`
  const milli = d.getUTCMilliseconds()
  if (milli === 0) {
    return `${base}Z`
  }
  return `${base}.${pad(milli, 3)}000Z`
}

interface CanonicalCaption {
  description: string | null
  tags: string[]
  title: string | null
}

interface CanonicalTarget {
  approval_input_hash: string
  artifact_ref: string
  caption: CanonicalCaption
  cover_ref: string | null
  platform_account_id: string
  platform_options: Record<string, string>
  ratio: string | null
  schedule_time: string | null
  schedule_tz: string
  target_key: string
  visibility: string | null
}

/** `platform_options` 规范成 `{string: string}`（与后端 `_platform_options_dict` 对齐）。 */
function normalizePlatformOptions(
  raw: PublishTargetV2['platform_options'],
): Record<string, string> {
  if (!raw || typeof raw !== 'object') {
    return {}
  }
  const out: Record<string, string> = {}
  for (const [key, value] of Object.entries(raw)) {
    out[key] = String(value)
  }
  return out
}

function canonicalTarget(target: Partial<PublishTargetV2>): CanonicalTarget {
  const caption = target.caption ?? {}
  const tags = Array.isArray(caption.tags) ? caption.tags.map((tag) => String(tag)) : []
  // 键按字母序书写：Python json.dumps(sort_keys=True) 的等价顺序
  return {
    approval_input_hash: target.approval_input_hash ? String(target.approval_input_hash) : '',
    artifact_ref: target.artifact_ref ? String(target.artifact_ref) : '',
    caption: {
      description: caption.description ?? null,
      tags,
      title: caption.title ?? null,
    },
    cover_ref: target.cover_ref ?? null,
    platform_account_id: target.platform_account_id ? String(target.platform_account_id) : '',
    platform_options: normalizePlatformOptions(target.platform_options),
    ratio: target.ratio ?? null,
    schedule_time: canonicalUtcIso(target.schedule_time),
    schedule_tz: target.schedule_tz || 'Asia/Shanghai',
    target_key: target.target_key ? String(target.target_key) : '',
    visibility: target.visibility ?? null,
  }
}

/**
 * 整批批准摘要：与后端 `publish_rules.compute_batch_input_hash` 逐字对齐。
 *
 * - 规范化每个目标（`caption` 固定 `title/description/tags`；`schedule_time` 规范成
 *   UTC ISO；`schedule_tz` 缺省 `Asia/Shanghai`）；
 * - 按 `(target_key, platform_account_id, artifact_ref)` 排序；
 * - `JSON.stringify`（键按字母序、无空格、保留非 ASCII）的 UTF-8 字节做 SHA-256。
 *
 * 服务端收到 `batch_input_hash` 会按同一规范复算，不一致直接 422「批准摘要不一致」。
 */
export function computeBatchInputHash(targets: ReadonlyArray<Partial<PublishTargetV2>>): string {
  const items = targets.map(canonicalTarget)
  items.sort((a, b) => {
    if (a.target_key !== b.target_key) {
      return a.target_key < b.target_key ? -1 : 1
    }
    if (a.platform_account_id !== b.platform_account_id) {
      return a.platform_account_id < b.platform_account_id ? -1 : 1
    }
    if (a.artifact_ref !== b.artifact_ref) {
      return a.artifact_ref < b.artifact_ref ? -1 : 1
    }
    return 0
  })
  return sha256Hex(JSON.stringify(items))
}

// ---------------------------------------------------------------------------
// 目标级批准指纹（approval_input_hash）与目标键
// ---------------------------------------------------------------------------

/** 目标键：按账号（`pa_id`）定位；同平台多账号也互不串写，且跨重试稳定。 */
export function targetKeyOf(paId: string): string {
  return paId
}

/**
 * 批准指纹（`approval_input_hash`，1..64）。
 *
 * 覆盖：目标键、产物版本（`artifact_ref`）、完整文案（标题/正文/标签）、封面、
 * 画幅、排期时间（UTC）与时区。任一批准字段改动都会得到不同指纹——前端据此
 * 自动清除该目标的确认并让整批冻结失效。后端只把它写进 `source_snapshot`，
 * 并复算 `computeBatchInputHash`（其中包含该指纹）来发现「批准后内容被换掉」。
 */
export function approvalInputHashOf(input: {
  targetKey?: string | null
  artifactRef: string
  caption?: { title?: string | null; description?: string | null; tags?: string[] | null } | null
  coverRef?: string | null
  ratio?: string | null
  scheduleTime?: string | null
  scheduleTz?: string | null
  visibility?: string | null
  platformOptions?: Record<string, string> | null
}): string {
  const caption = input.caption ?? {}
  const tags = Array.isArray(caption.tags) ? caption.tags.map((t) => String(t)) : []
  return approvalFingerprint([
    input.targetKey ?? '',
    input.artifactRef,
    caption.title ?? '',
    caption.description ?? '',
    tags.join(','),
    input.coverRef ?? '',
    input.ratio ?? '',
    canonicalUtcIso(input.scheduleTime) ?? '',
    input.scheduleTz || 'Asia/Shanghai',
    input.visibility ?? '',
    JSON.stringify(normalizePlatformOptions(input.platformOptions)),
  ])
}

/** 兼容别名：按后端 `approval_input_hash` 语义命名（等同于 `approvalFingerprint`）。 */
export function approvalInputHash(parts: string[]): string {
  return approvalFingerprint(parts)
}

// ---------------------------------------------------------------------------
// 时区：按所选 IANA 时区把「墙上时间」转成 UTC ISO（C2：不能按浏览器时区猜）
// ---------------------------------------------------------------------------

export type ScheduleTzError = 'invalid' | 'dst_gap' | 'dst_overlap'

export interface ScheduleToIsoResult {
  iso: string | null
  error: ScheduleTzError | null
}

interface WallParts {
  year: number
  month: number
  day: number
  hour: number
  minute: number
  second: number
}

function zoneFormatter(tz: string): Intl.DateTimeFormat {
  return new Intl.DateTimeFormat('en-US', {
    timeZone: tz,
    hourCycle: 'h23',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

function wallPartsAt(instantMs: number, formatter: Intl.DateTimeFormat): WallParts {
  const parts: Record<string, string> = {}
  for (const part of formatter.formatToParts(new Date(instantMs))) {
    if (part.type !== 'literal') {
      parts[part.type] = part.value
    }
  }
  const hour = Number(parts.hour) % 24
  return {
    year: Number(parts.year),
    month: Number(parts.month),
    day: Number(parts.day),
    hour,
    minute: Number(parts.minute),
    second: Number(parts.second),
  }
}

function wallToUtcMs(parts: WallParts): number {
  return Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute, parts.second)
}

function sameWall(a: WallParts, b: WallParts): boolean {
  return (
    a.year === b.year &&
    a.month === b.month &&
    a.day === b.day &&
    a.hour === b.hour &&
    a.minute === b.minute &&
    a.second === b.second
  )
}

/**
 * 把 `datetime-local` 的墙上时间按所选 IANA 时区转成 UTC ISO。
 *
 * - 空串：`{ iso: null, error: null }`（＝立即发布，由调用方决定是否允许为空）；
 * - 非法格式/不存在的日历日期/非法 IANA 时区：`invalid`；
 * - 夏令时跳变导致该墙上时间不存在：`dst_gap`（要求用户重新选择）；
 * - 夏令时回拨导致该墙上时间出现两次：`dst_overlap`（要求明确偏移后重选）。
 *
 * 过去的定时与权限等业务校验留给调用方（`iso` 仍给出，调用方判断是否过期）。
 */
export function scheduleToIsoInTz(localDateTime: string, tz: string): ScheduleToIsoResult {
  const text = (localDateTime ?? '').trim()
  if (!text) {
    return { iso: null, error: null }
  }
  const match = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?$/.exec(text)
  if (!match) {
    return { iso: null, error: 'invalid' }
  }
  const wanted: WallParts = {
    year: Number(match[1]),
    month: Number(match[2]),
    day: Number(match[3]),
    hour: Number(match[4]),
    minute: Number(match[5]),
    second: match[6] ? Number(match[6]) : 0,
  }
  if (
    wanted.month < 1 ||
    wanted.month > 12 ||
    wanted.day < 1 ||
    wanted.day > 31 ||
    wanted.hour > 23 ||
    wanted.minute > 59 ||
    wanted.second > 59
  ) {
    return { iso: null, error: 'invalid' }
  }
  const guessMs = wallToUtcMs(wanted)
  const check = new Date(guessMs)
  if (
    check.getUTCFullYear() !== wanted.year ||
    check.getUTCMonth() + 1 !== wanted.month ||
    check.getUTCDate() !== wanted.day
  ) {
    // 如 2026-02-30：JS 会自动进位到 3 月，必须拒绝
    return { iso: null, error: 'invalid' }
  }
  let formatter: Intl.DateTimeFormat
  try {
    formatter = zoneFormatter(tz.trim() || 'Asia/Shanghai')
  } catch {
    return { iso: null, error: 'invalid' }
  }
  const offsetAt = (instantMs: number): number =>
    wallToUtcMs(wallPartsAt(instantMs, formatter)) - instantMs

  const day = 24 * 60 * 60 * 1000
  const offsets = new Set<number>([
    offsetAt(guessMs - day),
    offsetAt(guessMs),
    offsetAt(guessMs + day),
  ])
  const candidates: number[] = []
  for (const offset of offsets) {
    const candidate = guessMs - offset
    if (sameWall(wallPartsAt(candidate, formatter), wanted)) {
      if (!candidates.includes(candidate)) {
        candidates.push(candidate)
      }
    }
  }
  if (candidates.length === 0) {
    return { iso: null, error: 'dst_gap' }
  }
  if (candidates.length > 1) {
    return { iso: null, error: 'dst_overlap' }
  }
  return { iso: new Date(candidates[0]).toISOString(), error: null }
}

// ---------------------------------------------------------------------------
// 派生枚举的中文标签（页面只显示中文，不把后端枚举直接印给用户）
// ---------------------------------------------------------------------------

export function outboundStateLabel(state: string): string {
  switch (state) {
    case 'not_called':
      return '尚未外发'
    case 'submitted':
      return '平台已接收'
    case 'rejected':
      return '平台明确拒收'
    case 'failed':
      return '明确未创建'
    case 'unknown':
      return '结果待核实'
    default:
      return '状态未知'
  }
}

export function platformStateLabel(state: string): string {
  switch (state) {
    case 'unverified':
      return '公开状态未核验'
    case 'under_review':
      return '审核中'
    case 'rejected':
      return '平台审核未通过'
    case 'public':
      return '已公开'
    default:
      return '状态未知'
  }
}

export function progressStageLabel(stage: string): string {
  switch (stage) {
    case 'pending_approval':
      return '待批准'
    case 'accepted':
      return '已受理'
    case 'scheduled':
      return '已排期'
    case 'uploading':
      return '上传中'
    case 'submitting':
      return '提交中'
    case 'finished':
      return '流程结束'
    case 'stopped':
      return '已停止'
    case 'cancelled':
      return '已取消'
    default:
      return '阶段未知'
  }
}

export function nextActionLabel(action: string): string {
  switch (action) {
    case 'wait':
      return '等待回执'
    case 'reconcile':
      return '按原命令查单'
    case 'retry_single_or_export':
      return '单目标重试或转导出'
    case 'check_receipt':
      return '查看回执'
    case 'download_or_verify':
      return '导出/手机发布后核实'
    case 'none':
      return '无需操作'
    default:
      return '未知动作'
  }
}

/** 成品媒体类型（按文件扩展名展示；ArtifactView 无独立 media_type 字段）。 */
export function artifactMediaLabel(artifact: Pick<ArtifactView, 'file_key' | 'cover_key'>): string {
  const key = (artifact.file_key || '').toLowerCase()
  const ext = key.includes('.') ? key.slice(key.lastIndexOf('.') + 1) : ''
  if (['mp4', 'mov', 'webm', 'm4v'].includes(ext)) {
    return '视频'
  }
  if (['png', 'jpg', 'jpeg', 'webp', 'gif'].includes(ext)) {
    return '图片'
  }
  if (['zip', 'pdf'].includes(ext)) {
    return '素材包'
  }
  return '成品'
}
