/**
 * FE-07A（五）：`sse.ts` 的**控制帧**通道。
 *
 * 背景（WL-183）：`CH-07` 的 `turn.status` 按后端契约**不带 `id`**
 * （`conversation.py: _sse_frame` 文档串原话：状态帧带 id 会被前端按
 * `seq <= lastSeq` 去重，终态帧永远到不了页面）。修复后这些帧确实发出去了，
 * 但如果客户端仍只认「带序号的领域事件」，它们会被静默丢掉——
 * 页面于是永远停在进行中。所以这里钉住三件事：
 *
 * 1. 无序号帧走 `onControl`，**不进** `onEvent`（事件列表必须保持按 seq 有序）
 * 2. 终态控制帧同样能到达（这正是「不必等轮询」的前提）
 * 3. 没注册 `onControl` 时保持原行为（不抛错、不影响后续帧）
 */

import { afterEach, describe, expect, it, vi } from 'vitest'

import { openRunStream } from '@/app/providers/sse'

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
  return new Response(stream, { status: 200, headers: { 'content-type': 'text/event-stream' } })
}

/** 拼一帧；`id` 省略即「控制帧」（与后端 `_sse_frame(seq=None)` 一致）。 */
function frame(event: string, data: unknown, id?: number): string {
  const head = id === undefined ? '' : `id: ${id}\n`
  return `${head}event: ${event}\ndata: ${JSON.stringify(data)}\n\n`
}

async function settle(times = 8): Promise<void> {
  for (let index = 0; index < times; index += 1) {
    await Promise.resolve()
    await new Promise((resolve) => setTimeout(resolve, 0))
  }
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('SSE 控制帧（无序号）', () => {
  it('turn.status 走 onControl，不进 onEvent', async () => {
    const controls: [string, Record<string, unknown>][] = []
    const seqs: (string | number)[] = []

    vi.stubGlobal(
      'fetch',
      async () =>
        sseResponse([
          frame('turn.status', { turn_id: 'turn-1', status: 'running' }),
          frame('message.final', { seq: 1, message_id: 'msg-1' }, 1),
        ]),
    )

    const handle = openRunStream('/x/events', {
      getEpoch: () => 0,
      onSnapshot: () => {},
      onEvent: (event) => seqs.push(event.seq),
      onControl: (event, payload) => controls.push([event, payload]),
    })
    await settle()
    handle.close()

    expect(controls).toEqual([['turn.status', { turn_id: 'turn-1', status: 'running' }]])
    expect(seqs).toEqual([1])
  })

  it('终态控制帧能到达（不依赖轮询）', async () => {
    const controls: [string, Record<string, unknown>][] = []

    vi.stubGlobal(
      'fetch',
      async () =>
        sseResponse([
          frame('message.final', { seq: 1, message_id: 'msg-1' }, 1),
          frame('turn.status', { turn_id: 'turn-1', status: 'succeeded' }),
        ]),
    )

    const handle = openRunStream('/x/events', {
      getEpoch: () => 0,
      onSnapshot: () => {},
      onEvent: () => {},
      onControl: (event, payload) => controls.push([event, payload]),
    })
    await settle()
    handle.close()

    expect(controls.map(([event, payload]) => `${event}:${String(payload.status)}`)).toContain(
      'turn.status:succeeded',
    )
  })

  it('没注册 onControl 时保持原行为：忽略但不断流', async () => {
    const seqs: (string | number)[] = []

    vi.stubGlobal(
      'fetch',
      async () =>
        sseResponse([
          frame('turn.status', { turn_id: 'turn-1', status: 'running' }),
          frame('message.final', { seq: 1, message_id: 'msg-1' }, 1),
        ]),
    )

    const handle = openRunStream('/x/events', {
      getEpoch: () => 0,
      onSnapshot: () => {},
      onEvent: (event) => seqs.push(event.seq),
    })
    await settle()
    handle.close()

    expect(seqs).toEqual([1])
  })
})
