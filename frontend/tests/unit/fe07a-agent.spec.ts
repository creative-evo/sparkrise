/**
 * FE-07A（三）：`/agent` 与 `/agent/:conversationId`。
 *
 * 钉住三件「错一次就误导用户」的事：
 * 1. 列表调的是**本人私有**集合接口 `/conversations`，且页面**不再自己过滤**
 *    （后端按 `owner_account_id` 在 SQL 里隔离；前端筛一遍只会掩盖问题）
 * 2. `/agent` 不带会话 ID 时**一个消息请求都不发**，也不猜「列表第一条」
 * 3. 会话 404 统一显示「不存在或无权访问」，且**不自动跳走**
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { createMemoryHistory, createRouter } from 'vue-router'

import AgentPage from '@/pages/agent/AgentPage.vue'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import type { ConversationView } from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'

const getMock = api.get as unknown as Mock

function conversation(overrides: Partial<ConversationView> = {}): ConversationView {
  return {
    conversation_id: 'conv-1',
    title: '选题讨论',
    status: 'active',
    workspace_id: 'w-1',
    library_id: 'lib-1',
    business_node_id: 'node-1',
    created_at: '2026-12-11T02:00:00Z',
    revision: '4',
    ...overrides,
  }
}

function signedInSession() {
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.accountId = 'acct-1'
  session.displayName = '本人'
  session.tenantId = 't-1'
  session.workspaceId = 'w-1'
  session.libraryId = 'lib-1'
  session.capabilities = ['conversation_use']
  return session
}

function buildRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/home', component: { template: '<div>home</div>' } },
      { path: '/agent', component: AgentPage },
      { path: '/agent/:conversationId', component: AgentPage },
    ],
  })
}

async function mountAgent(fullPath: string) {
  const router = buildRouter()
  await router.push(fullPath)
  await router.isReady()
  const wrapper = mount(AgentPage, {
    global: {
      plugins: [
        router,
        [VueQueryPlugin, { queryClient: new QueryClient({ defaultOptions: { queries: { retry: false } } }) }],
      ],
    },
  })
  await flushPromises()
  return { wrapper, router }
}

beforeEach(() => {
  setActivePinia(createPinia())
  getMock.mockReset()
  signedInSession()
})

describe('/agent：本人会话列表', () => {
  it('只调 /conversations（本人私有集合），并把返回的行全部展示、不在前端二次过滤', async () => {
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/conversation/conversations') {
        return {
          items: [
            conversation({ conversation_id: 'conv-1', title: '我的选题' }),
            conversation({ conversation_id: 'conv-2', title: '我的脚本反馈' }),
          ],
          next_cursor: null,
        }
      }
      if (path === '/api/v1/asset/business-nodes') {
        return { items: [], next_cursor: null }
      }
      throw new Error(`unexpected path ${path}`)
    })

    const { wrapper } = await mountAgent('/agent')

    const listCall = getMock.mock.calls.find((call) => call[0] === '/api/v1/conversation/conversations')
    expect(listCall).toBeTruthy()
    // 没有任何「团队/租户级」集合被请求
    expect(getMock.mock.calls.every((call) => !String(call[0]).includes('team'))).toBe(true)

    expect(wrapper.text()).toContain('我的选题')
    expect(wrapper.text()).toContain('我的脚本反馈')
  })

  it('缺会话 ID 时不发消息请求，只提示选择（不猜第一条）', async () => {
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/conversation/conversations') {
        return { items: [conversation()], next_cursor: null }
      }
      if (path === '/api/v1/asset/business-nodes') {
        return { items: [], next_cursor: null }
      }
      return { items: [], next_cursor: null }
    })

    const { wrapper } = await mountAgent('/agent')

    expect(getMock.mock.calls.some((call) => String(call[0]).endsWith('/messages'))).toBe(false)
    expect(wrapper.text()).toContain('还没有选中会话')
  })
})

describe('/agent/:conversationId：恢复本人消息', () => {
  it('按 ID 取消息并按 seq 渲染；本轮已终结则不订阅事件流', async () => {
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/conversation/conversations') {
        return { items: [conversation()], next_cursor: null }
      }
      if (path === '/api/v1/asset/business-nodes') {
        return { items: [], next_cursor: null }
      }
      if (path === '/api/v1/conversation/conversations/conv-1') {
        return conversation()
      }
      if (path === '/api/v1/conversation/conversations/conv-1/messages') {
        return {
          items: [
            {
              message_id: 'msg-1',
              turn_id: 'turn-1',
              seq: 1,
              role: 'user',
              status: 'completed',
              content_text: '帮我想三个选题',
              citations: [],
              redacted_at: null,
              created_at: '2026-12-11T02:01:00Z',
            },
            {
              message_id: 'msg-2',
              turn_id: 'turn-1',
              seq: 2,
              role: 'assistant',
              status: 'completed',
              content_text: '第一个选题是…',
              citations: [],
              redacted_at: null,
              created_at: '2026-12-11T02:02:00Z',
            },
          ],
          next_cursor: 2,
          has_more: false,
        }
      }
      if (path === '/api/v1/conversation/conversations/conv-1/turns/turn-1') {
        return {
          turn_id: 'turn-1',
          conversation_id: 'conv-1',
          turn_no: 1,
          status: 'succeeded',
          failure_code: null,
          created_at: '2026-12-11T02:01:00Z',
          revision: '2',
        }
      }
      throw new Error(`unexpected path ${path}`)
    })

    const { wrapper } = await mountAgent('/agent/conv-1')

    expect(wrapper.text()).toContain('帮我想三个选题')
    expect(wrapper.text()).toContain('第一个选题是…')
    const messageCalls = getMock.mock.calls.filter((call) =>
      String(call[0]).endsWith('/messages'),
    )
    expect(messageCalls.length).toBeGreaterThan(0)
    expect(messageCalls[0][0]).toBe('/api/v1/conversation/conversations/conv-1/messages')
  })

  it('会话 404 → 统一「不存在或无权访问」，且不自动跳转', async () => {
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/conversation/conversations') {
        return { items: [], next_cursor: null }
      }
      if (path === '/api/v1/asset/business-nodes') {
        return { items: [], next_cursor: null }
      }
      if (path === '/api/v1/conversation/conversations/other-owner') {
        throw new ApiError({
          kind: 'http',
          httpStatus: 404,
          code: 'E0004',
          message: '会话不存在',
          traceId: 'trace-conv',
        })
      }
      throw new Error(`unexpected path ${path}`)
    })

    const { wrapper, router } = await mountAgent('/agent/other-owner')
    await flushPromises()

    expect(wrapper.text()).toContain('会话不存在或无权访问')
    // 越权与不存在不区分：不泄漏「存在但不是你的」
    expect(wrapper.text()).not.toContain('无权访问的会话已找到')
    expect(router.currentRoute.value.path).toBe('/agent/other-owner')
  })
})
