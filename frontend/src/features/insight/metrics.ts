/**
 * 数据页的**纯规则**：把 `IN-04` 的原始观察聚合成 KPI / 趋势柱 / 素材行。
 *
 * 这个文件不碰网络、不碰 DOM，可以被单测逐条钉住——这是本页最容易出错的地方：
 *
 * 1. **没有的指标就是「—」**，不是 0。`counts` 是自由结构（`dict[str, Any]`），
 *    这批数据里没有 `completes` 键时，「完播率」算不出来，显示 `0%` 会让用户
 *    以为「真的没人看完」。
 * 2. **分母为 0 一律 NULL**（后端 `IN-04` 的口径），本文件也不做除零：
 *    分母 0 → `null` → 展示层 `—`，绝不产出 `Infinity` / `NaN`。
 * 3. **不得出现占位假数**。原型 `SparkRise(2).html:1627` 的
 *    `128.4w / 8.7% / 42% / 2.3 / 3,821` 是演示数据，任何情况下都不许
 *    在这里被「当作默认值」。所以本文件没有任何常量数字。
 * 4. **涨跌要有对照期**：没有上一期数据时返回 `null`（页面显示「无对照」），
 *    而不是拿本期跟 0 比出一个 +∞%。
 */

import type { BenchmarkSampleSummary, MetricObservationView } from '@/shared/api/types'

/** 缺失 / 不可计算时的统一占位符。**不是 0**。 */
export const EMPTY_TEXT = '—'

// ---------------------------------------------------------------------------
// 计数键的语义映射
// ---------------------------------------------------------------------------

/**
 * 规范指标 → 数据里可能出现的键名（**按优先级**取第一个存在的）。
 *
 * 为什么要别名表：`counts` 由导入文件的列决定，后端不透出 schema。
 * 抖音导出叫 `play_count`、内部同步叫 `views`，同一件事两个名字。
 * 这里只做「已知同义词」的映射，**不猜**：表里都没有就是「拿不到」。
 */
const METRIC_ALIASES = {
  plays: ['views', 'plays', 'play_count', 'impressions', 'video_views'],
  likes: ['likes', 'like_count', 'digg_count', 'praise'],
  comments: ['comments', 'comment_count'],
  shares: ['shares', 'share_count', 'forwards', 'reposts'],
  completes: ['completes', 'completed_views', 'finish_count', 'full_plays', 'watch_complete'],
  follows: ['follows', 'new_followers', 'fans', 'subscribes'],
} as const

export type CanonicalMetric = keyof typeof METRIC_ALIASES

