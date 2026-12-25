/**
 * 市场数据的展示与校验规则（**纯函数**，不碰网络、不碰 Vue）。
 *
 * ## 三条不让步的规则
 *
 * 1. **未提供 ≠ 0**：指标缺失显示「—」，真实 0 才显示 `0`；区间/指数原样展示、
 *    带「估算」标记，前端不把它们转成数字做加减或环比。
 * 2. **不透传供应商原文**：warning 只按注册枚举映射安全文案（忽略 `message`），
 *    错误只按系统码 / 白名单 reason 映射；未知值落固定中文，不回显原始文本。
 * 3. **能力决定控件**：筛选/排序/指标/查询类型只渲染能力矩阵声明过的项；
 *    未声明的控件隐藏，未登记的编码/筛选键直接忽略（不猜、不兜底放行）。
 *
 * 状态/文案**全部带文字**，颜色只是辅助（`23` §6：状态不只靠颜色）。
 */

import { ApiError } from '@/shared/api/errors'
import { formatDateTime } from '@/shared/lib/dates'
import { userErrorText } from '@/shared/lib/errors'
import { platformDisplayName } from '@/shared/platforms/meta'
import {
  COST_STATUS_VALUES,
  MARKET_METRIC_KEYS,
  MARKET_PURPOSE_VALUES,
  MARKET_QUERY_KIND_VALUES,
  MARKET_SORT_KEYS,
  PROVIDER_STATUS_CLASS_VALUES,
  QUERY_STATUS_VALUES,
  WARNING_CODE_VALUES,
  type CostStatus,
  type MarketCapabilitiesView,
  type MarketCapabilityPlatform,
  type MarketContent,
  type MarketContentSearchFilters,
  type MarketCostSummary,
  type MarketDurationBand,
  type MarketEstimatedCost,
  type MarketEvidenceRef,
  type MarketMetricItem,
  type MarketMetricKey,
  type MarketPurpose,
  type MarketQueryKind,
  type MarketQueryRequest,
  type MarketQueryView,
  type MarketQueryWarning,
  type MarketQuote,
  type MarketSessionSummary,
  type MarketSortKey,
  type ProviderStatusClass,
  type QueryStatus,
  type WarningCode,
} from '@/shared/api/types'

/** 未知枚举/码的固定中文（不回显原值）。 */
export const UNKNOWN_MARKET_LABEL = '未识别状态'

/** 样本提示（能力限制与证据徽章共用同一句）。 */
export const SAMPLE_HINT_TEXT = '热门样本参考（非行业全量）'

// ---------------------------------------------------------------------------
// 注册表（与后端 `application/market/capabilities.py` 对齐）
// ---------------------------------------------------------------------------

/** 后端已登记的能力码（`ports/market_data.py: CAP_*`）。 */
export const MARKET_CAPABILITY_CODES = [
  'search_content',
  'get_content',
  'get_ranking',
  'resolve_content',
] as const

export type MarketCapabilityCode = (typeof MARKET_CAPABILITY_CODES)[number]

/**
 * UI 能渲染并提交的筛选键（与后端 `CAPABILITY_FILTERS_BY_KIND` 同源）。
 *
 * 能力矩阵可能声明更多筛选键；未声明的仍**不渲染、不提交**，而不是画一个假输入框。
 * `publish_time` 不在其中：发布时间窗就是 `window`，不重复表达。
 */
export const SUPPORTED_MARKET_FILTERS = [
  'keyword',
  'category_id',
  'window',
  'content_id',
  'follower_count',
  'digg',
  'durations',
  'follower_band',
] as const

export type MarketFilterKey = (typeof SUPPORTED_MARKET_FILTERS)[number]

const FILTER_LABELS: Record<MarketFilterKey, string> = {
  keyword: '关键词',
  category_id: '类目',
  window: '时间窗',
  content_id: '作品 ID',
  follower_count: '粉丝区间',
  digg: '点赞区间',
  durations: '视频时长',
  follower_band: '粉丝档',
}

/** 粉丝档编码（唯一事实源；与后端 `query_rules.FOLLOWER_BANDS` 一致；显示中文、发送编码）。 */
export const FOLLOWER_BANDS = ['lt1k', '1k-5k', '5k-1w', '1w-5w', '5w-10w', 'gt10w'] as const

export type FollowerBand = (typeof FOLLOWER_BANDS)[number]

export const DURATION_BANDS: readonly MarketDurationBand[] = ['0-15', '15-30', '30-60', '60-']

export const FOLLOWER_BAND_LABELS: Readonly<Record<FollowerBand, string>> = {
  lt1k: '1 千以下',
  '1k-5k': '1 千–5 千',
  '5k-1w': '5 千–1 万',
  '1w-5w': '1 万–5 万',
  '5w-10w': '5 万–10 万',
  gt10w: '10 万以上',
}

export const DURATION_BAND_LABELS: Readonly<Record<MarketDurationBand, string>> = {
  '0-15': '0–15 秒',
  '15-30': '15–30 秒',
  '30-60': '30–60 秒',
  '60-': '60 秒以上',
}

export function followerBandLabel(code: string | null | undefined): string {
  return code && (FOLLOWER_BANDS as readonly string[]).includes(code)
    ? FOLLOWER_BAND_LABELS[code as FollowerBand]
    : UNKNOWN_MARKET_LABEL
}

export function durationBandLabel(code: string | null | undefined): string {
  return code && (DURATION_BANDS as readonly string[]).includes(code)
    ? DURATION_BAND_LABELS[code as MarketDurationBand]
    : UNKNOWN_MARKET_LABEL
}

export function filterLabel(key: MarketFilterKey): string {
  return FILTER_LABELS[key]
}

export const MARKET_SORT_LABELS: Readonly<Record<MarketSortKey, string>> = {
  digg_count: '点赞最多',
  comment_count: '评论最多',
  share_count: '分享最多',
}

export const MARKET_METRIC_LABELS: Readonly<Record<MarketMetricKey, string>> = {
  views: '播放量',
  likes: '点赞',
  comments: '评论',
  favorites: '收藏',
  shares: '分享',
}

export const MARKET_PURPOSE_LABELS: Readonly<Record<MarketPurpose, string>> = {
  discovery: '发现',
  benchmark: '对标',
  assistant: '助手',
}

export const MARKET_KIND_LABELS: Readonly<Record<MarketQueryKind, string>> = {
  content_search: '关键词/类目检索',
  content_detail: '指定作品详情',
  benchmark_cohort: '行业对标样本',
}

export const MARKET_PROVIDER_LABELS: Readonly<Record<string, string>> = {
  chanmama: '蝉妈妈',
}

/** 查询类型 → 后端能力码（`content_search` 缺 `search_content` 时可退到 `get_ranking`）。 */
export const KIND_REQUIRED_CAPABILITY: Readonly<Record<MarketQueryKind, MarketCapabilityCode>> = {
  content_search: 'search_content',
  content_detail: 'get_content',
  benchmark_cohort: 'get_ranking',
}

