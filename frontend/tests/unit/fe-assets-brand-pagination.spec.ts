/**
 * `/assets` 品牌下拉有界游标加载（R5-1 / C7）验收：
 * 1. 51 个品牌（按页返回）全部进入下拉，不丢第 51 个；
 * 2. 500 个品牌多页取全（每页 `limit=200` + 上页 `next_cursor`）；超过 25 页硬上限
 *    抛安全错误并在 `brandUnavailableReason` / 页面错误态可见，不静默截断；
 * 3. 深链 `?business_node_id=`（或已选 `selectedBrandId`）指向第 2 页品牌时加载后仍保持，
 *    不被回落到第一个；品牌确实不存在才回落；
 * 4. 切库 / 卸载时中止在途分页：旧 signal aborted、不再请求下一页、旧库结果不进新库，
 *    新 key 从首页重新请求；
 * 5. 既有 `fe-assets-brand-select.spec.ts` 全绿（其 mock 已按 limit/cursor 分页）。
 *
 * 变异验证（改回后对应断言必红）：`fetchAllBrands` 改回单页 `limit=50` → 第 51 个缺失、
 * options/limit 断言红；去掉 `signal.aborted` 检查 → 切库后旧库仍请求第 2 页且页面变红；
 * 去掉 watch 的 `isSuccess` 门控 → 初始 `selectedBrandId` 深链目标被回落到第一个。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { useBrandProjectStore } from '@/features/brand-context/store'
import type { AssetView, BrandView, BusinessNodeView } from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'
import AssetsPage from '@/pages/assets/AssetsPage.vue'

const ROOT = 'nod_root'
const LIBRARY_TOTAL = 0

function brandView(brandId: string, overrides: Partial<BrandView> = {}): BrandView {
  return {
    brand_id: brandId,
    slogan: null,
    tone_tags: [],
    target_audience: null,
    banned_words_zh: [],
    banned_words_en: [],
    brand_colors: [],
    font_spec: null,
    logo_rules: {},
    auth_channels: [],
    industry: null,
    revision: '1',
    tree_revision: null,
    created_at: '2026-12-01T00:00:00+00:00',
    updated_at: '2026-12-02T00:00:00+00:00',
    ...overrides,
  }
}

function brandList(count: number, prefix = 'nod_b'): BrandView[] {
  return Array.from({ length: count }, (_unused, index) => brandView(`${prefix}${index}`))
}

function nodesFixture(extra: BusinessNodeView[] = []): BusinessNodeView[] {
  return [
    {
      node_id: ROOT,
      parent_node_id: null,
      node_type_code: 'library_root',
      display_name: null,
      asset_count: LIBRARY_TOTAL,
    },
    ...extra,
  ].map((node, index) => ({
    library_id: 'lib-1',
    profile_kind: null,
    attributes: {},
    sort_order: index,
    revision: '1',
    tree_revision: '7',
    ...node,
  })) as BusinessNodeView[]
}

function assetView(index: number): AssetView {
  return {
    asset_id: `ast_${index}`,
    library_id: 'lib-1',
    business_node_id: ROOT,
    category_id: null,
    asset_type: 'image',
    file_key: `assets/lib-1/${index}.png`,
    sha256_hex: 'f'.repeat(64),
    size_bytes: 8,
    duration_sec: 0,
    status: 'ready',
    version: 1,
    uploader: 'acc-1',
    rights_status: 'unknown',
    tags: [],
    ai_tags: [],
    license: null,
    auth_expire: null,
    channels: [],
    commercial: false,
    angles_3d: [],
    project_tags: [],
    degraded: false,
    error_code: null,
    current_version_id: null,
    revision: '1',
    created_at: '2026-12-13T00:00:00Z',
    updated_at: '2026-12-13T00:00:00Z',
  }
}

interface GetOptions {
  query?: Record<string, unknown>
  signal?: AbortSignal
}

interface BrandServerOptions {
  /** 品牌全集；默认空库 */
  brands?: BrandView[]
  /** 每页真实返回条数（模拟后端一页装不下；默认 200） */
  pageSize?: number
  /** 永远返回 next_cursor（触发页数硬上限） */
  endless?: boolean
  /** 自定义 brands 处理（切库/卸载挂起用） */
  onBrands?: (query: Record<string, unknown>, options: GetOptions) => Promise<unknown> | unknown
  nodes?: BusinessNodeView[]
}

const getMock = api.get as unknown as Mock

