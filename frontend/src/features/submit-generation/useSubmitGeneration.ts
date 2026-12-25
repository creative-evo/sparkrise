/**
 * 提交流程的可组合状态机：报价 → 确认对话框 → 提交 → （超时）查单 → 受理。
 *
 * ## 幂等键为什么在「打开确认对话框」时生成
 *
 * 契约（`23` §5）：**一次业务意图一个键**，从用户点确认到「成功或明确失败」
 * 之间的所有重试都必须复用同一个键。如果等到「发请求时」才生成，每次重试
 * 就会换一个新键，后端会当成两次生成：两个任务、两次冻结点数。
 * 对话框是「这一次意图」的边界——打开时生成，成功后清除（见 `accept`）。
 *
 * ## 超时为什么不能换键盲重发
 *
 * 网络超时时请求**可能已经到达后端**并建出任务。此时换键重发 = 再建一个任务；
 * 同键重发也可能踩到「后端已经按这个键建过」。所以先 `GET /generation-tasks`
 * 查有没有刚落地的任务（`findTaskInWindow`）：查到就报告「已受理」，
 * 查不到才允许用户用**同一个键**重试。
 *
 * ## 键存在哪里
 *
 * 只在内存（这个 composable 的 ref）。`localStorage` 会被 XSS 读走，
 * 而且刷新后残留的键会让「上次那次意图」跨越会话，语义不清。
 */

import { computed, onScopeDispose, ref } from 'vue'

import { openRunStream, type RunStreamHandle } from '@/app/providers/sse'
import { toApiError } from '@/shared/api/errors'
import type { ApiError } from '@/shared/api/errors'
import { newIdempotencyKey } from '@/shared/api/idempotency'
import type {
  CreateGenerationTaskRequest,
  GenerationTaskAccepted,
  GenerationTaskSummary,
  PointsQuoteRequest,
  PointsQuoteView,
  RunSnapshot,
} from '@/shared/api/types'

import {
  classifyQuoteFailure,
  classifySubmitFailure,
  findTaskInWindow,
  isRetryableSubmitFailure,
  type QuoteFailure,
  type SubmitFailure,
} from './generationRules'
import { createGenerationTask, fetchRunSnapshot, listGenerationTasks, requestPointsQuote } from './api'

export type SubmitPhase = 'idle' | 'submitting' | 'reconciling' | 'unknown' | 'accepted' | 'failed'

export interface UseSubmitGenerationOptions {
  /** 用当前报价 + 当前表单构造 PR-01 请求体（页面持有表单真值）。 */
  buildRequest: (quote: PointsQuoteView) => CreateGenerationTaskRequest
}

