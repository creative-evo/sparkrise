/**
 * `/brands` 增改链路（映射审计 ❌ → 修复后的回归）。
 *
 * 只测**做错代价大**的四件事，且全部经真实 `fetch` 拦截断言**发出去的请求**
 * （不重抄页面逻辑、不断言内部 ref）：
 *
 * 1. 新建品牌 = 两段写：先 `POST /asset/business-nodes`（`node_type_code=brand`），
 *    再用返回的 `node_id` 调 `POST /ai/brands` 写档案；**顺序不能反**。
 * 2. 第二段失败时必须明说「品牌节点已创建」并给重试入口——静默留下一个
 *    没有档案的节点，用户在列表里看不到它，会以为品牌建好了。
 * 3. 新建项目：空名前端拦住、一个请求都不发；有名时 body 带
 *    `parent_node_id`（后端参数名就是 `parent_node_id`，不是 `parent_id`）。
 * 4. 编辑项目：`PATCH` 只带后端接受的 `display_name`，且带 `If-Match` 行版本
 *    （后端 `if_match_revision` 缺头直接 428）。
 * 5. 「进入素材库 →」跳转必须带 `business_node_id`（`/assets` 用它做初始筛选）。
 */

import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'

import BrandsPage from '@/pages/brands/BrandsPage.vue'
import { useSessionStore } from '@/app/providers/session'
import type { BrandView, BusinessNodeView, LibraryView } from '@/shared/api/types'

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

const brand: BrandView = {
  brand_id: 'brand-1',
  slogan: '让好内容被看见',
  tone_tags: [],
  target_audience: null,
  banned_words_zh: [],
  banned_words_en: [],
  brand_colors: [],
  font_spec: null,
  logo_rules: {},
  auth_channels: [],
  industry: '美妆',
  revision: 2,
  tree_revision: null,
  created_at: '2026-12-01T00:00:00+00:00',
  updated_at: '2026-12-02T00:00:00+00:00',
}

const node = (over: Partial<BusinessNodeView>): BusinessNodeView => ({
  node_id: 'nod-x',
  library_id: 'library-1',
  parent_node_id: null,
  node_type_code: 'company',
  display_name: null,
  profile_kind: null,
  asset_count: 0,
  attributes: {},
  sort_order: 0,
  revision: 1,
  tree_revision: 7,
  ...over,
})

/** 库根节点：`parent_node_id IS NULL` 每库只有一个，新品牌节点必须挂它下面。 */
const rootNode = node({ node_id: 'nod-root', node_type_code: 'library_root', display_name: null })
/** 品牌下的项目：行 `revision=4` 用来断言 PATCH 的 `If-Match`。 */
const projectNode = node({
  node_id: 'nod-proj-1',
  parent_node_id: 'brand-1',
  node_type_code: 'project',
  display_name: '春季上新',
  revision: 4,
})

interface Call {
  method: string
  path: string
  query: Record<string, string>
  body: Record<string, unknown> | null
  headers: Record<string, string>
}

let calls: Call[] = []
/** 第二段（写档案）的响应码：用例按需改成失败。 */
let brandWriteStatus = 201

