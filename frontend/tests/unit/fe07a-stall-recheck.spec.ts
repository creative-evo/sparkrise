/**
 * FE-07A：停滞提示里「刷新」必须能收掉**轮次级**死局。
 *
 * 场景（WL-183 / FE-07B 停滞告警的边界）：连接一直 `open`，终态控制帧被
 * 中间跳吞掉。用户点「刷新」后消息重拉了、回答也出来了，但 `activeTurnId`
 * 仍非空 → 输入框永远以「上一轮还在进行」为灰，**再也不能发**。
 * 只重拉消息不核对轮次就会留下这个死角，所以这里钉住「刷新会单次核对 CH-05，
 * 终态则收尾」。
 *
 * 注意这条**不是**轮询：只在用户点击时发一次请求（FE-07B 的「31s 内零请求」断言
 * 仍然成立，见 `fe07b-stream-stall.spec.ts` ④）。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { createMemoryHistory, createRouter } from 'vue-router'

import AgentPage from '@/pages/agent/AgentPage.vue'
import { openRunStream } from '@/app/providers/sse'
import type { RunStreamOptions } from '@/app/providers/sse'
import { useSessionStore } from '@/app/providers/session'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

vi.mock('@/app/providers/sse', () => ({ openRunStream: vi.fn() }))

import { api } from '@/app/providers/http'

const getMock = api.get as unknown as Mock
const openStreamMock = openRunStream as unknown as Mock

const CONV_ID = 'conv-1'
const TURN_ID = 'turn-1'
const BASE = `/api/v1/conversation/conversations/${CONV_ID}`

let streamOptions: RunStreamOptions | null = null
/** 页面读 CH-05 时该返回什么：先 `running`，用户点刷新后变 `succeeded`。 */
let turnStatus = 'running'

async function mountAgent() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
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

beforeEach(() => {
  vi.useRealTimers()
  setActivePinia(createPinia())
  getMock.mockReset()
  openStreamMock.mockReset()
  streamOptions = null
  turnStatus = 'running'

  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.accountId = 'acct-1'
  session.tenantId = 't-1'
  session.workspaceId = 'w-1'
  session.libraryId = 'lib-1'
  session.capabilities = ['conversation_use']

  getMock.mockImplementation(async (path: string, options?: { onResponseHeaders?: (headers: Headers) => void }) => {
    if (path === '/api/v1/conversation/conversations') {
      return { items: [], next_cursor: null }
    }
    if (path === '/api/v1/asset/business-nodes') {
      return { items: [], next_cursor: null }
    }
    if (path === BASE) {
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
    if (path === `${BASE}/messages`) {
      return {
        items: [
          {
            message_id: 'msg-1',
            turn_id: TURN_ID,
            seq: 1,
            role: 'user',
            status: 'completed',
            content_text: '帮我想三个选题',
            citations: [],
            redacted_at: null,
            created_at: '2026-12-11T02:00:00Z',
          },
        ],
        has_more: false,
        next_cursor: null,
      }
    }
    if (path === `${BASE}/turns/${TURN_ID}`) {
      options?.onResponseHeaders?.(new Headers({ 'X-SR-Event-Cursor': 'pe1.synthetic.cursor.mac' }))
      return { turn_id: TURN_ID, status: turnStatus }
    }
    throw new Error(`unexpected path ${path}`)
  })

  openStreamMock.mockImplementation((_url: string, options: RunStreamOptions) => {
    streamOptions = options
    return { close: vi.fn(), lastSeq: 0 }
  })
})

function turnReadCount(): number {
  return getMock.mock.calls.filter((call) => String(call[0]) === `${BASE}/turns/${TURN_ID}`).length
}

describe('/agent：停滞提示的「刷新」要能恢复可发送状态', () => {
  it('刷新时单次核对 CH-05；终态则收掉「停止」并恢复输入框', async () => {
    const wrapper = await mountAgent()

    // 页面恢复时读到 running → 订阅 SSE，并出现「停止」按钮
    vi.useFakeTimers()
    streamOptions!.onConnection?.({ state: 'open' })
    await flushPromises()
    expect(wrapper.text()).toContain('停止')

    // 31s 无帧 → 停滞提示出现（证明这不是既有的绿测试）
    await vi.advanceTimersByTimeAsync(31_000)
    expect(wrapper.text()).toContain('事件流已 30 秒无响应')

    // 服务端其实已经跑完，只是终态帧被吞了
    turnStatus = 'succeeded'
    const readsBefore = turnReadCount()

    const refresh = wrapper.findAll('button').find((btn) => btn.text().includes('刷新'))
    expect(refresh).toBeTruthy()
    await refresh!.trigger('click')
    await flushPromises()

    // 点一次 → 一次轮次核对（不是轮询）
    expect(turnReadCount()).toBe(readsBefore + 1)
    // 终态被采信后，「停止」消失、输入框不再是「上一轮还在进行」
    expect(wrapper.text()).not.toContain('停止')
    expect(wrapper.find('textarea').attributes('disabled')).toBeUndefined()
  })
})
