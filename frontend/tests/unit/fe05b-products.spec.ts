/**
 * FE-05B（`/products`）契约级单测。
 *
 * 六处「错一次后果重」的点：
 *
 * 1. 空态要给引导动作，不留空白
 * 2. `next_cursor === null` → 不出现「加载更多」
 * 3. **能力独立**：没有 `data_view_export` 时只灰掉导出，编辑仍可用
 * 4. 下载**每次**都重新申请短签名（不缓存 URL）
 * 5. 导出后只显示「导出中」，绝不显示「已导出」
 * 6. 归档要二次确认：点「归档」不发写请求，点「确认归档」才发
 */

import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import type {
  ArtifactView,
  GenerationTaskListResponse,
  GenerationTaskSummary,
} from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'
import ProductsPage from '@/pages/products/ProductsPage.vue'
import ExportDialog from '@/pages/products/ExportDialog.vue'

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock
const patchMock = api.patch as unknown as Mock

// jsdom 没有实现 <dialog> 的 showModal/close，这里补最小实现
beforeAll(() => {
  const proto = HTMLDialogElement.prototype as unknown as Record<string, unknown>
  if (typeof proto.showModal !== 'function') {
    proto.showModal = function showModal(this: HTMLDialogElement) {
      this.setAttribute('open', '')
    }
    proto.close = function close(this: HTMLDialogElement) {
      this.removeAttribute('open')
    }
  }
})

const makeTask = (overrides: Partial<GenerationTaskSummary> = {}): GenerationTaskSummary => ({
  task_id: 'gt_0000000001',
  content_id: 'ct_0000000001',
  mode: 'video',
  ratio: '9:16',
  status: 'succeeded',
  progress: 100,
  cost_points: 120,
  artifact_id: 'af_0000000001',
  has_output: true,
  error_code: null,
  created_at: '2026-12-10T08:00:00Z',
  finished_at: '2026-12-10T08:10:00Z',
  revision: '3',
  ...overrides,
})

const ARTIFACT: ArtifactView = {
  artifact_id: 'af_0000000001',
  library_id: 'lib-1',
  business_node_id: 'bn_0000000001',
  content_id: 'ct_0000000001',
  task_id: 'gt_0000000001',
  version_no: 1,
  status: 'ready',
  archived: false,
  file_key: 'assets/tenant/af.mp4',
  cover_key: null,
  ai_label: true,
  model_version_id: null,
  producer_service: 'production',
  producer_run_id: 'run-1',
  producer_attempt_id: null,
  edit_version_ref: null,
  object_id: 'ob_1',
  revision: '3',
  created_at: '2026-12-10T08:00:00Z',
  updated_at: '2026-12-10T08:00:00Z',
}

function prime(page: GenerationTaskListResponse): void {
  getMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/production/generation-tasks') {
      return page
    }
    if (path.startsWith('/api/v1/asset/artifacts/')) {
      return ARTIFACT
    }
    throw new Error(`unexpected path ${path}`)
  })
}

async function mountPage(capabilities: string[]) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.libraryId = 'lib-1'
  session.capabilities = capabilities

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div />' } },
      { path: '/generate', component: { template: '<div />' } },
      { path: '/edit', name: 'edit', component: { template: '<div />' } },
    ],
  })
  await router.push('/')
  await router.isReady()

  const wrapper = mount(ProductsPage, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  await flushPromises()
  return { wrapper, router }
}

const buttonByText = (wrapper: VueWrapper, text: string) =>
  wrapper.findAll('button').find((btn) => btn.text() === text)

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  postMock.mockReset()
  patchMock.mockReset()
  // 下载成功后组件会点一个 <a>，jsdom 里不需要真的导航
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined)
  vi.spyOn(console, 'warn').mockImplementation(() => undefined)
})

describe('成品列表：三层空态与游标分页', () => {
  it('没有任何成品 → 空态 + 去生成页的引导动作', async () => {
    prime({ items: [], next_cursor: null })
    const { wrapper } = await mountPage(['content_edit', 'data_view_export', 'asset_manage'])
    expect(wrapper.text()).toContain('还没有成品')
    expect(wrapper.text()).toContain('去生成页')
    wrapper.unmount()
  })

  it('有任务在跑但都没出片 → 空态说明「不是没数据，是还没出片」', async () => {
    prime({
      items: [makeTask({ has_output: false, artifact_id: null, status: 'running', progress: 40 })],
      next_cursor: null,
    })
    const { wrapper } = await mountPage(['content_edit'])
    expect(wrapper.text()).toContain('还没有成品')
    expect(wrapper.text()).toContain('还在生成中')
    wrapper.unmount()
  })

  it('next_cursor 为 null → 不出现「加载更多」', async () => {
    prime({ items: [makeTask()], next_cursor: null })
    const { wrapper } = await mountPage(['content_edit'])
    expect(wrapper.text()).not.toContain('加载更多')
    expect(wrapper.text()).toContain('已到本列表末尾')
    wrapper.unmount()
  })

  it('next_cursor 有值 → 出现「加载更多」', async () => {
    prime({ items: [makeTask()], next_cursor: 'cursor-2' })
    const { wrapper } = await mountPage(['content_edit'])
    expect(wrapper.text()).toContain('加载更多')
    wrapper.unmount()
  })
})