function stubApi(): void {
  vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
    const parsed = new URL(url, 'http://localhost')
    const method = init?.method ?? 'GET'
    const headers = (init?.headers ?? {}) as Record<string, string>
    const body =
      typeof init?.body === 'string' ? (JSON.parse(init.body) as Record<string, unknown>) : null
    const query: Record<string, string> = {}
    parsed.searchParams.forEach((value, key) => {
      query[key] = value
    })
    calls.push({ method, path: parsed.pathname, query, body, headers })

    // PATCH 要先于列表判断：它和列表同前缀
    if (method === 'PATCH' && parsed.pathname.startsWith('/api/v1/asset/business-nodes/')) {
      return jsonResponse(200, { ...projectNode, display_name: String(body?.display_name ?? '') })
    }
    if (parsed.pathname === '/api/v1/asset/business-nodes') {
      if (method === 'POST') {
        return jsonResponse(201, {
          ...rootNode,
          node_id: 'nod-new',
          parent_node_id: body?.parent_node_id ?? null,
          node_type_code: body?.node_type_code ?? 'brand',
          display_name: (body?.display_name as string | null) ?? null,
          revision: 1,
          // 建节点后树版本递增：档案 upsert 的 If-Match 用这个值
          tree_revision: 8,
        })
      }
      // `parent_node_id` 为空 = 列全库节点；给了就只列直接子节点
      const parent = parsed.searchParams.get('parent_node_id')
      // 未给父级 = 列全库节点：品牌卡片流靠「一次拉全 + 前端按 parent 分组」
      return jsonResponse(200, {
        items: parent === null ? [rootNode, projectNode] : [projectNode],
        next_cursor: null,
      })
    }
    if (parsed.pathname === '/api/v1/asset/business-context') {
      return jsonResponse(200, {
        library_id: 'library-1',
        node_id: parsed.searchParams.get('node_id') ?? 'brand-1',
        path_node_ids: [],
        tree_revision: 7,
      })
    }
    if (parsed.pathname === '/api/v1/ai/brands') {
      if (brandWriteStatus >= 400) {
        return jsonResponse(brandWriteStatus, {
          error: 'E0006',
          message: '保存品牌档案时出错了',
          trace_id: 'trace-upsert',
          data: {},
        })
      }
      return jsonResponse(201, { ...brand, brand_id: String(body?.brand_id ?? ''), tree_revision: 8 })
    }
    if (parsed.pathname === '/api/v1/asset/brands') {
      return jsonResponse(200, { items: [brand], next_cursor: null })
    }
    if (parsed.pathname.startsWith('/api/v1/asset/brands/')) {
      return jsonResponse(200, brand)
    }
    // 项目行的「N 素材 · N 分类」由前端现算（这里给空页：计数为 0，不是「—」）
    if (parsed.pathname === '/api/v1/asset/assets' || parsed.pathname === '/api/v1/asset/categories') {
      return jsonResponse(200, { items: [], next_cursor: null })
    }
    return jsonResponse(404, {
      error: 'E0004',
      message: '未预期的请求',
      trace_id: 'trace-unexpected',
      data: {},
    })
  })
}

async function mountPage(
  options: { libraryId?: string | null; workspaceId?: string | null } = {},
) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.tenantId = 'tenant-1'
  session.workspaceId = options.workspaceId ?? null
  session.libraryId = options.libraryId === undefined ? 'library-1' : options.libraryId
  // 页面的写按钮（新建/保存）都要求 brand_profile；写凭证在才算「可写」
  session.capabilities = ['brand_profile', 'asset_manage']
  session.csrfToken = 'csrf-test'

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/brands', component: BrandsPage },
      { path: '/assets', component: { template: '<div>assets</div>' } },
    ],
  })
  await router.push('/brands')
  await router.isReady()

  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  // 经 `<router-view>` 渲染：`onBeforeRouteLeave`（脏守卫）只在真实路由记录下生效
  const wrapper = mount(
    { template: '<router-view />' },
    { global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] } },
  )
  await flushPromises()
  return { wrapper, router, session }
}

function buttonByText(wrapper: ReturnType<typeof mount>, text: string) {
  return wrapper.findAll('button').find((btn) => btn.text() === text)
}

