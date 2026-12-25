/**
 * 「品牌数量等添加后，品牌素材库中展示的数量不对」的前端守卫。
 *
 * 两个已实测定位到的成因，各锁一条：
 *
 * 1. **上传落点**（主因）：`/assets` 曾经把 `resolveBusinessNodeId` 硬编码成
 *    库根节点，用户从品牌页「进入素材库 →」选中项目后上传，素材仍挂到
 *    `library_root`，项目行的「N 素材」永远不变。这里断言：
 *    - 没有选中任何节点时**禁用上传**并说明原因，绝不静默挂库根；
 *    - 选中项目后，`POST /asset/assets` 的 `business_node_id` **等于该项目节点**。
 * 2. **「项目」chip 的节点类型映射**：真实层级是 库根 → 品牌 → 项目，
 *    按「根的直接子节点」判定项目会把**品牌节点**当成项目（chip 显示品牌名、
 *    落点落到品牌上，项目行照样不涨）。断言 chip 只列 `project` 节点、
 *    多品牌按品牌分组、只有品牌没有项目时禁用上传且零请求。
 * 3. **「标签数」口径**（次生）：`/brands` 的分类请求不传 `parent_id`，
 *    后端契约「省略 = 只返根层」，所以那个数字是**根层分类数**。
 *    断言请求里确实没有 `parent_id`，且文案写「分类」而不是「标签」。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import type { AssetView, BusinessNodeView, Page, UploadIntentView } from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'
import AssetsPage from '@/pages/assets/AssetsPage.vue'
import BrandsPage from '@/pages/brands/BrandsPage.vue'

const ROOT = 'nod_root'
const BRAND = 'nod_brand'
const BRAND_B = 'nod_brand_b'
const PROJECT_A = 'nod_project_a'
const PROJECT_B = 'nod_project_b'

/**
 * 库根 → 两个品牌 → 各一个项目（与本次实测的库内实况一致：品牌节点、项目节点各 0 素材）。
 *
 * `asset_count` 是 `AS-32/33` 必返字段（子树内未删除素材数）。项目 A 给 2 条，
 * 用来验「N 素材」读的就是它、前端不再自拉素材列表分组。
 */
const nodes: BusinessNodeView[] = [
  { node_id: ROOT, library_id: 'lib-1', parent_node_id: null, node_type_code: 'library_root', display_name: null },
  { node_id: BRAND, library_id: 'lib-1', parent_node_id: ROOT, node_type_code: 'brand', display_name: '星野咖啡' },
  { node_id: BRAND_B, library_id: 'lib-1', parent_node_id: ROOT, node_type_code: 'brand', display_name: '春野茶' },
  { node_id: PROJECT_A, library_id: 'lib-1', parent_node_id: BRAND, node_type_code: 'project', display_name: '春季上新' },
  { node_id: PROJECT_B, library_id: 'lib-1', parent_node_id: BRAND_B, node_type_code: 'project', display_name: '夏季上新' },
].map((node, index) => ({
  profile_kind: null,
  asset_count: node.node_id === PROJECT_A ? 2 : 0,
  attributes: {},
  sort_order: index,
  revision: '1',
  tree_revision: '7',
  ...node,
})) as BusinessNodeView[]

/** 每个用例可替换业务树（`primeAssetsApi` / `mountBrandsPage` 都读它）。 */
let nodesFixture: BusinessNodeView[] = nodes

