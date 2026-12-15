/**
 * 范围面板归属：**每个登录后业务页都要有面板，公开页一个都不能有**。
 *
 * 这条测试守的是一个已上线的死路缺陷：
 * 面板原先只挂在 `/home` 的 `WorkspaceShell` 里，其余 20+ 条业务路由都是
 * `AppShell` 的直接子路由。用户刷新 `/assets` 时，页面写着「请先在左上角的
 * 范围面板选择素材库」——而该页没有面板。选不了库 → 建不了库 → 永远选不了库。
 *
 * 修法把「面板」从**路由的职责**改成**登录后外壳的职责**（`AppShell` 对每个
 * `chrome !== false` 的页面渲染 `WorkspaceShell`）。所以这里测两件事：
 * 1. 路由表的不变量：`public` 的页面必须 `chrome === false`，业务页不得关 chrome
 *    ——否则「有没有面板」就会重新变成「记住给每条路由套壳」。
 * 2. 真实挂载 `AppShell`：带 chrome 的页面渲染出面板，`chrome: false` 的公开页
 *    与未登录状态都不渲染。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { VueQueryPlugin } from '@tanstack/vue-query'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { RouteRecordRaw } from 'vue-router'

import AppShell from '@/app/layouts/AppShell.vue'
import WorkspaceShell from '@/app/layouts/WorkspaceShell.vue'
import { routes } from '@/app/router/routes'
import { QueryClient } from '@tanstack/vue-query'
import { useSessionStore } from '@/app/providers/session'

/** 把嵌套路由摊平（只关心「用户直接访问的地址」这一层语义）。 */
function flatten(records: readonly RouteRecordRaw[], prefix = ''): Array<{
  path: string
  meta: Record<string, unknown>
  name?: string
  component?: unknown
}> {
  const out: Array<{
    path: string
    meta: Record<string, unknown>
    name?: string
    component?: unknown
  }> = []
  for (const record of records) {
    const path = record.path.startsWith('/')
      ? record.path
      : `${prefix}/${record.path}`.replace(/\/+/g, '/')
    out.push({
      path: path || '/',
      meta: (record.meta ?? {}) as Record<string, unknown>,
      name: record.name as string | undefined,
      component: record.component,
    })
    if (record.children) {
      const nextPrefix = record.path.startsWith('/') ? (record.path === '/' ? '' : record.path) : path
      out.push(...flatten(record.children, nextPrefix === '/' ? '' : nextPrefix))
    }
  }
  return out
}

describe('路由表不变量：面板跟着 chrome 走', () => {
  const all = flatten(routes)

  it('所有公共页都显式关掉 chrome（所以结构上不可能出现范围面板）', () => {
    const publics = all.filter((route) => route.meta.public === true)
    expect(publics.map((route) => route.name)).toEqual(
      expect.arrayContaining(['landing', 'login', 'invite', 'not-found']),
    )
    for (const route of publics) {
      expect(route.meta.chrome, `公共页 ${route.path} 必须 chrome:false`).toBe(false)
    }
  })

  it('每条业务页都没有关掉 chrome（关掉就等于又回到「有的页面没有面板」）', () => {
    const business = all.filter(
      (route) => route.meta.public !== true && route.path !== '/' && route.path !== '/:pathMatch(.*)*',
    )
    expect(business.length).toBeGreaterThanOrEqual(20)
    for (const route of business) {
      expect(route.meta.chrome, `业务页 ${route.path} 不应设置 chrome:false`).not.toBe(false)
    }
  })

  it('没有任何路由再用 WorkspaceShell 当父壳（面板归外壳，不归路由）', () => {
    // 旧结构是 `home` → WorkspaceShell → 子路由 ''；只给 /home 挂壳就是死路缺陷的根因
    const shellRoutes = all.filter((route) => route.component === WorkspaceShell)
    expect(shellRoutes.map((route) => route.path)).toEqual([])
    expect(all.find((route) => route.name === 'home')?.path).toBe('/home')
  })
})

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

