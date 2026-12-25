/**
 * 发现爆款抽屉（`fe-market-discovery`，W3 / C4；覆盖 62 F1/F2 与 UI-1/UI-3/UI-4 的 W3 子集）。
 *
 * 钉住这些容易回退的事：
 * 1. 抽屉可访问性：`role=dialog aria-modal`、打开聚焦、`Esc` 关闭、`Tab` 循环、焦点回归触发按钮；
 * 2. 能力降级（403/超时）只影响新入口（抽屉内说明 + 重试），页面原有三种导入方式照旧；
 * 3. 能力决定控件：无关键词不渲染排序/粉丝筛选并有说明；缺 `follower_count` 不渲染；
 * 4. 确认卡：未确认不 POST；确认后 body 含 `purpose/kind/quote(0)/confirmed`；`filters` 只在填写后出现；
 * 5. 翻页：第 2 页 3 条重复 → 列表无重复 + 「已隐藏 3 条重复作品」+ 不自动翻页；
 * 6. 带入拆解（F2）：仅规范同 ID 抖音链接优先、否则规范 URL（非抖音/异 ID/evil 链接不被采用）；
 *    草稿已有链接先二次确认；带入 0 次 VR-01；填入后导入的 `source_url` 作品 ID === 候选 `content_id`；
 *    非纯数字/非抖音禁用并说明原因；手改非抖音或不一致链接被绑定校验阻断；
 * 7. 过期 / 暂停 / 429；重复点击只 1 次 POST；重试复用同一幂等键；缺字段显示 `—` 不补 0。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { DOMWrapper } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { queryClient } from '@/app/providers/query'
import { useContextStore } from '@/app/providers/context'
import { useSessionStore } from '@/app/providers/session'
import ViralPage from '@/pages/viral/ViralPage.vue'
import { ApiError } from '@/shared/api/errors'
import type {
  MarketCapabilitiesView,
  MarketCapabilityPlatform,
  MarketContent,
  MarketQueryAccepted,
  MarketQueryView,
  ViralRunAccepted,
} from '@/shared/api/types'

import {
  makeAccepted,
  makeCapabilities,
  makeCapPlatform,
  makeContent,
  makeEvidence,
  makeMetricItem,
  makeSession,
  makeView,
} from './market-fixtures'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock

const FUTURE = '2099-01-01T00:00:00Z'
const PAST = '2020-01-01T00:00:00Z'
const CAP_PATH = '/api/v1/insight/market-capabilities'
const QUERY_PATH = '/api/v1/insight/market-queries'
const VIRAL_ITEMS_PATH = '/api/v1/viral/viral-items'
const RANKING_ONLY_NOTICE = '未填关键词时走热门榜单：不支持排序与筛选'
const PILOT_COST_NOTE = '试点期不扣客户点数（供应商积分另记）'

// ---------------------------------------------------------------------------
// 后端夹具（与 fe06c-viral 的 mock 方式保持一致：只 mock `@/app/providers/http`）
// ---------------------------------------------------------------------------

function discoveryCapabilities(
  overrides: Partial<MarketCapabilityPlatform> = {},
): MarketCapabilitiesView {
  return makeCapabilities({
    purpose: 'discovery',
    expires_at: FUTURE,
    platforms: [
      makeCapPlatform({
        capabilities: ['search_content', 'get_content', 'get_ranking'],
        filters: ['keyword', 'category_id', 'window', 'follower_count', 'digg', 'durations'],
        sorts: ['digg_count', 'comment_count', 'share_count'],
        metrics: ['views', 'likes', 'comments', 'favorites', 'shares'],
        ...overrides,
      }),
    ],
  })
}

function businessNode() {
  return {
    node_id: 'node-1',
    library_id: 'lib-1',
    parent_node_id: null,
    node_type_code: 'campaign',
    display_name: '双十一',
    profile_kind: null,
    attributes: {},
    sort_order: 0,
    revision: '1',
    tree_revision: '1',
  }
}

function makeRunAccepted(): ViralRunAccepted {
  return {
    owner_service: 'viral',
    run_id: 'run-imp-1',
    command_id: 'run:viral-import-key-00000001',
    status_url: '/api/v1/viral/runs/run-imp-1',
    events_url: '/api/v1/viral/runs/run-imp-1/events',
    status: 'queued',
    revision: '2',
  }
}

function runSnapshot() {
  return {
    owner_service: 'viral',
    run_id: 'run-imp-1',
    status: 'succeeded',
    run_type: 'viral_analyze',
    stage: null,
    progress: 100,
    last_event_seq: '1',
    revision: '3',
    error_code: null,
    terminal: true,
    created_at: '2026-12-21T01:00:00Z',
    updated_at: '2026-12-21T01:00:01Z',
  }
}

function contentWith(id: string, overrides: Partial<MarketContent> = {}): MarketContent {
  return makeContent({ content_id: id, ...overrides })
}

/** 与后端 C3 写入 `coverage` 的形状一致（分页/去重/顺序/样本标记）。 */
function coverageOf(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    items: 1,
    calls: 1,
    page: 1,
    duplicates_dropped: 0,
    provider_order: 'provider_default',
    total_known: false,
    sample_bias: false,
    ...overrides,
  }
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

let capabilitiesHandler: () => Promise<unknown>
let queryViews: Record<string, () => Promise<MarketQueryView>>
let currentWrapper: { unmount(): void } | null = null

function marketPosts(): unknown[][] {
  return postMock.mock.calls.filter((call) => call[0] === QUERY_PATH)
}

function viralPosts(): unknown[][] {
  return postMock.mock.calls.filter((call) => call[0] === VIRAL_ITEMS_PATH)
}

function queryGets(): string[] {
  return getMock.mock.calls
    .map((call) => String(call[0]))
    .filter((path) => path.startsWith(`${QUERY_PATH}/`))
}

/** 市场查询 POST 的桩：登记 query_id 的视图；VR-01 仍回 202 受理回执。 */
function primeMarketQuery(
  view: MarketQueryView,
  accepted: MarketQueryAccepted = makeAccepted({ query_id: view.query_id, expires_at: FUTURE }),
): void {
  queryViews[view.query_id] = async () => view
  postMock.mockImplementation(async (path: string) => {
    if (path === QUERY_PATH) {
      return accepted
    }
    if (path === VIRAL_ITEMS_PATH) {
      return makeRunAccepted()
    }
    throw new Error(`unexpected POST ${path}`)
  })
}

// ---------------------------------------------------------------------------
// 挂载与交互工具
// ---------------------------------------------------------------------------

async function settle(): Promise<void> {
  await vi.advanceTimersByTimeAsync(0)
  await flushPromises()
  await vi.advanceTimersByTimeAsync(0)
  await flushPromises()
}

async function tick(ms = 2000): Promise<void> {
  await vi.advanceTimersByTimeAsync(ms)
  await flushPromises()
  await settle()
}

function baseSession(): void {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.accountId = 'acc-1'
  session.tenantId = 'tenant-1'
  session.workspaceId = 'ws-1'
  session.libraryId = 'lib-1'
  session.capabilities = ['content_edit', 'plan_manage', 'data_view_export']
  session.csrfToken = 'csrf-test-token'
}