/** 每种查询类型允许出现的筛选键（由能力声明再取交集；与后端 `CAPABILITY_FILTERS_BY_KIND` 一致）。 */
const KIND_ALLOWED_FILTERS: Readonly<Record<MarketQueryKind, readonly MarketFilterKey[]>> = {
  content_search: ['keyword', 'category_id', 'window', 'follower_count', 'digg', 'durations'],
  content_detail: ['content_id'],
  benchmark_cohort: ['category_id', 'window', 'follower_band'],
}

/** `content_search` 无关键词时走热门榜单（`get_ranking`）不接受的筛选键。 */
const RANKING_ONLY_EXCLUDED_FILTERS: readonly MarketFilterKey[] = ['follower_count', 'digg', 'durations']

/** 无关键词走热门榜单时的界面说明（排序与筛选被收起的原因）。 */
export const RANKING_ONLY_NOTICE = '未填关键词时走热门榜单：不支持排序与筛选'

const QUERY_STATUS_LABELS: Readonly<Record<QueryStatus, string>> = {
  accepted: '已受理，等待开始',
  running: '查询中',
  succeeded: '查询完成',
  partial: '部分完成（结果不完整）',
  failed: '查询未完成',
  unknown: '结果待核对',
  awaiting_confirmation: '需确认后继续',
  expired: '结果已过期',
}

/** 终态：拿到后不再自动轮询（`unknown` 待核对，不会自愈）。 */
const TERMINAL_QUERY_STATUSES: readonly QueryStatus[] = [
  'succeeded',
  'partial',
  'failed',
  'unknown',
  'expired',
]

// ---------------------------------------------------------------------------
// 运行时守卫（对应 `types.ts` 的枚举常量）
// ---------------------------------------------------------------------------

function includesValue<T extends string>(values: readonly T[], raw: unknown): raw is T {
  return typeof raw === 'string' && (values as readonly string[]).includes(raw)
}

export function isKnownQueryStatus(raw: unknown): raw is QueryStatus {
  return includesValue(QUERY_STATUS_VALUES, raw)
}

export function isKnownWarningCode(raw: unknown): raw is WarningCode {
  return includesValue(WARNING_CODE_VALUES, raw)
}

export function isKnownMarketPurpose(raw: unknown): raw is MarketPurpose {
  return includesValue(MARKET_PURPOSE_VALUES, raw)
}

export function isKnownMarketQueryKind(raw: unknown): raw is MarketQueryKind {
  return includesValue(MARKET_QUERY_KIND_VALUES, raw)
}

export function isKnownProviderStatusClass(raw: unknown): raw is ProviderStatusClass {
  return includesValue(PROVIDER_STATUS_CLASS_VALUES, raw)
}

export function isKnownCostStatus(raw: unknown): raw is CostStatus {
  return includesValue(COST_STATUS_VALUES, raw)
}

export function isKnownMarketCapability(raw: unknown): raw is MarketCapabilityCode {
  return includesValue(MARKET_CAPABILITY_CODES, raw)
}

export function isKnownMarketFilter(raw: unknown): raw is MarketFilterKey {
  return includesValue(SUPPORTED_MARKET_FILTERS, raw)
}

export function isKnownMarketSort(raw: unknown): raw is MarketSortKey {
  return includesValue(MARKET_SORT_KEYS, raw)
}

export function isKnownMarketMetric(raw: unknown): raw is MarketMetricKey {
  return includesValue(MARKET_METRIC_KEYS, raw)
}

// ---------------------------------------------------------------------------
// 过期判定
// ---------------------------------------------------------------------------

/** 到期时间是否已到（不可解析的时间按「未知」处理，不当作过期）。 */
export function isPastExpiry(expiresAt: string | null | undefined, now: number = Date.now()): boolean {
  if (!expiresAt) {
    return false
  }
  const at = Date.parse(expiresAt)
  return Number.isFinite(at) && at <= now
}

// ---------------------------------------------------------------------------
// 能力矩阵 → 规范化快照
// ---------------------------------------------------------------------------

export interface NormalizedPlatformCapability {
  platform: string
  /** 展示名（来自 `shared/platforms/meta.ts`；未知编码原样显示）。 */
  label: string
  contentTypes: string[]
  capabilities: MarketCapabilityCode[]
  /** 已收敛到 UI 支持的筛选键（按 `SUPPORTED_MARKET_FILTERS` 顺序）。 */
  filters: MarketFilterKey[]
  /** 已收敛到注册排序（按 `MARKET_SORT_KEYS` 顺序）；缺哪项就隐藏哪项。 */
  sorts: MarketSortKey[]
  /** 已收敛到注册指标（按 `MARKET_METRIC_KEYS` 顺序）。 */
  metrics: MarketMetricKey[]
  requiresConfirmation: boolean
  limitations: string[]
}

export interface CapabilitySnapshot {
  purpose: MarketPurpose
  version: string
  asOf: string | null
  expiresAt: string | null
  expired: boolean
  /** 是否可发起新查询。 */
  available: boolean
  /** 不可用原因（安全文案）；可用时为 null。 */
  reason: string | null
  platforms: NormalizedPlatformCapability[]
}

/** 规范化一个平台的能力投影；未知能力编码全部被忽略，过滤后没有能力则视为不可用平台。 */
export function normalizePlatformCapability(
  raw: MarketCapabilityPlatform | null | undefined,
): NormalizedPlatformCapability | null {
  if (!raw) {
    return null
  }
  const capabilities = MARKET_CAPABILITY_CODES.filter((code) => raw.capabilities?.includes(code))
  if (capabilities.length === 0) {
    return null
  }
  const limitations = Array.isArray(raw.limitations)
    ? raw.limitations.filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
    : []
  return {
    platform: raw.platform,
    label: platformDisplayName(raw.platform),
    contentTypes: Array.isArray(raw.content_types) ? raw.content_types.filter((t) => typeof t === 'string') : [],
    capabilities,
    filters: SUPPORTED_MARKET_FILTERS.filter((key) => raw.filters?.includes(key)),
    sorts: MARKET_SORT_KEYS.filter((key) => raw.sorts?.includes(key)),
    metrics: MARKET_METRIC_KEYS.filter((key) => raw.metrics?.includes(key)),
    // 缺省按「需要确认」处理（安全默认：不因字段缺失跳过确认）
    requiresConfirmation: raw.requires_confirmation !== false,
    limitations: limitations.slice(0, 20),
  }
}

/**
 * 把 `IN-11` 响应收敛成 UI 快照。
 *
 * - 能力过期（`expires_at` 已到）→ 全部不可用并说明原因（不拿旧授权当仍然有效）；
 * - 没有平台（开关关闭 / 非试点 / 缺角色能力，后端返回空数组）→ 不可用，不是错误；
 * - 未知能力/筛选/排序/指标忽略，不报错。
 */