export function useSubmitGeneration(options: UseSubmitGenerationOptions) {
  const quote = ref<PointsQuoteView | null>(null)
  const quotePending = ref(false)
  const quoteError = ref<ApiError | null>(null)

  const dialogOpen = ref(false)
  /** 幂等键：只在内存；对话框打开时生成，受理成功后清空。 */
  const idempotencyKey = ref<string | null>(null)

  const phase = ref<SubmitPhase>('idle')
  const accepted = ref<GenerationTaskAccepted | null>(null)
  const submitError = ref<ApiError | null>(null)
  /** 超时查单命中的任务（没有 `status_url`，只有列表投影字段）。 */
  const reconciledTask = ref<GenerationTaskSummary | null>(null)

  const quoteFailure = computed<QuoteFailure | null>(() =>
    quoteError.value ? classifyQuoteFailure(quoteError.value) : null,
  )
  const submitFailure = computed<SubmitFailure | null>(() =>
    submitError.value ? classifySubmitFailure(submitError.value) : null,
  )
  const busy = computed(() => phase.value === 'submitting' || phase.value === 'reconciling')
  const canRetry = computed(
    () => phase.value === 'unknown' || (phase.value === 'failed' && submitFailure.value !== null && isRetryableSubmitFailure(submitFailure.value)),
  )
  /** 结果待核对的意图不允许悄悄关掉：关掉后用户可能重开一个新键再提一次。 */
  const canClose = computed(() => !busy.value && phase.value !== 'unknown')

  // -------------------------------------------------------------------------
  // 报价
  // -------------------------------------------------------------------------

  async function requestQuote(body: PointsQuoteRequest): Promise<boolean> {
    if (quotePending.value) {
      return false
    }
    quotePending.value = true
    quoteError.value = null
    try {
      const result = await requestPointsQuote(body)
      quote.value = result
      // 关键：键在这里生成（见文件头注释），此后所有重试复用同一键
      idempotencyKey.value = newIdempotencyKey()
      accepted.value = null
      reconciledTask.value = null
      submitError.value = null
      phase.value = 'idle'
      dialogOpen.value = true
      return true
    } catch (cause) {
      const error = toApiError(cause)
      quoteError.value = error.kind === 'abort' ? null : error
      return false
    } finally {
      quotePending.value = false
    }
  }

  // -------------------------------------------------------------------------
  // 提交 / 超时查单
  // -------------------------------------------------------------------------

  async function submit(): Promise<void> {
    const currentQuote = quote.value
    const key = idempotencyKey.value
    if (!currentQuote || !key || busy.value) {
      return
    }

    phase.value = 'submitting'
    submitError.value = null
    reconciledTask.value = null
    const startedAt = Date.now()
    lastAttemptAt.value = startedAt

    try {
      const result = await createGenerationTask(options.buildRequest(currentQuote), key)
      accept(result)
    } catch (cause) {
      const error = toApiError(cause)
      if (error.kind === 'abort') {
        phase.value = 'idle'
        return
      }
      submitError.value = error
      if (classifySubmitFailure(error) === 'unknown_outcome') {
        phase.value = 'reconciling'
        const found = await reconcile(startedAt)
        if (found) {
          accepted.value = null
          reconciledTask.value = found
          phase.value = 'accepted'
          dialogOpen.value = false
          // 不在这里清键：结果只是「可能已受理」，用户仍可能需要核对
        } else {
          phase.value = 'unknown'
        }
        return
      }
      phase.value = 'failed'
    }
  }

  /** 页面注入当前 `content_id`：查单按它缩小范围，不看别的内容项。 */
  const currentContentId = ref('')
  function setContentId(contentId: string): void {
    currentContentId.value = contentId
  }

  async function reconcile(startedAtMs: number): Promise<GenerationTaskSummary | null> {
    if (!currentContentId.value) {
      return null
    }
    try {
      const page = await listGenerationTasks({ contentId: currentContentId.value })
      return findTaskInWindow(page.items, startedAtMs)
    } catch {
      // 查单本身失败不能当成「没建过」：保持 unknown 让用户决定
      return null
    }
  }

  function accept(result: GenerationTaskAccepted): void {
    accepted.value = result
    reconciledTask.value = null
    phase.value = 'accepted'
    dialogOpen.value = false
    // 成功即清除：这一次业务意图已经落地，下一次生成必须是新键
    idempotencyKey.value = null
    startStream(result.events_url, result.status_url)
  }

  /** 结果未知时再查一次（用户点「重新核对」）。 */
  async function recheck(): Promise<void> {
    if (phase.value !== 'unknown') {
      return
    }
    phase.value = 'reconciling'
    const found = await reconcile(lastAttemptAt.value)
    if (found) {
      reconciledTask.value = found
      phase.value = 'accepted'
      dialogOpen.value = false
      return
    }
    phase.value = 'unknown'
  }

  const lastAttemptAt = ref(Date.now())

  // -------------------------------------------------------------------------
  // run 观测轮询（`status_url` 由 202 响应给，前端不拼 `/runs/{id}`）
  // -------------------------------------------------------------------------

  const runSnapshot = ref<RunSnapshot | null>(null)
  const runError = ref<string | null>(null)
  let timer: ReturnType<typeof setInterval> | null = null
  let inflight: AbortController | null = null
  let stream: RunStreamHandle | null = null

  function stopPolling(): void {
    if (timer !== null) {
      clearInterval(timer)
      timer = null
    }
    inflight?.abort()
    inflight = null
  }

  function stopStream(): void {
    stream?.close()
    stream = null
  }

  function stopObserving(): void {
    stopStream()
    stopPolling()
  }

  function startPolling(statusUrl: string): void {
    stopPolling()
    void pollOnce(statusUrl)
    timer = setInterval(() => void pollOnce(statusUrl), 4000)
  }

  /** W5：优先用 run SSE（`events_url`）拿真实进度；SSE 不可用则回退轮询。 */
  function startStream(eventsUrl: string, statusUrl: string): void {
    stopObserving()
    let handle: RunStreamHandle | null = null
    let fellBack = false
    const fallback = (): void => {
      if (fellBack) return
      fellBack = true
      handle?.close()
      if (stream === handle) stream = null
      startPolling(statusUrl)
    }
    try {
      handle = openRunStream(eventsUrl, {
        getEpoch: () => (accepted.value?.task_id === undefined ? -1 : 1),
        onSnapshot: (snapshot) => {
          runSnapshot.value = snapshot as unknown as RunSnapshot
          runError.value = null
          if (snapshot.terminal) {
            handle?.close()
            if (stream === handle) stream = null
          }
        },
        onEvent: () => {
          runError.value = null
        },
        onConnection: (connection) => {
          // SSE 立刻断（网络/不支持）→ 回退 status_url 轮询（服务端快照仍是真值）
          if (connection.state === 'reconnecting') fallback()
        },
        onFatal: fallback,
      })
      stream = handle
    } catch {
      fallback()
    }
  }

  async function pollOnce(statusUrl: string): Promise<void> {
    if (inflight) {
      return
    }
    const controller = new AbortController()
    inflight = controller
    try {
      const snapshot = await fetchRunSnapshot(statusUrl, controller.signal)
      runSnapshot.value = snapshot
      runError.value = null
      if (snapshot.terminal) {
        stopPolling()
      }
    } catch (cause) {
      const error = toApiError(cause)
      if (error.kind !== 'abort') {
        // 轮询失败只提示、不把任务判为失败（服务端快照才是真值）
        runError.value = error.message
      }
    } finally {
      if (inflight === controller) {
        inflight = null
      }
    }
  }

  onScopeDispose(stopObserving)

  // -------------------------------------------------------------------------
  // 收尾
  // -------------------------------------------------------------------------

  function retry(): void {
    if (!canRetry.value || !idempotencyKey.value) {
      return
    }
    lastAttemptAt.value = Date.now()
    void submit()
  }

  function closeDialog(): boolean {
    if (!canClose.value) {
      return false
    }
    dialogOpen.value = false
    quote.value = null
    idempotencyKey.value = null
    submitError.value = null
    phase.value = 'idle'
    return true
  }

  /** 受理后再生成一次：清掉上一轮报价与结果，等页面重新报价。 */
  function reset(): void {
    stopObserving()
    quote.value = null
    idempotencyKey.value = null
    accepted.value = null
    reconciledTask.value = null
    submitError.value = null
    quoteError.value = null
    runSnapshot.value = null
    runError.value = null
    phase.value = 'idle'
  }

  return {
    quote,
    quotePending,
    quoteError,
    quoteFailure,
    dialogOpen,
    idempotencyKey,
    phase,
    accepted,
    reconciledTask,
    submitError,
    submitFailure,
    busy,
    canRetry,
    canClose,
    runSnapshot,
    runError,
    requestQuote,
    submit,
    retry,
    recheck,
    closeDialog,
    reset,
    setContentId,
  }
}
