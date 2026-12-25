/**
 * 爆款页的纯逻辑（不碰 DOM、不发请求），单独放这里是为了能直接单测。
 *
 * ## 为什么表要与「真实字段」对齐而不是照着原型抄
 *
 * 原型 `renderViral` 的导入历史是**三条写死的假记录**（`SparkRise(2).html:1658-1660`），
 * 结构拆解报告的四个值也是写死的文案。照抄等于把演示数据当产品：
 * 页面会永远显示「已拆解」，而真实的 `viral_viral.status` 可能还停在 `imported`。
 * 所以这里每个中文标签都从**后端字段**推导，字段缺就如实说缺。
 *
 * ## 英文枚举一律不外露
 *
 * `queued/running/succeeded/failed/pending/archived` 这类原始枚举不进页面文案，
 * `*Label()` 的兜底是「未知状态（<code>）」而不是把枚举原样吐出来。
 */

import type { ViralItemView, ViralVersionSummaryView, ViralVersionView } from '@/shared/api/types'

/** 原型 `renderViral` 的三个导入 tab（文案逐字）。 */
export type ImportTab = 'link' | 'video' | 'text'

export const IMPORT_TABS: readonly { value: ImportTab; label: string }[] = [
  { value: 'link', label: '爆款链接' },
  { value: 'video', label: '上传视频' },
  { value: 'text', label: '粘贴文案' },
]

/** 合规声明原文（原型 `:1653` 逐字）。 */
export const COMPLIANCE_NOTICE =
  '合规声明：仅用于内部参考策划，禁止直接搬运原画面、口播、音乐与人设。检测到侵权风险将限制直搬。'

/** 合规勾选文案（原型 `:1654` 逐字）。 */
export const COMPLIANCE_CHECK_LABEL = '我已阅读并确认合规声明，仅用于内部策划参考'

/** 未勾选合规时的**唯一**禁用原因（两个按钮共用同一句话）。 */
export const COMPLIANCE_BLOCK_REASON = '需先确认合规声明'

/**
 * 仿写风格：**显示中文、提交英文码**。
 *
 * 原型 `:1664` 的三个 option 是「真实生活感 / 专业测评感 / 轻松幽默」，
 * 但后端 `viral_viral_version.write_style` 是 `varchar(32) ascii`，
 * 仓储 `WRITE_STYLES = {real_life, dramatic, humor, emotional, professional, custom}`
 * （`repositories.py:96`）。直接把中文发过去，worker 建版本时会被 400 拒绝
 * 且**不会报错到页面上**——用户以为仿写成功了，其实一版都没落库。
 * 所以这里做一张码表，前端只提交码、只显示中文。
 */
export const WRITE_STYLE_OPTIONS: readonly { value: string; label: string }[] = [
  { value: 'real_life', label: '真实生活感' },
  { value: 'professional', label: '专业测评感' },
  { value: 'humor', label: '轻松幽默' },
]

/** 风格码 → 中文（版本卡回显用；未知码不裸奔）。 */
export function writeStyleLabel(code: string): string {
  const hit = WRITE_STYLE_OPTIONS.find((option) => option.value === code)
  if (hit) {
    return hit.label
  }
  if (code === 'dramatic') {
    return '剧情反转'
  }
  if (code === 'emotional') {
    return '情绪共鸣'
  }
  if (code === 'custom') {
    return '自定义风格'
  }
  return code ? '未登记风格' : '未设置风格'
}

/** 目标平台（原型 `:1664` 的三个 option，逐字）。 */
export const TARGET_PLATFORM_OPTIONS: readonly string[] = ['抖音', '小红书', '视频号']

/** 爆款视频上限：100MB（`VR-01` 视频路径的前端前置校验）。 */
export const MAX_VIDEO_BYTES = 100 * 1024 * 1024

/** 视频允许的 MIME（后端 `ALLOWED_CONTENT_TYPES` 的视频子集）。 */
export const VIDEO_MIME_TYPES: readonly string[] = ['video/mp4', 'video/quicktime']

/**
 * 素材状态中文。**`imported` 不等于「已拆解」**——它只是登记成功。
 */
