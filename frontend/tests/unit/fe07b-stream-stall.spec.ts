/**
 * FE-07B：`/agent` 的「流疑似停滞」显式告警。
 *
 * 背景（WL-183 收尾）：终态帧的双端缺陷修好之后，我们把无条件 2s 轮询降级成
 * 「仅断线时轮询」。代价是出现一种新的静默失败：**连接是 open 的，但状态帧
 * 被代理/网关吞掉**——用户只会盯着一个永不前进的进度条，既不知道出了什么事，
 * 也不知道能做什么。
 *
 * 这里钉住三件事（对应主理人给的硬约束）：
 * 1. `open` 且 30s 无帧 → 出现可见提示
 * 2. 收到**任意**帧（消息帧或控制帧）→ 提示消失并重新计时
 * 3. 提示本身**不是伪装的轮询**：推进 31s 期间不得自动发起任何 CH-05 请求，
 *    也不得单方面把轮次判成失败（任务可能还在服务端跑）
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { createMemoryHistory, createRouter } from 'vue-router'

import AgentPage from '@/pages/agent/AgentPage.vue'
import { openRunStream } from '@/app/providers/sse'
import type { RunStreamOptions } from '@/app/providers/sse'
import { useSessionStore } from '@/app/providers/session'
import type { ConversationMessageView, ConversationView } from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

// SSE 客户端整体替换：测试要能**手动**驱动 onConnection / onEvent / onControl，
// 否则没法构造「连接 open 但没帧」这个状态。
vi.mock('@/app/providers/sse', () => ({ openRunStream: vi.fn() }))

import { api } from '@/app/providers/http'

const getMock = api.get as unknown as Mock
const openStreamMock = openRunStream as unknown as Mock

const CONV_ID = 'conv-1'
const TURN_ID = 'turn-1'
const BASE = `/api/v1/conversation/conversations/${CONV_ID}`

let streamOptions: RunStreamOptions | null = null
let closeStreamSpy: Mock
/** 刷新时 CH-05 返回什么：非终态 / 抛错（用于钉住「不该恢复可发送」的两条分支） */
let turnReadStatus = 'running'
let turnReadShouldThrow = false

function conversation(): ConversationView {
  return {
    conversation_id: CONV_ID,
    title: '选题讨论',
    status: 'active',
    workspace_id: 'w-1',
    library_id: 'lib-1',
    business_node_id: 'node-1',
    created_at: '2026-12-11T02:00:00Z',
    revision: '4',
  }
}

function message(): ConversationMessageView {
  return {
    message_id: 'msg-1',
    turn_id: TURN_ID,
    seq: 1,
    role: 'user',
    status: 'completed',
    content_text: '帮我想三个选题',
    citations: [],
    redacted_at: null,
    created_at: '2026-12-11T02:00:00Z',
  }
}

function signedInSession(): void {
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.accountId = 'acct-1'
  session.displayName = '本人'
  session.tenantId = 't-1'
  session.workspaceId = 'w-1'
  session.libraryId = 'lib-1'
  session.capabilities = ['conversation_use']
}

async function mountAgent() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/home', component: { template: '<div>home</div>' } },
      { path: '/agent', component: AgentPage },
      { path: '/agent/:conversationId', component: AgentPage },
    ],
  })
  await router.push(`/agent/${CONV_ID}`)
  await router.isReady()
  const wrapper = mount(AgentPage, {
    global: {
      plugins: [
        router,
        [
          VueQueryPlugin,
          { queryClient: new QueryClient({ defaultOptions: { queries: { retry: false } } }) },
        ],
      ],
    },
  })
  await flushPromises()
  return wrapper
}

/** 统计「CH-05 轮次读接口」被调了几次——用来证明停滞提示不是轮询。 */
function turnReadCount(): number {
  return getMock.mock.calls.filter(
    (call) => String(call[0]) === `${BASE}/turns/${TURN_ID}`,
  ).length
}

