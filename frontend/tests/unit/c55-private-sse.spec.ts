import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import { openRunStream } from '@/app/providers/sse'

const encode = new TextEncoder()
function response(text: string) {
  return new Response(new ReadableStream({ start(c) { c.enqueue(encode.encode(text)); c.close() } }),
    { headers: { 'content-type': 'text/event-stream' } })
}
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

describe('C55 private cursor and bounded lifecycle', () => {
  it('keeps opaque id in headers and uint64 sequence without Number conversion', async () => {
    const events: unknown[] = []
    const fetcher = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => response('id: pe1.new.body.mac\nevent: message.final\ndata: {"seq":"18446744073709551615","data":{"content_text":"visible"}}\n\nevent: run.snapshot\ndata: {"status":"succeeded","terminal":true}\n\n'))
    vi.stubGlobal('fetch', fetcher)
    const h = openRunStream('/private', { resumeCursor: 'pe1.old.body.mac', getEpoch: () => 0,
      onSnapshot() {}, onEvent: e => events.push(e) })
    await flushPromises()
    expect(new Headers(fetcher.mock.calls[0]?.[1]?.headers).get('Last-Event-ID')).toBe('pe1.old.body.mac')
    expect(events).toMatchObject([{ seq: '18446744073709551615', payload: { content_text: 'visible' } }])
    expect(h.lastSeq).toBe('18446744073709551615'); h.close()
  })

  it('shares one finite retry window across repeated reset and snapshot refresh', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
    const fetcher = vi.fn(async () => response('event: reset\ndata: {"schema_version":"private-reset.v1","reason":"HISTORY_GONE"}\n\n'))
    const refresh = vi.fn(async () => ({ cursor: 'pe1.fresh.body.mac' })), fatal = vi.fn()
    vi.stubGlobal('fetch', fetcher)
    const h = openRunStream('/private', { resumeCursor: 'pe1.old.body.mac', refreshCursor: refresh,
      retryDelaysMs: [1], getEpoch: () => 0, onSnapshot() {}, onEvent() {}, onFatal: fatal })
    await flushPromises()
    for (let i=0;i<20;i++) { await vi.advanceTimersByTimeAsync(2); await flushPromises() }
    expect(fetcher).toHaveBeenCalledTimes(9)
    expect(refresh).toHaveBeenCalledTimes(8)
    expect(fatal).toHaveBeenCalledOnce()
    const count=fetcher.mock.calls.length
    await vi.advanceTimersByTimeAsync(180000)
    expect(fetcher).toHaveBeenCalledTimes(count);h.close()
  })

  it('does not repair forbidden cursor by refreshing or reconnecting', async () => {
    const fetcher=vi.fn(async () => new Response(JSON.stringify({code:'E0003',message:'denied',data:{},trace_id:'t'}),{status:403,headers:{'content-type':'application/json'}}))
    const refresh=vi.fn(),fatal=vi.fn();vi.stubGlobal('fetch',fetcher)
    const h=openRunStream('/private',{resumeCursor:'pe1.bad.body.mac',refreshCursor:refresh,getEpoch:()=>0,onSnapshot(){},onEvent(){},onFatal:fatal})
    await flushPromises()
    expect(fatal).toHaveBeenCalledOnce();expect(fetcher).toHaveBeenCalledOnce();expect(refresh).not.toHaveBeenCalled();h.close()
  })
})
