/**
 * FE-04B（二）：`/preview` 观测页的契约级单测。
 *
 * 这里 mock 掉 `openRunStream` 与 `api`，只钉「错一次后果重」的五处：
 *
 * 1. **先取快照再连 SSE**（顺序反了会丢中间事件，而页面还会假装连续）
 * 2. 缺 `task_id` → 可恢复错误，**一个请求都不发**（不猜「最近一条任务」）
 * 3. 流内 404 → 显示「无权访问或不存在」，任务状态仍是快照说的状态
 * 4. 断流 → 显示「正在重连」，**不显示失败**
 * 5. 缺口 → 重取快照 + 用新游标重连，页面仍不判失败
 *
 * 另外钉住：终态不进 SSE；`awaiting_approval` 这类特殊态有明确文案。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'

import { ApiError } from '@/shared/api/errors'
import type { RunSnapshot } from '@/shared/api/types'
import type { RunStreamOptions } from '@/app/providers/sse'

/** mock 工厂在 import 期就会执行，所以捕获容器必须用 `vi.hoisted`。 */
const captured = vi.hoisted(() => ({
  urls: [] as string[],
  options: [] as unknown[],
  /** 调用顺序记录：快照必须在建流之前完成。 */
  order: [] as string[],
}))

vi.mock('@/app/providers/sse', () => ({
  openRunStream: vi.fn((url: string, options: unknown) => {
    captured.urls.push(url)
    captured.options.push(options)
    captured.order.push('stream')
    return { close: vi.fn(), lastSeq: 0 }
  }),
  // 页面里按帧合并；测试直接同步应用，不让断言依赖 rAF 时序
  createFrameBatcher: (apply: (batch: unknown[]) => void) => ({
    push: (item: unknown) => apply([item]),
    flush: () => {},
    cancel: () => {},
  }),
}))

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'
import { openRunStream } from '@/app/providers/sse'
import PreviewPage from '@/pages/preview/PreviewPage.vue'

const getMock = api.get as unknown as Mock
const openMock = openRunStream as unknown as Mock

const optionsAt = (index: number) => captured.options[index] as RunStreamOptions

function makeSnapshot(overrides: Partial<RunSnapshot> = {}): RunSnapshot {
  return {
    owner_service: 'production',
    run_id: 'gt_1',
    status: 'running',
    run_type: 'production.generate',
    stage: 'render',
    progress: 40,
    last_event_seq: 3,
    revision: '2',
    error_code: null,
    terminal: false,
    created_at: '2026-12-11T00:00:00Z',
    updated_at: '2026-12-11T00:01:00Z',
    ...overrides,
  }
}

async function mountPage(path: string) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/preview', name: 'preview', component: PreviewPage },
      { path: '/edit', name: 'edit', component: { template: '<div />' } },
      { path: '/plan', name: 'plan', component: { template: '<div />' } },
    ],
  })
  await router.push(path)
  await router.isReady()
  const wrapper = mount(PreviewPage, { global: { plugins: [router] } })
  await flushPromises()
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  setActivePinia(createPinia())
  getMock.mockReset()
  openMock.mockClear()
  captured.urls.length = 0
  captured.options.length = 0
  captured.order.length = 0
})

