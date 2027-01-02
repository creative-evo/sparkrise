/**
 * API 客户端：把「会话/CSRF/epoch/错误回调」通过**构造参数注入**进传输层。
 *
 * 为什么不在 transport.ts 里直接读 Pinia：
 * `23` §1 规定依赖只能自上向下（app → pages → features → entities → shared），
 * shared 不能反向 import app/Pinia/router。注入让我们既能守住依赖方向，
 * 又能在测试里塞假 token / 假 epoch。
 *
 * 这里集中做四件事（`03` §1 与 `23` §2）：
 * 1. 写请求带 `X-CSRF-Token`（值来自登录响应，**只存在内存**）
 * 2. 401 时通知上层清会话（不在客户端里跳路由——路由是 app 的职责）
 * 3. `context_epoch` 守卫：请求返回时若 epoch 已变，直接判为过期响应丢弃
 * 4. 写请求可带 `Idempotency-Key`（同一次业务意图复用同一个键）
 */

import { ApiError, toApiError } from './errors'
import { newIdempotencyKey } from './idempotency'
import { isPureReadRetryPath, sendReadWithRetry } from './readRetry'
import type { ReadRetryInfo } from './readRetry'
import { send, sendBlob } from './transport'
import type { HttpMethod, TransportRequest } from './transport'

export interface ApiClientDeps {
  /** 当前会话的 CSRF token（未登录返回 null）。 */
  getCsrfToken: () => string | null
  /** 当前上下文 epoch；用于丢弃切范围后回来的旧响应。 */
  getContextEpoch: () => number
  /** 收到 401（或信封 E0002）时回调，由 app 层清会话并跳登录。 */
  onUnauthenticated?: (error: ApiError) => void
  /** 统一错误观察点（埋点/日志/全局提示）。 */
  onError?: (error: ApiError) => void
  /**
   * 纯读重试观测点（可选）：只收到 `{path, attempt, delayMs, elapsedMs, reason}`，
   * 不含 query/body/Token/账号名；不注入时由 readRetry 打同结构安全日志。
   */
  onReadRetry?: (info: ReadRetryInfo) => void
}

export interface ApiRequestOptions {
  method?: HttpMethod
  query?: Record<string, unknown>
  body?: unknown
  headers?: Record<string, string>
  signal?: AbortSignal
  /**
   * 幂等：`true` 自动生成键；传字符串则用调用方给的键
   * （重试同一业务意图时必须复用原键，不能重新生成）。
   */
  idempotencyKey?: string | boolean
  /** 关掉 epoch 守卫（登录/登出这类与会话范围无关的请求）。 */
  skipEpochGuard?: boolean
  onResponseHeaders?: (headers: Headers) => void
}

const UNSAFE_METHODS: ReadonlySet<HttpMethod> = new Set<HttpMethod>([
  'POST',
  'PUT',
  'PATCH',
  'DELETE',
])

export interface ApiClient {
  request<T>(path: string, options?: ApiRequestOptions): Promise<T>
  get<T>(path: string, options?: Omit<ApiRequestOptions, 'method' | 'body'>): Promise<T>
  /** 二进制 GET（成片/关键帧/字幕下载）；错误仍是 `{error,message,trace_id,data}` 信封。 */
  getBlob(path: string, options?: Omit<ApiRequestOptions, 'method' | 'body'>): Promise<Blob>
  post<T>(path: string, body?: unknown, options?: Omit<ApiRequestOptions, 'method' | 'body'>): Promise<T>
  patch<T>(path: string, body?: unknown, options?: Omit<ApiRequestOptions, 'method' | 'body'>): Promise<T>
  delete<T>(path: string, options?: Omit<ApiRequestOptions, 'method' | 'body'>): Promise<T>
}

export function createApiClient(deps: ApiClientDeps): ApiClient {
  async function request<T>(path: string, options: ApiRequestOptions = {}): Promise<T> {
    const method = options.method ?? 'GET'
    const epochAtSend = deps.getContextEpoch()

    const headers: Record<string, string> = { ...options.headers }

    if (UNSAFE_METHODS.has(method)) {
      const token = deps.getCsrfToken()
      if (token && path !== '/api/v1/account/sessions') {
        // 后端读 `x-csrf-token`（app/middleware/csrf.py: CSRF_HEADER）
        headers['X-CSRF-Token'] = token
      }
      if (options.idempotencyKey) {
        headers['Idempotency-Key'] =
          options.idempotencyKey === true ? newIdempotencyKey() : options.idempotencyKey
      }
    }

    const transportRequest: TransportRequest = {
      method,
      path,
      query: options.query,
      body: options.body,
      headers,
      signal: options.signal,
    }

    let result: { status: number; headers: Headers; data: T }
    try {
      // 重试唯一入口：只有 GET 且命中纯读清单才走 readRetry；其余方法/路径一律单次发送。
      result =
        method === 'GET' && isPureReadRetryPath(path)
          ? await sendReadWithRetry<T>(transportRequest, {
              getContextEpoch: deps.getContextEpoch,
              onReadRetry: deps.onReadRetry,
            })
          : await send<T>(transportRequest)
    } catch (cause) {
      const error = toApiError(cause)
      if (error.isUnauthenticated) {
        deps.onUnauthenticated?.(error)
      }
      if (error.kind !== 'abort') {
        deps.onError?.(error)
      }
      throw error
    }

    /**
     * epoch 守卫：切换 library/tenant 后，旧请求可能晚于新请求返回。
     * 如果不在这里拦，页面会拿旧库的数据渲染到新库上——这正是 `23` §2
     * 要求「所有异步回调校验 epoch 和资源 ID」的直接原因。
     * 这里只丢弃「跨 epoch」的响应；同一 epoch 内的资源 ID 校验由调用方做。
     */
    if (!options.skipEpochGuard && deps.getContextEpoch() !== epochAtSend) {
      throw new ApiError({
        kind: 'abort',
        code: 'STALE_RESPONSE',
        message: '上下文已切换，已丢弃旧响应',
      })
    }

    options.onResponseHeaders?.(result.headers)
    return result.data
  }

  async function requestBlob(
    path: string,
    options: Omit<ApiRequestOptions, 'method' | 'body'> = {},
  ): Promise<Blob> {
    const epochAtSend = deps.getContextEpoch()
    let result: { status: number; headers: Headers; data: Blob }
    try {
      // 二进制下载不走纯读重试：文件大，失败由用户显式重试。
      result = await sendBlob({
        method: 'GET',
        path,
        query: options.query,
        headers: { ...options.headers },
        signal: options.signal,
      })
    } catch (cause) {
      const error = toApiError(cause)
      if (error.isUnauthenticated) {
        deps.onUnauthenticated?.(error)
      }
      if (error.kind !== 'abort') {
        deps.onError?.(error)
      }
      throw error
    }
    if (!options.skipEpochGuard && deps.getContextEpoch() !== epochAtSend) {
      throw new ApiError({
        kind: 'abort',
        code: 'STALE_RESPONSE',
        message: '上下文已切换，已丢弃旧响应',
      })
    }
    options.onResponseHeaders?.(result.headers)
    return result.data
  }

  return {
    request,
    get: (path, options) => request(path, { ...options, method: 'GET' }),
    getBlob: (path, options) => requestBlob(path, options),
    post: (path, body, options) => request(path, { ...options, method: 'POST', body }),
    patch: (path, body, options) => request(path, { ...options, method: 'PATCH', body }),
    delete: (path, options) => request(path, { ...options, method: 'DELETE' }),
  }
}