async function mountPage() {
  baseSession()
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'home', component: { template: '<div />' } },
      { path: '/viral', name: 'viral', component: ViralPage },
    ],
  })
  await router.push({ path: '/viral' })
  const wrapper = mount(ViralPage, {
    global: { plugins: [router, [VueQueryPlugin, { queryClient }]] },
    attachTo: document.body,
  })
  currentWrapper = wrapper
  await settle()
  await settle()
  return wrapper
}

async function openDrawer(wrapper: Awaited<ReturnType<typeof mountPage>>) {
  await wrapper.get('[data-testid="viral-open-discovery"]').trigger('click')
  await settle()
  await settle()
  return wrapper.get('[data-testid="market-discovery-dialog"]')
}

/** `get()` 的返回类型（VTU：`get` 一定命中，所以没有 `exists`）；`find()` 的返回值也可赋给它。 */
type DialogRoot = Omit<DOMWrapper<Element>, 'exists'>

interface ButtonLike {
  text(): string
  trigger(event: string): Promise<void>
  attributes(name: string): string | undefined
}

function findButton(buttons: ButtonLike[], text: string): ButtonLike {
  const hit = buttons.find((button) => button.text().includes(text))
  if (!hit) {
    throw new Error(`button not found: ${text}`)
  }
  return hit
}

function inputByLabel(root: DialogRoot, labelText: string): DialogRoot {
  const label = root.findAll('label').find((item) => item.text().trim() === labelText)
  if (!label) {
    throw new Error(`label not found: ${labelText}`)
  }
  const forId = label.attributes('for')
  if (!forId) {
    throw new Error(`label without for: ${labelText}`)
  }
  return root.get(`#${forId}`)
}

/** 走一遍完整确认流：填关键词 → 查询 → 勾选确认 → 确认并 POST → 轮询一次 GET。 */
async function runDiscovery(dialog: DialogRoot, keyword = '咖啡'): Promise<void> {
  await inputByLabel(dialog, '关键词').setValue(keyword)
  await settle()
  await findButton(dialog.findAll('button'), '查询').trigger('click')
  await settle()
  const confirm = dialog.get('[data-testid="md-confirm"]')
  await confirm.get('input[type="checkbox"]').setValue(true)
  await settle()
  await findButton(confirm.findAll('button'), '确认并发起查询').trigger('click')
  await settle()
  await tick(2000)
}

beforeEach(() => {
  // 只假造 setTimeout/clearTimeout：`flushPromises` 依赖的 setImmediate 保持真实
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  queryClient.clear()
  getMock.mockReset()
  postMock.mockReset()
  capabilitiesHandler = async () => discoveryCapabilities()
  queryViews = {}
  getMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/asset/business-nodes') {
      return { items: [businessNode()], next_cursor: null }
    }
    if (path === VIRAL_ITEMS_PATH) {
      return { items: [], next_cursor: null }
    }
    if (path.startsWith('/api/v1/viral/runs/')) {
      return runSnapshot()
    }
    if (path === CAP_PATH) {
      return capabilitiesHandler()
    }
    if (path.startsWith(`${QUERY_PATH}/`)) {
      const id = decodeURIComponent(path.slice(QUERY_PATH.length + 1))
      const handler = queryViews[id]
      if (!handler) {
        throw new Error(`unexpected query id: ${id}`)
      }
      return handler()
    }
    throw new Error(`unexpected GET ${path}`)
  })
  postMock.mockImplementation(async (path: string) => {
    if (path === VIRAL_ITEMS_PATH) {
      return makeRunAccepted()
    }
    throw new Error(`unexpected POST ${path}`)
  })
})

afterEach(() => {
  currentWrapper?.unmount()
  currentWrapper = null
  vi.useRealTimers()
})

// ---------------------------------------------------------------------------

describe('抽屉打开/关闭与可访问性', () => {
  it('role=dialog aria-modal；打开聚焦抽屉内；Esc 关闭后焦点回到触发按钮', async () => {
    const wrapper = await mountPage()
    const trigger = wrapper.get('[data-testid="viral-open-discovery"]')
    await trigger.trigger('click')
    await settle()
    await settle()

    const dialog = wrapper.get('[data-testid="market-discovery-dialog"]')
    expect(dialog.attributes('role')).toBe('dialog')
    expect(dialog.attributes('aria-modal')).toBe('true')
    expect(dialog.attributes('aria-labelledby')).toBe('md-title')
    expect(wrapper.get('#md-title').text()).toBe('发现爆款')
    expect(dialog.element.contains(document.activeElement)).toBe(true)

    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await settle()
    await settle()
    expect(wrapper.find('[data-testid="market-discovery-dialog"]').exists()).toBe(false)
    expect(document.activeElement).toBe(trigger.element)
  })

  it('Tab 在抽屉内循环（末→首、首→末）；「关闭」按钮同样关闭并把焦点交回触发按钮', async () => {
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)

    const focusables = dialog.findAll(
      'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled])',
    )
    expect(focusables.length).toBeGreaterThan(2)
    const first = focusables[0]!.element as HTMLElement
    const last = focusables[focusables.length - 1]!.element as HTMLElement

    last.focus()
    expect(document.activeElement).toBe(last)
    await dialog.trigger('keydown', { key: 'Tab' })
    expect(document.activeElement).toBe(first)

    first.focus()
    await dialog.trigger('keydown', { key: 'Tab', shiftKey: true })
    expect(document.activeElement).toBe(last)

    await wrapper.get('[data-testid="md-close"]').trigger('click')
    await settle()
    await settle()
    expect(wrapper.find('[data-testid="market-discovery-dialog"]').exists()).toBe(false)
    expect(document.activeElement).toBe(wrapper.get('[data-testid="viral-open-discovery"]').element)
  })

  it('状态区 role=status + aria-live，错误 role=alert，确认区费用文案含点数/积分（UI-4）', async () => {
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)

    const status = dialog.get('[data-testid="md-status"]')
    expect(status.attributes('role')).toBe('status')
    expect(status.attributes('aria-live')).toBe('polite')
    expect(status.text().length).toBeGreaterThan(0)

    await inputByLabel(dialog, '关键词').setValue('咖啡')
    await settle()
    await findButton(dialog.findAll('button'), '查询').trigger('click')
    await settle()
    const confirm = dialog.get('[data-testid="md-confirm"]')
    expect(confirm.text()).toContain('点数')
    expect(confirm.text()).toContain('积分')

    // 字段错误用 role=alert 播报（不只靠颜色）
    await inputByLabel(dialog, '关键词').setValue('')
    await findButton(dialog.findAll('button'), '查询').trigger('click')
    await settle()
    expect(dialog.find('[role="alert"]').exists()).toBe(true)
    wrapper.unmount()
  })
})

