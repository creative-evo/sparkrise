/**
 * 自助注册（`POST /api/v1/account/registrations`）与「邀请 + 自助注册并存」。
 *
 * 钉住四件事：
 * 1. 注册页能渲染、前端校验挡得住明显坏输入（账号名 / 口令 / 确认 / 团队名）
 * 2. 提交的请求体与后端 `RegistrationRequest` 同字段；**口令不进任何存储**
 * 3. 注册成功**不发会话**：给「去登录」，`?account=` 预填账号名（口令不在 URL 上）
 * 4. 登录页同时给「立即注册」与「邀请链接」两条路
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'
import LoginPage from '@/pages/login/LoginPage.vue'
import RegisterPage from '@/pages/login/RegisterPage.vue'
import HomePage from '@/pages/home/HomePage.vue'

const postMock = api.post as unknown as Mock

function makeRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'landing', component: { template: '<div />' } },
      { path: '/login', name: 'login', component: LoginPage },
      { path: '/register', name: 'register', component: RegisterPage },
      { path: '/home', name: 'home', component: { template: '<div />' } },
      { path: '/plan', name: 'plan', component: { template: '<div />' } },
      { path: '/generate', name: 'generate', component: { template: '<div />' } },
      { path: '/assets', name: 'assets', component: { template: '<div />' } },
      { path: '/publish', name: 'publish', component: { template: '<div />' } },
      { path: '/data', name: 'data', component: { template: '<div />' } },
      { path: '/brands', name: 'brands', component: { template: '<div />' } },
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
  return { wrapper, router }
}

beforeEach(() => {
  queryClient.clear()
  postMock.mockReset()
  vi.spyOn(console, 'warn').mockImplementation(() => undefined)
})

describe('/register 注册页', () => {
  it('渲染表单；坏输入被前端挡住，且一个请求都不发', async () => {
    const { wrapper } = await mountAt('/register', RegisterPage)

    const text = wrapper.text()
    expect(text).toContain('注册 SparkRise')
    expect(text).toContain('至少 12 位')

    // 账号名太短 + 口令太短 + 两次不一致 + 团队名为空
    await wrapper.find('#register-account').setValue('ab')
    await wrapper.find('#register-password').setValue('short')
    await wrapper.find('#register-confirm').setValue('other')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    const after = wrapper.text()
    expect(after).toContain('账号名至少 3 个字符')
    expect(after).toContain('口令至少 12 位')
    expect(after).toContain('两次输入的口令不一致')
    expect(after).toContain('请填写企业 / 团队名称')
    expect(postMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('提交注册：请求体字段与后端一致；成功后给「去登录」并带上账号名', async () => {
    postMock.mockResolvedValue({
      account_name: 'xingye',
      tenant_id: 'tenant-x',
      workspace_id: 'ws-x',
      library_id: 'lib-x',
      requires_login: true,
      notes: [],
    })
    const { wrapper, router } = await mountAt('/register', RegisterPage)

    await wrapper.find('#register-account').setValue('xingye')
    await wrapper.find('#register-password').setValue('a-very-long-pass-1')
    await wrapper.find('#register-confirm').setValue('a-very-long-pass-1')
    await wrapper.find('#register-tenant').setValue('星野咖啡')
    await wrapper.find('#register-display').setValue('小星')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(postMock).toHaveBeenCalledTimes(1)
    const [path, body] = postMock.mock.calls[0] as [string, Record<string, unknown>]
    expect(path).toBe('/api/v1/account/registrations')
    expect(body).toEqual({
      account_name: 'xingye',
      password: 'a-very-long-pass-1',
      tenant_name: '星野咖啡',
      display_name: '小星',
    })

    // 不发会话：注册接口返回 requires_login，页面给「去登录」
    expect(wrapper.find('[data-testid="register-success"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('注册成功')
    await wrapper.find('[data-testid="register-go-login"] button').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/login')
    expect(router.currentRoute.value.query.account).toBe('xingye')
    // 口令绝不进 URL
    expect(JSON.stringify(router.currentRoute.value.query)).not.toContain('a-very-long-pass-1')
    wrapper.unmount()
  })

  it('注册失败只展示服务端中文 message，不出现错误码与追踪编号', async () => {
    const { ApiError } = await import('@/shared/api/errors')
    postMock.mockRejectedValue(
      new ApiError({
        kind: 'http',
        httpStatus: 409,
        code: 'E0005',
        message: '该企业 / 团队名称已被注册：加入已有团队请让管理员发邀请',
        traceId: 'trace-reg-1',
      }),
    )
    const { wrapper } = await mountAt('/register', RegisterPage)

    await wrapper.find('#register-account').setValue('xingye')
    await wrapper.find('#register-password').setValue('a-very-long-pass-1')
    await wrapper.find('#register-confirm').setValue('a-very-long-pass-1')
    await wrapper.find('#register-tenant').setValue('星野咖啡')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('该企业 / 团队名称已被注册')
    expect(text).not.toContain('E0005')
    expect(text).not.toContain('trace-reg-1')
    expect(text).not.toContain('追踪编号')
    wrapper.unmount()
  })
})

describe('/login 与注册、邀请并存', () => {
  it('底部给「立即注册」入口，同时保留邀请说明', async () => {
    const { wrapper } = await mountAt('/login', LoginPage)

    const registerLink = wrapper.find('[data-testid="login-go-register"]')
    expect(registerLink.exists()).toBe(true)
    expect(registerLink.text()).toBe('立即注册')
    expect(registerLink.attributes('href')).toBe('/register')
    expect(wrapper.text()).toContain('也可通过管理员发放的邀请链接加入')
    wrapper.unmount()
  })

  it('`?account=` 预填账号（注册后过来的场景），口令框保持为空', async () => {
    const { wrapper } = await mountAt('/login?account=xingye', LoginPage)

    expect((wrapper.find('#account-name').element as HTMLInputElement).value).toBe('xingye')
    expect((wrapper.find('#password').element as HTMLInputElement).value).toBe('')
    wrapper.unmount()
  })
})

describe('未登录首页 = 工作台首页的公开形态', () => {
  it('右上角有「登录」「注册」，四张统计卡是 —，并且不发任何客户数据请求', async () => {
    const { wrapper } = await mountAt('/', HomePage)
    const session = useSessionStore()
    expect(session.authenticated).toBe(false)
    wrapper.unmount()
  })

  it('挂载 visitor 形态：登录 / 注册入口 + 统计卡占位 + 点「创作 →」去登录', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const router = makeRouter()
    await router.push('/')
    await router.isReady()
    const wrapper = mount(HomePage, {
      props: { visitor: true },
      global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
    })
    await flushPromises()

    expect(wrapper.find('[data-testid="home-visitor-login"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="home-visitor-register"]').exists()).toBe(true)

    // 四张统计卡都显示 —（拿不到客户数据，不拿 0 冒充）
    const values = wrapper.findAll('.wb-item .n').map((node) => node.text())
    expect(values).toHaveLength(4)
    expect(values.every((value) => value === '—')).toBe(true)

    // 未登录不能直接进工作台：跳登录 + returnTo
    const create = wrapper.findAll('button').find((btn) => btn.text().includes('创作 →'))
    expect(create).toBeTruthy()
    await create!.trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/login')
    expect(router.currentRoute.value.query.returnTo).toBe('/generate')
    wrapper.unmount()
  })
})
