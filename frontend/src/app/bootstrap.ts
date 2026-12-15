/**
 * 应用启动装配（`app/bootstrap.ts`）。
 *
 * 这里只做三件事，按顺序且只有一次：
 * 1. 把 API 客户端需要的运行时依赖（CSRF 读取器、epoch 读取器、
 *    401 回调）接到 Pinia store 上 —— 依赖注入点，避免 shared↔app 循环
 * 2. 尝试恢复会话（刷新页面后靠 HttpOnly Cookie 恢复，不靠 localStorage）
 * 3. 注册全局错误上报（先只落到 console + 内存，后续接埋点）
 *
 * **不在这里做**：路由跳转决策（交给 guards）、页面数据预取
 * （交给各页面的 Vue Query）。
 */

import { useSessionStore } from '@/app/providers/session'
import { useContextStore } from '@/app/providers/context'
import { configureApiClient } from '@/app/providers/http'
import { ApiError } from '@/shared/api/errors'
import { router } from '@/app/router'

export interface BootstrapResult {
  authenticated: boolean
  /** 恢复会话失败的原因（网络/依赖不可用），null 表示正常 */
  error: ApiError | null
}

export async function bootstrap(): Promise<BootstrapResult> {
  const session = useSessionStore()
  const context = useContextStore()

  configureApiClient({
    getCsrfToken: () => session.csrfToken,
    getContextEpoch: () => context.epoch,
    onUnauthenticated: () => {
      session.reset()
      const current = router.currentRoute.value
      if (current.meta.public === true) {
        return
      }
      // 只回到登录页并保留安全 returnTo，**不自动重放**之前失败的写请求
      void router.replace({ path: '/login', query: { returnTo: current.fullPath } })
    },
    onError: (error) => {
      if (error.code === 'STALE_RESPONSE') {
        // 预期内的过期响应：静默丢弃，不打日志噪音
        return
      }
      const cause = error.cause instanceof Error ? `${error.cause.name}: ${error.cause.message}` : undefined
      console.warn('[api]', error.code, error.message, error.traceId, cause ?? '')
    },
  })

  try {
    const authenticated = await session.loadSession()
    return { authenticated, error: null }
  } catch (error) {
    // 公开页（落地/登录）必须能渲染，会话恢复失败不阻塞应用
    return { authenticated: false, error: error instanceof ApiError ? error : null }
  }
}