/** 字符串/数字 → 有限数；其余（null、空串、对象、布尔）一律 null。 */
function finite(value: unknown): number | null {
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

/** 一条观察里某个规范指标的取值（按别名优先级，取第一个能用的）。 */
export function metricValue(
  observation: MetricObservationView,
  metric: CanonicalMetric,
): number | null {
  const counts = observation.counts ?? {}
  for (const key of METRIC_ALIASES[metric]) {
    const value = finite(counts[key])
    if (value !== null) {
      return value
    }
  }
  return null
}

/**
 * 一批观察里某个指标的合计。
 *
 * **一条都没有该键就返回 null**（= 这项指标本批数据没提供），
 * 而不是 0。部分行有、部分行没有时按「报了的那些行」求和——
 * 这与平台看板的口径一致（没报的行不计入，但也不当成 0）。
 */
export function sumMetric(
  observations: readonly MetricObservationView[],
  metric: CanonicalMetric,
): number | null {
  let total = 0
  let seen = 0
  for (const observation of observations) {
    const value = metricValue(observation, metric)
    if (value !== null) {
      total += value
      seen += 1
    }
  }
  return seen === 0 ? null : total
}

/** 若干数值求和；**全为 null 时返回 null**（不是 0）。 */
export function sumOrNull(values: readonly (number | null)[]): number | null {
  const usable = values.filter((value): value is number => value !== null)
  if (usable.length === 0) {
    return null
  }
  return usable.reduce((left, right) => left + right, 0)
}

export interface WindowTotals {
  plays: number | null
  likes: number | null
  comments: number | null
  shares: number | null
  completes: number | null
  follows: number | null
  /** 花费合计（原币种，未做汇率换算） */
  spend: number | null
  revenue: number | null
  /** 出现过的币种（跨币种不合计，>1 时页面要提示） */
  currencies: string[]
  /** 参与统计的观察条数 */
  observations: number
}

/**
 * 一个时间窗口内的合计。
 *
 * 金额是十进制字符串，这里**只在展示层**求和（后端才是权威的 Decimal 计算）；
 * 跨币种不做换算，页面读到 `currencies.length > 1` 时提示「金额未合计」。
 */
export function windowTotals(observations: readonly MetricObservationView[]): WindowTotals {
  const currencies: string[] = []
  let spend: number | null = null
  let revenue: number | null = null
  for (const observation of observations) {
    const currency = observation.currency?.trim().toUpperCase()
    if (currency && !currencies.includes(currency)) {
      currencies.push(currency)
    }
    const spendValue = finite(observation.spend)
    if (spendValue !== null) {
      spend = (spend ?? 0) + spendValue
    }
    const revenueValue = finite(observation.revenue)
    if (revenueValue !== null) {
      revenue = (revenue ?? 0) + revenueValue
    }
  }
  return {
    plays: sumMetric(observations, 'plays'),
    likes: sumMetric(observations, 'likes'),
    comments: sumMetric(observations, 'comments'),
    shares: sumMetric(observations, 'shares'),
    completes: sumMetric(observations, 'completes'),
    follows: sumMetric(observations, 'follows'),
    spend: spend === null ? null : Math.round(spend * 100) / 100,
    revenue: revenue === null ? null : Math.round(revenue * 100) / 100,
    currencies,
    observations: observations.length,
  }
}

/**
 * 比率。**分母缺失或 ≤ 0 一律 null**（不是 0、不是 Infinity）。
 *
 * 后端 `IN-04` 的口径是「分母 0 为 NULL」；这里同一把尺子，
 * 所以页面永远不可能算出 `NaN` / `Infinity`。
 */
export function ratio(numerator: number | null, denominator: number | null): number | null {
  if (numerator === null || denominator === null || denominator <= 0) {
    return null
  }
  const value = numerator / denominator
  return Number.isFinite(value) ? value : null
}

/** 互动率 =（点赞 + 评论 + 转发）÷ 播放。 */
export function engagementRate(totals: WindowTotals): number | null {
  return ratio(sumOrNull([totals.likes, totals.comments, totals.shares]), totals.plays)
}

/** 完播率 = 完播数 ÷ 播放。 */
export function completionRate(totals: WindowTotals): number | null {
  return ratio(totals.completes, totals.plays)
}

/** ROI = 收入 ÷ 花费（花费 0 / 缺失 → null）。 */
export function roi(totals: WindowTotals): number | null {
  return ratio(totals.revenue, totals.spend)
}

// ---------------------------------------------------------------------------
// 展示格式
// ---------------------------------------------------------------------------

/** 整数千分位；null → 「—」。 */
export function formatInteger(value: number | null): string {
  if (value === null) {
    return EMPTY_TEXT
  }
  return Math.round(value).toLocaleString('zh-CN')
}

/** 紧凑计数：≥1 亿用「亿」，≥1 万用「万」，其余千分位。 */
export function formatCompact(value: number | null): string {
  if (value === null) {
    return EMPTY_TEXT
  }
  const absolute = Math.abs(value)
  if (absolute >= 100_000_000) {
    return `${trimZero(value / 100_000_000)} 亿`
  }
  if (absolute >= 10_000) {
    return `${trimZero(value / 10_000)} 万`
  }
  return formatInteger(value)
}

function trimZero(value: number): string {
  const text = value.toFixed(1)
  return text.endsWith('.0') ? text.slice(0, -2) : text
}

/** 比率 → 百分比文本（保留 2 位）；null → 「—」。 */
export function formatPercent(value: number | null): string {
  if (value === null) {
    return EMPTY_TEXT
  }
  return `${(value * 100).toFixed(2)}%`
}

/** 倍数（ROI）→ 两位小数；null → 「—」。 */
export function formatMultiple(value: number | null): string {
  if (value === null) {
    return EMPTY_TEXT
  }
  return value.toFixed(2)
}

// ---------------------------------------------------------------------------
// 涨跌
// ---------------------------------------------------------------------------

export interface Trend {
  dir: 'up' | 'down' | 'flat'
  /** 已带符号的文本，如 `+43.4%` / `-1.14pp` / `持平` */
  text: string
}

function buildTrend(delta: number, epsilon: number, unit: '' | '%' | 'pp'): Trend {
  if (!Number.isFinite(delta) || Math.abs(delta) < epsilon) {
    return { dir: 'flat', text: '持平' }
  }
  const dir: Trend['dir'] = delta > 0 ? 'up' : 'down'
  const sign = delta > 0 ? '+' : '-'
  const size = Math.abs(delta)
  if (unit === '%') {
    return { dir, text: `${sign}${size.toFixed(1)}%` }
  }
  if (unit === 'pp') {
    return { dir, text: `${sign}${size.toFixed(2)}pp` }
  }
  return { dir, text: `${sign}${size.toFixed(2)}` }
}

/**
 * 计数的相对涨跌（%）。上一期为 null 或 0 时返回 null：
 * 「0 → 100」的相对涨幅是无穷大，没有意义，页面显示「无对照」。
 */
export function countTrend(current: number | null, previous: number | null): Trend | null {
  if (current === null || previous === null || previous === 0) {
    return null
  }
  return buildTrend(((current - previous) / previous) * 100, 0.05, '%')
}

/** 百分点的绝对涨跌（两个比率相比，单位 pp）。 */
export function rateTrend(current: number | null, previous: number | null): Trend | null {
  if (current === null || previous === null) {
    return null
  }
  return buildTrend((current - previous) * 100, 0.005, 'pp')
}

/** 倍数的绝对涨跌（ROI 用）。 */
export function valueTrend(current: number | null, previous: number | null): Trend | null {
  if (current === null || previous === null) {
    return null
  }
  return buildTrend(current - previous, 0.005, '')
}

// ---------------------------------------------------------------------------
// KPI 卡
// ---------------------------------------------------------------------------

export interface KpiCard {
  key: 'plays' | 'engagement' | 'completion' | 'roi' | 'follows'
  /** 卡上的标签（原型 `SparkRise(2).html:1627` 的五个词） */
  label: string
  value: string
  /** 涨跌；没有对照期或指标缺失时为 null（页面写「无对照」） */
  trend: Trend | null
  /** 值是怎么算出来的（挂在 title 上，便于核对口径） */
  formula: string
}

/**
 * 5 张 KPI 卡。**数值全部来自传入的真实合计**，本函数不含任何常量。
 *
 * `previous` 为 null 表示「没有对照期」（只发生在库里只有一个窗口时）：
 * 卡片仍显示本期值，涨跌位置写「无对照」。
 */
export function buildKpiCards(
  current: WindowTotals,
  previous: WindowTotals | null,
): KpiCard[] {
  const currentEngagement = engagementRate(current)
  const currentCompletion = completionRate(current)
  const currentRoi = roi(current)
  const previousEngagement = previous ? engagementRate(previous) : null
  const previousCompletion = previous ? completionRate(previous) : null
  const previousRoi = previous ? roi(previous) : null

  return [
    {
      key: 'plays',
      label: '播放量',
      value: formatCompact(current.plays),
      trend: countTrend(current.plays, previous?.plays ?? null),
      formula: '窗口内各条观察的播放/曝光计数之和',
    },
    {
      key: 'engagement',
      label: '互动率',
      value: formatPercent(currentEngagement),
      trend: rateTrend(currentEngagement, previousEngagement),
      formula: '（点赞 + 评论 + 转发）÷ 播放；分母为 0 或缺失时显示 —',
    },
    {
      key: 'completion',
      label: '完播率',
      value: formatPercent(currentCompletion),
      trend: rateTrend(currentCompletion, previousCompletion),
      formula: '完播数 ÷ 播放；本批数据没有完播计数时显示 —',
    },
    {
      key: 'roi',
      label: 'ROI',
      value: formatMultiple(currentRoi),
      trend: valueTrend(currentRoi, previousRoi),
      formula: '收入 ÷ 花费；花费为 0 或缺失时显示 —（跨币种不合计）',
    },
    {
      key: 'follows',
      label: '新增粉丝',
      value: formatCompact(current.follows),
      trend: countTrend(current.follows, previous?.follows ?? null),
      formula: '窗口内新增关注计数之和；本批数据没有该计数时显示 —',
    },
  ]
}

// ---------------------------------------------------------------------------
// 按日序列 / 趋势柱
// ---------------------------------------------------------------------------

/** 一天的播放合计（`value` 为 null 表示这天没有任何观察）。 */
export interface DailyPoint {
  date: string
  value: number | null
}

/** 按 `metric_date` 聚合出按日序列（升序）。 */
export function buildDailySeries(
  observations: readonly MetricObservationView[],
): DailyPoint[] {
  const byDate = new Map<string, number | null>()
  for (const observation of observations) {
    const date = observation.metric_date
    const plays = metricValue(observation, 'plays')
    const previous = byDate.get(date) ?? null
    byDate.set(date, sumOrNull([previous, plays]))
  }
  return [...byDate.entries()]
    .sort(([left], [right]) => left.localeCompare(right))
    .map(([date, value]) => ({ date, value }))
}

/** 最后 `size` 天（以序列里最新的日期为准），缺的日期补 null。 */
export function lastDays(series: readonly DailyPoint[], size = 7): DailyPoint[] {
  if (series.length === 0) {
    return []
  }
  const latest = series[series.length - 1]!.date
  const end = new Date(`${latest}T00:00:00Z`)
  const days: DailyPoint[] = []
  const lookup = new Map(series.map((point) => [point.date, point.value]))
  for (let offset = size - 1; offset >= 0; offset -= 1) {
    const day = new Date(end.getTime() - offset * 86_400_000)
    const date = day.toISOString().slice(0, 10)
    days.push({ date, value: lookup.get(date) ?? null })
  }
  return days
}

export interface BarPoint extends DailyPoint {
  /** 柱子高度（0-100，按窗口内最大值归一）；无数据为 0 */
  height: number
  /** `MM-DD` */
  label: string
  hasData: boolean
}

/**
 * 趋势柱：高度按**真实播放量**归一到 0-100。
 *
 * 某天没有任何观察时 `hasData=false`、高度 0——页面用虚线空槽表示
 * 「这天没有数据」，而不是画一根矮柱子冒充「播放很低」。
 */
export function buildBars(observations: readonly MetricObservationView[], size = 7): BarPoint[] {
  const days = lastDays(buildDailySeries(observations), size)
  const values = days.map((day) => day.value).filter((value): value is number => value !== null)
  const max = values.length > 0 ? Math.max(...values) : 0
  return days.map((day) => {
    const hasData = day.value !== null
    const height = hasData && max > 0 ? Math.max(6, Math.round((day.value! / max) * 100)) : 0
    return {
      ...day,
      height,
      label: day.date.slice(5),
      hasData,
    }
  })
}

// ---------------------------------------------------------------------------
// 素材（内容）维度
// ---------------------------------------------------------------------------

export interface ContentRow {
  contentId: string
  /** 出现在数据里的平台（同一素材可能多平台） */
  platforms: string[]
  plays: number | null
  engagement: number | null
  completion: number | null
  /** 逐日播放（与趋势柱同窗口，用于 sparkline） */
  series: number[]
  observations: number
}

/** 窗口内按 `content_id` 聚合出的素材行（按播放降序）。 */
export function buildContentRows(
  observations: readonly MetricObservationView[],
  size = 7,
): ContentRow[] {
  const days = lastDays(buildDailySeries(observations), size)
  const dates = days.map((day) => day.date)
  if (dates.length === 0) {
    return []
  }
  const label = dates[0]!
  const windowObservations = observations.filter((item) => item.metric_date >= label)

  const groups = new Map<string, MetricObservationView[]>()
  for (const observation of windowObservations) {
    const list = groups.get(observation.content_id) ?? []
    list.push(observation)
    groups.set(observation.content_id, list)
  }

  const rows: ContentRow[] = []
  for (const [contentId, group] of groups) {
    const totals = windowTotals(group)
    const daily = new Map<string, number | null>()
    for (const observation of group) {
      daily.set(
        observation.metric_date,
        sumOrNull([daily.get(observation.metric_date) ?? null, metricValue(observation, 'plays')]),
      )
    }
    rows.push({
      contentId,
      platforms: [...new Set(group.map((item) => item.platform))].sort(),
      plays: totals.plays,
      engagement: engagementRate(totals),
      completion: completionRate(totals),
      series: dates.map((date) => daily.get(date) ?? 0),
      observations: group.length,
    })
  }
  return rows.sort((left, right) => (right.plays ?? 0) - (left.plays ?? 0))
}

/** sparkline 柱高（px）：按数组最大值归一，最小 2px，避免看不出趋势。 */
export function sparkHeights(values: readonly number[], maxPx = 16, minPx = 2): number[] {
  const max = values.length > 0 ? Math.max(...values) : 0
  if (max <= 0) {
    return values.map(() => minPx)
  }
  return values.map((value) => Math.max(minPx, Math.round((value / max) * maxPx)))
}

// ---------------------------------------------------------------------------
// 窗口边界（报告 / 同步请求要用真实窗口，不猜）
// ---------------------------------------------------------------------------

export interface DateRange {
  from: string
  to: string
}

/** 数据里最新 `size` 天的 `[from, to]`（ISO 日期）。没有数据返回 null。 */
export function latestRange(
  observations: readonly MetricObservationView[],
  size = 7,
): DateRange | null {
  const days = lastDays(buildDailySeries(observations), size)
  if (days.length === 0) {
    return null
  }
  return { from: days[0]!.date, to: days[days.length - 1]!.date }
}

/** 上一期（对照期）的 `[from, to]`：紧挨着 `range` 之前的 `size` 天。 */
export function previousRange(range: DateRange, size = 7): DateRange {
  const end = new Date(`${range.from}T00:00:00Z`).getTime() - 86_400_000
  const start = end - (size - 1) * 86_400_000
  return {
    from: new Date(start).toISOString().slice(0, 10),
    to: new Date(end).toISOString().slice(0, 10),
  }
}

/** 按日期范围切出观察（闭区间，字符串比较即可，ISO 日期有序）。 */
export function withinRange(
  observations: readonly MetricObservationView[],
  range: DateRange,
): MetricObservationView[] {
  return observations.filter(
    (item) => item.metric_date >= range.from && item.metric_date <= range.to,
  )
}

// ---------------------------------------------------------------------------
// 报告证据 → 三段式
// ---------------------------------------------------------------------------

/** 原型的三个小标题（`SparkRise(2).html:1638`）。 */
export const REPORT_SECTIONS: readonly { key: ReportSectionKey; title: string }[] = [
  { key: 'highlights', title: '高表现特征' },
  { key: 'doubts', title: '存疑因素' },
  { key: 'suggestions', title: '迭代建议' },
]

export type ReportSectionKey = 'highlights' | 'doubts' | 'suggestions'

/** 各段可能出现的 `section`/`kind` 字面值（后端 evidence 是 `list[Any]`，结构不固定）。 */
const SECTION_ALIASES: Record<ReportSectionKey, readonly string[]> = {
  highlights: ['highlights', 'high_performance', 'strengths', 'strong_signal'],
  doubts: ['doubts', 'risks', 'uncertain', 'confounders', 'caveats'],
  suggestions: ['suggestions', 'iteration', 'next_round', 'actions', 'recommendations'],
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

/**
 * 从 `IN-06` 的 `evidence`（`unknown[]`）里挑出三段式内容。
 *
 * **只认显式标注了分段的条目**（`section` / `kind` 命中别名表）。
 * 认不出就返回空数组——页面显示「后端未返回该维度」，
 * 绝不把一段自由文本按句子拆成「高表现/存疑/建议」三块（那是编造结构）。
 */
export function extractReportSections(evidence: readonly unknown[]): Record<ReportSectionKey, string[]> {
  const out: Record<ReportSectionKey, string[]> = { highlights: [], doubts: [], suggestions: [] }
  for (const item of evidence) {
    if (!isRecord(item)) {
      continue
    }
    const rawSection = item.section ?? item.kind ?? item.type
    if (typeof rawSection !== 'string') {
      continue
    }
    const section = rawSection.toLowerCase()
    const key = (Object.keys(SECTION_ALIASES) as ReportSectionKey[]).find((candidate) =>
      SECTION_ALIASES[candidate].includes(section),
    )
    if (!key) {
      continue
    }
    const text = item.text ?? item.summary ?? item.content ?? item.statement
    if (typeof text === 'string' && text.trim() !== '') {
      out[key].push(text.trim())
    }
  }
  return out
}

// ---------------------------------------------------------------------------
// W4 行业对标：R5 观察时长分档 + 证据行解析 / 差异格式化 / 样本摘要 / 限制
// ---------------------------------------------------------------------------

/** 发布后观察时长分档（R5：展示型参数，缺省 `all`；不控制取数窗口）。 */
export const OBSERVATION_AGE_VALUES = [
  'all',
  'le3d',
  '4-7d',
  '8-14d',
  '15-30d',
  'gt30d',
] as const

export type ObservationAge = (typeof OBSERVATION_AGE_VALUES)[number]

const OBSERVATION_AGE_LABELS: Readonly<Record<ObservationAge, string>> = {
  all: '全部（不按观察时长展示分档）',
  le3d: '发布后 3 天以内',
  '4-7d': '发布后 4–7 天',
  '8-14d': '发布后 8–14 天',
  '15-30d': '发布后 15–30 天',
  gt30d: '发布后 30 天以上',
}

/** R5 观察时长编码 → 中文（未知值落固定文案，不回显原值）。 */
export function observationAgeLabel(raw: string | null | undefined): string {
  return raw && (OBSERVATION_AGE_VALUES as readonly string[]).includes(raw)
    ? OBSERVATION_AGE_LABELS[raw as ObservationAge]
    : '未识别分档'
}

const BENCHMARK_METRIC_LABELS: Readonly<Record<string, string>> = {
  likes: '点赞',
  comments: '评论',
  shares: '分享',
  views: '播放量',
}

/** 对标指标编码 → 中文标签（未知指标原样展示，不猜近义词）。 */
export function benchmarkMetricLabel(metric: string): string {
  return BENCHMARK_METRIC_LABELS[metric] ?? metric
}

export interface BenchmarkRow {
  /** 指标编码（`likes` / `comments` / `shares`…） */
  metric: string
  /** 中文标签（点赞 / 评论 / 分享） */
  metricLabel: string
  /** 十进制字符串；`null` = 未提供/未下发（显示「—」，不是 0） */
  selfValue: string | null
  median: string | null
  q1: string | null
  q3: string | null
  absDiff: string | null
  relChange: string | null
  nWorks: number | null
  nAuthors: number | null
  /** 逐指标剔除计数（固定键；未知键忽略） */
  exclusions: Record<string, number>
}

function recordOf(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

function decimalField(value: unknown): string | null {
  if (typeof value === 'string') {
    const text = value.trim()
    return text.length > 0 ? text : null
  }
  if (typeof value === 'number' && Number.isFinite(value)) {
    return String(value)
  }
  return null
}

function countField(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) {
    return Math.trunc(value)
  }
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value)
    return Number.isFinite(parsed) ? Math.trunc(parsed) : null
  }
  return null
}

