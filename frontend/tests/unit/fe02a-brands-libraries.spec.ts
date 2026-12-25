/**
 * FE-02A 契约级单测（品牌/素材库/业务树）。
 *
 * 只测三件**容易做错且后果重**的事（`23` §7 反对镜像测试）：
 * 1. 空列表 → 空态必须给下一步动作，而不是一片空白
 * 2. `next_cursor === null` → 不给「加载更多」；非 null 时把游标**原样**回传
 * 3. 脏表单在路由离开时触发统一确认（`context.confirmDiscard`）
 * 另附业务树装配的纯函数测试（孤儿子节点不丢、折叠隐藏子孙）。
 */

import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'

import BrandsPage from '@/pages/brands/BrandsPage.vue'
import LibrariesPage from '@/pages/libraries/LibrariesPage.vue'
import { buildTreeRows } from '@/features/manage-business-tree/tree'
import { useSessionStore } from '@/app/providers/session'
import { useContextStore } from '@/app/providers/context'
import type { BusinessNodeView, BrandView } from '@/shared/api/types'

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

const brand: BrandView = {
  brand_id: 'brand-1',
  slogan: '让好内容被看见',
  tone_tags: ['克制'],
  target_audience: null,
  banned_words_zh: [],
  banned_words_en: [],
  brand_colors: [],
  font_spec: null,
  logo_rules: {},
  auth_channels: [],
  industry: '美妆',
  revision: '3',
  tree_revision: null,
  created_at: '2026-12-01T00:00:00+00:00',
  updated_at: '2026-12-02T00:00:00+00:00',
}

/** 装配 Pinia + Router + Vue Query；会话置为「已核验 + 有写凭证」。
 *  页面经 `<router-view>` 渲染：`onBeforeRouteLeave` 只在真实路由记录下生效。 */
async function mountPage(
  component: unknown,
  options: { capabilities: string[]; path?: string } = { capabilities: [] },
) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.tenantId = 'tenant-1'
  session.libraryId = 'library-1'
  session.capabilities = options.capabilities
  // 写凭证存在，否则所有写按钮都会被禁用，空态引导按钮也点不动
  session.csrfToken = 'csrf-test'

  const path = options.path ?? '/'
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path, component: component as never },
      { path: '/home', component: { template: '<div>home</div>' } },
    ],
  })
  await router.push(path)
  await router.isReady()

  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  const wrapper = mount(
    { template: '<router-view />' },
    { global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] } },
  )
  return { wrapper, router, queryClient }
}

let urls: string[] = []

