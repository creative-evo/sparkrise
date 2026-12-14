/**
 * AD-001 登录页：503「OIDC 未配置」必须如实显示，且**不存在**口令表单。
 *
 * 这两条一起测是因为它们是同一个设计要求的两面（`23` §12 AD-001）：
 * 不自研口令表单 + 未接线 IdP 时明确拒绝，而不是伪造一个登录成功。
 */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'

import AdminLoginPage from '@/pages/login/AdminLoginPage.vue'
import { routes } from '@/app/router/routes'

beforeAll(() => {
  // jsdom 没实现 <dialog> 方法（本页不直接用 Dialog，但 Shell/路由可能间接用到）
  const proto = HTMLDialogElement.prototype as unknown as Record<string, unknown>
  proto.showModal ??= function showModal(this: HTMLDialogElement) {
    this.setAttribute('open', '')
  }
  proto.close ??= function close(this: HTMLDialogElement) {
    this.removeAttribute('open')
  }
})

beforeEach(() => {
  setActivePinia(createPinia())
})

afterEach(() => {
  vi.unstubAllGlobals()
})

function stubOidcNotConfigured() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () =>
      new Response(
        JSON.stringify({
          error: 'E0007',
          message: '平台单点登录未启用：需要先配置受信 OIDC IdP（issuer/JWKS/client 凭据）与 MFA 通道',
          trace_id: 'tr-oidc',
          data: { reason: 'NOT_IMPLEMENTED' },
        }),
        { status: 503, headers: { 'content-type': 'application/json' } },
      ),
    ),
  )
}

async function mountLogin() {
  const router = createRouter({ history: createMemoryHistory(), routes })
  await router.push('/login')
  await router.isReady()

  const wrapper = mount(AdminLoginPage, {
    global: { plugins: [createPinia(), router] },
  })
  await flushPromises()
  return wrapper
}

describe('AD-001 平台登录', () => {
  it('MG-01 返回 503 时显示「OIDC 登录未配置」并给出追踪号', async () => {
    stubOidcNotConfigured()
    const wrapper = await mountLogin()

    expect(wrapper.text()).toContain('OIDC 登录未配置')
    expect(wrapper.text()).toContain('issuer / JWKS / client')
    expect(wrapper.text()).toContain('tr-oidc')
    wrapper.unmount()
  })

  it('不自研口令表单：页面没有口令输入框，也没有本地登录提交', async () => {
    stubOidcNotConfigured()
    const wrapper = await mountLogin()

    expect(wrapper.find('input[type="password"]').exists()).toBe(false)
    expect(wrapper.findAll('input')).toHaveLength(0)
    wrapper.unmount()
  })

  it('未配置时给出「重新检查配置」而不是假登录按钮', async () => {
    stubOidcNotConfigured()
    const wrapper = await mountLogin()

    const texts = wrapper.findAll('button').map((button) => button.text())
    expect(texts).toContain('重新检查配置')
    wrapper.unmount()
  })
})