beforeEach(() => {
  setActivePinia(createPinia())
  getMock.mockReset()
  openStreamMock.mockReset()
  streamOptions = null
  closeStreamSpy = vi.fn()
  turnReadStatus = 'running'
  turnReadShouldThrow = false

  signedInSession()

  getMock.mockImplementation(async (path: string, options?: { onResponseHeaders?: (headers: Headers) => void }) => {
    if (path === '/api/v1/conversation/conversations') {
      return { items: [conversation()], next_cursor: null }
    }
    if (path === '/api/v1/asset/business-nodes') {
      return { items: [], next_cursor: null }
    }
    if (path === BASE) {
      return conversation()
    }
    if (path === `${BASE}/messages`) {
      return { items: [message()], has_more: false, next_cursor: null }
    }
    if (path === `${BASE}/turns/${TURN_ID}`) {
      options?.onResponseHeaders?.(new Headers({ 'X-SR-Event-Cursor': 'pe1.synthetic.cursor.mac' }))
      if (turnReadShouldThrow) {
        throw new Error('network down')
      }
      // 默认 running：页面因此会订阅 SSE，且不会认为它已终态
      return { turn_id: TURN_ID, status: turnReadStatus }
    }
    throw new Error(`unexpected path ${path}`)
  })

  openStreamMock.mockImplementation((_url: string, options: RunStreamOptions) => {
    streamOptions = options
    return { close: closeStreamSpy, lastSeq: 0 }
  })
})

afterEach(() => {
  vi.useRealTimers()
})

describe('/agent：流疑似停滞的显式告警', () => {
  it('① 连接 open 且 31s 无任何帧 → 出现可见提示（role=status，不判失败，给刷新出口）', async () => {
    const wrapper = await mountAgent()
    expect(streamOptions).not.toBeNull()

    // 先走一段「连接中」再 open：与真实时序一致（open 时才会停掉兜底轮询）
    vi.useFakeTimers()
    streamOptions!.onConnection?.({ state: 'connecting' })
    streamOptions!.onConnection?.({ state: 'open' })

    // 30s 未到：不该提前打扰用户
    await vi.advanceTimersByTimeAsync(29_000)
    expect(wrapper.text()).not.toContain('事件流已 30 秒无响应')

    await vi.advanceTimersByTimeAsync(2_000)

    const banner = wrapper.find('[role="status"].agent__stall')
    expect(banner.exists()).toBe(true)
    expect(wrapper.text()).toContain('事件流已 30 秒无响应')
    // 硬约束 2：不能替用户判失败（任务可能还在服务端跑）
    expect(wrapper.text()).not.toContain('本轮：失败')
    // role 必须是 status 而不是 alert：不是错误级别，读屏不该被打断
    expect(wrapper.find('[role="alert"].agent__stall').exists()).toBe(false)
    // 硬约束 3：给出可执行出口
    expect(wrapper.text()).toContain('刷新')
  })

  it('② 收到任意帧（控制帧或消息帧）→ 立即可见状态复位，且计时重置', async () => {
    const wrapper = await mountAgent()

    vi.useFakeTimers()
    streamOptions!.onConnection?.({ state: 'open' })
    await vi.advanceTimersByTimeAsync(31_000)
    expect(wrapper.text()).toContain('事件流已 30 秒无响应')

    // 一帧控制帧到达 → 立刻恢复
    streamOptions!.onControl?.('turn.status', { turn_id: TURN_ID, status: 'running' })
    await flushPromises()
    expect(wrapper.text()).not.toContain('事件流已 30 秒无响应')

    // 重置的是「计时」而不是「开关」：再走 29s 仍安静，29+2s 应再次提示
    await vi.advanceTimersByTimeAsync(29_000)
    expect(wrapper.text()).not.toContain('事件流已 30 秒无响应')
    await vi.advanceTimersByTimeAsync(2_000)
    expect(wrapper.text()).toContain('事件流已 30 秒无响应')

    // 消息帧同样算活跃（两条路径都要复位）
    streamOptions!.onEvent?.({
      seq: 2,
      type: 'message.final',
      payload: {
        message_id: 'msg-2',
        turn_id: TURN_ID,
        seq: 2,
        role: 'assistant',
        status: 'completed',
        content_text: '三个选题如下',
        created_at: '2026-12-11T02:01:00Z',
      },
      occurredAt: null,
      traceId: null,
    })
    await flushPromises()
    expect(wrapper.text()).not.toContain('事件流已 30 秒无响应')
  })

  it('③ 连接离开 open（重连中）→ 提示消失、计时清除，不叠加', async () => {
    const wrapper = await mountAgent()

    vi.useFakeTimers()
    streamOptions!.onConnection?.({ state: 'open' })
    await vi.advanceTimersByTimeAsync(31_000)
    expect(wrapper.text()).toContain('事件流已 30 秒无响应')

    // 转入重连：停滞提示让位给重连语义，不再重复警告
    streamOptions!.onConnection?.({
      state: 'reconnecting',
      attempt: 1,
      delayMs: 1000,
      reason: 'eof',
    })
    await flushPromises()
    expect(wrapper.text()).not.toContain('事件流已 30 秒无响应')

    // 重连期间即便时间继续走，也不该冒出来（说明计时器已被清掉）
    await vi.advanceTimersByTimeAsync(60_000)
    expect(wrapper.text()).not.toContain('事件流已 30 秒无响应')
  })

  it('④ 31s 停滞期间**不自动发起任何 CH-05 请求**（证明它不是伪装的轮询）', async () => {
    const wrapper = await mountAgent()

    vi.useFakeTimers()
    streamOptions!.onConnection?.({ state: 'connecting' })
    streamOptions!.onConnection?.({ state: 'open' })

    const readsAtOpen = turnReadCount()
    const allCallsAtOpen = getMock.mock.calls.length

    await vi.advanceTimersByTimeAsync(31_000)
    // 提示确实出现了，否则这条断言会因为「什么都没发生」而假绿
    expect(wrapper.text()).toContain('事件流已 30 秒无响应')

    // 硬约束 1：不是轮询——期间一次轮次读请求都没有，也没有任何新的 api 调用
    expect(turnReadCount()).toBe(readsAtOpen)
    expect(getMock.mock.calls.length).toBe(allCallsAtOpen)

    // 手动点「刷新」才允许发请求（用户主动动作）
    const refresh = wrapper.findAll('button').find((btn) => btn.text().includes('刷新'))
    expect(refresh).toBeTruthy()
    await refresh!.trigger('click')
    await flushPromises()
    expect(getMock.mock.calls.length).toBeGreaterThan(allCallsAtOpen)
  })
})


