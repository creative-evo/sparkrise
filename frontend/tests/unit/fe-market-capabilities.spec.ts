/**
 * 市场能力加载与缓存（`fe-market-capabilities`，T-MKT01 + UI-1）。
 *
 * 覆盖：无平台 / 仅抖音 / 双平台模拟 / 部分能力 / 过期 / 403 / 429 / 超时；
 * scope、身份、权限版本变化清缓存重取；未知能力忽略；筛选项与能力声明一致。
 */

import { describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'

import { ApiError } from '@/shared/api/errors'
import { useContextStore } from '@/app/providers/context'
import { useSessionStore } from '@/app/providers/session'
import type { MarketPurpose } from '@/shared/api/types'
import {
  MARKET_CAPABILITIES_PATH,
  getMarketCapabilities,
} from '@/features/market/api'
import { useMarketCapabilities } from '@/features/market/useMarketCapabilities'
import { makeCapPlatform, makeCapabilities } from './market-fixtures'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'

const getMock = api.get as unknown as Mock

const NOW = Date.parse('2026-12-20T12:00:00Z')

function primeSession(options: { authenticated?: boolean; capabilities?: string[] } = {}): void {
  const session = useSessionStore()
  session.status = options.authenticated === false ? 'anonymous' : 'authenticated'
  session.authenticated = options.authenticated !== false
  session.accountId = 'acc-1'
  session.tenantId = 'tenant-1'
  session.workspaceId = 'ws-1'
  session.libraryId = 'lib-1'
  session.capabilities = options.capabilities ?? ['data_view_export', 'plan_manage']
  session.permissionVersion = 1
}

async function settle(): Promise<void> {
  await flushPromises()
  await flushPromises()
  await flushPromises()
}

async function setup(options: {
  purpose?: MarketPurpose
  authenticated?: boolean
  capabilities?: string[]
} = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  primeSession({ authenticated: options.authenticated, capabilities: options.capabilities })
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: 0 } } })
  let state!: ReturnType<typeof useMarketCapabilities>
  const Harness = defineComponent({
    setup() {
      state = useMarketCapabilities(options.purpose ?? 'discovery', { now: () => NOW })
      return () => h('div')
    },
  })
  const wrapper = mount(Harness, {
    global: { plugins: [pinia, [VueQueryPlugin, { queryClient }]] },
  })
  await settle()
  return { wrapper, state, queryClient, pinia }
}

describe('路径与参数', () => {
  it('IN-11 走 /api/v1/insight/market-capabilities?purpose=，带 AbortSignal', async () => {
    getMock.mockResolvedValue(makeCapabilities({ expires_at: null }))
    await setup({ purpose: 'benchmark' })
    expect(getMock).toHaveBeenCalledTimes(1)
    const [path, options] = getMock.mock.calls[0] as [string, { query: { purpose: string }; signal: AbortSignal }]
    expect(path).toBe(MARKET_CAPABILITIES_PATH)
    expect(path).toBe('/api/v1/insight/market-capabilities')
    expect(options.query).toEqual({ purpose: 'benchmark' })
    expect(options.signal).toBeInstanceOf(AbortSignal)

    // 直接调用 api 封装也是同一路径/参数
    getMock.mockClear()
    getMock.mockResolvedValue(makeCapabilities())
    await getMarketCapabilities('assistant')
    expect(getMock.mock.calls[0]?.[0]).toBe('/api/v1/insight/market-capabilities')
    expect((getMock.mock.calls[0]?.[1] as { query: unknown }).query).toEqual({ purpose: 'assistant' })
  })

  it('未登录不发能力请求', async () => {
    getMock.mockResolvedValue(makeCapabilities())
    const { state } = await setup({ authenticated: false })
    expect(getMock).not.toHaveBeenCalled()
    expect(state.available.value).toBe(false)
    expect(state.platforms.value).toEqual([])
  })
})

