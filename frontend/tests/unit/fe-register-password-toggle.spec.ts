/**
 * 口令框「小眼睛」：默认掩码，点一下显示明文，再点回掩码；两个框互相独立。
 *
 * 注册页与邀请页（都要用户自己设口令）共用 `PasswordInput`，两处一起钉住，
 * 免得以后有人把某一边改回裸 `type="password"`。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { queryClient } from '@/app/providers/query'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'
import { clearPendingInvitationToken } from '@/features/claim-invitation/invitation'
import RegisterPage from '@/pages/login/RegisterPage.vue'
import InvitePage from '@/pages/invite/InvitePage.vue'

const postMock = api.post as unknown as Mock

function makeRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div />' } },
      { path: '/login', name: 'login', component: { template: '<div />' } },
      { path: '/register', name: 'register', component: RegisterPage },
      { path: '/invite', component: InvitePage },
    ],
  })
}

async function mountAt(path: string, component: unknown) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const router = makeRouter()
  await router.push(path)
  await router.isReady()
  const wrapper = mount(component as never, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  return wrapper
}

/** 小眼睛按钮：用 `aria-controls` 反查，顺带把这条 a11y 接线也测到。 */
function toggleOf(wrapper: ReturnType<typeof mount>, inputId: string) {
  return wrapper.find(`[aria-controls="${inputId}"]`)
}

beforeEach(() => {
  queryClient.clear()
  postMock.mockReset()
  clearPendingInvitationToken()
  window.history.replaceState(null, '', '/')
  vi.spyOn(console, 'warn').mockImplementation(() => undefined)
})

describe('/register 口令可见性切换', () => {
  it('两个框初始都是掩码，小眼睛是 button 且带可读 aria-label', async () => {
    const wrapper = await mountAt('/register', RegisterPage)

    for (const id of ['register-password', 'register-confirm']) {
      const input = wrapper.find(`#${id}`)
      expect(input.attributes('type')).toBe('password')
      // 原有属性不变
      expect(input.attributes('autocomplete')).toBe('new-password')
      expect(input.classes()).toContain('sr-input')

      const toggle = toggleOf(wrapper, id)
      expect(toggle.exists()).toBe(true)
      expect(toggle.attributes('type')).toBe('button')
      expect(toggle.attributes('aria-label')).toBe('显示口令')
    }
    wrapper.unmount()
  })

  it('点击显示明文、再点回掩码，且输入值不受影响', async () => {
    const wrapper = await mountAt('/register', RegisterPage)
    const password = wrapper.find('#register-password')
    await password.setValue('a-very-long-pass-1')

    await toggleOf(wrapper, 'register-password').trigger('click')
    expect(password.attributes('type')).toBe('text')
    expect(toggleOf(wrapper, 'register-password').attributes('aria-label')).toBe('隐藏口令')
    expect((password.element as HTMLInputElement).value).toBe('a-very-long-pass-1')

    await toggleOf(wrapper, 'register-password').trigger('click')
    expect(password.attributes('type')).toBe('password')
    expect(toggleOf(wrapper, 'register-password').attributes('aria-label')).toBe('显示口令')
    expect((password.element as HTMLInputElement).value).toBe('a-very-long-pass-1')
    wrapper.unmount()
  })

  it('两个开关互相独立：只点确认框，口令框仍是掩码', async () => {
    const wrapper = await mountAt('/register', RegisterPage)

    await toggleOf(wrapper, 'register-confirm').trigger('click')
    expect(wrapper.find('#register-confirm').attributes('type')).toBe('text')
    expect(wrapper.find('#register-password').attributes('type')).toBe('password')

    await toggleOf(wrapper, 'register-password').trigger('click')
    expect(wrapper.find('#register-password').attributes('type')).toBe('text')

    // 关掉确认框的明文，口令框不受影响
    await toggleOf(wrapper, 'register-confirm').trigger('click')
    expect(wrapper.find('#register-confirm').attributes('type')).toBe('password')
    expect(wrapper.find('#register-password').attributes('type')).toBe('text')
    wrapper.unmount()
  })

  it('提交中：输入框与小眼睛都禁用', async () => {
    postMock.mockReturnValue(new Promise(() => undefined)) // 挂起，停在 submitting
    const wrapper = await mountAt('/register', RegisterPage)

    await wrapper.find('#register-account').setValue('xingye')
    await wrapper.find('#register-password').setValue('a-very-long-pass-1')
    await wrapper.find('#register-confirm').setValue('a-very-long-pass-1')
    await wrapper.find('#register-tenant').setValue('星野咖啡')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(wrapper.find('#register-password').attributes('disabled')).toBeDefined()
    expect(toggleOf(wrapper, 'register-password').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })
})

describe('/invite 设置口令同样可切换明文', () => {
  it('两个框默认掩码，点击后各自切换且互不影响', async () => {
    window.location.hash = '#token=inv_0123456789abcdefghij'
    const wrapper = await mountAt('/invite', InvitePage)

    for (const id of ['invite-password', 'invite-confirm']) {
      expect(wrapper.find(`#${id}`).attributes('type')).toBe('password')
      expect(toggleOf(wrapper, id).attributes('aria-label')).toBe('显示口令')
    }

    await toggleOf(wrapper, 'invite-password').trigger('click')
    expect(wrapper.find('#invite-password').attributes('type')).toBe('text')
    expect(wrapper.find('#invite-confirm').attributes('type')).toBe('password')
    wrapper.unmount()
  })
})
