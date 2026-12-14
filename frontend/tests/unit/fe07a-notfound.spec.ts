/**
 * FE-07A（四）：404 兜底必须**可恢复且不静默跳首页**（`23` §2）。
 *
 * 自动 `replace('/')` 的代价：用户以为链接没问题、看的是「这个功能」，
 * 而且地址栏被改写后再也没法把坏链接复制给我们排查。所以这里断言两件事：
 * 页面显示**具体缺失的路径**、路由**仍停在原地址**。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { createMemoryHistory, createRouter } from 'vue-router'

import { routes } from '@/app/router/routes'
import NotFoundPage from '@/pages/public/NotFoundPage.vue'

function buildRouter() {
  const router = createRouter({ history: createMemoryHistory(), routes })
  return router
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.stubGlobal(
    'fetch',
    async () =>
      new Response(JSON.stringify({ error: 'E0002', message: '请先登录', trace_id: 'tr' }), {
        status: 401,
        headers: { 'content-type': 'application/json' },
      }),
  )
})

describe('404 兜底', () => {
  it('路由表把未知路径交给 404 页（不再是「未实现」占位）', async () => {
    const router = buildRouter()
    await router.push('/no/such/page')
    const matched = router.currentRoute.value.matched.at(-1)
    // `await router.push()` 会**解析**懒加载组件，`components.default` 此时已是
    // 组件对象而非 `() => import()` 函数——断言它是函数会在解析完成后必然失败。
    // 真正要保证的是「不是 _NotReady 占位」，所以按组件名断言。
    const comp = matched?.components?.default as { name?: string } | undefined
    expect(comp).toBeTruthy()
    expect(comp?.name).not.toBe('_NotReady')
    expect(router.currentRoute.value.name).toBe('not-found')
    expect(router.currentRoute.value.meta.title).toBe('页面不存在')
  })

  it('显示缺失路径 + 回首页按钮，且不自动跳转', async () => {
    const router = buildRouter()
    await router.push('/no/such/page')
    await router.isReady()

    const wrapper = mount(NotFoundPage, {
      global: {
        plugins: [
          router,
          [VueQueryPlugin, { queryClient: new QueryClient() }],
        ],
      },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('页面不存在')
    expect(wrapper.text()).toContain('/no/such/page')
    expect(wrapper.text()).toContain('回首页')
    // 「不静默跳首页」：渲染完仍在原地址
    expect(router.currentRoute.value.fullPath).toBe('/no/such/page')

    const home = wrapper.findAll('button').find((item) => item.text() === '回首页')
    await home?.trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/')
    wrapper.unmount()
  })
})