describe('能力分离：三个能力各管一摊', () => {
  it('没有 data_view_export → 导出/下载禁用，编辑仍可用并能进入编辑', async () => {
    prime({ items: [makeTask()], next_cursor: null })
    const { wrapper, router } = await mountPage(['content_edit'])
    await flushPromises()

    const exportBtn = buttonByText(wrapper, '导出')
    const downloadBtn = buttonByText(wrapper, '下载')
    const editBtn = buttonByText(wrapper, '编辑')

    expect(exportBtn?.attributes('disabled')).toBeDefined()
    expect(exportBtn?.attributes('title')).toContain('导出能力')
    expect(exportBtn?.attributes('title')).not.toContain('data_view_export')
    expect(downloadBtn?.attributes('disabled')).toBeDefined()
    // 关键：导出被禁用不代表编辑被禁用
    expect(editBtn?.attributes('disabled')).toBeUndefined()

    await editBtn?.trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/edit')
    expect(router.currentRoute.value.query.task_id).toBe('gt_0000000001')

    wrapper.unmount()
  })

  it('没有 asset_manage → 归档禁用，导出仍可用', async () => {
    prime({ items: [makeTask()], next_cursor: null })
    const { wrapper } = await mountPage(['content_edit', 'data_view_export'])

    expect(buttonByText(wrapper, '归档')?.attributes('disabled')).toBeDefined()
    expect(buttonByText(wrapper, '归档')?.attributes('title')).toContain('素材管理能力')
    expect(buttonByText(wrapper, '归档')?.attributes('title')).not.toContain('asset_manage')
    expect(buttonByText(wrapper, '导出')?.attributes('disabled')).toBeUndefined()

    wrapper.unmount()
  })
})

describe('下载：短签名每次现取', () => {
  it('点两次下载 → 发两次 download-grants，且各用各的幂等键', async () => {
    prime({ items: [makeTask()], next_cursor: null })
    postMock.mockResolvedValue({
      download_url: 'https://oss.example.com/signed?x=1',
      object_key: 'assets/tenant/af.mp4',
      expires_at: '2026-12-11T00:05:00Z',
      purpose: 'download',
    })
    const { wrapper } = await mountPage(['content_edit', 'data_view_export'])

    await buttonByText(wrapper, '下载')?.trigger('click')
    await flushPromises()
    await buttonByText(wrapper, '下载')?.trigger('click')
    await flushPromises()

    const grantCalls = postMock.mock.calls.filter(
      (call) => call[0] === '/api/v1/asset/download-grants',
    )
    expect(grantCalls).toHaveLength(2)
    // 不缓存：第二次仍然重新申请，而不是复用第一次的 URL
    const keys = grantCalls.map((call) => (call[2] as { idempotencyKey: string }).idempotencyKey)
    expect(new Set(keys).size).toBe(2)
    expect(grantCalls[0][1]).toMatchObject({ artifact_id: 'af_0000000001', purpose: 'download' })

    wrapper.unmount()
  })
})

describe('导出：异步，只能显示「导出中」', () => {
  it('提交后出现「导出中」，且不出现「已导出」', async () => {
    prime({ items: [makeTask()], next_cursor: null })
    postMock.mockResolvedValue({
      record_id: 'ex_0000000001',
      status: 'pending',
      accepted: true,
      idempotent: false,
      formats: ['pdf'],
    })
    const { wrapper } = await mountPage(['content_edit', 'data_view_export', 'asset_manage'])

    await buttonByText(wrapper, '导出')?.trigger('click')
    await flushPromises()

    const dialog = wrapper.findComponent(ExportDialog)
    // 业务节点从产物详情带出（AS-26 才有这个字段）
    const inputs = dialog.findAll('input')
    expect((inputs[0].element as HTMLInputElement).value).toBe('bn_0000000001')

    await dialog.findAll('button').find((btn) => btn.text() === '提交导出')?.trigger('click')
    await flushPromises()

    const exportCall = postMock.mock.calls.find(
      (call) => call[0] === '/api/v1/asset/export-requests',
    )
    expect(exportCall?.[1]).toMatchObject({
      business_node_id: 'bn_0000000001',
      source_service: 'production',
      artifact_id: 'af_0000000001',
      content_id: 'ct_0000000001',
      formats: ['pdf'],
    })

    expect(wrapper.text()).toContain('导出中')
    expect(wrapper.text()).toContain('ex_00000')
    expect(wrapper.text()).not.toContain('已导出')

    wrapper.unmount()
  })

  it('业务节点为空时不发请求，先给出可读原因', async () => {
    prime({ items: [makeTask()], next_cursor: null })
    const { wrapper } = await mountPage(['content_edit', 'data_view_export'])

    await buttonByText(wrapper, '导出')?.trigger('click')
    await flushPromises()

    const dialog = wrapper.findComponent(ExportDialog)
    await dialog.findAll('button').find((btn) => btn.text() === '提交导出')?.trigger('click')
    await flushPromises()

    expect(postMock).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('业务节点是导出记录的必填归属')

    wrapper.unmount()
  })
})

describe('归档：显式确认才发写请求', () => {
  it('点「归档」不写；点「确认归档」才 PATCH，且 If-Match 用现取的 revision', async () => {
    prime({ items: [makeTask()], next_cursor: null })
    patchMock.mockResolvedValue({ ...ARTIFACT, archived: true, revision: '4' })
    const { wrapper } = await mountPage(['content_edit', 'asset_manage', 'data_view_export'])

    await buttonByText(wrapper, '归档')?.trigger('click')
    await flushPromises()
    expect(patchMock).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('回收站')

    await buttonByText(wrapper, '确认归档')?.trigger('click')
    await flushPromises()

    expect(patchMock).toHaveBeenCalledTimes(1)
    const [path, body, options] = patchMock.mock.calls[0] as [
      string,
      unknown,
      { headers: Record<string, string> },
    ]
    expect(path).toBe('/api/v1/asset/artifacts/af_0000000001')
    expect(body).toEqual({ archived: true })
    expect(options.headers['If-Match']).toBe('3')

    wrapper.unmount()
  })
})