export function resolveCapabilities(
  view: MarketCapabilitiesView | null | undefined,
  now: number = Date.now(),
): CapabilitySnapshot {
  const base: CapabilitySnapshot = {
    purpose: view && isKnownMarketPurpose(view.purpose) ? view.purpose : 'discovery',
    version: view?.version ?? '',
    asOf: view?.as_of ?? null,
    expiresAt: view?.expires_at ?? null,
    expired: false,
    available: false,
    reason: null,
    platforms: [],
  }
  if (!view) {
    return { ...base, reason: '尚未取得市场能力，暂不能发起新的市场查询' }
  }
  if (isPastExpiry(view.expires_at, now)) {
    return { ...base, expired: true, reason: '市场能力信息已过期，请刷新后再发起查询' }
  }
  const platforms = (view.platforms ?? [])
    .map((item) => normalizePlatformCapability(item))
    .filter((item): item is NormalizedPlatformCapability => item !== null)
  if (platforms.length === 0) {
    return { ...base, reason: '当前账号在此用途下暂无可用的市场数据能力' }
  }
  return { ...base, available: true, reason: null, platforms }
}

/** 当前选中的平台是否仍可用；不可用且只有一个平台时自动落到它，多平台时要求用户重选。 */
export function resolveSelectedPlatform(
  snapshot: CapabilitySnapshot,
  current: string | null | undefined,
): string | null {
  if (current && snapshot.platforms.some((item) => item.platform === current)) {
    return current
  }
  if (snapshot.platforms.length === 1) {
    return snapshot.platforms[0]?.platform ?? null
  }
  return null
}

export function findPlatformCapability(
  snapshot: CapabilitySnapshot,
  platform: string | null | undefined,
): NormalizedPlatformCapability | null {
  if (!platform) {
    return null
  }
  return snapshot.platforms.find((item) => item.platform === platform) ?? null
}

/** 平台/能力不可用的原因（用于禁用按钮的解释文案，不靠颜色）。 */
export function capabilityBlockedReason(
  snapshot: CapabilitySnapshot,
  platform: string | null | undefined,
): string | null {
  if (!snapshot.available) {
    return snapshot.reason ?? '当前暂不能发起市场查询'
  }
  if (!platform) {
    return '请选择数据来源平台'
  }
  if (!findPlatformCapability(snapshot, platform)) {
    return '当前平台在此用途下没有可用的市场查询能力'
  }
  return null
}

/** 该平台是否需要显式确认（能力缺省按需要确认，避免漏掉确认闸）。 */
export function requiresConfirmation(platformCap: NormalizedPlatformCapability | null): boolean {
  return platformCap ? platformCap.requiresConfirmation : true
}

/** 该平台在此用途下可发起的查询类型（按能力声明裁剪）。 */
export function availableQueryKinds(platformCap: NormalizedPlatformCapability | null): MarketQueryKind[] {
  if (!platformCap) {
    return []
  }
  const caps = platformCap.capabilities
  const kinds: MarketQueryKind[] = []
  if (caps.includes('search_content') || caps.includes('get_ranking')) {
    kinds.push('content_search')
  }
  if (caps.includes('get_content')) {
    kinds.push('content_detail')
  }
  if (caps.includes('get_ranking')) {
    kinds.push('benchmark_cohort')
  }
  return kinds
}

/** 某查询类型下可渲染的筛选键（能力声明 ∩ 类型允许项）。 */
export function filtersForKind(
  platformCap: NormalizedPlatformCapability | null,
  kind: MarketQueryKind,
): MarketFilterKey[] {
  if (!platformCap) {
    return []
  }
  return KIND_ALLOWED_FILTERS[kind].filter((key) => platformCap.filters.includes(key))
}

/**
 * 某查询类型下**实际可用**的排序。
 *
 * - `content_search` 且无关键词 → 走热门榜单（`get_ranking`），不支持排序 → `[]`；
 * - `content_detail` / `benchmark_cohort`（榜单）→ 不支持排序 → `[]`；
 * - 其余返回能力声明的排序（缺哪项就隐藏哪项）。
 */
export function effectiveSorts(
  kind: MarketQueryKind,
  hasKeyword: boolean,
  platformCap: NormalizedPlatformCapability | null,
): MarketSortKey[] {
  if (!platformCap || kind !== 'content_search' || !hasKeyword) {
    return []
  }
  return [...platformCap.sorts]
}

/**
 * 某查询类型下**实际可用**的筛选键。
 *
 * `content_search` 无关键词时走热门榜单：剔除走 `filters` 字典的三个键
 * （`follower_count`/`digg`/`durations`），保留 `keyword`（输入关键词才会切回检索）、
 * `category_id` 与 `window`；其余类型等价于 `filtersForKind`。
 */
export function effectiveFilters(
  kind: MarketQueryKind,
  hasKeyword: boolean,
  platformCap: NormalizedPlatformCapability | null,
): MarketFilterKey[] {
  const allowed = filtersForKind(platformCap, kind)
  if (kind === 'content_search' && !hasKeyword) {
    return allowed.filter((key) => !RANKING_ONLY_EXCLUDED_FILTERS.includes(key))
  }
  return allowed
}

/** 无关键词走热门榜单时给界面的一行说明；不适用时返回 null。 */
export function effectiveFilterNotice(
  kind: MarketQueryKind,
  hasKeyword: boolean,
  platformCap: NormalizedPlatformCapability | null,
): string | null {
  if (!platformCap || kind !== 'content_search' || hasKeyword) {
    return null
  }
  return RANKING_ONLY_NOTICE
}

/** 某查询类型下可选的排序（保留旧入口：等价于「按有关键词」的 `effectiveSorts`）。 */
export function sortsForKind(
  platformCap: NormalizedPlatformCapability | null,
  kind: MarketQueryKind,
): MarketSortKey[] {
  return effectiveSorts(kind, true, platformCap)
}

export function sortLabel(key: string): string {
  return isKnownMarketSort(key) ? MARKET_SORT_LABELS[key] : UNKNOWN_MARKET_LABEL
}

// ---------------------------------------------------------------------------
// 筛选草稿 → 校验 → 请求体
// ---------------------------------------------------------------------------

export interface MarketFilterDraft {
  keyword: string
  categoryId: string
  windowStart: string
  windowEnd: string
  contentId: string
  /** 粉丝区间：`min-max` 十进制（如 `1000-50000`）；空串=不筛选。 */
  followerCount: string
  /** 点赞区间：`min-max` 十进制；空串=不筛选。 */
  digg: string
  /** 视频时长分档编码（`DURATION_BANDS`）；空串=不限。 */
  durations: string
  /** 粉丝档编码（`FOLLOWER_BANDS`）；仅 `benchmark_cohort` 生效，空串=不限。 */
  followerBand: string
  /** 空串=默认排序；非空必须是能力声明的排序之一。 */
  sort: string
}

export function emptyMarketFilterDraft(): MarketFilterDraft {
  return {
    keyword: '',
    categoryId: '',
    windowStart: '',
    windowEnd: '',
    contentId: '',
    followerCount: '',
    digg: '',
    durations: '',
    followerBand: '',
    sort: '',
  }
}

export type MarketFilterErrors = Partial<Record<keyof MarketFilterDraft, string>>