describe('能力降级只影响新入口（UI-1）', () => {
  it('能力 403 → 抽屉内说明 + 「重试」，重试后恢复；页面原有三种导入方式照旧可用', async () => {
    let capabilityCalls = 0
    capabilitiesHandler = async () => {
      capabilityCalls += 1
      throw new ApiError({ kind: 'http', httpStatus: 403, code: 'E0003', message: 'forbidden' })
    }
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)

    const unavailable = dialog.get('[data-testid="md-unavailable"]')
    expect(unavailable.text()).toContain('没有市场数据权限')
    // 查询区不渲染，也没有任何市场 POST
    expect(dialog.findAll('button').some((button) => button.text().includes('查询'))).toBe(false)
    expect(marketPosts()).toHaveLength(0)

    // 重试：能力恢复后查询区出现
    capabilitiesHandler = async () => {
      capabilityCalls += 1
      return discoveryCapabilities()
    }
    await findButton(unavailable.findAll('button'), '重试').trigger('click')
    await settle()
    await settle()
    expect(capabilityCalls).toBe(2)
    expect(dialog.find('[data-testid="md-unavailable"]').exists()).toBe(false)
    expect(dialog.findAll('button').some((button) => button.text().includes('查询'))).toBe(true)

    // 关闭抽屉：页面原有导入三方式不受影响，且能照常发 VR-01
    await wrapper.get('[data-testid="md-close"]').trigger('click')
    await settle()
    expect(wrapper.findAll('[role="tab"]').map((tab) => tab.text())).toEqual([
      '爆款链接',
      '上传视频',
      '粘贴文案',
    ])
    await wrapper.get('#viral-compliance').setValue(true)
    await wrapper.get('#viral-link').setValue('https://www.douyin.com/video/7300000000000000000')
    await settle()
    await findButton(wrapper.findAll('button'), '导入并拆解').trigger('click')
    await settle()
    await settle()
    expect(viralPosts()).toHaveLength(1)
    expect(marketPosts()).toHaveLength(0)
  })

  it('能力加载超时 → 抽屉内写明超时且可重试', async () => {
    capabilitiesHandler = async () => {
      throw new ApiError({ kind: 'network', message: 'timeout' })
    }
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    const unavailable = dialog.get('[data-testid="md-unavailable"]')
    expect(unavailable.text()).toContain('市场能力加载超时')
    expect(unavailable.findAll('button').some((button) => button.text().includes('重试'))).toBe(true)
    expect(marketPosts()).toHaveLength(0)
  })
})

describe('能力决定控件：无关键词不渲染排序/筛选', () => {
  it('无关键词：排序与粉丝/点赞/时长筛选不渲染 + 有「热门榜单」说明；填关键词后出现', async () => {
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    const labels = () => dialog.findAll('label').map((label) => label.text().trim())

    expect(dialog.get('[data-testid="md-ranking-notice"]').text()).toBe(RANKING_ONLY_NOTICE)
    expect(labels()).toContain('关键词')
    expect(labels()).not.toContain('粉丝区间')
    expect(labels()).not.toContain('点赞区间')
    expect(labels()).not.toContain('视频时长')
    expect(labels()).not.toContain('排序方式')

    await inputByLabel(dialog, '关键词').setValue('咖啡')
    await settle()
    expect(dialog.find('[data-testid="md-ranking-notice"]').exists()).toBe(false)
    expect(labels()).toContain('粉丝区间')
    expect(labels()).toContain('点赞区间')
    expect(labels()).toContain('视频时长')
    expect(labels()).toContain('排序方式')
  })

  it('能力未声明 follower_count：即使有关键词也不渲染粉丝区间，请求体不带 filters（UI-1）', async () => {
    capabilitiesHandler = async () =>
      discoveryCapabilities({ filters: ['keyword', 'category_id', 'window'] })
    primeMarketQuery(makeView({ items: [contentWith('7300000000000000041')], expires_at: FUTURE }))
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)

    await inputByLabel(dialog, '关键词').setValue('咖啡')
    await settle()
    const labels = dialog.findAll('label').map((label) => label.text().trim())
    expect(labels).toContain('关键词')
    expect(labels).toContain('排序方式')
    expect(labels).not.toContain('粉丝区间')
    expect(labels).not.toContain('点赞区间')
    expect(labels).not.toContain('视频时长')

    await runDiscovery(dialog)
    expect(marketPosts()).toHaveLength(1)
    const [, body] = marketPosts()[0] as [string, Record<string, unknown>]
    expect(body.filters).toBeUndefined()
  })

  it('有关键词选了排序后清空关键词 → 残留排序不阻断确认卡，请求体不带 sort', async () => {
    primeMarketQuery(makeView({ items: [contentWith('7300000000000000042')], expires_at: FUTURE }))
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)

    await inputByLabel(dialog, '关键词').setValue('咖啡')
    await inputByLabel(dialog, '类目').setValue('cat-1')
    await inputByLabel(dialog, '排序方式').setValue('digg_count')
    await settle()
    // 清空关键词：排序控件隐藏、走热门榜单，但草稿里仍保留 sort=digg_count
    await inputByLabel(dialog, '关键词').setValue('')
    await settle()
    expect(dialog.findAll('label').map((label) => label.text().trim())).not.toContain('排序方式')
    expect(dialog.get('[data-testid="md-ranking-notice"]').text()).toBe(RANKING_ONLY_NOTICE)

    await findButton(dialog.findAll('button'), '查询').trigger('click')
    await settle()
    const confirm = dialog.get('[data-testid="md-confirm"]')
    expect(confirm.text()).toContain('类目 cat-1')
    expect(confirm.text()).not.toContain('排序')
    expect(dialog.find('[role="alert"]').exists()).toBe(false)

    await confirm.get('input[type="checkbox"]').setValue(true)
    await settle()
    await findButton(confirm.findAll('button'), '确认并发起查询').trigger('click')
    await settle()
    const posts = marketPosts()
    expect(posts).toHaveLength(1)
    const [, body] = posts[0] as [string, Record<string, unknown>]
    expect(body.category_id).toBe('cat-1')
    expect(body.sort).toBeUndefined()
  })
})

