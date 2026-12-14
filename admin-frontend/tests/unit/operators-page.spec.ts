/**
 * AD-006 平台人员：三态 + 游标分页 + 「不自助注册」。
 *
 * 只读目录也该钉两件事：末页之后不再请求；页面上没有「新建/改岗位」按钮
 * （AD-006 原文：岗位变更走受审操作，不自助注册）。
 */
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { VueQueryPlugin } from '@tanstack/vue-query'

import OperatorsPage from '@/pages/operators/OperatorsPage.vue'
import { queryClient } from '@/app/providers/query'
import { useAdminSessionStore } from '@/app/providers/admin-session'
import { PLATFORM_ROLE_LABELS } from '@/shared/contracts/console-catalog'

function operator(id: string, status = 'active', revision = '7') {
  return {
    operator_id: id,
    display_name: `人员 ${id}`,
    role_codes: ['platform_ops'],
    status,
    permission_version: '4',
    revision,
    last_login_at: '2026-12-10T09:00:00+00:00',
    created_at: '2026-11-01T00:00:00+00:00',
  }
}

let urls: string[] = []

function stubPages() {
  urls = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      urls.push(url)
      const second = url.includes('cursor=cursor-2')
      const body = second
        ? { items: [operator('op_2')], next_cursor: null }
        : { items: [operator('op_1')], next_cursor: 'cursor-2' }
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }),
  )
}

let pinia: ReturnType<typeof createPinia>

