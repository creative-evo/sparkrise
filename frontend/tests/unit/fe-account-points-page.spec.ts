/**
 * C9 · R5-3：`AC-11` 积分账户的分页消费（兼容 `Page` 与旧后端裸数组）。
 *
 * ## 钉住的风险
 * - 前端始终带 `limit=50`，后端 C4 见到分页参数就回 `Page{items,next_cursor}`；
 *   若把对象当数组用，设置页会渲染空表、生成页找不到租户账户。
 * - 滚动部署期旧后端仍回裸数组：数组必须包成 `{items, next_cursor:null}`，
 *   否则设置页/生成页在兼容窗口内全挂。
 * - 多页必须按 `next_cursor` 取完；撞上页数上限要报错，不能静默少数据。
 * - 失败（403/503/非法形状）不能变成「空列表」；`signal` 中止后不再请求下一页。
 *
 * ## 变异验证记录（改回旧实现时对应用例应变红）
 * - 去掉 `limit: POINTS_ACCOUNT_PAGE_LIMIT` → 「请求带 limit=50」红；
 * - 只取第一页（不看 next_cursor）→ 「两页」用例红；
 * - 删掉数组兼容分支 → 裸数组用例红（抛 parse / 页面找不到 tenant 账户）；
 * - 去掉循环顶部的 signal 检查 → 「abort 后不再请求下一页」红（get 会被调 2 次）；
 * - 解析失败改成返回空 items → 非法形状与设置页错误态用例红。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import type { Page, PointsAccountView } from '@/shared/api/types'
import {
  POINTS_ACCOUNT_MAX_PAGES,
  POINTS_ACCOUNT_PAGE_LIMIT,
  listPointsAccounts,
  normalizePointsAccountsPage,
} from '@/features/submit-generation/api'
import type { PointsAccountsResponse } from '@/features/submit-generation/api'
import GenerationPage from '@/pages/generation/GenerationPage.vue'

const getMock = api.get as unknown as Mock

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

interface GetCall {
  path: string
  options: { query?: Record<string, unknown>; signal?: AbortSignal }
}

function getCalls(): GetCall[] {
  return (getMock.mock.calls as unknown as Array<[string, GetCall['options']]>).map(
    ([path, options]) => ({ path, options }),
  )
}

beforeEach(() => {
  getMock.mockReset()
})

describe('normalizePointsAccountsPage：双形状解析', () => {
  it('Page 原样返回（含 next_cursor）', () => {
    const resp: Page<PointsAccountView> = { items: [TENANT_ACCOUNT], next_cursor: 'c-2' }
    expect(normalizePointsAccountsPage(resp)).toEqual({ items: [TENANT_ACCOUNT], next_cursor: 'c-2' })
  })

  it('旧后端的裸数组包成单页（next_cursor=null）', () => {
    const resp: PointsAccountView[] = [WORKSPACE_ACCOUNT, TENANT_ACCOUNT]
    expect(normalizePointsAccountsPage(resp)).toEqual({
      items: [WORKSPACE_ACCOUNT, TENANT_ACCOUNT],
      next_cursor: null,
    })
  })

  it('非法形状抛 parse 错误，不伪装成空列表', () => {
    for (const bad of [null, undefined, {}, { items: 'oops' }, 'oops']) {
      let caught: unknown
      try {
        normalizePointsAccountsPage(bad as unknown as PointsAccountsResponse)
      } catch (error) {
        caught = error
      }
      expect(caught, `形状 ${JSON.stringify(bad)} 应抛错`).toBeInstanceOf(ApiError)
      expect(caught).toMatchObject({ kind: 'parse' })
    }
  })
})

describe('listPointsAccounts：请求形状、翻页与中止', () => {
  it('单页 Page：请求带 limit=50、不带 cursor', async () => {
    getMock.mockResolvedValueOnce({ items: [TENANT_ACCOUNT, WORKSPACE_ACCOUNT], next_cursor: null })

    const page = await listPointsAccounts()

    expect(page).toEqual({ items: [TENANT_ACCOUNT, WORKSPACE_ACCOUNT], next_cursor: null })
    expect(getMock).toHaveBeenCalledTimes(1)
    const [call] = getCalls()
    expect(call?.path).toBe('/api/v1/account/points-accounts')
    expect(call?.options.query?.limit).toBe(POINTS_ACCOUNT_PAGE_LIMIT)
    expect(POINTS_ACCOUNT_PAGE_LIMIT).toBe(50)
    expect(call?.options.query?.cursor).toBeUndefined()
  })

  it('多页 Page：带上一页 next_cursor 取完并合并 items', async () => {
    getMock
      .mockResolvedValueOnce({ items: [WORKSPACE_ACCOUNT], next_cursor: 'c-2' })
      .mockResolvedValueOnce({ items: [TENANT_ACCOUNT], next_cursor: null })

    const page = await listPointsAccounts()

    expect(page).toEqual({ items: [WORKSPACE_ACCOUNT, TENANT_ACCOUNT], next_cursor: null })
    const calls = getCalls()
    expect(calls).toHaveLength(2)
    expect(calls[0]?.options.query?.limit).toBe(50)
    expect(calls[0]?.options.query?.cursor).toBeUndefined()
    expect(calls[1]?.options.query?.limit).toBe(50)
    expect(calls[1]?.options.query?.cursor).toBe('c-2')
  })

  it('旧后端裸数组：包成单页返回，不报错、不再翻页', async () => {
    getMock.mockResolvedValueOnce([TENANT_ACCOUNT])

    const page = await listPointsAccounts()

    expect(page).toEqual({ items: [TENANT_ACCOUNT], next_cursor: null })
    expect(getMock).toHaveBeenCalledTimes(1)
    expect(getCalls()[0]?.options.query?.limit).toBe(50)
  })

  it('游标不收敛：到页数上限报错，不静默截断', async () => {
    getMock.mockResolvedValue({ items: [TENANT_ACCOUNT], next_cursor: 'never-ends' })

    await expect(listPointsAccounts()).rejects.toMatchObject({
      kind: 'parse',
      message: expect.stringContaining(`${POINTS_ACCOUNT_MAX_PAGES} 页`),
    })
    expect(getMock).toHaveBeenCalledTimes(POINTS_ACCOUNT_MAX_PAGES)
  })

  it('signal 中止后不再请求下一页', async () => {
    const controller = new AbortController()
    getMock.mockImplementationOnce(async () => {
      // 模拟第一页在途时用户离开/切范围：signal 已中止，但响应恰好赶在检查前回来
      controller.abort()
      return { items: [WORKSPACE_ACCOUNT], next_cursor: 'c-2' }
    })

    await expect(listPointsAccounts(controller.signal)).rejects.toMatchObject({ kind: 'abort' })
    expect(getMock).toHaveBeenCalledTimes(1)
  })

  it('调用前已中止的 signal：一个请求都不发', async () => {
    const controller = new AbortController()
    controller.abort()

    await expect(listPointsAccounts(controller.signal)).rejects.toMatchObject({ kind: 'abort' })
    expect(getMock).not.toHaveBeenCalled()
  })

  it('403 / 503 原样抛出 ApiError（不吞成空列表）', async () => {
    const forbidden = new ApiError({
      kind: 'http',
      httpStatus: 403,
      code: 'E0003',
      message: '无权执行该操作',
      traceId: 'tr-403',
    })
    getMock.mockRejectedValueOnce(forbidden)
    await expect(listPointsAccounts()).rejects.toBe(forbidden)

    const unavailable = new ApiError({
      kind: 'http',
      httpStatus: 503,
      code: 'E0007',
      traceId: 'tr-503',
    })
    getMock.mockRejectedValueOnce(unavailable)
    await expect(listPointsAccounts()).rejects.toBe(unavailable)
    expect(getMock).toHaveBeenCalledTimes(2)
  })
})

// ---------------------------------------------------------------------------
// 生成页：`listPointsAccounts` 返回 `Page`，须在 `.items` 里找 tenant 账户
// ---------------------------------------------------------------------------

async function mountGenerationPage(capabilities: string[]): Promise<VueWrapper> {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.capabilities = capabilities
  session.csrfToken = 'csrf-test-token'
  session.tenantId = 'tenant-1'
  session.libraryId = 'lib-1'

  const Stub = { template: '<div />' }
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
  await router.isReady()
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, refetchOnWindowFocus: false, staleTime: 0, gcTime: 0 },
      mutations: { retry: false },
    },
  })
  const wrapper = mount(GenerationPage, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  await flushPromises()
  await flushPromises()
  return wrapper
}

const GENERATION_CAPABILITIES = ['plan_manage', 'content_edit', 'data_view_export']

describe('生成页消费积分账户：Page 与裸数组', () => {
  it('多页 Page：带 cursor 取完，并在 items 中找到 tenant 账户显示余额', async () => {
    let accountCalls = 0
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/plan/plans') return { items: [], next_cursor: null }
      if (path === '/api/v1/production/generation-tasks') return { items: [], next_cursor: null }
      if (path === '/api/v1/account/points-accounts') {
        accountCalls += 1
        return accountCalls === 1
          ? { items: [WORKSPACE_ACCOUNT], next_cursor: 'acct-c2' }
          : { items: [TENANT_ACCOUNT], next_cursor: null }
      }
      throw new Error(`unexpected GET ${path}`)
    })

    const wrapper = await mountGenerationPage(GENERATION_CAPABILITIES)
    try {
      expect(wrapper.text()).toContain('余额 108 点（冻结 12）')
      const accountCallsLog = getCalls().filter((call) => call.path === '/api/v1/account/points-accounts')
      expect(accountCallsLog).toHaveLength(2)
      expect(accountCallsLog[0]?.options.query?.limit).toBe(50)
      expect(accountCallsLog[1]?.options.query?.cursor).toBe('acct-c2')
    } finally {
      wrapper.unmount()
    }
  })

  it('旧后端裸数组：同样在 items（包装后）中找到 tenant 账户', async () => {
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/plan/plans') return { items: [], next_cursor: null }
      if (path === '/api/v1/production/generation-tasks') return { items: [], next_cursor: null }
      if (path === '/api/v1/account/points-accounts') return [WORKSPACE_ACCOUNT, TENANT_ACCOUNT]
      throw new Error(`unexpected GET ${path}`)
    })

    const wrapper = await mountGenerationPage(GENERATION_CAPABILITIES)
    try {
      expect(wrapper.text()).toContain('余额 108 点（冻结 12）')
      const accountCallsLog = getCalls().filter((call) => call.path === '/api/v1/account/points-accounts')
      expect(accountCallsLog).toHaveLength(1)
    } finally {
      wrapper.unmount()
    }
  })
})