describe('确认卡：未确认不 POST；确认后请求体与契约一致', () => {
  it('未确认（未勾选）不发 POST；确认后 body 含 purpose/kind/quote(0)/confirmed，且 filters 不出现', async () => {
    primeMarketQuery(makeView({ items: [contentWith('7300000000000000001')], expires_at: FUTURE }))
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)

    await inputByLabel(dialog, '关键词').setValue('咖啡')
    await settle()
    await findButton(dialog.findAll('button'), '查询').trigger('click')
    await settle()

    const confirm = dialog.get('[data-testid="md-confirm"]')
    expect(confirm.text()).toContain('确认本次市场查询')
    expect(confirm.text()).toContain('平台：抖音')
    expect(confirm.text()).toContain('用途：发现')
    expect(confirm.text()).toContain('查询类型：关键词/类目检索')
    expect(confirm.text()).toContain('关键词「咖啡」')
    expect(confirm.text()).not.toContain('粉丝区间')
    expect(dialog.text()).toContain(PILOT_COST_NOTE)

    // 未勾选 → 确认按钮禁用；点它也不会有 POST
    const confirmButton = findButton(confirm.findAll('button'), '确认并发起查询')
    expect(confirmButton.attributes('disabled')).toBeDefined()
    await confirmButton.trigger('click')
    await settle()
    expect(marketPosts()).toHaveLength(0)

    await confirm.get('input[type="checkbox"]').setValue(true)
    await settle()
    await findButton(confirm.findAll('button'), '确认并发起查询').trigger('click')
    await settle()

    const posts = marketPosts()
    expect(posts).toHaveLength(1)
    const [, body, options] = posts[0] as [
      string,
      Record<string, unknown>,
      { idempotencyKey: string },
    ]
    expect(body.platform).toBe('douyin')
    expect(body.purpose).toBe('discovery')
    expect(body.kind).toBe('content_search')
    expect(body.quote).toMatchObject({
      quote_id: 'insight.market_query',
      action: 'insight.market_query',
      cost_points: 0,
    })
    expect(body.confirmed).toBe(true)
    expect(body.keyword).toBe('咖啡')
    expect(body.filters).toBeUndefined()
    expect(body.cursor_ref).toBeUndefined()
    expect(options.idempotencyKey.length).toBeGreaterThan(0)

    // 轮询到完成后：结果卡渲染 + 费用文案
    await tick(2000)
    expect(queryGets()).toEqual([`${QUERY_PATH}/q-1`])
    expect(dialog.findAll('article.market-card')).toHaveLength(1)
    expect(dialog.text()).toContain('试点期不扣客户点数（供应商积分另记）')
    expect(dialog.text()).toContain('客户点数：0 点（试点期不向客户扣点）')
  })

  it('填写粉丝区间后：确认卡显示外发条件，POST body.filters 才出现', async () => {
    primeMarketQuery(makeView({ items: [], expires_at: FUTURE }))
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)

    await inputByLabel(dialog, '关键词').setValue('咖啡')
    await inputByLabel(dialog, '粉丝区间').setValue('1000-50000')
    await settle()
    await findButton(dialog.findAll('button'), '查询').trigger('click')
    await settle()

    const confirm = dialog.get('[data-testid="md-confirm"]')
    expect(confirm.text()).toContain('粉丝区间 1000-50000')
    await confirm.get('input[type="checkbox"]').setValue(true)
    await settle()
    await findButton(confirm.findAll('button'), '确认并发起查询').trigger('click')
    await settle()

    const [, body] = marketPosts()[0] as [string, Record<string, unknown>]
    expect(body.filters).toEqual({ follower_count: '1000-50000' })
  })

  it('关键词与类目都空 → 点「查询」只出字段错误，不打开确认卡、不发 POST', async () => {
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    await findButton(dialog.findAll('button'), '查询').trigger('click')
    await settle()
    expect(dialog.find('[data-testid="md-confirm"]').exists()).toBe(false)
    expect(dialog.text()).toContain('关键词与类目至少填写一项')
    expect(marketPosts()).toHaveLength(0)
  })

  it('粉丝区间 min>max → 字段错误（role=alert）且不打开确认卡', async () => {
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    await inputByLabel(dialog, '关键词').setValue('咖啡')
    await inputByLabel(dialog, '粉丝区间').setValue('500-100')
    await settle()
    await findButton(dialog.findAll('button'), '查询').trigger('click')
    await settle()
    expect(dialog.find('[data-testid="md-confirm"]').exists()).toBe(false)
    expect(dialog.text()).toContain('粉丝区间最小值不能大于最大值')
    expect(dialog.find('[role="alert"]').exists()).toBe(true)
    expect(marketPosts()).toHaveLength(0)
  })
})

describe('翻页：跨页去重、只按点击翻页', () => {
  it('不自动翻页；点「下一页」后才 POST（cursor_ref + confirmed）；第 2 页 3 条重复 → 列表无重复 + 已隐藏 3 条重复作品', async () => {
    const page1 = [contentWith('7300000000000000001'), contentWith('7300000000000000002'), contentWith('7300000000000000003')]
    const page2 = [
      contentWith('7300000000000000001'),
      contentWith('7300000000000000002'),
      contentWith('7300000000000000003'),
      contentWith('7300000000000000004'),
    ]
    const firstView = makeView({
      query_id: 'q-1',
      items: page1,
      next_cursor: 'mkt_page1.token',
      expires_at: FUTURE,
      coverage: coverageOf({ items: 3, page: 1 }),
    })
    const secondView = makeView({
      query_id: 'q-2',
      items: page2,
      next_cursor: null,
      expires_at: FUTURE,
      coverage: coverageOf({ items: 4, page: 2 }),
    })
    queryViews['q-1'] = async () => firstView
    queryViews['q-2'] = async () => secondView
    postMock.mockImplementation(async (path: string) => {
      if (path === QUERY_PATH) {
        return marketPosts().length === 1
          ? makeAccepted({ query_id: 'q-1', expires_at: FUTURE })
          : makeAccepted({ query_id: 'q-2', expires_at: FUTURE })
      }
      if (path === VIRAL_ITEMS_PATH) {
        return makeRunAccepted()
      }
      throw new Error(`unexpected POST ${path}`)
    })

    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    await runDiscovery(dialog)

    const ids = () => dialog.findAll('article.market-card').map((card) => card.attributes('data-content-id'))
    expect(ids()).toEqual(['7300000000000000001', '7300000000000000002', '7300000000000000003'])
    expect(dialog.get('[data-testid="md-result-meta"]').text()).toContain('供应商顺序：供应商默认 · 总量：未知')
    expect(dialog.text()).not.toContain('第 1 名')

    // 不自动翻页：等几个周期也只有 1 次 POST
    await tick(6000)
    expect(marketPosts()).toHaveLength(1)
    expect(queryGets()).toEqual([`${QUERY_PATH}/q-1`])

    // 显式点击「下一页」= 用户确认
    await findButton(dialog.findAll('button'), '下一页').trigger('click')
    await settle()
    const posts = marketPosts()
    expect(posts).toHaveLength(2)
    const [, body] = posts[1] as [string, Record<string, unknown>]
    expect(body.cursor_ref).toBe('mkt_page1.token')
    expect(body.confirmed).toBe(true)
    expect(body.keyword).toBe('咖啡')
    const firstKey = (posts[0]?.[2] as { idempotencyKey: string }).idempotencyKey
    const secondKey = (posts[1]?.[2] as { idempotencyKey: string }).idempotencyKey
    expect(secondKey).not.toBe(firstKey)

    await tick(2000)
    const merged = ids()
    expect(merged).toEqual([
      '7300000000000000001',
      '7300000000000000002',
      '7300000000000000003',
      '7300000000000000004',
    ])
    expect(new Set(merged).size).toBe(merged.length)
    expect(dialog.get('[data-testid="md-duplicates"]').text()).toBe('已隐藏 3 条重复作品')
    expect(dialog.get('[data-testid="md-pages"]').text()).toBe('已加载 2 页')
    expect(dialog.get('[data-testid="md-last-page"]').text()).toBe('已是最后一页（总量未知）')
    expect(dialog.findAll('button').some((button) => button.text().includes('下一页'))).toBe(false)
  })
})