describe('能力矩阵场景', () => {
  it('无平台（开关关/非试点/缺角色能力）→ 不可用且不是错误', async () => {
    getMock.mockResolvedValue(makeCapabilities({ platforms: [], expires_at: null }))
    const { state } = await setup()
    expect(getMock).toHaveBeenCalledTimes(1)
    expect(state.degraded.value).toBe(false)
    expect(state.available.value).toBe(false)
    expect(state.platforms.value).toEqual([])
    expect(state.unavailableReason.value).toContain('暂无可用的市场数据能力')
  })

  it('仅抖音 → 单平台可用，展示名来自 meta', async () => {
    getMock.mockResolvedValue(
      makeCapabilities({
        platforms: [makeCapPlatform({ capabilities: ['search_content', 'get_content'] })],
        expires_at: null,
      }),
    )
    const { state } = await setup()
    expect(state.available.value).toBe(true)
    expect(state.platforms.value).toHaveLength(1)
    expect(state.platforms.value[0]?.platform).toBe('douyin')
    expect(state.platforms.value[0]?.label).toBe('抖音')
    expect(state.platforms.value[0]?.requiresConfirmation).toBe(true)
    expect(state.unavailableReason.value).toBeNull()
  })

  it('双平台模拟 → 两个平台都规范化', async () => {
    getMock.mockResolvedValue(
      makeCapabilities({
        platforms: [
          makeCapPlatform(),
          makeCapPlatform({ platform: 'kuaishou', capabilities: ['get_ranking'], sorts: [] }),
        ],
        expires_at: null,
      }),
    )
    const { state } = await setup()
    expect(state.available.value).toBe(true)
    expect(state.platforms.value.map((p) => p.platform)).toEqual(['douyin', 'kuaishou'])
    expect(state.platforms.value[1]?.label).toBe('快手')
    expect(state.platforms.value[1]?.sorts).toEqual([])
  })

  it('部分能力：只声明 get_content → 只有作品详情、无排序、指标仅声明的', async () => {
    getMock.mockResolvedValue(
      makeCapabilities({
        platforms: [
          makeCapPlatform({
            capabilities: ['get_content'],
            filters: ['content_id'],
            sorts: [],
            metrics: ['likes'],
          }),
        ],
        expires_at: null,
      }),
    )
    const { state } = await setup()
    const platform = state.platforms.value[0]!
    expect(platform.capabilities).toEqual(['get_content'])
    expect(platform.filters).toEqual(['content_id'])
    expect(platform.sorts).toEqual([])
    expect(platform.metrics).toEqual(['likes'])
  })

  it('未知能力/筛选/排序/指标全部忽略；只有未知能力的平台被丢弃', async () => {
    getMock.mockResolvedValue(
      makeCapabilities({
        platforms: [
          makeCapPlatform({
            capabilities: ['search_content', 'teleport'],
            filters: ['keyword', 'magic_filter'],
            sorts: ['digg_count', 'views'],
            metrics: ['likes', 'impressions'],
          }),
          makeCapPlatform({ platform: 'weibo', capabilities: ['unknown_cap'] }),
        ],
        expires_at: null,
      }),
    )
    const { state } = await setup()
    expect(state.platforms.value).toHaveLength(1)
    const platform = state.platforms.value[0]!
    expect(platform.capabilities).toEqual(['search_content'])
    expect(platform.filters).toEqual(['keyword'])
    expect(platform.sorts).toEqual(['digg_count'])
    expect(platform.metrics).toEqual(['likes'])
  })

  it('能力已过期 → 不可用，原因写明过期，不拿旧授权当仍然有效', async () => {
    getMock.mockResolvedValue(makeCapabilities({ expires_at: '2026-12-19T00:00:00Z' }))
    const { state } = await setup()
    expect(state.snapshot.value.expired).toBe(true)
    expect(state.available.value).toBe(false)
    expect(state.platforms.value).toEqual([])
    expect(state.unavailableReason.value).toContain('过期')
  })
})

