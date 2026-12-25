/**
 * FE-07A（二）：`/settings` 是**可深链的 overlay**，关闭要回**来源路径**。
 *
 * 错一次的实际后果：用户在脚本页打开设置看一眼会话到期，关掉后被弹回主页，
 * 正在编辑的内容上下文全丢（`23` §3 那句「关闭恢复来源路径」就是防这个）。
 * 同时钉住「`?from=` 不可被当成开放重定向」。
 */

import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Mock } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { createMemoryHistory, createRouter } from 'vue-router'

import { api } from '@/app/providers/http'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import type { PointsAccountView } from '@/shared/api/types'
import SettingsHostPage from '@/pages/settings/SettingsHostPage.vue'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

const getMock = api.get as unknown as Mock

beforeAll(() => {
  // jsdom 对 <dialog> 的模态方法支持不稳定：补一个最小实现（open 属性即状态）
  const proto = window.HTMLDialogElement?.prototype
  if (proto && typeof proto.showModal !== 'function') {
    proto.showModal = function showModal(this: HTMLDialogElement) {
      this.setAttribute('open', '')
    }
  }
  if (proto && typeof proto.close !== 'function') {
    proto.close = function close(this: HTMLDialogElement) {
      this.removeAttribute('open')
    }
  }
})

function buildRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div>landing</div>' } },
      { path: '/home', component: { template: '<div>home</div>' } },
      { path: '/plan', component: { template: '<div>plan</div>' } },
      { path: '/settings', component: SettingsHostPage },
    ],
  })
}

async function mountSettings(fullPath: string) {
  const router = buildRouter()
  await router.push(fullPath)
  await router.isReady()
  const wrapper = mount(SettingsHostPage, {
    global: {
      plugins: [router, [VueQueryPlugin, { queryClient: new QueryClient({ defaultOptions: { queries: { retry: false } } }) }]],
    },
  })
  await flushPromises()
  return { wrapper, router }
}

function closeButton(wrapper: Awaited<ReturnType<typeof mountSettings>>['wrapper']) {
  const button = wrapper.findAll('button').find((item) => item.text() === '关闭')
  if (!button) {
    throw new Error('没有找到关闭按钮')
  }
  return button
}

beforeEach(() => {
  setActivePinia(createPinia())
  getMock.mockReset()
})

