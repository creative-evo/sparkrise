/**
 * FE-07A（一）：`/invite` 的两条硬约束。
 *
 * 1. token 来自 **fragment**，且**读进内存后立刻从地址栏抹掉**（`23` §12：
 *    禁止分析 SDK / 日志 / 持久草稿收集）。这条如果失守，邀请链接转发一次
 *    就等于把「领取权」公开——比功能缺失严重得多。
 * 2. 既有账号未登录时后端回 `requires_login=true`（不是 403），页面必须给
 *    「去登录」引导，而不是显示「邀请无效」。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'

import InvitePage from '@/pages/invite/InvitePage.vue'
import { clearPendingInvitationToken } from '@/features/claim-invitation/invitation'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'

const postMock = api.post as unknown as Mock

const TOKEN = 'inv_0123456789abcdefghij'
const PASSWORD = 'correct-horse-battery'

function buildRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div>landing</div>' } },
      { path: '/login', component: { template: '<div>login</div>' } },
      { path: '/invite', component: InvitePage },
    ],
  })
}

async function mountInvite(hash: string) {
  window.location.hash = hash
  const router = buildRouter()
  await router.push('/invite')
  await router.isReady()
  const wrapper = mount(InvitePage, { global: { plugins: [router] } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  setActivePinia(createPinia())
  clearPendingInvitationToken()
  window.localStorage.clear()
  postMock.mockReset()
  window.history.replaceState(null, '', '/invite')
})

describe('/invite：token 只从 fragment 读，读完即清', () => {
  it('挂载后地址栏不再有 token，且 token 只出现在请求体里', async () => {
    postMock.mockResolvedValue({
      membership_id: 'mem-1',
      tenant_id: 't-1',
      account_name: 'alice',
      status: 'accepted',
      requires_login: false,
    })

    const wrapper = await mountInvite(`#token=${TOKEN}`)

    // 读完立刻清：地址里既没有 hash，也没有别的痕迹
    expect(window.location.hash).toBe('')
    expect(window.location.href).not.toContain(TOKEN)

    await wrapper.find('#invite-password').setValue(PASSWORD)
    await wrapper.find('#invite-confirm').setValue(PASSWORD)
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(postMock).toHaveBeenCalledTimes(1)
    expect(postMock.mock.calls[0][0]).toBe('/api/v1/account/invitation-claims')
    expect(postMock.mock.calls[0][1]).toEqual({
      token: TOKEN,
      proof_kind: 'password',
      password: PASSWORD,
    })
    // 不落持久存储（`23` §12）
    expect(window.localStorage.length).toBe(0)
    expect(wrapper.text()).toContain('邀请已领取')
  })

  it('口令不足 12 位或被二次输入不一致时，一个请求都不发', async () => {
    const wrapper = await mountInvite(`#token=${TOKEN}`)

    await wrapper.find('#invite-password').setValue('short')
    await wrapper.find('#invite-confirm').setValue('other')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(postMock).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('口令至少 12 位')
  })

  it('requires_login=true 时给「去登录」引导，且带回本页的 returnTo', async () => {
    postMock.mockResolvedValue({
      membership_id: null,
      tenant_id: 't-1',
      account_name: 'bob',
      status: 'requires_login',
      requires_login: true,
    })

    const wrapper = await mountInvite(`#token=${TOKEN}`)
    await wrapper.find('#invite-password').setValue(PASSWORD)
    await wrapper.find('#invite-confirm').setValue(PASSWORD)
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(wrapper.text()).toContain('既有账号')
    expect(wrapper.text()).toContain('bob')
    // 不能显示成「邀请无效」：这是「先登录」的正常分支
    expect(wrapper.text()).not.toContain('邀请已领取')

    const links = wrapper.findAll('a').map((a) => a.attributes('href') ?? '')
    expect(links.some((href) => /^\/login\?returnTo=(%2F|\/)invite$/.test(href))).toBe(true)
  })

  it('没有 token 时显示可恢复错误，而不是空白表单', async () => {
    const wrapper = await mountInvite('')
    expect(wrapper.text()).toContain('没有邀请凭证')
    expect(wrapper.find('#invite-password').exists()).toBe(false)
  })
})
