/**
 * console realm 客户端的行为测试：前缀、CSRF 双提交、幂等键。
 *
 * 这几条一旦错，症状是「读写都 401/403」，而页面逻辑完全正确——
 * 所以必须钉住请求本身的形状，而不是只测页面文案。
 */
import { afterEach, describe, expect, it, vi } from 'vitest'

import { queryClient } from '@/app/providers/query'
import { createApiClient } from '@/shared/api/client'
import { ApiError } from '@/shared/api/errors'

interface Captured {
  url: string
  init: RequestInit
}

function stubFetch(body: unknown = { ok: true }, status = 200): Captured[] {
  const captured: Captured[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init: RequestInit) => {
      captured.push({ url, init })
      return new Response(JSON.stringify(body), {
        status,
        headers: { 'content-type': 'application/json' },
      })
    }),
  )
  return captured
}

afterEach(() => {
  vi.useRealTimers()
  queryClient.clear()
  vi.unstubAllGlobals()
})

describe('admin api client', () => {
  it('所有请求都带 /admin-api/v1 前缀（不是客户的 /api/v1）', async () => {
    const captured = stubFetch({ items: [], next_cursor: null })
    const api = createApiClient({ getCsrfToken: () => 'tok-1' })

    await api.get('/tenants', { query: { status: 'active', cursor: null } })

    expect(captured[0]?.url).toBe('/admin-api/v1/tenants?status=active')
  })

  it('POST 带 X-CSRF-Token 与 Idempotency-Key（双提交 + 幂等）', async () => {
    const captured = stubFetch({ operation_id: 'aop_1' }, 201)
    const api = createApiClient({ getCsrfToken: () => 'tok-1' })

    await api.post('/operations', { action_key: 'tenant.suspend' }, { idempotencyKey: true })

    const headers = captured[0]?.init.headers as Record<string, string>
    expect(headers['X-CSRF-Token']).toBe('tok-1')
    expect(typeof headers['Idempotency-Key']).toBe('string')
    expect(headers['Content-Type']).toBe('application/json')
  })

  it('DELETE 也带 CSRF（注销不是「读」）', async () => {
    const captured = stubFetch({ realm: 'platform_admin' })
    const api = createApiClient({ getCsrfToken: () => 'tok-1' })

    await api.delete('/sessions/current')

    const headers = captured[0]?.init.headers as Record<string, string>
    expect(captured[0]?.init.method).toBe('DELETE')
    expect(headers['X-CSRF-Token']).toBe('tok-1')
  })

  it('没有 CSRF 时不伪造该头（让后端明确拒绝，而不是发一个空串）', async () => {
    const captured = stubFetch({ items: [], next_cursor: null })
    const api = createApiClient({ getCsrfToken: () => null })

    await api.post('/operations', {})

    const headers = captured[0]?.init.headers as Record<string, string>
    expect(headers['X-CSRF-Token']).toBeUndefined()
  })

  it('401 回调只在未认证时触发，且带 reason 供分流', async () => {
    stubFetch(
      {
        error: 'E0002',
        message: '客户会话不能访问管理端',
        trace_id: 'tr-1',
        data: { reason: 'AUTH_REALM_MISMATCH' },
      },
      401,
    )
    const seen: string[] = []
    const api = createApiClient({
      getCsrfToken: () => null,
      onUnauthenticated: (error) => seen.push(error.reason ?? 'none'),
    })

    await expect(api.get('/sessions/current')).rejects.toMatchObject({ httpStatus: 401 })
    expect(seen).toEqual(['AUTH_REALM_MISMATCH'])
  })
})

/**
 * C5 / R3：客户前端把纯读重试收敛到 `readRetry` 单入口；管理端**不改实现**，
 * 保持「query 最多 1 次重试（300ms）+ transport 0 重试」的单层策略并钉住不叠加：
 * 一次用户读最多 2 次 fetch（不是 2×2=4 次），且 mutation 永不重试。
 *
 * 变异验证：若给管理端 transport 加回 GET 重试或把 query retry 调大，下面会红。
 */
describe('管理端保持单层重试（与客户 readRetry 入口互不影响）', () => {
  it('transport 对 GET 网络失败只 fetch 1 次', async () => {
    const fetchMock = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'))
    vi.stubGlobal('fetch', fetchMock)
    const api = createApiClient({ getCsrfToken: () => null })

    await expect(api.get('/runtime/status')).rejects.toMatchObject({ kind: 'network' })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('query 默认最多 1 次重试（300ms）、只放行 network/E0007；mutation retry=false', () => {
    const defaults = queryClient.getDefaultOptions()
    const retry = defaults.queries?.retry
    expect(typeof retry).toBe('function')
    const decide = retry as (failureCount: number, error: unknown) => boolean
    const network = new ApiError({ kind: 'network' })
    expect(decide(0, network)).toBe(true)
    expect(decide(1, network)).toBe(false) // 总尝试 ≤ 2
    expect(decide(0, new ApiError({ kind: 'http', httpStatus: 503, code: 'E0007' }))).toBe(true)
    expect(decide(0, new ApiError({ kind: 'http', httpStatus: 401, code: 'E0002' }))).toBe(false)
    expect(decide(0, new ApiError({ kind: 'http', httpStatus: 403, code: 'E0003' }))).toBe(false)
    expect(defaults.queries?.retryDelay).toBe(300)
    expect(defaults.mutations?.retry).toBe(false)
  })

  it('一次管理端读失败最多 2 次 fetch（query 1 次 + transport 0 次，不叠加）', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'))
    vi.stubGlobal('fetch', fetchMock)
    const api = createApiClient({ getCsrfToken: () => null })

    const pending = queryClient.fetchQuery({
      queryKey: ['admin-single-layer-retry'],
      queryFn: () => api.get('/runtime/status'),
    })
    const assertion = expect(pending).rejects.toMatchObject({ kind: 'network' })
    await vi.advanceTimersByTimeAsync(300)
    await assertion

    expect(fetchMock).toHaveBeenCalledTimes(2)
  })
})
