/**
 * C5 / R3：纯读 GET 唯一重试入口 + 本轮用户授权预算。
 *
 * 预算（实现与测试共用 `readRetry.ts` 常量）：
 * - 只对 GET 且命中 `PURE_READ_RETRY_PATHS` 的请求重试；
 * - 最多 4 次发送（首次 + 3 次重试），等待固定 500 / 1000 / 2000ms（累计 3500ms）；
 * - 总墙钟 ≤ 6000ms；
 * - 仅 network 或 E0007 重试；401/403/409/422/429、abort、STALE_RESPONSE 不重试；
 * - 每次重试前检查调用方 signal 与 context epoch；切账号/切库后不再重试；
 * - 观测只给 `{path, attempt, delayMs, elapsedMs, reason}`，无 query/body/Token/账号名。
 *
 * 变异验证：把 transport 的 GET 400ms 重试改回去，则「4 次而不是 8 次」用例变红；
 * 把 query.ts 改回 `failureCount < 3 && isRetryableReadError`，则「不是 8 次」用例变红。
 */

import { afterEach, describe, expect, it, vi } from 'vitest'

import { queryClient } from '@/app/providers/query'
import { createApiClient } from '@/shared/api/client'
import {
  PURE_READ_RETRY_PATHS,
  READ_RETRY_BACKOFF_MS,
  READ_RETRY_MAX_SENDS,
  READ_RETRY_TOTAL_BUDGET_MS,
  isPureReadRetryPath,
  sendReadWithRetry,
} from '@/shared/api/readRetry'
import type { ReadRetryInfo, ReadRetryRuntime } from '@/shared/api/readRetry'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

function networkFailure(): never {
  throw new TypeError('Failed to fetch')
}

/** 可注入的假时钟 + 假等待：记录 sleeps，并把等待时间推进到时钟上。 */
function fakeClockRuntime(options: {
  getContextEpoch?: () => number
  onReadRetry?: (info: ReadRetryInfo) => void
  initial?: number
} = {}): {
  runtime: ReadRetryRuntime
  sleeps: number[]
  clock: { now: number }
} {
  const clock = { now: options.initial ?? 0 }
  const sleeps: number[] = []
  const runtime: ReadRetryRuntime = {
    getContextEpoch: options.getContextEpoch ?? (() => 0),
    onReadRetry: options.onReadRetry,
    now: () => clock.now,
    sleep: async (ms) => {
      sleeps.push(ms)
      clock.now += ms
    },
  }
  return { runtime, sleeps, clock }
}

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('验收 1：纯读 GET 连续网络失败 = 4 次发送、等待 500/1000/2000、累计 3500ms', () => {
  it('sendReadWithRetry：恰好 4 次 fetch，累计等待 3500ms，最终抛 network ApiError', async () => {
    const fetchMock = vi.fn(networkFailure)
    vi.stubGlobal('fetch', fetchMock)
    const infos: ReadRetryInfo[] = []
    const { runtime, sleeps, clock } = fakeClockRuntime({
      onReadRetry: (info) => infos.push(info),
    })

    await expect(
      sendReadWithRetry({ method: 'GET', path: '/api/v1/asset/assets' }, runtime),
    ).rejects.toMatchObject({ kind: 'network' })

    expect(fetchMock).toHaveBeenCalledTimes(4)
    expect(fetchMock).toHaveBeenCalledTimes(READ_RETRY_MAX_SENDS)
    expect(sleeps).toEqual([500, 1000, 2000])
    expect(sleeps).toEqual([...READ_RETRY_BACKOFF_MS])
    expect(sleeps.reduce((sum, ms) => sum + ms, 0)).toBe(3500)
    // 总等待 3500ms 仍在 6000ms 预算内
    expect(clock.now).toBe(3500)
    expect(clock.now).toBeLessThanOrEqual(READ_RETRY_TOTAL_BUDGET_MS)
    expect(infos.map((info) => info.attempt)).toEqual([1, 2, 3])
    expect(infos.map((info) => info.delayMs)).toEqual([500, 1000, 2000])
    expect(infos.map((info) => info.elapsedMs)).toEqual([0, 500, 1500])
  })

  it('客户端 + queryClient：一次用户读 = 4 次 fetch，不是 8 次（Vue Query retry=0 不叠加）', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn(networkFailure)
    vi.stubGlobal('fetch', fetchMock)
    const onError = vi.fn()
    const infos: ReadRetryInfo[] = []
    const client = createApiClient({
      getCsrfToken: () => 'csrf-secret-value',
      getContextEpoch: () => 1,
      onError,
      onReadRetry: (info) => infos.push(info),
    })

    const pending = queryClient.fetchQuery({
      queryKey: ['read-retry-budget', 'asset-list'],
      queryFn: () => client.get('/api/v1/asset/assets', { query: { keyword: 'query-secret' } }),
    })
    const assertion = expect(pending).rejects.toMatchObject({ kind: 'network' })
    await vi.advanceTimersByTimeAsync(3500)
    await assertion

    expect(fetchMock).toHaveBeenCalledTimes(4)
    expect(infos.map((info) => info.attempt)).toEqual([1, 2, 3])
    // 最终失败只走一次 onError，不按尝试次数重复上报
    expect(onError).toHaveBeenCalledTimes(1)
  })
})

