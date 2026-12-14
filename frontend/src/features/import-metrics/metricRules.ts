/**
 * 指标页的**纯规则**（可单测，不碰网络/DOM）。
 *
 * 三件事在这里定死，页面只消费：
 * 1. 0 分母怎么显示（`23` §7「指标重复窗口/0 分母」）
 * 2. 重复窗口怎么判（同一平台、时间窗口有交集）
 * 3. 混币种怎么提示（不做跨币种求和）
 */

import type { MetricObservationView } from '@/shared/api/types'

// ---------------------------------------------------------------------------
// 数值解析
// ---------------------------------------------------------------------------

/**
 * 把后端值转成有限数。
 *
 * `counts` 是 `dict[str, Any]`：可能是 number，也可能是 "123" 这类字符串，
 * 还可能是 null / 布尔 / 对象。只有**真正能当数字用**的才返回 number，
 * 其余一律 null（由调用方显示「—」），不做 `Number(x) || 0` 这种把
 * 未知当 0 的转换——那会把「没数据」画成「0 次」。
 */
export function toFiniteNumber(value: unknown): number | null {
  if (typeof value === 'number') {
    return Number.isFinite(value) ? value : null
  }
  if (typeof value === 'string') {
    const trimmed = value.trim()
    if (trimmed === '') {
      return null
    }
    const parsed = Number(trimmed)
    return Number.isFinite(parsed) ? parsed : null
  }
  return null
}

// ---------------------------------------------------------------------------
// 比率：0 分母必须显示「—」
// ---------------------------------------------------------------------------

export type RatioProblem = 'zero-denominator' | 'missing' | 'not-a-number'

export type RatioResult =
  | { ok: true; value: number }
  | { ok: false; reason: RatioProblem; text: '—' }

/** 分母为 0 / 缺失时的统一占位符。**不是** 0，也不是 NaN/Infinity。 */
export const EMPTY_NUMBER_TEXT = '—'

/**
 * 计算「分子 ÷ 分母」。
 *
 * 为什么分母 0 要显示「—」而不是 0：比率 `0/0` 在数学上**无定义**，
 * `0/1` 才是 0。播放 0 次时算点击率，答案不是「0%」，而是「算不出」。
 * 显示 NaN/Infinity 会让用户以为系统坏了，显示 0 会让他以为「真的没人点」——
 * 两者都是假信息，只有「—」是诚实的。
 */
export function ratioOf(numerator: unknown, denominator: unknown): RatioResult {
  const num = toFiniteNumber(numerator)
  const den = toFiniteNumber(denominator)
  if (num === null || den === null) {
    return { ok: false, reason: 'missing', text: EMPTY_NUMBER_TEXT }
  }
  if (den === 0) {
    return { ok: false, reason: 'zero-denominator', text: EMPTY_NUMBER_TEXT }
  }
  const value = num / den
  if (!Number.isFinite(value)) {
    // 极小分母可能溢出成 Infinity；同样不可展示
    return { ok: false, reason: 'not-a-number', text: EMPTY_NUMBER_TEXT }
  }
  return { ok: true, value }
}

/** 比率展示：最多 4 位小数并去掉尾随 0；不可计算时给「—」。 */
export function formatRatio(numerator: unknown, denominator: unknown): string {
  const result = ratioOf(numerator, denominator)
  if (!result.ok) {
    return result.text
  }
  const rounded = Math.round(result.value * 10_000) / 10_000
  return String(rounded)
}

/** 0 分母的说明文案（挂在「—」的 title 上，让用户知道为什么是空的）。 */
export function ratioHint(numerator: unknown, denominator: unknown): string {
  const result = ratioOf(numerator, denominator)
  if (result.ok) {
    return '比率 = 分子 ÷ 分母'
  }
  if (result.reason === 'zero-denominator') {
    return '分母为 0，比率无定义（不是 0）'
  }
  return '分子或分母缺失，无法计算'
}

// ---------------------------------------------------------------------------
// 键名与默认分子/分母
// ---------------------------------------------------------------------------

/** 已加载观察里真实出现过的计数键（并集，按首次出现顺序）。 */
export function collectCountKeys(observations: readonly MetricObservationView[]): string[] {
  const seen: string[] = []
  for (const observation of observations) {
    for (const key of Object.keys(observation.counts ?? {})) {
      if (!seen.includes(key)) {
        seen.push(key)
      }
    }
  }
  return seen
}

const NUMERATOR_HINT = /click|like|comment|share|follow|convert|order|engage|purchase/i
const DENOMINATOR_HINT = /impress|play|view|reach|exposure|show/i

/**
 * 猜一组默认分子/分母，**只从真实存在的键里选**（猜不到就返回 null，
 * 页面显示「请选择」而不是硬算一个）。
 */
export function pickDefaultRatioKeys(keys: readonly string[]): { numerator: string; denominator: string } | null {
  const denominator = keys.find((key) => DENOMINATOR_HINT.test(key))
  const numerator = keys.find((key) => NUMERATOR_HINT.test(key) && key !== denominator)
  if (!denominator || !numerator) {
    return null
  }
  return { numerator, denominator }
}

// ---------------------------------------------------------------------------
// 重复窗口
// ---------------------------------------------------------------------------

export interface WindowRange {
  /** epoch 毫秒 */
  start: number
  end: number
}

/** 解析 `<input type="datetime-local">` 或 ISO 字符串；解析不了返回 null。 */
export function parseWindowInput(value: string | null | undefined): number | null {
  if (!value) {
    return null
  }
  const ms = Date.parse(value)
  return Number.isNaN(ms) ? null : ms
}

/**
 * 找出与 `[start, end)` 有时间交集的观察。
 *
 * 交集判据用**闭区间**：端点重合也算重复（同一窗口导两次就是端点重合），
 * 「重复窗口不累加」要求宁可多提示一次，也不能静默放过一次真重复。
 */
export function findOverlappingObservations(
  observations: readonly MetricObservationView[],
  window: WindowRange,
): MetricObservationView[] {
  return observations.filter((observation) => {
    const start = parseWindowInput(observation.window_start)
    const end = parseWindowInput(observation.window_end)
    if (start === null || end === null) {
      return false
    }
    return start <= window.end && end >= window.start
  })
}

// ---------------------------------------------------------------------------
// 币种
// ---------------------------------------------------------------------------

/**
 * 已加载观察里出现了几种币种。
 *
 * 花费用 Decimal 字符串回传，**跨币种不能相加**；出现两种以上时页面要提示
 * 「不做合计」，而不是悄悄把 USD 和 CNY 加到一行。
 */
export function collectCurrencies(observations: readonly MetricObservationView[]): string[] {
  const currencies: string[] = []
  for (const observation of observations) {
    const currency = observation.currency?.trim()
    if (currency && !currencies.includes(currency)) {
      currencies.push(currency)
    }
  }
  return currencies
}

/**
 * 计数展示：能转成数字的按千分位显示，其余原样（对象/数组用 JSON 片段）。
 * 缺失值统一「—」，不写 0。
 */
export function formatCount(value: unknown): string {
  const num = toFiniteNumber(value)
  if (num !== null) {
    return num.toLocaleString('zh-CN', { maximumFractionDigits: 2 })
  }
  if (value === null || value === undefined || value === '') {
    return EMPTY_NUMBER_TEXT
  }
  if (typeof value === 'object') {
    try {
      const text = JSON.stringify(value)
      return text.length > 60 ? `${text.slice(0, 60)}…` : text
    } catch {
      return '[无法展示]'
    }
  }
  return String(value)
}