const ITEM_STATUS_LABELS: Record<string, string> = {
  imported: '待拆解',
  structuring: '拆解中',
  structured: '已拆解',
  adapting: '仿写中',
  adapted: '已仿写',
  confirmed: '已确认',
  failed: '处理失败',
  archived: '已归档',
}

export type ChipTone = 'g' | 'y' | 'bad'

export function itemStatusLabel(status: string): string {
  const known = ITEM_STATUS_LABELS[status]
  if (known) {
    return known
  }
  // 未知枚举不原样外露：给中文兜底，代码放括号里供排查
  return status ? `未知状态（${status}）` : '未知状态'
}

export function itemStatusTone(status: string): ChipTone {
  if (status === 'structured' || status === 'adapted' || status === 'confirmed') {
    return 'g'
  }
  if (status === 'failed') {
    return 'bad'
  }
  return 'y'
}

/** 版本状态（`VR-07` / `VR-08` 的 `status`）。 */
const VERSION_STATUS_LABELS: Record<string, string> = {
  draft: '待审核',
  confirmed: '已确认',
  superseded: '已被取代',
  handed_off: '已交接生产',
}

export function versionStatusLabel(status: string): string {
  const known = VERSION_STATUS_LABELS[status]
  if (known) {
    return known
  }
  return status ? `未知状态（${status}）` : '未知状态'
}

/** 版本卡上的状态 chip：能生产（已确认且 producible）才给「可生产」。 */
export function versionChip(status: string, producible: boolean): { label: string; tone: ChipTone } {
  if (status === 'confirmed' && producible) {
    return { label: '可生产', tone: 'g' }
  }
  return { label: versionStatusLabel(status), tone: status === 'failed' ? 'bad' : 'y' }
}

/** 导入方式中文（历史表「来源」列）。 */
const SOURCE_LABELS: Record<string, string> = {
  url: '链接',
  text: '文案',
  object: '视频',
  file: '文件',
}

export function sourceLabel(importType: string): string {
  return SOURCE_LABELS[importType] ?? '未知来源'
}

/** 导入方式的中文全称（用于 tab 与标题）。 */
export function importTypeHint(importType: string): string {
  if (importType === 'url') {
    return '链接导入'
  }
  if (importType === 'object' || importType === 'file') {
    return '视频上传'
  }
  if (importType === 'text') {
    return '文案粘贴'
  }
  return '未知方式'
}

/**
 * 「爆款」列的显示名。
 *
 * 后端**没有标题字段**（`viral_viral` 只有 `source_url`，`ViralItemView` 也不回传
 * 文案原文），所以这里按「有链接取链接、没有就给素材号」推导，
 * 不编造一个看起来像标题的假名字。
 */
export function itemTitle(item: Pick<ViralItemView, 'viral_id' | 'source_url' | 'import_type'>, maxLength = 28): string {
  const raw = item.source_url?.trim() ?? ''
  if (!raw) {
    return item.import_type === 'text' || item.import_type === 'object'
      ? `${importTypeHint(item.import_type)}·${item.viral_id.slice(-6)}`
      : `素材 ${item.viral_id.slice(-6)}`
  }
  return raw.length <= maxLength ? raw : `${raw.slice(0, maxLength)}…`
}

/** 结构拆解的四行（原型 `:1662` 的字段名逐字）。 */
export const STRUCTURE_FIELDS: readonly { key: string; label: string; candidates: readonly string[] }[] = [
  { key: 'hook', label: '前 3 秒钩子', candidates: ['hook', 'hook_3s', 'opening_hook', 'opening'] },
  { key: 'rhythm', label: '叙事节奏', candidates: ['rhythm', 'narrative', 'narrative_rhythm', 'pace'] },
  { key: 'selling', label: '卖点表达', candidates: ['selling_points', 'selling', 'value_proposition', 'merchandising'] },
  { key: 'shots', label: '镜头逻辑', candidates: ['shots', 'shot_logic', 'camera', 'shot_count'] },
]

export interface StructureRow {
  key: string
  label: string
  /** 有值 = 真拆解结果；`null` = 该维度没有结果。 */
  value: string | null
}

