/**
 * 「发现爆款」抽屉的状态编排（W3 / C4）。
 *
 * 复用 `useMarketCapabilities('discovery')` 与 `useMarketQuery`（受理/轮询/幂等键/
 * 暂停确认/跨页累积只有那一套实现），这里只做三件页面层的事：
 *
 * 1. 草稿（筛选/排序）→ 校验 → 请求体 的纯派生；
 * 2. 确认卡开关：`submit()` 只做校验与打开确认卡，**只有** `confirmAndSubmit()`
 *    才真正发起 `IN-09`（`confirmed: true`）；
 * 3. 切范围（`context.epoch`）清掉草稿/选中/游标与在途请求。
 *
 * 三条绝不自作主张的事：不自动提交、不自动翻页（`loadMore()` 只能由按钮调用）、
 * 不自动续发（暂停 `awaiting_confirmation` 时由 `askContinue()` 弹确认卡，仍需用户确认）。
 */

import { computed, getCurrentScope, onScopeDispose, ref, watch } from 'vue'

import { useContextStore } from '@/app/providers/context'
import type {
  MarketContent,
  MarketEstimatedCost,
  MarketQueryAccepted,
  MarketQueryRequest,
  MarketQueryView,
  MarketSortKey,
} from '@/shared/api/types'

import {
  buildContinueRequest,
  buildMarketQueryRequest,
  capabilityBlockedReason,
  describeCostSummary,
  effectiveFilterNotice,
  effectiveFilters,
  effectiveSorts,
  emptyMarketFilterDraft,
  estimateCostLines,
  findPlatformCapability,
  isKnownMarketSort,
  isPastExpiry,
  marketErrorText,
  marketQuote,
  parseCoverageGroups,
  resolveSelectedPlatform,
  sortLabel,
  validateMarketFilterDraft,
  viewResultState,
  type CapabilitySnapshot,
  type EstimatedCostLines,
  type MarketFilterDraft,
  type MarketFilterErrors,
  type MarketFilterKey,
  type MarketGroupSummary,
} from './marketRules'
import { useMarketCapabilities } from './useMarketCapabilities'
import { useMarketQuery } from './useMarketQuery'

/** 确认卡当前在确认什么：一次新查询，或暂停后的续查（沿原会话）。 */
export type DiscoveryConfirmMode = 'new' | 'continue'

/** 试点期费用口径（客户点数恒为 0；供应商积分只记平台侧）。 */
export const DISCOVERY_PILOT_COST_NOTE = '试点期不扣客户点数（供应商积分另记）'

export interface UseMarketDiscoveryOptions {
  /** 轮询间隔（毫秒），原样传给 `useMarketQuery`。 */
  pollIntervalMs?: number
  /** 连续自动轮询上限，原样传给 `useMarketQuery`。 */
  maxPolls?: number
}