beforeEach(() => {
  calls = []
  brandWriteStatus = 201
  // jsdom 未实现 <dialog> 的 showModal/close；Dialog.vue 关闭与卸载都会用到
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

/** 品牌表单三个必填（原型 `renderBrandForm` 的 `*`）：只填名称发不出请求。 */
async function fillRequired(
  wrapper: ReturnType<typeof mount>,
  name: string,
): Promise<void> {
  await wrapper.find('#bfName').setValue(name)
  await wrapper.find('#bfTone').setValue('温柔、克制')
  await wrapper.find('#bfAudience').setValue('25-35 岁通勤女性')
}

describe('新建品牌：先建节点、再写档案', () => {
  it('两个请求按顺序发出，档案用的 brand_id 就是新节点的 node_id', async () => {
    stubApi()
    const { wrapper } = await mountPage()

    await buttonByText(wrapper, '+ 新建品牌')!.trigger('click')
    await flushPromises()
    await fillRequired(wrapper, '星野咖啡')
    await buttonByText(wrapper, '保存')!.trigger('click')
    await flushPromises()

    const nodePost = calls.findIndex(
      (call) => call.method === 'POST' && call.path === '/api/v1/asset/business-nodes',
    )
    const brandPost = calls.findIndex(
      (call) => call.method === 'POST' && call.path === '/api/v1/ai/brands',
    )
    expect(nodePost, '必须先 POST business-nodes').toBeGreaterThanOrEqual(0)
    expect(brandPost, '建节点后才写档案').toBeGreaterThan(nodePost)

    const nodeBody = calls[nodePost]!.body!
    expect(nodeBody.node_type_code).toBe('brand')
    expect(nodeBody.display_name).toBe('星野咖啡')
    // 父级是库根：parent 为空的节点每库只允许一个
    expect(nodeBody.parent_node_id).toBe('nod-root')
    // 后端 `ge=1` 必填，且必须等于当前库树版本（列表里带回来的 7）
    expect(nodeBody.expected_tree_revision).toBe(7)

    expect(calls[brandPost]!.body!.brand_id).toBe('nod-new')
    // 两段写都在同一库内进行
    expect(calls[nodePost]!.query.library_id).toBe('library-1')

    wrapper.unmount()
  })

  it('档案写失败时明确说「品牌节点已创建」并给重试入口', async () => {
    brandWriteStatus = 500
    stubApi()
    const { wrapper } = await mountPage()

    await buttonByText(wrapper, '+ 新建品牌')!.trigger('click')
    await flushPromises()
    await fillRequired(wrapper, '春野')
    await buttonByText(wrapper, '保存')!.trigger('click')
    await flushPromises()

    // 弹窗关掉，中间态改由页面级 banner 承载（关掉弹窗也不能丢这条消息）
    const text = wrapper.text()
    expect(text).toContain('品牌节点已创建')
    expect(text).toContain('春野')
    expect(text).toContain('可重试保存档案')
    // 重试按钮真的出现
    expect(buttonByText(wrapper, '重试保存档案')).toBeTruthy()

    // 重试成功后提示消失
    brandWriteStatus = 201
    await buttonByText(wrapper, '重试保存档案')!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain('品牌节点已创建')

    wrapper.unmount()
  })
})

describe('项目：品牌节点下的子节点', () => {
  async function openBrand() {
    stubApi()
    const { wrapper, router } = await mountPage()
    // 卡片流里项目行**常驻**（不再需要先「选中品牌」），直接按 `.bm-proj` 定位
    expect(wrapper.findAll('.bm-brand')).toHaveLength(1)
    return { wrapper, router }
  }

  /** 项目行内的某个动作（品牌头也有「编辑」，必须限定在 `.bm-proj` 内）。 */
  function projectButton(wrapper: ReturnType<typeof mount>, text: string) {
    const row = wrapper.findAll('.bm-proj')[0]!
    return row.findAll('button').find((btn) => btn.text() === text)
  }

  it('空名称被前端拦住，一个 POST 都不发', async () => {
    const { wrapper } = await openBrand()

    await buttonByText(wrapper, '+ 新建项目')!.trigger('click')
    await flushPromises()
    await wrapper.find('#project-name').setValue('   ')
    await buttonByText(wrapper, '创建项目')!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('请填写项目名称')
    expect(
      calls.filter(
        (call) => call.method === 'POST' && call.path === '/api/v1/asset/business-nodes',
      ),
    ).toHaveLength(0)

    wrapper.unmount()
  })

  it('有名时 POST 带 parent_node_id（品牌节点）与库树版本', async () => {
    const { wrapper } = await openBrand()

    await buttonByText(wrapper, '+ 新建项目')!.trigger('click')
    await flushPromises()
    await wrapper.find('#project-name').setValue('夏季大促')
    await buttonByText(wrapper, '创建项目')!.trigger('click')
    await flushPromises()

    const post = calls.find(
      (call) => call.method === 'POST' && call.path === '/api/v1/asset/business-nodes',
    )
    expect(post).toBeTruthy()
    expect(post!.body).toEqual({
      node_type_code: 'project',
      display_name: '夏季大促',
      parent_node_id: 'brand-1',
      expected_tree_revision: 7,
    })

    wrapper.unmount()
  })

  it('编辑只 PATCH display_name，且带 If-Match 行版本', async () => {
    const { wrapper } = await openBrand()
    // 项目列表来自 `parent_node_id=brand-1` 那一页
    expect(wrapper.text()).toContain('春季上新')

    await projectButton(wrapper, '编辑')!.trigger('click')
    await flushPromises()
    await wrapper.find('#project-name').setValue('春季上新（改）')
    await buttonByText(wrapper, '保存名称')!.trigger('click')
    await flushPromises()

    const patch = calls.find((call) => call.method === 'PATCH')
    expect(patch).toBeTruthy()
    expect(patch!.path).toBe('/api/v1/asset/business-nodes/nod-proj-1')
    // 结构字段（parent_node_id / node_type_code）后端 `extra="forbid"`，传了就 422
    expect(patch!.body).toEqual({ display_name: '春季上新（改）' })
    // 行版本，不是库树版本
    expect(patch!.headers['If-Match']).toBe('4')
    // 改名不该顺手改父级
    expect(patch!.body).not.toHaveProperty('parent_node_id')

    wrapper.unmount()
  })

  it('「进入素材库 →」跳 /assets 并带 business_node_id', async () => {
    const { wrapper, router } = await openBrand()

    // 主体按钮是一整块「名称 · 计数 · 进入素材库 →」（原型 .bm-enter）
    await wrapper.find('.bm-enter .sr-button').trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/assets')
    expect(router.currentRoute.value.query.business_node_id).toBe('nod-proj-1')

    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 没有素材库时：新建品牌自动准备素材库（用户口径：「点新建品牌直接能新增品牌」）
// ---------------------------------------------------------------------------

const library = (over: Partial<LibraryView> = {}): LibraryView => ({
  library_id: 'lib-a',
  library_name: '默认素材库',
  description: null,
  status: 'enabled',
  revision: 1,
  created_at: '2026-12-01T00:00:00+00:00',
  updated_at: '2026-12-01T00:00:00+00:00',
  ...over,
})

/** 建库响应自带的根节点与树版本（`AS-04` 同事务建根，前端直接拿来建品牌节点）。 */
const NEW_LIBRARY_ROOT_ID = 'nod-newroot'
const NEW_LIBRARY_TREE_REVISION = 5

/**
 * 无库场景的接口桩。`libraries` = `GET /asset/libraries` 现在能列到的可用库。
 *
 * `AC-05` 的响应必须把 `capabilities` 一起回（`session.applyContext` 会整体
 * 覆盖能力），否则一次切范围就会把 `brand_profile` 洗掉、页面翻成权限态。
 */
function stubNoLibraryApi(libraries: LibraryView[]): void {
  vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
    const parsed = new URL(url, 'http://localhost')
    const method = init?.method ?? 'GET'
    const headers = (init?.headers ?? {}) as Record<string, string>
    const body =
      typeof init?.body === 'string' ? (JSON.parse(init.body) as Record<string, unknown>) : null
    const query: Record<string, string> = {}
    parsed.searchParams.forEach((value, key) => {
      query[key] = value
    })
    calls.push({ method, path: parsed.pathname, query, body, headers })

    if (parsed.pathname === '/api/v1/account/context-selections') {
      const workspaceId = (body?.workspace_id as string | null) ?? null
      const libraryId = (body?.library_id as string | null) ?? null
      return jsonResponse(200, {
        tenant_id: 'tenant-1',
        tenant_name: '演示租户',
        workspace_id: workspaceId,
        workspace_name: workspaceId === null ? null : '默认工作空间',
        library_id: libraryId,
        capabilities: ['brand_profile', 'asset_manage'],
        permission_version: 1,
        credential_version: 0,
        available: {
          tenants: [{ tenant_id: 'tenant-1', name: '演示租户', status: 'active', revision: 1 }],
          workspaces: [
            { workspace_id: 'ws-1', name: '默认工作空间', status: 'active', revision: 1 },
          ],
        },
      })
    }
    if (parsed.pathname === '/api/v1/asset/libraries') {
      if (method === 'POST') {
        return jsonResponse(201, {
          ...library({
            library_id: 'lib-new',
            library_name: String(body?.library_name ?? ''),
          }),
          root_node_id: NEW_LIBRARY_ROOT_ID,
          tree_revision: NEW_LIBRARY_TREE_REVISION,
        })
      }
      return jsonResponse(200, { items: libraries, next_cursor: null })
    }
    if (parsed.pathname === '/api/v1/asset/business-nodes') {
      if (method === 'POST') {
        return jsonResponse(201, {
          ...rootNode,
          node_id: 'nod-new',
          library_id: query.library_id ?? 'library-1',
          parent_node_id: (body?.parent_node_id as string | null) ?? null,
          node_type_code: (body?.node_type_code as string) ?? 'brand',
          display_name: (body?.display_name as string | null) ?? null,
          revision: 1,
          tree_revision: NEW_LIBRARY_TREE_REVISION + 1,
        })
      }
      return jsonResponse(200, { items: [rootNode], next_cursor: null })
    }
    if (parsed.pathname === '/api/v1/ai/brands') {
      return jsonResponse(201, {
        ...brand,
        brand_id: String(body?.brand_id ?? ''),
        tree_revision: NEW_LIBRARY_TREE_REVISION + 2,
      })
    }
    if (parsed.pathname === '/api/v1/asset/brands') {
      return jsonResponse(200, { items: [], next_cursor: null })
    }
    if (parsed.pathname === '/api/v1/asset/categories') {
      return jsonResponse(200, { items: [], next_cursor: null })
    }
    return jsonResponse(404, {
      error: 'E0004',
      message: '未预期的请求',
      trace_id: 'trace-unexpected',
      data: {},
    })
  })
}

describe('没有素材库时：新建品牌自动准备素材库', () => {
  it('一个可用库都没有：建默认库 → 建品牌节点 → 写档案 → 把新库设成当前库', async () => {
    stubNoLibraryApi([])
    const { wrapper } = await mountPage({ libraryId: null, workspaceId: null })

    await buttonByText(wrapper, '+ 新建品牌')!.trigger('click')
    await flushPromises()
    await fillRequired(wrapper, '星野咖啡')
    await buttonByText(wrapper, '保存')!.trigger('click')
    await flushPromises()

    const libPost = calls.findIndex(
      (call) => call.method === 'POST' && call.path === '/api/v1/asset/libraries',
    )
    const nodePost = calls.findIndex(
      (call) => call.method === 'POST' && call.path === '/api/v1/asset/business-nodes',
    )
    const brandPost = calls.findIndex(
      (call) => call.method === 'POST' && call.path === '/api/v1/ai/brands',
    )
    expect(libPost, '没有库时先建一个默认素材库').toBeGreaterThanOrEqual(0)
    expect(nodePost).toBeGreaterThan(libPost)
    expect(brandPost).toBeGreaterThan(nodePost)

    // 库名与品牌名无关：库是多个品牌共用的容器，不能拿品牌名当库名
    expect(calls[libPost]!.body!.library_name).toBe('默认素材库')

    // 建节点用**建库响应**带回的根节点与树版本（会话里此时还没有库，没有页面缓存可用）
    const nodeBody = calls[nodePost]!.body!
    expect(nodeBody.node_type_code).toBe('brand')
    expect(nodeBody.display_name).toBe('星野咖啡')
    expect(nodeBody.parent_node_id).toBe(NEW_LIBRARY_ROOT_ID)
    expect(nodeBody.expected_tree_revision).toBe(NEW_LIBRARY_TREE_REVISION)
    expect(calls[nodePost]!.query.library_id).toBe('lib-new')

    // 档案也显式写到新库：此刻会话里的「当前库」还没切过去
    expect(calls[brandPost]!.query.library_id).toBe('lib-new')
    expect(calls[brandPost]!.body!.brand_id).toBe('nod-new')

    // 保存成功后把新库设为当前库，否则刷新一次又回到「没有库」
    const selections = calls.filter(
      (call) => call.method === 'POST' && call.path === '/api/v1/account/context-selections',
    )
    expect(selections.length).toBeGreaterThan(0)
    expect(selections[selections.length - 1]!.body!.library_id).toBe('lib-new')

    wrapper.unmount()
  })

  it('库里已有一个可用库（注册时建的）：复用它，绝不建第二个库', async () => {
    stubNoLibraryApi([library({ library_id: 'lib-a' })])
    const { wrapper, session } = await mountPage({ libraryId: null, workspaceId: 'ws-1' })

    await buttonByText(wrapper, '+ 新建品牌')!.trigger('click')
    await flushPromises()
    // 打开弹窗时就把唯一可用库选成当前库（用户不必自己去找）
    expect(session.libraryId).toBe('lib-a')

    await fillRequired(wrapper, '春野茶')
    await buttonByText(wrapper, '保存')!.trigger('click')
    await flushPromises()

    expect(
      calls.filter(
        (call) => call.method === 'POST' && call.path === '/api/v1/asset/libraries',
      ),
      '已有可用库时不该再建库（多个品牌在同一个库下）',
    ).toEqual([])

    const nodePost = calls.findIndex(
      (call) => call.method === 'POST' && call.path === '/api/v1/asset/business-nodes',
    )
    expect(nodePost).toBeGreaterThanOrEqual(0)
    // 复用库时坐标来自本页已拉到的业务树：库根 + 库级树版本
    expect(calls[nodePost]!.query.library_id).toBe('lib-a')
    expect(calls[nodePost]!.body!.parent_node_id).toBe('nod-root')
    expect(calls[nodePost]!.body!.expected_tree_revision).toBe(7)

    const brandPost = calls.findIndex(
      (call) => call.method === 'POST' && call.path === '/api/v1/ai/brands',
    )
    expect(calls[brandPost]!.query.library_id).toBe('lib-a')

    wrapper.unmount()
  })
})