/** 面板挂载会问 AC-06/AS-04：给一个「有租户有库」的良性桩。 */
function stubBackend(): void {
  vi.stubGlobal('fetch', async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url.includes('/tenants')) {
      return jsonResponse(200, {
        items: [{ tenant_id: 'tenant-1', name: '租户一', role: 'owner' }],
      })
    }
    if (url.includes('/libraries')) {
      // `listSelectableLibraries` 读的是 `Page{items,next_cursor}`，不是裸数组
      return jsonResponse(200, {
        items: [{ library_id: 'lib-1', library_name: '品牌库', status: 'enabled' }],
        next_cursor: null,
      })
    }
    if (url.includes('/context/selection')) {
      return jsonResponse(200, {
        tenant_id: 'tenant-1',
        workspace_id: 'ws-1',
        library_id: 'lib-1',
        available: { tenants: [], workspaces: [] },
      })
    }
    return jsonResponse(200, { items: [], next_cursor: null })
  })
}

async function mountShellAt(path: string, meta: Record<string, unknown>, authenticated: boolean) {
  const pinia = createPinia()
  setActivePinia(pinia)

  const session = useSessionStore()
  session.authenticated = authenticated
  session.status = authenticated ? 'authenticated' : 'anonymous'
  session.tenantId = authenticated ? 'tenant-1' : null
  session.tenantName = authenticated ? '租户一' : null
  session.workspaceId = authenticated ? 'ws-1' : null
  session.libraryId = authenticated ? 'lib-1' : null
  session.capabilities = ['asset_manage']

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path, name: 'probe', component: { template: '<div>content</div>' }, meta },
      // 顶栏导航按**名字**跳转（能力码过滤后只剩名字），桩路由补上这些名字，
      // 否则 RouterLink 解析失败会把壳的渲染打断——那是测试脚手架问题，不是产品问题。
      ...['home', 'assets', 'plan', 'generate', 'publish', 'data', 'agent'].map((name) => ({
        path: `/stub-${name}`,
        name,
        component: { template: '<div />' },
      })),
    ],
  })
  await router.push(path)
  await router.isReady()

  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  const wrapper = mount(AppShell, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  stubBackend()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('AppShell：范围面板出现在所有登录后页面', () => {
  it('/assets 这类业务页渲染出范围面板（三个槽位都在）', async () => {
    const wrapper = await mountShellAt('/assets', { title: '素材' }, true)
    expect(wrapper.find('[data-testid="scope-panel"]').exists()).toBe(true)
    // 面板对用户不可见（顶栏已无切换入口），但必须仍在 DOM 里：
    // 挂载即探测 + 单候选自动选中，是 `session.library_id` 被填上的唯一机制
    expect(wrapper.find('#sr-scope-panel').attributes('hidden')).toBeDefined()
    expect(wrapper.find('[data-testid="scope-slot-tenant"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="scope-slot-workspace"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="scope-slot-library"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('/plan、/libraries、/products、/data、/publish 同样有面板（同一壳，不是逐页特判）', async () => {
    for (const path of ['/plan', '/libraries', '/products', '/data', '/publish', '/brands']) {
      const wrapper = await mountShellAt(path, { title: 'x' }, true)
      expect(wrapper.find('[data-testid="scope-panel"]').exists(), `${path} 缺面板`).toBe(true)
      wrapper.unmount()
    }
  })

  it('/login 这类公开页没有面板', async () => {
    const wrapper = await mountShellAt('/login', { public: true, chrome: false }, false)
    expect(wrapper.find('[data-testid="scope-panel"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="scope-slot-library"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('/invite 公开页没有面板', async () => {
    const wrapper = await mountShellAt('/invite', { public: true, chrome: false }, false)
    expect(wrapper.find('[data-testid="scope-panel"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('未登录即使 meta 没标 chrome:false 也不出现面板（面板只在已登录外壳里）', async () => {
    const wrapper = await mountShellAt('/assets', { title: '素材' }, false)
    expect(wrapper.find('[data-testid="scope-panel"]').exists()).toBe(false)
    wrapper.unmount()
  })
})
