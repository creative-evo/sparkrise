/**
 * 导航守卫 —— **体验层，不是鉴权层**。
 *
 * 必须写进代码而不是只写文档：
 * 守卫只决定「这个界面要不要渲染」。用户可以直接改前端代码、直接调
 * `/admin-api/v1`。真正的 realm/岗位/对象级校验发生在**每个请求**上：
 * 后端 `current_operator` 每请求复核 operator 状态与 permission_version，
 * 写动作再过 `require_admin_csrf` / `check_mfa_fresh` / `check_not_self_approval`。
 * 所以这里：
 * - 不看角色名，只看服务端返回的 `capabilities`，且仅用于「藏入口」；
 * - 缺能力时回退到有权限的页面并带提示，**不假装前端 403 就是权限结论**。
 */

import type { Router } from 'vue-router'

import { useAdminSessionStore } from '@/app/providers/admin-session'
import { PUBLIC_ROUTE_NAMES } from './routes'

type SessionStore = ReturnType<typeof useAdminSessionStore>

/** 会话是否已恢复：已确定的直接用，未确定的复用同一个在途请求。 */
function ensureSessionProbed(): Promise<boolean> {
  const session = useAdminSessionStore()
  if (session.status === 'authenticated') {
    return Promise.resolve(true)
  }
  if (session.status === 'anonymous') {
    return Promise.resolve(false)
  }
  return session.loadSession().catch(() => false)
}

/** 只接受站内相对路径，挡掉 `//evil.com`、`https://…` 这类开放重定向。 */
export function sanitizeReturnTo(raw: unknown, fallback = '/tenants'): string {
  if (typeof raw !== 'string' || raw === '' || !raw.startsWith('/') || raw.startsWith('//')) {
    return fallback
  }
  return raw
}

/** 登录后落点：优先租户列表（运营第一件事），否则运维操作。 */
function defaultLanding(session: SessionStore): string {
  return session.hasCapability('tenant.read') ? '/tenants' : '/operations'
}

export function installGuards(router: Router): void {
  router.beforeEach(async (to) => {
    const session = useAdminSessionStore()
    const isPublic =
      to.meta.public === true || PUBLIC_ROUTE_NAMES.includes(String(to.name ?? ''))

    if (isPublic) {
      // 已登录再访问 /login：回安全 returnTo（或默认落点），不重复登录
      if (to.name === 'admin-login' && (await ensureSessionProbed())) {
        return sanitizeReturnTo(to.query.returnTo, defaultLanding(session))
      }
      return true
    }

    const authenticated = await ensureSessionProbed()
    if (!authenticated) {
      return { path: '/login', query: { returnTo: to.fullPath } }
    }

    // 能力只用于隐藏/拦截入口；最终仍由后端判定（403 由页面呈现）
    const capability = to.meta.capability
    if (typeof capability === 'string' && !session.hasCapability(capability)) {
      return { path: defaultLanding(session), query: { denied: capability } }
    }

    return true
  })

  router.afterEach((to) => {
    const title = typeof to.meta.title === 'string' ? to.meta.title : ''
    document.title = title ? `${title} · SparkRise 运营后台` : 'SparkRise 运营后台'
  })
}