export function useMarketDiscovery(options: UseMarketDiscoveryOptions = {}) {
  const context = useContextStore()
  const capabilities = useMarketCapabilities('discovery')
  const query = useMarketQuery(options)

  const draft = ref<MarketFilterDraft>(emptyMarketFilterDraft())
  const platform = ref<string | null>(null)
  const selected = ref<MarketContent | null>(null)
  const detailOpen = ref(false)
  const confirmMode = ref<DiscoveryConfirmMode | null>(null)
  /** 字段级错误只在用户点过「查询」之后展示（刚打开抽屉不摆一屏红字）。 */
  const showErrors = ref(false)

  /**
   * 降级（403/超时）时 `capabilities.platforms` 已收敛为空：下游一律用这份快照，
   * 不拿旧能力当仍然有效。
   */
  const snapshot = computed<CapabilitySnapshot>(() => {
    const base = capabilities.snapshot.value
    const available = capabilities.available.value
    return {
      ...base,
      platforms: capabilities.platforms.value,
      available,
      reason: available ? null : (capabilities.unavailableReason.value ?? base.reason),
    }
  })

  const platforms = computed(() => snapshot.value.platforms)
  const selectedPlatform = computed(() => resolveSelectedPlatform(snapshot.value, platform.value))
  const platformCap = computed(() => findPlatformCapability(snapshot.value, selectedPlatform.value))
  const hasKeyword = computed(() => draft.value.keyword.trim().length > 0)
  /** 无关键词时走热门榜单：`effectiveSorts` 为空、粉丝/点赞/时长筛选被收起。 */
  const filters = computed<MarketFilterKey[]>(() =>
    effectiveFilters('content_search', hasKeyword.value, platformCap.value),
  )
  const sorts = computed<MarketSortKey[]>(() =>
    effectiveSorts('content_search', hasKeyword.value, platformCap.value),
  )
  const filterNotice = computed(() =>
    effectiveFilterNotice('content_search', hasKeyword.value, platformCap.value),
  )
  const validation = computed(() =>
    validateMarketFilterDraft(draft.value, {
      kind: 'content_search',
      filters: filters.value,
      sorts: sorts.value,
    }),
  )
  const errors = computed<MarketFilterErrors>(() =>
    showErrors.value ? validation.value.errors : {},
  )

  const capabilityPending = computed(() => capabilities.query.isPending.value)
  const capabilityUnavailable = computed(
    () => !capabilityPending.value && (capabilities.degraded.value || !capabilities.available.value),
  )
  const unavailableReason = computed(() => {
    if (capabilities.degraded.value) {
      return capabilities.unavailableReason.value || '市场能力加载未完成，暂不能发起新的市场查询'
    }
    return (
      capabilities.unavailableReason.value ?? snapshot.value.reason ?? '当前暂不能发起新的市场查询'
    )
  })
  const capabilityReason = computed<string | null>(() => {
    if (capabilityPending.value) {
      return '正在加载市场能力…'
    }
    if (capabilityUnavailable.value) {
      return unavailableReason.value
    }
    return capabilityBlockedReason(snapshot.value, selectedPlatform.value)
  })

  /** 未确认的请求（确认卡展示用）：`confirmed` 恒为 false，直到用户勾选并点确认。 */
  const request = computed<MarketQueryRequest>(() =>
    buildMarketQueryRequest({
      platform: selectedPlatform.value ?? '',
      purpose: 'discovery',
      kind: 'content_search',
      draft: draft.value,
      filters: filters.value,
      sorts: sorts.value,
      quote: marketQuote(),
      confirmed: false,
    }),
  )
  /** 确认卡是否在确认一次「新查询」（续查走 `confirmRequest` 的 session_acknowledge）。 */
  const confirmedQuote = computed(() => confirmMode.value === 'new')
  const confirmOpen = computed(() => confirmMode.value !== null)
  const confirmRequest = computed<MarketQueryRequest>(() =>
    confirmMode.value === 'continue' ? buildContinueRequest(request.value) : request.value,
  )
  const confirmSession = computed(() =>
    confirmMode.value === 'continue' ? (query.view.value?.session ?? null) : null,
  )
  const confirmBlockedReason = computed<string | null>(() => {
    const reason = capabilityReason.value
    if (reason) {
      return reason
    }
    if (query.submitting.value || query.polling.value) {
      return '市场查询进行中，请稍候'
    }
    if (confirmMode.value === 'new' && !validation.value.ok) {
      return Object.values(validation.value.errors)[0] ?? '查询条件不完整'
    }
    return null
  })
  const queryBlockReason = computed<string | null>(() => {
    const reason = capabilityReason.value
    if (reason) {
      return reason
    }
    if (query.submitting.value || query.polling.value) {
      return '市场查询进行中，请稍候'
    }
    return null
  })

  /**
   * 确认卡上的预计消耗：客户点数恒为 0（试点占位报价），供应商积分在受理回执
   * 之前未知（min/max 留空 → 文案写「未知」，绝不编造积分数）。
   */
  const confirmEstimatedCost = computed<MarketEstimatedCost>(() => ({
    min_credits: '',
    max_credits: '',
    unit: 'provider_credits',
    bill_to: 'platform',
  }))

  // ---- 结果派生 ----
  const view = computed<MarketQueryView | null>(() => query.view.value)
  const state = computed(() => viewResultState(query.view.value))
  const items = computed(() => query.accumulatedItems.value)
  const pagesLoaded = computed(() => query.pagesLoaded.value)
  const canLoadMore = computed(() => query.canLoadMore.value)
  const groups = computed<MarketGroupSummary[]>(() =>
    parseCoverageGroups(query.view.value?.coverage),
  )
  const expired = computed(() => isPastExpiry(query.view.value?.expires_at))
  const sampleBias = computed(() =>
    (query.view.value?.warnings ?? []).some((warning) => warning.code === 'MARKET_SAMPLE_BIAS'),
  )
  const providerOrderText = computed(() => {
    const raw = query.view.value?.coverage?.provider_order
    if (typeof raw === 'string' && raw && raw !== 'provider_default' && isKnownMarketSort(raw)) {
      return sortLabel(raw)
    }
    return '供应商默认'
  })
  const coverageDuplicateCount = computed(() => {
    const raw = query.view.value?.coverage?.duplicates_dropped
    return typeof raw === 'number' && Number.isFinite(raw) && raw > 0 ? Math.floor(raw) : 0
  })
  /**
   * 已隐藏的重复作品数：优先前端累积去重 `duplicateCount`（跨页），为 0 时回退后端
   * `coverage.duplicates_dropped`（其计数还可能含页内重复）；两者只是二选一，**不相加**。
   */
  const hiddenDuplicateCount = computed(() =>
    query.duplicateCount.value > 0 ? query.duplicateCount.value : coverageDuplicateCount.value,
  )
  const costLines = computed<EstimatedCostLines>(() =>
    estimateCostLines(query.accepted.value?.estimated_cost ?? null),
  )
  const costSummary = computed(() => describeCostSummary(query.view.value?.cost ?? null))

  // ---- 动作 ----
  function setPlatform(next: string | null): void {
    if (platform.value === next) {
      return
    }
    platform.value = next
    confirmMode.value = null
    selected.value = null
    detailOpen.value = false
    query.reset()
  }

  function setDraft(next: MarketFilterDraft): void {
    draft.value = next
  }

  function resetFilters(): void {
    draft.value = emptyMarketFilterDraft()
    confirmMode.value = null
  }

  /** 「查询」按钮：先校验草稿；通过后只打开确认卡，**不** POST。 */
  function submit(): boolean {
    showErrors.value = true
    if (capabilityReason.value) {
      return false
    }
    if (!validation.value.ok) {
      confirmMode.value = null
      return false
    }
    confirmMode.value = 'new'
    return true
  }

  /** 确认卡「确认」：只有这里才真正发起 `IN-09`（`confirmed: true`）。 */
  async function confirmAndSubmit(): Promise<MarketQueryAccepted | null> {
    const mode = confirmMode.value
    if (!mode) {
      return null
    }
    if (mode === 'continue') {
      confirmMode.value = null
      return query.submit({ ...buildContinueRequest(request.value), confirmed: true })
    }
    if (capabilityReason.value || !validation.value.ok) {
      return null
    }
    const body: MarketQueryRequest = { ...request.value, confirmed: true }
    // 先关确认卡：同一帧连点第二次拿不到 mode，不会二次 POST
    confirmMode.value = null
    return query.submit(body)
  }

  /** 暂停（awaiting_confirmation）时用户主动要求续查：先弹确认卡，不自动续发。 */
  function askContinue(): boolean {
    if (query.phase.value !== 'paused') {
      return false
    }
    showErrors.value = true
    if (capabilityReason.value || !validation.value.ok) {
      return false
    }
    confirmMode.value = 'continue'
    return true
  }

  function cancel(): void {
    confirmMode.value = null
  }

  function loadMore(): Promise<MarketQueryAccepted | null> {
    return query.loadMore()
  }

  function select(content: MarketContent): void {
    selected.value = content
    detailOpen.value = true
  }

  function closeDetail(): void {
    detailOpen.value = false
    selected.value = null
  }

  /**
   * 翻页游标失效（409 `CURSOR_EXPIRED`）：前端固定文案要求「从第一页重新查询」，
   * 不能对同一游标重试（重发只会再 409）。
   */
  const cursorExpired = computed(() => query.error.value?.reason === 'CURSOR_EXPIRED')
  const errorText = computed(() => {
    const err = query.error.value
    return err ? marketErrorText(err) : ''
  })
  /** 撤权/会话失效（403/401）与游标失效不提供「重试」：重发只会再次被拒。 */
  const errorRetryable = computed(() => {
    const err = query.error.value
    if (!err) {
      return false
    }
    if (err.reason === 'CURSOR_EXPIRED') {
      return false
    }
    return !(err.isForbidden || err.isUnauthenticated)
  })

  /** 失败后的显式重试：POST 失败复用原幂等键；轮询失败只做纯读 GET。 */
  function retryQuery(): Promise<MarketQueryAccepted | MarketQueryView | null> {
    if (query.queryId.value) {
      return query.refresh()
    }
    return query.retrySubmit()
  }

  function refreshCapabilities(): Promise<unknown> {
    return capabilities.refresh()
  }

  function resetAll(): void {
    draft.value = emptyMarketFilterDraft()
    platform.value = null
    selected.value = null
    detailOpen.value = false
    confirmMode.value = null
    showErrors.value = false
    query.reset()
  }

  // 改了条件就要重新点「查询」：已打开的新查询确认卡作废（防止确认 A 发 B）
  watch(
    draft,
    () => {
      if (confirmMode.value === 'new') {
        confirmMode.value = null
      }
    },
    { deep: true },
  )

  // 切范围：清游标/选中/草稿（`useMarketQuery` 自己也 watch epoch，这里再清本层状态）
  watch(
    () => context.epoch,
    () => {
      resetAll()
    },
  )

  if (getCurrentScope()) {
    onScopeDispose(() => {
      resetAll()
    })
  }

  return {
    capabilities,
    query,
    // state
    draft,
    platform,
    selected,
    detailOpen,
    confirmMode,
    showErrors,
    // derived：能力
    platforms,
    selectedPlatform,
    platformCap,
    capabilityPending,
    capabilityUnavailable,
    unavailableReason,
    capabilityReason,
    // derived：条件
    hasKeyword,
    filters,
    sorts,
    filterNotice,
    validation,
    errors,
    request,
    confirmedQuote,
    confirmOpen,
    confirmRequest,
    confirmSession,
    confirmBlockedReason,
    confirmEstimatedCost,
    queryBlockReason,
    // derived：结果
    view,
    state,
    items,
    pagesLoaded,
    canLoadMore,
    groups,
    expired,
    sampleBias,
    providerOrderText,
    hiddenDuplicateCount,
    costLines,
    costSummary,
    errorText,
    errorRetryable,
    cursorExpired,
    pilotCostNote: DISCOVERY_PILOT_COST_NOTE,
    // actions
    setPlatform,
    setDraft,
    resetFilters,
    submit,
    confirmAndSubmit,
    askContinue,
    cancel,
    loadMore,
    select,
    closeDetail,
    retryQuery,
    refreshCapabilities,
    resetAll,
  }
}
