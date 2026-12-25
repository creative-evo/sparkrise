/** Source-backed SSE: opaque private cursors remain in this instance's RAM. */
import { ApiError, fromErrorEnvelope } from '@/shared/api/errors'
import type { Revision } from '@/shared/api/types'

type Seq = string | number
export interface RunStreamEvent { seq: Seq; type: string; payload: unknown; occurredAt: string | null; traceId: string | null }
export interface RunStreamSnapshot {
  status: string; owner_service?: string; run_id?: string; run_type?: string | null
  stage?: string | null; progress?: number; error_code?: string | null; terminal?: boolean
  last_event_seq?: Seq; revision?: Revision; created_at?: string | null; updated_at?: string | null
}
export type RunStreamConnection = { state: 'connecting' } | { state: 'open' } | { state: 'closed' }
  | { state: 'reconnecting'; attempt: number; delayMs: number; reason: 'network' | 'eof' }
export interface RunStreamOptions {
  lastEventSeq?: Seq
  resumeCursor?: string
  refreshCursor?: () => Promise<{ cursor: string; lastEventSeq?: Seq }>
  getEpoch: () => number
  onSnapshot: (snapshot: RunStreamSnapshot) => void
  onEvent: (event: RunStreamEvent) => void
  onControl?: (event: string, payload: Record<string, unknown>) => void
  onGap?: (expected: Seq, received: Seq) => void
  onReset?: () => void
  onActivity?: () => void
  onConnection?: (connection: RunStreamConnection) => void
  onFatal?: (error: ApiError) => void
  retryDelaysMs?: readonly number[]
}
export interface RunStreamHandle { close: () => void; readonly lastSeq: Seq }
const RETRIES = [1000, 2000, 4000, 8000, 15000]
const TERMINAL = new Set([400, 401, 403, 404, 405, 422])
function sequence(value: unknown): bigint | null {
  if (typeof value === 'number' && (!Number.isSafeInteger(value) || value < 0)) return null
  const text = String(value)
  return /^(0|[1-9][0-9]{0,19})$/.test(text) && BigInt(text) <= 18446744073709551615n ? BigInt(text) : null
}
function object(data: string): Record<string, unknown> | null {
  try { const value: unknown = JSON.parse(data); return value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null }
  catch { return null }
}