describe('验收 2：transport 单层 0 重试（旧 400ms GET 重取已删除）', () => {
  it('client 非重试路径之外，transport 语义由 fe-transport-network-retry.spec.ts 钉住', () => {
    // 本文件只核对预算常量：4 次 = 首次 + 3 次；等待序列长度一致
    expect(READ_RETRY_MAX_SENDS).toBe(4)
    expect(READ_RETRY_BACKOFF_MS).toHaveLength(3)
    expect(READ_RETRY_TOTAL_BUDGET_MS).toBe(6000)
  })
})

describe('验收 3：重试条件（仅 network / E0007）+ 纯读清单 + 非 GET 永不重试', () => {
  it('E0007 纯读重试：第一次 503 E0007，第二次 200 成功；onReadRetry 只 1 条', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        jsonResponse({ code: 'E0007', message: '相关服务暂不可用', trace_id: 't-1' }, 503),
      )
      .mockResolvedValueOnce(jsonResponse({ items: [] }))
    vi.stubGlobal('fetch', fetchMock)
    const infos: ReadRetryInfo[] = []
    const { runtime, sleeps } = fakeClockRuntime({ onReadRetry: (info) => infos.push(info) })

    const out = await sendReadWithRetry({ method: 'GET', path: '/api/v1/asset/assets' }, runtime)

    expect(out.data).toEqual({ items: [] })
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(sleeps).toEqual([500])
    expect(infos).toEqual([
      { path: '/api/v1/asset/assets', attempt: 1, delayMs: 500, elapsedMs: 0, reason: 'E0007' },
    ])
  })

  it.each([
    [401, 'E0002'],
    [403, 'E0003'],
    [409, 'E0005'],
    [422, 'E0001'],
    [429, 'E0008'],
  ])('HTTP %i（%s）不重试', async (status, code) => {
    const fetchMock = vi.fn().mockResolvedValue(
      jsonResponse({ code, message: '失败', trace_id: 't-x' }, status),
    )
    vi.stubGlobal('fetch', fetchMock)
    const infos: ReadRetryInfo[] = []
    const { runtime, sleeps } = fakeClockRuntime({ onReadRetry: (info) => infos.push(info) })

    await expect(
      sendReadWithRetry({ method: 'GET', path: '/api/v1/asset/assets' }, runtime),
    ).rejects.toMatchObject({ kind: 'http', httpStatus: status, code })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(sleeps).toEqual([])
    expect(infos).toEqual([])
  })

  it('abort 不重试', async () => {
    const fetchMock = vi
      .fn()
      .mockRejectedValue(new DOMException('The operation was aborted.', 'AbortError'))
    vi.stubGlobal('fetch', fetchMock)
    const { runtime, sleeps } = fakeClockRuntime()

    await expect(
      sendReadWithRetry({ method: 'GET', path: '/api/v1/asset/assets' }, runtime),
    ).rejects.toMatchObject({ kind: 'abort' })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(sleeps).toEqual([])
  })

  it('STALE_RESPONSE 不重试：在途切 epoch 后丢弃响应，只 fetch 1 次', async () => {
    let epoch = 5
    const fetchMock = vi.fn(async () => {
      epoch = 6
      return jsonResponse({ ok: true })
    })
    vi.stubGlobal('fetch', fetchMock)
    const infos: ReadRetryInfo[] = []
    const client = createApiClient({
      getCsrfToken: () => null,
      getContextEpoch: () => epoch,
      onReadRetry: (info) => infos.push(info),
    })

    await expect(client.get('/api/v1/asset/assets')).rejects.toMatchObject({
      kind: 'abort',
      code: 'STALE_RESPONSE',
    })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(infos).toEqual([])
  })

  it('纯读清单：登记的前缀/精确路径命中，排除项与未知路径不命中', () => {
    const allowed = [
      '/api/v1/asset/assets',
      '/api/v1/plan/plans',
      '/api/v1/production/generation-tasks',
      '/api/v1/distribution/accounts',
      '/api/v1/insight/reports',
      '/api/v1/viral/items',
      '/api/v1/account/billing-records',
      '/api/v1/account/points-accounts',
      '/api/v1/account/business-policies',
      '/api/v1/account/notifications',
      '/api/v1/account/context',
      '/api/v1/account/session-context',
    ]
    for (const path of allowed) {
      expect(isPureReadRetryPath(path), path).toBe(true)
    }
    expect(PURE_READ_RETRY_PATHS).toHaveLength(allowed.length)

    const denied = [
      '/api/v1/account/auth/login',
      '/api/v1/account/auth/logout',
      '/api/v1/account/sessions/current',
      '/api/v1/account/registrations',
      '/api/v1/account/invitation-claims/inv_1',
      '/api/v1/public/brands',
      '/api/v1/internal/health',
      '/api/v1/account/callbacks/wechat',
      '/api/v1/unknown/things',
      '/api/v1/account/context-selections',
      // 即使落在已登记前缀下，排除片段也优先拒绝
      '/api/v1/asset/internal/privileged',
      '/api/v1/plan/sessions/abc',
    ]
    for (const path of denied) {
      expect(isPureReadRetryPath(path), path).toBe(false)
    }
  })

  it('非清单 GET（如登录路径）不重试：fetch 1 次、无等待', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn(networkFailure)
    vi.stubGlobal('fetch', fetchMock)
    const infos: ReadRetryInfo[] = []
    const client = createApiClient({
      getCsrfToken: () => null,
      getContextEpoch: () => 0,
      onReadRetry: (info) => infos.push(info),
    })

    const pending = client.get('/api/v1/account/auth/login')
    const assertion = expect(pending).rejects.toMatchObject({ kind: 'network' })
    await vi.runAllTimersAsync()
    await assertion

    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(infos).toEqual([])
  })

  it('非 GET 永不重试：POST 命中纯读前缀也不重试，PATCH/DELETE 同理', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn(networkFailure)
    vi.stubGlobal('fetch', fetchMock)
    const infos: ReadRetryInfo[] = []
    const client = createApiClient({
      getCsrfToken: () => 'csrf-1',
      getContextEpoch: () => 0,
      onReadRetry: (info) => infos.push(info),
    })

    const pending = Promise.allSettled([
      client.post('/api/v1/asset/assets', { name: 'x' }),
      client.patch('/api/v1/asset/assets/a-1', { name: 'y' }),
      client.delete('/api/v1/asset/assets/a-2'),
      client.post('/api/v1/plan/plans', { name: 'z' }),
    ])
    await vi.runAllTimersAsync()
    const results = await pending

    for (const result of results) {
      expect(result.status).toBe('rejected')
      if (result.status === 'rejected') {
        expect(result.reason).toMatchObject({ kind: 'network' })
      }
    }
    expect(fetchMock).toHaveBeenCalledTimes(4)
    expect(infos).toEqual([])
  })

  it('queryClient 默认：query retry=0，mutation retry=false（不叠加重试）', () => {
    const defaults = queryClient.getDefaultOptions()
    expect(defaults.queries?.retry).toBe(0)
    expect(defaults.mutations?.retry).toBe(false)
  })
})