beforeEach(() => {
  pinia = createPinia()
  setActivePinia(pinia)
  useAdminSessionStore().$patch({
    status: 'authenticated',
    state: {
      authenticated: true,
      operatorId: 'op_admin',
      displayName: '管理员',
      roles: ['platform_admin'],
      capabilities: ['session.read', 'operator.read'],
      permissionVersion: 1,
      csrfToken: 'tok',
      mfaWithinWindow: true,
    },
  })
  stubPages()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

async function mountPage() {
  queryClient.clear()
  const wrapper = mount(OperatorsPage, {
    global: { plugins: [pinia, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  return wrapper
}

describe('AD-006 平台人员', () => {
  it('渲染目录并展示岗位/状态；不提供自助注册或直接改岗位', async () => {
    const wrapper = await mountPage()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('op_1')
    })
    // 期望值取自目录常量本身（不是再抄一份文案）：
    // 页面若用第二份文案，这条会红。
    expect(wrapper.text()).toContain(PLATFORM_ROLE_LABELS.platform_ops)
    expect(wrapper.text()).toContain('active')

    const texts = wrapper.findAll('button').map((b) => b.text())
    expect(texts).not.toContain('新建人员')
    expect(texts).not.toContain('修改岗位')
    // 明确告知变更需要走受审操作
    expect(wrapper.text()).toContain('operator.set_roles')
    wrapper.unmount()
  })

  it('游标分页：加载更多带 next_cursor，末页后按钮消失', async () => {
    const wrapper = await mountPage()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('op_1')
    })

    const more = wrapper.findAll('button').filter((b) => b.text() === '加载更多')
    expect(more).toHaveLength(1)
    await more[0]?.trigger('click')
    await flushPromises()

    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('op_2')
    })
    expect(urls.some((u) => u.includes('cursor=cursor-2'))).toBe(true)
    expect(wrapper.findAll('button').some((b) => b.text() === '加载更多')).toBe(false)
    expect(wrapper.text()).toContain('已到末页')
    wrapper.unmount()
  })

  it('空目录显示空态（不是「加载失败」）', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(JSON.stringify({ items: [], next_cursor: null }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        }),
      ),
    )
    const wrapper = await mountPage()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('没有平台工作人员')
    })
    wrapper.unmount()
  })

  it('403 显示权限原因（operator.read 仅 A/R）', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            error: 'E0003',
            message: '当前岗位无 operator.read 能力',
            trace_id: 'tr-op-1',
            data: { reason: 'AUTH_SCOPE_MISSING' },
          }),
          { status: 403, headers: { 'content-type': 'application/json' } },
        ),
      ),
    )
    const wrapper = await mountPage()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('tr-op-1')
    })
    expect(wrapper.text()).toContain('没有这项权限')
    wrapper.unmount()
  })

  /**
   * `UE-mg04-01`：MG-04 的行 `revision` 是 `operator.set_roles` 的
   * `expected_revision` 的唯一合法来源。
   *
   * **状态已变**：后端 `OperatorSummary` 补了 `revision`（`31:269` 本来就有
   * 这个字段，是实现漏了），所以正常数据下**不再阻断**，而是预填 + 只读。
   *
   * 这条测的是**预填的值来自 revision 而不是 permission_version**：
   * 两者在 mock 里故意不同（`revision='7'`，`permission_version='4'`），
   * 谁把它们搞混，断言立刻红——把 CAS 版本换成权限版本是最容易发生的
   * 「看起来能跑」的错误。
   */
  it('UE-mg04-01 MG-04 带 revision 时：预填只读 expected_revision 且值取自 revision', async () => {
    const wrapper = await mountPage()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('op_1')
    })

    const row = wrapper.findAll('tbody tr')[0]
    await row?.findAll('button').find((b) => b.text() === '申请变更岗位')?.trigger('click')
    await flushPromises()

    const revisionInput = wrapper.find('#apply-expected_revision')
    expect(revisionInput.exists()).toBe(true)
    expect(revisionInput.attributes('readonly')).toBeDefined()
    expect((revisionInput.element as HTMLInputElement).value).toBe('7')
    expect((revisionInput.element as HTMLInputElement).value).not.toBe('4')

    // 有 revision 就不该再挡（阻断是会挡住真业务的，不能留着当装饰）
    expect(wrapper.text()).not.toContain('缺 HTTP 契约字段')
    const submit = wrapper.findAll('button').find((b) => b.text() === '提交申请')
    expect(submit?.attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('UE-mg04-01 旧数据无 revision 时：仍阻断，且不提供可编辑的 CAS 版本号', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(
          JSON.stringify({ items: [operator('op_old', 'active', '')], next_cursor: null }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        ),
      ),
    )
    const wrapper = await mountPage()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('op_old')
    })

    const row = wrapper.findAll('tbody tr')[0]
    await row?.findAll('button').find((b) => b.text() === '申请变更岗位')?.trigger('click')
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('缺')
    expect(text).toContain('revision')
    const submit = wrapper.findAll('button').find((b) => b.text() === '提交申请')
    expect(submit?.attributes('disabled')).toBeDefined()

    // 不许出现可编辑的 CAS 版本号输入框
    const revisionInput = wrapper.find('#apply-expected_revision')
    if (revisionInput.exists()) {
      expect(revisionInput.attributes('readonly')).toBeDefined()
      expect((revisionInput.element as HTMLInputElement).value).toBe('')
    }
    wrapper.unmount()
  })

  it('岗位文案只有一份来源：页面源码里没有旧的显示文案字面量', () => {
    // 为什么要断言源码：`ROLE_LABEL` 这类"页面内第二份文案"不会让行为测试红
    // （两套文案都"能显示"），只会让同一个岗位在两处写着不同的字。
    // 静态断言足够抓它：要出现这些字，就必须再写一份字面量。
    const source = readFileSync(
      join(process.cwd(), 'src/pages/operators/OperatorsPage.vue'),
      'utf8',
    )

    // 旧文案（漂移前页面自己写的那套）出现在源码里就说明第二份真相源回来了
    for (const legacy of ['A 管理员', 'O 运营', 'F 财务', 'R 审计']) {
      expect(source, `页面源码不应再出现旧岗位文案「${legacy}」`).not.toContain(legacy)
    }
    // 也不允许出现自家的「岗位码 → 文案」映射表（`const ROLE_LABEL = {...}` 那种）。
    // 注意不能只搜 `ROLE_LABEL`：`PLATFORM_ROLE_LABELS` 含同一子串，会误报。
    expect(source).not.toContain('const ROLE_LABEL')
    expect(source).not.toContain("platform_admin: '")
  })
})