function assetView(businessNodeId: string): AssetView {
  return {
    asset_id: 'ast_new',
    library_id: 'lib-1',
    business_node_id: businessNodeId,
    category_id: null,
    asset_type: 'image',
    file_key: 'assets/x/cover.png',
    sha256_hex: 'c'.repeat(64),
    size_bytes: 8,
    duration_sec: 0,
    status: 'pending',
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
const postMock = api.post as unknown as Mock

/**
 * 直传那一步（PUT 到对象存储）走的是 `XMLHttpRequest`，页面没有注入点。
 * 换成一个同步成功的替身：不需要真的连 `storage.example`。
 */
class FakeXhr {
  upload: { onprogress: ((event: { lengthComputable: boolean; loaded: number }) => void) | null } = {
    onprogress: null,
  }
  status = 200
  onload: (() => void) | null = null
  onerror: (() => void) | null = null
  onabort: (() => void) | null = null
  open(): void {}
  setRequestHeader(): void {}
  getResponseHeader(name: string): string | null {
    return name === 'ETag' ? '"etag-1"' : null
  }
  send(body: Blob): void {
    this.upload.onprogress?.({ lengthComputable: true, loaded: body.size })
    this.onload?.()
  }
  abort(): void {}
}

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  postMock.mockReset()
  nodesFixture = nodes
  vi.spyOn(console, 'warn').mockImplementation(() => undefined)
  vi.stubGlobal('XMLHttpRequest', FakeXhr)
  // jsdom 没有实现 <dialog>：`showModal` 会抛 Not implemented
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

// ---------------------------------------------------------------------------
// 缺陷 B：上传落点必须是「当前选中的节点」，不是库根
// ---------------------------------------------------------------------------

function primeAssetsApi(): void {
  getMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/asset/business-nodes') {
      return { items: nodesFixture, next_cursor: null } satisfies Page<BusinessNodeView>
    }
    if (path === '/api/v1/asset/assets') {
      return { items: [], next_cursor: null }
    }
    if (path === '/api/v1/asset/categories') {
      return { items: [], next_cursor: null }
    }
    throw new Error(`unexpected path ${path}`)
  })

  let seq = 0
  postMock.mockImplementation(async (path: string, body?: Record<string, unknown>) => {
    if (path === '/api/v1/asset/upload-intents') {
      seq += 1
      return {
        upload_intent_id: `intent-${seq}`,
        object_id: `intent-${seq}`,
        object_key: `object-${seq}.png`,
        upload_url: `https://storage.example/${seq}`,
        expires_at: new Date(Date.now() + 600_000).toISOString(),
        content_type: 'image/png',
        max_bytes: 1024,
      } satisfies UploadIntentView
    }
    if (path.endsWith('/completion')) {
      return {
        upload_intent_id: 'intent-1',
        object_id: 'intent-1',
        status: 'ready',
        verified_source: 'head',
      }
    }
    if (path === '/api/v1/asset/assets') {
      return assetView(String(body?.business_node_id ?? ''))
    }
    throw new Error(`unexpected path ${path}`)
  })
}

