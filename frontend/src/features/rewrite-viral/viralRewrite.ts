/**
 * 仿写（`VR-03`）与版本确认/交接（`VR-04`/`VR-05`）的纯逻辑。
 *
 * ## 为什么这里要自己实现 sha256
 *
 * 两个指纹都由**后端对「一段 UTF-8 文本」做 sha256**：
 * - `VR-04` 的 `version_hash`：`sha256(adapted_script)`（后端 `_sha256_hex`，
 *   比对时允许前缀）
 * - `VR-03` 的 `input_hash`：只做审计与幂等，服务端不回算
 *
 * 这与 `pages/script/scriptRules.ts` 里**删掉**过的那种「复刻 Python
 * `json.dumps`」完全不是一回事：那边要序列化嵌套结构（浮点/顺序都会分叉），
 * 这里只是对原始字符串取散列，任何语言结果都逐字节相同。用同步实现而不是
 * `crypto.subtle`，是因为后者是异步且在 jsdom 里不保证存在——确认按钮
 * 的回调不该因为测试环境缺 API 而变成「算不出指纹就不给确认」。
 *
 * ## 为什么仿写必须可追溯
 *
 * `23` §1 的原文是「爆款输入形成**可追溯仿写修订**再交接生产，**不直接搬运**」。
 * 可追溯 = 每个版本都能回答三件事：基于哪个 `viral_id`、基于该素材的哪次
 * 输入（`source_hash` / 版本号）、用什么设置改的。所以仿写请求的 `input_hash`
 * 要把这些输入固定拼进去，UI 也把「这是改写自某爆款的第 N 版」摆在标题上，
 * 而不是让它看起来像原创。
 */

import type {
  ViralItemView,
  ViralRewriteRequest,
  ViralVersionSummaryView,
  ViralVersionView,
} from '@/shared/api/types'

// ---------------------------------------------------------------------------
// sha256（同步、纯函数）
// ---------------------------------------------------------------------------

const K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
])

function rotr(value: number, shift: number): number {
  return ((value >>> shift) | (value << (32 - shift))) >>> 0
}

/** `sha256(text)` 的小写十六进制。与后端 `hashlib.sha256(text.encode()).hexdigest()` 一致。 */
export function sha256Hex(text: string): string {
  const bytes = new TextEncoder().encode(text)
  const bitLength = bytes.length * 8
  // 补 0x80 + 长度（8 字节大端），总长补齐到 64 的整数倍
  const paddedLength = (((bytes.length + 9) + 63) >> 6) << 6
  const padded = new Uint8Array(paddedLength)
  padded.set(bytes)
  padded[bytes.length] = 0x80
  const view = new DataView(padded.buffer)
  view.setUint32(paddedLength - 8, Math.floor(bitLength / 0x100000000), false)
  view.setUint32(paddedLength - 4, bitLength >>> 0, false)

  const h = new Uint32Array([
    0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
  ])
  const w = new Uint32Array(64)

  for (let offset = 0; offset < paddedLength; offset += 64) {
    for (let i = 0; i < 16; i += 1) {
      w[i] = view.getUint32(offset + i * 4, false)
    }
    for (let i = 16; i < 64; i += 1) {
      const s0 = rotr(w[i - 15]!, 7) ^ rotr(w[i - 15]!, 18) ^ (w[i - 15]! >>> 3)
      const s1 = rotr(w[i - 2]!, 17) ^ rotr(w[i - 2]!, 19) ^ (w[i - 2]! >>> 10)
      w[i] = (w[i - 16]! + s0 + w[i - 7]! + s1) >>> 0
    }

    let [a, b, c, d, e, f, g, hh] = [h[0]!, h[1]!, h[2]!, h[3]!, h[4]!, h[5]!, h[6]!, h[7]!]
    for (let i = 0; i < 64; i += 1) {
      const S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)
      const ch = (e & f) ^ (~e & g)
      const temp1 = (hh + S1 + ch + K[i]! + w[i]!) >>> 0
      const S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)
      const maj = (a & b) ^ (a & c) ^ (b & c)
      const temp2 = (S0 + maj) >>> 0
      hh = g
      g = f
      f = e
      e = (d + temp1) >>> 0
      d = c
      c = b
      b = a
      a = (temp1 + temp2) >>> 0
    }
    h[0] = (h[0]! + a) >>> 0
    h[1] = (h[1]! + b) >>> 0
    h[2] = (h[2]! + c) >>> 0
    h[3] = (h[3]! + d) >>> 0
    h[4] = (h[4]! + e) >>> 0
    h[5] = (h[5]! + f) >>> 0
    h[6] = (h[6]! + g) >>> 0
    h[7] = (h[7]! + hh) >>> 0
  }

  return Array.from(h, (value) => value.toString(16).padStart(8, '0')).join('')
}

