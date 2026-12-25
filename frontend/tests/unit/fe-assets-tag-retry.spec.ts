/**
 * 多级标签面板（`AS-06`/`AS-07` 分类树）+ 解析重试（重放 `AS-16`）。
 *
 * 两条映射审计 ❌ 清单里的行为，断言的都**不是「点了没崩」**：
 *
 * 1. 「多级标签」必须**就地开面板**，不能是跳 `/brands` 的链接——`/brands`
 *    没有标签管理，跳过去是死路（台账 `UE-tag-01`）。
 * 2. 树上的「＋ 一级标签」/「＋子级」/「删除」必须真的发出带对字段的请求：
 *    `business_node_id`（分类的复合外键）、`parent_id`（子级）、
 *    `If-Match`（`AS-07` 的 CAS）与 `force`（子级上移语义）。
 * 3. 「重试」不是禁用占位：它先取**版本行**（素材行的 sha 在替换版本后不跟着变），
 *    再重放 `AS-16` `POST /api/v1/ai/assets/ingest`，并逐条如实显示受理结果。
 *    没有 `asset_manage` 时按钮必须 disabled 且 `title` 说明原因。
 */

import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import type {
  AssetVersionView,
  AssetView,
  BusinessNodeView,
  CategoryView,
  Page,
} from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'
import AssetsPage from '@/pages/assets/AssetsPage.vue'

const SHA = 'b'.repeat(64)

beforeAll(() => {
  const proto = window.HTMLDialogElement.prototype
  proto.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute('open', '')
  }
  proto.close = function close(this: HTMLDialogElement) {
    this.removeAttribute('open')
  }
})

function makeAsset(overrides: Partial<AssetView> = {}): AssetView {
  return {
    asset_id: 'asset-1',
    library_id: 'lib-1',
    business_node_id: 'node-proj',
    category_id: null,
    asset_type: 'image',
    file_key: 'asset/lib-1/a.png',
    sha256_hex: SHA,
    size_bytes: 2048,
    duration_sec: 0,
    status: 'ready',
    version: 3,
    uploader: 'acc-1',
    rights_status: 'cleared',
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
    current_version_id: 'ver-3',
    revision: '4',
    created_at: '2026-12-10T00:00:00Z',
    updated_at: '2026-12-10T00:00:00Z',
    ...overrides,
  }
}

function makeNode(overrides: Partial<BusinessNodeView> = {}): BusinessNodeView {
  return {
    node_id: 'node-root',
    library_id: 'lib-1',
    parent_node_id: null,
    node_type_code: 'library_root',
    display_name: '素材库根',
    profile_kind: null,
    asset_count: 0,
    attributes: {},
    sort_order: 0,
    revision: '1',
    tree_revision: '9',
    ...overrides,
  }
}

function makeCategory(overrides: Partial<CategoryView> = {}): CategoryView {
  return {
    category_id: 'cat-1',
    parent_id: null,
    name: '双十一',
    type_hint: null,
    sort_order: 0,
    depth: 0,
    path_revision: '1',
    business_node_id: 'node-proj',
    revision: '2',
    created_at: '2026-12-10T00:00:00Z',
    updated_at: '2026-12-10T00:00:00Z',
    ...overrides,
  }
}

function makeVersion(overrides: Partial<AssetVersionView> = {}): AssetVersionView {
  return {
    version_id: 'ver-3',
    asset_id: 'asset-1',
    version_no: 3,
    file_key: 'asset/lib-1/v3.png',
    sha256_hex: 'c'.repeat(64),
    size_bytes: 4096,
    mime: 'image/png',
    operator: 'acc-1',
    note: null,
    source_revision: '4',
    revision: '1',
    created_at: '2026-12-10T00:00:00Z',
    ...overrides,
  }
}

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock
const deleteMock = api.delete as unknown as Mock
const patchMock = api.patch as unknown as Mock

interface PrimeOptions {
  assets?: AssetView[]
  categories?: CategoryView[]
  versions?: AssetVersionView[]
}

