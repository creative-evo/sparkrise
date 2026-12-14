/**
 * FE-04B（一）：SSE 客户端的契约级单测 —— 用假 `fetch` 直接驱动流。
 *
 * 这里**不 mock 模块**，测的就是 `app/providers/sse.ts` 的真实行为：
 *
 * 1. 续流游标走 `Last-Event-ID` 请求头（`EventSource` 带不了自定义头，这是
 *    改用 `fetch + ReadableStream` 的直接原因）
 * 2. 同一 `seq` 收到两次只应用一次（重连重放是常态）
 * 3. `seq` 缺口 → 上报 expected/received 并停流，交给上层重取快照
 * 4. 断流 → 按 1s/2s/4s 退避重连，**不回调失败**
 * 5. 400（游标非法）→ 停止重连并报错
 * 6. 404（越权/不存在）→ 报 E0004，只请求一次
 * 7. `terminal: true` → 关流，不再重连
 * 8. `reset`（超保留）→ 上报重置，不判失败
 */

import { afterEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/shared/api/errors'
import { openRunStream } from '@/app/providers/sse'
import type { RunStreamHandle, RunStreamOptions } from '@/app/providers/sse'

const encoder = new TextEncoder()

function sseResponse(chunks: string[]): Response {
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(encoder.encode(chunk))
      }
      controller.close()
    },
  })
  return new Response(stream, {
    status: 200,
    headers: { 'content-type': 'text/event-stream' },
  })
}

function jsonResponse(body: unknown, status: number): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

function snapshotFrame(body: Record<string, unknown>, id = 0): string {
  return `id: ${id}\nevent: run.snapshot\ndata: ${JSON.stringify(body)}\n\n`
}

function eventFrame(seq: number, type = 'production.task.progressed'): string {
  return (
    `id: ${seq}\nevent: ${type}\n` +
    `data: ${JSON.stringify({
      seq,
      event_type: type,
      payload: { step: seq },
      occurred_at: '2026-12-11T00:00:00Z',
      trace_id: 'tr',
    })}\n\n`
  )
}

/** 让读流/promise 链跑完（流是异步的，断言前必须放行微任务 + 一个宏任务）。 */
async function settle(times = 8): Promise<void> {
  for (let index = 0; index < times; index += 1) {
    await Promise.resolve()
    await new Promise((resolve) => setTimeout(resolve, 0))
  }
}

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

interface Probe {
  snapshots: { status: string }[]
  events: (string | number)[]
  gaps: [string | number, string | number][]
  connections: { state: string; attempt?: number; delayMs?: number }[]
  fatals: ApiError[]
  resets: number
}

function makeProbe(): { probe: Probe; options: RunStreamOptions } {
  const probe: Probe = {
    snapshots: [],
    events: [],
    gaps: [],
    connections: [],
    fatals: [],
    resets: 0,
  }
  const options: RunStreamOptions = {
    getEpoch: () => 0,
    onSnapshot: (value) => probe.snapshots.push(value as { status: string }),
    onEvent: (event) => probe.events.push(event.seq),
    onGap: (expected, received) => probe.gaps.push([expected, received]),
    onReset: () => {
      probe.resets += 1
    },
    onConnection: (value) => probe.connections.push(value),
    onFatal: (failure) => probe.fatals.push(failure),
  }
  return { probe, options }
}

const URL_EVENTS = '/api/v1/production/runs/run-1/events'
const originalFetch = globalThis.fetch

/**
 * 所有打开的流都在这里登记，`afterEach` 统一关闭。
 * 失败断言会跳过测试末尾的 `close()`，泄漏的 5ms 重连定时器会污染下一个
 * 测试的 fetch 计数——这类噪声必须先自己消掉。
 */
const handles: RunStreamHandle[] = []

function open(options: RunStreamOptions): RunStreamHandle {
  const handle = openRunStream(URL_EVENTS, options)
  handles.push(handle)
  return handle
}

afterEach(() => {
  for (const handle of handles) {
    handle.close()
  }
  handles.length = 0
  globalThis.fetch = originalFetch
  vi.restoreAllMocks()
})

describe('SSE 客户端：游标、去重、缺口', () => {
  it('续流游标走 Last-Event-ID 请求头', async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) =>
      sseResponse([snapshotFrame({ status: 'running' })]),
    )
    globalThis.fetch = fetchMock as unknown as typeof fetch

    const { options } = makeProbe()
    const handle = open({ ...options, lastEventSeq: 7 })
    await settle()
    handle.close()

    const init = fetchMock.mock.calls[0]?.[1] as RequestInit
    expect((init.headers as Record<string, string>)['Last-Event-ID']).toBe('7')
    expect(init.credentials).toBe('include')
    expect(init.cache).toBe('no-store')
  })

  it('同一个 seq 收到两次只应用一次', async () => {
    globalThis.fetch = vi.fn(async () =>
      sseResponse([
        snapshotFrame({ status: 'running', last_event_seq: 0 }),
        eventFrame(1),
        eventFrame(1),
        eventFrame(2),
      ]),
    ) as unknown as typeof fetch

    const { probe, options } = makeProbe()
    const handle = open(options)
    await settle()
    handle.close()

    expect(probe.events).toEqual([1, 2])
  })

  it('检测到缺口 → 上报 expected/received 并停流（不重连、不判失败）', async () => {
    const fetchMock = vi.fn(async () =>
      sseResponse([
        snapshotFrame({ status: 'running', last_event_seq: 0 }),
        eventFrame(1),
        // 2、3 丢了
        eventFrame(4),
      ]),
    )
    globalThis.fetch = fetchMock as unknown as typeof fetch

    const { probe, options } = makeProbe()
    const handle = open(options)
    await settle()
    handle.close()

    expect(probe.gaps).toEqual([['2', '4']])
    expect(probe.fatals).toEqual([])
    expect(fetchMock).toHaveBeenCalledTimes(1)
    // 缺口那条不当作连续帧应用
    expect(probe.events).toEqual([1])
  })
})