describe('验收 4：切 epoch / 调用方取消 / 总预算超限立即停止', () => {
  it('首次失败后 epoch 改变 → 不再 retry，fetch 仍 1 次', async () => {
    let epoch = 7
    const fetchMock = vi.fn(async () => {
      epoch = 8 // 在途时切库/切账号
      networkFailure()
    })
    vi.stubGlobal('fetch', fetchMock)
    const infos: ReadRetryInfo[] = []
    const { runtime, sleeps } = fakeClockRuntime({
      getContextEpoch: () => epoch,
      onReadRetry: (info) => infos.push(info),
    })

    await expect(
      sendReadWithRetry({ method: 'GET', path: '/api/v1/asset/assets' }, runtime),
    ).rejects.toMatchObject({ kind: 'network' })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(sleeps).toEqual([])
    expect(infos).toEqual([])
  })

  it('epoch 在等待期间改变 → 等待后不再发下一次，fetch 仍 1 次', async () => {
    let epoch = 7
    const fetchMock = vi.fn(networkFailure)
    vi.stubGlobal('fetch', fetchMock)
    const infos: ReadRetryInfo[] = []
    const sleeps: number[] = []
    const runtime: ReadRetryRuntime = {
      getContextEpoch: () => epoch,
      onReadRetry: (info) => infos.push(info),
      now: () => 0,
      sleep: async (ms) => {
        sleeps.push(ms)
        epoch = 8
      },
    }

    await expect(
      sendReadWithRetry({ method: 'GET', path: '/api/v1/asset/assets' }, runtime),
    ).rejects.toMatchObject({ kind: 'network' })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(sleeps).toEqual([500])
    expect(infos.map((info) => info.attempt)).toEqual([1])
  })

  it('调用方 AbortSignal 在等待中 abort → 立即停止，无下一次 fetch', async () => {
    const fetchMock = vi.fn(networkFailure)
    vi.stubGlobal('fetch', fetchMock)
    const controller = new AbortController()
    const infos: ReadRetryInfo[] = []
    const sleeps: number[] = []
    const runtime: ReadRetryRuntime = {
      getContextEpoch: () => 0,
      onReadRetry: (info) => infos.push(info),
      now: () => 0,
      sleep: async (ms) => {
        sleeps.push(ms)
        controller.abort()
      },
    }

    await expect(
      sendReadWithRetry(
        { method: 'GET', path: '/api/v1/asset/assets', signal: controller.signal },
        runtime,
      ),
    ).rejects.toMatchObject({ kind: 'abort' })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(sleeps).toEqual([500])
    expect(infos.map((info) => info.attempt)).toEqual([1])
  })

  it('调用方 AbortSignal 在途 abort → 立即结束，仅 1 次 fetch', async () => {
    const fetchMock = vi.fn(
      (_url: string, init: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          init.signal?.addEventListener('abort', () =>
            reject(new DOMException('The operation was aborted.', 'AbortError')),
          )
        }),
    )
    vi.stubGlobal('fetch', fetchMock)
    const controller = new AbortController()
    const infos: ReadRetryInfo[] = []

    const pending = sendReadWithRetry(
      { method: 'GET', path: '/api/v1/asset/assets', signal: controller.signal },
      { getContextEpoch: () => 0, onReadRetry: (info) => infos.push(info) },
    )
    const assertion = expect(pending).rejects.toMatchObject({ kind: 'abort' })
    controller.abort()
    await assertion

    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(infos).toEqual([])
  })

  it('总预算超限（注入 now 使 elapsed+delay > 6000）→ 停止且不再等待/发送，抛最后一次错误', async () => {
    // 每次在途耗时 1000ms：3 次失败后 elapsed=4500，下一次等待 2000 会到 6500 > 6000
    const clock = { now: 0 }
    const fetchMock = vi.fn(async () => {
      clock.now += 1000
      networkFailure()
    })
    vi.stubGlobal('fetch', fetchMock)
    const infos: ReadRetryInfo[] = []
    const sleeps: number[] = []
    const runtime: ReadRetryRuntime = {
      getContextEpoch: () => 0,
      onReadRetry: (info) => infos.push(info),
      now: () => clock.now,
      sleep: async (ms) => {
        sleeps.push(ms)
        clock.now += ms
      },
    }

    await expect(
      sendReadWithRetry({ method: 'GET', path: '/api/v1/asset/assets' }, runtime),
    ).rejects.toMatchObject({ kind: 'network' })

    expect(fetchMock).toHaveBeenCalledTimes(3)
    expect(sleeps).toEqual([500, 1000])
    expect(clock.now).toBe(4500)
    expect(clock.now).toBeLessThanOrEqual(READ_RETRY_TOTAL_BUDGET_MS)
    expect(infos).toEqual([
      { path: '/api/v1/asset/assets', attempt: 1, delayMs: 500, elapsedMs: 1000, reason: 'network' },
      {
        path: '/api/v1/asset/assets',
        attempt: 2,
        delayMs: 1000,
        elapsedMs: 2500,
        reason: 'network',
      },
    ])
  })

  it('总预算超限（单次在途到 6000ms）→ abort 在途并结束，不再发送', async () => {
    vi.useFakeTimers()
    let capturedSignal: AbortSignal | undefined
    const fetchMock = vi.fn(
      (_url: string, init: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          capturedSignal = init.signal ?? undefined
          init.signal?.addEventListener('abort', () =>
            reject(new DOMException('The operation was aborted.', 'AbortError')),
          )
        }),
    )
    vi.stubGlobal('fetch', fetchMock)
    const infos: ReadRetryInfo[] = []

    const pending = sendReadWithRetry(
      { method: 'GET', path: '/api/v1/asset/assets' },
      { getContextEpoch: () => 0, onReadRetry: (info) => infos.push(info) },
    )
    const assertion = expect(pending).rejects.toMatchObject({ kind: 'network' })
    await vi.advanceTimersByTimeAsync(READ_RETRY_TOTAL_BUDGET_MS)
    await assertion

    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(capturedSignal?.aborted).toBe(true)
    expect(infos).toEqual([])
  })
})