describe('失败降级只影响新入口', () => {
  it('403 → 降级，不抛错，平台收敛为空，文案说明无权限', async () => {
    getMock.mockRejectedValue(new ApiError({ kind: 'http', httpStatus: 403, code: 'E0003', message: 'forbidden' }))
    const { state } = await setup()
    expect(state.degraded.value).toBe(true)
    expect(state.available.value).toBe(false)
    expect(state.platforms.value).toEqual([])
    expect(state.errorText.value).toContain('没有市场数据权限')
    expect(state.unavailableReason.value).toBe(state.errorText.value)
  })

  it('429 → 降级并提示稍后再试', async () => {
    getMock.mockRejectedValue(new ApiError({ kind: 'http', httpStatus: 429, code: 'E0008', message: 'slow down' }))
    const { state } = await setup()
    expect(state.degraded.value).toBe(true)
    expect(state.available.value).toBe(false)
    expect(state.errorText.value).toContain('频繁')
  })

  it('超时（network）→ 降级并说明不影响已取得的结果', async () => {
    getMock.mockRejectedValue(new ApiError({ kind: 'network', message: 'timeout' }))
    const { state } = await setup()
    expect(state.degraded.value).toBe(true)
    expect(state.available.value).toBe(false)
    expect(state.errorText.value).toContain('超时')
    expect(state.errorText.value).toContain('不影响')
  })

  it('失败后 refresh() 可恢复', async () => {
    getMock.mockRejectedValueOnce(new ApiError({ kind: 'http', httpStatus: 403, code: 'E0003', message: 'x' }))
    getMock.mockResolvedValueOnce(makeCapabilities({ expires_at: null }))
    const { state } = await setup()
    expect(state.degraded.value).toBe(true)
    await state.refresh()
    await settle()
    expect(state.degraded.value).toBe(false)
    expect(state.available.value).toBe(true)
    expect(state.platforms.value).toHaveLength(1)
  })
})

describe('缓存键含 scope / 身份 / 权限版本', () => {
  it('切 scope（epoch 变）→ 重新取能力', async () => {
    getMock.mockResolvedValue(makeCapabilities({ expires_at: null }))
    await setup()
    expect(getMock).toHaveBeenCalledTimes(1)
    const context = useContextStore()
    context.epoch += 1
    await settle()
    expect(getMock).toHaveBeenCalledTimes(2)
  })

  it('切身份（accountId 变）→ 重新取能力', async () => {
    getMock.mockResolvedValue(makeCapabilities({ expires_at: null }))
    await setup()
    expect(getMock).toHaveBeenCalledTimes(1)
    const session = useSessionStore()
    session.accountId = 'acc-2'
    await settle()
    expect(getMock).toHaveBeenCalledTimes(2)
  })

  it('权限版本变化（管理员改角色矩阵）→ 重新取能力', async () => {
    getMock.mockResolvedValue(makeCapabilities({ expires_at: null }))
    await setup()
    expect(getMock).toHaveBeenCalledTimes(1)
    const session = useSessionStore()
    session.permissionVersion = 2
    await settle()
    expect(getMock).toHaveBeenCalledTimes(2)
  })

  it('同一 scope/身份/权限版本内不重复请求（两个入口共享缓存）', async () => {
    getMock.mockResolvedValue(makeCapabilities({ expires_at: null }))
    const { state, queryClient, pinia } = await setup()
    expect(state.query.isSuccess.value).toBe(true)
    let secondState!: ReturnType<typeof useMarketCapabilities>
    const Second = defineComponent({
      setup() {
        secondState = useMarketCapabilities('discovery', { now: () => NOW })
        return () => h('div')
      },
    })
    const second = mount(Second, { global: { plugins: [pinia, [VueQueryPlugin, { queryClient }]] } })
    await settle()
    expect(getMock).toHaveBeenCalledTimes(1)
    expect(secondState.available.value).toBe(true)
    expect(secondState.platforms.value).toHaveLength(1)
    second.unmount()
  })
})
