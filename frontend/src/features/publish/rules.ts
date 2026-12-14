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
  PublishTaskView,
  RunSnapshot,
} from '@/shared/api/types'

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

const SKINS: Record<string, Omit<PlatformSkin, 'label'>> = {
  douyin: { short: '抖', color: '#161823' },
  xiaohongshu: { short: '红', color: '#ff2442' },
  shipinhao: { short: '视', color: '#07c160' },
  bilibili: { short: 'B', color: '#00a1d6' },
  kuaishou: { short: '快', color: '#ff5000' },
  weibo: { short: '微', color: '#e6162d' },
  youtube: { short: 'Y', color: '#ff0000' },
}

export function platformSkin(platform: string, label: string): PlatformSkin {
  const skin = SKINS[platform] ?? { short: platform.slice(0, 1).toUpperCase(), color: '#6c4cf6' }
  return { label, ...skin }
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

/**
 * 单行子任务的展示语义与可用动作。
 *
 * 判定顺序：**先看 `outcome_state`（平台真实结果），再看 `status`**。
 * 理由：`unknown` 且 `status=failed` 的经典组合必须落到「待确认/查单」，
 * 不能因为 status 是 failed 就给出「重试」——那正是重复外发的入口。
 */
export function presentTask(
  task: PublishTaskView,
  run?: RunSnapshot | null,
): TaskPresentation {
  switch (task.outcome_state) {
    case 'confirmed':
      return {
        label: '已确认发布',
        tone: 'ok',
        note: task.published_url ? '平台已返回作品地址' : '平台回执确认已发布',
        actions: ['view'],
        canExport: false,
      }
    case 'failed':
    case 'rejected':
      return {
        label: task.outcome_state === 'rejected' ? '平台拒收' : '发布失败',
        tone: 'bad',
        note:
          task.outcome_state === 'rejected'
            ? '平台按规则拒收（如内容违规）：改文案后重试，或转导出'
            : '平台明确返回失败：可只重试这一条，或转导出',
        actions: ['retry'],
        canExport: true,
      }
    case 'unknown':
      /*
       * run 已经终结在 failed/dead，而任务还停在 queued：**这个子任务不会再
       * 往前走了**（适配器端口没注册，执行器在发送前就抛错）。此时写「排队中」
       * 是在骗用户「还在等」；写「失败」又会让用户以为可以整批重发。
       * 所以只说「外发未完成」，动作仍然只有查单（DS-05），不给重试。
       */
      /*
       * run 已经带着错误码停在 failed/dead/retrying：这个子任务**没有走完**。
       * 此时既不能说「排队中」（还在等，是假的），也不能说「发布失败」
       * （那是平台结论，我们并没有拿到回执）。只说「外发未完成」+ 错误码。
       */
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
          canExport: true,
        }
      }
      if (task.status === 'queued' || task.status === 'publishing') {
        return {
          label: task.status === 'queued' ? '排队中（结果未定）' : '发布中（结果未定）',
          tone: 'running',
          note: '已入队，平台结果尚未回执；入队不等于已发出',
          actions: ['view'],
          canExport: true,
        }
      }
      return {
        label: '待确认（平台回执未知）',
        tone: 'pending',
        note: '可能已发出，也可能没发出：先查单确认，别直接重发',
        actions: ['view', 'reconcile'],
        canExport: true,
      }
    default:
      return {
        label: '待确认（未识别结果）',
        tone: 'pending',
        note: '结果值不在已知范围内，按「待确认」处理：先查单',
        actions: ['view', 'reconcile'],
        canExport: true,
      }
  }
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
  const parts = [`${ok} 成功`]
  if (running > 0) {
    parts.push(`${running} 进行中`)
  }
  if (pending > 0) {
    parts.push(`${pending} 待确认`)
  }
  if (bad > 0) {
    parts.push(`${bad} 失败`)
  }
  return parts.join(' / ')
}

/** 批次里是否「部分成功」（有成功也有未定/失败）。 */
export function isPartialSuccess(tasks: PublishTaskView[]): boolean {
  const tones = tasks.map((task) => presentTask(task).tone)
  return tones.includes('ok') && (tones.includes('pending') || tones.includes('bad'))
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
