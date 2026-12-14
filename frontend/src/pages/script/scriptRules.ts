/**
 * 脚本页的纯逻辑（不碰 DOM、不发请求），单独放这里是为了能直接单测。
 *
 * 三件事在这里做，因为**错一次后果重**：
 * 1. 分镜归一化：后端 `ScriptRevisionView.storyboard` 的类型是
 *    `list[Any] | dict[str, Any] | None`（结构自由），前端必须先归一成
 *    「镜号 + 字段」再渲染，而不是把 JSON 原样 `<pre>` 出去。
 * 2. 修订倒序：后端 `PL-04` 已按 `version_no DESC` 返回，这里再排一次，
 *    是因为「历史列表的顺序」不能依赖调用方记性——顺序错会让用户点错版本。
 * 3. 内容指纹：`PL-05` 要的是**内容**指纹（title+script+storyboard），
 *    与 `PL-07` 返回的 `input_hash`（生成输入指纹）**不是一回事**。
 */

import type { RevisionSummary } from '@/shared/api/types'

// ---------------------------------------------------------------------------
// 分镜归一化
// ---------------------------------------------------------------------------

export interface StoryboardField {
  label: string
  value: string
}

export interface StoryboardBlock {
  index: number
  heading: string
  fields: StoryboardField[]
}

export interface StoryboardModel {
  /** 原始结构形态，用于空态措辞：没有分镜 vs 分镜是自由结构 */
  kind: 'none' | 'list' | 'object' | 'text'
  blocks: StoryboardBlock[]
  meta: StoryboardField[]
}

/** 常见字段的中文标签；未登记的键原样输出，**不猜语义**。 */
const FIELD_LABELS: Record<string, string> = {
  text: '文案',
  content: '文案',
  copy: '文案',
  script: '文案',
  narration: '旁白',
  voiceover: '旁白',
  description: '描述',
  desc: '描述',
  visual: '画面',
  visual_prompt: '画面',
  picture: '画面',
  image: '画面',
  duration: '时长',
  duration_sec: '时长',
  seconds: '时长',
  camera: '机位',
  angle: '机位',
  shot_type: '机位',
  motion: '动作',
  action: '动作',
  music: '声音',
  sfx: '声音',
  audio: '声音',
  bgm: '声音',
  subtitle: '字幕',
  caption: '字幕',
  transition: '转场',
  note: '备注',
  notes: '备注',
  remark: '备注',
}

/** 用来当镜号/章节名的键（值是数字或短字符串）。 */
const HEADING_KEYS = ['shot', 'shot_no', 'scene', 'scene_no', 'no', 'index', 'order', 'seq', 'step']

/** 分镜数组可能藏在哪个键下（后端结构自由，这里只认最常见的四种）。 */
const LIST_KEYS = ['shots', 'segments', 'scenes', 'frames']

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

/** 值 → 可读文本（嵌套对象不 `[object Object]`，也不直接 JSON 一坨）。 */
export function fieldText(value: unknown): string {
  if (value === null || value === undefined) {
    return '—'
  }
  if (typeof value === 'string') {
    return value
  }
  if (typeof value === 'number' || typeof value === 'boolean') {
    return String(value)
  }
  if (Array.isArray(value)) {
    return value.map((item) => fieldText(item)).join(' / ')
  }
  if (isPlainObject(value)) {
    return Object.entries(value)
      .map(([key, inner]) => `${key}=${fieldText(inner)}`)
      .join('，')
  }
  return String(value)
}

function blockFrom(item: unknown, position: number): StoryboardBlock {
  if (!isPlainObject(item)) {
    return {
      index: position,
      heading: `第 ${position} 镜`,
      fields: [{ label: '内容', value: fieldText(item) }],
    }
  }

  const headingKey = HEADING_KEYS.find((key) => item[key] !== undefined && item[key] !== null)
  const headingValue = headingKey ? fieldText(item[headingKey]) : ''
  const titleValue = typeof item.title === 'string' ? item.title : ''
  const heading = titleValue || (headingValue ? `第 ${headingValue} 镜` : `第 ${position} 镜`)

  const fields: StoryboardField[] = []
  for (const [key, value] of Object.entries(item)) {
    if (key === headingKey || (key === 'title' && headingValue === '' && titleValue !== '')) {
      continue
    }
    if (key === 'title') {
      continue
    }
    fields.push({ label: FIELD_LABELS[key] ?? key, value: fieldText(value) })
  }

  return { index: position, heading, fields }
}

