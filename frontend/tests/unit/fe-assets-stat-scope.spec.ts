/**
 * `/assets` 的「共 N 个」口径守卫（BUG-002 口径错 + 截断错）。
 *
 * 两件事必须同时成立，否则同一屏的数字会互相矛盾：
 *
 * 1. **口径对**：选中项目后不能再用全库数（BUG-002 的成因）。
 * 2. **不截断**：`/assets` 的单页上界是契约硬限（`MAX_PAGE_SIZE = 200`，传 201
 *    直接 422），所以「共 N 个」**不能**数 `catalog.length`——350 条的库会显示
 *    200。现在读节点接口的 `asset_count`（子树内未删素材数，查询期算、不截断）。
 *
 * 同时钉住连带后果：>200 条时 `catalog` 只是抽样，状态/类型细分必须标注取样范围，
 * 否则几张卡加起来会小于「共 N 个」，用户会当成新的数字矛盾。
 *
 * 锚点用 `bb` 节点（0 素材）：迁移后「项目数 == 全库数」会巧合相等，
 * 用有素材的项目当锚点测不出「口径错」。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import type { AssetView, BusinessNodeView } from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'
import AssetsPage from '@/pages/assets/AssetsPage.vue'

const ROOT = 'nod_root'
const BRAND = 'nod_brand'
/** 本次实测的锚点：真实 0 素材，不受「历史素材迁移」影响。 */
const BB = 'nod_ef0760e03ec1674c0f0aaac7'
const VERIFY2 = 'nod_verify2_temp'
/** 全库活跃素材数（迁移后库根 / 品牌 / verify2 都是 6）。 */
const LIBRARY_TOTAL = 6
/** `/assets` 单页上界（后端 `MAX_PAGE_SIZE`，201 直接 422）。 */
const PAGE_CAP = 200

/** 每个节点的 `asset_count`（后端 `AS-32/33` 现算的子树活跃素材数）。 */
function nodesWithCounts(counts: Record<string, number> = {}): BusinessNodeView[] {
  return [
    { node_id: ROOT, parent_node_id: null, node_type_code: 'library_root', display_name: null, asset_count: LIBRARY_TOTAL },
    { node_id: BRAND, parent_node_id: ROOT, node_type_code: 'brand', display_name: '星野咖啡', asset_count: LIBRARY_TOTAL },
    { node_id: BB, parent_node_id: BRAND, node_type_code: 'project', display_name: 'bb', asset_count: 0 },
    { node_id: VERIFY2, parent_node_id: BRAND, node_type_code: 'project', display_name: 'verify2临时项目', asset_count: LIBRARY_TOTAL },
  ].map((node, index) => ({
    library_id: 'lib-1',
    profile_kind: null,
    attributes: {},
    sort_order: index,
    revision: '1',
    tree_revision: '7',
    ...node,
    ...(counts[node.node_id] === undefined ? {} : { asset_count: counts[node.node_id] }),
  })) as BusinessNodeView[]
}

let nodesFixture: BusinessNodeView[] = nodesWithCounts()

function assetView(index: number, businessNodeId: string): AssetView {
  return {
    asset_id: `ast_${index}`,
    library_id: 'lib-1',
    business_node_id: businessNodeId,
    category_id: null,
    asset_type: 'image',
    file_key: `assets/lib-1/${index}.png`,
    sha256_hex: 'd'.repeat(64),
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

const getMock = api.get as unknown as Mock

interface CatalogCall {
  /** 统计查询（`limit=200`）实际下推的节点；`undefined` = 全库口径。 */
  nodeId: unknown
  /** 该次查询返回的条数：用来分辨「后端算错」与「前端数了抽样」。 */
  returned: number
}

function primeApi(options: { verify2Items?: number } = {}): { catalogCalls: CatalogCall[] } {
  const catalogCalls: CatalogCall[] = []
  const libraryItems = Array.from({ length: LIBRARY_TOTAL }, (_unused, index) =>
    assetView(index, VERIFY2),
  )
  const verify2Items = Array.from({ length: options.verify2Items ?? LIBRARY_TOTAL }, (_unused, index) =>
    assetView(index, VERIFY2),
  )

  getMock.mockImplementation(async (path: string, options2?: { query?: Record<string, unknown> }) => {
    const query = options2?.query ?? {}
    if (path === '/api/v1/asset/business-nodes') {
      return { items: nodesFixture, next_cursor: null }
    }
    if (path === '/api/v1/asset/assets') {
      const nodeId = query.business_node_id
      // 统计查询用 limit=200，列表查询用 limit=24：分开记账，才断言得到统计口径
      const isCatalog = query.limit === PAGE_CAP
      const items = nodeId === BB ? [] : nodeId === VERIFY2 ? verify2Items : libraryItems
      if (isCatalog) {
        catalogCalls.push({ nodeId, returned: items.length })
      }
      return { items, next_cursor: null }
    }
    if (path === '/api/v1/asset/categories') {
      return { items: [], next_cursor: null }
    }
    if (path.startsWith('/api/v1/asset/assets/')) {
      return libraryItems[0]
    }
    throw new Error(`unexpected path ${path}`)
  })
  return { catalogCalls }
}

async function mountAssetsPage(query: Record<string, string> = {}, libraryId: string | null = 'lib-1') {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.libraryId = libraryId
  session.capabilities = ['asset_manage']

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/assets', component: { template: '<div />' } }],
  })
  await router.push({ path: '/assets', query })
  await router.isReady()

  const wrapper = mount(AssetsPage, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  await flushPromises()
  return wrapper
}

/** 统计卡「项目素材总数」的数字（`STAT_CARDS` 第一张）。 */
function totalCard(wrapper: ReturnType<typeof mount>): string {
  const card = wrapper.findAll('.stat-card')[0]
  expect(card, '应有「项目素材总数」统计卡').toBeTruthy()
  return card!.find('.sv').text()
}

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  nodesFixture = nodesWithCounts()
  vi.spyOn(console, 'warn').mockImplementation(() => undefined)
})

