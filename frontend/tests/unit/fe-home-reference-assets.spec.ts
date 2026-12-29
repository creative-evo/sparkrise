/**
 * 首页（`/home`）主创作路径的两处断点修复：
 *
 * 1. 「+ 参考素材 0 / 12」原来直接 `push('/assets')`：计数器恒 0/12、选完不回填，
 *    主创作路径第一颗按钮把用户踢走。现在改成页内抽屉多选（上限 12），
 *    选完回填 chip，提交时把 `asset_ids` 带进 `/generate` 的 query。
 * 2. 「生成内容日历 →」原来只 `push('/plan')`，6 个输入值全丢。现在带进
 *    `?from=home&…`（空值不带），规划页只预填草稿、不自动提交。
 *
 * 断言全部走真实组件（`HomePage.vue`），不重抄实现逻辑。
 */

import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { Router } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'
import type { Mock } from 'vitest'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import HomePage from '@/pages/home/HomePage.vue'
import type { AssetView } from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'

const getMock = api.get as unknown as Mock

beforeAll(() => {
  const proto = HTMLDialogElement.prototype as unknown as Record<string, unknown>
  if (typeof proto.showModal !== 'function') {
    proto.showModal = function showModal(this: HTMLDialogElement) {
      this.setAttribute('open', '')
    }
    proto.close = function close(this: HTMLDialogElement) {
      this.removeAttribute('open')
      this.dispatchEvent(new Event('close'))
    }
  }
})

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
    channels: [],
    commercial: true,
    angles_3d: [],
    project_tags: [],
    degraded: false,
    error_code: null,
    current_version_id: null,
    revision: '1',
    created_at: '2026-12-01T00:00:00+08:00',
    updated_at: '2026-12-01T00:00:00+08:00',
  }
}

const ASSETS = [makeAsset('asset-1', 'cover-a.png'), makeAsset('asset-2', 'cover-b.png'), makeAsset('asset-3', 'cover-c.png')]

function primeApis(options: { assets?: AssetView[] } = {}): void {
  getMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/asset/brands') {
      return { items: [], next_cursor: null }
    }
    if (path === '/api/v1/plan/plans') {
      return { items: [], next_cursor: null }
    }
    if (path === '/api/v1/distribution/publish-tasks') {
      return { items: [], next_cursor: null, summary: { by_status: {} } }
    }
    if (path === '/api/v1/production/generation-tasks') {
      return { items: [], next_cursor: null, summary: { total: 0, by_status: {} } }
    }
    if (path === '/api/v1/insight/metric-observations') {
      return { items: [], next_cursor: null }
    }
    if (path === '/api/v1/asset/assets') {
      return { items: options.assets ?? ASSETS, next_cursor: null }
    }
    throw new Error(`unexpected GET ${path}`)
  })
}