function primeApi(options: PrimeOptions = {}): void {
  const nodes = [
    makeNode(),
    makeNode({
      node_id: 'node-proj',
      parent_node_id: 'node-root',
      node_type_code: 'project',
      display_name: '秋季新品',
    }),
  ]
  getMock.mockImplementation(async (path: string, opts: { query?: Record<string, unknown> } = {}) => {
    if (path === '/api/v1/asset/assets') {
      return { items: options.assets ?? [], next_cursor: null } satisfies Page<AssetView>
    }
    if (path === '/api/v1/asset/recycle-bin') {
      return { items: [], next_cursor: null } satisfies Page<AssetView>
    }
    if (path === '/api/v1/asset/business-nodes') {
      return { items: nodes, next_cursor: null }
    }
    if (path === '/api/v1/asset/categories') {
      const parent = (opts.query?.parent_id as string | undefined) ?? null
      const items = (options.categories ?? []).filter((item) => item.parent_id === parent)
      return { items, next_cursor: null } satisfies Page<CategoryView>
    }
    if (path.endsWith('/versions')) {
      return { items: options.versions ?? [], next_cursor: null } satisfies Page<AssetVersionView>
    }
    if (path.startsWith('/api/v1/asset/assets/')) {
      return (options.assets ?? [])[0] ?? makeAsset()
    }
    if (path === '/api/v1/asset/avatars') {
      return { items: [], next_cursor: null }
    }
    if (path === '/api/v1/asset/brands') {
      return { items: [], next_cursor: null }
    }
    throw new Error(`unexpected path ${path}`)
  })
}

async function mountAssetsPage(options: { capabilities?: string[] } = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.libraryId = 'lib-1'
  session.csrfToken = 'csrf-test'
  session.capabilities = options.capabilities ?? ['asset_manage', 'brand_profile']

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div />' } },
      { path: '/brands', component: { template: '<div />' } },
    ],
  })
  await router.push('/')

  const wrapper = mount(AssetsPage, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  await flushPromises()
  return { wrapper, router }
}

function findButton(wrapper: Awaited<ReturnType<typeof mountAssetsPage>>['wrapper'], label: string) {
  const found = wrapper.findAll('button').find((node) => node.text().includes(label))
  if (!found) {
    throw new Error(`找不到按钮「${label}」，现有：${wrapper.findAll('button').map((n) => n.text()).join(' | ')}`)
  }
  return found
}

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  postMock.mockReset()
  deleteMock.mockReset()
  patchMock.mockReset()
  vi.spyOn(console, 'warn').mockImplementation(() => undefined)
})

// ---------------------------------------------------------------------------
// 一、多级标签：就地开面板（不再跳 /brands）
// ---------------------------------------------------------------------------

describe('多级标签入口', () => {
  it('点「多级标签」打开面板，而不是跳 /brands', async () => {
    primeApi({ assets: [makeAsset()], categories: [makeCategory()] })
    const { wrapper, router } = await mountAssetsPage()

    // 入口必须是按钮：原来那个 <RouterLink to="/brands"> 就是死路
    const entry = findButton(wrapper, '多级标签')
    expect(entry.attributes('type')).toBe('button')

    await entry.trigger('click')
    await flushPromises()
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/')
    const dialog = wrapper.find('dialog[open]')
    expect(dialog.exists()).toBe(true)
    expect(dialog.text()).toContain('多级标签')
    // 树真的渲染出来了（面板不是空壳）
    expect(wrapper.find('[data-testid="tag-tree"]').text()).toContain('双十一')

    wrapper.unmount()
  })
})

