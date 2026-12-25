/**
 * 生成页三处「状态自相矛盾 / 闪烁」的护栏（对应真点击验收中修掉的三个缺陷）。
 *
 * 1. **终态时三个阶段不许全点亮**（全亮 = 看起来都跑过了）
 * 2. **换画幅重报价时，成本 chip 不许闪成「计算中」**（价格没丢）
 * 3. **受理横幅必须跟随任务真实状态**，不许一直念受理时的「生成中」
 *
 * ## 为什么用假定时器 + 每个用例独立 QueryClient
 *
 * 页面里「改动 → 350ms 防抖 → 重新报价」是**真实定时器**；`queryClient` 在应用里
 * 是模块级单例。若测试用真实定时器 + 单例：上一条用例 `unmount()` 后残留的 350ms
 * 定时器会在下一条用例里再触发一次 `refreshLiveQuote()`，打到**新用例刚设的 mock**
 * 上，把报价调用次数搅乱——表现就是「插一句日志，另一条用例就变红」。
 *
 * 所以这里：
 * - `vi.useFakeTimers({ toFake: [...] })` 只接管 setTimeout/setInterval/Date，
 *   **保留真的 setImmediate**（`flushPromises` 靠它调度，否则会挂住）；
 * - 每个用例 `new QueryClient(...)`，`afterEach` 里 `clear()` + `clearAllTimers()` + `unmount()`；
 * - 「防抖是否真的触发」用 `advanceTimersByTime(350)` + 断言调用次数来证明，
 *   **不用 `setTimeout(500)` 这种魔法等待**。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'

import { useSessionStore } from '@/app/providers/session'
import type { ContentItemView, PlanView, PointsQuoteView } from '@/shared/api/types'
import GenerationPage from '@/pages/generation/GenerationPage.vue'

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
} as PlanView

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
} as ContentItemView

const QUOTE = {
  quote_id: 'quo_1',
  action: 'video.generate',
  cost_points: 12,
  pricing_policy_id: 'policy-v7',
  input_hash: 'hash123',
  model_version_id: null,
  expires_at: '2026-12-11T10:05:00Z',
  signature: 'sig',
} as PointsQuoteView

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

const FAILED_TASK = {
  task_id: 'task-9',
  content_id: 'cnt-1',
  mode: 'script_to_video',
  ratio: '9:16',
  status: 'failed',
  progress: 100,
  cost_points: 0,
  artifact_id: null,
  has_output: false,
  error_code: 'E3001',
  created_at: '2026-12-13T01:20:00',
  finished_at: '2026-12-13T01:21:00',
  revision: '3',
}

const FAILED_DETAIL = {
  ...FAILED_TASK,
  workflow_run_id: 'run-42',
  voice: null,
  bgm: null,
  target_duration: 30,
  material_preference: 'real_first',
  avatar_id: null,
  knowledge_ids: [],
  stage: 'model',
  audit_status: 'pending',
  billing_state: 'released',
  script_revision_ref: 'scr-2',
  input_hash: null,
  model_version_id: null,
  script_snapshot: {},
  source_snapshot: {},
}

const TERMINAL_SNAPSHOT = {
  owner_service: 'production',
  run_id: 'run-42',
  status: 'failed',
  run_type: 'production.generate',
  stage: null,
  progress: 100,
  last_event_seq: 2,
  revision: '6',
  error_code: 'E3001',
  terminal: true,
  created_at: null,
  updated_at: null,
}

const Stub = { template: '<div />' }

let wrapper: VueWrapper | null = null
let client: QueryClient

/** 只接管「页面自己用的」定时器；setImmediate 留给 flushPromises。 */
function usePageTimers(): void {
  vi.useFakeTimers({
    toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'],
  })
}

async function advance(ms: number): Promise<void> {
  await vi.advanceTimersByTimeAsync(ms)
  await flushPromises()
}

async function mountPage(): Promise<VueWrapper> {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.capabilities = ['plan_manage', 'content_edit']
  session.csrfToken = 'csrf-test-token'
  session.tenantId = 'tenant-1'
  session.libraryId = 'lib-1'

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/generate', name: 'generate', component: Stub },
      { path: '/plan', name: 'plan', component: Stub },
      { path: '/assets', name: 'assets', component: Stub },
      { path: '/edit', name: 'edit', component: Stub },
      { path: '/products', name: 'products', component: Stub },
    ],
  })
  await router.push('/generate')
  const mounted = mount(GenerationPage, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient: client }]] },
  })
  await flushPromises()
  await flushPromises()
  return mounted
}

