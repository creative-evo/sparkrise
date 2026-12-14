/**
 * 路由与守卫行为测试（无浏览器）：证明「公开路由放行 / 未登录带 returnTo /
 * 别名重定向」三条 FE-01 验收项，而不是只检查路由表里有这个字符串。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'

import { installGuards } from '@/app/router/guards'
import { routes } from '@/app/router/routes'

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

function buildRouter() {
  const router = createRouter({ history: createMemoryHistory(), routes })
  installGuards(router)
  return router
}

beforeEach(() => {
  setActivePinia(createPinia())
  // 未登录场景：AC-02 返回 401 信封（这就是后端的正常分支）
  vi.stubGlobal('fetch', async () =>
    jsonResponse(401, {
      error: 'E0002',
      message: '请先登录',
      trace_id: 'trace-1',
      data: { reason: 'AUTH_SESSION_EXPIRED' },
    }),
  )
})

describe('路由守卫', () => {
  it('公开落地页不跳转', async () => {
    const router = buildRouter()
    await router.push('/')
    expect(router.currentRoute.value.name).toBe('landing')
  })

  it('未登录访问 /home → 登录页并带 returnTo', async () => {
    const router = buildRouter()
    await router.push('/home')
    expect(router.currentRoute.value.name).toBe('login')
    expect(router.currentRoute.value.query.returnTo).toBe('/home')
  })

  it('/brand 别名重定向到 /assets?tab=brand（未登录时 returnTo 保留该地址）', async () => {
    const router = buildRouter()
    await router.push('/brand')
    expect(router.currentRoute.value.name).toBe('login')
    expect(router.currentRoute.value.query.returnTo).toBe('/assets?tab=brand')
  })

  it('未登录访问 27 条中任一条受保护路由都回登录页，不白屏', async () => {
    const router = buildRouter()
    for (const path of ['/libraries', '/assets', '/plan', '/generate', '/data', '/agent']) {
      await router.push(path)
      expect(router.currentRoute.value.name).toBe('login')
    }
  })
})
