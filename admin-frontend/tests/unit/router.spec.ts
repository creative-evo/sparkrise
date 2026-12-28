/**
 * 路由与守卫：13 条管理路由齐备、/login 公开、未登录被送回登录页。
 *
 * 为什么单独钉 13 条：`23` §12 的 13 条是契约（40 路由 = 27 客户 + 13 管理），
 * 少一条不会有测试红，但会让「深链/返回/刷新」验收在那一页上直接失效。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'

import { routes } from '@/app/router/routes'
import { installGuards, sanitizeReturnTo } from '@/app/router/guards'

const ADMIN_ROUTE_IDS = [
  'AD-001',
  'AD-002',
  'AD-003',
  'AD-004',
  'AD-005',
  'AD-006',
  'AD-007',
  'AD-008',
  'AD-009',
  'AD-010',
  'AD-011',
  'AD-012',
  'AD-013',
]

beforeEach(() => {
  setActivePinia(createPinia())
  // 未登录：任何会话探测都 401
  vi.stubGlobal(
    'fetch',
    vi.fn(async () =>
      new Response(
        JSON.stringify({
          error: 'E0002',
          message: '请先完成平台登录',
          trace_id: 'tr-anon',
          data: { reason: 'AUTH_SESSION_EXPIRED' },
        }),
        { status: 401, headers: { 'content-type': 'application/json' } },
      ),
    ),
  )
})

afterEach(() => {
  vi.unstubAllGlobals()
})

function shell() {
  return routes[0] as unknown as {
    path: string
    children: Array<{ path: string; name?: string; meta?: { routeId?: string; public?: boolean } }>
  }
}

describe('管理端路由清单', () => {
  it('外壳下有 13 条路由，且 AD-001~013 全部出现', () => {
    const children = shell().children
    expect(children).toHaveLength(13)

    const ids = children.map((child) => child.meta?.routeId).filter(Boolean)
    expect([...ids].sort()).toEqual([...ADMIN_ROUTE_IDS].sort())
  })

  it('/login 是唯一公开路由', () => {
    const children = shell().children
    const publicOnes = children.filter((child) => child.meta?.public === true)
    expect(publicOnes.map((child) => child.name)).toEqual(['admin-login'])
  })

  it('路径与 §12 表格一致（不含客户域路径）', () => {
    const paths = shell().children.map((child) => child.path).sort()
    expect(paths).toEqual(
      [
        'login',
        'tenants',
        'policies',
        'points',
        'operations',
        'operators',
        'audit',
        'runtime',
        'models',
        'content',
        'assets',
        'integrations',
        'site',
      ].sort(),
    )
  })
})

describe('导航守卫', () => {
  it('未登录访问 /tenants → /login 且保留 returnTo', async () => {
    const router = createRouter({ history: createMemoryHistory(), routes })
    installGuards(router)

    await router.push('/tenants')
    await router.isReady()

    expect(router.currentRoute.value.path).toBe('/login')
    expect(router.currentRoute.value.query.returnTo).toBe('/tenants')
  })

  it('未登录可以直接进 /login（公开）', async () => {
    const router = createRouter({ history: createMemoryHistory(), routes })
    installGuards(router)

    await router.push('/login')
    expect(router.currentRoute.value.name).toBe('admin-login')
  })

  it('未实现的 9 条路由也受保护（不是公开页）', async () => {
    const router = createRouter({ history: createMemoryHistory(), routes })
    installGuards(router)

    await router.push('/policies')
    expect(router.currentRoute.value.path).toBe('/login')
  })

  it('returnTo 只接受站内相对路径（挡开放重定向）', () => {
    expect(sanitizeReturnTo('https://evil.example')).toBe('/tenants')
    expect(sanitizeReturnTo('//evil.example')).toBe('/tenants')
    expect(sanitizeReturnTo('/operations?view=mine')).toBe('/operations?view=mine')
  })
})
