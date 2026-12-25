/**
 * API 客户端装配点（**唯一请求出口** app 层）。
 *
 * 为什么分两层：
 * - `shared/api/transport.ts`：纯 fetch，不认识应用状态
 * - `shared/api/client.ts`：CSRF 头 / epoch 守卫 / 401 回调，靠**注入**拿状态
 * - 本文件：把注入项接到 Pinia（由 `app/bootstrap.ts` 显式 `configureApiClient`）
 *
 * 这样 shared 不会反向依赖 app（`23` §1 的依赖方向约束），也不会出现
 * `http.ts ↔ session.ts` 的循环 import。
 */

import { createApiClient } from '@/shared/api/client'
import type { ApiClient, ApiClientDeps } from '@/shared/api/client'

/** 默认注入：无会话、epoch 恒 0。真值由 bootstrap 覆盖。 */
let deps: ApiClientDeps = {
  getCsrfToken: () => null,
  getContextEpoch: () => 0,
}

export function configureApiClient(next: ApiClientDeps): void {
  deps = next
}

export const api: ApiClient = createApiClient({
  getCsrfToken: () => deps.getCsrfToken(),
  getContextEpoch: () => deps.getContextEpoch(),
  onUnauthenticated: (error) => deps.onUnauthenticated?.(error),
  onError: (error) => deps.onError?.(error),
  // 用 getter 透传而不是包成 `(info) => deps.onReadRetry?.(info)`：
  // 包成恒非空函数会让 readRetry 以为调用方接管了观测，从而吞掉默认的安全 warn。
  get onReadRetry() {
    return deps.onReadRetry
  },
})

/**
 * 后端接口路径常量（`03` §2）。集中在这里是为了「路径只有一份」，
 * 页面里不再手写字符串，改契约时只改一处。
 */
export const ENDPOINTS = {
  login: '/api/v1/account/auth/login',
  logout: '/api/v1/account/auth/logout',
  currentSession: '/api/v1/account/sessions/current',
  context: '/api/v1/account/context',
  contextSelections: '/api/v1/account/context-selections',
  tenants: '/api/v1/account/tenants',
} as const
