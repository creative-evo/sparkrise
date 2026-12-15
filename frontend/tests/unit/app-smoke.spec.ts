/**
 * 冒烟测试：真实装配 Pinia + Router + Vue Query 后挂载根组件，
 * 确认公开落地页能渲染出内容（不是空白），且未登录不会白屏。
 * 目的不是测样式，而是抓「装配顺序错了 / 依赖没注入」这类整页挂掉的问题。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { VueQueryPlugin } from '@tanstack/vue-query'
import { createMemoryHistory, createRouter } from 'vue-router'

import App from '@/App.vue'
import { queryClient } from '@/app/providers/query'
import { installGuards } from '@/app/router/guards'
import { routes } from '@/app/router/routes'

beforeEach(() => {
  vi.stubGlobal('fetch', async () =>
    new Response(
      JSON.stringify({ error: 'E0002', message: '请先登录', trace_id: 'trace-smoke' }),
      { status: 401, headers: { 'content-type': 'application/json' } },
    ),
  )
})

describe('应用装配', () => {
  it('落地页可渲染（公开路由不需要会话）', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const router = createRouter({ history: createMemoryHistory(), routes })
    installGuards(router)
    await router.push('/')
    await router.isReady()

    const wrapper = mount(App, {
      global: {
        plugins: [pinia, router, [VueQueryPlugin, { queryClient }]],
      },
    })

    // 未登录首页 = 工作台首页的公开形态：顶部有「登录」「注册」入口
    expect(wrapper.text()).toContain('SparkRise')
    expect(wrapper.find('[data-testid="home-visitor-login"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="home-visitor-register"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('未登录访问 /home 被送到登录页并渲染表单', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const router = createRouter({ history: createMemoryHistory(), routes })
    installGuards(router)
    await router.push('/home')

    const wrapper = mount(App, {
      global: {
        plugins: [pinia, router, [VueQueryPlugin, { queryClient }]],
      },
    })
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('登录 SparkRise')
    })
    expect(wrapper.find('#account-name').exists()).toBe(true)
    wrapper.unmount()
  })
})
