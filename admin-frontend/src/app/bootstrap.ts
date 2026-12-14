/**
 * 管理端启动装配。
 *
 * 顺序有意义（与客户前端同构，但**只用 admin 的 store**）：
 * 1. 把 CSRF 读取器 / 401 回调接到 `admin-session` store（依赖注入点，
 *    避免 shared↔app 循环 import）；
 * 2. 尝试恢复会话（HttpOnly Cookie `__Host-sr_admin`，一次 MG-03 请求）；
 * 3. 再装 router 并挂载——守卫第一次执行时会话已确定，刷新不会被误踢。
 *
 * **不在这里做**：路由跳转之外的任何决策。跳转/落地交给 guards 与页面。
 */

import { useAdminSessionStore } from '@/app/providers/admin-session'
import { configureApiClient } from '@/app/providers/http'
import { ApiError } from '@/shared/api/errors'
import { router } from '@/app/router'

export interface AdminBootstrapResult {
  authenticated: boolean
  error: ApiError | null
}

export async function bootstrapAdmin(): Promise<AdminBootstrapResult> {
  const session = useAdminSessionStore()

  configureApiClient({
    getCsrfToken: () => session.csrfToken,
    onUnauthenticated: (error) => {
      session.handleUnauthenticated(error)
      const current = router.currentRoute.value
      if (current.meta.public === true) {
        // 登录页自己会展示 realm/过期原因，守卫不要再把人踢走
        return
      }
      // 只回登录页并保留安全 returnTo，**不自动重放**刚才失败的写请求
      void router.replace({ path: '/login', query: { returnTo: current.fullPath } })
    },
    onError: (error) => {
      if (error.kind === 'abort') {
        return
      }
      // 管理端日志只记码与追踪号，不记参数（参数里有租户/点数/退款信息）
      console.warn('[admin-api]', error.code, error.reason ?? '-', error.traceId)
    },
  })

  try {
    const authenticated = await session.loadSession()
    return { authenticated, error: null }
  } catch (error) {
    // 依赖不可用也必须能渲染登录页（它会显示「OIDC 未配置」或重试入口）
    return { authenticated: false, error: error instanceof ApiError ? error : null }
  }
}
