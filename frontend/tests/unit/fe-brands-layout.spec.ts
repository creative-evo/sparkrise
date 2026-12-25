/**
 * `/brands` **骨架**回归（原型 `SparkRise(2).html:1134-1159`）。
 *
 * 这一页的功能测试在 `fe-brands-crud` / `fe02a-brands-libraries`，这里只管
 * 「用户一眼看到的结构」：纵向品牌卡（`.bm-brand`）→ 卡内项目行（`.bm-proj`）。
 * 骨架错了功能再对也是错的（用户原话：「和原先完全不一样」）。
 *
 * 另外锁两件事：
 * 1. 项目行的「N 素材」**读节点自带的 `asset_count`**（后端 `AS-32/33` 返回，
 *    子树口径，与 `/assets?business_node_id=` 的条数一致），前端不再自己拉
 *    200 条素材按节点分组——那套口径既和后端子树口径打架、超过 200 条还会偏小。
 *    「N 分类」仍由前端现算（后端没有分类子树计数），只数根层（省略
 *    `parent_id` = 只返根层），所以文案是「分类」不是「标签」。
 * 2. 「编辑」只改本页选中态 + 打开表单，不发任何写请求（没有全局品牌上下文）。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'

import BrandsPage from '@/pages/brands/BrandsPage.vue'
import { useSessionStore } from '@/app/providers/session'
import type { BrandView, BusinessNodeView } from '@/shared/api/types'

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

const brand = (over: Partial<BrandView>): BrandView => ({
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
  revision: '1',
  tree_revision: null,
  created_at: '2026-12-01T00:00:00+00:00',
  updated_at: '2026-12-02T00:00:00+00:00',
  ...over,
})

const node = (over: Partial<BusinessNodeView>): BusinessNodeView => ({
  node_id: 'nod-x',
  library_id: 'library-1',
  parent_node_id: null,
  node_type_code: 'brand',
  display_name: null,
  profile_kind: null,
  asset_count: 0,
  attributes: {},
  sort_order: 0,
  revision: '1',
  tree_revision: '9',
  ...over,
})

const nodes: BusinessNodeView[] = [
  node({ node_id: 'nod-root', node_type_code: 'library_root', display_name: null }),
  // 品牌节点自己通常不挂素材，但 asset_count 是**子树**口径，所以 brand 能看到汇总
  node({ node_id: 'brand-1', parent_node_id: 'nod-root', display_name: '星野咖啡', asset_count: 2 }),
  node({ node_id: 'brand-2', parent_node_id: 'nod-root', display_name: '春野茶', asset_count: 1 }),
  node({
    node_id: 'nod-p1',
    parent_node_id: 'brand-1',
    node_type_code: 'project',
    display_name: '春季上新',
    asset_count: 2,
  }),
  node({
    node_id: 'nod-p2',
    parent_node_id: 'brand-2',
    node_type_code: 'project',
    display_name: '夏季上新',
    asset_count: 1,
  }),
]

const category = (nodeId: string) => ({ category_id: `c-${nodeId}-${Math.random()}`, business_node_id: nodeId })

interface Call {
  method: string
  path: string
  query: Record<string, string>
}

let calls: Call[] = []

function stubApi(): void {
  vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
    const parsed = new URL(url, 'http://localhost')
    const method = init?.method ?? 'GET'
    const query: Record<string, string> = {}
    parsed.searchParams.forEach((value, key) => {
      query[key] = value
    })
    calls.push({ method, path: parsed.pathname, query })
    switch (parsed.pathname) {
      case '/api/v1/asset/brands':
        return jsonResponse(200, {
          items: [brand({ brand_id: 'brand-1' }), brand({ brand_id: 'brand-2', slogan: '一杯刚刚好' })],
          next_cursor: null,
        })
      case '/api/v1/asset/business-nodes':
        return jsonResponse(200, { items: nodes, next_cursor: null })
      case '/api/v1/asset/categories':
        // 省略 parent_id = 只返根层（后端 categories.py）：这 3 行就是「根层分类」
        return jsonResponse(200, {
          items: [category('nod-p1'), category('nod-p1'), category('nod-p1')],
          next_cursor: null,
        })
      case '/api/v1/asset/libraries':
        // 默认「库里一个可用库都没有」：无库场景走的是「保存时自动建库」
        return jsonResponse(200, { items: [], next_cursor: null })
      default:
        return jsonResponse(404, {
          error: 'E0004',
          message: '未预期的请求',
          trace_id: 'trace-unexpected',
          data: {},
        })
    }
  })
}

async function mountPage(libraryId: string | null = 'library-1', workspaceId: string | null = null) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.tenantId = 'tenant-1'
  session.workspaceId = workspaceId
  session.libraryId = libraryId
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
  const wrapper = mount(
    { template: '<router-view />' },
    { global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] } },
  )
  await flushPromises()
  return { wrapper, router }
}

beforeEach(() => {
  calls = []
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

describe('/brands 骨架：纵向品牌卡 + 卡内项目行', () => {
  it('每个品牌一张 .bm-brand 卡，项目行按父节点落在对应卡内', async () => {
    stubApi()
    const { wrapper } = await mountPage()

    const cards = wrapper.findAll('.bm-brand')
    expect(cards).toHaveLength(2)
    // 品牌卡不并列（纵向流由 CSS 保证，这里锁结构：卡片直接是 .bm-list 的子级）
    expect(wrapper.findAll('.bm-list > .bm-brand')).toHaveLength(2)

    expect(cards[0]!.text()).toContain('星野咖啡')
    expect(cards[0]!.findAll('.bm-proj')).toHaveLength(1)
    expect(cards[0]!.text()).toContain('春季上新')
    expect(cards[1]!.text()).toContain('春野茶')
    expect(cards[1]!.text()).toContain('夏季上新')

    wrapper.unmount()
  })

  it('项目行「N 素材」读节点的 asset_count，不再自己拉素材列表分组', async () => {
    stubApi()
    const { wrapper } = await mountPage()

    const firstRow = wrapper.findAll('.bm-brand')[0]!.find('.bm-proj')
    // nod-p1：asset_count=2、3 个根层分类
    expect(firstRow.find('.count').text()).toBe('2 素材 · 3 分类')

    const secondRow = wrapper.findAll('.bm-brand')[1]!.find('.bm-proj')
    expect(secondRow.find('.count').text()).toBe('1 素材 · 0 分类')

    // 关键：不再为了统计去拉素材列表（旧实现会发 limit=200 那一次）
    expect(calls.filter((call) => call.path === '/api/v1/asset/assets')).toEqual([])

    wrapper.unmount()
  })

  it('asset_count 是子树口径：品牌行能看到汇总，且不再有分页下界「N+」', async () => {
    stubApi()
    const { wrapper } = await mountPage()

    // brand-1 自己不一定挂素材，但子树里两个项目合计 2 → 直接读 asset_count
    const brandRow = wrapper.findAll('.bm-brand')[0]!
    expect(brandRow.find('.count').text()).toBe('2 素材 · 3 分类')

    // 任何地方都不该再出现「N+」（200 条上限已经不存在了）
    expect(wrapper.text()).not.toContain('+ 素材')
    wrapper.unmount()
  })

  it('分类数取不到时显示「—」，素材数仍给真值（各算各的，不互相冒充）', async () => {
    vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
      const parsed = new URL(url, 'http://localhost')
      const method = init?.method ?? 'GET'
      const query: Record<string, string> = {}
      parsed.searchParams.forEach((value, key) => {
        query[key] = value
      })
      calls.push({ method, path: parsed.pathname, query })
      if (parsed.pathname === '/api/v1/asset/categories') {
        return jsonResponse(500, {
          error: 'E0001',
          message: '分类列表读取失败',
          trace_id: 'trace-cats',
          data: {},
        })
      }
      if (parsed.pathname === '/api/v1/asset/brands') {
        return jsonResponse(200, { items: [brand({ brand_id: 'brand-1' })], next_cursor: null })
      }
      if (parsed.pathname === '/api/v1/asset/business-nodes') {
        return jsonResponse(200, { items: nodes, next_cursor: null })
      }
      return jsonResponse(404, {
        error: 'E0004',
        message: '未预期的请求',
        trace_id: 'trace-unexpected',
        data: {},
      })
    })

    const { wrapper } = await mountPage()
    const row = wrapper.findAll('.bm-brand')[0]!.find('.bm-proj')
    // 素材数是接口必返字段 → 照给；分类拿不到 → 「—」，不拿 0 冒充
    expect(row.find('.count').text()).toBe('2 素材 · — 分类')
    wrapper.unmount()
  })

  it('「编辑」打开品牌表单并把它设为当前查看，不发写请求', async () => {
    stubApi()
    const { wrapper } = await mountPage()

    expect(wrapper.findAll('.bm-brand.cur')).toHaveLength(0)
    const head = wrapper.findAll('.bm-brand')[1]!.find('.bm-head')
    const editButton = head.findAll('button').find((btn) => btn.text() === '编辑')
    expect(editButton, '品牌头应有「编辑」').toBeTruthy()
    await editButton!.trigger('click')
    await flushPromises()

    const current = wrapper.findAll('.bm-brand.cur')
    expect(current).toHaveLength(1)
    expect(current[0]!.text()).toContain('当前查看')
    expect(current[0]!.text()).toContain('春野茶')

    // 打开表单不产生任何写请求（没有全局品牌上下文可切换）
    expect(calls.filter((call) => call.method !== 'GET')).toEqual([])
    // 表单真的开了，并且是原型那套两列结构
    expect(wrapper.findAll('.sr-dialog input#bfName')).toHaveLength(1)

    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 没有素材库时：不再摆技术提示，也不再要求「先建库」——点新建就直接进表单
// ---------------------------------------------------------------------------

/**
 * 「新建品牌」那个弹窗真的打开了吗。
 *
 * 不能只看 `input#bfName` 在不在 DOM 里：`<Dialog>` 永远渲染 slot，关着也在
 * （可用性看原生 `<dialog>` 的 `open` 属性，测试里 `showModal` 被打了桩）。
 * 也不能按 text 找弹窗——「选择品牌节点」那个弹窗里也有「新建品牌」三个字。
 */