describe('/settings：overlay 关闭回来源', () => {
  it('?from=/plan → 关闭后回到 /plan，而不是 /home', async () => {
    const { wrapper, router } = await mountSettings('/settings?from=/plan')
    expect(wrapper.text()).toContain('设置')

    await closeButton(wrapper).trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/plan')
  })

  it('?from= 是外站地址时按开放重定向处理，退回 /home', async () => {
    const { wrapper, router } = await mountSettings('/settings?from=https://evil.example/x')

    await closeButton(wrapper).trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/home')
  })

  it('没有 ?from=（深链直接打开）时兜底回 /home', async () => {
    const { wrapper, router } = await mountSettings('/settings')

    await closeButton(wrapper).trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/home')
  })

  it('不伪造设置项：没有偏好开关，只有账号信息与入口', async () => {
    const { wrapper } = await mountSettings('/settings?from=/plan')
    expect(wrapper.find('input[type="checkbox"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('后端暂未提供偏好设置接口')
  })
})

// ---------------------------------------------------------------------------
// C9 · R5-3：点数页签消费 `Page`（兼容旧后端裸数组）
//
// 变异验证记录：
// - 把设置页改回直接 `api.get<PointsAccountView[]>` → Page 两条用例红（表格为空）；
// - 删掉 `listPointsAccounts` 的数组兼容分支 → 裸数组用例红（走错误态）；
// - 把 403/503 吞成空数组 → 错误态两条用例红（会显示「当前范围没有积分账户」）。
// ---------------------------------------------------------------------------

const TENANT_ACCOUNT: PointsAccountView = {
  points_account_id: 'pa-tenant',
  scope_kind: 'tenant',
  scope_key: 'tenant-1',
  total_points: 120,
  reserved_points: 12,
  available_points: 108,
  revision: '3',
}

const WORKSPACE_ACCOUNT: PointsAccountView = {
  points_account_id: 'pa-workspace',
  scope_kind: 'workspace',
  scope_key: 'ws-1',
  total_points: 40,
  reserved_points: 0,
  available_points: 40,
  revision: '1',
}

interface PointsGetCall {
  path: string
  options: { query?: Record<string, unknown>; signal?: AbortSignal }
}

function pointsGetCalls(): PointsGetCall[] {
  return (getMock.mock.calls as unknown as Array<[string, PointsGetCall['options']]>).map(
    ([path, options]) => ({ path, options }),
  )
}

async function mountPointsSettings() {
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  return mountSettings('/settings?tab=points')
}

describe('/settings 点数页签：AC-11 分页消费', () => {
  it('Page 单页：请求带 limit=50，表格显示账户摘要', async () => {
    getMock.mockResolvedValue({ items: [TENANT_ACCOUNT], next_cursor: null })

    const { wrapper } = await mountPointsSettings()
    await flushPromises()

    const rows = wrapper.findAll('tbody tr')
    expect(rows).toHaveLength(1)
    const text = rows[0]?.text() ?? ''
    expect(text).toContain('tenant-1')
    expect(text).toContain('120')
    expect(text).toContain('12')
    expect(text).toContain('108')

    const calls = pointsGetCalls()
    expect(calls).toHaveLength(1)
    expect(calls[0]?.path).toBe('/api/v1/account/points-accounts')
    expect(calls[0]?.options.query?.limit).toBe(50)
    expect(calls[0]?.options.query?.cursor).toBeUndefined()
  })

  it('Page 两页：带 cursor 继续取完并渲染全部账户', async () => {
    getMock
      .mockResolvedValueOnce({ items: [WORKSPACE_ACCOUNT], next_cursor: 'c-2' })
      .mockResolvedValueOnce({ items: [TENANT_ACCOUNT], next_cursor: null })

    const { wrapper } = await mountPointsSettings()
    await flushPromises()

    const rows = wrapper.findAll('tbody tr')
    expect(rows).toHaveLength(2)
    const text = wrapper.find('table').text()
    expect(text).toContain('ws-1')
    expect(text).toContain('tenant-1')

    const calls = pointsGetCalls()
    expect(calls).toHaveLength(2)
    expect(calls[0]?.options.query?.limit).toBe(50)
    expect(calls[0]?.options.query?.cursor).toBeUndefined()
    expect(calls[1]?.options.query?.limit).toBe(50)
    expect(calls[1]?.options.query?.cursor).toBe('c-2')
  })

  it('旧后端裸数组：同样正确解析显示，不报错', async () => {
    getMock.mockResolvedValue([TENANT_ACCOUNT, WORKSPACE_ACCOUNT])

    const { wrapper } = await mountPointsSettings()
    await flushPromises()

    const rows = wrapper.findAll('tbody tr')
    expect(rows).toHaveLength(2)
    expect(wrapper.find('table').text()).toContain('tenant-1')
    expect(wrapper.find('table').text()).toContain('ws-1')
    expect(pointsGetCalls()).toHaveLength(1)
  })

  it('403：走已有错误态，不把失败当空列表', async () => {
    getMock.mockRejectedValue(
      new ApiError({
        kind: 'http',
        httpStatus: 403,
        code: 'E0003',
        message: '无权执行该操作',
        traceId: 'tr-403',
      }),
    )

    const { wrapper } = await mountPointsSettings()
    await flushPromises()

    expect(wrapper.text()).toContain('无权执行该操作')
    expect(wrapper.text()).not.toContain('当前范围没有积分账户')
    expect(wrapper.find('table').exists()).toBe(false)
    expect(wrapper.find('[data-trace-id="tr-403"]').exists()).toBe(true)
  })

  it('503：走已有错误态（兜底人话），不把失败当空列表', async () => {
    getMock.mockRejectedValue(
      new ApiError({ kind: 'http', httpStatus: 503, code: 'E0007', traceId: 'tr-503' }),
    )

    const { wrapper } = await mountPointsSettings()
    await flushPromises()

    expect(wrapper.text()).toContain('请求未完成，请稍后重试或联系管理员')
    expect(wrapper.text()).not.toContain('当前范围没有积分账户')
    expect(wrapper.find('table').exists()).toBe(false)
    expect(wrapper.find('[data-trace-id="tr-503"]').exists()).toBe(true)
  })
})