export interface MarketFilterValidation {
  ok: boolean
  errors: MarketFilterErrors
  /** 通过校验后可直接合并进 `MarketQueryRequest` 的字段（未声明/未填写的项不出现）。 */
  patch: Partial<MarketQueryRequest>
}

const DATE_ONLY_RE = /^\d{4}-\d{2}-\d{2}$/
const RANGE_RE = /^(\d{1,9})-(\d{1,9})$/

function isValidDateOnly(raw: string): boolean {
  if (!DATE_ONLY_RE.test(raw)) {
    return false
  }
  const parsed = Date.parse(`${raw}T00:00:00Z`)
  return Number.isFinite(parsed) && new Date(parsed).toISOString().slice(0, 10) === raw
}

/** 校验 `min-max` 区间：格式（各 1~9 位十进制）与 min<=max；返回错误文案或 null。 */
function rangeError(raw: string, label: string): string | null {
  const match = RANGE_RE.exec(raw)
  if (!match) {
    return `${label}格式应为「最小值-最大值」（如 1000-50000，各最多 9 位数字）`
  }
  if (Number(match[1]) > Number(match[2])) {
    return `${label}最小值不能大于最大值`
  }
  return null
}

/**
 * 校验筛选草稿。
 *
 * `filters`/`sorts` 来自能力声明（已规范化）：**未声明的字段不校验也不提交**
 * （用户看不到的输入不会偷偷外发）；已声明的字段按类型约束校验，非法值给出
 * 字段级错误而不是静默丢弃。
 */
export function validateMarketFilterDraft(
  draft: MarketFilterDraft,
  options: {
    kind: MarketQueryKind
    filters: readonly MarketFilterKey[]
    sorts: readonly MarketSortKey[]
  },
): MarketFilterValidation {
  const errors: MarketFilterErrors = {}
  const patch: Partial<MarketQueryRequest> = {}
  const allow = (key: MarketFilterKey): boolean => options.filters.includes(key)

  const keyword = draft.keyword.trim()
  const categoryId = draft.categoryId.trim()
  const contentId = draft.contentId.trim()
  const windowStart = draft.windowStart.trim()
  const windowEnd = draft.windowEnd.trim()
  const sort = draft.sort.trim()
  const followerCount = draft.followerCount.trim()
  const digg = draft.digg.trim()
  const durations = draft.durations.trim()
  const followerBand = draft.followerBand.trim()
  const filters: MarketContentSearchFilters = {}

  if (allow('keyword')) {
    if (keyword.length > 100) {
      errors.keyword = '关键词最多 100 个字'
    } else if (keyword) {
      patch.keyword = keyword
    }
  }
  if (allow('category_id')) {
    if (categoryId.length > 64) {
      errors.categoryId = '类目最多 64 个字'
    } else if (categoryId) {
      patch.category_id = categoryId
    }
  }

  if (options.kind === 'content_search') {
    // 后端：content_search 必须 keyword 或 category_id 之一（都没有直接 422）
    const hasKeyword = allow('keyword') && keyword.length > 0 && keyword.length <= 100
    const hasCategory = allow('category_id') && categoryId.length > 0 && categoryId.length <= 64
    if (!hasKeyword && !hasCategory) {
      const target: keyof MarketFilterDraft = allow('keyword') ? 'keyword' : 'categoryId'
      if (!errors[target]) {
        errors[target] = '关键词与类目至少填写一项'
      }
    }
  }

  if (options.kind === 'content_detail') {
    if (!allow('content_id')) {
      errors.contentId = '当前能力未声明作品 ID 查询'
    } else if (!contentId) {
      errors.contentId = '请填写作品 ID'
    } else if (contentId.length > 150) {
      errors.contentId = '作品 ID 最多 150 个字'
    } else {
      patch.content_id = contentId
    }
  } else if (allow('content_id') && contentId) {
    if (contentId.length > 150) {
      errors.contentId = '作品 ID 最多 150 个字'
    } else {
      patch.content_id = contentId
    }
  }

  if (allow('window')) {
    const hasStart = windowStart.length > 0
    const hasEnd = windowEnd.length > 0
    if (hasStart || hasEnd) {
      if (!hasStart || !hasEnd) {
        errors.windowStart = '时间窗需同时填写开始与结束日期'
      } else if (!isValidDateOnly(windowStart)) {
        errors.windowStart = '开始日期格式应为 YYYY-MM-DD'
      } else if (!isValidDateOnly(windowEnd)) {
        errors.windowEnd = '结束日期格式应为 YYYY-MM-DD'
      } else if (windowEnd < windowStart) {
        errors.windowEnd = '结束日期不能早于开始日期'
      } else {
        patch.window = { start: windowStart, end: windowEnd }
      }
    }
  }

  if (allow('follower_count') && followerCount) {
    const message = rangeError(followerCount, '粉丝区间')
    if (message) {
      errors.followerCount = message
    } else {
      filters.follower_count = followerCount
    }
  }
  if (allow('digg') && digg) {
    const message = rangeError(digg, '点赞区间')
    if (message) {
      errors.digg = message
    } else {
      filters.digg = digg
    }
  }
  if (allow('durations') && durations) {
    if (!(DURATION_BANDS as readonly string[]).includes(durations)) {
      errors.durations = '视频时长取值不合法'
    } else {
      filters.durations = durations as MarketDurationBand
    }
  }
  if (Object.keys(filters).length > 0) {
    patch.filters = filters
  }

  if (allow('follower_band') && followerBand) {
    if (options.kind !== 'benchmark_cohort') {
      errors.followerBand = '粉丝档仅用于行业对标样本'
    } else if (!(FOLLOWER_BANDS as readonly string[]).includes(followerBand)) {
      errors.followerBand = '粉丝档取值不合法'
    } else {
      patch.follower_band = followerBand
    }
  }

  // 排序只在「实际可用排序」生效时校验与提交：无关键词走热门榜单（effectiveSorts 为 []）、
  // 非 content_search 类型或能力未声明任何排序时，控件本身不渲染，草稿里残留的 sort
  // 静默忽略（不报错、不提交），避免用户清空关键词后被隐藏控件阻断在确认卡外。
  const sortInactive =
    options.kind !== 'content_search' ||
    (options.kind === 'content_search' && keyword.length === 0) ||
    options.sorts.length === 0
  if (sort && !sortInactive) {
    if (!isKnownMarketSort(sort) || !options.sorts.includes(sort)) {
      errors.sort = '该排序当前不可用'
    } else {
      patch.sort = sort
    }
  }

  return { ok: Object.keys(errors).length === 0, errors, patch }
}

export interface BuildMarketQueryInput {
  platform: string
  purpose: MarketPurpose
  kind: MarketQueryKind
  draft: MarketFilterDraft
  filters: readonly MarketFilterKey[]
  sorts: readonly MarketSortKey[]
  quote: MarketQueryRequest['quote']
  confirmed: boolean
  cursorRef?: string | null
  sessionAcknowledge?: boolean
}

