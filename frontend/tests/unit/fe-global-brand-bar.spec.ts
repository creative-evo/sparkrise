/**
 * 顶栏品牌条（原型 `renderGlobalbar`）+ 移除「切换范围」入口的回归守卫。
 *
 * 用户反馈原文：「右上角与原型一致，没有『切换范围』的说法」「导航栏显示当前
 * 选中品牌信息、项目（包括项目下的素材数量）」。
 *
 * 守四件事：
 * 1. 顶栏 = 当前品牌（首字方块 + 品牌名）› 项目名 · N 素材 + 品牌项目管理 + 退出，
 *    页面里**没有**「当前范围」「切换范围」这类文案；
 * 2. 素材数取自业务节点的 `asset_count`（未选项目 = 品牌子树，选项目 = 该项目），
 *    节点还没读到时**省略**这一段，不写假的 0；
 * 3. `library_id` 为空时优雅降级：不请求品牌 / 节点，显示「未选择素材库」+ 去素材库页；
 * 4. 范围面板仍在 DOM 里（`hidden`）——它承担「单候选自动选中」，
 *    这是按钮没了之后 `session.library_id` 仍能被填上的唯一机制。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'

import AppShell from '@/app/layouts/AppShell.vue'
import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { useBrandProjectStore } from '@/features/brand-context/store'

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

const BRANDS = [
  { brand_id: 'nod_bd_a', logo_rules: {}, slogan: null, revision: '1' },
  { brand_id: 'nod_bd_b', logo_rules: {}, slogan: null, revision: '1' },
]

const NODES = [
  {
    node_id: 'nod_root',
    parent_node_id: null,
    node_type_code: 'library_root',
    display_name: null,
    asset_count: 6,
    sort_order: 0,
  },
  {
    node_id: 'nod_bd_a',
    parent_node_id: 'nod_root',
    node_type_code: 'brand',
    display_name: 'ceshi',
    asset_count: 2,
    sort_order: 0,
  },
  {
    node_id: 'nod_bd_b',
    parent_node_id: 'nod_root',
    node_type_code: 'brand',
    display_name: 'verify2',
    asset_count: 0,
    sort_order: 1,
  },
  {
    node_id: 'nod_pa1',
    parent_node_id: 'nod_bd_a',
    node_type_code: 'project',
    display_name: '春季上新',
    asset_count: 1,
    sort_order: 0,
  },
  {
    node_id: 'nod_pa2',
    parent_node_id: 'nod_bd_a',
    node_type_code: 'project',
    display_name: '夏季上新',
    asset_count: 1,
    sort_order: 1,
  },
]

/** 记录请求过的 URL，用于断言「无库时一个业务请求都不发」。 */
let requested: string[] = []

function stubBackend(options: { brands?: unknown[]; nodes?: unknown[] } = {}): void {
  const brands = options.brands ?? BRANDS
  const nodes = options.nodes ?? NODES
  vi.stubGlobal('fetch', async (input: RequestInfo | URL) => {
    const url = String(input)
    requested.push(url)
    if (url.includes('/account/context/tenants')) {
      return jsonResponse(200, { items: [{ tenant_id: 'tenant-1', name: '租户一', role: 'owner' }] })
    }
    if (url.includes('/account/context/selection')) {
      return jsonResponse(200, {
        tenant_id: 'tenant-1',
        workspace_id: 'ws-1',
        library_id: 'lib-1',
        available: { tenants: [], workspaces: [] },
      })
    }
    if (url.includes('/asset/libraries')) {
      return jsonResponse(200, {
        items: [{ library_id: 'lib-1', library_name: '品牌库', status: 'enabled' }],
        next_cursor: null,
      })
    }
    if (url.includes('/asset/brands')) {
      return jsonResponse(200, { items: brands, next_cursor: null })
    }
    if (url.includes('/asset/business-nodes')) {
      return jsonResponse(200, { items: nodes, next_cursor: null })
    }
    return jsonResponse(200, { items: [], next_cursor: null })
  })
}

async function mountShell(authenticated = true, libraryId: string | null = 'lib-1') {
  const pinia = createPinia()
  setActivePinia(pinia)

  const session = useSessionStore()
  session.authenticated = authenticated
  session.status = authenticated ? 'authenticated' : 'anonymous'
  session.tenantId = authenticated ? 'tenant-1' : null
  session.tenantName = authenticated ? '租户一' : null
  session.workspaceId = authenticated ? 'ws-1' : null
  session.libraryId = authenticated ? libraryId : null
  session.displayName = authenticated ? '张三' : null
  session.capabilities = ['asset_manage', 'brand_profile']

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/assets', name: 'probe', component: { template: '<div>content</div>' }, meta: {} },
      { path: '/brands', name: 'brands', component: { template: '<div />' }, meta: {} },
      { path: '/libraries', name: 'libraries', component: { template: '<div />' }, meta: {} },
      ...['home', 'plan', 'generate', 'publish', 'data', 'agent'].map((name) => ({
        path: `/stub-${name}`,
        name,
        component: { template: '<div />' },
      })),
    ],
  })
  await router.push('/assets')
  await router.isReady()

  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  lastQueryClient = queryClient
  const wrapper = mount(AppShell, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  await flushPromises()
  return wrapper
}

/** 最近一次挂载用的 QueryClient（用来断言缓存 key 的形状）。 */
let lastQueryClient: QueryClient | null = null

