/**
 * 纯读 GET 的**唯一**重试入口（`03` §19；本轮用户授权预算）。
 *
 * 为什么只留这一个入口：
 * - 旧实现里 `transport.ts` 对 GET 等 400ms 再取一次，Vue Query 又按 500/1000/2000 重试 3 次；
 *   两层相乘会把一次用户读放大成最多 8 次 fetch、总等待约 5.1s（64 §3 R3）。
 * - 现在 transport 任何方法都不重试、Vue Query `retry: 0` / mutation `retry: false`，
 *   只有这里的 `sendReadWithRetry` 决定「要不要再发一次」。
 *
 * 本轮预算（实现与测试同一份常量）：
 * - 最多 4 次发送（首次 + 3 次重试），等待固定 500 / 1000 / 2000ms；
 * - 从首次发送起总墙钟 ≤ 6000ms（含等待与在途）：下一次等待会超预算、已超预算或
 *   在途请求到总预算，立即 abort 在途并结束，不再发第 5 次；
 * - 写请求/非 GET 永不进入这里。
 */

import { ApiError, isRetryableReadError, toApiError } from './errors'
import { send } from './transport'
import type { TransportRequest, TransportResponse } from './transport'

/** 重试前等待序列：单次等待上限 2000ms，累计 3500ms。 */
export const READ_RETRY_BACKOFF_MS = [500, 1000, 2000] as const
export const READ_RETRY_MAX_SENDS = READ_RETRY_BACKOFF_MS.length + 1
export const READ_RETRY_TOTAL_BUDGET_MS = 6000

/**
 * 允许受控重试的只读资源族：以 `/` 结尾 = 前缀匹配，否则精确匹配。
 * 清单一经新增路径必须同步测试与合同说明（`03` §19）。
 */
export const PURE_READ_RETRY_PATHS = [
  '/api/v1/asset/',
  '/api/v1/plan/',
  '/api/v1/production/',
  '/api/v1/distribution/',
  '/api/v1/insight/',
  '/api/v1/viral/',
  '/api/v1/account/billing-records',
  '/api/v1/account/points-accounts',
  '/api/v1/account/business-policies',
  '/api/v1/account/notifications',
  '/api/v1/account/context',
  '/api/v1/account/session-context',
] as const

/**
 * 明确不重试的路径片段：白名单之外再兜一层，即使将来误把某个前缀登记进来，
 * 登录/会话/注册/邀请/公开/内部/回调也绝不自动重放。
 */
const EXCLUDED_RETRY_MARKERS = [
  '/auth/',
  '/sessions',
  '/registrations',
  '/invitation-claims',
  '/public/',
  '/internal/',
  '/callbacks/',
] as const

export function isPureReadRetryPath(path: string): boolean {
  if (EXCLUDED_RETRY_MARKERS.some((marker) => path.includes(marker))) {
    return false
  }
  return PURE_READ_RETRY_PATHS.some((entry) =>
    entry.endsWith('/') ? path.startsWith(entry) : path === entry,
  )
}

export type ReadRetryReason = 'network' | 'E0007'

/** 观测信息：只有 path 与重试计数；**不含** query 值、body、Token、账号名。 */
export interface ReadRetryInfo {
  path: string
  attempt: number
  delayMs: number
  elapsedMs: number
  reason: ReadRetryReason
}

export interface ReadRetryRuntime {
  getContextEpoch: () => number
  /** 仅观测，不参与重试决策；不传时打同结构安全 console.warn。 */
  onReadRetry?: ((info: ReadRetryInfo) => void) | undefined
  /** 可注入假时钟（测试）；默认 Date.now。 */
  now?: (() => number) | undefined
  /** 可注入假等待（测试）；默认 setTimeout 且可被 signal 取消。 */
  sleep?: ((ms: number, signal?: AbortSignal) => Promise<void>) | undefined
}

function abortError(): ApiError {
  return new ApiError({ kind: 'abort', message: '请求已取消' })
}

function defaultSleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(abortError())
      return
    }
    let timer: ReturnType<typeof setTimeout> | null = null
    const onAbort = (): void => {
      if (timer !== null) {
        clearTimeout(timer)
      }
      reject(abortError())
    }
    timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    signal?.addEventListener('abort', onAbort, { once: true })
  })
}

function notifyReadRetry(
  info: ReadRetryInfo,
  onReadRetry?: (info: ReadRetryInfo) => void,
): void {
  try {
    if (onReadRetry) {
      onReadRetry(info)
      return
    }
    // 没有回调时的默认安全日志：与 ReadRetryInfo 同结构，无敏感字段
    console.warn('[read-retry]', { ...info })
  } catch {
    // 观测失败不能改变重试决策（onReadRetry 仅观测）
  }
}