async function mountHome(): Promise<{ wrapper: VueWrapper; router: Router }> {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.libraryId = 'lib-1'
  session.capabilities = ['plan_manage', 'content_edit', 'publish', 'data_view_export', 'asset_manage']

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/home', name: 'home', component: { template: '<div />' } },
      { path: '/plan', name: 'plan', component: { template: '<div />' } },
      { path: '/generate', name: 'generate', component: { template: '<div />' } },
      { path: '/assets', name: 'assets', component: { template: '<div />' } },
      { path: '/brands', name: 'brands', component: { template: '<div />' } },
    ],
  })
  await router.push('/home')
  await router.isReady()

  const wrapper = mount(HomePage, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
    attachTo: document.body,
  })
  await flushPromises()
  await flushPromises()
  return { wrapper, router }
}

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  vi.restoreAllMocks()
  vi.spyOn(console, 'warn').mockImplementation(() => undefined)
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('参考素材抽屉：就地选完、回填计数、带进 /generate', () => {
  it('初始是 0 / 12；选 2 张后计数变 2 / 12 且 composer 里出现两个 chip', async () => {
    primeApis()
    const { wrapper } = await mountHome()

    expect(wrapper.find('[data-testid="home-reference-count"]').text()).toBe('0 / 12')
    expect(wrapper.find('[data-testid="home-reference-chips"]').exists()).toBe(false)

    await wrapper.find('[data-testid="home-reference-tile"]').trigger('click')
    await flushPromises()

    const options = wrapper.findAll('.ref-option')
    expect(options).toHaveLength(3)
    await options[0]!.trigger('click')
    await options[2]!.trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="home-reference-count"]').text()).toBe('2 / 12')
    const chips = wrapper.findAll('.ref-chip')
    expect(chips).toHaveLength(2)
    // chip 显示的是素材名（file_key 的 basename），不是裸 id
    expect(chips[0]!.text()).toContain('cover-a.png')
    expect(chips[1]!.text()).toContain('cover-c.png')

    // 再点一次取消 → 只剩 1 张
    await options[2]!.trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="home-reference-count"]').text()).toBe('1 / 12')

    wrapper.unmount()
  })

  it('点「创作 →」时 query 里带 asset_ids（逗号分隔，按点选顺序）', async () => {
    primeApis()
    const { wrapper, router } = await mountHome()

    await wrapper.find('[data-testid="home-reference-tile"]').trigger('click')
    await flushPromises()
    const options = wrapper.findAll('.ref-option')
    await options[1]!.trigger('click')
    await options[0]!.trigger('click')
    await flushPromises()

    const create = wrapper.findAll('button').find((button) => button.text().includes('创作 →'))
    expect(create).toBeTruthy()
    await create!.trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/generate')
    expect(router.currentRoute.value.query.asset_ids).toBe('asset-2,asset-1')

    wrapper.unmount()
  })

  it('未选素材库时抽屉里如实说明原因，不发素材请求', async () => {
    primeApis()
    const pinia = createPinia()
    setActivePinia(pinia)
    const session = useSessionStore()
    session.authenticated = true
    session.status = 'authenticated'
    session.tenantId = 'tenant-1'
    session.libraryId = null
    session.capabilities = ['plan_manage']

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/home', name: 'home', component: { template: '<div />' } },
        { path: '/assets', name: 'assets', component: { template: '<div />' } },
      ],
    })
    await router.push('/home')
    await router.isReady()
    const wrapper = mount(HomePage, {
      global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
      attachTo: document.body,
    })
    await flushPromises()

    await wrapper.find('[data-testid="home-reference-tile"]').trigger('click')
    await flushPromises()

    const note = wrapper.find('[data-testid="home-reference-no-library"]')
    expect(note.exists()).toBe(true)
    expect(note.text()).toContain('还没有选择素材库')
    const assetCalls = getMock.mock.calls.filter((call) => call[0] === '/api/v1/asset/assets')
    expect(assetCalls).toHaveLength(0)
    wrapper.unmount()
  })
})

describe('生成内容日历：6 个输入值带进 /plan', () => {
  it('填了什么就带什么，空值不进 query', async () => {
    primeApis()
    const { wrapper, router } = await mountHome()

    // 切到「营销规划」tab
    const planTab = wrapper.findAll('button').find((button) => button.text() === '营销规划')
    expect(planTab).toBeTruthy()
    await planTab!.trigger('click')
    await flushPromises()

    await wrapper.find('#plan-audience').setValue('都市白领')
    await wrapper.find('#plan-scene').setValue('晨间通勤')
    await wrapper.find('#plan-selling').setValue('冷萃咖啡')
    await wrapper.find('#plan-days').setValue('7')
    await flushPromises()

    await wrapper.find('[data-testid="home-generate-plan"]').trigger('click')
    await flushPromises()

    const query = router.currentRoute.value.query
    expect(router.currentRoute.value.path).toBe('/plan')
    expect(query.from).toBe('home')
    expect(query.audience).toBe('都市白领')
    expect(query.scene).toBe('晨间通勤')
    expect(query.selling).toBe('冷萃咖啡')
    expect(query.days).toBe('7')
    // 没填的两项不出现（不给规划页一串空串）
    expect(query.style).toBeUndefined()
    expect(query.stage).toBeUndefined()

    wrapper.unmount()
  })
})

