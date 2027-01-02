/**
 * HTTP 传输层：**只管把请求发出去、把 JSON 拿回来**。
 *
 * 这一层刻意不认识 Pinia、不认识会话、不认识 context epoch
 * （`23` §1：shared 不能 import app/router/Pinia）。
 * CSRF 头、epoch 校验、401 后的会话清理由 `app/providers/http.ts` 注入。
 *
 * 三条硬约束：
 * 1. `credentials: 'include'`——会话是**同源 HttpOnly Cookie**（`03` §1），
 *    不带就会每次 401。
 * 2. 失败响应统一是 `{error,message,trace_id,data}`（`03` §19），
 *    所以非 2xx 一律走信封解析，**不按 HTTP 状态猜语义**。
 * 3. 支持 `AbortSignal`——切范围/离开页面必须能真正取消在途请求，
 *    否则旧响应会回写到新上下文。
 * 4. **任何方法都不在这里重试**：纯读重试只有 `readRetry.ts` 一个入口，
 *    写请求超时后必须先查原单（`03` §19）。
 */

import { ApiError, fromErrorEnvelope } from './errors'

export type HttpMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'

/** 基础路径：开发期为空（同源 + Vite 代理），生产期同源。 */
const API_BASE = (import.meta.env.VITE_API_BASE ?? '').replace(/\/$/, '')

export interface TransportRequest {
  method: HttpMethod
  path: string
  query?: Record<string, unknown> | undefined
  body?: unknown
  headers?: Record<string, string> | undefined
  signal?: AbortSignal | undefined
}

export interface TransportResponse<T> {
  status: number
  headers: Headers
  data: T
}

function buildUrl(path: string, query?: Record<string, unknown>): string {
  const url = `${API_BASE}${path}`
  if (!query) {
    return url
  }
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null || value === '') {
      continue
    }
    search.append(key, String(value))
  }
  const qs = search.toString()
  return qs ? `${url}?${qs}` : url
}

async function readBody(response: Response): Promise<unknown> {
  if (response.status === 204 || response.status === 205) {
    return null
  }
  const contentType = response.headers.get('content-type') ?? ''
  if (!contentType.includes('json')) {
    const text = await response.text()
    return text === '' ? null : text
  }
  try {
    return await response.json()
  } catch {
    // 声明了 JSON 但解析失败：交给上层当「无响应体」处理，不抛裸 SyntaxError
    return null
  }
}

export async function send<T>(request: TransportRequest): Promise<TransportResponse<T>> {
  const headers: Record<string, string> = {
    Accept: 'application/json',
    ...request.headers,
  }

  let payload: BodyInit | undefined
  if (request.body !== undefined && request.body !== null) {
    headers['Content-Type'] = 'application/json'
    payload = JSON.stringify(request.body)
  }

  const url = buildUrl(request.path, request.query)

  let response: Response
  try {
    response = await fetch(url, {
      method: request.method,
      headers,
      body: payload,
      credentials: 'include',
      signal: request.signal ?? null,
    })
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === 'AbortError') {
      throw new ApiError({ kind: 'abort', message: '请求已取消', cause })
    }
    // 这里只判定失败、不重试：GET 的受控重试统一在 readRetry.ts（单入口 + 预算），
    // 写请求绝不自动重放（`03` §19：超时后必须先查原单）。
    throw new ApiError({ kind: 'network', message: '网络异常，请检查连接后重试', cause })
  }

  const body = await readBody(response)

  if (!response.ok) {
    throw fromErrorEnvelope(body, response.status)
  }

  return { status: response.status, headers: response.headers, data: body as T }
}

/** 二进制下载（成片/关键帧/字幕）：成功回 Blob，失败仍按 JSON 错误信封解析。 */
export async function sendBlob(request: TransportRequest): Promise<TransportResponse<Blob>> {
  const headers: Record<string, string> = { Accept: '*/*', ...request.headers }
  const url = buildUrl(request.path, request.query)

  let response: Response
  try {
    response = await fetch(url, {
      method: request.method,
      headers,
      credentials: 'include',
      signal: request.signal ?? null,
    })
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === 'AbortError') {
      throw new ApiError({ kind: 'abort', message: '请求已取消', cause })
    }
    throw new ApiError({ kind: 'network', message: '网络异常，请检查连接后重试', cause })
  }

  if (!response.ok) {
    const contentType = response.headers.get('content-type') ?? ''
    if (contentType.includes('json')) {
      let body: unknown = null
      try {
        body = await response.json()
      } catch {
        body = null
      }
      throw fromErrorEnvelope(body, response.status)
    }
    throw fromErrorEnvelope(await response.text().catch(() => null), response.status)
  }

  return { status: response.status, headers: response.headers, data: await response.blob() }
}