function exclusionRecord(value: unknown): Record<string, number> {
  const record = recordOf(value)
  if (!record) {
    return {}
  }
  const out: Record<string, number> = {}
  for (const [key, raw] of Object.entries(record)) {
    const count = countField(raw)
    if (count !== null && count >= 0) {
      out[key] = count
    }
  }
  return out
}

/**
 * 从 `IN-06` 的 `evidence` 里解析确定性的对标指标行（防御式）。
 *
 * 服务端对 `industry_benchmark` 生成的 evidence 是固定数组：每个指标一条
 * `{metric,self_value,median,q1,q3,abs_diff,rel_change,n_works,n_authors,exclusions}`
 * 外加一条 `metric='sample'` 的样本摘要行——样本摘要行不是指标行，跳过；
 * 非法/缺字段的条目忽略，绝不抛错。
 */
export function parseBenchmarkRows(evidence: readonly unknown[]): BenchmarkRow[] {
  const rows: BenchmarkRow[] = []
  for (const item of evidence ?? []) {
    const record = recordOf(item)
    if (!record) {
      continue
    }
    const metric = typeof record.metric === 'string' ? record.metric.trim() : ''
    if (!metric || metric === 'sample') {
      continue
    }
    const hasStatField = [
      'self_value',
      'median',
      'q1',
      'q3',
      'abs_diff',
      'rel_change',
      'n_works',
      'n_authors',
      'exclusions',
    ].some((key) => key in record)
    if (!hasStatField) {
      continue
    }
    rows.push({
      metric,
      metricLabel: benchmarkMetricLabel(metric),
      selfValue: decimalField(record.self_value),
      median: decimalField(record.median),
      q1: decimalField(record.q1),
      q3: decimalField(record.q3),
      absDiff: decimalField(record.abs_diff),
      relChange: decimalField(record.rel_change),
      nWorks: countField(record.n_works),
      nAuthors: countField(record.n_authors),
      exclusions: exclusionRecord(record.exclusions),
    })
  }
  return rows
}

