/**
 * FE-04C（W5 / 66 §12 页面与断线恢复）：受理后的真实进度链路。
 *
 * 1. 受理返回 events_url / status_url 后**优先走 SSE**（openRunStream），
 *    快照（onSnapshot）更新页面进度；终态关闭连接。
 * 2. SSE 不可用（onFatal / onConnection reconnecting）→ **回退 status_url 有界轮询**，
 *    不重发提交请求。
 * 3. 断线不重发任务：POST 只调用一次。
 * 4. 进度块有无障碍语义（role="progressbar" + aria-valuenow / aria-label）。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import GenerationPage from '@/pages/generation/GenerationPage.vue'

const openRunStreamMock = vi.fn()
vi.mock('@/app/providers/sse', () => ({
  openRunStream: (...args: unknown[]) => openRunStreamMock(...args),
}))

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock

const PLAN = {
  plan_id: 'plan-1', product_stage: 'launch', audience: '新客', scenes: [],
  selling_points: [], content_style: {}, platforms: [], plan_period: '2026-12',
  period_start: null, period_end: null, status: 'draft', budget: null,
  pricing_currency: null, knowledge_ids: [], brand_constraints: null,
  custom_fields: {}, workflow_run_id: null, revision: '1',
  confirmed_at: null, created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-01T00:00:00Z',
}

const CONTENT = {
  content_id: 'cnt-1', plan_id: 'plan-1', schedule_date: '2026-12-20',
  content_type: 'video', title: '双十一预热', status: 'confirmed',
  current_script_revision_id: 'scr-2', confirmed_script_revision_id: 'scr-2',
  requires_reconfirmation: false,
}

const SCRIPT_REVISION = {
  script_revision_id: 'scr-2', content_id: 'cnt-1', version_no: 2,
  title: '双十一预热 · 口播', script: '每天早上，都像赶一场接力。',
  storyboard: null, bgm_suggestion: null, cover_suggestion: null, input_hash: null,
  content_hash: 'b'.repeat(64), source_service: null, source_version_id: null,
  status: 'confirmed', confirmed_by: null, confirmed_at: null,
}

const QUOTE = {
  content_id: 'cnt-1', quote_id: 'quote-1', cost_points: 12,
  breakdown: [], valid_until: '2099-01-01T00:00:00Z', pricing_version: 'v1',
}

const ACCEPTED = {
  task_id: 'task-42', cost_points: 12, points_reservation_id: 'resv_task-42',
  revision: '1', accepted: true, note: '已受理', owner_service: 'production',
  run_id: 'run-42', status_url: '/svc/status/run-42', events_url: '/svc/events/run-42',
}

const SNAPSHOT = {
  owner_service: 'production', run_id: 'run-42', status: 'generating',
  run_type: 'production.generate', stage: 'render', progress: 55,
  last_event_seq: 4, revision: '1', error_code: null, terminal: false,
  created_at: null, updated_at: null,
}

function primeReads(): void {
  getMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/plan/plans') return { items: [PLAN], next_cursor: null }
    if (path === '/api/v1/plan/content-items/cnt-1') return CONTENT
    if (path === '/api/v1/plan/script-revisions/scr-2') return SCRIPT_REVISION
    if (path === '/api/v1/plan/content-items') return { items: [CONTENT], next_cursor: null }
    if (path === '/api/v1/production/generation-tasks') return { items: [], next_cursor: null }
    if (path === ACCEPTED.status_url) return SNAPSHOT
    throw new Error(`unexpected GET ${path}`)
  })
}

async function mountPage() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.workspaceId = 'ws-1'
  session.libraryId = 'lib-1'
  session.capabilities = ['plan_manage', 'content_edit']
  session.csrfToken = 'csrf-test-token'
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'home', component: { template: '<div />' } },
      { path: '/generate', name: 'generate', component: GenerationPage },
      { path: '/preview', name: 'preview', component: { template: '<div />' } },
      { path: '/script', name: 'script', component: { template: '<div />' } },
      { path: '/settings', name: 'settings', component: { template: '<div />' } },
    ],
  })
  await router.push({ path: '/generate', query: { content_id: 'cnt-1' } })
  const wrapper = mount(GenerationPage, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  await flushPromises()
  return wrapper
}

async function submitAndAccept(wrapper: Awaited<ReturnType<typeof mountPage>>) {
  const button = wrapper.findAll('button').find((item) => item.text().includes('提交生成任务'))
  expect(button).toBeTruthy()
  await button?.trigger('click')
  await flushPromises()
  const confirm = wrapper.find('[role="dialog"]').findAll('button').find((b) => b.text().includes('确认生成'))
  expect(confirm).toBeTruthy()
  await confirm?.trigger('click')
  await flushPromises()
  await flushPromises()
}

function taskPosts() {
  return postMock.mock.calls.filter((call) => call[0] === '/api/v1/production/generation-tasks')
}

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  postMock.mockReset()
  openRunStreamMock.mockReset()
  primeReads()
  postMock.mockImplementation(async (path: string) =>
    path === '/api/v1/account/points-quotes' ? QUOTE : ACCEPTED,
  )
  vi.spyOn(window, 'confirm').mockImplementation(() => true)
})

describe('W5 受理后 SSE 与断线回退', () => {
  it('受理后优先打开 events_url SSE，快照更新进度', async () => {
    const handle = { close: vi.fn(), lastSeq: 0 }
    let captured: any = null
    openRunStreamMock.mockImplementation((url: string, opts: any) => {
      captured = { url, opts }
      return handle
    })
    const wrapper = await mountPage()
    await submitAndAccept(wrapper)

    expect(openRunStreamMock).toHaveBeenCalledTimes(1)
    expect(captured.url).toBe(ACCEPTED.events_url)
    // 服务端快照（非终态）经 onSnapshot 更新页面进度
    captured.opts.onSnapshot({ ...SNAPSHOT, terminal: false })
    await flushPromises()
    const bar = wrapper.find('[role="progressbar"]')
    expect(bar.exists()).toBe(true)
    expect(bar.attributes('aria-valuenow')).toBe('55')
    expect(wrapper.text()).toContain('55%')
    // 终态关闭连接
    captured.opts.onSnapshot({ ...SNAPSHOT, status: 'succeeded', terminal: true })
    await flushPromises()
    expect(handle.close).toHaveBeenCalled()
    wrapper.unmount()
  })

  it('SSE onFatal → 回退 status_url 轮询，且不重发提交', async () => {
    let opts: any = null
    openRunStreamMock.mockImplementation((_url: string, o: any) => {
      opts = o
      return { close: vi.fn(), lastSeq: 0 }
    })
    const wrapper = await mountPage()
    await submitAndAccept(wrapper)
    const postsBefore = taskPosts().length
    expect(postsBefore).toBe(1)

    opts.onFatal(new Error('sse down'))
    await flushPromises()
    await flushPromises()

    // 轮询 status_url 拿到服务端快照（真实进度）
    expect(getMock.mock.calls.some((c) => c[0] === ACCEPTED.status_url)).toBe(true)
    expect(wrapper.text()).toContain('55%')
    expect(taskPosts().length).toBe(postsBefore)
    wrapper.unmount()
  })

  it('进度块带无障碍语义（role=progressbar + aria-label）', async () => {
    openRunStreamMock.mockImplementation(() => ({ close: vi.fn(), lastSeq: 0 }))
    const wrapper = await mountPage()
    await submitAndAccept(wrapper)
    const bar = wrapper.find('[role="progressbar"]')
    expect(bar.exists()).toBe(true)
    expect(bar.attributes('aria-valuemin')).toBe('0')
    expect(bar.attributes('aria-valuemax')).toBe('100')
    expect(bar.attributes('aria-label')).toContain('生成进度')
    wrapper.unmount()
  })
})