describe('观测页：先快照后 SSE', () => {
  it('先取快照（用 last_event_seq 接管游标）再连 SSE', async () => {
    getMock.mockImplementation(async (url: string) => {
      if (url.includes('generation-tasks')) {
        // 业务详情取不到不影响观测
        throw new ApiError({ kind: 'http', httpStatus: 404, code: 'E0004' })
      }
      captured.order.push('snapshot')
      return makeSnapshot()
    })

    const wrapper = await mountPage('/preview?task_id=gt_1&owner=production')

    expect(captured.order.slice(0, 2)).toEqual(['snapshot', 'stream'])
    expect(optionsAt(0).lastEventSeq).toBe(3)
    expect(captured.urls[0]).toBe('/api/v1/production/runs/gt_1/events')
    expect(wrapper.text()).toContain('进行中')
    wrapper.unmount()
  })

  it('缺 task_id → 可恢复错误，一个请求都不发', async () => {
    const wrapper = await mountPage('/preview?owner=production')

    expect(getMock).not.toHaveBeenCalled()
    expect(openMock).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('缺少任务标识')
    wrapper.unmount()
  })

  it('terminal 快照 → 不进 SSE，直接显示终态', async () => {
    getMock.mockResolvedValue(
      makeSnapshot({ status: 'succeeded', progress: 100, terminal: true }),
    )
    const wrapper = await mountPage('/preview?task_id=gt_1&owner=production')

    expect(openMock).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('已完成')
    expect(wrapper.text()).toContain('100%')
    wrapper.unmount()
  })

  it('awaiting_approval 有明确文案，不是一直转圈', async () => {
    getMock.mockResolvedValue(makeSnapshot({ status: 'awaiting_approval', stage: 'review' }))
    const wrapper = await mountPage('/preview?task_id=gt_1&owner=production')

    expect(wrapper.text()).toContain('等待审批')
    expect(wrapper.text()).toContain('审批通过后才会继续')
    wrapper.unmount()
  })
})

describe('观测页：断流与缺口都不是失败', () => {
  it('流内 404 → 显示「无权访问或不存在」，任务状态仍是快照说的', async () => {
    getMock.mockResolvedValue(makeSnapshot())
    const wrapper = await mountPage('/preview?task_id=gt_1&owner=production')

    optionsAt(0).onFatal?.(
      new ApiError({ kind: 'http', httpStatus: 404, code: 'E0004', message: 'run 不存在' }),
    )
    await flushPromises()

    expect(wrapper.text()).toContain('无权访问或不存在')
    expect(wrapper.text()).toContain('进行中')
    wrapper.unmount()
  })

  it('断流 → 显示「正在重连」，不显示失败', async () => {
    getMock.mockResolvedValue(makeSnapshot())
    const wrapper = await mountPage('/preview?task_id=gt_1&owner=production')

    optionsAt(0).onConnection?.({
      state: 'reconnecting',
      attempt: 1,
      delayMs: 2000,
      reason: 'network',
    })
    await flushPromises()

    expect(wrapper.text()).toContain('正在第 1 次重连')
    expect(wrapper.text()).toContain('任务仍在服务端运行')
    expect(wrapper.text()).not.toContain('任务失败')
    expect(wrapper.text()).toContain('进行中')
    wrapper.unmount()
  })

  it('缺口 → 重取快照并用新游标重连，页面仍不判失败', async () => {
    getMock
      .mockResolvedValueOnce(makeSnapshot())
      .mockResolvedValue(makeSnapshot({ progress: 60, last_event_seq: 9 }))
    const wrapper = await mountPage('/preview?task_id=gt_1&owner=production')

    optionsAt(0).onGap?.(4, 9)
    await flushPromises()
    await flushPromises()

    const runCalls = getMock.mock.calls.filter(([url]) => (url as string).includes('/runs/'))
    expect(runCalls).toHaveLength(2)
    expect(optionsAt(1).lastEventSeq).toBe(9)
    expect(wrapper.text()).toContain('事件流出现缺口')
    expect(wrapper.text()).toContain('已重取快照对齐')
    expect(wrapper.text()).not.toContain('任务失败')
    expect(wrapper.text()).toContain('60%')
    wrapper.unmount()
  })

  it('reset（超保留）→ 重取快照，不判失败', async () => {
    getMock
      .mockResolvedValueOnce(makeSnapshot())
      .mockResolvedValue(makeSnapshot({ last_event_seq: 12 }))
    const wrapper = await mountPage('/preview?task_id=gt_1&owner=production')

    optionsAt(0).onReset?.()
    await flushPromises()
    await flushPromises()

    expect(optionsAt(1).lastEventSeq).toBe(12)
    expect(wrapper.text()).toContain('游标超出事件保留范围')
    expect(wrapper.text()).not.toContain('任务失败')
    wrapper.unmount()
  })
})