function primeContent(): void {
  getMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/plan/plans') return { items: [PLAN], next_cursor: null }
    if (path === '/api/v1/plan/content-items') return { items: [CONTENT], next_cursor: null }
    if (path === '/api/v1/production/generation-tasks') return { items: [], next_cursor: null }
    throw new Error(`unexpected GET ${path}`)
  })
}

beforeEach(() => {
  usePageTimers()
  client = new QueryClient({
    defaultOptions: {
      queries: { retry: false, refetchOnWindowFocus: false, staleTime: 0, gcTime: 0 },
      mutations: { retry: false },
    },
  })
  getMock.mockReset()
  postMock.mockReset()
  vi.spyOn(window, 'confirm').mockImplementation(() => true)
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
  client.clear()
  vi.clearAllTimers()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('状态一致性', () => {
  it('任务行已是 failed 时，三个阶段都不点亮', async () => {
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/plan/plans') return { items: [PLAN], next_cursor: null }
      if (path === '/api/v1/plan/content-items') return { items: [CONTENT], next_cursor: null }
      if (path === '/api/v1/production/generation-tasks') return { items: [FAILED_TASK], next_cursor: null }
      if (path === '/api/v1/production/generation-tasks/task-9') return FAILED_DETAIL
      throw new Error(`unexpected GET ${path}`)
    })
    postMock.mockResolvedValue(QUOTE)

    wrapper = await mountPage()
    expect(wrapper.findAll('.stage.on')).toHaveLength(0)
    expect(wrapper.find('.progress').text()).toContain('生成失败')
  })

  it('换画幅重报价时，成本 chip 保留上一份报价而不是「计算中」', async () => {
    let quoteCalls = 0
    let resolveSecond: (value: PointsQuoteView) => void = () => {}
    postMock.mockImplementation((path: string) => {
      if (path !== '/api/v1/account/points-quotes') {
        return Promise.resolve(ACCEPTED)
      }
      quoteCalls += 1
      if (quoteCalls === 1) {
        return Promise.resolve(QUOTE)
      }
      // 第二次报价由用例控制：它挂着的时候，chip 必须还显示上一份的 12
      return new Promise<PointsQuoteView>((resolve) => {
        resolveSecond = resolve
      })
    })
    primeContent()

    wrapper = await mountPage()
    // 选中条目 → 350ms 防抖 → 第一次报价
    await advance(350)
    expect(quoteCalls).toBe(1)
    expect(wrapper.findAll('.chip.p')[0]?.text()).toContain('12')

    // 默认画幅是 9:16（第 0 个），点第 1 个（3:4）才会真的改值
    await wrapper.findAll('.chips .chip-btn')[1]?.trigger('click')
    await flushPromises()
    await advance(350)

    // 关键断言：先证明「第二次报价真的发生了」，再证明「chip 没闪」
    expect(quoteCalls).toBe(2)
    expect(wrapper.findAll('.chip.p')[0]?.text()).toContain('12')
    expect(wrapper.text()).not.toContain('点数计算中')

    resolveSecond({ ...QUOTE, cost_points: 15 })
    await flushPromises()
    expect(wrapper.findAll('.chip.p')[0]?.text()).toContain('15')
  })

  it('受理后任务转为 failed：横幅必须念「生成失败」，不许停留在「生成中」', async () => {
    let taskCalls = 0
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/plan/plans') return { items: [PLAN], next_cursor: null }
      if (path === '/api/v1/plan/content-items') return { items: [CONTENT], next_cursor: null }
      if (path === '/api/v1/production/generation-tasks') {
        taskCalls += 1
        // 首次挂载还没有任务；确认提交后页面 refetch，这时任务已经 failed
        return { items: taskCalls === 1 ? [] : [FAILED_TASK], next_cursor: null }
      }
      if (path === '/api/v1/production/generation-tasks/task-9') return FAILED_DETAIL
      if (path === ACCEPTED.status_url) return TERMINAL_SNAPSHOT
      throw new Error(`unexpected GET ${path}`)
    })
    postMock.mockImplementation(async (path: string) =>
      path === '/api/v1/account/points-quotes' ? QUOTE : ACCEPTED,
    )

    wrapper = await mountPage()
    const submit = wrapper.findAll('button').find((item) => item.text().includes('提交生成任务'))
    expect(submit).toBeTruthy()
    await submit?.trigger('click')
    await flushPromises()

    const confirm = wrapper
      .find('[role="dialog"]')
      .findAll('button')
      .find((item) => item.text().includes('确认生成'))
    expect(confirm).toBeTruthy()
    await confirm?.trigger('click')
    await flushPromises()
    await flushPromises()
    await flushPromises()

    const banner = wrapper.findAll('.hint.p')[0]?.text() ?? ''
    expect(banner).toContain('已受理')
    expect(banner).toContain('生成失败')
    expect(banner).not.toContain('「生成中」')
  })
})
