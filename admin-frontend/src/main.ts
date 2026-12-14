/**
 * 应用入口（管理端）。
 *
 * 装配顺序：Pinia → Vue Query → bootstrap（恢复后台会话）→ router → mount。
 * 先恢复会话再装 router，守卫第一次执行时 `status` 已确定，
 * 不会出现「刷新后被误判未登录踢回登录页」。
 */

import { createApp } from 'vue'
import { createPinia } from 'pinia'
import { VueQueryPlugin } from '@tanstack/vue-query'

import App from './App.vue'
import { bootstrapAdmin } from '@/app/bootstrap'
import { queryClient } from '@/app/providers/query'
import router from '@/app/router'

import './app/styles/base.css'
import './app/styles/components.css'

async function start() {
  const app = createApp(App)

  app.use(createPinia())
  app.use(VueQueryPlugin, { queryClient })

  await bootstrapAdmin()

  app.use(router)
  await router.isReady()
  app.mount('#app')
}

void start()