/**
 * 把自由结构的分镜归一成可渲染的块。
 *
 * 不做「猜字段含义」的智能推断：认得出的键给中文标签，认不出的键原样显示，
 * 结构完全不认识时退回键值表——**始终不把 JSON 直接喂给用户**。
 */
export function normalizeStoryboard(raw: unknown): StoryboardModel {
  if (raw === null || raw === undefined) {
    return { kind: 'none', blocks: [], meta: [] }
  }

  if (typeof raw === 'string') {
    const text = raw.trim()
    if (!text) {
      return { kind: 'none', blocks: [], meta: [] }
    }
    return {
      kind: 'text',
      blocks: [{ index: 1, heading: '分镜', fields: [{ label: '内容', value: text }] }],
      meta: [],
    }
  }

  if (Array.isArray(raw)) {
    if (raw.length === 0) {
      return { kind: 'none', blocks: [], meta: [] }
    }
    return { kind: 'list', blocks: raw.map((item, i) => blockFrom(item, i + 1)), meta: [] }
  }

  if (isPlainObject(raw)) {
    const listKey = LIST_KEYS.find((key) => Array.isArray((raw as Record<string, unknown>)[key]))
    const meta: StoryboardField[] = []
    for (const [key, value] of Object.entries(raw)) {
      if (key === listKey) {
        continue
      }
      meta.push({ label: FIELD_LABELS[key] ?? key, value: fieldText(value) })
    }
    if (listKey) {
      const list = raw[listKey] as unknown[]
      return {
        kind: 'list',
        blocks: list.map((item, i) => blockFrom(item, i + 1)),
        meta,
      }
    }
    const entries = Object.entries(raw)
    if (entries.length === 0) {
      return { kind: 'none', blocks: [], meta: [] }
    }
    // 没有数组的纯对象：按「一镜一字段」的键值表渲染，仍是结构化展示
    return {
      kind: 'object',
      blocks: [{ index: 1, heading: '分镜', fields: meta }],
      meta: [],
    }
  }

  return {
    kind: 'object',
    blocks: [{ index: 1, heading: '分镜', fields: [{ label: '内容', value: fieldText(raw) }] }],
    meta: [],
  }
}

// ---------------------------------------------------------------------------
// 修订列表
// ---------------------------------------------------------------------------

/** 版本号从大到小。后端已如此返回，这里再排一次是防「顺序错 → 点错版本」。 */
export function sortRevisionsDesc(items: readonly RevisionSummary[]): RevisionSummary[] {
  return [...items].sort((a, b) => b.version_no - a.version_no)
}

const REVISION_STATUS_LABELS: Record<string, string> = {
  draft: '草稿',
  ready: '就绪',
  confirmed: '已确认',
  superseded: '已被取代',
}

export function revisionStatusLabel(status: string): string {
  return REVISION_STATUS_LABELS[status] ?? status
}

/** 未确认（draft 且没有确认时间）→ 历史列表要打「草稿」标记。 */
export function isDraftRevision(revision: Pick<RevisionSummary, 'status' | 'confirmed_at'>): boolean {
  return revision.status === 'draft' && !revision.confirmed_at
}

export function hashPrefix(hash: string | null | undefined, length = 8): string {
  if (!hash) {
    return '—'
  }
  return hash.slice(0, length)
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) {
    return '—'
  }
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) {
    return value
  }
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

/** 确认对话框里的内容摘要：让用户看清「我在确认哪一版」。 */
export function scriptSummary(script: string, length = 80): string {
  const flat = script.replace(/\s+/g, ' ').trim()
  return flat.length <= length ? flat : `${flat.slice(0, length)}…`
}

// ---------------------------------------------------------------------------
// 内容指纹
// ---------------------------------------------------------------------------

/**
 * 指纹**不在前端计算**。
 *
 * `PL-07`（`ScriptRevisionView.content_hash`）与 `PL-04` POST
 * （`RevisionCreated.content_hash`）都直接返回服务端算好的内容指纹，
 * `PL-05` 确认时原样回传即可。
 *
 * 曾经这里复刻过一遍 Python 的 `json.dumps(sort_keys=True)` + sha256，理由是
 * 「要证明用户确认的是他屏幕上看到的那份内容」。真实原因是当时后端不返回指纹。
 * 现在后端返回了，复刻版已删除——它永远无法保证逐字节一致（实测：`3.0`、
 * `1e16`、`1e-7` 三族浮点在 Python/JS 下序列化不同），而复刻错的指纹只会让
 * 合法内容被 409 拒确认。
 *
 * 仍由前端负责的是**展示**：`hashPrefix()`（截前 8 位）与「确认前必须看见
 * 版本号 + 指纹 + 正文摘要」这条交互约束。
 */