function primeApi(server: BrandServerOptions = {}): void {
  const brands = server.brands ?? []
  const pageSize = server.pageSize ?? 200
  const nodes = nodesFixture(server.nodes ?? [])
  getMock.mockImplementation(async (path: string, options?: GetOptions) => {
    const query = options?.query ?? {}
    if (path === '/api/v1/asset/brands') {
      if (server.onBrands) {
        return server.onBrands(query, options ?? {})
      }
      if (server.endless) {
        const cursor = typeof query.cursor === 'string' && query.cursor !== '' ? query.cursor : '0'
        const next = String(Number(cursor) + 1)
        return { items: [brandView(`nod_endless_${cursor}`)], next_cursor: next }
      }
      // 按 mock 页大小切片，并如实给出 next_cursor（不改被测请求参数）
      const start = typeof query.cursor === 'string' && query.cursor !== '' ? Number(query.cursor) : 0
      const items = brands.slice(start, start + pageSize)
      return { items, next_cursor: start + pageSize < brands.length ? String(start + pageSize) : null }
    }
    if (path === '/api/v1/asset/business-nodes') {
      return { items: nodes, next_cursor: null }
    }
    if (path === '/api/v1/asset/assets') {
      return { items: [], next_cursor: null }
    }
    if (path === '/api/v1/asset/categories') {
      return { items: [], next_cursor: null }
    }
    if (path.startsWith('/api/v1/asset/assets/')) {
      return assetView(0)
    }
    throw new Error(`unexpected path ${path}`)
  })
}

interface MountOptions {
  query?: Record<string, string>
  /** 挂载前预置品牌选择态（模拟其它页留下的 selectedBrandId） */
  presetBrandId?: string
}

async function mountAssetsPage(options: MountOptions = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.libraryId = 'lib-1'
  session.capabilities = ['asset_manage', 'brand_profile']
  session.csrfToken = 'csrf-test'

  const brandStore = useBrandProjectStore()
  brandStore.bindLibrary('lib-1')
  if (options.presetBrandId) {
    brandStore.setSelectedBrand(options.presetBrandId)
  }

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/assets', component: { template: '<div />' } }],
  })
  await router.push({ path: '/assets', query: options.query ?? {} })
  await router.isReady()

  const wrapper = mount(AssetsPage, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  await flushPromises()
  return { wrapper, session }
}

const brandSelect = (wrapper: ReturnType<typeof mount>) => wrapper.find('#brand-filter')
const brandValues = (wrapper: ReturnType<typeof mount>) =>
  brandSelect(wrapper).findAll('option').map((option) => option.attributes('value'))
const selectedValue = (wrapper: ReturnType<typeof mount>) =>
  (brandSelect(wrapper).element as HTMLSelectElement).value

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  vi.spyOn(console, 'warn').mockImplementation(() => undefined)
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

describe('品牌有界游标加载：多页取全，不丢后面的品牌', () => {
  it('51 个品牌（2 页）→ 51 个全部进入下拉，不丢第 51 个', async () => {
    primeApi({ brands: brandList(51), pageSize: 50 })
    const { wrapper } = await mountAssetsPage()

    const values = brandValues(wrapper)
    expect(values).toHaveLength(51)
    expect(values[50]).toBe('nod_b50')

    const brandCalls = getMock.mock.calls.filter((call) => call[0] === '/api/v1/asset/brands')
    expect(brandCalls).toHaveLength(2)
    expect(brandCalls[0]?.[1]?.query).toMatchObject({ limit: 200, library_id: 'lib-1' })
    // 第二页必须带上上一页给的 next_cursor
    expect(brandCalls[1]?.[1]?.query).toMatchObject({ limit: 200, cursor: '50' })

    wrapper.unmount()
  })

  it('500 个品牌（3 页 × 200）→ 全部进入，请求带 limit=200 与上页 next_cursor', async () => {
    primeApi({ brands: brandList(500), pageSize: 200 })
    const { wrapper } = await mountAssetsPage()

    const values = brandValues(wrapper)
    expect(values).toHaveLength(500)
    expect(values[499]).toBe('nod_b499')

    const brandCalls = getMock.mock.calls.filter((call) => call[0] === '/api/v1/asset/brands')
    expect(brandCalls).toHaveLength(3)
    expect(brandCalls[0]?.[1]?.query).toMatchObject({ limit: 200, library_id: 'lib-1' })
    expect(brandCalls[1]?.[1]?.query).toMatchObject({ limit: 200, cursor: '200' })
    expect(brandCalls[2]?.[1]?.query).toMatchObject({ limit: 200, cursor: '400' })

    wrapper.unmount()
  })

  it('超过 25 页硬上限 → 抛安全错误且在页面/brandUnavailableReason 可见，不静默截断', async () => {
    primeApi({ endless: true })
    const { wrapper } = await mountAssetsPage()

    const brandCalls = getMock.mock.calls.filter((call) => call[0] === '/api/v1/asset/brands')
    expect(brandCalls).toHaveLength(25)
    // 下拉不拿半截数据冒充完整列表
    expect(brandValues(wrapper)).toHaveLength(0)
    // 页面品牌栏直接露出错误原因（不再显示「暂无品牌档案」）
    expect(wrapper.text()).toContain('读取品牌档案失败：品牌超过 25 页仍未取完')
    expect(wrapper.text()).not.toContain('暂无品牌档案')

    // 右侧「品牌档案」拿到的 brandUnavailableReason 同一原因
    const tab = wrapper.findAll('[role="tab"]').find((item) => item.text().includes('品牌档案'))
    await tab!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('读取品牌档案失败：品牌超过 25 页仍未取完')

    wrapper.unmount()
  })
})