/** `VR-04` 的 `version_hash`：确认的就是「这一版文案」。 */
export function versionHash(adaptedScript: string): string {
  return sha256Hex(adaptedScript)
}

export function hashPrefix(hash: string | null | undefined, length = 8): string {
  return hash ? hash.slice(0, length) : '—'
}

// ---------------------------------------------------------------------------
// 仿写设置
// ---------------------------------------------------------------------------

export interface RewriteSettings {
  writeStyle: string
  targetPlatform: string
  variantsCount: number
  modelVersionId: string
}

export type RewriteErrors = Partial<Record<keyof RewriteSettings, string>>

export function emptyRewriteSettings(): RewriteSettings {
  return { writeStyle: '', targetPlatform: '', variantsCount: 1, modelVersionId: '' }
}

/** 常用风格：只是输入建议，用户可以自己填（后端上限 32 字）。 */
export const WRITE_STYLE_OPTIONS = ['口播解说', '剧情反转', '测评对比', '干货清单', '情绪共鸣'] as const

export function validateRewriteSettings(settings: RewriteSettings): RewriteErrors {  const errors: RewriteErrors = {}
  if (!settings.writeStyle.trim()) {
    errors.writeStyle = '请填写仿写风格'
  }
  if (!settings.targetPlatform.trim()) {
    errors.targetPlatform = '请填写目标平台/投放位'
  }
  if (settings.variantsCount < 1) {
    errors.variantsCount = '至少生成 1 个版本'
  }
  return errors
}

export function hasRewriteErrors(errors: RewriteErrors): boolean {
  return Object.keys(errors).length > 0
}

/**
 * 仿写输入摘要。
 *
 * 后端不回算这个值，它只用于「同一次意图给同一个键」和事后审计，所以固定
 * 字段顺序拼串即可（用 JSON.stringify 会因为键顺序不同得到不同指纹）。
 * 但**素材身份必须进指纹**：换了一个爆款、或素材的输入版本变了，就是另一次
 * 改写，不能复用上一次的键。
 */
export function rewriteInputHash(item: ViralItemView, settings: RewriteSettings): string {
  const parts = [
    'viral-rewrite/v1',
    item.viral_id,
    String(item.source_revision),
    item.source_hash ?? '-',
    settings.writeStyle.trim(),
    settings.targetPlatform.trim(),
    String(settings.variantsCount),
    settings.modelVersionId.trim() || '-',
  ]
  return sha256Hex(parts.join('|'))
}

export function buildRewriteRequest(item: ViralItemView, settings: RewriteSettings): ViralRewriteRequest {
  const body: ViralRewriteRequest = {
    write_style: settings.writeStyle.trim(),
    target_platform: settings.targetPlatform.trim(),
    variants_count: settings.variantsCount,
    input_hash: rewriteInputHash(item, settings),
  }
  const model = settings.modelVersionId.trim()
  if (model) {
    body.model_version_id = model
  }
  return body
}

/** 幂等键：同一个素材 + 同一份输入摘要 → 同一个键（连点不会排两次队）。 */
export function rewriteIdempotencyKey(item: ViralItemView, settings: RewriteSettings): string {
  return `viral-rewrite-${rewriteInputHash(item, settings).slice(0, 40)}`
}

// ---------------------------------------------------------------------------
// 分析证据展示（结构 / 钩子 / 降级）
// ---------------------------------------------------------------------------

export interface EvidenceField {
  label: string
  value: string
}

export interface EvidenceSection {
  key: string
  title: string
  fields: EvidenceField[]
  /** 空态措辞：这一步没产出内容，别用空盒子糊过去。 */
  emptyHint?: string
}

const STRUCTURE_LABELS: Record<string, string> = {
  status: '结构状态',
  schema_version: '结构版本',
  hook: '开场钩子',
  opening: '开场',
  opening_hook: '开场钩子',
  pain_point: '痛点',
  problem: '问题',
  solution: '方案',
  promise: '承诺',
  proof: '佐证',
  credibility: '可信度',
  cta: '行动号召',
  call_to_action: '行动号召',
  rhythm: '节奏',
  pacing: '节奏',
  emotion: '情绪曲线',
  tone: '语气',
  segments: '段落结构',
  sections: '段落结构',
  structure: '结构',
  summary: '摘要',
  keywords: '关键词',
  audience: '目标人群',
  platform: '平台',
}

