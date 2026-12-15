/**
 * FE-01 的契约级单测：只测**容易错且后果重**的几处
 * —— returnTo 安全校验、错误信封解析、CSRF 头、`context_epoch` 丢弃旧响应。
 * 不写「组件能渲染」这种镜像测试（`23` §7 明确反对）。
 */

import { afterEach, describe, expect, it, vi } from 'vitest'

import { createApiClient } from '@/shared/api/client'
import { ApiError, fromErrorEnvelope } from '@/shared/api/errors'
import { scopedQueryKey } from '@/app/providers/query'
import { sanitizeReturnTo } from '@/shared/lib/validation'

afterEach(() => {
  vi.unstubAllGlobals()
})

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

describe('sanitizeReturnTo', () => {
  it('接受站内路径，拒绝跨站/协议/反斜杠', () => {
    expect(sanitizeReturnTo('/home?tab=1')).toBe('/home?tab=1')
    expect(sanitizeReturnTo('//evil.example.com')).toBe('/home')
    expect(sanitizeReturnTo('https://evil.example.com')).toBe('/home')
    expect(sanitizeReturnTo('/\\evil.example.com')).toBe('/home')
    expect(sanitizeReturnTo('/login?returnTo=/x')).toBe('/home')
    expect(sanitizeReturnTo(undefined)).toBe('/home')
  })
})

describe('错误信封', () => {
  it('按 code 字段与 data.reason 解析，不按 HTTP 状态猜', () => {
    // `03` §1 原文是 {code,message,data,trace_id}——键名是 code 不是 error
    const error = fromErrorEnvelope(
      {
        code: 'E0003',
        message: '无权执行该操作',
        trace_id: 'b3f1',
        data: { reason: 'AUTH_SCOPE_MISSING' },
      },
      403,
    )
    expect(error).toBeInstanceOf(ApiError)
    expect(error.code).toBe('E0003')
    expect(error.reason).toBe('AUTH_SCOPE_MISSING')
    expect(error.traceId).toBe('b3f1')
    expect(error.isForbidden).toBe(true)
  })

  it('滚动发布期兼容旧 error 键', () => {
    const error = fromErrorEnvelope(
      { error: 'E0005', message: '冲突', trace_id: 'c1', data: {} },
      409,
    )
    expect(error.code).toBe('E0005')
  })

  it('业务码 E3002 不被吞成通用错误', () => {
    const error = fromErrorEnvelope(
      { code: 'E3002', message: '可用点数不足', trace_id: 'd1', data: {} },
      409,
    )
    expect(error.code).toBe('E3002')
  })

  it('残缺信封不抛二次异常', () => {
    const error = fromErrorEnvelope('<html>502</html>', 502)
    expect(error.code).toBe('NETWORK')
    expect(error.httpStatus).toBe(502)
    // 兜底文案是人话：既不含错误码也不含「追踪编号」（页面不展示内部标识）
    expect(error.message).toContain('请稍后重试')
    expect(error.message).not.toContain('追踪编号')
  })
})

describe('createApiClient', () => {
  it('写请求带 X-CSRF-Token 与 Idempotency-Key，读请求不带', async () => {
    const seen: Array<Record<string, string>> = []
    vi.stubGlobal('fetch', async (_url: string, init: RequestInit) => {
      seen.push(init.headers as Record<string, string>)
      return jsonResponse(200, { ok: true })
    })

    const client = createApiClient({
      getCsrfToken: () => 'csrf-plain',
      getContextEpoch: () => 1,
    })

    await client.get('/api/v1/account/context')
    await client.post('/api/v1/account/context-selections', {}, { idempotencyKey: 'k-1' })

    expect(seen[0]?.['X-CSRF-Token']).toBeUndefined()
    expect(seen[1]?.['X-CSRF-Token']).toBe('csrf-plain')
    expect(seen[1]?.['Idempotency-Key']).toBe('k-1')
    expect(seen[1]?.['Content-Type']).toBe('application/json')
  })

  it('epoch 在请求期间变化时丢弃响应（防旧响应覆盖新库）', async () => {
    let epoch = 7
    vi.stubGlobal('fetch', async () => {
      epoch = 8 // 模拟：请求在途时用户切了库
      return jsonResponse(200, { tenant_id: 'old-tenant' })
    })

    const client = createApiClient({
      getCsrfToken: () => null,
      getContextEpoch: () => epoch,
    })

    await expect(client.get('/api/v1/account/context')).rejects.toMatchObject({
      code: 'STALE_RESPONSE',
    })
  })

  it('401 触发 onUnauthenticated 回调', async () => {
    vi.stubGlobal('fetch', async () =>
      jsonResponse(401, {
        error: 'E0002',
        message: '请先登录',
        trace_id: 'aa',
      }),
    )
    const onUnauthenticated = vi.fn()
    const client = createApiClient({
      getCsrfToken: () => null,
      getContextEpoch: () => 0,
      onUnauthenticated,
    })

    await expect(client.get('/api/v1/account/context')).rejects.toBeInstanceOf(ApiError)
    expect(onUnauthenticated).toHaveBeenCalledTimes(1)
  })
})

describe('scopedQueryKey', () => {
  it('包含范围与 epoch，切库后不命中旧缓存', () => {
    const base = {
      realm: 'customer',
      accountId: 'a1',
      tenantId: 't1',
      workspaceId: null,
      libraryId: 'l1',
    }
    const a = scopedQueryKey({ ...base, epoch: 1 }, 'asset', 'list')
    const b = scopedQueryKey({ ...base, epoch: 2 }, 'asset', 'list')
    expect(a).not.toEqual(b)
    expect(a).toContain('epoch:1')
  })
})
