/**
 * 市场查询状态机（`fe-market-query`，UI-2）。
 *
 * 覆盖：202 受理 → 纯读 GET 轮询 → 终态；刷新可恢复（initialQueryId 只 GET 不 POST）；
 * 首次无资源 ID 不报错；重连不重复 POST（同键重放）；重复点击不二次 POST；
 * 切 scope 清游标并 abort（迟到响应不覆盖）；撤权/卸载清 RAM；暂停确认不自动续发；
 * 不自动翻页（loadMore 显式）；429/403/网络错误处理；旧 revision 不覆盖新状态。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { effectScope, nextTick } from 'vue'
import type { EffectScope } from 'vue'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { ApiError } from '@/shared/api/errors'
import { useContextStore } from '@/app/providers/context'
import { useSessionStore } from '@/app/providers/session'
import type { MarketQueryAccepted, MarketQueryView } from '@/shared/api/types'
import {
  MARKET_QUERIES_PATH,
  createMarketQuery,
  getMarketQuery,
} from '@/features/market/api'
import { buildContinueRequest } from '@/features/market/marketRules'
import { useMarketQuery } from '@/features/market/useMarketQuery'
import type { UseMarketQueryOptions } from '@/features/market/useMarketQuery'
import {
  makeAccepted,
  makeContent,
  makeRequest,
  makeSession,
  makeView,
} from './market-fixtures'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

async function flushMicrotasks(times = 8): Promise<void> {
  for (let i = 0; i < times; i += 1) {
    await Promise.resolve()
  }
}

async function tick(ms = 100): Promise<void> {
  await vi.advanceTimersByTimeAsync(ms)
  await flushMicrotasks()
}

let activeScope: EffectScope | null = null

function mountQuery(options: UseMarketQueryOptions = {}) {
  const scope = effectScope()
  activeScope = scope
  const mq = scope.run(() => useMarketQuery({ pollIntervalMs: 100, maxPolls: 3, ...options }))!
  return { mq, scope }
}

function networkError(): ApiError {
  return new ApiError({ kind: 'network', message: 'timeout' })
}

beforeEach(() => {
  vi.useFakeTimers()
  setActivePinia(createPinia())
  const session = useSessionStore()
  session.status = 'authenticated'
  session.authenticated = true
  session.accountId = 'acc-1'
  session.tenantId = 'tenant-1'
  session.workspaceId = 'ws-1'
  session.libraryId = 'lib-1'
  session.capabilities = ['data_view_export', 'plan_manage']
  session.permissionVersion = 1
  getMock.mockReset()
  postMock.mockReset()
})

afterEach(() => {
  activeScope?.stop()
  activeScope = null
  vi.useRealTimers()
})

describe('首次进入与 API 封装', () => {
  it('首次没有资源 ID：停在 idle，不报错、不发请求', async () => {
    const { mq } = mountQuery()
    expect(mq.phase.value).toBe('idle')
    expect(mq.queryId.value).toBeNull()
    expect(mq.view.value).toBeNull()
    expect(mq.error.value).toBeNull()
    expect(mq.errorText.value).toBe('')
    expect(mq.status.value).toBeNull()
    expect(postMock).not.toHaveBeenCalled()
    expect(getMock).not.toHaveBeenCalled()

    const blank = mountQuery({ initialQueryId: '   ' })
    await flushMicrotasks()
    expect(blank.mq.phase.value).toBe('idle')
    expect(getMock).not.toHaveBeenCalled()
  })

  it('IN-09 POST 路径/请求体/稳定幂等键 + 信号；空键提前拒；路径编码', async () => {
    postMock.mockResolvedValue(makeAccepted())
    const request = makeRequest()
    const controller = new AbortController()
    await createMarketQuery(request, '  key-1  ', controller.signal)
    expect(postMock).toHaveBeenCalledTimes(1)
    const [path, body, options] = postMock.mock.calls[0] as [
      string,
      unknown,
      { idempotencyKey: string; signal: AbortSignal },
    ]
    expect(path).toBe(MARKET_QUERIES_PATH)
    expect(MARKET_QUERIES_PATH).toBe('/api/v1/insight/market-queries')
    expect(body).toEqual(request)
    expect(options.idempotencyKey).toBe('key-1')
    expect(options.signal).toBe(controller.signal)

    await expect(createMarketQuery(request, '   ')).rejects.toThrow(RangeError)
    await expect(createMarketQuery(request, 'k'.repeat(256))).rejects.toThrow(RangeError)

    getMock.mockResolvedValue(makeView())
    await getMarketQuery('a/b c')
    expect(getMock.mock.calls[0]?.[0]).toBe('/api/v1/insight/market-queries/a%2Fb%20c')
    await expect(getMarketQuery('   ')).rejects.toThrow(RangeError)
  })
})

describe('受理 → 轮询 → 终态', () => {
  it('202 只表示受理；随后按间隔纯读 GET，终态后停止', async () => {
    postMock.mockResolvedValue(makeAccepted())
    getMock
      .mockResolvedValueOnce(makeView({ status: 'running', items: [], revision: '1' }))
      .mockResolvedValueOnce(makeView({ status: 'succeeded', revision: '2' }))

    const { mq } = mountQuery()
    const receipt = await mq.submit(makeRequest())
    await flushMicrotasks()

    expect(receipt?.query_id).toBe('q-1')
    expect(receipt?.status).toBe('accepted')
    expect(postMock).toHaveBeenCalledTimes(1)
    const [, body, options] = postMock.mock.calls[0] as [
      string,
      unknown,
      { idempotencyKey: string; signal: AbortSignal },
    ]
    expect(body).toEqual(makeRequest())
    expect(options.idempotencyKey.length).toBeGreaterThan(0)
    expect(mq.phase.value).toBe('polling')
    expect(mq.accepted.value?.owner_service).toBe('insight')
    expect(mq.status.value).toBe('accepted')
    // 202 之后不立刻 GET（给 worker 一点时间），也不把受理当完成
    expect(getMock).not.toHaveBeenCalled()

    await tick()
    expect(getMock).toHaveBeenCalledTimes(1)
    const [getPath, getOptions] = getMock.mock.calls[0] as [string, { signal: AbortSignal }]
    expect(getPath).toBe('/api/v1/insight/market-queries/q-1')
    expect(getOptions.signal).toBeInstanceOf(AbortSignal)
    expect(mq.view.value?.status).toBe('running')
    expect(mq.phase.value).toBe('polling')

    await tick()
    expect(mq.view.value?.status).toBe('succeeded')
    expect(mq.phase.value).toBe('done')
    expect(mq.polling.value).toBe(false)
    expect(mq.items.value).toHaveLength(1)

    await tick(500)
    expect(getMock).toHaveBeenCalledTimes(2)
    expect(postMock).toHaveBeenCalledTimes(1)
  })

  it('刷新恢复：initialQueryId 直接 GET 续查，不重新 POST', async () => {
    getMock
      .mockResolvedValueOnce(makeView({ status: 'running', revision: '1', next_cursor: 'c-1' }))
      .mockResolvedValueOnce(makeView({ status: 'succeeded', revision: '2', next_cursor: 'c-1' }))

    const { mq } = mountQuery({ initialQueryId: 'q-restore' })
    expect(getMock).toHaveBeenCalledTimes(1)
    expect(getMock.mock.calls[0]?.[0]).toBe('/api/v1/insight/market-queries/q-restore')
    await flushMicrotasks()
    expect(mq.view.value?.status).toBe('running')
    expect(mq.phase.value).toBe('polling')

    await tick()
    expect(mq.view.value?.status).toBe('succeeded')
    expect(mq.phase.value).toBe('done')
    expect(postMock).not.toHaveBeenCalled()
    // 恢复时没有原始请求条件：游标保留但不允许擅自翻页
    expect(mq.nextCursor.value).toBe('c-1')
    expect(mq.canLoadMore.value).toBe(false)
    expect(await mq.loadMore()).toBeNull()
    expect(postMock).not.toHaveBeenCalled()
  })
})

describe('重连不重复 POST / 幂等键稳定', () => {
  it('提交网络失败：不自动重发；retrySubmit 复用原幂等键', async () => {
    postMock.mockRejectedValueOnce(networkError()).mockResolvedValueOnce(makeAccepted())
    const { mq } = mountQuery()
    await mq.submit(makeRequest())
    await flushMicrotasks()
    expect(mq.phase.value).toBe('error')
    expect(mq.error.value?.kind).toBe('network')
    expect(mq.errorText.value).toContain('网络')

    // 等几个轮询周期也不自动重发
    await tick(1000)
    expect(postMock).toHaveBeenCalledTimes(1)

    const firstKey = (postMock.mock.calls[0]?.[2] as { idempotencyKey: string }).idempotencyKey
    const receipt = await mq.retrySubmit()
    await flushMicrotasks()
    expect(postMock).toHaveBeenCalledTimes(2)
    expect((postMock.mock.calls[1]?.[2] as { idempotencyKey: string }).idempotencyKey).toBe(firstKey)
    expect(receipt?.query_id).toBe('q-1')
    expect(mq.phase.value).toBe('polling')
  })

  it('同参数再次 submit 复用同键；参数变化才换新键', async () => {
    postMock
      .mockRejectedValueOnce(networkError())
      .mockRejectedValueOnce(networkError())
      .mockResolvedValueOnce(makeAccepted())
    const { mq } = mountQuery()
    await mq.submit(makeRequest())
    await mq.submit(makeRequest())
    await flushMicrotasks()
    const key1 = (postMock.mock.calls[0]?.[2] as { idempotencyKey: string }).idempotencyKey
    const key2 = (postMock.mock.calls[1]?.[2] as { idempotencyKey: string }).idempotencyKey
    expect(key2).toBe(key1)

    await mq.submit(makeRequest({ keyword: '茶' }))
    await flushMicrotasks()
    const key3 = (postMock.mock.calls[2]?.[2] as { idempotencyKey: string }).idempotencyKey
    expect(key3).not.toBe(key1)
    expect(mq.phase.value).toBe('polling')
  })

  it('进行中重复点击不会二次 POST', async () => {
    const pending = deferred<MarketQueryAccepted>()
    postMock.mockReturnValueOnce(pending.promise)
    const { mq } = mountQuery()
    const first = mq.submit(makeRequest())
    const second = await mq.submit(makeRequest())
    await flushMicrotasks()
    expect(second).toBeNull()
    expect(postMock).toHaveBeenCalledTimes(1)
    expect(mq.phase.value).toBe('submitting')
    pending.resolve(makeAccepted())
    expect((await first)?.query_id).toBe('q-1')
    expect(mq.phase.value).toBe('polling')
  })

  it('幂等键冲突（409 E0010）→ 安全文案提示重新确认', async () => {
    postMock.mockRejectedValueOnce(
      new ApiError({
        kind: 'http',
        httpStatus: 409,
        code: 'E0010',
        data: { reason: 'IDEMPOTENCY_KEY_HASH_MISMATCH' },
        message: '幂等冲突原文',
      }),
    )
    const { mq } = mountQuery()
    await mq.submit(makeRequest())
    expect(mq.phase.value).toBe('error')
    expect(mq.errorText.value).toContain('重新确认')
  })

  it('客户端 abort（reset）不是服务端取消：迟到受理回执不写状态、不开始轮询', async () => {
    const pending = deferred<MarketQueryAccepted>()
    postMock.mockReturnValueOnce(pending.promise)
    const { mq } = mountQuery()
    const submitPromise = mq.submit(makeRequest())
    await flushMicrotasks()
    expect(mq.phase.value).toBe('submitting')
    const signal = (postMock.mock.calls[0]?.[2] as { signal: AbortSignal }).signal
    mq.reset()
    expect(signal.aborted).toBe(true)
    pending.resolve(makeAccepted())
    expect(await submitPromise).toBeNull()
    expect(mq.queryId.value).toBeNull()
    expect(mq.phase.value).toBe('idle')
    expect(getMock).not.toHaveBeenCalled()
  })
})

describe('轮询错误与暂停', () => {
  it('轮询 GET 网络失败：停止自动轮询；refresh 只 GET 不 POST', async () => {
    postMock.mockResolvedValue(makeAccepted())
    getMock.mockRejectedValueOnce(networkError())
    const { mq } = mountQuery()
    await mq.submit(makeRequest())
    await tick()
    expect(mq.phase.value).toBe('error')
    expect(mq.errorText.value).toContain('网络')
    expect(getMock).toHaveBeenCalledTimes(1)
    await tick(1000)
    expect(getMock).toHaveBeenCalledTimes(1)

    getMock.mockResolvedValueOnce(makeView({ status: 'succeeded', revision: '2' }))
    const refreshed = await mq.refresh()
    await flushMicrotasks()
    expect(refreshed?.query_id).toBe('q-1')
    expect(getMock).toHaveBeenCalledTimes(2)
    expect(postMock).toHaveBeenCalledTimes(1)
    expect(mq.phase.value).toBe('done')
  })

  it('轮询 429：停止轮询并提示稍后再试', async () => {
    postMock.mockResolvedValue(makeAccepted())
    getMock.mockRejectedValueOnce(
      new ApiError({ kind: 'http', httpStatus: 429, code: 'E0008', message: 'rate limit' }),
    )
    const { mq } = mountQuery()
    await mq.submit(makeRequest())
    await tick()
    expect(mq.phase.value).toBe('error')
    expect(mq.errorText.value).toContain('频繁')
    await tick(500)
    expect(getMock).toHaveBeenCalledTimes(1)
  })

  it('轮询 403（撤权）：清掉结果与查询 ID，不再轮询', async () => {
    postMock.mockResolvedValue(makeAccepted())
    getMock
      .mockResolvedValueOnce(makeView({ status: 'running', items: [], revision: '1' }))
      .mockRejectedValueOnce(new ApiError({ kind: 'http', httpStatus: 403, code: 'E0003', message: 'forbidden' }))
    const { mq } = mountQuery()
    await mq.submit(makeRequest())
    await tick()
    expect(mq.view.value?.status).toBe('running')
    await tick()
    expect(mq.view.value).toBeNull()
    expect(mq.queryId.value).toBeNull()
    expect(mq.phase.value).toBe('error')
    expect(mq.errorText.value).toContain('权限')
    await tick(500)
    expect(getMock).toHaveBeenCalledTimes(2)
  })

  it('awaiting_confirmation：暂停、不自动续发；显式确认后带 session_acknowledge 用新键再 POST', async () => {
    postMock.mockResolvedValueOnce(makeAccepted({ query_id: 'q-1' })).mockResolvedValueOnce(makeAccepted({ query_id: 'q-2' }))
    getMock.mockResolvedValueOnce(
      makeView({
        status: 'awaiting_confirmation',
        revision: '4',
        session: makeSession({ notify: true, call_count: null, count_known: false, reminder_text: '请确认后继续' }),
      }),
    )
    const { mq } = mountQuery()
    await mq.submit(makeRequest())
    await tick()
    expect(mq.phase.value).toBe('paused')
    expect(mq.status.value).toBe('awaiting_confirmation')
    expect(mq.polling.value).toBe(false)
    await tick(1000)
    expect(getMock).toHaveBeenCalledTimes(1)
    expect(postMock).toHaveBeenCalledTimes(1)

    const continuing = { ...buildContinueRequest(makeRequest()), confirmed: true }
    const receipt = await mq.submit(continuing)
    await flushMicrotasks()
    expect(postMock).toHaveBeenCalledTimes(2)
    expect(postMock.mock.calls[1]?.[1]).toMatchObject({ session_acknowledge: true, confirmed: true })
    expect((postMock.mock.calls[1]?.[2] as { idempotencyKey: string }).idempotencyKey).not.toBe(
      (postMock.mock.calls[0]?.[2] as { idempotencyKey: string }).idempotencyKey,
    )
    expect(receipt?.query_id).toBe('q-2')
    expect(mq.phase.value).toBe('polling')
  })
})

describe('不自动翻页 / 游标', () => {
  it('取得 next_cursor 后不自动翻页；loadMore 显式触发新 POST（cursor_ref + 新键）', async () => {
    postMock
      .mockResolvedValueOnce(makeAccepted({ query_id: 'q-1' }))
      .mockResolvedValueOnce(makeAccepted({ query_id: 'q-2' }))
    getMock.mockResolvedValueOnce(makeView({ status: 'succeeded', next_cursor: 'cursor-2', revision: '3' }))
    const { mq } = mountQuery()
    await mq.submit(makeRequest())
    await tick()
    expect(mq.nextCursor.value).toBe('cursor-2')
    expect(mq.canLoadMore.value).toBe(true)
    await tick(1000)
    expect(postMock).toHaveBeenCalledTimes(1)
    expect(getMock).toHaveBeenCalledTimes(1)

    const more = await mq.loadMore()
    await flushMicrotasks()
    expect(postMock).toHaveBeenCalledTimes(2)
    const body = postMock.mock.calls[1]?.[1] as Record<string, unknown>
    expect(body.cursor_ref).toBe('cursor-2')
    expect(body.confirmed).toBe(true)
    expect(body.session_acknowledge).toBe(false)
    expect(body.keyword).toBe('咖啡')
    expect((postMock.mock.calls[1]?.[2] as { idempotencyKey: string }).idempotencyKey).not.toBe(
      (postMock.mock.calls[0]?.[2] as { idempotencyKey: string }).idempotencyKey,
    )
    expect(more?.query_id).toBe('q-2')
    expect(mq.queryId.value).toBe('q-2')
  })
})

describe('跨页累积去重（accumulatedItems / duplicateCount / pagesLoaded）', () => {
  const c = (id: string) => makeContent({ content_id: id })
  const page1 = [c('7300000000000000001'), c('7300000000000000002'), c('7300000000000000003')]
  const page2 = [
    c('7300000000000000001'),
    c('7300000000000000002'),
    c('7300000000000000003'),
    c('7300000000000000004'),
  ]

  it('翻页 2 次：第 2 页含 3 条重复 → 累积无重复、duplicateCount=3、pagesLoaded=2；翻页保留上一页展示', async () => {
    postMock
      .mockResolvedValueOnce(makeAccepted({ query_id: 'q-1' }))
      .mockResolvedValueOnce(makeAccepted({ query_id: 'q-2' }))
    getMock
      .mockResolvedValueOnce(
        makeView({ query_id: 'q-1', status: 'succeeded', items: page1, next_cursor: 'cursor-2', revision: '3' }),
      )
      .mockResolvedValueOnce(
        makeView({ query_id: 'q-2', status: 'succeeded', items: page2, next_cursor: null, revision: '1' }),
      )
    const { mq } = mountQuery()
    await mq.submit(makeRequest())
    await tick()
    expect(mq.accumulatedItems.value.map((item) => item.content_id)).toEqual([
      '7300000000000000001',
      '7300000000000000002',
      '7300000000000000003',
    ])
    expect(mq.duplicateCount.value).toBe(0)
    expect(mq.pagesLoaded.value).toBe(1)

    const more = await mq.loadMore()
    expect(more?.query_id).toBe('q-2')
    // 翻页 POST 期间不清空展示（避免闪烁）
    expect(mq.view.value?.query_id).toBe('q-1')
    expect(mq.accumulatedItems.value).toHaveLength(3)

    await tick()
    expect(mq.view.value?.query_id).toBe('q-2')
    const ids = mq.accumulatedItems.value.map((item) => item.content_id)
    expect(ids).toEqual([
      '7300000000000000001',
      '7300000000000000002',
      '7300000000000000003',
      '7300000000000000004',
    ])
    expect(new Set(ids).size).toBe(ids.length)
    expect(mq.duplicateCount.value).toBe(3)
    expect(mq.pagesLoaded.value).toBe(2)
    // items 语义不变：仅当前页
    expect(mq.items.value).toHaveLength(4)

    mq.reset()
    expect(mq.accumulatedItems.value).toEqual([])
    expect(mq.duplicateCount.value).toBe(0)
    expect(mq.pagesLoaded.value).toBe(0)
  })

  it('同一查询重复刷新不重复计数；非游标的新 submit 清空累积', async () => {
    postMock
      .mockResolvedValueOnce(makeAccepted({ query_id: 'q-1' }))
      .mockResolvedValueOnce(makeAccepted({ query_id: 'q-9' }))
    getMock.mockResolvedValueOnce(
      makeView({ query_id: 'q-1', status: 'succeeded', items: page1, revision: '2' }),
    )
    const { mq } = mountQuery()
    await mq.submit(makeRequest())
    await tick()
    expect(mq.pagesLoaded.value).toBe(1)
    expect(mq.accumulatedItems.value).toHaveLength(3)

    getMock.mockResolvedValueOnce(
      makeView({ query_id: 'q-1', status: 'succeeded', items: page1, revision: '2' }),
    )
    await mq.refresh()
    await flushMicrotasks()
    expect(mq.pagesLoaded.value).toBe(1)
    expect(mq.accumulatedItems.value).toHaveLength(3)
    expect(mq.duplicateCount.value).toBe(0)

    getMock.mockResolvedValueOnce(
      makeView({ query_id: 'q-9', status: 'succeeded', items: [c('7300000000000000004')], revision: '1' }),
    )
    await mq.submit(makeRequest({ keyword: '茶' }))
    expect(mq.accumulatedItems.value).toEqual([])
    await tick()
    expect(mq.accumulatedItems.value.map((item) => item.content_id)).toEqual(['7300000000000000004'])
    expect(mq.pagesLoaded.value).toBe(1)
  })
})

describe('切范围 / 撤权 / 卸载：清 RAM + abort + 迟到响应不覆盖', () => {
  it('切 scope（epoch 变）：清游标与查询状态、abort 在途 GET、迟到响应丢弃', async () => {
    postMock.mockResolvedValue(makeAccepted())
    getMock.mockResolvedValueOnce(makeView({ status: 'running', next_cursor: 'cursor-1', revision: '1' }))
    const { mq } = mountQuery()
    await mq.submit(makeRequest())
    await tick()
    expect(mq.nextCursor.value).toBe('cursor-1')

    const pending = deferred<MarketQueryView>()
    getMock.mockReturnValueOnce(pending.promise)
    await tick()
    const getSignal = (getMock.mock.calls[1]?.[1] as { signal: AbortSignal }).signal
    expect(getSignal.aborted).toBe(false)

    const context = useContextStore()
    context.epoch += 1
    await nextTick()
    expect(getSignal.aborted).toBe(true)
    expect(mq.queryId.value).toBeNull()
    expect(mq.view.value).toBeNull()
    expect(mq.nextCursor.value).toBeNull()
    expect(mq.phase.value).toBe('idle')

    pending.resolve(makeView({ status: 'succeeded', revision: '9', next_cursor: 'late' }))
    await flushMicrotasks()
    expect(mq.view.value).toBeNull()
    expect(mq.nextCursor.value).toBeNull()
  })

  it('撤权（失去 data_view_export）：清掉已展示结果', async () => {
    postMock.mockResolvedValue(makeAccepted())
    getMock.mockResolvedValueOnce(makeView({ status: 'succeeded', revision: '1' }))
    const { mq } = mountQuery()
    await mq.submit(makeRequest())
    await tick()
    expect(mq.view.value).not.toBeNull()

    const session = useSessionStore()
    session.capabilities = ['plan_manage']
    await nextTick()
    expect(mq.view.value).toBeNull()
    expect(mq.queryId.value).toBeNull()
    expect(mq.phase.value).toBe('idle')
  })

  it('卸载（scope.stop）abort 在途 GET，迟到响应不写入', async () => {
    postMock.mockResolvedValue(makeAccepted())
    const pending = deferred<MarketQueryView>()
    getMock.mockReturnValueOnce(pending.promise)
    const { mq, scope } = mountQuery()
    await mq.submit(makeRequest())
    await tick()
    const getSignal = (getMock.mock.calls[0]?.[1] as { signal: AbortSignal }).signal
    expect(getSignal.aborted).toBe(false)

    scope.stop()
    activeScope = null
    expect(getSignal.aborted).toBe(true)
    pending.resolve(makeView({ status: 'succeeded', revision: '2' }))
    await flushMicrotasks()
    expect(mq.view.value).toBeNull()
  })
})

describe('轮询上限与 revision 守卫', () => {
  it('maxPolls 耗尽：停止自动轮询并标记；refresh 重置预算后可继续', async () => {
    postMock.mockResolvedValue(makeAccepted())
    getMock.mockResolvedValue(makeView({ status: 'running', revision: '1', items: [] }))
    const { mq } = mountQuery({ maxPolls: 2 })
    await mq.submit(makeRequest())
    await tick()
    await tick()
    expect(getMock).toHaveBeenCalledTimes(2)
    await tick()
    expect(mq.pollExhausted.value).toBe(true)
    expect(mq.phase.value).toBe('done')
    expect(getMock).toHaveBeenCalledTimes(2)
    await tick(1000)
    expect(getMock).toHaveBeenCalledTimes(2)

    getMock.mockReset()
    getMock.mockResolvedValueOnce(makeView({ status: 'succeeded', revision: '2' }))
    const refreshed = await mq.refresh()
    await flushMicrotasks()
    expect(getMock).toHaveBeenCalledTimes(1)
    expect(refreshed?.status).toBe('succeeded')
    expect(mq.phase.value).toBe('done')
    expect(mq.pollExhausted.value).toBe(false)
  })

  it('旧 revision 的迟到响应不覆盖新状态（继续轮询直到更新版本）', async () => {
    postMock.mockResolvedValue(makeAccepted())
    getMock
      .mockResolvedValueOnce(makeView({ status: 'running', revision: '5', next_cursor: 'c-5' }))
      .mockResolvedValueOnce(makeView({ status: 'succeeded', revision: '3', next_cursor: 'c-3' }))
      .mockResolvedValueOnce(makeView({ status: 'succeeded', revision: '6', next_cursor: null }))
    const { mq } = mountQuery({ maxPolls: 5 })
    await mq.submit(makeRequest())
    await tick()
    expect(mq.view.value?.revision).toBe('5')
    expect(mq.phase.value).toBe('polling')

    await tick()
    expect(mq.view.value?.revision).toBe('5')
    expect(mq.view.value?.status).toBe('running')
    expect(mq.phase.value).toBe('polling')

    await tick()
    expect(mq.view.value?.revision).toBe('6')
    expect(mq.view.value?.status).toBe('succeeded')
    expect(mq.phase.value).toBe('done')
    expect(getMock).toHaveBeenCalledTimes(3)
  })
})
