/**
 * transport 层**不再重试**（C5 / R3：唯一重试入口是 `readRetry.ts`）。
 *
 * 旧实现对任意 GET 网络失败等 400ms 再取一次，与 Vue Query 重试叠加成最多 8 次 fetch；
 * 这里钉住：`send()` 对 GET/POST 网络失败都只 fetch 1 次，把「要不要再发」留给单入口。
 *
 * 变异验证：若把 GET 400ms 重试改回 transport，前两条用例会因 fetch 次数变成 2 而红。
 */

import { afterEach, describe, expect, it, vi } from 'vitest'

import { send } from '@/shared/api/transport'

describe('transport：任何方法都不重试（无 400ms GET 重取）', () => {
  const originalFetch = globalThis.fetch
  afterEach(() => {
    globalThis.fetch = originalFetch
    vi.restoreAllMocks()
  })

  it('GET 网络失败只 fetch 1 次：即使第二次能成功也不重取，直接抛 network', async () => {
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        }),
      )
    globalThis.fetch = fetchMock as unknown as typeof fetch

    await expect(send({ method: 'GET', path: '/api/v1/asset/brands' })).rejects.toMatchObject({
      kind: 'network',
    })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('POST 网络失败只 fetch 1 次（写请求绝不自动重放）', async () => {
    const fetchMock = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'))
    globalThis.fetch = fetchMock as unknown as typeof fetch

    await expect(
      send({ method: 'POST', path: '/api/v1/plan/plans', body: { a: 1 } }),
    ).rejects.toMatchObject({ kind: 'network' })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('GET 收到 E0007 只 fetch 1 次：重试判定不在 transport 层', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ code: 'E0007', message: '相关服务暂不可用', trace_id: 't-1' }), {
        status: 503,
        headers: { 'content-type': 'application/json' },
      }),
    )
    globalThis.fetch = fetchMock as unknown as typeof fetch

    await expect(send({ method: 'GET', path: '/api/v1/asset/assets' })).rejects.toMatchObject({
      kind: 'http',
      code: 'E0007',
      httpStatus: 503,
    })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('AbortError 映射为 kind=abort（不重取）', async () => {
    const fetchMock = vi
      .fn()
      .mockRejectedValue(new DOMException('The operation was aborted.', 'AbortError'))
    globalThis.fetch = fetchMock as unknown as typeof fetch

    await expect(send({ method: 'GET', path: '/api/v1/asset/assets' })).rejects.toMatchObject({
      kind: 'abort',
    })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })
})