function asText(value: unknown): string | null {
  if (value === null || value === undefined) {
    return null
  }
  if (typeof value === 'string') {
    const trimmed = value.trim()
    return trimmed ? trimmed : null
  }
  if (typeof value === 'number' || typeof value === 'boolean') {
    return String(value)
  }
  if (Array.isArray(value)) {
    const parts = value.map((item) => (typeof item === 'string' ? item : JSON.stringify(item))).filter(Boolean)
    return parts.length > 0 ? parts.join(' → ') : null
  }
  if (typeof value === 'object') {
    // 结构里常见的是 {label|scene, text|desc} 形式：取第一个可读值，不强行拼 JSON
    const record = value as Record<string, unknown>
    for (const key of ['text', 'summary', 'label', 'desc', 'description', 'value']) {
      const hit = asText(record[key])
      if (hit) {
        return hit
      }
    }
    return JSON.stringify(value)
  }
  return null
}

/**
 * 从 `structure` JSON 抽四行。
 *
 * `structure` 是异步 run 的产出，键名没有强 schema（`viral.py` 只要求非空对象），
 * 所以按「候选键」逐个试，全不命中就如实空着——**不拿别的维度凑数**。
 */
export function structureRows(structure: Record<string, unknown> | null | undefined): StructureRow[] {
  const source = structure ?? {}
  return STRUCTURE_FIELDS.map((field) => {
    let value: string | null = null
    for (const candidate of field.candidates) {
      value = asText(source[candidate])
      if (value) {
        break
      }
    }
    return { key: field.key, label: field.label, value }
  })
}

/**
 * 结构是否已就绪。
 *
 * 后端导入时落的是占位 `{status:'pending_analysis', schema_version:1}`，
 * 所以「有 structure 对象」不等于「已拆解」——必须四个维度里至少有一个真值。
 */
export function structureReady(structure: Record<string, unknown> | null | undefined): boolean {
  return structureRows(structure).some((row) => Boolean(row.value))
}

/** 结构拆解的失败/未就绪说明（把真实 `error_code` 带出来，不美化成一句话）。 */
export function structureGapText(item: ViralItemView): string {
  if (item.error_code) {
    return `结构拆解未完成：error_code=${item.error_code}（素材状态：${itemStatusLabel(item.status)}）`
  }
  return (
    `结构拆解尚未产出（素材状态：${itemStatusLabel(item.status)}）。` +
    '后台分析 run 完成后会回写结构；链接/视频没有可读文案时需改用「粘贴文案」导入后再拆解。'
  )
}

/**
 * `VR-01` 分析 run 的中文进度（`GET /api/v1/viral/runs/{run_id}` 的 `status`）。
 *
 * 英文枚举不外露；`E7001` 是「来源不能解析/缺少可读文本」的确定性失败，
 * 页面直接告诉用户「需补文案」而不是笼统的失败。
 */
export function importRunStatusLabel(
  status: string,
  terminal: boolean,
  errorCode?: string | null,
): string {
  if (status === 'succeeded') {
    return '结构拆解完成'
  }
  if (status === 'failed' || status === 'cancelled' || status === 'dead') {
    return errorCode === 'E7001' ? '需补充文案或改用文本导入' : '结构拆解失败'
  }
  if (status === 'running' || status === 'retrying' || status === 'finalizing') {
    return '结构拆解中'
  }
  if (status === 'queued' || status === 'created' || status === 'awaiting_reservation') {
    return terminal ? '受理已结束' : '已受理，等待拆解'
  }
  return terminal ? '分析已结束' : '已受理，等待拆解'
}

/** 版本卡（原型 `.version`）。 */
export interface VersionCard {
  versionId: string
  /** `v1` / `v2` … */
  badge: string
  /** 卡片标题：文案首句（后端没有独立标题字段） */
  title: string
  chipLabel: string
  chipTone: ChipTone
  summary: string
  /** `已植入 <品牌> · <平台> · <风格>` 真实来源：版本的 platform / style */
  meta: string
  status: string
  producible: boolean
  selected: boolean
}

/** 取文案首句当标题（版本正文是 `adapted_script`）。 */
export function scriptHeadline(script: string, maxLength = 24): string {
  const flat = script.replace(/\s+/g, ' ').trim()
  if (!flat) {
    return '（空文案）'
  }
  const cut = flat.split(/[。！？!?；;\n]/)[0]?.trim() || flat
  return cut.length <= maxLength ? `${cut}。` : `${cut.slice(0, maxLength)}…`
}