function fieldText(value: unknown): string {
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
  if (typeof value === 'object') {
    return Object.entries(value as Record<string, unknown>)
      .map(([key, inner]) => `${STRUCTURE_LABELS[key] ?? key}：${fieldText(inner)}`)
      .join('；')
  }
  return String(value)
}

function structureFields(structure: Record<string, unknown>): EvidenceField[] {
  return Object.entries(structure)
    // `status` / `schema_version` 是导入时落的**占位标记**
    // （`{status:'pending_analysis', schema_version:1}`），不是拆解结果。
    // 原样展示会让页面出现英文枚举（`pending_analysis`），也把内部字段
    // 当成「分析结论」给用户看。
    .filter(([key]) => key !== 'status' && key !== 'schema_version')
    .map(([key, value]) => ({
      label: STRUCTURE_LABELS[key] ?? key,
      value: fieldText(value),
    }))
}

/**
 * 证据分三块：结构拆解、钩子、降级说明。
 *
 * `degrades` 必须单独摆出来：异步分析失败时后端会把「哪一步没跑成」放这里，
 * 页面如果只显示结构，用户会以为分析是完整的。
 */
export function evidenceSections(item: ViralItemView): EvidenceSection[] {
  const sections: EvidenceSection[] = []

  const structureEntries = Object.entries(item.structure ?? {})
  const onlyPlaceholder =
    structureEntries.length > 0 &&
    structureEntries.every(([key]) => key === 'status' || key === 'schema_version') &&
    item.structure.status === 'pending_analysis'

  sections.push({
    key: 'structure',
    title: '结构拆解',
    fields: structureFields(item.structure ?? {}),
    emptyHint: onlyPlaceholder ? '结构拆解尚未产出（后台仍在处理），稍后刷新再看。' : undefined,
  })

  sections.push({
    key: 'hooks',
    title: '钩子',
    fields: (item.hooks ?? []).map((hook, index) => ({
      label: `钩子 ${index + 1}`,
      value: fieldText(hook),
    })),
    emptyHint: '这一次没有产出钩子。',
  })

  const degradeFields: EvidenceField[] = (item.degrades ?? []).map((degrade, index) => ({
    label: `降级 ${index + 1}`,
    value: fieldText(degrade),
  }))
  if (item.infringement_risk) {
    degradeFields.push({ label: '侵权风险', value: '检出风险，交接前需人工复核' })
  }
  degradeFields.push({ label: '合规确认', value: item.compliance_confirmed ? '已确认' : '未确认' })
  degradeFields.push({ label: '授权声明', value: item.rights_declared ? '已声明' : '缺失' })

  sections.push({
    key: 'degrades',
    title: '降级与合规',
    fields: degradeFields,
    emptyHint: '无降级项。',
  })

  return sections
}

// ---------------------------------------------------------------------------
// 版本列表
// ---------------------------------------------------------------------------

/** 版本号倒序。后端已按 `version_no DESC` 返回，这里再排一次防「点错版本」。 */
export function sortVersionsDesc(
  items: readonly ViralVersionSummaryView[],
): ViralVersionSummaryView[] {
  return [...items].sort((a, b) => b.version_no - a.version_no)
}

const VERSION_STATUS_LABELS: Record<string, string> = {
  draft: '草稿（未确认）',
  confirmed: '已确认',
  superseded: '已被取代',
  handed_off: '已交接生产',
}

export function versionStatusLabel(status: string): string {
  return VERSION_STATUS_LABELS[status] ?? status
}

export function versionSummary(adaptedScript: string, length = 90): string {
  const flat = adaptedScript.replace(/\s+/g, ' ').trim()
  return flat.length <= length ? flat : `${flat.slice(0, length)}…`
}

/** 确认前必须能算出「我确认的是哪一版文案」的指纹（后端会重算比对）。 */
export function versionFingerprint(version: Pick<ViralVersionView, 'adapted_script'>): string {
  return sha256Hex(version.adapted_script)
}

/**
 * 交接幂等键：与后端「没给 `Idempotency-Key` 时的派生值」同形
 * （`viral-handoff:<version_id>`）。连点两次拿到同一个键，仓储的唯一约束
 * 拦住第二个生产任务。
 */
export function handoffIdempotencyKey(versionId: string): string {
  return `viral-handoff:${versionId}`
}