async function mountAssetsPage(query: Record<string, string> = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.libraryId = 'lib-1'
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

function uploadButton(wrapper: ReturnType<typeof mount>) {
  const button = wrapper.findAll('button').find((candidate) => candidate.text() === '批量上传素材')
  expect(button, '页头应有「批量上传素材」按钮').toBeTruthy()
  return button!
}

/** 「项目」chip 区（`.bb-sec` 第 2 段）里的按钮文案；第 1 段是品牌 chip。 */
function projectChips(wrapper: ReturnType<typeof mount>): string[] {
  const section = wrapper.findAll('.bb-sec')[1]
  expect(section, '应渲染「项目」chip 区').toBeTruthy()
  return section!.findAll('.chip-btn').map((chip) => chip.text())
}

/** 走一遍真实上传：开面板 → 选文件 → 跑完 intent→PUT→completion→AS-40。 */
async function uploadFirstFile(wrapper: ReturnType<typeof mount>): Promise<void> {
  await uploadButton(wrapper).trigger('click')
  await flushPromises()

  const input = wrapper.find('input[type="file"]')
  expect(input.exists(), '上传面板应有文件选择框').toBe(true)
  const file = new File([new Uint8Array(8)], 'cover.png', { type: 'image/png' })
  Object.defineProperty(input.element, 'files', { value: [file], configurable: true })
  await input.trigger('change')
  await flushPromises()
  await flushPromises()
  await flushPromises()
}

/**
 * `AS-40`（登记素材主档）请求体 —— 上传落点最终就体现在这里。
 *
 * 用 `vi.waitFor` 等这一次调用：上传链路含真实 WebCrypto 摘要 + XHR 替身，
 * 并行跑全量时固定次数的 `flushPromises` 偶尔追不上（曾出现单跑绿、全量红的 flake）。
 */
async function createAssetBody(): Promise<Record<string, unknown>> {
  await vi.waitFor(() => {
    expect(
      postMock.mock.calls.some((call) => call[0] === '/api/v1/asset/assets'),
      '上传完成必须登记素材主档（AS-40）',
    ).toBe(true)
  })
  const createCall = postMock.mock.calls.find((call) => call[0] === '/api/v1/asset/assets')
  return createCall?.[1] as Record<string, unknown>
}

describe('上传落点：素材挂到当前选中的项目节点，不静默挂库根/品牌', () => {
  it('没选节点（库里有多个项目）→ 上传被禁用，并说明「请先选项目」而不是挂库根', async () => {
    primeAssetsApi()
    const wrapper = await mountAssetsPage()

    const button = uploadButton(wrapper)
    expect(button.attributes('disabled')).toBeDefined()
    // 原因必须具体：只说「无法上传」等于没说
    expect(button.attributes('title')).toContain('请先在上方的「项目」里选定一个项目')
    expect(button.attributes('title')).toContain('不会把它挂到库根')

    // 一个请求都不该发出去：没有落点就不该开始上传
    expect(postMock).not.toHaveBeenCalled()

    wrapper.unmount()
  })

  it('库里连项目节点都没有 → 上传同样被禁用，且提示先去建项目（旧实现会静默挂库根）', async () => {
    // 只有库根：这正是「素材全部挂在 library_root、项目行永远是 0」的库形态
    nodesFixture = nodes.filter((node) => node.node_id === ROOT)
    primeAssetsApi()
    const wrapper = await mountAssetsPage()

    const button = uploadButton(wrapper)
    expect(button.attributes('disabled')).toBeDefined()
    expect(button.attributes('title')).toContain('还没有项目节点')
    expect(postMock).not.toHaveBeenCalled()

    wrapper.unmount()
  })

  it('只有品牌节点、品牌下没有项目 → 上传禁用且零请求（绝不把品牌节点当落点）', async () => {
    // 库根 → 品牌（无 project）：旧实现会把品牌节点当「项目」并作为落点
    nodesFixture = nodes.filter((node) => node.node_id === ROOT || node.node_id === BRAND)
    primeAssetsApi()
    const wrapper = await mountAssetsPage()

    const button = uploadButton(wrapper)
    expect(button.attributes('disabled')).toBeDefined()
    expect(button.attributes('title')).toContain('还没有项目节点')

    // 品牌节点没有被当成落点：一个上传请求都没发
    expect(postMock).not.toHaveBeenCalled()

    // chip 区也不该把品牌节点塞成「项目」
    expect(projectChips(wrapper)).toEqual(['全部项目'])

    wrapper.unmount()
  })

  it('选中项目（?business_node_id=项目）→ AS-40 的 business_node_id 等于该项目节点', async () => {
    primeAssetsApi()
    const wrapper = await mountAssetsPage({ business_node_id: PROJECT_A })

    const button = uploadButton(wrapper)
    expect(button.attributes('disabled'), '选中项目后应可上传').toBeUndefined()

    await uploadFirstFile(wrapper)

    // 用户在上传前就能看到落点，不用猜
    expect(wrapper.text()).toContain('素材将挂到：')
    expect(wrapper.text()).toContain('春季上新')
    // 核心守卫：落点是**选中的项目**，不是库根、不是品牌
    expect((await createAssetBody()).business_node_id).toBe(PROJECT_A)

    wrapper.unmount()
  })

  it('项目 chip 列的是 project 节点（不是品牌节点），且项目区不插品牌分组头', async () => {
    primeAssetsApi()
    const wrapper = await mountAssetsPage()

    // 项目区只列项目：品牌名不在这里出现（品牌由下拉表达，原型 `:1347` 也没有分组头）
    expect(projectChips(wrapper)).toEqual(['全部项目', '春季上新', '夏季上新'])
    expect(wrapper.findAll('.chip-group')).toHaveLength(0)

    wrapper.unmount()
  })

  it('点项目 chip 选中后上传 → 落点是该项目（chip 选择直接驱动 AS-40 的 business_node_id）', async () => {
    primeAssetsApi()
    const wrapper = await mountAssetsPage()

    const chip = wrapper.findAll('.chip-btn').find((candidate) => candidate.text() === '夏季上新')
    expect(chip, '应能点选「夏季上新」项目').toBeTruthy()
    await chip!.trigger('click')
    await flushPromises()

    await uploadFirstFile(wrapper)
    expect((await createAssetBody()).business_node_id).toBe(PROJECT_B)

    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 缺陷 D：品牌页「N 分类」只数根层（后端省略 parent_id = 只返根层），
// 所以文案与口径必须一致：写「分类」，不写「标签」。
// ---------------------------------------------------------------------------

interface CategoryQuery {
  libraryId: unknown
  hasParentId: boolean
}

function brandRow() {
  return {
    brand_id: BRAND,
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
  }
}

async function mountBrandsPage(categoryQueries: CategoryQuery[]) {
  getMock.mockImplementation(async (path: string, options?: { query?: Record<string, unknown> }) => {
    const query = options?.query ?? {}
    if (path === '/api/v1/asset/brands') {
      return { items: [brandRow()], next_cursor: null }
    }
    if (path === '/api/v1/asset/business-nodes') {
      return { items: nodesFixture, next_cursor: null }
    }
    if (path === '/api/v1/asset/assets') {
      return { items: [assetView(PROJECT_A), assetView(PROJECT_A)], next_cursor: null }
    }
    if (path === '/api/v1/asset/categories') {
      // 记录口径：有没有传 parent_id 决定后端只返根层还是返某一层的子级
      categoryQueries.push({
        libraryId: query.library_id,
        hasParentId: Object.prototype.hasOwnProperty.call(query, 'parent_id'),
      })
      // 后端契约：省略 parent_id 只返根层 → 这里只回 1 条根层分类（库内实况：aa / aa1）
      return {
        items: [
          {
            category_id: 'cat_aa',
            parent_id: null,
            name: 'aa',
            type_hint: null,
            sort_order: 0,
            depth: 0,
            path_revision: '1',
            business_node_id: PROJECT_A,
            revision: '1',
            created_at: '2026-12-01T00:00:00+00:00',
            updated_at: '2026-12-01T00:00:00+00:00',
          },
        ],
        next_cursor: null,
      }
    }
    throw new Error(`unexpected path ${path}`)
  })

  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.libraryId = 'lib-1'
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

  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  // 与 `fe-brands-layout` 一致：经 `router-view` 挂载（页面用了 `onBeforeRouteLeave`）
  const wrapper = mount(
    { template: '<router-view />' },
    { global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient: client }]] } },
  )
  await flushPromises()
  await flushPromises()
  return wrapper
}

describe('品牌页计数口径：分类只数根层，文案说「分类」不冒充「标签」', () => {
  it('分类请求不传 parent_id（= 只取根层），且行内文案是「N 分类」', async () => {
    const categoryQueries: CategoryQuery[] = []
    const wrapper = await mountBrandsPage(categoryQueries)

    expect(categoryQueries).toHaveLength(1)
    expect(categoryQueries[0]!.libraryId).toBe('lib-1')
    // 口径钉住：不传 parent_id 就是「只要根层」，这是后端契约（categories.py:139-147）
    expect(categoryQueries[0]!.hasParentId).toBe(false)

    const row = wrapper.findAll('.bm-proj')[0]
    expect(row, '应渲染出项目行').toBeTruthy()
    // 1 条根层分类 → 「1 分类」；叫「标签」会让人以为子层也算进来了
    expect(row!.find('.count').text()).toBe('2 素材 · 1 分类')

    wrapper.unmount()
  })
})