describe('带入拆解（F2）：候选 → 导入同一作品绑定', () => {
  it('有 source_url 时用它；带入/填入不触发 VR-01、不下载、不碰对象存储', async () => {
    const content = contentWith('7300000000000000009', {
      title: '有来源的作品',
      source_url: 'https://www.douyin.com/video/7300000000000000009',
    })
    primeMarketQuery(makeView({ query_id: 'q-1', items: [content], expires_at: FUTURE }))
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    await runDiscovery(dialog)

    await findButton(dialog.findAll('button'), '带入拆解').trigger('click')
    await settle()
    await settle()
    expect(wrapper.find('[data-testid="market-discovery-dialog"]').exists()).toBe(false)
    expect(document.activeElement).toBe(wrapper.get('[data-testid="viral-open-discovery"]').element)

    const bar = wrapper.get('[data-testid="viral-candidate-bar"]')
    expect(bar.text()).toContain('已选候选：有来源的作品')
    expect(bar.text()).toContain('作品 ID 7300000000000000009')
    expect(bar.text()).toContain('来源 蝉妈妈')

    // 带入不改草稿 / 不合规 / 不提交
    expect((wrapper.get('#viral-link').element as HTMLTextAreaElement).value).toBe('')
    expect((wrapper.get('#viral-compliance').element as HTMLInputElement).checked).toBe(false)
    expect(viralPosts()).toHaveLength(0)

    await bar.get('[data-testid="viral-candidate-fill"]').trigger('click')
    await settle()
    expect((wrapper.get('#viral-link').element as HTMLTextAreaElement).value).toBe(
      'https://www.douyin.com/video/7300000000000000009',
    )
    expect((wrapper.get('#viral-compliance').element as HTMLInputElement).checked).toBe(false)

    // 0 次 VR-01 / 0 次对象存储或下载类请求
    expect(viralPosts()).toHaveLength(0)
    expect(postMock.mock.calls.map((call) => call[0])).toEqual([QUERY_PATH])
    expect(getMock.mock.calls.map((call) => String(call[0])).some((path) => /object|upload|storage/i.test(path))).toBe(false)
  })

  it('无 source_url（mapper 实况）→ 用规范 URL；填入后导入的 source_url 作品 ID === 候选 content_id', async () => {
    const content = contentWith('7300000000000000011', { title: '无来源的作品', source_url: null })
    primeMarketQuery(makeView({ query_id: 'q-1', items: [content], expires_at: FUTURE }))
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    await runDiscovery(dialog)

    await findButton(dialog.findAll('button'), '带入拆解').trigger('click')
    await settle()
    await settle()
    await wrapper.get('[data-testid="viral-candidate-fill"]').trigger('click')
    await settle()
    expect((wrapper.get('#viral-link').element as HTMLTextAreaElement).value).toBe(
      'https://www.douyin.com/video/7300000000000000011',
    )

    await wrapper.get('#viral-compliance').setValue(true)
    await settle()
    await findButton(wrapper.findAll('button'), '导入并拆解').trigger('click')
    await settle()
    await settle()

    const posts = viralPosts()
    expect(posts).toHaveLength(1)
    const [, body] = posts[0] as [string, { import_type: string; source_url?: string }]
    expect(body.import_type).toBe('url')
    const match = /\/video\/(\d{6,25})/.exec(body.source_url ?? '')
    expect(match?.[1]).toBe('7300000000000000011')
    expect(wrapper.text()).toContain('来源：发现爆款 · 作品 7300000000000000011')
    // 受理成功后解绑：候选条消失
    expect(wrapper.find('[data-testid="viral-candidate-bar"]').exists()).toBe(false)
  })

  it('草稿已有不同链接 → 出现替换确认；取消不改草稿，确认后才替换', async () => {
    const content = contentWith('7300000000000000011', { title: '候选作品', source_url: null })
    primeMarketQuery(makeView({ query_id: 'q-1', items: [content], expires_at: FUTURE }))
    const wrapper = await mountPage()
    const draftUrl = 'https://www.douyin.com/video/7300000000000000000'
    await wrapper.get('#viral-link').setValue(draftUrl)
    await settle()

    const dialog = await openDrawer(wrapper)
    await runDiscovery(dialog)
    await findButton(dialog.findAll('button'), '带入拆解').trigger('click')
    await settle()
    await settle()

    await wrapper.get('[data-testid="viral-candidate-fill"]').trigger('click')
    await settle()
    const replace = wrapper.get('[data-testid="viral-replace-dialog"]')
    expect(replace.text()).toContain('替换草稿中的爆款链接？')
    // 确认前草稿保持原样
    expect((wrapper.get('#viral-link').element as HTMLTextAreaElement).value).toBe(draftUrl)

    await replace.get('[data-testid="viral-replace-cancel"]').trigger('click')
    await settle()
    expect(wrapper.find('[data-testid="viral-replace-dialog"]').exists()).toBe(false)
    expect((wrapper.get('#viral-link').element as HTMLTextAreaElement).value).toBe(draftUrl)

    await wrapper.get('[data-testid="viral-candidate-fill"]').trigger('click')
    await settle()
    await wrapper.get('[data-testid="viral-replace-confirm"]').trigger('click')
    await settle()
    expect(wrapper.find('[data-testid="viral-replace-dialog"]').exists()).toBe(false)
    expect((wrapper.get('#viral-link').element as HTMLTextAreaElement).value).toBe(
      'https://www.douyin.com/video/7300000000000000011',
    )
  })

  it('content_id 非纯数字（abc_123）→ 「填入链接」禁用并写明原因', async () => {
    const content = contentWith('abc_123', { title: '非数字 ID 作品', source_url: null })
    primeMarketQuery(makeView({ query_id: 'q-1', items: [content], expires_at: FUTURE }))
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    await runDiscovery(dialog)

    await findButton(dialog.findAll('button'), '带入拆解').trigger('click')
    await settle()
    await settle()
    const bar = wrapper.get('[data-testid="viral-candidate-bar"]')
    expect(bar.text()).toContain('该来源未提供可导入的规范链接')
    const fill = bar.get('[data-testid="viral-candidate-fill"]')
    expect(fill.attributes('disabled')).toBeDefined()
    await fill.trigger('click')
    await settle()
    expect((wrapper.get('#viral-link').element as HTMLTextAreaElement).value).toBe('')
  })

  it('候选与链接不一致 → 阻断导入（不发 VR-01），并给出原因', async () => {
    const content = contentWith('7300000000000000011', { title: '候选作品', source_url: null })
    primeMarketQuery(makeView({ query_id: 'q-1', items: [content], expires_at: FUTURE }))
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    await runDiscovery(dialog)
    await findButton(dialog.findAll('button'), '带入拆解').trigger('click')
    await settle()
    await settle()
    await wrapper.get('[data-testid="viral-candidate-fill"]').trigger('click')
    await settle()

    // 用户把链接改成另一条作品
    await wrapper.get('#viral-link').setValue('https://www.douyin.com/video/7300000000000000999')
    await wrapper.get('#viral-compliance').setValue(true)
    await settle()
    await findButton(wrapper.findAll('button'), '导入并拆解').trigger('click')
    await settle()

    expect(viralPosts()).toHaveLength(0)
    expect(wrapper.text()).toContain('候选与链接不一致，已阻止导入')
  })

  it('候选 source_url 是第三方域名且 ID 相同 → 不采用，填入规范抖音 URL', async () => {
    const content = contentWith('123456789', {
      title: '可疑来源作品',
      source_url: 'https://evil.example/video/123456789',
    })
    primeMarketQuery(makeView({ query_id: 'q-1', items: [content], expires_at: FUTURE }))
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    await runDiscovery(dialog)
    await findButton(dialog.findAll('button'), '带入拆解').trigger('click')
    await settle()
    await settle()

    await wrapper.get('[data-testid="viral-candidate-fill"]').trigger('click')
    await settle()
    const value = (wrapper.get('#viral-link').element as HTMLTextAreaElement).value
    expect(value).toBe('https://www.douyin.com/video/123456789')
    expect(value).not.toContain('evil.example')
  })

  it('填入候选后手改成非抖音链接 → 绑定校验阻断导入（不发 VR-01）', async () => {
    const content = contentWith('7300000000000000011', { title: '候选作品', source_url: null })
    primeMarketQuery(makeView({ query_id: 'q-1', items: [content], expires_at: FUTURE }))
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    await runDiscovery(dialog)
    await findButton(dialog.findAll('button'), '带入拆解').trigger('click')
    await settle()
    await settle()
    await wrapper.get('[data-testid="viral-candidate-fill"]').trigger('click')
    await settle()

    // 用户把链接手改成同一作品 ID、但不是抖音域名的链接
    await wrapper.get('#viral-link').setValue('https://evil.example/video/7300000000000000011')
    await wrapper.get('#viral-compliance').setValue(true)
    await settle()
    await findButton(wrapper.findAll('button'), '导入并拆解').trigger('click')
    await settle()

    expect(viralPosts()).toHaveLength(0)
    expect(wrapper.text()).toContain('候选与链接不一致，已阻止导入')
  })

  it('非抖音 platform 的候选 → 「填入链接」禁用并写明原因', async () => {
    const content = contentWith('7300000000000000012', {
      title: '非抖音作品',
      platform: 'xiaohongshu',
      source_url: 'https://www.xiaohongshu.com/video/7300000000000000012',
    })
    primeMarketQuery(makeView({ query_id: 'q-1', items: [content], expires_at: FUTURE }))
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    await runDiscovery(dialog)
    await findButton(dialog.findAll('button'), '带入拆解').trigger('click')
    await settle()
    await settle()

    const bar = wrapper.get('[data-testid="viral-candidate-bar"]')
    expect(bar.text()).toContain('仅支持抖音作品带入导入链接')
    const fill = bar.get('[data-testid="viral-candidate-fill"]')
    expect(fill.attributes('disabled')).toBeDefined()
    await fill.trigger('click')
    await settle()
    expect((wrapper.get('#viral-link').element as HTMLTextAreaElement).value).toBe('')
  })
})

