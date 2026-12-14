/**
 * FE-07A（二）：`/settings` 是**可深链的 overlay**，关闭要回**来源路径**。
 *
 * 错一次的实际后果：用户在脚本页打开设置看一眼会话到期，关掉后被弹回主页，
 * 正在编辑的内容上下文全丢（`23` §3 那句「关闭恢复来源路径」就是防这个）。
 * 同时钉住「`?from=` 不可被当成开放重定向」。
 */

import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { createMemoryHistory, createRouter } from 'vue-router'

import SettingsHostPage from '@/pages/settings/SettingsHostPage.vue'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

beforeAll(() => {
  // jsdom 对 <dialog> 的模态方法支持不稳定：补一个最小实现（open 属性即状态）
  const proto = window.HTMLDialogElement?.prototype
  if (proto && typeof proto.showModal !== 'function') {
    proto.showModal = function showModal(this: HTMLDialogElement) {
      this.setAttribute('open', '')
    }
  }
  if (proto && typeof proto.close !== 'function') {
    proto.close = function close(this: HTMLDialogElement) {
      this.removeAttribute('open')
    }
  }
})

function buildRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div>landing</div>' } },
      { path: '/home', component: { template: '<div>home</div>' } },
      { path: '/plan', component: { template: '<div>plan</div>' } },
      { path: '/settings', component: SettingsHostPage },
    ],
  })
}

async function mountSettings(fullPath: string) {
  const router = buildRouter()
  await router.push(fullPath)
  await router.isReady()
  const wrapper = mount(SettingsHostPage, {
    global: {
      plugins: [router, [VueQueryPlugin, { queryClient: new QueryClient({ defaultOptions: { queries: { retry: false } } }) }]],
    },
  })
  await flushPromises()
  return { wrapper, router }
}

function closeButton(wrapper: Awaited<ReturnType<typeof mountSettings>>['wrapper']) {
  const button = wrapper.findAll('button').find((item) => item.text() === '关闭')
  if (!button) {
    throw new Error('没有找到关闭按钮')
  }
  return button
}

beforeEach(() => {
  setActivePinia(createPinia())
})

describe('/settings：overlay 关闭回来源', () => {
  it('?from=/plan → 关闭后回到 /plan，而不是 /home', async () => {
    const { wrapper, router } = await mountSettings('/settings?from=/plan')
    expect(wrapper.text()).toContain('设置')

    await closeButton(wrapper).trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/plan')
  })

  it('?from= 是外站地址时按开放重定向处理，退回 /home', async () => {
    const { wrapper, router } = await mountSettings('/settings?from=https://evil.example/x')

    await closeButton(wrapper).trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/home')
  })

  it('没有 ?from=（深链直接打开）时兜底回 /home', async () => {
    const { wrapper, router } = await mountSettings('/settings')

    await closeButton(wrapper).trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/home')
  })

  it('不伪造设置项：没有偏好开关，只有账号信息与入口', async () => {
    const { wrapper } = await mountSettings('/settings?from=/plan')
    expect(wrapper.find('input[type="checkbox"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('后端暂未提供偏好设置接口')
  })
})
