/**
 * HTTP 传输层：只把请求发出去、把 JSON 拿回来。
 *
 * 与客户前端同构（同一套 `03` §19 信封解析），但有两处**管理端专属**差异：
 * 1. 只认 `/admin-api/v1`（console realm），不碰客户 `/api/v1`；
 * 2. `credentials: 'include'` 带的是 `__Host-sr_admin` Cookie——浏览器自动带，
 *    前端**看不到也不需要看**（HttpOnly），所以这里没有「读 Cookie」的代码。
 *
 * 这一层不认识 Pinia/会话/CSRF（`23` §1 的依赖方向：shared 不能反向 import app）。
 */

import { ApiError, fromErrorEnvelope } from './errors'

export type HttpMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'

/** 生产期同源（Nginx console 域）；开发期空串走 Vite 代理。 */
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
  data: T
}

function buildUrl(path: string, query?: Record<string, unknown>): string {
  const url = `${API_BASE}${path}`
  if (!query) {
    return url
  }
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    // 空串/undefined 视为「没给过滤条件」，不拼进 URL；
    // null 也跳过（列表接口把 null 当「不筛」）。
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

  let response: Response
  try {
    response = await fetch(buildUrl(request.path, request.query), {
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
    throw new ApiError({ kind: 'network', message: '网络异常，请检查连接后重试', cause })
  }

  const body = await readBody(response)

  if (!response.ok) {
    throw fromErrorEnvelope(body, response.status)
  }

  return { status: response.status, data: body as T }
}
