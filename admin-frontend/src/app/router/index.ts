/**
 * Router 实例（HTML5 History，`23` §19.1 原文：首期只用 createWebHistory）。
 *
 * 刷新/深链靠 console 域的 Nginx 静态 fallback（只对静态页面 fallback，
 * 不吞 `/admin-api`），所以这里不做 hash 路由兜底。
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