beforeEach(() => {
  requested = []
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('顶栏品牌条：与原型 globalbar 一致', () => {
  it('显示当前品牌（含首字方块）与「全部项目 · 品牌素材数」，右侧是品牌项目管理 + 退出', async () => {
    stubBackend()
    const wrapper = await mountShell()

    const bar = wrapper.find('[data-testid="global-brand-bar"]')
    expect(bar.exists()).toBe(true)
    expect(wrapper.find('[data-testid="global-brand"]').text()).toContain('ceshi')
    // 首字方块（.sr-gb__sw）取品牌名首字
    expect(bar.find('.sr-gb__sw').text()).toBe('c')
    // 未选项目 → 全部项目，数量取品牌节点的 asset_count（= 该品牌子树）
    expect(wrapper.find('[data-testid="global-project"]').text()).toContain('全部项目 · 2 素材')

    const action = wrapper.findAll('a').find((link) => link.text() === '品牌项目管理')
    expect(action, '顶栏应有「品牌项目管理」入口').toBeTruthy()
    expect(action!.attributes('href')).toBe('/brands')
    expect(wrapper.findAll('button').some((button) => button.text() === '退出')).toBe(true)
    expect(wrapper.text()).toContain('张三')

    wrapper.unmount()
  })

  it('没有任何「当前范围 / 切换范围」入口（按钮与文案都下线）', async () => {
    stubBackend()
    const wrapper = await mountShell()

    const text = wrapper.text()
    expect(text).not.toContain('切换范围')
    expect(text).not.toContain('当前范围')
    expect(text).not.toContain('收起范围')

    wrapper.unmount()
  })

  it('选中具体项目 → 显示「项目名 · 该项目素材数」', async () => {
    stubBackend()
    const wrapper = await mountShell()

    const store = useBrandProjectStore()
    store.setSelectedProject('nod_pa1')
    await flushPromises()

    expect(wrapper.find('[data-testid="global-project"]').text()).toContain('春季上新 · 1 素材')

    wrapper.unmount()
  })

  it('库里没有品牌 → 「暂无品牌」，不显示不存在的项目段', async () => {
    stubBackend({ brands: [], nodes: [NODES[0]] })
    const wrapper = await mountShell()

    expect(wrapper.find('[data-testid="global-brand"]').text()).toContain('暂无品牌')
    expect(wrapper.find('[data-testid="global-project"]').exists()).toBe(false)

    wrapper.unmount()
  })

  it('节点还没读到时省略素材数（不写假的 0）', async () => {
    stubBackend({ nodes: [] })
    const wrapper = await mountShell()

    const project = wrapper.find('[data-testid="global-project"]')
    expect(project.exists()).toBe(true)
    expect(project.text()).toContain('全部项目')
    expect(project.text()).not.toContain('素材')

    wrapper.unmount()
  })
})

describe('没有素材库时优雅降级', () => {
  it('显示「未选择素材库」+ 去素材库页入口，且不发品牌 / 节点请求', async () => {
    stubBackend()
    const wrapper = await mountShell(true, null)

    expect(wrapper.find('[data-testid="global-brand"]').text()).toContain('未选择素材库')
    const link = wrapper.findAll('a').find((item) => item.text() === '去素材库页新建')
    expect(link, '应给去素材库页的入口').toBeTruthy()
    expect(link!.attributes('href')).toBe('/libraries')
    // 没有 library_id 就不该发这两个请求（后端会 400）
    expect(requested.some((url) => url.includes('/asset/brands'))).toBe(false)
    expect(requested.some((url) => url.includes('/asset/business-nodes'))).toBe(false)

    wrapper.unmount()
  })
})

describe('缓存 key 必须与 /assets 同槽（否则顶栏和页面各发一次、各说各的）', () => {
  it('brands / business-nodes 两条 query 的 key 末尾恰好是资源名 + libraryId，不多也不少', async () => {
    stubBackend()
    const wrapper = await mountShell()
    const context = useContextStore()

    const keys = (lastQueryClient?.getQueryCache().getAll() ?? []).map((query) =>
      JSON.stringify(query.queryKey),
    )
    // 与 AssetsPage.vue:398 / :505 那两条逐字一致
    const brandKey = JSON.stringify(scopedQueryKey(context.scopeKey, 'asset', 'brands', 'lib-1'))
    const nodeKey = JSON.stringify(
      scopedQueryKey(context.scopeKey, 'asset', 'business-nodes', 'lib-1'),
    )
    expect(keys).toContain(brandKey)
    expect(keys).toContain(nodeKey)
    // 反例守卫：`BrandsPage` 的 `'brands','list'` 是另一个槽，顶栏绝不能照抄它
    expect(keys).not.toContain(
      JSON.stringify(scopedQueryKey(context.scopeKey, 'asset', 'brands', 'list')),
    )

    wrapper.unmount()
  })
})

describe('范围面板仍在 DOM 里（只隐藏）', () => {
  it('面板挂在 hidden 容器内，自动选库的逻辑仍在', async () => {
    stubBackend()
    const wrapper = await mountShell(true, null)

    const host = wrapper.find('#sr-scope-panel')
    expect(host.exists()).toBe(true)
    expect(host.attributes('hidden')).toBeDefined()
    expect(wrapper.find('[data-testid="scope-panel"]').exists()).toBe(true)

    wrapper.unmount()
  })
})
