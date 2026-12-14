/**
 * console realm 专用 API 客户端。
 *
 * 与客户前端 `shared/api/client.ts` 的三处实质差异（**不是复制粘贴的偶然**）：
 *
 * 1. **基础路径 `/admin-api/v1`**：客户是 `/api/v1/{owner}`。管理端路径不带 owner，
 *    路径前缀是契约的一部分（`admin_routes.py`：`prefix="/admin-api/v1"`）。
 * 2. **CSRF 值来自 admin session**：客户域的 CSRF 中间件拿不到后台会话
 *    （`state.auth` 为空），所以后台写请求由 `require_admin_csrf` 单独校验，
 *    token 由 MG-02/MG-03 下发、存在 admin-session store 的内存 ref 里。
 *    **不写 localStorage/sessionStorage**：那是 XSS 的直接入口。
 * 3. **401 分流**：`AUTH_REALM_MISMATCH`（客户会话）与 `AUTH_SESSION_EXPIRED`
 *    （管理端掉线）要提示不同的话，参见 errors.ts。
 *
 * 这里没有「context epoch」：管理端没有租户/工作空间范围切换，
 * 复制一套 epoch 只会多一个永远为 0 的变量。
 */

import { ApiError, toApiError } from './errors'
import { newIdempotencyKey } from './idempotency'
import { send } from './transport'
import type { HttpMethod } from './transport'

/** console realm 的固定前缀（客户域是 `/api/v1/{owner}`，互不重叠）。 */
export const ADMIN_API_PREFIX = '/admin-api/v1'

export interface ApiClientDeps {
  /** 当前后台会话的 CSRF token（未登录/旧会话返回 null）。 */
  getCsrfToken: () => string | null
  /** 收到 401 时回调（由 app 层决定提示与跳转，shared 不认识 router）。 */
  onUnauthenticated?: (error: ApiError) => void
  /** 统一错误观察点（埋点/日志）。 */
  onError?: (error: ApiError) => void
}

export interface ApiRequestOptions {
  method?: HttpMethod
  query?: Record<string, unknown>
  body?: unknown
  headers?: Record<string, string>
  signal?: AbortSignal
  /** `true` 自动生成幂等键；传字符串则复用调用方的键（重试必须复用）。 */
  idempotencyKey?: string | boolean
}

/**
 * 需要双提交 CSRF 的方法：**DELETE + 所有 POST**（`admin_deps.py`：
 * `require_admin_csrf` 挂在注销与每个写动作上）。PUT/PATCH 一并纳入，
 * 将来新增端点不必再回来改这句话。
 */
const CSRF_METHODS: ReadonlySet<HttpMethod> = new Set<HttpMethod>([
  'POST',
  'PUT',
  'PATCH',
  'DELETE',
])

export interface ApiClient {
  request<T>(path: string, options?: ApiRequestOptions): Promise<T>
  get<T>(path: string, options?: Omit<ApiRequestOptions, 'method' | 'body'>): Promise<T>
  post<T>(path: string, body?: unknown, options?: Omit<ApiRequestOptions, 'method' | 'body'>): Promise<T>
  delete<T>(path: string, options?: Omit<ApiRequestOptions, 'method' | 'body'>): Promise<T>
}

export function createApiClient(deps: ApiClientDeps): ApiClient {
  async function request<T>(path: string, options: ApiRequestOptions = {}): Promise<T> {
    const method = options.method ?? 'GET'
    const headers: Record<string, string> = { ...options.headers }

    if (CSRF_METHODS.has(method)) {
      const token = deps.getCsrfToken()
      if (token) {
        headers['X-CSRF-Token'] = token
      }
      if (options.idempotencyKey) {
        headers['Idempotency-Key'] =
          options.idempotencyKey === true ? newIdempotencyKey() : options.idempotencyKey
      }
    }

    try {
      const result = await send<T>({
        method,
        // 只允许相对路径：防止把「已是绝对地址」的串拼成 `/admin-api/v1/http://...`
        path: `${ADMIN_API_PREFIX}${path}`,
        query: options.query,
        body: options.body,
        headers,
        signal: options.signal,
      })
      return result.data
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
  }

  return {
    request,
    get: (path, options) => request(path, { ...options, method: 'GET' }),
    post: (path, body, options) => request(path, { ...options, method: 'POST', body }),
    delete: (path, options) => request(path, { ...options, method: 'DELETE' }),
  }
}
