/**
 * 市场查询状态机（`IN-09` 受理 → `IN-10` 纯读轮询 → 终态 / 暂停确认）。
 *
 * ## 状态流转
 *
 * ```
 * idle ──submit()──▶ submitting ──202──▶ polling ──GET──▶ polling
 *   ▲                    │                  │                 ├─ succeeded/partial/failed/unknown/expired ─▶ done
 *   │                    └─失败(保留键)──▶ error               └─ awaiting_confirmation ─▶ paused（不自动续发）
 *   └──────────────── reset()（切范围/撤权/卸载）◀─────────────────────────┘
 * ```
 *
 * ## 五条不让步的规矩
 *
 * 1. **重连不重复 POST**：同一请求（规范签名相同）复用同一个幂等键；网络失败后
 *    只能显式 `retrySubmit()` / `refresh()`，composable 自己不重发 POST。
 * 2. **暂停不自动续发**：`awaiting_confirmation` 停止轮询、停在 `paused`；续查必须
 *    由用户显式确认（`buildContinueRequest` 带 `session_acknowledge=true` 再 `submit`）。
 * 3. **不自动翻页**：拿到 `next_cursor` 只保存；`loadMore()` 必须由按钮显式触发。
 * 4. **客户端 abort ≠ 服务端取消**：切范围/撤权/卸载只 abort 订阅并丢弃迟到响应
 *    （`generation` 纪元 + 请求 ID + 服务端 epoch 守卫 + `revision` 不回退四道闸）；
 *    已受理的查询仍在服务端继续，因此重新进入必须用同一查询 ID `resume()` 去 GET。
 * 5. **刷新可恢复**：传 `initialQueryId`（从地址栏/上层恢复出来的查询 ID）时直接
 *    走 GET 续查，**不重新 POST**；没有 ID 时停在 `idle`，不报错。
 */

import { computed, getCurrentScope, onScopeDispose, ref, watch } from 'vue'

import { useContextStore } from '@/app/providers/context'
import { useSessionStore } from '@/app/providers/session'
import { ApiError, toApiError } from '@/shared/api/errors'
import { newIdempotencyKey } from '@/shared/api/idempotency'
import { compareRevision } from '@/shared/api/revision'
import type {
  MarketContent,
  MarketQueryAccepted,
  MarketQueryRequest,
  MarketQueryView,
} from '@/shared/api/types'

import { createMarketQuery, getMarketQuery } from './api'
import {
  isAwaitingConfirmation,
  isKnownQueryStatus,
  isTerminalQueryStatus,
  marketErrorText,
  requestSignature,
  shouldStopPolling,
  warningNotices,
} from './marketRules'

export type MarketQueryPhase = 'idle' | 'submitting' | 'polling' | 'paused' | 'done' | 'error'

export interface UseMarketQueryOptions {
  /** 刷新恢复：已有查询 ID 时直接 GET 续查（不 POST）；空值停在 idle。 */
  initialQueryId?: string | null
  /** 轮询间隔（毫秒）。GET 是纯读，重复取不改服务端状态。 */
  pollIntervalMs?: number
  /** 连续自动轮询上限：到顶后停止自动轮询（`pollExhausted=true`），等用户显式刷新。 */
  maxPolls?: number
}

/** 未显式确认时界面展示的同一份意图（同一签名=同一幂等键）。 */
interface PendingIntent {
  signature: string
  key: string
  request: MarketQueryRequest
}

export const MARKET_DEFAULT_POLL_INTERVAL_MS = 2_000
export const MARKET_DEFAULT_MAX_POLLS = 10