describe('验收 5：可观测 onReadRetry（安全字段）与 onError 不重复', () => {
  it('onReadRetry 仅含 path/attempt/delayMs/elapsedMs/reason，不含 query/body/Token/账号名', async () => {
    const fetchMock = vi.fn(networkFailure)
    vi.stubGlobal('fetch', fetchMock)
    const infos: ReadRetryInfo[] = []
    const { runtime } = fakeClockRuntime({ onReadRetry: (info) => infos.push(info) })

    await expect(
      sendReadWithRetry(
        {
          method: 'GET',
          path: '/api/v1/asset/assets',
          query: { keyword: 'query-secret', account: 'acct-secret' },
          body: { password: 'body-secret' },
          headers: { 'X-CSRF-Token': 'token-secret', 'X-Account-Name': 'account-secret' },
        },
        runtime,
      ),
    ).rejects.toMatchObject({ kind: 'network' })

    expect(infos).toHaveLength(3)
    for (const info of infos) {
      expect(Object.keys(info).sort()).toEqual([
        'attempt',
        'delayMs',
        'elapsedMs',
        'path',
        'reason',
      ])
      expect(info.path).toBe('/api/v1/asset/assets')
      expect(info.reason).toBe('network')
    }
    const serialized = JSON.stringify(infos)
    for (const secret of [
      'query-secret',
      'acct-secret',
      'body-secret',
      'token-secret',
      'account-secret',
    ]) {
      expect(serialized).not.toContain(secret)
    }
  })

  it('未注入 onReadRetry 时默认 console.warn 一条同结构安全日志（3 次重试 = 3 条）', async () => {
    const fetchMock = vi.fn(networkFailure)
    vi.stubGlobal('fetch', fetchMock)
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => undefined)
    const { runtime } = fakeClockRuntime()

    await expect(
      sendReadWithRetry(
        {
          method: 'GET',
          path: '/api/v1/asset/assets',
          query: { keyword: 'query-secret' },
          headers: { 'X-CSRF-Token': 'token-secret' },
        },
        runtime,
      ),
    ).rejects.toMatchObject({ kind: 'network' })

    expect(warnSpy).toHaveBeenCalledTimes(3)
    for (const call of warnSpy.mock.calls) {
      expect(call[0]).toBe('[read-retry]')
      const logged = call[1] as Record<string, unknown>
      expect(Object.keys(logged).sort()).toEqual([
        'attempt',
        'delayMs',
        'elapsedMs',
        'path',
        'reason',
      ])
    }
    const serialized = JSON.stringify(warnSpy.mock.calls)
    expect(serialized).not.toContain('query-secret')
    expect(serialized).not.toContain('token-secret')
  })

  it('onReadRetry 仅观测：回调抛错不改变重试决策（仍 4 次发送）', async () => {
    const fetchMock = vi.fn(networkFailure)
    vi.stubGlobal('fetch', fetchMock)
    const { runtime, sleeps } = fakeClockRuntime({
      onReadRetry: () => {
        throw new Error('observer boom')
      },
    })

    await expect(
      sendReadWithRetry({ method: 'GET', path: '/api/v1/asset/assets' }, runtime),
    ).rejects.toMatchObject({ kind: 'network' })
    expect(fetchMock).toHaveBeenCalledTimes(4)
    expect(sleeps).toEqual([500, 1000, 2000])
  })

  it('首次成功：不调用 onReadRetry，不调用 onError，fetch 1 次（带 query 序列化）', async () => {
    const urls: string[] = []
    const fetchMock = vi.fn(async (url: string) => {
      urls.push(url)
      return jsonResponse({ items: [], next_cursor: null })
    })
    vi.stubGlobal('fetch', fetchMock)
    const onError = vi.fn()
    const infos: ReadRetryInfo[] = []
    const client = createApiClient({
      getCsrfToken: () => null,
      getContextEpoch: () => 0,
      onError,
      onReadRetry: (info) => infos.push(info),
    })

    const out = await client.get('/api/v1/asset/assets', { query: { limit: 20 } })

    expect(out).toEqual({ items: [], next_cursor: null })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(urls[0]).toBe('/api/v1/asset/assets?limit=20')
    expect(infos).toEqual([])
    expect(onError).not.toHaveBeenCalled()
  })

  it('重试后成功：onReadRetry 收到 attempt=1，但不调用 onError 重复计', async () => {
    vi.useFakeTimers()
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValueOnce(jsonResponse({ ok: true }))
    vi.stubGlobal('fetch', fetchMock)
    const onError = vi.fn()
    const infos: ReadRetryInfo[] = []
    const client = createApiClient({
      getCsrfToken: () => null,
      getContextEpoch: () => 0,
      onError,
      onReadRetry: (info) => infos.push(info),
    })

    const pending = client.get('/api/v1/asset/assets')
    await vi.advanceTimersByTimeAsync(500)
    await expect(pending).resolves.toEqual({ ok: true })

    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(infos).toHaveLength(1)
    expect(infos[0]).toMatchObject({ attempt: 1, delayMs: 500, reason: 'network' })
    expect(onError).not.toHaveBeenCalled()
  })
})