/** 把调用方 signal 接到本次在途请求的 controller 上；返回解绑函数。 */
function linkAbort(
  callerSignal: AbortSignal | undefined,
  controller: AbortController,
): () => void {
  if (!callerSignal) {
    return () => undefined
  }
  if (callerSignal.aborted) {
    controller.abort()
    return () => undefined
  }
  const onAbort = (): void => controller.abort()
  callerSignal.addEventListener('abort', onAbort, { once: true })
  return () => callerSignal.removeEventListener('abort', onAbort)
}

type AttemptOutcome<T> =
  | { ok: true; response: TransportResponse<T> }
  | { ok: false; error: ApiError; budgetExceeded: boolean }

/**
 * 发送一次：每次在途请求各自受「剩余总预算」计时器与调用方 signal 约束。
 * 到总预算就 abort 在途，不再依赖服务端 3s 超时兜底。
 */
async function sendAttempt<T>(
  request: TransportRequest,
  now: () => number,
  startedAt: number,
  callerSignal: AbortSignal | undefined,
): Promise<AttemptOutcome<T>> {
  const controller = new AbortController()
  const detach = linkAbort(callerSignal, controller)
  let budgetExceeded = false
  const remainingMs = Math.max(READ_RETRY_TOTAL_BUDGET_MS - (now() - startedAt), 0)
  const timer = setTimeout(() => {
    budgetExceeded = true
    controller.abort()
  }, remainingMs)
  try {
    const response = await send<T>({ ...request, signal: controller.signal })
    return { ok: true, response }
  } catch (cause) {
    const error = toApiError(cause)
    if (budgetExceeded) {
      // 在途超总预算：abort 已发出。若拿到的只是 AbortError，归一成 network 超时，
      // 避免 UI 把它显示成「用户取消」（调用方真正的取消在下面单独区分）。
      return {
        ok: false,
        budgetExceeded: true,
        error:
          error.kind === 'network'
            ? error
            : new ApiError({
                kind: 'network',
                message: '网络异常，请检查连接后重试',
                cause: error,
              }),
      }
    }
    return { ok: false, error, budgetExceeded: false }
  } finally {
    clearTimeout(timer)
    detach()
  }
}

export async function sendReadWithRetry<T>(
  request: TransportRequest,
  runtime: ReadRetryRuntime,
): Promise<TransportResponse<T>> {
  const now = runtime.now ?? (() => Date.now())
  const sleep = runtime.sleep ?? defaultSleep
  const signal = request.signal
  const epochAtSend = runtime.getContextEpoch()
  const startedAt = now()
  let lastError: ApiError | null = null

  for (let attempt = 1; attempt <= READ_RETRY_MAX_SENDS; attempt++) {
    if (lastError) {
      // 重试门禁：取消 / 切账号或库（epoch 变）/ 总预算
      if (signal?.aborted) {
        throw abortError()
      }
      if (runtime.getContextEpoch() !== epochAtSend) {
        throw lastError
      }
      const delayMs = READ_RETRY_BACKOFF_MS[attempt - 2] as number
      const elapsedMs = now() - startedAt
      // 下一次等待会超预算或当前已超预算：立即停止并抛出最后一次错误
      if (elapsedMs + delayMs > READ_RETRY_TOTAL_BUDGET_MS) {
        throw lastError
      }
      const info: ReadRetryInfo = {
        path: request.path,
        attempt: attempt - 1,
        delayMs,
        elapsedMs,
        reason: lastError.kind === 'network' ? 'network' : 'E0007',
      }
      notifyReadRetry(info, runtime.onReadRetry)
      try {
        await sleep(delayMs, signal)
      } catch {
        throw abortError()
      }
      // 等待期间可能已取消或切了范围：不再发下一次
      if (signal?.aborted) {
        throw abortError()
      }
      if (runtime.getContextEpoch() !== epochAtSend) {
        throw lastError
      }
    }

    const outcome = await sendAttempt<T>(request, now, startedAt, signal)
    if (outcome.ok) {
      return outcome.response
    }
    if (signal?.aborted) {
      throw abortError()
    }
    if (outcome.budgetExceeded) {
      // 在途触顶：有上一次业务失败就把它交回上层，否则抛超时 network error
      throw lastError ?? outcome.error
    }
    lastError = outcome.error
    if (!isRetryableReadError(lastError)) {
      throw lastError
    }
  }

  // 4 次发送全部失败：抛出最后一次错误（由 client 统一走 onError 一次）
  throw lastError ?? abortError()
}