describe('过期 / 暂停 / 限流 / 重复点击', () => {
  it('expires_at 过期 → 卡片「证据已过期」且「带入拆解」禁用', async () => {
    const content = contentWith('7300000000000000021')
    primeMarketQuery(makeView({ query_id: 'q-1', items: [content], expires_at: PAST }))
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    await runDiscovery(dialog)

    expect(dialog.text()).toContain('证据已过期')
    expect(dialog.text()).toContain('证据已过期，不能带入拆解')
    const useButton = findButton(dialog.findAll('button'), '带入拆解')
    expect(useButton.attributes('disabled')).toBeDefined()
    await useButton.trigger('click')
    await settle()
    expect(wrapper.find('[data-testid="viral-candidate-bar"]').exists()).toBe(false)
  })

  it('awaiting_confirmation：停轮询、显示 sessionNotice、不自动续发；确认后才带 session_acknowledge 再 POST', async () => {
    const pausedView = makeView({
      query_id: 'q-1',
      status: 'awaiting_confirmation',
      items: [contentWith('7300000000000000031')],
      expires_at: FUTURE,
      revision: '4',
      session: makeSession({
        notify: true,
        call_count: null,
        count_known: false,
        reminder_text: '请确认后继续',
      }),
    })
    const doneView = makeView({
      query_id: 'q-2',
      status: 'succeeded',
      items: [contentWith('7300000000000000032')],
      expires_at: FUTURE,
    })
    queryViews['q-1'] = async () => pausedView
    queryViews['q-2'] = async () => doneView
    postMock.mockImplementation(async (path: string) => {
      if (path === QUERY_PATH) {
        return marketPosts().length === 1
          ? makeAccepted({ query_id: 'q-1', expires_at: FUTURE })
          : makeAccepted({ query_id: 'q-2', expires_at: FUTURE })
      }
      if (path === VIRAL_ITEMS_PATH) {
        return makeRunAccepted()
      }
      throw new Error(`unexpected POST ${path}`)
    })

    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    await runDiscovery(dialog)

    expect(dialog.find('[data-testid="md-paused"]').exists()).toBe(true)
    expect(dialog.get('[data-testid="md-session-notice"]').text()).toContain('不会自动续发')
    expect(dialog.get('[data-testid="md-session-notice"]').text()).toContain('请确认后继续')
    expect(dialog.get('[data-testid="md-session-notice"]').text()).toContain('已用次数：未知')
    expect(dialog.text()).toContain('需确认后继续')

    const getsBefore = queryGets().length
    await tick(10000)
    expect(queryGets().length).toBe(getsBefore)
    expect(marketPosts()).toHaveLength(1)

    // 用户主动要求续查：只弹确认卡，不自动 POST
    await findButton(dialog.findAll('button'), '确认后继续查询').trigger('click')
    await settle()
    const confirm = dialog.get('[data-testid="md-confirm"]')
    expect(confirm.text()).toContain('确认并继续查询（沿原会话）')
    expect(confirm.text()).toContain('不会自动续发')
    expect(marketPosts()).toHaveLength(1)

    await confirm.get('input[type="checkbox"]').setValue(true)
    await settle()
    await findButton(confirm.findAll('button'), '确认并继续查询（沿原会话）').trigger('click')
    await settle()
    const posts = marketPosts()
    expect(posts).toHaveLength(2)
    const [, body] = posts[1] as [string, Record<string, unknown>]
    expect(body.session_acknowledge).toBe(true)
    expect(body.confirmed).toBe(true)

    await tick(2000)
    expect(dialog.find('[data-testid="md-paused"]').exists()).toBe(false)
    expect(queryGets()).toContain(`${QUERY_PATH}/q-2`)
  })

  it('轮询 429 → 停止轮询并显示错误文案 + 「重试」（只 GET 不重新 POST）', async () => {
    let getCalls = 0
    primeMarketQuery(makeView({ query_id: 'q-1', expires_at: FUTURE }))
    queryViews['q-1'] = async () => {
      getCalls += 1
      if (getCalls === 1) {
        throw new ApiError({ kind: 'http', httpStatus: 429, code: 'E0008', message: 'rate limit' })
      }
      return makeView({ query_id: 'q-1', items: [contentWith('7300000000000000041')], expires_at: FUTURE })
    }
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    await runDiscovery(dialog)

    const error = dialog.get('[data-testid="md-error"]')
    expect(error.attributes('role')).toBe('alert')
    expect(error.text()).toContain('请求过于频繁，请稍后再试')
    await tick(6000)
    expect(getCalls).toBe(1)
    expect(marketPosts()).toHaveLength(1)

    await findButton(error.findAll('button'), '重试').trigger('click')
    await settle()
    await settle()
    expect(getCalls).toBe(2)
    expect(marketPosts()).toHaveLength(1)
    expect(dialog.find('[data-testid="md-error"]').exists()).toBe(false)
    expect(dialog.findAll('article.market-card')).toHaveLength(1)
  })

  it('翻页游标失效（409 CURSOR_EXPIRED）→ 「翻页已失效，请从第一页重新查询」，不重发同一游标；可重新从第一页查询', async () => {
    let marketCalls = 0
    const firstView = makeView({
      query_id: 'q-1',
      items: [contentWith('7300000000000000111')],
      next_cursor: 'mkt_expired.token',
      expires_at: FUTURE,
    })
    const freshView = makeView({
      query_id: 'q-3',
      items: [contentWith('7300000000000000112')],
      next_cursor: null,
      expires_at: FUTURE,
    })
    queryViews['q-1'] = async () => firstView
    queryViews['q-3'] = async () => freshView
    postMock.mockImplementation(async (path: string) => {
      if (path === QUERY_PATH) {
        marketCalls += 1
        if (marketCalls === 1) {
          return makeAccepted({ query_id: 'q-1', expires_at: FUTURE })
        }
        if (marketCalls === 2) {
          throw new ApiError({
            kind: 'http',
            httpStatus: 409,
            code: 'E0005',
            data: { reason: 'CURSOR_EXPIRED' },
            message: '翻页游标无效或已过期',
          })
        }
        return makeAccepted({ query_id: 'q-3', expires_at: FUTURE })
      }
      if (path === VIRAL_ITEMS_PATH) {
        return makeRunAccepted()
      }
      throw new Error(`unexpected POST ${path}`)
    })

    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    await runDiscovery(dialog)
    expect(dialog.findAll('article.market-card')).toHaveLength(1)

    await findButton(dialog.findAll('button'), '下一页').trigger('click')
    await settle()
    const error = dialog.get('[data-testid="md-error"]')
    expect(error.attributes('role')).toBe('alert')
    expect(error.text()).toContain('翻页已失效，请从第一页重新查询')
    // 不对同一游标提供重试；第一页已取回的结果仍保留
    expect(error.findAll('button').some((button) => button.text().trim() === '重试')).toBe(false)
    expect(dialog.findAll('article.market-card')).toHaveLength(1)
    await tick(6000)
    expect(marketPosts()).toHaveLength(2)

    // 从第一页重新查询：先弹确认卡，确认后不带 cursor_ref
    await findButton(error.findAll('button'), '从第一页重新查询').trigger('click')
    await settle()
    const confirm = dialog.get('[data-testid="md-confirm"]')
    await confirm.get('input[type="checkbox"]').setValue(true)
    await settle()
    await findButton(confirm.findAll('button'), '确认并发起查询').trigger('click')
    await settle()
    const posts = marketPosts()
    expect(posts).toHaveLength(3)
    const [, body] = posts[2] as [string, Record<string, unknown>]
    expect(body.cursor_ref).toBeUndefined()
    expect(body.confirmed).toBe(true)
    await tick(2000)
    expect(dialog.findAll('article.market-card').map((card) => card.attributes('data-content-id'))).toEqual([
      '7300000000000000112',
    ])
  })

  it('确认按钮连点：只 1 次 POST（在途不二次提交）', async () => {
    const pending = deferred<MarketQueryAccepted>()
    let marketCalls = 0
    queryViews['q-1'] = async () =>
      makeView({ query_id: 'q-1', items: [contentWith('7300000000000000051')], expires_at: FUTURE })
    postMock.mockImplementation(async (path: string) => {
      if (path === QUERY_PATH) {
        marketCalls += 1
        if (marketCalls === 1) {
          return pending.promise
        }
        return makeAccepted({ query_id: 'q-1', expires_at: FUTURE })
      }
      if (path === VIRAL_ITEMS_PATH) {
        return makeRunAccepted()
      }
      throw new Error(`unexpected POST ${path}`)
    })

    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    await inputByLabel(dialog, '关键词').setValue('咖啡')
    await settle()
    await findButton(dialog.findAll('button'), '查询').trigger('click')
    await settle()
    const confirm = dialog.get('[data-testid="md-confirm"]')
    await confirm.get('input[type="checkbox"]').setValue(true)
    await settle()

    const confirmButton = findButton(confirm.findAll('button'), '确认并发起查询')
    await confirmButton.trigger('click')
    await confirmButton.trigger('click')
    await settle()
    expect(marketPosts()).toHaveLength(1)

    pending.resolve(makeAccepted({ query_id: 'q-1', expires_at: FUTURE }))
    await settle()
    await tick(2000)
    expect(dialog.findAll('article.market-card')).toHaveLength(1)
  })

  it('提交网络失败 → 不自动重发；点「重试」复用同一幂等键', async () => {
    let marketCalls = 0
    queryViews['q-1'] = async () =>
      makeView({ query_id: 'q-1', items: [contentWith('7300000000000000061')], expires_at: FUTURE })
    postMock.mockImplementation(async (path: string) => {
      if (path === QUERY_PATH) {
        marketCalls += 1
        if (marketCalls === 1) {
          throw new ApiError({ kind: 'network', message: 'timeout' })
        }
        return makeAccepted({ query_id: 'q-1', expires_at: FUTURE })
      }
      if (path === VIRAL_ITEMS_PATH) {
        return makeRunAccepted()
      }
      throw new Error(`unexpected POST ${path}`)
    })

    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    await inputByLabel(dialog, '关键词').setValue('咖啡')
    await settle()
    await findButton(dialog.findAll('button'), '查询').trigger('click')
    await settle()
    const confirm = dialog.get('[data-testid="md-confirm"]')
    await confirm.get('input[type="checkbox"]').setValue(true)
    await settle()
    await findButton(confirm.findAll('button'), '确认并发起查询').trigger('click')
    await settle()

    const error = dialog.get('[data-testid="md-error"]')
    expect(error.text()).toContain('网络异常或请求超时')
    expect(error.text()).toContain('不会重复发起查询')
    await tick(6000)
    expect(marketPosts()).toHaveLength(1)

    await findButton(error.findAll('button'), '重试').trigger('click')
    await settle()
    const posts = marketPosts()
    expect(posts).toHaveLength(2)
    const key1 = (posts[0]?.[2] as { idempotencyKey: string }).idempotencyKey
    const key2 = (posts[1]?.[2] as { idempotencyKey: string }).idempotencyKey
    expect(key2).toBe(key1)
  })
})