describe('深链指向第 2 页品牌：加载后保持选择，确实不存在才回落', () => {
  it('?business_node_id= 指向第 2 页品牌 → 保持该品牌，不回落第一个', async () => {
    const target = 'nod_b55'
    primeApi({
      brands: brandList(60),
      pageSize: 50,
      nodes: [
        {
          node_id: target,
          parent_node_id: ROOT,
          node_type_code: 'brand',
          display_name: '第二页品牌',
          asset_count: 0,
        } as BusinessNodeView,
      ],
    })
    const { wrapper } = await mountAssetsPage({ query: { business_node_id: target } })
    await flushPromises()

    expect(brandValues(wrapper)).toHaveLength(60)
    expect(selectedValue(wrapper)).toBe(target)
    expect(selectedValue(wrapper)).not.toBe('nod_b0')

    wrapper.unmount()
  })

  it('初始 selectedBrandId 在第 2 页 → 加载中不被回落，加载后仍保持', async () => {
    const target = 'nod_b55'
    primeApi({ brands: brandList(60), pageSize: 50 })
    const { wrapper } = await mountAssetsPage({ presetBrandId: target })

    expect(selectedValue(wrapper)).toBe(target)

    wrapper.unmount()
  })

  it('已选品牌确实不在列表 → 才回落到第一个品牌', async () => {
    primeApi({ brands: brandList(60), pageSize: 50 })
    const { wrapper } = await mountAssetsPage({ presetBrandId: 'nod_ghost' })

    expect(selectedValue(wrapper)).toBe('nod_b0')

    wrapper.unmount()
  })
})

describe('切库 / 卸载中止在途分页', () => {
  it('第一页挂起时切库 → 旧 signal aborted、不再请求下一页、旧库结果不写进新库', async () => {
    let oldSignal: AbortSignal | undefined
    let resolveOld: ((value: unknown) => void) | null = null
    const brandCalls: Array<{ library_id: unknown; cursor: unknown }> = []
    primeApi({
      onBrands: (query, options) => {
        brandCalls.push({ library_id: query.library_id, cursor: query.cursor })
        if (query.library_id === 'lib-1') {
          oldSignal = options.signal
          return new Promise((resolve) => {
            resolveOld = resolve
          })
        }
        return { items: [brandView('nod_lib2_brand')], next_cursor: null }
      },
    })
    const { wrapper, session } = await mountAssetsPage()

    expect(oldSignal).toBeTruthy()
    expect(oldSignal!.aborted).toBe(false)
    expect(brandCalls).toEqual([{ library_id: 'lib-1', cursor: null }])

    // 切库：queryKey 变了，旧库请求必须被取消
    session.libraryId = 'lib-2'
    await flushPromises()
    await flushPromises()

    expect(oldSignal?.aborted).toBe(true)
    // 新 key 从首页重新请求（不带旧游标），拿到新库品牌
    const lib2Calls = brandCalls.filter((call) => call.library_id === 'lib-2')
    expect(lib2Calls).toEqual([{ library_id: 'lib-2', cursor: null }])
    expect(brandValues(wrapper)).toEqual(['nod_lib2_brand'])
    expect(selectedValue(wrapper)).toBe('nod_lib2_brand')

    // 旧库首页迟到返回且还带 next_cursor：分页循环看到 aborted 必须停，不请求下一页、不污染新库
    resolveOld!({ items: [brandView('nod_lib1_brand')], next_cursor: 'old_next' })
    await flushPromises()
    await flushPromises()

    expect(brandCalls.filter((call) => call.library_id === 'lib-1')).toHaveLength(1)
    expect(brandValues(wrapper)).toEqual(['nod_lib2_brand'])
    expect(selectedValue(wrapper)).toBe('nod_lib2_brand')

    wrapper.unmount()
  })

  it('首屏挂起时卸载页面 → 旧 signal aborted', async () => {
    let signal: AbortSignal | undefined
    primeApi({
      onBrands: (_query, options) => {
        signal = options.signal
        return new Promise(() => undefined)
      },
    })
    const { wrapper } = await mountAssetsPage()

    expect(signal).toBeTruthy()
    expect(signal!.aborted).toBe(false)

    wrapper.unmount()
    await flushPromises()

    expect(signal?.aborted).toBe(true)
  })
})