export interface BenchmarkDiff {
  /** 相对差文本：`+100.0%` / `-12.5%`；缺失 → `—` */
  relative: string
  /** 绝对差文本：带符号的十进制字符串；缺失 → `—` */
  absolute: string
  /** 备注（零中位数时说明只显示绝对差） */
  note: string | null
}

function stripLeadingZeros(text: string): string {
  const trimmed = text.replace(/^0+(?=\d)/, '')
  return trimmed.length > 0 ? trimmed : '0'
}

function incrementDigits(intPart: string): string {
  const digits = intPart.split('')
  let cursor = digits.length - 1
  while (cursor >= 0) {
    const value = Number(digits[cursor])
    if (value < 9) {
      digits[cursor] = String(value + 1)
      return digits.join('')
    }
    digits[cursor] = '0'
    cursor -= 1
  }
  return `1${digits.join('')}`
}

/**
 * `rel_change`（如 `1` / `-0.125`，4 位十进制字符串）→ 百分比文本（1 位小数）。
 *
 * 纯字符串十进制移位 + ROUND_HALF_UP，不经过 `Number`（避免大数/浮点丢精度）。
 */
function relativePercentText(raw: string): string | null {
  const match = /^([+-]?)(\d+)(?:\.(\d+))?$/.exec(raw.trim())
  if (!match) {
    return null
  }
  const negative = match[1] === '-'
  const intPart = match[2] ?? '0'
  const fracPart = match[3] ?? ''
  const digits = intPart + fracPart
  const point = intPart.length + 2
  let integer: string
  let fraction: string
  if (point <= digits.length) {
    integer = digits.slice(0, point)
    fraction = digits.slice(point)
  } else {
    integer = digits + '0'.repeat(point - digits.length)
    fraction = ''
  }
  integer = stripLeadingZeros(integer)
  let first = fraction[0] ?? '0'
  const second = fraction[1] ?? '0'
  if (second >= '5') {
    if (first === '9') {
      first = '0'
      integer = incrementDigits(integer)
    } else {
      first = String(Number(first) + 1)
    }
  }
  const zero = integer === '0' && first === '0'
  const sign = zero ? '' : negative ? '-' : '+'
  return `${sign}${integer}.${first}%`
}