/**
 * 提示词卡片区不能再写死 mock（原型那 8 张「夏日咖啡新品…」+ 假播放量）。
 * 用户要求读库：卡片 = 当前计划的真实日历条目，没数据就空态。
 */
describe('提示词卡片读库（不写死示例模板）', () => {
  const PLAN = {
    plan_id: 'plan-1',
    product_stage: 'launch',
    audience: '都市白领',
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
  }

  function primeWithItems(items: unknown[]): void {
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/asset/brands') return { items: [], next_cursor: null }
      if (path === '/api/v1/plan/plans') return { items: [PLAN], next_cursor: null }
      if (path === '/api/v1/plan/content-items') return { items, next_cursor: null }
      if (path === '/api/v1/distribution/publish-tasks') {
        return { items: [], next_cursor: null, summary: { by_status: {} } }
      }
      if (path === '/api/v1/production/generation-tasks') {
        return { items: [], next_cursor: null, summary: { total: 0, by_status: {} } }
      }
      if (path === '/api/v1/insight/metric-observations') return { items: [], next_cursor: null }
      if (path === '/api/v1/asset/assets') return { items: [], next_cursor: null }
      throw new Error(`unexpected GET ${path}`)
    })
  }

  it('没有计划 / 没有条目时给空态，绝不显示写死的示例卡片', async () => {
    primeApis()
    const { wrapper } = await mountHome()

    expect(wrapper.find('[data-testid="home-gallery-empty"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('还没有营销计划')
    expect(wrapper.text()).not.toContain('夏日咖啡新品')
    expect(wrapper.text()).not.toContain('2.8w')
    wrapper.unmount()
  })

  it('有条目时卡片来自真实条目（标题 / 类型 / 日期），点一下填进描述', async () => {
    const today = new Date()
    const schedule = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`
    primeWithItems([
      {
        content_id: 'cnt-1',
        plan_id: 'plan-1',
        schedule_date: schedule,
        content_type: 'video',
        title: '真实条目标题',
        status: 'confirmed',
        current_script_revision_id: null,
        confirmed_script_revision_id: null,
        requires_reconfirmation: false,
        revision: '1',
        updated_at: '2026-12-01T00:00:00Z',
      },
    ])
    const { wrapper } = await mountHome()

    const tile = wrapper.find('[data-testid="home-gallery"] .tile')
    expect(tile.exists()).toBe(true)
    expect(tile.text()).toContain('真实条目标题')
    // 播放量是假的，不能出现
    expect(wrapper.text()).not.toContain('2.8w')

    await tile.trigger('click')
    expect((wrapper.find('#home-prompt').element as HTMLTextAreaElement).value).toContain('真实条目标题')
    wrapper.unmount()
  })
})

describe('工作台聚合卡（FE-P04-01）', () => {
  it('「生成中任务」显示 summary.by_status.generating 计数', async () => {
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/asset/brands') return { items: [], next_cursor: null }
      if (path === '/api/v1/plan/plans') return { items: [], next_cursor: null }
      if (path === '/api/v1/distribution/publish-tasks') {
        return { items: [], next_cursor: null, summary: { by_status: {} } }
      }
      if (path === '/api/v1/production/generation-tasks') {
        return { items: [], next_cursor: null, summary: { total: 2, by_status: { generating: 2 } } }
      }
      if (path === '/api/v1/insight/metric-observations') return { items: [], next_cursor: null }
      if (path === '/api/v1/asset/assets') return { items: [], next_cursor: null }
      throw new Error(`unexpected GET ${path}`)
    })

    const { wrapper } = await mountHome()
    await flushPromises()

    const cards = wrapper.findAll('.wb-item')
    const generating = cards.find((card) => card.find('.l').text() === '生成中任务')
    expect(generating).toBeTruthy()
    expect(generating!.find('.n').text()).toBe('2')
    wrapper.unmount()
  })
})