describe('标签树写操作', () => {
  it('「＋ 一级标签」发 POST /categories，带 business_node_id 且 parent_id=null', async () => {
    primeApi({ assets: [makeAsset()], categories: [] })
    postMock.mockResolvedValue(makeCategory({ category_id: 'cat-new', name: '新季' }))
    const { wrapper } = await mountAssetsPage()

    await findButton(wrapper, '多级标签').trigger('click')
    await flushPromises()
    await flushPromises()

    await wrapper.find('[data-testid="tag-root-input"]').setValue('新季')
    await wrapper.find('[data-testid="tag-add-root"]').trigger('click')
    await flushPromises()

    expect(postMock).toHaveBeenCalledTimes(1)
    const [path, body] = postMock.mock.calls[0] as [string, Record<string, unknown>]
    expect(path).toBe('/api/v1/asset/categories')
    // 分类的复合外键要求「挂在某个业务节点上」，不传就是 500
    expect(body.business_node_id).toBe('node-proj')
    expect(body.parent_id).toBeNull()
    expect(body.name).toBe('新季')
    expect(typeof body.command_id).toBe('string')

    wrapper.unmount()
  })

  it('「＋子级」发 POST 且 parent_id 是当前节点', async () => {
    primeApi({ assets: [makeAsset()], categories: [makeCategory()] })
    postMock.mockResolvedValue(makeCategory({ category_id: 'cat-child', parent_id: 'cat-1', depth: 1 }))
    const { wrapper } = await mountAssetsPage()

    await findButton(wrapper, '多级标签').trigger('click')
    await flushPromises()
    await flushPromises()

    await wrapper.find('[data-testid="tag-add-child-cat-1"]').trigger('click')
    await wrapper.find('[data-testid="tag-child-input"]').setValue('预售')
    await flushPromises()
    await findButton(wrapper, '添加').trigger('click')
    await flushPromises()

    const [, body] = postMock.mock.calls[0] as [string, Record<string, unknown>]
    expect(body.parent_id).toBe('cat-1')
    // 子级与父级必须同节点
    expect(body.business_node_id).toBe('node-proj')
    expect(body.name).toBe('预售')

    wrapper.unmount()
  })

  it('删除带 If-Match + force，并在确认文案里说明「子级上移」而不是「一起删」', async () => {
    primeApi({ assets: [makeAsset()], categories: [makeCategory()] })
    deleteMock.mockResolvedValue({ category_id: 'cat-1', deleted: true, force: true })
    const { wrapper } = await mountAssetsPage()

    await findButton(wrapper, '多级标签').trigger('click')
    await flushPromises()
    await flushPromises()

    await wrapper.find('[data-testid="tag-del-cat-1"]').trigger('click')
    await flushPromises()
    const confirm = wrapper.find('[data-testid="tag-delete-confirm"]')
    expect(confirm.text()).toContain('子级会上移一级')
    expect(confirm.text()).toContain('物理删除')

    await findButton(wrapper, '确认删除').trigger('click')
    await flushPromises()

    expect(deleteMock).toHaveBeenCalledTimes(1)
    const [path, options] = deleteMock.mock.calls[0] as [
      string,
      { query?: Record<string, unknown>; headers?: Record<string, string> },
    ]
    expect(path).toBe('/api/v1/asset/categories/cat-1')
    // AS-07 的 CAS：不带 If-Match 会被后端拒（或删掉别人刚改的行）
    expect(options.headers?.['If-Match']).toBe('2')
    expect(options.query?.force).toBe(true)

    wrapper.unmount()
  })

  it('新增失败原样显示服务端 message，并把错误码换成人话', async () => {
    primeApi({ assets: [makeAsset()], categories: [] })
    postMock.mockRejectedValue(
      new ApiError({
        kind: 'http',
        httpStatus: 409,
        code: 'E0005',
        message: '同一父级下已有同名标签',
        traceId: 'trace-tag',
      }),
    )
    const { wrapper } = await mountAssetsPage()

    await findButton(wrapper, '多级标签').trigger('click')
    await flushPromises()
    await flushPromises()
    await wrapper.find('[data-testid="tag-root-input"]').setValue('双十一')
    await wrapper.find('[data-testid="tag-add-root"]').trigger('click')
    await flushPromises()

    const error = wrapper.find('[data-testid="tag-error"]')
    expect(error.text()).toContain('同一父级下已有同名标签')

    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 二、项目标签写入（PATCH 真的带上 project_tags + If-Match）
// ---------------------------------------------------------------------------

describe('项目标签勾选', () => {
  it('勾选后 PATCH body 含 project_tags，If-Match 用当前 revision', async () => {
    const asset = makeAsset({ project_tags: ['双十一'], revision: '4' })
    primeApi({ assets: [asset], categories: [makeCategory()] })
    patchMock.mockResolvedValue(makeAsset({ project_tags: ['双十一', '预售'], revision: '5' }))
    const { wrapper } = await mountAssetsPage()

    await findButton(wrapper, '查看').trigger('click')
    await flushPromises()
    await flushPromises()

    // 详情面板里的项目标签 chip 带 `aria-pressed`（筛选条的 chip 没有，
    // 按文本找会点错——第一版就点到了筛选条，PATCH 一次都没发）
    const chip = wrapper
      .findAll('button[aria-pressed]')
      .find((node) => node.text().trim() === '双十一')
    expect(chip, '详情面板里没有「双十一」chip').toBeTruthy()
    await chip!.trigger('click')
    await flushPromises()
    await findButton(wrapper, '保存元数据').trigger('click')
    await flushPromises()

    expect(patchMock).toHaveBeenCalledTimes(1)
    const [path, body, options] = patchMock.mock.calls[0] as [
      string,
      Record<string, unknown>,
      { headers?: Record<string, string> },
    ]
    expect(path).toBe('/api/v1/asset/assets/asset-1')
    // 取消勾选后 = 空数组，不是 null（JSON NOT NULL 列）
    expect(body.project_tags).toEqual([])
    expect(options.headers?.['If-Match']).toBe('4')

    wrapper.unmount()
  })

  /**
   * 台账 `UE-verify-05`：候选池原来只由「已加载素材的标签汇总 + 当前选中」拼成，
   * 候选为空时取消勾选会让 chip 直接消失——用户看到的不是「取消了」而是「标签没了」，
   * 想再选回来只能重新打字。
   */
  it('取消勾选后 chip 仍留在候选里（不选中 ≠ 不存在）', async () => {
    const asset = makeAsset({ project_tags: ['双十一'], revision: '4' })
    primeApi({ assets: [asset], categories: [makeCategory()] })
    const { wrapper } = await mountAssetsPage()

    await findButton(wrapper, '查看').trigger('click')
    await flushPromises()
    await flushPromises()

    const chips = () =>
      wrapper.findAll('button[aria-pressed]').filter((node) => node.text().trim() === '双十一')
    expect(chips().length, '详情面板里应有「双十一」chip').toBe(1)

    await chips()[0]!.trigger('click')
    await flushPromises()

    expect(chips().length, '取消勾选不该把 chip 一起删掉').toBe(1)
    expect(chips()[0]!.attributes('aria-pressed')).toBe('false')
    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 三、解析重试：重放 AS-16
// ---------------------------------------------------------------------------

describe('解析重试', () => {
  it('行内「重试」先取版本行、再重放 AS-16，body 用版本行的 sha 而不是素材行的', async () => {
    const asset = makeAsset({ asset_id: 'asset-9', status: 'failed', version: 3, error_code: 'E0500' })
    primeApi({ assets: [asset], versions: [makeVersion()] })
    postMock.mockResolvedValue({
      task_id: 'par_new',
      run_id: 'run_new',
      owner_service: 'asset',
      status: 'queued',
      run_status: 'queued',
      asset_uid: 'asset-9',
      asset_id: 'asset-9',
      asset_version_id: 'ver-3',
      stages: [],
      status_url: '/api/v1/asset/runs/run_new',
      events_url: '/api/v1/asset/runs/run_new/events',
    })
    const { wrapper } = await mountAssetsPage()

    await wrapper.find('[data-testid="asset-retry-asset-9"]').trigger('click')
    await flushPromises()
    await flushPromises()

    const versionCall = getMock.mock.calls.find((call) =>
      String(call[0]).endsWith('/assets/asset-9/versions'),
    )
    expect(versionCall, '必须重新取版本行').toBeTruthy()

    expect(postMock).toHaveBeenCalledTimes(1)
    const [path, body] = postMock.mock.calls[0] as [string, Record<string, unknown>]
    expect(path).toBe('/api/v1/ai/assets/ingest')
    expect(body.object_key).toBe('asset/lib-1/v3.png')
    // 版本行的 sha（c*64），不是素材行上的 b*64：替换过版本时后者是旧值，会被 409
    expect(body.sha256).toBe('c'.repeat(64))
    expect(body.asset_version_no).toBe(3)
    expect(typeof body.command_id).toBe('string')

    await flushPromises()
    expect(wrapper.find('[data-testid="retry-summary"]').text()).toContain('受理 1 条')
    expect(wrapper.text()).toContain('par_new')

    wrapper.unmount()
  })

  it('「重试全部失败」逐条串行，失败条目如实显示错误码', async () => {
    const a1 = makeAsset({ asset_id: 'asset-a', status: 'failed' })
    const a2 = makeAsset({ asset_id: 'asset-b', status: 'failed' })
    primeApi({ assets: [a1, a2], versions: [makeVersion()] })
    postMock
      .mockResolvedValueOnce({
        task_id: 'par_1',
        run_id: 'run_1',
        owner_service: 'asset',
        status: 'queued',
        run_status: 'queued',
        asset_uid: 'asset-a',
        asset_id: 'asset-a',
        asset_version_id: 'ver-3',
        stages: [],
        status_url: '',
        events_url: '',
      })
      .mockRejectedValueOnce(
        new ApiError({
          kind: 'http',
          httpStatus: 422,
          code: 'E0001',
          message: '这个文件还没通过对象校验，重新上传后再重试',
          traceId: 'trace-422',
        }),
      )
    const { wrapper } = await mountAssetsPage()

    await findButton(wrapper, '重试全部失败').trigger('click')
    await flushPromises()
    await flushPromises()

    // 串行两次，不是并发一把梭
    expect(postMock).toHaveBeenCalledTimes(2)
    const summary = wrapper.find('[data-testid="retry-summary"]').text()
    expect(summary).toContain('受理 1 条')
    expect(summary).toContain('未受理 1 条')
    expect(wrapper.text()).toContain('这个文件还没通过对象校验')
    // 正文是人话 + 服务端 message；原始码（E0001）不再上屏、也不再进 title
    const bad = wrapper.findAll('.retry-outcomes li.bad')
    expect(bad.length).toBe(1)
    expect(wrapper.text()).not.toContain('E0001')
    expect(bad[0]?.attributes('title') ?? '').not.toContain('E0001')

    wrapper.unmount()
  })

  it('没有素材管理能力时按钮 disabled，title 说明真实原因（不露能力码）', async () => {
    primeApi({ assets: [makeAsset({ asset_id: 'asset-c', status: 'failed' })] })
    const { wrapper } = await mountAssetsPage({ capabilities: [] })

    const row = wrapper.find('[data-testid="asset-retry-asset-c"]')
    expect(row.attributes('disabled')).toBeDefined()
    expect(row.attributes('title')).toContain('素材管理能力')
    expect(row.attributes('title')).not.toContain('asset_manage')

    const all = findButton(wrapper, '重试全部失败')
    expect(all.attributes('disabled')).toBeDefined()
    expect(all.attributes('title')).toContain('素材管理能力')

    wrapper.unmount()
  })
})

/**
 * 原型 `SparkRise(2).html:1376` 的「解析任务列表」只有标题 + 副题 + 行内按钮，
 * **没有**面向开发者的实现说明。这两段（重试机制说明、「统计与表格基于…」）
 * 是本地自造文案，用户明确要求按原型去掉。
 */
describe('解析任务列表不摆开发者实现说明（原型无此文案）', () => {
  it('没有「重试 = 重放 AS-16…」与「统计与表格基于…」两段', async () => {
    primeApi({ assets: [makeAsset({ status: 'failed', error_code: 'E3001' })] })
    const { wrapper } = await mountAssetsPage()
    const text = wrapper.text()

    expect(text).not.toContain('重放 AS-16 入库接单')
    expect(text).not.toContain('统计与表格基于')
    expect(wrapper.find('[data-testid="retry-mechanism"]').exists()).toBe(false)
    // 重试按钮的 title 同样是给用户看的话：不露 AS-16 / object_key / sha256 / 幂等
    const titles = wrapper.findAll('[title]').map((node) => node.attributes('title') ?? '')
    expect(titles.some((title) => title.includes('重新解析'))).toBe(true)
    for (const title of titles) {
      expect(title).not.toMatch(/AS-16|object_key|sha256|幂等|阶段缓存/)
    }
    // 原型有的仍在：标题 + 三态副题 + 重试按钮
    expect(text).toContain('解析任务列表')
    expect(text).toContain('解析成功后自动写入 RAG 向量库')
    expect(text).toContain('重试全部失败 (1)')
    wrapper.unmount()
  })
})