function signedDecimal(raw: string | null): string {
  if (raw === null) {
    return EMPTY_TEXT
  }
  const text = raw.trim()
  if (!text) {
    return EMPTY_TEXT
  }
  if (text.startsWith('-') || text.startsWith('+')) {
    return text
  }
  if (/^0+(\.0+)?$/.test(text)) {
    return '0'
  }
  return `+${text}`
}

/**
 * 差异列展示：相对差 + 绝对差 + 零中位数备注。
 *
 * `rel_change == null && median == '0'` → 相对差 `—` + 备注
 * "样本中位数为 0，仅显示绝对差"（绝不算出一个 ÷0 的假百分比）。
 */
export function formatBenchmarkDiff(
  row: Pick<BenchmarkRow, 'relChange' | 'absDiff' | 'median'>,
): BenchmarkDiff {
  const absolute = signedDecimal(row.absDiff)
  if (row.relChange === null) {
    return {
      relative: EMPTY_TEXT,
      absolute,
      note: row.median === '0' ? '样本中位数为 0，仅显示绝对差' : null,
    }
  }
  return {
    relative: relativePercentText(row.relChange) ?? EMPTY_TEXT,
    absolute,
    note: null,
  }
}

/**
 * 样本摘要一句话：
 * `有效作品 42 条 / 作者 15 位 · 窗口 2026-12-01~2026-12-07（Asia/Shanghai）· 来源：…`
 * `sample_bias=true` 时追加「偏样本」标记。
 */
