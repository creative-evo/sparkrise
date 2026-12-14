/**
 * 后台会话 store：MG-03 恢复、CSRF 内存化、realm 分流。
 *
 * 重点不是「能不能读到数据」，而是三条容易静默出错的性质：
 * 1. CSRF 明文只在内存（不落 localStorage）——XSS 拿不到的才算真凭据；
 * 2. 客户会话（AUTH_REALM_MISMATCH）必须单独标记，不能当成普通掉线；
 * 3. roles 与会话一起恢复，但**不作为授权依据**（页面用 capabilities/actions）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { useAdminSessionStore } from '@/app/providers/admin-session'

function stubJson(body: unknown, status = 200) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () =>
      new Response(JSON.stringify(body), {
        status,
        headers: { 'content-type': 'application/json' },
      }),
    ),
  )
}

const SESSION_VIEW = {
  realm: 'platform_admin',
  operator: {
    operator_id: 'op_1',
    display_name: '运维甲',
    role_codes: ['platform_ops'],
    permission_version: '7',
    capabilities: ['session.read', 'tenant.read', 'operation.read'],
  },
  authenticated_at: '2026-12-11T08:00:00+00:00',
  idle_expires_at: '2026-12-11T08:30:00+00:00',
  absolute_expires_at: '2026-12-11T12:00:00+00:00',
  mfa_within_window: true,
  csrf_token: 'csrf-plain',
}

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('admin session store', () => {
  it('MG-03 恢复会话：岗位、能力、CSRF 都来自服务端', async () => {
    stubJson(SESSION_VIEW)
    const session = useAdminSessionStore()

    const ok = await session.loadSession()

    expect(ok).toBe(true)
    expect(session.isAuthenticated).toBe(true)
    expect(session.state.operatorId).toBe('op_1')
    expect(session.state.roles).toEqual(['platform_ops'])
    expect(session.state.permissionVersion).toBe(7)
    expect(session.hasCapability('tenant.read')).toBe(true)
    expect(session.hasCapability('ledger.read')).toBe(false)
    expect(session.csrfToken).toBe('csrf-plain')
  })

  it('CSRF 只存内存，不写 localStorage/sessionStorage', async () => {
    stubJson(SESSION_VIEW)
    const session = useAdminSessionStore()
    await session.loadSession()

    expect(session.csrfToken).toBe('csrf-plain')
    expect(localStorage.length).toBe(0)
    expect(sessionStorage.length).toBe(0)
  })

  it('旧会话解不出 CSRF 时，writeCredentialsMissing 为真（提示重新登录，而不是假装能写）', async () => {
    stubJson({ ...SESSION_VIEW, csrf_token: null })
    const session = useAdminSessionStore()
    await session.loadSession()

    expect(session.isAuthenticated).toBe(true)
    expect(session.csrfToken).toBeNull()
    expect(session.writeCredentialsMissing).toBe(true)
  })

  it('客户会话 → AUTH_REALM_MISMATCH：标记 realmMismatch，提示「这是管理端」', async () => {
    stubJson(
      {
        error: 'E0002',
        message: '客户会话不能访问管理端',
        trace_id: 'tr-9',
        data: { reason: 'AUTH_REALM_MISMATCH' },
      },
      401,
    )
    const session = useAdminSessionStore()

    const ok = await session.loadSession()

    expect(ok).toBe(false)
    expect(session.isAuthenticated).toBe(false)
    expect(session.realmMismatch).toBe(true)
    expect(session.lastError).toContain('管理端')
  })

  it('普通过期（AUTH_SESSION_EXPIRED）不算 realm 错误', async () => {
    stubJson(
      {
        error: 'E0002',
        message: '后台会话已过期，请重新登录',
        trace_id: 'tr-10',
        data: { reason: 'AUTH_SESSION_EXPIRED' },
      },
      401,
    )
    const session = useAdminSessionStore()

    const ok = await session.loadSession()

    expect(ok).toBe(false)
    expect(session.realmMismatch).toBe(false)
  })
})
