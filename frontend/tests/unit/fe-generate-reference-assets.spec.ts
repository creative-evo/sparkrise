/**
 * 生成页（`/generate`）对首页「+ 参考素材」的消费（跨页数据丢失修复）。
 *
 * ## 缺陷
 *
 * 首页把选中的参考素材拼成 `?asset_ids=a,b` 推进 `/generate`，但生成页原先
 * **只读 `prompt` / `from` / `content_id`**——用户在首页精心选的素材到生产页
 * 静默丢失（「选了等于没选」）。
 *
 * ## 这组用例钉住四件事（全部走真实组件，不重抄页面逻辑）
 *
 * 1. 带 `asset_ids` 进来 → chip 区出现，数量与名称都来自真实数据；
 * 2. 不带（`/plan`、`/viral` 入口）→ 没有 chip 区、不发素材请求、不报错；
 * 3. 移除一个 → query 同步（`router.replace`）且**提交体里真的少了那个 id**
 *    （`asset_refs` + `source_snapshot.asset_ids`）；
 * 4. 首页同时带的 `genMode` / `genRatio` 也不许被丢掉（同型缺陷，一并钉住）。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { Router } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import GenerationPage from '@/pages/generation/GenerationPage.vue'
import type { AssetView, ContentItemView, PlanView, PointsQuoteView } from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock

const PLAN = {
  plan_id: 'plan-1',
  product_stage: 'launch',
  audience: '新客',
  scenes: [],
  selling_points: [],
  content_style: {},
  platforms: [],
  plan_period: '2026-12',
  period_start: null,
  period_end: null,
  status: 'draft',
  budget: null,
  pricing_currency: null,
  knowledge_ids: [],
  brand_constraints: null,
  custom_fields: {},
  workflow_run_id: null,
  revision: '1',
  confirmed_at: null,
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-01T00:00:00Z',
} as unknown as PlanView

const CONTENT = {
  content_id: 'cnt-1',
  plan_id: 'plan-1',
  schedule_date: '2026-12-20',
  content_type: 'video',
  title: '双十一预热',
  status: 'confirmed',
  current_script_revision_id: 'scr-2',
  confirmed_script_revision_id: 'scr-2',
  requires_reconfirmation: false,
  revision: '3',
  updated_at: '2026-12-10T00:00:00Z',
} as unknown as ContentItemView

const QUOTE = {
  quote_id: 'quo_abc123',
  action: 'video.generate',
  cost_points: 12,
  pricing_policy_id: 'policy-v7',
  input_hash: 'hash123',
  model_version_id: null,
  expires_at: '2026-12-13T10:05:00Z',
  signature: 'sig',
} as unknown as PointsQuoteView

const ACCEPTED = {
  task_id: 'task-9',
  workflow_run_id: 'run-42',
  status: 'generating',
  cost_points: 12,
  points_reservation_id: 'resv_1',
  revision: '1',
  accepted: true,
  note: '已受理',
  owner_service: 'production',
  run_id: 'run-42',
  status_url: '/svc/status/run-42',
  events_url: '/svc/events/run-42',
}

function makeAsset(assetId: string, fileName: string): AssetView {
  return {
    asset_id: assetId,
    library_id: 'lib-1',
    business_node_id: 'node-brand-1',
    category_id: null,
    asset_type: 'image',
    file_key: `library/lib-1/${fileName}`,
    sha256_hex: 'a'.repeat(64),
    size_bytes: 1024,
    duration_sec: 0,
    status: 'ready',
    version: 1,
    uploader: 'acct-1',
    rights_status: 'cleared',
    tags: [],
    ai_tags: [],
    license: null,
    auth_expire: null,
    channels: ['douyin'],
    commercial: true,
    angles_3d: [],
    project_tags: [],
    degraded: false,
    error_code: null,
    current_version_id: null,
    revision: '1',
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
  }
}

const ASSETS = [
  makeAsset('asset-1', 'cover-a.png'),
  makeAsset('asset-2', 'cover-b.png'),
  makeAsset('asset-3', 'cover-c.png'),
]

const Stub = { template: '<div />' }

let wrapper: VueWrapper | null = null
let router: Router

function primeReads(assets: AssetView[] = ASSETS): void {
  getMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/plan/plans') return { items: [PLAN], next_cursor: null }
    if (path === '/api/v1/plan/content-items') return { items: [CONTENT], next_cursor: null }
    if (path === '/api/v1/production/generation-tasks') return { items: [], next_cursor: null }
    if (path === '/api/v1/asset/assets') return { items: assets, next_cursor: null }
    throw new Error(`unexpected GET ${path}`)
  })
}

async function mountPage(query: Record<string, string> = {}): Promise<VueWrapper> {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.workspaceId = 'ws-1'
  session.libraryId = 'lib-1'
  session.csrfToken = 'csrf-test-token'
  session.capabilities = ['plan_manage', 'content_edit', 'asset_manage']

  router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/generate', name: 'generate', component: Stub },
      { path: '/plan', name: 'plan', component: Stub },
      { path: '/assets', name: 'assets', component: Stub },
      { path: '/edit', name: 'edit', component: Stub },
      { path: '/products', name: 'products', component: Stub },
    ],
  })
  await router.push({ path: '/generate', query })
  await router.isReady()

  const mounted = mount(GenerationPage, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  await flushPromises()
  return mounted
}

function assetGets() {
  return getMock.mock.calls.filter((call) => call[0] === '/api/v1/asset/assets')
}

function taskPosts() {
  return postMock.mock.calls.filter((call) => call[0] === '/api/v1/production/generation-tasks')
}

async function openQuote(page: VueWrapper): Promise<void> {
  const button = page.findAll('button').find((item) => item.text().includes('提交生成任务'))
  expect(button).toBeTruthy()
  await button?.trigger('click')
  await flushPromises()
}

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  postMock.mockReset()
  primeReads()
  postMock.mockImplementation(async (path: string) =>
    path === '/api/v1/account/points-quotes' ? QUOTE : ACCEPTED,
  )
  vi.spyOn(window, 'confirm').mockImplementation(() => true)
  vi.spyOn(console, 'warn').mockImplementation(() => undefined)
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
  queryClient.clear()
  vi.restoreAllMocks()
})

describe('带 asset_ids 进入：chip 区显示真实素材名', () => {
  it('两个素材 → 两个 chip，名称是 file_key 的 basename（不是裸 id）', async () => {
    wrapper = await mountPage({ asset_ids: 'asset-1,asset-2' })

    const section = wrapper.find('[data-testid="gen-reference-assets"]')
    expect(section.exists()).toBe(true)
    expect(section.text()).toContain('2 个')

    const chips = wrapper.findAll('.ref-chip')
    expect(chips).toHaveLength(2)
    expect(chips[0]!.text()).toContain('cover-a.png')
    expect(chips[1]!.text()).toContain('cover-b.png')

    // 真的去问了素材详情（带上 library_id）
    const calls = assetGets()
    expect(calls).toHaveLength(1)
    expect((calls[0]![1] as { query: Record<string, unknown> }).query.library_id).toBe('lib-1')
  })

  it('素材详情里没有这个 id 时显示 id 前 8 位，不留空白 chip', async () => {
    wrapper = await mountPage({ asset_ids: 'deadbeef-0000-0000-0000-000000000000' })

    const chips = wrapper.findAll('.ref-chip')
    expect(chips).toHaveLength(1)
    expect(chips[0]!.text()).toContain('素材 deadbeef')
    expect(chips[0]!.text().replace('×', '').trim()).not.toBe('')
  })
})

describe('不带 asset_ids 进入（/plan、/viral 等入口）：没有 chip 区、不报错', () => {
  it('没有参数时整块不渲染，也不发素材请求', async () => {
    wrapper = await mountPage()

    expect(wrapper.find('[data-testid="gen-reference-assets"]').exists()).toBe(false)
    expect(wrapper.findAll('.ref-chip')).toHaveLength(0)
    expect(assetGets()).toHaveLength(0)
    // 页面主体仍然渲染（不是被这功能搞崩）
    expect(wrapper.text()).toContain('生成配置')
  })

  it('从 /viral 的提示词脚本进来（from=viral&prompt=…）同样没有 chip 区', async () => {
    wrapper = await mountPage({ from: 'viral', prompt: '把这条爆款改成我们的口播' })

    expect(wrapper.find('[data-testid="gen-reference-assets"]').exists()).toBe(false)
    expect(assetGets()).toHaveLength(0)
    expect(wrapper.text()).toContain('提示词脚本')
  })
})

describe('移除素材：query 同步 + 提交体真的少了那个 id', () => {
  it('点 × 后 query 与 chip 同步（replace，不新增历史）', async () => {
    wrapper = await mountPage({ asset_ids: 'asset-1,asset-2' })
    expect(wrapper.findAll('.ref-chip')).toHaveLength(2)

    const historyBefore = router.currentRoute.value.fullPath
    const replaceSpy = vi.spyOn(router, 'replace')
    await wrapper.find('[data-testid="gen-reference-remove-asset-1"]').trigger('click')
    await flushPromises()

    expect(wrapper.findAll('.ref-chip')).toHaveLength(1)
    expect(wrapper.find('.ref-chip').text()).toContain('cover-b.png')
    expect(router.currentRoute.value.query.asset_ids).toBe('asset-2')
    // 用 replace 同步 query（push 会在历史里留一条「刚被移除」的状态）
    expect(replaceSpy).toHaveBeenCalledTimes(1)
    expect(historyBefore).not.toBe(router.currentRoute.value.fullPath)
  })

  it('提交体带 asset_refs + source_snapshot.asset_ids，且只含未移除的那一个', async () => {
    wrapper = await mountPage({ asset_ids: 'asset-1,asset-2' })
    await wrapper.find('[data-testid="gen-reference-remove-asset-1"]').trigger('click')
    await flushPromises()

    await openQuote(wrapper)
    const confirm = wrapper
      .find('[role="dialog"]')
      .findAll('button')
      .find((item) => item.text().includes('确认生成'))
    expect(confirm).toBeTruthy()
    await confirm?.trigger('click')
    await flushPromises()

    // 确认框里如实写了「参考素材 1 个」，说明它会随任务提交
    expect(wrapper.text()).toContain('参考素材')

    const calls = taskPosts()
    expect(calls).toHaveLength(1)
    const body = calls[0]![1] as {
      asset_refs?: Array<Record<string, unknown>>
      source_snapshot?: Record<string, unknown>
    }
    expect(body.asset_refs).toHaveLength(1)
    expect(body.asset_refs?.[0]).toMatchObject({
      asset_id: 'asset-2',
      rights_status: 'cleared',
      commercial: true,
      channels: ['douyin'],
    })
    expect(body.source_snapshot?.asset_ids).toEqual(['asset-2'])
  })
})

describe('首页同时带的模式与画幅不被丢掉（同型缺陷）', () => {
  it('genMode=mix&genRatio=3:4 → 直接是这两个值', async () => {
    wrapper = await mountPage({ genMode: 'mix', genRatio: '3:4' })

    const ratioButton = wrapper
      .findAll('.chips .chip-btn')
      .find((item) => item.text() === '3:4')
    expect(ratioButton?.classes()).toContain('active')

    const mixButton = wrapper
      .findAll('.mini-seg button')
      .find((item) => item.text().includes('实拍混剪'))
    expect(mixButton?.attributes('aria-pressed')).toBe('true')
  })

  it('非法值回落到默认，不当成后端 mode 提交', async () => {
    wrapper = await mountPage({ genMode: 'hack', genRatio: '42:1' })

    const pureButton = wrapper
      .findAll('.mini-seg button')
      .find((item) => item.text().includes('纯 AI'))
    expect(pureButton?.attributes('aria-pressed')).toBe('true')
    const ratioButton = wrapper
      .findAll('.chips .chip-btn')
      .find((item) => item.text() === '9:16')
    expect(ratioButton?.classes()).toContain('active')
  })
})