export function formatSampleSummary(summary: BenchmarkSampleSummary | null | undefined): string {
  if (!summary) {
    return ''
  }
  const nWorks = typeof summary.n_works === 'number' ? summary.n_works : EMPTY_TEXT
  const nAuthors = typeof summary.n_authors === 'number' ? summary.n_authors : EMPTY_TEXT
  const window = summary.window
  const hasWindow = Boolean(window && window.start && window.end)
  const windowText = hasWindow
    ? `窗口 ${window!.start}~${window!.end}${window!.timezone ? `（${window!.timezone}）` : ''}`
    : '窗口未提供'
  const source = summary.source_label?.trim() ? summary.source_label.trim() : '未提供'
  const tail = hasWindow ? `${windowText}· 来源：${source}` : `${windowText} · 来源：${source}`
  const base = `有效作品 ${nWorks} 条 / 作者 ${nAuthors} 位 · ${tail}`
  return summary.sample_bias ? `${base} · 偏样本` : base
}

/** 剔除类别的分组标签（insufficient/partial 汇总用；固定顺序）。 */
const EXCLUSION_GROUPS: readonly { label: string; keys: readonly string[] }[] = [
  { label: '缺失', keys: ['missing_value'] },
  { label: '估算', keys: ['estimated'] },
  { label: '重复快照', keys: ['duplicate_snapshot'] },
  { label: '自身样本', keys: ['self_sample'] },
  {
    label: '不可比',
    keys: [
      'not_comparable_caliber',
      'not_comparable_provider',
      'not_comparable_window',
      'cross_timezone',
      'missing_author',
    ],
  },
  { label: '非算术', keys: ['non_arithmetic'] },
  { label: '作者权重截断', keys: ['author_cap'] },
]

