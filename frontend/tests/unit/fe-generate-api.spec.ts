/**
 * 生成页 `api.ts` 的请求形状护栏。
 *
 * 钉住一条真实风险：`listGenerationTasks`（按内容项查，超时查单用）与
 * `listRecentGenerationTasks`（全租户最近任务，队列用）**不能合并**。
 * 合并成「`contentId` 可选」会让查单在漏传时静默拉全租户任务，
 * `findTaskInWindow` 就可能命中别的条目刚建的任务——重复提交级别的错。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Mock } from 'vitest'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'
import { createApiClient } from '@/shared/api/client'
import { listGenerationTasks, listRecentGenerationTasks } from '@/features/submit-generation/api'

const getMock = api.get as unknown as Mock

beforeEach(() => {
  getMock.mockReset()
  getMock.mockResolvedValue({ items: [], next_cursor: null })
})

describe('任务列表：按内容项查 vs 全租户最近任务', () => {
  it('listGenerationTasks 必带 content_id（超时查单不能跨条目）', async () => {
    await listGenerationTasks({ contentId: 'cnt-1' })
    const [path, options] = getMock.mock.calls[0] as [string, { query: Record<string, unknown> }]
    expect(path).toBe('/api/v1/production/generation-tasks')
    expect(options.query.content_id).toBe('cnt-1')
  })

  it('listRecentGenerationTasks 不传 content_id（队列要全租户）', async () => {
    await listRecentGenerationTasks({ limit: 20 })
    const [path, options] = getMock.mock.calls[0] as [string, { query: Record<string, unknown> }]
    expect(path).toBe('/api/v1/production/generation-tasks')
    expect('content_id' in options.query).toBe(false)
    expect(options.query.limit).toBe(20)
  })

  it('两者的默认条数不同：查单 5，队列 20', async () => {
    await listGenerationTasks({ contentId: 'cnt-1' })
    await listRecentGenerationTasks()
    const first = (getMock.mock.calls[0] as [string, { query: { limit: number } }])[1].query.limit
    const second = (getMock.mock.calls[1] as [string, { query: { limit: number } }])[1].query.limit
    expect(first).toBe(5)
    expect(second).toBe(20)
  })
})

describe('query 序列化：undefined 必须被丢掉，不能变成字符串 "undefined"', () => {
  it('实际发出的 URL 里不含 content_id，也不含 undefined', async () => {
    const urls: string[] = []
    const fetchMock = vi.fn(async (url: string | URL | Request) => {
      urls.push(String(url))
      return new Response(JSON.stringify({ items: [], next_cursor: null }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    })
    vi.stubGlobal('fetch', fetchMock)

    const client = createApiClient({ getCsrfToken: () => null, getContextEpoch: () => 0 })
    await client.get('/api/v1/production/generation-tasks', {
      query: { content_id: undefined, limit: 20, cursor: undefined },
    })

    expect(urls).toHaveLength(1)
    expect(urls[0]).toBe('/api/v1/production/generation-tasks?limit=20')
    expect(urls[0]).not.toContain('undefined')
    expect(urls[0]).not.toContain('content_id')
    vi.unstubAllGlobals()
  })

  it('有值时照常拼进 query（content_id 在查单路径必须出现）', async () => {
    const urls: string[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string | URL | Request) => {
        urls.push(String(url))
        return new Response(JSON.stringify({ items: [], next_cursor: null }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }),
    )
    const client = createApiClient({ getCsrfToken: () => null, getContextEpoch: () => 0 })
    await client.get('/api/v1/production/generation-tasks', { query: { content_id: 'cnt-1', limit: 5 } })
    expect(urls[0]).toBe('/api/v1/production/generation-tasks?content_id=cnt-1&limit=5')
    vi.unstubAllGlobals()
  })
})