// jsdom 未实现 <dialog> 的方法；Dialog.vue 在卸载时会调 close()，这里补最小实现
beforeEach(() => {
  urls = []
  const proto = window.HTMLDialogElement?.prototype
  if (proto) {
    proto.showModal = function showModal(this: HTMLDialogElement) {
      this.setAttribute('open', '')
    }
    proto.close = function close(this: HTMLDialogElement) {
      this.removeAttribute('open')
    }
  }
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('品牌页：空态与游标分页', () => {
  it('items 为空时只做说明，不放重复按钮', async () => {
    vi.stubGlobal('fetch', async (url: string) => {
      urls.push(url)
      return jsonResponse(200, { items: [], next_cursor: null })
    })

    const { wrapper } = await mountPage(BrandsPage, { capabilities: ['brand_profile'] })
    await flushPromises()

    expect(wrapper.text()).toContain('这个库还没有品牌档案')
    expect(wrapper.text()).toContain('管理多个品牌与各品牌下的项目素材库，点击项目进入素材库管理。')
    // 空态不再放按钮：新建入口在页头（原型 pageHead），空库也没有可挂档案的候选节点
    expect(wrapper.text()).not.toContain('选择品牌节点并填档案')
    expect(wrapper.text()).not.toContain('去业务树建品牌节点')
    // 页头那个「+ 新建品牌」必须还在（唯一的生入口，去掉了就真的无路可走）
    expect(wrapper.find('.page-head').text()).toContain('+ 新建品牌')
    wrapper.unmount()
  })

  /**
   * 台账 `UE-verify-02`：品牌名不在档案表（`asset_brand_profile` 没有 name 列），
   * 只在业务节点的 `display_name` 上。列表曾经回落到裸 `brand_id`，新建的品牌
   * 就显示一串 `nod_xxx`，看着像「建坏了」。
   */
  it('品牌行显示品牌名（节点 display_name 优先），绝不显示裸 brand_id', async () => {
    const brandNode = {
      node_id: 'nod_abc123456789',
      library_id: 'library-1',
      parent_node_id: 'nod-root',
      node_type_code: 'brand',
      display_name: '星野咖啡',
      profile_kind: 'brand',
      attributes: {},
      sort_order: 0,
      revision: '1',
      tree_revision: '3',
    }
    vi.stubGlobal('fetch', async (url: string) => {
      urls.push(url)
      if (url.includes('/asset/business-nodes')) {
        return jsonResponse(200, { items: [brandNode], next_cursor: null })
      }
      return jsonResponse(200, {
        items: [{ ...brand, brand_id: 'nod_abc123456789', slogan: '口号文本' }],
        next_cursor: null,
      })
    })

    const withNodeName = await mountPage(BrandsPage, { capabilities: ['brand_profile'] })
    await flushPromises()
    const rowText = withNodeName.wrapper.find('.bm-brand .bm-head .meta b').text()
    expect(rowText).toContain('星野咖啡')
    expect(rowText).not.toContain('nod_abc')
    withNodeName.wrapper.unmount()

    // 节点表拿不到名字时：回落到「品牌 <短 id>」，仍不是裸 id
    vi.stubGlobal('fetch', async (url: string) => {
      urls.push(url)
      if (url.includes('/asset/business-nodes')) {
        return jsonResponse(200, { items: [], next_cursor: null })
      }
      return jsonResponse(200, {
        items: [{ ...brand, brand_id: 'nod_abc123456789', slogan: null, industry: null }],
        next_cursor: null,
      })
    })
    const noName = await mountPage(BrandsPage, { capabilities: ['brand_profile'] })
    await flushPromises()
    const fallbackText = noName.wrapper.find('.bm-brand .bm-head .meta b').text()
    expect(fallbackText).toContain('品牌 456789')
    expect(fallbackText).not.toContain('nod_abc123456789')
    noName.wrapper.unmount()
  })

  it('next_cursor 为 null 不显示「加载更多」，非 null 时原样回传游标', async () => {
    let nextCursor: string | null = null
    vi.stubGlobal('fetch', async (url: string) => {
      urls.push(url)
      return jsonResponse(200, { items: [brand], next_cursor: nextCursor })
    })

    const first = await mountPage(BrandsPage, { capabilities: ['brand_profile'] })
    await flushPromises()
    // 行的可见文案是品牌名（这里没有节点名，回落到口号），不是裸 `brand_id`
    expect(first.wrapper.text()).toContain('让好内容被看见')
    expect(first.wrapper.text()).not.toContain('加载更多')
    first.wrapper.unmount()

    // 第二页存在时：按钮出现，点击后请求带上原样游标（不是 offset/page）
    nextCursor = 'opaque-cursor-xyz'
    urls = []
    const second = await mountPage(BrandsPage, { capabilities: ['brand_profile'] })
    await flushPromises()
    const more = second.wrapper.findAll('button').find((btn) => btn.text() === '加载更多')
    expect(more, '有下一页时才应有「加载更多」').toBeTruthy()
    await more!.trigger('click')
    await flushPromises()
    expect(urls.some((url) => url.includes('cursor=opaque-cursor-xyz'))).toBe(true)
    expect(urls.some((url) => url.includes('offset='))).toBe(false)
    second.wrapper.unmount()
  })

  it('没有 brand_profile 能力时给权限态，而不是空列表', async () => {
    vi.stubGlobal('fetch', async (url: string) => {
      urls.push(url)
      return jsonResponse(200, { items: [], next_cursor: null })
    })

    const { wrapper } = await mountPage(BrandsPage, { capabilities: ['asset_manage'] })
    await flushPromises()

    expect(wrapper.text()).toContain('没有查看品牌档案的权限')
    expect(urls.length).toBe(0)
    wrapper.unmount()
  })
})

describe('素材库页：脏表单离开确认', () => {
  it('有草稿时路由离开要先确认；拒绝则留在原页', async () => {
    vi.stubGlobal('fetch', async (url: string) => {
      urls.push(url)
      return jsonResponse(200, { items: [], next_cursor: null })
    })

    const { wrapper, router } = await mountPage(LibrariesPage, {
      capabilities: ['asset_manage'],
      path: '/libraries',
    })
    await flushPromises()

    const confirmDiscard = vi.fn(() => false)
    const context = useContextStore()
    context.confirmDiscard = confirmDiscard

    // 真实输入事件产生脏草稿（建库表单在未打开的 dialog 里也渲染在 DOM 上）
    await wrapper.find('#library-name').setValue('测试库')
    await router.push('/home')
    await flushPromises()

    expect(confirmDiscard).toHaveBeenCalledTimes(1)
    expect(router.currentRoute.value.path).toBe('/libraries')

    // 用户确认丢弃后才允许离开
    confirmDiscard.mockReturnValue(true)
    await router.push('/home')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/home')
    wrapper.unmount()
  })
})

describe('业务树装配', () => {
  const node = (over: Partial<BusinessNodeView>): BusinessNodeView => ({
    node_id: 'n',
    library_id: 'library-1',
    parent_node_id: null,
    node_type_code: 'company',
    display_name: '公司',
    profile_kind: null,
    asset_count: 0,
    attributes: {},
    sort_order: 0,
    revision: '1',
    tree_revision: '7',
    ...over,
  })

  it('父节点缺失的节点当根显示，不整棵子树消失', () => {
    const rows = buildTreeRows([
      node({ node_id: 'root', node_type_code: 'library_root', display_name: null }),
      node({ node_id: 'child', parent_node_id: 'root', sort_order: 2 }),
      node({ node_id: 'child-first', parent_node_id: 'root', sort_order: 1 }),
      node({ node_id: 'orphan', parent_node_id: 'missing-parent' }),
    ])

    expect(rows.map((row) => row.node.node_id)).toEqual([
      'root',
      'child-first',
      'child',
      'orphan',
    ])
    expect(rows[1]?.depth).toBe(1)
    expect(rows[3]?.depth).toBe(0)
  })

  it('折叠父节点时隐藏其子孙，但保留父节点本身', () => {
    const nodes = [
      node({ node_id: 'root', display_name: null }),
      node({ node_id: 'a', parent_node_id: 'root' }),
      node({ node_id: 'a1', parent_node_id: 'a' }),
    ]

    const expanded = buildTreeRows(nodes)
    expect(expanded.map((row) => row.node.node_id)).toEqual(['root', 'a', 'a1'])

    const collapsed = buildTreeRows(nodes, new Set(['a']))
    expect(collapsed.map((row) => row.node.node_id)).toEqual(['root', 'a'])
  })
})