export function openRunStream(url: string, options: RunStreamOptions): RunStreamHandle {
  const epoch = options.getEpoch()
  let lastSeq: Seq = options.lastEventSeq ?? 0
  let numeric = options.lastEventSeq === undefined && options.resumeCursor ? null : sequence(lastSeq)
  let cursor = options.resumeCursor ?? String(lastSeq)
  let stopped = false, terminal = false, running = false, refresh = false, resumePending = false
  let attempt = 0, windowStart = Date.now(), stableSince: number | null = null
  let idleActivity: (() => void) | null = null
  let ctrl: AbortController | null = null
  let timer: ReturnType<typeof setTimeout> | null = null
  const stale = () => options.getEpoch() !== epoch
  const hidden = () => typeof document !== 'undefined' && document.visibilityState === 'hidden'
  function clearTimer() { if (timer !== null) clearTimeout(timer); timer = null }
  function stop() {
    stopped = true; clearTimer(); ctrl?.abort()
    if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', visibility)
  }
  function fatal(error: ApiError) { stop(); options.onConnection?.({ state: 'closed' }); options.onFatal?.(error) }
  function activity() {
    const now = Date.now()
    stableSince ??= now
    if (now - stableSince >= 30000) { attempt = 0; windowStart = now }
    idleActivity?.()
    options.onActivity?.()
  }
  function schedule(reason: 'network' | 'eof', serverDelay = 0) {
    if (stopped || stale() || terminal || hidden()) return
    stableSince = null
    if (attempt >= 8 || Date.now() - windowStart >= 120000 || serverDelay > 60000) {
      fatal(new ApiError({ kind: 'network', message: '实时连接恢复已暂停，请手动刷新' })); return
    }
    const delays = options.retryDelaysMs ?? RETRIES
    const local = Math.min(15000, delays[Math.min(attempt, delays.length - 1)] ?? 1000)
    const delayMs = Math.max(serverDelay, Math.round(local * (0.8 + Math.random() * 0.2)))
    attempt += 1
    options.onConnection?.({ state: 'reconnecting', attempt, delayMs, reason })
    clearTimer()
    timer = setTimeout(() => { timer = null; if (Date.now() - windowStart >= 120000) fatal(new ApiError({ kind: 'network', message: '恢复窗口已到期，请手动刷新' })); else void run() }, delayMs)
  }
  function visibility() {
    if (hidden()) { clearTimer(); ctrl?.abort(); stableSince = null; return }
    if (stopped || stale() || terminal) return
    windowStart = Date.now(); attempt = 0
    if (running) resumePending = true
    else void run()
  }
  function handle(raw: string) {
    if (raw.startsWith(':') && raw.split('\n').every(line => !line || line.startsWith(':'))) { activity(); return }
    let id: string | null = null, name = 'message'
    const data: string[] = []
    for (const line of raw.split(/\r?\n/)) {
      const colon = line.indexOf(':'); if (colon < 0 || line.startsWith(':')) continue
      const field = line.slice(0, colon), value = line.slice(colon + 1).replace(/^ /, '')
      if (field === 'id' && !value.includes('\0')) id = value
      if (field === 'event') name = value
      if (field === 'data') data.push(value)
    }
    const body = object(data.join('\n')); if (!body) return
    if (name === 'reset') {
      options.onReset?.(); if (!options.refreshCursor) { stop(); return }; refresh = true; ctrl?.abort(); return
    }
    if (name === 'run.snapshot' && typeof body.status === 'string') {
      activity(); options.onSnapshot(body as unknown as RunStreamSnapshot)
      if (numeric === null && sequence(body.last_event_seq) !== null) { numeric = sequence(body.last_event_seq); lastSeq = String(body.last_event_seq) }
      if (body.terminal === true) terminal = true
      return
    }
    const seq = sequence(body.seq ?? (options.resumeCursor ? undefined : id))
    if (seq === null) { options.onControl?.(name, body); return }
    if (numeric !== null && seq <= numeric) return
    if (numeric !== null && seq !== numeric + 1n) {
      options.onGap?.(String(numeric + 1n), String(seq)); if (!options.refreshCursor) { stop(); return }; refresh = true; ctrl?.abort(); return
    }
    // Private MAC verification and contiguity are enforced by the source server.
    // Never parse an opaque id into a number, or advance without its new cursor.
    if (options.resumeCursor && (!id || !id.startsWith('pe1.'))) { refresh = true; ctrl?.abort(); return }
    numeric = seq; lastSeq = typeof body.seq === 'number' ? body.seq : String(seq)
    cursor = id ?? String(seq)
    activity()
    options.onEvent({ seq: lastSeq, type: name, payload: body.data ?? body.payload ?? null,
      occurredAt: typeof body.occurred_at === 'string' ? body.occurred_at : null,
      traceId: typeof body.trace_id === 'string' ? body.trace_id : null })
  }
  async function run() {
    if (running || stopped || stale() || hidden() || terminal) return
    running = true
    ctrl = new AbortController()
    let reader: ReadableStreamDefaultReader<Uint8Array> | undefined
    let idle: ReturnType<typeof setTimeout> | null = null
    const armIdle = () => { if (idle !== null) clearTimeout(idle); idle = setTimeout(() => ctrl?.abort(), 45000) }
    try {
      if (refresh) {
        if (!options.refreshCursor) { fatal(new ApiError({ kind: 'network', message: '请刷新页面恢复事件快照' })); return }
        const fresh = await options.refreshCursor()
        if (stopped || stale() || hidden()) return
        cursor = fresh.cursor; numeric = fresh.lastEventSeq === undefined ? null : sequence(fresh.lastEventSeq)
        lastSeq = fresh.lastEventSeq ?? 0; refresh = false
      }
      const response = await fetch(url, { credentials: 'include', cache: 'no-store', signal: ctrl.signal,
        headers: { Accept: 'text/event-stream', 'Last-Event-ID': cursor } })
      if (stopped || stale() || hidden()) { await response.body?.cancel(); return }
      if (!response.ok) {
        let body: unknown = null; try { body = await response.json() } catch { /* safe error */ }
        const error = fromErrorEnvelope(body, response.status)
        if (TERMINAL.has(response.status)) { fatal(error); return }
        const value = response.headers.get('retry-after')
        const seconds = value && /^\d+$/.test(value) ? Number(value) : value ? Math.max(0, (Date.parse(value) - Date.now()) / 1000) : 0
        schedule('network', Number.isFinite(seconds) ? seconds * 1000 : 0); return
      }
      if (!response.headers.get('content-type')?.includes('text/event-stream')) throw new Error('invalid stream')
      options.onConnection?.({ state: 'open' })
      reader = response.body?.getReader(); if (!reader) throw new Error('missing stream')
      idleActivity = armIdle
      armIdle()
      const decoder = new TextDecoder('utf-8', { fatal: true })
      let buffer = ''
      while (!stopped && !terminal && !stale() && !hidden() && !refresh) {
        const { done, value } = await reader.read(); if (done) break
        buffer += decoder.decode(value, { stream: true })
        if (buffer.length > 262144) throw new Error('oversized stream')
        let index: number
        while ((index = buffer.indexOf('\n\n')) >= 0) {
          const raw = buffer.slice(0, index); buffer = buffer.slice(index + 2)
          handle(raw)
          if (stopped || terminal || refresh || stale()) break
        }
      }
      if (terminal) { stop(); options.onConnection?.({ state: 'closed' }) }
      else schedule('eof')
    } catch {
      if (!stopped && !stale() && !hidden()) schedule('network')
    } finally {
      idleActivity = null
      if (idle !== null) clearTimeout(idle)
      try { await reader?.cancel() } catch { /* already closed */ }
      reader?.releaseLock()
      running = false
      if (resumePending) { resumePending = false; void run() }
    }
  }
  if (typeof document !== 'undefined') document.addEventListener('visibilitychange', visibility)
  options.onConnection?.({ state: 'connecting' }); void run()
  return { close: stop, get lastSeq() { return lastSeq } }
}

/**
 * 按帧合并：流式文本逐 token 触发 Vue 重渲染会把主线程打满，
 * 一帧内到达的增量合并成一次状态更新即可（`23` §5 第 5 条）。
 */
export function createFrameBatcher<T>(
  apply: (batch: T[]) => void,
  schedule: (callback: () => void) => unknown = defaultFrameSchedule,
): { push: (item: T) => void; flush: () => void; cancel: () => void } {
  let pending: T[] = []
  let scheduled = false

  const flush = () => {
    scheduled = false
    if (pending.length === 0) {
      return
    }
    const batch = pending
    pending = []
    apply(batch)
  }

  return {
    push(item: T) {
      pending.push(item)
      if (!scheduled) {
        scheduled = true
        schedule(flush)
      }
    },
    flush,
    cancel() {
      pending = []
      scheduled = false
    },
  }
}

/** 优先 `requestAnimationFrame`；没有（如 jsdom 未开 pretendToBeVisual）就退到 16ms 定时。 */
function defaultFrameSchedule(callback: () => void): unknown {
  if (typeof requestAnimationFrame === 'function') {
    return requestAnimationFrame(() => callback())
  }
  return setTimeout(callback, 16)
}