function brandFormDialogOpen(wrapper: ReturnType<typeof mount>): boolean {
  const dialog = wrapper
    .findAll('.sr-dialog')
    .find((item) => item.find('.sr-dialog__title').text() === '新建品牌')
  return dialog !== undefined && dialog.attributes('open') !== undefined
}

describe('没有素材库时的空态（问题 3）', () => {
  it('不出现「正在核验上下文」「后端缺 library_id 直接 400」这类内部说明', async () => {
    stubApi()
    const { wrapper } = await mountPage(null)

    const text = wrapper.text()
    expect(text).not.toContain('正在核验上下文')
    expect(text).not.toContain('library_id')
    expect(text).not.toContain('400')
    expect(text).not.toContain('已核验范围')
    // 原型空态文案照旧
    expect(text).toContain('暂无品牌档案')
    expect(text).toContain('管理多个品牌与各品牌下的项目素材库')
    expect(wrapper.find('[data-testid="brands-no-library"]').exists()).toBe(true)
    wrapper.unmount()
  })

  /**
   * 用户口径：「点新建品牌应该直接可以新增品牌，而不是先要新增素材库」。
   * 旧的「新建品牌需要先有一个素材库…请先去素材库页新建」口径已废除，这里锁死它。
   */
  it('「+ 新建品牌」点了直接进表单：不要求先建库，也不在打开弹窗时建库', async () => {
    stubApi()
    const { wrapper } = await mountPage(null, 'workspace-1')

    const create = wrapper.findAll('button').find((btn) => btn.text().includes('新建品牌'))
    expect(create, '页头应有「+ 新建品牌」').toBeTruthy()
    expect(create!.attributes('disabled')).toBeUndefined()

    await create!.trigger('click')
    await flushPromises()

    // 真的打开了表单（弹窗带 open，且有品牌名称输入框）
    expect(brandFormDialogOpen(wrapper)).toBe(true)
    expect(wrapper.find('input#bfName').exists()).toBe(true)
    const text = wrapper.text()
    // 旧口径一律不许再出现
    expect(text).not.toContain('新建品牌需要先有一个素材库')
    expect(text).not.toContain('去素材库页新建')
    expect(text).not.toContain('切换范围')
    // 打开弹窗只「看」库（GET），不建库：用户可能点了新建又取消
    expect(calls.filter((call) => call.method !== 'GET')).toEqual([])
    wrapper.unmount()
  })

  it('多个可用素材库时不替用户挑：说明去哪点选，且不打开表单', async () => {
    vi.stubGlobal('fetch', async (url: string) => {
      const parsed = new URL(url, 'http://localhost')
      calls.push({ method: 'GET', path: parsed.pathname, query: {} })
      if (parsed.pathname === '/api/v1/asset/libraries') {
        return jsonResponse(200, {
          items: [
            { library_id: 'lib-a', library_name: '甲库', description: null, status: 'enabled', revision: '1', created_at: '2026-12-01T00:00:00+00:00', updated_at: '2026-12-01T00:00:00+00:00' },
            { library_id: 'lib-b', library_name: '乙库', description: null, status: 'enabled', revision: '1', created_at: '2026-12-01T00:00:00+00:00', updated_at: '2026-12-01T00:00:00+00:00' },
          ],
          next_cursor: null,
        })
      }
      return jsonResponse(200, { items: [], next_cursor: null })
    })
    const { wrapper } = await mountPage(null, 'workspace-1')

    const create = wrapper.findAll('button').find((btn) => btn.text().includes('新建品牌'))
    await create!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('2 个可用的素材库')
    expect(wrapper.text()).toContain('素材库')
    expect(wrapper.text()).not.toContain('切换范围')
    expect(brandFormDialogOpen(wrapper)).toBe(false)
    wrapper.unmount()
  })

  it('有库但空数据时「+ 新建品牌」可点，且能打开表单（走通创建流程）', async () => {
    vi.stubGlobal('fetch', async (url: string) => {
      const parsed = new URL(url, 'http://localhost')
      if (parsed.pathname === '/api/v1/asset/brands') {
        return jsonResponse(200, { items: [], next_cursor: null })
      }
      if (parsed.pathname === '/api/v1/asset/business-nodes') {
        return jsonResponse(200, { items: [node({ node_id: 'nod-root', node_type_code: 'library_root' })], next_cursor: null })
      }
      return jsonResponse(200, { items: [], next_cursor: null })
    })
    const { wrapper } = await mountPage()

    expect(wrapper.text()).toContain('这个库还没有品牌档案')
    const create = wrapper.findAll('button').find((btn) => btn.text().includes('新建品牌'))
    expect(create!.attributes('disabled')).toBeUndefined()
    await create!.trigger('click')
    await flushPromises()
    expect(wrapper.findAll('.sr-dialog').some((dlg) => dlg.attributes('open') !== undefined)).toBe(true)
    expect(wrapper.find('input#bfName').exists()).toBe(true)
    wrapper.unmount()
  })
})
