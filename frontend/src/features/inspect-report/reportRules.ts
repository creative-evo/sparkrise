/**
 * 报告页的**纯规则**：query 校验、类型枚举、证据/建议的防御式解析。
 *
 * `/report?type=&id=` 的 `type`/`id` 校验是 `23` §3 明写的验收点，
 * 且 §2 要求「缺 ID 显示可恢复错误，不猜全局第一条」——所以校验放在
 * 这里做成纯函数，页面在**发任何请求之前**先过一遍。
 */

import { REPORT_TYPE_LABEL, REPORT_TYPE_VALUES } from '@/shared/api/types'
import type { ReportType } from '@/shared/api/types'

export type ReportQueryProblemCode = 'missing-type' | 'missing-id' | 'invalid-type'

export interface ReportQueryProblem {
  code: ReportQueryProblemCode
  /** 面向用户的一句话（直接进 States 的 description） */
  message: string
}

export type ParsedReportQuery =
  | { ok: true; type: ReportType; id: string }
  | { ok: false; problem: ReportQueryProblem }

/** 单值 query（`?a=1&a=2` 取第一个，空串视为缺失）。 */
function firstValue(value: unknown): string | null {
  const raw = Array.isArray(value) ? value[0] : value
  return typeof raw === 'string' && raw.trim() ? raw.trim() : null
}

export function isReportType(value: string): value is ReportType {
  return (REPORT_TYPE_VALUES as readonly string[]).includes(value)
}

export function reportTypeLabel(value: string): string {
  return isReportType(value) ? REPORT_TYPE_LABEL[value] : `${value}（未知类型）`
}

/**
 * 校验 `/report` 的 query。
 *
 * 三种失败都要能恢复：
 * - 缺 `type`：不知道要读哪种报告，不能猜
 * - 缺 `id`：不知道读哪一份，不能回落「最新一份」
 * - `type` 非法：后端 `Literal[...]` 也不接受，提前拒绝，省一次 422
 */
export function parseReportQuery(query: Record<string, unknown>): ParsedReportQuery {
  const type = firstValue(query.type)
  const id = firstValue(query.id)
  if (!type) {
    return {
      ok: false,
      problem: { code: 'missing-type', message: '缺少 type 参数：不知道要看哪一类报告' },
    }
  }
  if (!isReportType(type)) {
    return {
      ok: false,
      problem: {
        code: 'invalid-type',
        message: `type 不合法：只接受 ${REPORT_TYPE_VALUES.join(' / ')}`,
      },
    }
  }
  if (!id) {
    return {
      ok: false,
      problem: { code: 'missing-id', message: '缺少 id 参数：不知道要看哪一份报告' },
    }
  }
  return { ok: true, type, id }
}

// ---------------------------------------------------------------------------
// 证据：后端是 list[Any]，只能防御式展示
// ---------------------------------------------------------------------------

export interface EvidenceField {
  label: string
  value: string
}

export interface EvidenceEntry {
  /** 展示用标题（没有可用字段时给「证据 #n」） */
  title: string
  fields: EvidenceField[]
}

const TITLE_KEYS = ['title', 'label', 'name', 'metric', 'source']

function primitiveText(value: unknown): string | null {
  if (typeof value === 'string') {
    return value
  }
  if (typeof value === 'number' || typeof value === 'boolean') {
    return String(value)
  }
  if (value === null) {
    return '—'
  }
  return null
}

function stringify(value: unknown): string {
  try {
    const text = JSON.stringify(value)
    return text.length > 120 ? `${text.slice(0, 120)}…` : text
  } catch {
    return '[无法展示]'
  }
}

/**
 * 把 `evidence` 摊平成「标题 + 键值对」，不吐一整段原始 JSON。
 *
 * 为什么不做成图表：证据是 AI 回填的自由结构，字段名都不固定；
 * 硬画图表会把「不知道是什么的数字」画成「看起来很确定的洞见」。
 */
export function toEvidenceEntries(evidence: readonly unknown[]): EvidenceEntry[] {
  return evidence.map((item, index) => {
    if (item === null || typeof item !== 'object' || Array.isArray(item)) {
      return {
        title: `证据 #${index + 1}`,
        fields: [{ label: '内容', value: primitiveText(item) ?? stringify(item) }],
      }
    }
    const record = item as Record<string, unknown>
    const titleKey = TITLE_KEYS.find((key) => typeof record[key] === 'string' && record[key])
    const title = titleKey ? String(record[titleKey]) : `证据 #${index + 1}`
    const fields: EvidenceField[] = []
    for (const [key, value] of Object.entries(record)) {
      if (key === titleKey) {
        continue
      }
      const text = primitiveText(value)
      fields.push({ label: key, value: text ?? stringify(value) })
    }
    return { title, fields }
  })
}

// ---------------------------------------------------------------------------
// 建议：从证据里认出可采纳的条目
// ---------------------------------------------------------------------------

export interface SuggestItem {
  suggestionId: string
  text: string
  status: string | null
  applied: boolean
}

/**
 * 找出证据里带 `suggestion_id` 的条目。
 *
 * **前端不虚构建议列表**：`IN-06` 没有「列出报告建议」的接口
 * （`IterationSuggestionRepository.list_by_report` 只存在于仓储层），
 * 所以只能展示报告证据里明确带 id 的条目；没有就显示空态说明。
 */
export function extractSuggestions(evidence: readonly unknown[]): SuggestItem[] {
  const found: SuggestItem[] = []
  for (const item of evidence) {
    if (item === null || typeof item !== 'object' || Array.isArray(item)) {
      continue
    }
    const record = item as Record<string, unknown>
    const id = record.suggestion_id
    if (typeof id !== 'string' || !id.trim()) {
      continue
    }
    const text =
      typeof record.suggestion === 'string'
        ? record.suggestion
        : typeof record.text === 'string'
          ? record.text
          : '（无说明）'
    found.push({
      suggestionId: id.trim(),
      text,
      status: typeof record.status === 'string' ? record.status : null,
      applied: record.applied === true || record.applied === 1,
    })
  }
  return found
}

export function evidenceStatusLabel(status: string): string {
  if (status === 'sufficient') {
    return '证据充分'
  }
  if (status === 'insufficient') {
    return '数据不足'
  }
  // 行业对标（W4）：偏样本封顶 `partial`；模型复算失败 `invalid`
  if (status === 'partial') {
    return '部分可比'
  }
  if (status === 'invalid') {
    return '证据无效（数字校验未通过）'
  }
  return status || '未知'
}
