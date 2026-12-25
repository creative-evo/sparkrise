/**
 * 规划页导出：把「永久 disabled」改成真实可用的契约级单测。
 *
 * 背景：后端执行器早已登记（`runtime/task_handlers.py: RUN_EXECUTOR` 的
 * `("plan", "plan.export")` → `execute_export_run`），真链路是
 * `queued → running → succeeded` + 对象存储写出产物；旧的「未登记执行器」
 * 禁用理由是过期文案，导致用户用不了已经可用的功能。
 *
 * 这里盯死四件事（错一件就会伪造成功）：
 *
 * 1. 没有 `data_view_export` → 导出按钮 disabled，且 title 写明原因；
 * 2. 有 `data_view_export` + `plan_manage` → 按钮可用（不再有别的禁用条件）；
 * 3. `PL-11` 返回 `completed` 且带 `download_url` → 出现「下载」，`href` 就是它；
 * 4. `PL-11` 返回 `pending` → **不出现**下载链接、也**不出现**「导出完成」。
 */

import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { VueQueryPlugin } from '@tanstack/vue-query'
import type { Mock } from 'vitest'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import PlanningPage from '@/pages/planning/PlanningPage.vue'
import type { PlanView } from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock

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

const PLAN: PlanView = {
  plan_id: 'plan-1',
  product_stage: 'launch',
  audience: '职场新人',
  scenes: ['通勤'],
  selling_points: ['轻便'],
  content_style: {},
  platforms: ['douyin'],
  plan_period: '2026-12-01..2026-12-07',
  period_start: '2026-12-01',
  period_end: '2026-12-07',
  status: 'ready',
  budget: null,
  pricing_currency: null,
  knowledge_ids: [],
  brand_constraints: null,
  custom_fields: {},
  workflow_run_id: null,
  revision: '3',
  confirmed_at: null,
  created_at: '2026-12-01T00:00:00+08:00',
  updated_at: '2026-12-01T00:00:00+08:00',
}

const EXPORT_PATH = '/api/v1/plan/plans/plan-1/export-requests'
const RECORD_PATH = `${EXPORT_PATH}/rec-1`
const DOWNLOAD_URL = 'http://minio.local/sparkrise/plan-export/rec-1.xlsx?X-Amz-Signature=deadbeef'

/** 每个用例改这个对象，模拟 `PL-11` 的不同状态。 */
let recordView: Record<string, unknown>

function primeGets(): void {
  getMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/plan/plans') {
      return { items: [{ ...PLAN }], next_cursor: null }
    }
    if (path === '/api/v1/plan/content-items') {
      return { items: [], next_cursor: null }
    }
    if (path === '/api/v1/asset/business-nodes') {
      return { items: [], next_cursor: null }
    }
    if (path === '/api/v1/asset/assets') {
      return { items: [], next_cursor: null }
    }
    if (path === RECORD_PATH) {
      return { ...recordView }
    }
    if (path === '/api/v1/plan/runs/run-1') {
      return {
        owner_service: 'plan',
        run_id: 'run-1',
        status: 'failed',
        run_type: 'plan.export',
        stage: null,
        progress: 100,
        last_event_seq: 4,
        revision: '1',
        error_code: 'E_EXPORT_RENDER',
        terminal: true,
        created_at: null,
        updated_at: null,
      }
    }
    throw new Error(`unexpected GET ${path}`)
  })
}

function acceptedExport(): Record<string, unknown> {
  return {
    plan_id: 'plan-1',
    run_id: 'run-1',
    run_type: 'plan.export',
    status: 'queued',
    accepted: true,
    note: '导出已受理；产物状态与下载地址见 record_id 对应查询',
    record_id: 'rec-1',
    status_url: '/api/v1/plan/runs/run-1',
  }
}

async function mountPage(capabilities: string[]): Promise<VueWrapper> {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.libraryId = 'lib-1'
  session.capabilities = capabilities

  const wrapper = mount(PlanningPage, {
    global: { plugins: [pinia, [VueQueryPlugin, { queryClient }]] },
    attachTo: document.body,
  })
  await flushPromises()
  await flushPromises()
  return wrapper
}

function buttonByText(wrapper: VueWrapper, text: string) {
  const found = wrapper.findAll('button').find((button) => button.text().includes(text))
  if (!found) {
    throw new Error(`找不到按钮：${text}`)
  }
  return found
}

