/**
 * console realm 客户端的行为测试：前缀、CSRF 双提交、幂等键。
 *
 * 这几条一旦错，症状是「读写都 401/403」，而页面逻辑完全正确——
 * 所以必须钉住请求本身的形状，而不是只测页面文案。
 */
import { afterEach, describe, expect, it, vi } from 'vitest'

import { createApiClient } from '@/shared/api/client'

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
