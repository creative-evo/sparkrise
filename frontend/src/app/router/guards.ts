/**
 * 导航守卫（**体验层，不是鉴权层**）。
 *
 * 重要（写进代码而不是只写文档）：
 * 守卫只决定「这个界面要不要渲染」，**不能代替后端逐请求鉴权**。
 * 用户可以直接改前端代码/直接调 API；真正的范围、能力、realm 校验
 * 发生在每个请求上（`03` §1：每次核验成员/资源归属后生成可信用途上下文；
 * `23` §2：选择不是授权）。所以这里：
 * - 不看角色名，只看 `capabilities`（服务端核验值），且仅用于「藏入口」
 * - 缺能力时回主页并带提示，**不假装 403 页面就是权限结论**
 */

import type { Router } from 'vue-router'

import { useSessionStore } from '@/app/providers/session'
import { sanitizeReturnTo } from '@/shared/lib/validation'
import { PUBLIC_ROUTE_NAMES } from './routes'

/**
 * 登录后的默认落地页。
 *
 * 原型 `SparkRise(2).html:1038-1039`：`NAV.unshift({id:'brands'…})` 且
 * `state.view='brands'` —— 首屏是「品牌」，不是「首页」。所以没有
 * `returnTo` 时也不该回 `/home`。
 */
const LANDING_AFTER_LOGIN = '/brands'

/** 会话是否已恢复：已确定的直接返回，未确定的复用同一个在途请求。 */
function ensureSessionProbed(): Promise<boolean> {
  const session = useSessionStore()
  if (session.status === 'authenticated') {
    return Promise.resolve(true)
  }
  if (session.status === 'anonymous') {
    return Promise.resolve(false)
  }
  return session.loadSession().catch(() => false)
}

export function installGuards(router: Router): void {
  router.beforeEach(async (to) => {
    const session = useSessionStore()
    const isPublic =
      to.meta.public === true || PUBLIC_ROUTE_NAMES.includes(String(to.name ?? ''))

    if (isPublic) {
      // 已登录再访问 `/`（营销落地页）：直接进工作台首屏。
      // 原型 `SparkRise(2).html:1039` 的 `state.view='brands'` —— 登录后落地页是「品牌」。
      if (to.name === 'landing' && (await ensureSessionProbed())) {
        return { path: LANDING_AFTER_LOGIN, query: to.query }
      }
      // 已登录再访问 /login：回 returnTo（安全校验后）或品牌首屏
      if (to.name === 'login' && (await ensureSessionProbed())) {
        return sanitizeReturnTo(to.query.returnTo, LANDING_AFTER_LOGIN)
      }
      // 已登录再访问 /register：没必要再看注册表单，直接进工作台
      if (to.name === 'register' && (await ensureSessionProbed())) {
        return { path: LANDING_AFTER_LOGIN }
      }
      return true
    }

    const authenticated = await ensureSessionProbed()
    if (!authenticated) {
      return { path: '/login', query: { returnTo: to.fullPath } }
    }

    // 能力只用于隐藏/拦截入口，最终仍由后端判定
    const capability = to.meta.capability
    if (typeof capability === 'string' && !session.hasCapability(capability)) {
      return { name: 'home', query: { denied: capability } }
    }

    return true
  })

  router.afterEach((to) => {
    const title = typeof to.meta.title === 'string' ? to.meta.title : ''
    document.title = title ? `${title} · SparkRise` : 'SparkRise'
  })
}