function exclusionSummary(exclusions: Record<string, number>): string {
  const parts: string[] = []
  for (const group of EXCLUSION_GROUPS) {
    const total = group.keys.reduce((sum, key) => sum + (exclusions[key] ?? 0), 0)
    if (total > 0) {
      parts.push(`${group.label} ${total}`)
    }
  }
  return parts.join(' / ')
}

/** 单指标剔除原因文本（如 `缺失 3 / 估算 1 / 不可比 2`）；无剔除 → `''`。 */
export function benchmarkExclusionsText(exclusions: Record<string, number>): string {
  return exclusionSummary(exclusions ?? {})
}

/**
 * 限制与剔除的可读行：
 * - `summary.limitations[]`（去重）；
 * - 状态原因：`insufficient` 汇总各指标 `exclusions` 成
 *   "缺失 N / 估算 N / 重复快照 N / 自身样本 N / 不可比 N"；
 * - `invalid` 明确写数字校验未通过、报告作废。
 */
export function benchmarkLimitations(
  summary: BenchmarkSampleSummary | null | undefined,
  status: string | null | undefined,
  rows: readonly BenchmarkRow[] = [],
): string[] {
  const lines: string[] = []
  const seen = new Set<string>()
  const add = (text: string | null | undefined): void => {
    const value = (text ?? '').trim()
    if (value && !seen.has(value)) {
      seen.add(value)
      lines.push(value)
    }
  }
  for (const item of summary?.limitations ?? []) {
    if (typeof item === 'string') {
      add(item)
    }
  }
  if (status === 'invalid') {
    add('数字校验未通过：模型输出与快照数字不一致，报告作废，不展示模型文字')
  } else if (status === 'insufficient') {
    add('样本不足（<30 条或 <10 位作者）：未下发中位数/四分位/差异，未调用模型')
    for (const row of rows) {
      const text = exclusionSummary(row.exclusions)
      if (text) {
        add(`${row.metricLabel}：${text}`)
      }
    }
  } else if (status === 'partial') {
    add('证据状态为「部分可比」：仅作样本参考，不做行业分位或排名')
    for (const row of rows) {
      const text = exclusionSummary(row.exclusions)
      if (text) {
        add(`${row.metricLabel} 剔除：${text}`)
      }
    }
  } else {
    for (const row of rows) {
      const text = exclusionSummary(row.exclusions)
      if (text) {
        add(`${row.metricLabel} 剔除：${text}`)
      }
    }
  }
  return lines
}

