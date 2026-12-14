/**
 * 应用入口。
 *
 * 装配顺序有意义：
 * 1. Pinia 先装 —— 之后 `bootstrap()` 里的 store 与注入回调才拿得到实例
 * 2. Vue Query 装上（服务端状态缓存）
 * 3. `bootstrap()` 恢复会话（HttpOnly Cookie，一次 AC-02 请求）
 * 4. 最后才 `app.use(router)` 并挂载 —— 守卫第一次执行时会话状态已确定，
 *    不会出现「刷新后被误判未登录踢回登录页」
 */

import { createApp } from 'vue'
import { createPinia } from 'pinia'
import { VueQueryPlugin } from '@tanstack/vue-query'

import App from './App.vue'
import { bootstrap } from '@/app/bootstrap'
import { queryClient } from '@/app/providers/query'
import router from '@/app/router'

import './app/styles/base.css'
import './app/styles/components.css'

async function start() {
  const app = createApp(App)

  app.use(createPinia())
  app.use(VueQueryPlugin, { queryClient })

  await bootstrap()

  app.use(router)
  await router.isReady()
  app.mount('#app')
}

void start()