describe('SSE 客户端：断流退避与终止性错误', () => {
  it('断流 → 1s/2s 退避重连，且不回调失败', async () => {
    globalThis.fetch = vi.fn(async () => {
      throw new TypeError('network down')
    }) as unknown as typeof fetch

    const { probe, options } = makeProbe()
    const handle = open({ ...options, retryDelaysMs: [1000, 2000, 4000] })
    await settle()

    expect(probe.fatals).toEqual([])
    expect(probe.connections.map((item) => item.state)).toEqual(['connecting', 'reconnecting'])
    expect(probe.connections[1]).toMatchObject({ attempt: 1, delayMs: expect.any(Number) })

    await wait(1100)
    await settle()
    expect(probe.connections[2]).toMatchObject({ attempt: 2, delayMs: expect.any(Number) })
    handle.close()
  })

  it('重连时用最后收到的 seq 作为 Last-Event-ID 续传，不重复应用', async () => {
    let call = 0
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => {
      call += 1
      return call === 1
        ? sseResponse([snapshotFrame({ status: 'running' }), eventFrame(1), eventFrame(2)])
        : sseResponse([
            eventFrame(3),
            snapshotFrame({ status: 'succeeded', terminal: true }, 3),
          ])
    })
    globalThis.fetch = fetchMock as unknown as typeof fetch

    const { probe, options } = makeProbe()
    const handle = open({ ...options, retryDelaysMs: [5] })
    await settle()
    await wait(80)
    await settle()

    expect(fetchMock).toHaveBeenCalledTimes(2)
    const secondInit = fetchMock.mock.calls[1]?.[1] as RequestInit
    expect((secondInit.headers as Record<string, string>)['Last-Event-ID']).toBe('2')
    expect(probe.events).toEqual([1, 2, 3])
    expect(probe.fatals).toEqual([])
    handle.close()
  })

  it('400（游标非法）→ 停止重连并报错', async () => {
    const fetchMock = vi.fn(async () =>
      jsonResponse(
        { error: 'E0001', message: 'Last-Event-ID 必须是整数 seq', trace_id: 'tr-1' },
        400,
      ),
    )
    globalThis.fetch = fetchMock as unknown as typeof fetch

    const { probe, options } = makeProbe()
    const handle = open({ ...options, lastEventSeq: -1, retryDelaysMs: [5] })
    await settle()
    await wait(50)

    expect(probe.fatals).toHaveLength(1)
    expect(probe.fatals[0]?.code).toBe('E0001')
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(probe.connections.some((item) => item.state === 'reconnecting')).toBe(false)
    handle.close()
  })

  it('404（越权或不存在）→ 报 E0004，只请求一次', async () => {
    const fetchMock = vi.fn(async () =>
      jsonResponse({ error: 'E0004', message: 'run 不存在', trace_id: 'tr-2' }, 404),
    )
    globalThis.fetch = fetchMock as unknown as typeof fetch

    const { probe, options } = makeProbe()
    const handle = open({ ...options, retryDelaysMs: [5] })
    await settle()
    await wait(50)

    expect(probe.fatals).toHaveLength(1)
    expect(probe.fatals[0]?.code).toBe('E0004')
    expect(fetchMock).toHaveBeenCalledTimes(1)
    handle.close()
  })
})

describe('SSE 客户端：终态与 reset', () => {
  it('terminal:true → 关流，不再重连', async () => {
    const fetchMock = vi.fn(async () =>
      sseResponse([
        snapshotFrame({ status: 'succeeded', progress: 100, terminal: true, last_event_seq: 3 }),
      ]),
    )
    globalThis.fetch = fetchMock as unknown as typeof fetch

    const { probe, options } = makeProbe()
    const handle = open({ ...options, retryDelaysMs: [5] })
    await settle()
    await wait(50)

    expect(probe.snapshots.at(-1)?.status).toBe('succeeded')
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(probe.connections.at(-1)?.state).toBe('closed')
    handle.close()
  })

  it('reset（游标超保留）→ 上报重置，不判失败、不再重连', async () => {
    const fetchMock = vi.fn(async () =>
      sseResponse(['id: 0\nevent: reset\ndata: {"reason":"cursor_expired"}\n\n']),
    )
    globalThis.fetch = fetchMock as unknown as typeof fetch

    const { probe, options } = makeProbe()
    const handle = open({ ...options, retryDelaysMs: [5] })
    await settle()
    await wait(50)

    expect(probe.resets).toBe(1)
    expect(probe.fatals).toEqual([])
    expect(fetchMock).toHaveBeenCalledTimes(1)
    handle.close()
  })
})
