/**
 * Router 实例：HTML5 History（`23` §3「首期唯一 createWebHistory」）。
 *
 * 刷新/分享/返回都靠服务端静态 fallback（Nginx 只对静态页面 fallback，
 * `23` §3），所以这里不做 hash 路由兜底。
 */

import { createRouter, createWebHistory } from 'vue-router'

import { installGuards } from './guards'
import { routes } from './routes'

export const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes,
  scrollBehavior(_to, _from, savedPosition) {
    return savedPosition ?? { top: 0 }
  },
})

installGuards(router)

export default router