/**
 * 摘要 = **去掉标题那句之后**的正文。
 *
 * 后端没有独立标题字段，卡片标题取首句（`scriptHeadline`）。若摘要也从
 * 第一句开始，卡片上就会出现同一句话两遍——看起来像渲染 bug。
 */
export function versionSummary(script: string, maxLength = 60): string {
  const flat = script.replace(/\s+/g, ' ').trim()
  const firstBreak = flat.search(/[。！？!?；;]/)
  const rest = firstBreak >= 0 ? flat.slice(firstBreak + 1).trim() : flat
  const body = rest || flat
  return body.length <= maxLength ? body : `${body.slice(0, maxLength)}…`
}

export function versionCard(
  detail: ViralVersionView,
  brandName: string,
  selected: boolean,
): VersionCard {
  const chip = versionChip(detail.status, detail.producible)
  return {
    versionId: detail.version_id,
    badge: `v${detail.version_no}`,
    title: scriptHeadline(detail.adapted_script),
    chipLabel: chip.label,
    chipTone: chip.tone,
    summary: versionSummary(detail.adapted_script),
    meta: `已植入 ${brandName} · ${detail.target_platform} · ${writeStyleLabel(detail.write_style)}`,
    status: detail.status,
    producible: detail.producible,
    selected,
  }
}

/** 排序：版本号倒序（新的在前）。列表页与右栏一致。 */
export function sortVersionsDesc(list: readonly ViralVersionSummaryView[]): ViralVersionSummaryView[] {
  return [...list].sort((a, b) => b.version_no - a.version_no)
}

/** 视频文件的前端前置校验（大小 / 类型）。**通过这里不代表后端会过。** */
export interface VideoCheck {
  ok: boolean
  message?: string
}

export function checkVideoFile(file: { name: string; size: number; type: string }): VideoCheck {
  const mime = file.type.split(';')[0]?.trim().toLowerCase() ?? ''
  const ext = file.name.includes('.') ? file.name.split('.').pop()?.toLowerCase() ?? '' : ''
  const typeOk = VIDEO_MIME_TYPES.includes(mime) || ((!mime || mime === '') && (ext === 'mp4' || ext === 'mov'))
  if (!typeOk) {
    return { ok: false, message: '只接受 mp4 / mov 视频' }
  }
  if (file.size <= 0) {
    return { ok: false, message: '文件为空，无法上传' }
  }
  if (file.size > MAX_VIDEO_BYTES) {
    return { ok: false, message: '视频超过 100MB，已拒绝上传' }
  }
  return { ok: true }
}

/** 链接的基本格式校验（**不做可达性探测**——那等于在前端做 SSRF 试探）。 */
export function checkSourceUrl(value: string): string | null {
  const trimmed = value.trim()
  if (!trimmed) {
    return '请粘贴爆款链接'
  }
  try {
    const url = new URL(trimmed)
    if (url.protocol !== 'http:' && url.protocol !== 'https:') {
      return '链接必须是 http(s) 地址'
    }
  } catch {
    return '链接格式不合法（需以 http:// 或 https:// 开头）'
  }
  return null
}

/** 文案校验：不能为空。 */
export function checkSourceText(value: string): string | null {
  return value.trim() ? null : '请粘贴爆款标题与口播文案'
}

/**
 * 生产域状态中文（`VR-05` 回执的 `status`，来自 production 的 generate_task）。
 *
 * **不把英文原始枚举摆到页面上**：用户读不懂 `generating`/`queued`，
 * 未知值也只说「状态未识别」，不吐原始串。
 */
const PRODUCTION_STATUS_LABELS: Record<string, string> = {
  generating: '生产中',
  queued: '排队中',
  running: '运行中',
  succeeded: '已完成',
  failed: '已失败',
  pending: '待处理',
  archived: '已归档',
  ready: '已就绪',
}

export function productionStatusLabel(status: string): string {
  const known = PRODUCTION_STATUS_LABELS[status]
  if (known) {
    return known
  }
  return status ? '状态未识别' : '状态未知'
}