describe('展示口径：缺字段 — 不补 0、样本提示、分组、切范围清空', () => {
  it('指标缺值显示 —、真实 0 显示 0；样本偏置提示与「供应商顺序/总量未知」', async () => {
    const content = contentWith('7300000000000000071', {
      metrics: {
        views: null,
        likes: makeMetricItem({ value: null }),
        comments: makeMetricItem({ value: '0' }),
        favorites: null,
        shares: makeMetricItem({ value: '5' }),
      },
    })
    primeMarketQuery(
      makeView({
        query_id: 'q-1',
        items: [content],
        expires_at: FUTURE,
        warnings: [{ code: 'MARKET_SAMPLE_BIAS', message: '热门样本参考（非行业全量），不可推断行业分位' }],
        coverage: coverageOf({ provider_order: 'digg_count', sample_bias: true }),
      }),
    )
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    await runDiscovery(dialog)

    const metrics = dialog.findAll('.market-card__metric').map((item) => item.text())
    expect(metrics[0]).toContain('播放量')
    expect(metrics[0]).toContain('—')
    expect(metrics[1]).toContain('点赞')
    expect(metrics[1]).toContain('—')
    expect(metrics[2]).toContain('评论')
    expect(metrics[2]).toContain('0')
    expect(metrics[3]).toContain('收藏')
    expect(metrics[3]).toContain('—')
    expect(metrics[4]).toContain('分享')
    expect(metrics[4]).toContain('5')

    expect(dialog.get('[data-testid="md-result-meta"]').text()).toContain('供应商顺序：点赞最多 · 总量：未知')
    expect(dialog.get('[data-testid="md-sample-bias"]').text()).toBe(
      '热门样本参考（非行业全量），不可推断行业分位',
    )
    expect(dialog.text()).not.toContain('第 1 名')
    expect(dialog.text()).not.toContain('行业排名')
  })

  it('低粉高互动分组：有数据才渲染；互动率不可用时只显示 reason；无分组不渲染该区', async () => {
    const groups = [
      {
        follower_band: '1k-5k',
        age_band: '8-14d',
        n: 6,
        n_authors: 4,
        median: { likes: '120', comments: null, shares: '3' },
        interaction: {
          available: true,
          formula: '(likes+comments+shares)/follower_count',
          components: ['likes', 'comments', 'shares'],
          missing_components: ['comments'],
          n_rateable: 6,
          median_rate: '0.012',
          high_threshold_rate: '0.02',
        },
        high_interaction_ids: ['7300000000000000001', '7300000000000000002'],
        notes: ['组内互动率为该组上四分位及以上；仅为组内相对比较，不代表行业水平'],
      },
      {
        follower_band: 'lt1k',
        age_band: 'le3d',
        n: 3,
        n_authors: 2,
        median: { likes: null, comments: null, shares: null },
        interaction: {
          available: false,
          reason: '样本不足（少于 5 条可比）',
          formula: '(likes+comments+shares)/follower_count',
          components: ['likes', 'comments', 'shares'],
          missing_components: ['likes'],
        },
        high_interaction_ids: [],
        notes: [],
      },
    ]
    primeMarketQuery(
      makeView({
        query_id: 'q-1',
        items: [contentWith('7300000000000000081')],
        expires_at: FUTURE,
        coverage: coverageOf({ groups }),
      }),
    )
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    await runDiscovery(dialog)

    const section = dialog.get('[data-testid="md-groups"]')
    expect(section.text()).toContain('低粉高互动分组')
    const rows = section.findAll('[data-testid="md-group"]')
    expect(rows).toHaveLength(2)

    const first = rows[0]!.text()
    expect(first).toContain('1 千–5 千 · 8–14 天')
    expect(first).toContain('6 条 · 4 位作者')
    expect(first).toContain('120')
    expect(first).toContain('中位数 0.012')
    expect(first).toContain('高互动阈值 0.02')
    expect(first).toContain('公式：(likes+comments+shares)/follower_count')
    expect(first).toContain('构成：点赞、评论、分享')
    expect(first).toContain('缺失项：评论')
    expect(first).toContain('高互动标记：2 条')

    const second = rows[1]!.text()
    expect(second).toContain('1 千以下 · ≤3 天')
    expect(second).toContain('3 条 · 2 位作者')
    expect(second).toContain('—')
    expect(second).toContain('互动率不可用：样本不足（少于 5 条可比）')
    expect(second).not.toContain('高互动标记')
    expect(second).not.toContain('0.02')

    // 无 groups → 不渲染分组区（不是错误）
    queryViews['q-1'] = async () =>
      makeView({ query_id: 'q-1', items: [contentWith('7300000000000000082')], expires_at: FUTURE, coverage: coverageOf() })
    await wrapper.get('[data-testid="md-close"]').trigger('click')
    await settle()
    const again = await openDrawer(wrapper)
    await runDiscovery(again)
    expect(again.find('[data-testid="md-groups"]').exists()).toBe(false)
    expect(again.text()).not.toContain('低粉高互动分组')
  })

  it('详情：展示 EvidenceBadge、指标口径、数据限制与 as_of/费用；可返回列表', async () => {
    const content = contentWith('7300000000000000101', {
      title: '详情作品',
      limitations: ['热门样本参考（非行业全量）', '数据为 T+1（截至昨日），非实时'],
    })
    primeMarketQuery(
      makeView({
        query_id: 'q-1',
        items: [content],
        expires_at: FUTURE,
        as_of: '2026-12-20T02:00:00Z',
        evidence_refs: [makeEvidence({ expires_at: FUTURE })],
      }),
    )
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    await runDiscovery(dialog)

    expect(dialog.get('[data-testid="md-cost"]').text()).toContain('已结算消耗')
    expect(dialog.get('[data-testid="md-cost"]').text()).toContain(PILOT_COST_NOTE)

    await findButton(dialog.findAll('button'), '详情').trigger('click')
    await settle()
    const detail = dialog.get('[data-testid="md-detail"]')
    expect(detail.text()).toContain('详情作品')
    expect(detail.text()).toContain('作品 ID')
    expect(detail.text()).toContain('7300000000000000101')
    expect(detail.text()).toContain('来源')
    expect(detail.text()).toContain('蝉妈妈')
    expect(detail.text()).toContain('数据为 T+1（截至昨日），非实时')
    expect(detail.text()).toContain('口径')
    expect(detail.text()).toContain('查询数据截至')
    // EvidenceBadge：来源/采集时间/许可/有效期
    expect(detail.text()).toContain('证据：蝉妈妈')
    expect(detail.text()).toContain('采集时间')
    expect(detail.text()).toContain('许可版本')
    expect(detail.text()).toContain('有效期至')

    await findButton(detail.findAll('button'), '返回列表').trigger('click')
    await settle()
    expect(dialog.find('[data-testid="md-detail"]').exists()).toBe(false)
  })

  it('切范围（context.epoch 变）→ 清草稿/结果/游标（不保留上一范围的查询）', async () => {
    primeMarketQuery(
      makeView({
        query_id: 'q-1',
        items: [contentWith('7300000000000000091')],
        next_cursor: 'mkt_page1.token',
        expires_at: FUTURE,
      }),
    )
    const wrapper = await mountPage()
    const dialog = await openDrawer(wrapper)
    await runDiscovery(dialog)
    expect(dialog.findAll('article.market-card')).toHaveLength(1)

    const context = useContextStore()
    context.epoch += 1
    await settle()
    await settle()
    await settle()

    const fresh = wrapper.get('[data-testid="market-discovery-dialog"]')
    expect(fresh.findAll('article.market-card')).toHaveLength(0)
    expect((inputByLabel(fresh, '关键词').element as HTMLInputElement).value).toBe('')
    // 切范围后重新进入需要重新确认：不会带着旧游标自动续查
    expect(marketPosts()).toHaveLength(1)
  })
})