/** 打开导出对话框 → 选格式 → 提交，返回提交后的 wrapper（已 flush）。 */
async function startExport(wrapper: VueWrapper, format: 'docx' | 'xlsx'): Promise<void> {
  await wrapper.find('[data-testid="plan-export"]').trigger('click')
  await flushPromises()
  await wrapper.find('[data-testid="plan-export-format"]').setValue(format)
  await buttonByText(wrapper, '开始导出').trigger('click')
  await flushPromises()
  await flushPromises()
}

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  postMock.mockReset()
  vi.restoreAllMocks()
  vi.spyOn(console, 'warn').mockImplementation(() => undefined)
  recordView = {
    record_id: 'rec-1',
    plan_id: 'plan-1',
    export_format: 'xlsx',
    status: 'pending',
    size_bytes: null,
    object_key: null,
    download_url: null,
    download_expires_at: null,
    revision: '1',
    updated_at: '2026-12-13T00:00:00+08:00',
  }
  postMock.mockResolvedValue(acceptedExport())
  primeGets()
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('导出按钮的禁用只看能力', () => {
  it('没有 data_view_export → 按钮 disabled，title 写明缺哪项能力（不露能力码）', async () => {
    const wrapper = await mountPage(['plan_manage', 'content_edit'])

    const exportButton = wrapper.find('[data-testid="plan-export"]')
    expect(exportButton.attributes('disabled')).toBeDefined()
    expect(exportButton.attributes('title')).toContain('导出能力')
    expect(exportButton.attributes('title')).not.toContain('data_view_export')

    // 底部的「批量导出」同样禁用（不是只有一个按钮在挡）
    const batch = wrapper.find('[data-testid="plan-export-batch"]')
    expect(batch.attributes('disabled')).toBeDefined()

    wrapper.unmount()
  })

  it('有 data_view_export + plan_manage → 按钮可用（不再有「链路未就绪」这种禁用）', async () => {
    const wrapper = await mountPage(['plan_manage', 'content_edit', 'data_view_export'])

    const exportButton = wrapper.find('[data-testid="plan-export"]')
    expect(exportButton.attributes('disabled')).toBeUndefined()
    expect(exportButton.attributes('title')).toBeUndefined()

    expect(wrapper.find('[data-testid="plan-export-batch"]').attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })
})

describe('导出产物：只有 completed 且带下载地址才算「导出完成」', () => {
  it('completed → 出现「导出完成 · N 字节」与下载链接，href 就是 download_url', async () => {
    recordView = {
      ...recordView,
      status: 'completed',
      size_bytes: 1879,
      object_key: 'plan-export/rec-1.xlsx',
      download_url: DOWNLOAD_URL,
      download_expires_at: '2026-12-13T00:05:00+08:00',
      revision: '2',
    }

    const wrapper = await mountPage(['plan_manage', 'content_edit', 'data_view_export'])
    await startExport(wrapper, 'xlsx')

    expect(postMock).toHaveBeenCalledTimes(1)
    const [postPath, postBody] = postMock.mock.calls[0] as [string, unknown]
    expect(postPath).toBe(EXPORT_PATH)
    expect(postBody).toEqual({ export_format: 'xlsx' })

    // 真轮询过一次 PL-11，路径带 record_id
    const recordGets = getMock.mock.calls.filter((call) => call[0] === RECORD_PATH)
    expect(recordGets.length).toBeGreaterThanOrEqual(1)

    const download = wrapper.find('[data-testid="plan-export-download"]')
    expect(download.exists()).toBe(true)
    expect(download.attributes('href')).toBe(DOWNLOAD_URL)
    expect(download.attributes('target')).toBe('_blank')

    expect(wrapper.text()).toContain('导出完成')
    expect(wrapper.text()).toContain('1879 字节')
    wrapper.unmount()
  })

  it('pending → 显示「导出中」，不出现下载链接，也不出现「导出完成」', async () => {
    const wrapper = await mountPage(['plan_manage', 'content_edit', 'data_view_export'])
    await startExport(wrapper, 'docx')

    expect(wrapper.find('[data-testid="plan-export-download"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('导出完成')
    expect(wrapper.text()).toContain('已受理')
    expect(wrapper.text()).toContain('导出中')
    // 请求体只允许 docx/xlsx，绝不传 pdf/mp4/zip（后端 pattern 直接 422）
    const [, postBody] = postMock.mock.calls[0] as [string, { export_format: string }]
    expect(['docx', 'xlsx']).toContain(postBody.export_format)
    wrapper.unmount()
  })
})