/** 由草稿构造 `IN-09` 请求体（仅包含能力允许且通过校验的字段）。 */
export function buildMarketQueryRequest(input: BuildMarketQueryInput): MarketQueryRequest {
  const { patch } = validateMarketFilterDraft(input.draft, {
    kind: input.kind,
    filters: input.filters,
    sorts: input.sorts,
  })
  const request: MarketQueryRequest = {
    platform: input.platform,
    purpose: input.purpose,
    kind: input.kind,
    quote: input.quote,
    confirmed: input.confirmed,
    ...patch,
  }
  if (input.cursorRef) {
    request.cursor_ref = input.cursorRef
  }
  if (input.sessionAcknowledge) {
    request.session_acknowledge = true
  }
  return request
}

/** 续查（沿原会话）请求：必须由用户重新确认（新报价、不自动续发）。 */
export function buildContinueRequest(request: MarketQueryRequest): MarketQueryRequest {
  return { ...request, session_acknowledge: true, confirmed: false }
}

function stableStringify(value: unknown): string {
  if (value === null || typeof value !== 'object') {
    return JSON.stringify(value) ?? 'null'
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => stableStringify(item)).join(',')}]`
  }
  const entries = Object.entries(value as Record<string, unknown>)
    .filter(([, item]) => item !== undefined)
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
  return `{${entries.map(([key, item]) => `${JSON.stringify(key)}:${stableStringify(item)}`).join(',')}}`
}

/**
 * 请求的规范签名：键顺序无关，省略 `undefined` 字段。
 *
 * 两个用途：同一签名复用同一个幂等键（重连不换键）；`QueryConfirm` 用它判断
 * 参数是否变过——变了就作废已勾选的确认。
 */
export function requestSignature(request: MarketQueryRequest): string {
  return stableStringify(request)
}

/** 确认卡上的「将外发什么」逐行说明（公开条件、平台、时间、用途）。 */
export function describeOutboundConditions(request: MarketQueryRequest): string[] {
  const lines: string[] = [
    `平台：${platformDisplayName(request.platform)}`,
    `用途：${purposeLabel(request.purpose)}`,
    `查询类型：${kindLabel(request.kind)}`,
    `时间窗：${
      request.window
        ? `${request.window.start} ~ ${request.window.end}`
        : '未指定（按默认近 7 天，截至昨日）'
    }`,
  ]
  const parts: string[] = []
  if (request.keyword) {
    parts.push(`关键词「${request.keyword}」`)
  }
  if (request.category_id) {
    parts.push(`类目 ${request.category_id}`)
  }
  if (request.content_id) {
    parts.push(`作品 ID ${request.content_id}`)
  }
  if (request.sort) {
    parts.push(`排序 ${sortLabel(request.sort)}`)
  }
  if (request.filters?.follower_count) {
    parts.push(`粉丝区间 ${request.filters.follower_count}`)
  }
  if (request.filters?.digg) {
    parts.push(`点赞区间 ${request.filters.digg}`)
  }
  if (request.filters?.durations) {
    parts.push(`视频时长 ${durationBandLabel(request.filters.durations)}`)
  }
  if (request.follower_band) {
    parts.push(`粉丝档 ${followerBandLabel(request.follower_band)}`)
  }
  if (request.cursor_ref) {
    parts.push('翻页游标（沿用上一次的查询条件）')
  }
  lines.push(`将外发的公开条件：${parts.length > 0 ? parts.join('；') : '无附加条件'}`)
  return lines
}

// ---------------------------------------------------------------------------
// 状态 / 警告 / 错误 / 会话
// ---------------------------------------------------------------------------

export function queryStatusLabel(status: string | null | undefined): string {
  return isKnownQueryStatus(status) ? QUERY_STATUS_LABELS[status] : UNKNOWN_MARKET_LABEL
}

export function isTerminalQueryStatus(status: string | null | undefined): boolean {
  return isKnownQueryStatus(status) && TERMINAL_QUERY_STATUSES.includes(status)
}

/** 暂停等确认：不是终态，但**停止自动轮询、不自动续发**。 */
export function isAwaitingConfirmation(status: string | null | undefined): boolean {
  return status === 'awaiting_confirmation'
}

/** 是否停止自动轮询：终态、暂停等确认，或未知状态（不盲目空转）。 */
export function shouldStopPolling(status: string | null | undefined): boolean {
  return isTerminalQueryStatus(status) || isAwaitingConfirmation(status) || !isKnownQueryStatus(status)
}

export function purposeLabel(purpose: string): string {
  return isKnownMarketPurpose(purpose) ? MARKET_PURPOSE_LABELS[purpose] : UNKNOWN_MARKET_LABEL
}

export function kindLabel(kind: string): string {
  return isKnownMarketQueryKind(kind) ? MARKET_KIND_LABELS[kind] : UNKNOWN_MARKET_LABEL
}

export interface SafeNotice {
  code: string
  label: string
  detail: string
}

const WARNING_TEXTS: Readonly<Record<WarningCode, { label: string; detail: string }>> = {
  MARKET_PROVIDER_UNKNOWN: {
    label: '来源返回异常，结果待核对',
    detail: '数据来源返回了未识别的结果，已按「待核对」处理；不会自动重复请求。',
  },
  MARKET_SESSION_CONFIRMATION_REQUIRED: {
    label: '需确认后继续查询',
    detail: '数据来源提示需要确认：已有结果已保留，是否继续由你决定，不会自动续发。',
  },
  MARKET_EVIDENCE_EXPIRED: {
    label: '证据已过期',
    detail: '部分证据超过有效期，已按失效处理，不再作为结论依据。',
  },
  MARKET_BUDGET_FROZEN: {
    label: '预算已冻结，待核对',
    detail: '上一次请求结果尚未确认，相关预算保持冻结；核对完成后才会释放。',
  },
  MARKET_SAMPLE_BIAS: {
    label: SAMPLE_HINT_TEXT,
    detail: '样本来自热门内容，不代表行业全量，请勿当作行业均值使用。',
  },
}

/** 单个警告码 → 安全文案；未注册的码返回 null（调用方忽略，不透传原文）。 */
export function warningText(code: string | null | undefined): SafeNotice | null {
  if (!isKnownWarningCode(code)) {
    return null
  }
  return { code, ...WARNING_TEXTS[code] }
}

/**
 * 查询的 warning 列表 → 安全提示。
 *
 * **刻意不读 `warning.message`**：它是上游/后端透传字段，可能夹带供应商原文；
 * 展示层只用注册枚举对应的固定中文。
 */
export function warningNotices(
  warnings: readonly MarketQueryWarning[] | null | undefined,
): SafeNotice[] {
  const seen = new Set<string>()
  const out: SafeNotice[] = []
  for (const item of warnings ?? []) {
    const notice = warningText(item?.code)
    if (notice && !seen.has(notice.code)) {
      seen.add(notice.code)
      out.push(notice)
    }
  }
  return out
}

const SAFE_MARKET_ERROR_TEXT = '市场查询未完成，请稍后重试'

/**
 * 市场查询错误 → 用户安全文案（不显示供应商原文、不显示错误码/追踪号）。
 *
 * 判定顺序：abort（不提示）→ 网络/超时 → 白名单 reason → 系统码 → 兜底。
 * `ApiError.message` 已经过统一文案层（技术腔会被替换），所以最后才用它。
 */
export function marketErrorText(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return SAFE_MARKET_ERROR_TEXT
  }
  if (error.kind === 'abort') {
    return ''
  }
  if (error.kind === 'network') {
    return '网络异常或请求超时，请检查连接后重试；重试会沿用同一请求标识，不会重复发起查询'
  }
  const reason = error.reason
  if (reason === 'MARKET_DISABLED' || reason === 'POLICY_MISSING') {
    return '市场数据功能尚未开通（试点未启用或额度策略未配置）'
  }
  if (reason === 'MARKET_BUDGET_EXHAUSTED') {
    return '试点市场查询预算已用尽，暂不能发起新的查询'
  }
  if (reason === 'MARKET_CAPABILITY_UNSUPPORTED') {
    return '当前平台或用途不支持这组查询条件'
  }
  if (reason === 'MARKET_PROVIDER_PERMISSION') {
    return '数据来源授权不足，暂不能完成查询'
  }
  if (reason === 'MARKET_SESSION_CONFIRMATION_REQUIRED') {
    return '数据来源提示需要确认后才能继续，请确认后再发起'
  }
  if (reason === 'MARKET_QUOTE_STALE') {
    return '报价或能力已变化，请重新确认后再发起'
  }
  if (reason === 'CURSOR_EXPIRED') {
    return '翻页已失效，请从第一页重新查询'
  }
  if (reason === 'IDEMPOTENCY_KEY_HASH_MISMATCH' || error.code === 'E0010') {
    return '查询条件已变化，请重新确认后再发起'
  }
  if (error.isForbidden) {
    return '当前账号没有市场数据权限，或不在试点范围内'
  }
  if (error.isUnauthenticated) {
    return '登录已失效，请重新登录后再试'
  }
  if (error.httpStatus === 429 || error.code === 'E0008') {
    return '请求过于频繁，请稍后再试'
  }
  if (error.httpStatus >= 500 || error.code === 'E0007') {
    return '市场数据服务暂不可用，请稍后重试'
  }
  return userErrorText(error, SAFE_MARKET_ERROR_TEXT)
}

/** 能力加载失败 → 安全文案（失败只影响「发起新查询」入口，不影响已展示的结果）。 */
export function marketCapabilitiesErrorText(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return '市场能力加载未完成，暂不能发起新的市场查询'
  }
  if (error.kind === 'abort') {
    return ''
  }
  if (error.isForbidden) {
    return '当前账号没有市场数据权限，暂不能发起新的市场查询'
  }
  if (error.httpStatus === 429 || error.code === 'E0008') {
    return '请求过于频繁，市场能力暂时无法刷新，请稍后再试'
  }
  if (error.kind === 'network') {
    return '市场能力加载超时，暂不能发起新的市场查询（不影响已取得的结果）'
  }
  if (error.httpStatus >= 500 || error.code === 'E0007') {
    return '市场数据服务暂不可用，暂不能发起新的市场查询'
  }
  return userErrorText(error, '市场能力加载未完成，暂不能发起新的市场查询')
}

/** 已用次数文案：`call_count` 为空/计数未知时写「未知」，**绝不写 0**。 */
export function formatSessionCallCount(session: MarketSessionSummary | null | undefined): string {
  if (!session) {
    return '已用次数：未知'
  }
  if (session.count_known === false || session.call_count === null || session.call_count === undefined) {
    return '已用次数：未知'
  }
  return `已用次数：${session.call_count} 次`
}

/**
 * 会话提醒摘要（暂停确认时展示）。
 *
 * 没有提醒（`notify=false`）返回 null；有提醒时带：已用次数、未自动续发说明、
 * 后端提供的安全提醒文本（`reminder_text`）。
 */
export function sessionNotice(session: MarketSessionSummary | null | undefined): string | null {
  if (!session) {
    return null
  }
  const parts: string[] = []
  if (session.notify) {
    parts.push('数据来源已到提醒次数：已有结果已保留，需你确认后才会沿原会话继续（不会自动续发）')
  }
  parts.push(formatSessionCallCount(session))
  const reminder = session.reminder_text?.trim()
  if (session.notify && reminder) {
    parts.push(reminder)
  }
  if (!session.notify && parts.length <= 1 && session.status === 'available') {
    return null
  }
  return parts.join('；')
}

// ---------------------------------------------------------------------------
// 指标 / 作品展示
// ---------------------------------------------------------------------------

export function formatMetricValue(item: MarketMetricItem | null | undefined): string {
  if (!item || item.value === null || item.value === undefined) {
    return '—'
  }
  const raw = String(item.value).trim()
  return raw.length > 0 ? raw : '—'
}

export function metricEstimatedTag(item: MarketMetricItem | null | undefined): string | null {
  return item?.estimated === true ? '估算' : null
}

export function metricModeLabel(mode: string | null | undefined): string {
  if (mode === 'snapshot') {
    return '快照'
  }
  if (mode === 'increment') {
    return '增量'
  }
  return UNKNOWN_MARKET_LABEL
}

export interface MetricEntry {
  key: MarketMetricKey
  label: string
  /** 展示值：缺值 `—`，真实 0 为 `0`。 */
  value: string
  estimated: boolean
  item: MarketMetricItem | null
}

/** 按能力声明的指标顺序生成作品卡指标行；未声明的指标不渲染。 */
export function metricEntries(
  content: MarketContent | null | undefined,
  metricKeys: readonly MarketMetricKey[] = MARKET_METRIC_KEYS,
): MetricEntry[] {
  const keys = MARKET_METRIC_KEYS.filter((key) => metricKeys.includes(key))
  return keys.map((key) => {
    const item = content?.metrics?.[key] ?? null
    return {
      key,
      label: MARKET_METRIC_LABELS[key],
      value: formatMetricValue(item),
      estimated: item?.estimated === true,
      item,
    }
  })
}

/** 指标的口径说明片段（EvidenceBadge/详情用）：口径版本、窗口、模式、估算标记。 */
export function metricCaliberText(item: MarketMetricItem | null | undefined): string {
  if (!item) {
    return '口径未提供'
  }
  const parts: string[] = []
  if (item.caliber_version) {
    parts.push(`口径 ${item.caliber_version}`)
  }
  if (item.mode) {
    parts.push(metricModeLabel(item.mode))
  }
  if (item.window) {
    parts.push(`窗口 ${item.window}`)
  }
  if (item.estimated) {
    parts.push('估算值')
  }
  return parts.length > 0 ? parts.join(' · ') : '口径未提供'
}

/** 超长文本截断（长标题不撑破卡片；完整文本放 `title` 属性）。 */
export function truncateText(text: string | null | undefined, max: number = 60): string {
  const raw = (text ?? '').trim()
  if (raw.length <= max) {
    return raw
  }
  return `${raw.slice(0, Math.max(max - 1, 0))}…`
}

export function displayTitle(content: MarketContent | null | undefined): string {
  const title = content?.title?.trim()
  if (title) {
    return title
  }
  const description = content?.description?.trim()
  if (description) {
    const firstLine = description.split(/\r?\n/)[0] ?? description
    return truncateText(firstLine, 60) || '未命名作品'
  }
  return '未命名作品'
}

export function creatorLabel(content: MarketContent | null | undefined): string {
  const name = content?.creator?.display_name?.trim()
  return name || '作者未公开'
}

/** 粉丝数：未提供（null/undefined）返回 null，不显示 0。 */
export function followerLabel(content: MarketContent | null | undefined): string | null {
  const count = content?.creator?.follower_count
  if (count === null || count === undefined || !Number.isFinite(count)) {
    return null
  }
  return `粉丝 ${count}`
}

export function publishedLabel(content: MarketContent | null | undefined): string {
  return formatDateTime(content?.published_at)
}

export function observedLabel(content: MarketContent | null | undefined): string {
  return `数据截至 ${formatDateTime(content?.observed_at)}`
}

/** 作品上的限制标签（去空、限长，避免上游塞超长文本）。 */
export function contentLimitations(content: MarketContent | null | undefined): string[] {
  if (!content || !Array.isArray(content.limitations)) {
    return []
  }
  return content.limitations
    .filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
    .map((item) => truncateText(item, 80))
    .slice(0, 10)
}

// ---------------------------------------------------------------------------
// 证据
// ---------------------------------------------------------------------------

export function evidenceProviderLabel(provider: string | null | undefined): string {
  if (!provider) {
    return '数据来源未知'
  }
  return MARKET_PROVIDER_LABELS[provider] ?? '外部数据来源'
}

export function providerStatusClassLabel(statusClass: string | null | undefined): string {
  switch (statusClass) {
    case 'no_result_confirmed':
      return '已确认无结果'
    case 'param_error':
      return '查询条件未被来源接受'
    case 'permission':
      return '来源授权不足（已失效）'
    case 'timeout':
      return '来源响应超时（结果未知）'
    case 'rate_limit':
      return '来源限流（稍后再试）'
    case 'credits_exhausted':
      return '来源积分不足'
    case 'malformed':
      return '来源返回格式异常'
    case 'provider_unknown_error':
      return '来源返回异常（待核对）'
    default:
      return UNKNOWN_MARKET_LABEL
  }
}

/** 证据失效原因：过期或来源授权不足。返回 null 表示仍有效。 */
export function evidenceInvalidReason(
  evidence: MarketEvidenceRef | null | undefined,
  now: number = Date.now(),
): string | null {
  if (!evidence) {
    return '证据缺失'
  }
  if (evidence.status_class === 'permission') {
    return '证据已失效（来源授权不足）'
  }
  if (isPastExpiry(evidence.expires_at, now)) {
    return '证据已过期'
  }
  return null
}

/** 有效期文案：过期时明确写「已过期（失效）」，不靠颜色。 */
export function evidenceExpiryText(
  evidence: MarketEvidenceRef | null | undefined,
  now: number = Date.now(),
): string {
  const expiresAt = evidence?.expires_at
  if (!expiresAt) {
    return '有效期：未提供'
  }
  if (isPastExpiry(expiresAt, now)) {
    return `已过期（失效，截至 ${formatDateTime(expiresAt)}）`
  }
  return `有效期至 ${formatDateTime(expiresAt)}`
}

export interface EvidenceLine {
  key: string
  label: string
  text: string
}

/** 证据徽章的全部展示行（来源/采集时间/许可/过期/口径/结果分类/样本提示）。 */
export function evidenceLines(
  evidence: MarketEvidenceRef,
  now: number = Date.now(),
): EvidenceLine[] {
  const license = evidence.license_version?.trim()
  const caliber = evidence.caliber_version?.trim()
  return [
    { key: 'source', label: '来源', text: evidenceProviderLabel(evidence.provider) },
    { key: 'observed', label: '采集时间', text: formatDateTime(evidence.observed_at) },
    { key: 'license', label: '许可', text: license ? `许可版本 ${license}` : '许可信息未提供' },
    { key: 'expires', label: '有效期', text: evidenceExpiryText(evidence, now) },
    { key: 'caliber', label: '口径', text: caliber ? `口径版本 ${caliber}` : '口径未提供' },
    { key: 'status', label: '结果', text: providerStatusClassLabel(evidence.status_class) },
    { key: 'sample', label: '样本', text: SAMPLE_HINT_TEXT },
  ]
}

// ---------------------------------------------------------------------------
// 费用 / 预计消耗
// ---------------------------------------------------------------------------

export function costStatusLabel(status: string | null | undefined): string {
  switch (status) {
    case 'estimated':
      return '预计'
    case 'settled':
      return '已结算'
    case 'unknown':
      return '未知'
    case 'frozen':
      return '已冻结'
    default:
      return UNKNOWN_MARKET_LABEL
  }
}

export interface EstimatedCostLines {
  /** 客户点数口径（D3：试点期 0 点，不向客户扣点）。 */
  points: string
  /** 供应商积分口径（只记平台侧成本，不折客户点数）。 */
  provider: string
}

function creditsRange(min: string, max: string): string {
  return min === max ? min : `${min}–${max}`
}

/** 受理回执里的 `estimated_cost` 展示：客户点数与供应商积分**分开说**。 */
export function estimateCostLines(cost: MarketEstimatedCost | null | undefined): EstimatedCostLines {
  if (!cost) {
    return { points: '客户点数：未知', provider: '供应商积分：未知（仅记平台侧）' }
  }
  const min = typeof cost.min_credits === 'string' && cost.min_credits.trim() ? cost.min_credits.trim() : '未知'
  const max = typeof cost.max_credits === 'string' && cost.max_credits.trim() ? cost.max_credits.trim() : '未知'
  const range = creditsRange(min, max)
  const points =
    cost.bill_to === 'platform'
      ? '客户点数：0 点（试点期不向客户扣点）'
      : `客户点数：${range} 点`
  return {
    points,
    provider: `供应商积分：预计 ${range}（仅记平台侧，不折客户点数）`,
  }
}

/** 查询详情里的成本摘要展示（`estimated_credits`/`settled_credits` 是十进制字符串）。 */
export function describeCostSummary(cost: MarketCostSummary | null | undefined): string {
  if (!cost) {
    return '费用：未知'
  }
  const pickCredits = (value: string | null | undefined): string =>
    value === null || value === undefined || value === '' ? '未知' : value
  switch (cost.cost_status) {
    case 'estimated':
      return `预计消耗：${pickCredits(cost.estimated_credits)} 供应商积分（仅记平台侧，不折客户点数）`
    case 'settled':
      return `已结算消耗：${pickCredits(cost.settled_credits)} 供应商积分（仅记平台侧）`
    case 'frozen':
      return `费用已冻结：${pickCredits(cost.estimated_credits ?? cost.settled_credits)} 供应商积分（待核对后结算）`
    default:
      return `费用未知（待核对，状态：${costStatusLabel(cost.cost_status)}）`
  }
}

// ---------------------------------------------------------------------------
// 查询视图的便捷派生
// ---------------------------------------------------------------------------

/** 查询结果是否可展示为有效结果（过期/失败不当作结论）。 */
export function viewResultState(view: MarketQueryView | null | undefined): 'none' | 'pending' | 'done' | 'partial' | 'paused' | 'failed' {
  if (!view) {
    return 'none'
  }
  switch (view.status) {
    case 'succeeded':
      return 'done'
    case 'partial':
      return 'partial'
    case 'awaiting_confirmation':
      return 'paused'
    case 'failed':
    case 'unknown':
    case 'expired':
      return 'failed'
    default:
      return 'pending'
  }
}

// ---------------------------------------------------------------------------
// 试点报价占位 / coverage（分页、去重、分组）防御式解析
// ---------------------------------------------------------------------------

/**
 * 市场查询试点报价：0 点占位（`quote_id`/`action` 与后端 `MARKET_QUOTE_ACTION` 一致）。
 *
 * **不在前端编造点数**：客户点数恒为 0；供应商积分由受理回执 `estimated_cost` 给出。
 */
export function marketQuote(): MarketQuote {
  return { quote_id: 'insight.market_query', action: 'insight.market_query', cost_points: 0 }
}

export interface MarketGroupMedian {
  likes: string | null
  comments: string | null
  shares: string | null
}

export interface MarketGroupInteraction {
  available?: boolean
  formula?: string
  components?: string[]
  missing_components?: string[]
  n_rateable?: number
  median_rate?: string
  high_threshold_rate?: string
  reason?: string
}

/**
 * 低粉高互动分组（后端 `coverage.groups` 的形状镜像；序列化为十进制字符串）。
 *
 * `interaction.available === false` 时只显示 `reason`，不显示任何比率数字。
 */
export interface MarketGroupSummary {
  follower_band: string
  age_band: string
  n: number
  n_authors: number
  median: MarketGroupMedian
  interaction: MarketGroupInteraction
  high_interaction_ids: string[]
  notes: string[]
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

function safeString(value: unknown, max = 200): string | null {
  if (typeof value !== 'string') {
    return null
  }
  const text = value.trim()
  if (!text) {
    return null
  }
  return text.length > max ? text.slice(0, max) : text
}

function safeNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function decimalText(value: unknown): string | null {
  if (typeof value === 'string' && value.trim().length > 0) {
    return value.trim()
  }
  if (typeof value === 'number' && Number.isFinite(value)) {
    return String(value)
  }
  return null
}

function stringList(value: unknown, limit = 50): string[] {
  if (!Array.isArray(value)) {
    return []
  }
  return value
    .filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
    .map((item) => item.trim())
    .slice(0, limit)
}

function coverageOrderLabel(raw: string): string {
  if (raw === 'provider_default') {
    return '供应商默认顺序（热门）'
  }
  return isKnownMarketSort(raw) ? `${MARKET_SORT_LABELS[raw]}（来源排序）` : UNKNOWN_MARKET_LABEL
}

/**
 * 防御式解析后端写入 `coverage` 的分组（`groups`）；未知键忽略、坏条目跳过、绝不抛错。
 */
export function parseCoverageGroups(
  coverage: Record<string, unknown> | null | undefined,
): MarketGroupSummary[] {
  const root = asRecord(coverage)
  const rawGroups = root?.groups
  if (!Array.isArray(rawGroups)) {
    return []
  }
  const out: MarketGroupSummary[] = []
  for (const raw of rawGroups.slice(0, 30)) {
    const group = asRecord(raw)
    if (!group) {
      continue
    }
    const followerBand = safeString(group.follower_band, 40)
    const ageBand = safeString(group.age_band, 40)
    if (!followerBand || !ageBand) {
      continue
    }
    const medianRaw = asRecord(group.median) ?? {}
    const interactionRaw = asRecord(group.interaction)
    const interaction: MarketGroupInteraction = {}
    if (interactionRaw) {
      if (typeof interactionRaw.available === 'boolean') {
        interaction.available = interactionRaw.available
      }
      const formula = safeString(interactionRaw.formula, 120)
      if (formula) {
        interaction.formula = formula
      }
      const components = stringList(interactionRaw.components, 10)
      if (components.length > 0) {
        interaction.components = components
      }
      const missing = stringList(interactionRaw.missing_components, 10)
      if (missing.length > 0) {
        interaction.missing_components = missing
      }
      const nRateable = safeNumber(interactionRaw.n_rateable)
      if (nRateable !== null) {
        interaction.n_rateable = nRateable
      }
      const medianRate = decimalText(interactionRaw.median_rate)
      if (medianRate !== null) {
        interaction.median_rate = medianRate
      }
      const highThresholdRate = decimalText(interactionRaw.high_threshold_rate)
      if (highThresholdRate !== null) {
        interaction.high_threshold_rate = highThresholdRate
      }
      const reason = safeString(interactionRaw.reason, 120)
      if (reason) {
        interaction.reason = reason
      }
    }
    out.push({
      follower_band: followerBand,
      age_band: ageBand,
      n: safeNumber(group.n) ?? 0,
      n_authors: safeNumber(group.n_authors) ?? 0,
      median: {
        likes: decimalText(medianRaw.likes),
        comments: decimalText(medianRaw.comments),
        shares: decimalText(medianRaw.shares),
      },
      interaction,
      high_interaction_ids: stringList(group.high_interaction_ids, 50),
      notes: stringList(group.notes, 10),
    })
  }
  return out
}

/**
 * `coverage` 里的分页/去重/顺序提示 → 安全提示行（只认白名单键，未知键忽略）。
 */
export function coverageNotes(coverage: Record<string, unknown> | null | undefined): SafeNotice[] {
  const root = asRecord(coverage)
  if (!root) {
    return []
  }
  const notes: SafeNotice[] = []
  const page = safeNumber(root.page)
  if (page !== null && page >= 1) {
    notes.push({
      code: 'MARKET_COVERAGE_PAGE',
      label: `第 ${Math.floor(page)} 页`,
      detail: '仅代表已取回的分页结果，不代表全量；不提供跨页排名。',
    })
  }
  const dropped = safeNumber(root.duplicates_dropped)
  if (dropped !== null && dropped > 0) {
    notes.push({
      code: 'MARKET_COVERAGE_DUPLICATES',
      label: `已隐藏 ${Math.floor(dropped)} 条重复作品`,
      detail: '与已展示结果重复的作品不重复展示，也不重复计入结果。',
    })
  }
  if (root.total_known === false) {
    notes.push({
      code: 'MARKET_COVERAGE_TOTAL_UNKNOWN',
      label: '总量未知',
      detail: '数据来源不提供结果总量，无法判断是否已取全。',
    })
  }
  const providerOrder = safeString(root.provider_order, 40)
  if (providerOrder) {
    notes.push({
      code: 'MARKET_COVERAGE_ORDER',
      label: `来源顺序：${coverageOrderLabel(providerOrder)}`,
      detail: '按供应商返回顺序展示，不代表行业排名。',
    })
  }
  return notes
}