describe('「共 N 个」：口径 = 当前选中项目（BUG-002）', () => {
  it('选中 bb（0 素材）→ 统计卡 0，请求带该节点，且不显示取样提示', async () => {
    const { catalogCalls } = primeApi()
    const wrapper = await mountAssetsPage({ business_node_id: BB })

    expect(totalCard(wrapper)).toBe('0')
    expect(catalogCalls.map((call) => call.nodeId)).toContain(BB)

    // 同一句话里的两个数字必须自洽
    expect(wrapper.text()).toContain('已按项目过滤')
    expect(wrapper.text()).toContain('共 0 个，当前显示 0 个')
    // 0 ≤ 200：抽样就是全量，提示不该出现
    expect(wrapper.text()).not.toContain('状态与类型细分基于最近')

    wrapper.unmount()
  })

  it('不选项目 → 库根口径（不用拉全库列表也知道总数）', async () => {
    const { catalogCalls } = primeApi()
    const wrapper = await mountAssetsPage()

    expect(totalCard(wrapper)).toBe(String(LIBRARY_TOTAL))
    expect(catalogCalls.at(-1)?.nodeId).toBeUndefined()
    expect(wrapper.text()).toContain('全部项目')

    wrapper.unmount()
  })

  it('切换项目 → 总数跟着换（不吃上一个项目的缓存）', async () => {
    const { catalogCalls } = primeApi()
    const wrapper = await mountAssetsPage({ business_node_id: BB })
    expect(totalCard(wrapper)).toBe('0')

    const chip = wrapper
      .findAll('.chip-btn')
      .find((candidate) => candidate.text() === 'verify2临时项目')
    expect(chip, '应能切到「verify2临时项目」').toBeTruthy()
    await chip!.trigger('click')
    await flushPromises()
    await flushPromises()

    expect(totalCard(wrapper)).toBe(String(LIBRARY_TOTAL))
    expect(catalogCalls.map((call) => call.nodeId)).toEqual([BB, VERIFY2])

    wrapper.unmount()
  })
})

describe('「共 N 个」：>200 条时不被分页上界截断', () => {
  it('asset_count=350 而单页只回 200 条 → 显示 350，并标注细分取样范围', async () => {
    const total = 350
    nodesFixture = nodesWithCounts({ [VERIFY2]: total })
    const { catalogCalls } = primeApi({ verify2Items: PAGE_CAP })
    const wrapper = await mountAssetsPage({ business_node_id: VERIFY2 })
    await flushPromises()

    // ① 契约值：后端 `asset_count` 就是 350（硬编码断言，不用 Math.min 掩盖）
    expect(nodesFixture.find((item) => item.node_id === VERIFY2)?.asset_count).toBe(350)
    // ② 分页行为：统计查询确实只拿到 200 条（上界生效）。两条分开写，
    //    出问题时能立刻分辨是「后端算错」还是「前端数了抽样」。
    expect(catalogCalls.find((call) => call.nodeId === VERIFY2)?.returned).toBe(
      Math.min(total, PAGE_CAP),
    )

    // 界面显示真实总数，而不是抽样条数 200
    expect(totalCard(wrapper)).toBe('350')
    expect(wrapper.text()).toContain('共 350 个')
    // 类型筛选的「全部」也必须是同一个数，不能旁边写着 200
    expect(wrapper.text()).toContain('全部350')

    // 细分只基于 200 条抽样 → 必须标明范围，否则会冒出「加起来小于总数」的新矛盾
    const note = wrapper.find('[data-testid="stat-sample-note"]')
    expect(note.exists(), '>200 条时必须标注细分取样范围').toBe(true)
    expect(note.text()).toContain('最近 200 条素材')
    expect(note.text()).toContain('350')

    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 没有选定素材库：整页结构照原型摆出来，不是整页只剩一行提示（问题 2）
// ---------------------------------------------------------------------------

describe('没有选定素材库时的页面结构', () => {
  it('页面主体照原型在（统计卡 / 项目素材面板 / 详情 / 数字人 / 解析任务），并给一条引导', async () => {
    primeApi()
    const wrapper = await mountAssetsPage({}, null)

    const text = wrapper.text()
    // 一条可操作的引导（不是整页空态）
    const hint = wrapper.find('[data-testid="assets-no-library-hint"]')
    expect(hint.exists()).toBe(true)
    expect(hint.text()).toContain('还没有选定素材库')
    expect(hint.text()).toContain('去素材库页新建一个')

    // 主体结构都在：四张统计卡、项目素材面板、右侧详情、数字人管理、解析任务列表
    expect(wrapper.findAll('.stat-card')).toHaveLength(4)
    expect(text).toContain('项目素材')
    expect(text).toContain('数字人管理')
    expect(text).toContain('解析任务列表')
    // 数字人空态 + 按钮给原因（不是可望不可即）
    expect(text).toContain('暂无数字人')
    // 没选库时不再卡在「加载中…」
    expect(text).not.toContain('正在读取标签树')
    // 空库时统计数字为 0（库内确实没有素材），不是 NaN
    expect(wrapper.findAll('.stat-card')[0]!.find('.sv').text()).toBe('0')
    wrapper.unmount()
  })
})
