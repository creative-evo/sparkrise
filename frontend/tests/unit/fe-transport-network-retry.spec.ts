import { afterEach, describe, expect, it, vi } from 'vitest'

import { send } from '@/shared/api/transport'

describe('transport：GET 网络瞬断就地重试一次', () => {
  const originalFetch = globalThis.fetch
  afterEach(() => {
    globalThis.fetch = originalFetch
    vi.restoreAllMocks()
  })

  it('GET 首次 fetch 抛 TypeError 后第二次成功 → 返回第二次响应', async () => {
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true }), { status: 200, headers: { 'content-type': 'application/json' } }))
    globalThis.fetch = fetchMock as unknown as typeof fetch
    const out = await send<{ ok: boolean }>({ method: 'GET', path: '/api/v1/asset/brands' })
    expect(out.data.ok).toBe(true)
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('GET 两次都失败 → 抛 network 错误', async () => {
    globalThis.fetch = vi.fn().mockRejectedValue(new TypeError('Failed to fetch')) as unknown as typeof fetch
    await expect(send({ method: 'GET', path: '/api/v1/asset/brands' })).rejects.toMatchObject({ kind: 'network' })
  })

  it('写请求（POST）绝不自动重试', async () => {
    const fetchMock = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'))
    globalThis.fetch = fetchMock as unknown as typeof fetch
    await expect(send({ method: 'POST', path: '/api/v1/plan/plans', body: { a: 1 } })).rejects.toMatchObject({ kind: 'network' })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })
})