export function useMarketQuery(options: UseMarketQueryOptions = {}) {
  const session = useSessionStore()
  const context = useContextStore()

  const pollIntervalMs = options.pollIntervalMs ?? MARKET_DEFAULT_POLL_INTERVAL_MS
  const maxPolls = options.maxPolls ?? MARKET_DEFAULT_MAX_POLLS

  /** 纪元：每次 reset/resume 递增；旧纪元的异步回调一律丢弃。 */
  const generation = ref(0)
  const phase = ref<MarketQueryPhase>('idle')
  const accepted = ref<MarketQueryAccepted | null>(null)
  const view = ref<MarketQueryView | null>(null)
  const error = ref<ApiError | null>(null)
  const queryId = ref<string | null>(null)
  const submitting = ref(false)
  const polling = ref(false)
  const pollsDone = ref(0)
  const pollExhausted = ref(false)
  const lastRequest = ref<MarketQueryRequest | null>(null)

  /** 跨页累积结果（按页顺序合并、按 `platform:content_id` 去重）；`items` 语义不变（仅当前页）。 */
  const accumulatedItems = ref<MarketContent[]>([])
  const duplicateCount = ref(0)
  const pagesLoaded = ref(0)
  const seenKeys = new Set<string>()
  /** 已合并过的 query_id：同一查询重复轮询/刷新不会把同一页重复计入累积。 */
  let accumulatedQueryId: string | null = null

  let controller: AbortController | null = null
  let timer: ReturnType<typeof setTimeout> | null = null
  let pendingIntent: PendingIntent | null = null

  /** 提交/查看所需角色能力（后端 IN-09 要求 data_view_export + plan_manage）。 */
  const canSubmit = computed(
    () =>
      session.authenticated &&
      session.hasCapability('data_view_export') &&
      session.hasCapability('plan_manage'),
  )

  const status = computed(() => view.value?.status ?? accepted.value?.status ?? null)
  const items = computed(() => view.value?.items ?? [])
  const nextCursor = computed(() => view.value?.next_cursor ?? null)
  const notices = computed(() => warningNotices(view.value?.warnings))
  const errorText = computed(() => (error.value ? marketErrorText(error.value) : ''))

  const canLoadMore = computed(() => {
    const current = view.value
    // 刷新恢复（resume）没有原始请求条件：即使有游标也不擅自翻页
    if (!current || !lastRequest.value || submitting.value || polling.value) {
      return false
    }
    if (phase.value === 'submitting' || phase.value === 'polling' || phase.value === 'paused') {
      return false
    }
    if (current.status !== 'succeeded' && current.status !== 'partial') {
      return false
    }
    return typeof current.next_cursor === 'string' && current.next_cursor.length > 0
  })

  function clearTimer(): void {
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
  }

  function abortInFlight(): void {
    clearTimer()
    if (controller) {
      const active = controller
      controller = null
      active.abort()
    }
    polling.value = false
    submitting.value = false
  }

  function clearAccumulated(): void {
    accumulatedItems.value = []
    seenKeys.clear()
    duplicateCount.value = 0
    pagesLoaded.value = 0
    accumulatedQueryId = null
  }

  /** 合并一页成功结果：已见过的键计入 duplicateCount，不重复入列表。 */
  function mergePage(next: MarketQueryView): void {
    if (accumulatedQueryId === next.query_id) {
      return
    }
    accumulatedQueryId = next.query_id
    pagesLoaded.value += 1
    for (const item of next.items ?? []) {
      const key = `${item.platform}:${item.content_id}`
      if (seenKeys.has(key)) {
        duplicateCount.value += 1
        continue
      }
      seenKeys.add(key)
      accumulatedItems.value.push(item)
    }
  }

  /** 清 RAM：切 scope / 撤权 / 卸载 / 手动重置。**不**调用任何服务端取消接口。 */
  function reset(): void {
    generation.value += 1
    abortInFlight()
    phase.value = 'idle'
    accepted.value = null
    view.value = null
    error.value = null
    queryId.value = null
    pollsDone.value = 0
    pollExhausted.value = false
    lastRequest.value = null
    pendingIntent = null
    clearAccumulated()
  }

  /**
   * 只接受不回退的 revision：迟到的旧版本响应不覆盖新状态。
   * 返回 false 表示响应已过期（调用方既不采用它的状态，也不据此停轮询）。
   *
   * 翻页时 `submit()` 会保留上一页的 `view` 以免闪烁：此时 `next.query_id` 与当前
   * 展示的 `view.query_id` 不同，不能拿上一页的 revision 拒绝新页（每页 revision 独立）。
   */
  function applyView(next: MarketQueryView): boolean {
    const current = view.value
    if (current && current.query_id === next.query_id) {
      try {
        if (compareRevision(next.revision, current.revision) < 0) {
          return false
        }
      } catch {
        // 非法 revision：不覆盖已有可信状态
        return false
      }
    }
    view.value = next
    if (next.status === 'succeeded' || next.status === 'partial') {
      mergePage(next)
    }
    return true
  }

  function phaseForStatus(value: string): MarketQueryPhase {
    if (isAwaitingConfirmation(value)) {
      return 'paused'
    }
    if (isTerminalQueryStatus(value) || !isKnownQueryStatus(value)) {
      return 'done'
    }
    return 'polling'
  }

  function schedulePoll(epochAtStart: number): void {
    if (epochAtStart !== generation.value) {
      return
    }
    clearTimer()
    timer = setTimeout(() => {
      timer = null
      void pollOnce(epochAtStart)
    }, pollIntervalMs)
  }

  async function pollOnce(epochAtStart: number): Promise<void> {
    if (epochAtStart !== generation.value) {
      return
    }
    const id = queryId.value
    if (!id) {
      return
    }
    if (pollsDone.value >= maxPolls) {
      pollExhausted.value = true
      polling.value = false
      if (phase.value === 'polling') {
        phase.value = 'done'
      }
      return
    }
    polling.value = true
    const local = new AbortController()
    controller = local
    try {
      const next = await getMarketQuery(id, local.signal)
      if (epochAtStart !== generation.value || queryId.value !== id) {
        return
      }
      if (controller === local) {
        controller = null
      }
      polling.value = false
      pollsDone.value += 1
      if (!applyView(next)) {
        // 过期响应（旧 revision）：不采用，继续按当前状态轮询
        schedulePoll(epochAtStart)
        return
      }
      error.value = null
      if (shouldStopPolling(next.status)) {
        phase.value = phaseForStatus(next.status)
        return
      }
      phase.value = 'polling'
      schedulePoll(epochAtStart)
    } catch (cause) {
      if (epochAtStart !== generation.value || queryId.value !== id) {
        return
      }
      if (controller === local) {
        controller = null
      }
      polling.value = false
      if (cause instanceof ApiError && cause.kind === 'abort') {
        // 自己 abort 或 epoch 守卫丢弃的旧响应：静默结束，不写错误
        return
      }
      const apiError = toApiError(cause)
      pollsDone.value += 1
      error.value = apiError
      if (apiError.isForbidden || apiError.isUnauthenticated) {
        // 撤权/会话失效：结果不再可信，清掉已展示数据（不留越权副本在界面上）
        view.value = null
        queryId.value = null
        clearAccumulated()
        phase.value = 'error'
        return
      }
      // 429 / 5xx / 网络预算耗尽：停止自动轮询，等用户显式 refresh()（绝不自动重发 POST）
      phase.value = 'error'
    }
  }

  /**
   * 发起一次市场查询（`IN-09`，202 只表示受理）。
   *
   * 同一请求签名复用同一个幂等键（重连不重复付费）；进行中的请求不会被二次触发。
   */
  async function submit(request: MarketQueryRequest): Promise<MarketQueryAccepted | null> {
    if (submitting.value || polling.value) {
      return null
    }
    const signature = requestSignature(request)
    if (!pendingIntent || pendingIntent.signature !== signature) {
      pendingIntent = { signature, key: newIdempotencyKey(), request }
    }
    const epochAtStart = generation.value
    abortInFlight()
    const local = new AbortController()
    controller = local
    submitting.value = true
    phase.value = 'submitting'
    error.value = null
    accepted.value = null
    if (request.cursor_ref) {
      // 翻页：保留当前页展示（避免闪烁），累积不清空；新页结果回来后由 applyView 合并
      accumulatedQueryId = null
    } else {
      // 非游标的新查询/续查：旧累积与旧展示全部清掉
      view.value = null
      clearAccumulated()
    }
    queryId.value = null
    pollsDone.value = 0
    pollExhausted.value = false
    lastRequest.value = request
    try {
      const receipt = await createMarketQuery(request, pendingIntent.key, local.signal)
      if (epochAtStart !== generation.value) {
        return null
      }
      if (controller === local) {
        controller = null
      }
      submitting.value = false
      accepted.value = receipt
      queryId.value = receipt.query_id
      phase.value = 'polling'
      schedulePoll(epochAtStart)
      return receipt
    } catch (cause) {
      if (epochAtStart !== generation.value) {
        return null
      }
      if (controller === local) {
        controller = null
      }
      submitting.value = false
      if (cause instanceof ApiError && cause.kind === 'abort') {
        // 客户端 abort（切范围/卸载）：不是服务端取消；状态由 reset 负责
        phase.value = 'idle'
        return null
      }
      // 幂等键留在 pendingIntent：重连重试必须复用同一键（不能换键）
      error.value = toApiError(cause)
      phase.value = 'error'
      return null
    }
  }

  /** 仅显式重试上一次失败的提交；**复用**原幂等键，不新生成。 */
  function retrySubmit(): Promise<MarketQueryAccepted | null> {
    if (!pendingIntent || submitting.value || polling.value) {
      return Promise.resolve(null)
    }
    return submit(pendingIntent.request)
  }

  /** 手动刷新当前查询（纯读 GET），用于轮询耗尽 / 网络失败 / 暂停后查看最新状态。 */
  function refresh(): Promise<MarketQueryView | null> {
    if (!queryId.value || submitting.value || polling.value) {
      return Promise.resolve(null)
    }
    clearTimer()
    pollExhausted.value = false
    pollsDone.value = 0
    const epochAtStart = generation.value
    return pollOnce(epochAtStart).then(() => view.value)
  }

  /**
   * 刷新恢复：用已有查询 ID 直接 GET 续查（**不重新 POST**）。
   * 空 ID 时什么也不做（首次进入没有资源 ID 不是错误）。
   */
  function resume(nextQueryId: string | null | undefined): void {
    const id = (nextQueryId ?? '').trim()
    if (!id) {
      return
    }
    generation.value += 1
    abortInFlight()
    accepted.value = null
    view.value = null
    error.value = null
    pollsDone.value = 0
    pollExhausted.value = false
    lastRequest.value = null
    pendingIntent = null
    clearAccumulated()
    queryId.value = id
    phase.value = 'polling'
    const epochAtStart = generation.value
    void pollOnce(epochAtStart)
  }

  /**
   * 显式翻下一页：沿用原请求条件 + 当前 `next_cursor`，`confirmed=true` 由按钮点击
   * 本身代表用户确认。**任何地方都不会自动调用它**。
   */
  function loadMore(): Promise<MarketQueryAccepted | null> {
    if (!canLoadMore.value) {
      return Promise.resolve(null)
    }
    const current = view.value
    const base = lastRequest.value
    const cursor = current?.next_cursor
    if (!base || !cursor) {
      return Promise.resolve(null)
    }
    // 新游标 = 新意图：签名不同 → 新幂等键
    return submit({ ...base, cursor_ref: cursor, session_acknowledge: false, confirmed: true })
  }

  // 切范围：旧范围的游标/结果/幂等键全部清掉（旧回调由 generation 丢弃）
  watch(
    () => context.epoch,
    () => {
      reset()
    },
  )
  // 换账号或失去查看能力（撤权）：同样清 RAM；仍保留能力时不打断在途查询
  watch(
    () => [session.accountId, session.hasCapability('data_view_export')] as const,
    (next, prev) => {
      if (!prev) {
        return
      }
      if (next[0] !== prev[0] || (prev[1] && !next[1])) {
        reset()
      }
    },
  )

  const initialId = options.initialQueryId?.trim()
  if (initialId) {
    resume(initialId)
  }

  if (getCurrentScope()) {
    onScopeDispose(() => {
      reset()
    })
  }

  return {
    // state
    phase,
    accepted,
    view,
    error,
    queryId,
    submitting,
    polling,
    pollsDone,
    pollExhausted,
    // derived
    status,
    items,
    accumulatedItems,
    duplicateCount,
    pagesLoaded,
    nextCursor,
    notices,
    errorText,
    canSubmit,
    canLoadMore,
    // actions
    submit,
    retrySubmit,
    refresh,
    resume,
    loadMore,
    reset,
  }
}