describe('/agent：停滞「刷新」的三条分支（正向只该有一条恢复可发送）', () => {
  /**
   * 负向断言与正向「结果态」互补：
   * - 终态 → 该恢复可发送（`fe07a-stall-recheck.spec.ts` 已覆盖）
   * - 非终态 / 读失败 → **不该**恢复可发送
   *
   * 为什么必须钉：若有人图省事写成「点刷新即清 activeTurnId」，界面会假装上一轮
   * 结束了，用户能在服务端还在跑时再发一条，撞唯一键后看到 CALL_SLOT_OCCUPIED(409)，
   * 比禁用输入框更难解释。
   */
  function draftBox(wrapper: ReturnType<typeof mount>) {
    return wrapper.find('#agent-draft')
  }

  it('⑤ 刷新时轮次仍是 running → 保持禁用（只更新状态文案，不假装结束）', async () => {
    const wrapper = await mountAgent()

    vi.useFakeTimers()
    streamOptions!.onConnection?.({ state: 'open' })
    await vi.advanceTimersByTimeAsync(31_000)

    // 前置：轮次进行中 → 输入框本来就禁用，且有「停止」按钮
    expect(draftBox(wrapper).attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('停止')

    turnReadStatus = 'running'
    const refresh = wrapper.findAll('button').find((btn) => btn.text().includes('刷新'))
    expect(refresh).toBeTruthy()
    await refresh!.trigger('click')
    await flushPromises()

    // 关键：刷新没有让界面「假装上一轮结束」
    expect(draftBox(wrapper).attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('停止')
    // 提示本身被这次点击清掉（重新计时），但用户仍受上一轮占用约束
    expect(wrapper.text()).not.toContain('事件流已 30 秒无响应')
  })

  it('⑥ 刷新时 CH-05 读失败 → 不改已展示内容、仍禁用，30s 后提示重现（出口还在）', async () => {
    const wrapper = await mountAgent()

    vi.useFakeTimers()
    streamOptions!.onConnection?.({ state: 'open' })
    await vi.advanceTimersByTimeAsync(31_000)
    expect(wrapper.text()).toContain('事件流已 30 秒无响应')

    const textBefore = wrapper.text()
    turnReadShouldThrow = true

    const refresh = wrapper.findAll('button').find((btn) => btn.text().includes('刷新'))
    expect(refresh).toBeTruthy()
    await refresh!.trigger('click')
    await flushPromises()

    // 不弹错、不清内容、不动轮次占用
    expect(draftBox(wrapper).attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('停止')
    expect(wrapper.text()).toContain('帮我想三个选题')
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    expect(textBefore).toContain('帮我想三个选题')

    // 手动出口不能因为一次失败就消失：重新计时到点后提示会回来
    await vi.advanceTimersByTimeAsync(31_000)
    expect(wrapper.text()).toContain('手动恢复')
  })
})
