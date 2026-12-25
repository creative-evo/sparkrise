/**
 * AD-002 租户页：受控申请的参数形状。
 *
 * 两个契约细节必须钉住（后端 commit aa2c88f 定稿）：
 * 1. 停用/恢复的 `expected_revision` **取自列表的 revision**（不是手填）；
 * 2. tenant.create 由**服务端生成新租户 ID**，所以 target 里不带
 *    `resource_id`/`tenant_id`（带了就 422）。
 */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { VueQueryPlugin } from '@tanstack/vue-query'

import TenantsPage from '@/pages/tenants/TenantsPage.vue'
import { queryClient } from '@/app/providers/query'
import { useAdminSessionStore } from '@/app/providers/admin-session'

beforeAll(() => {
  const proto = HTMLDialogElement.prototype as unknown as Record<string, unknown>
  proto.showModal ??= function showModal(this: HTMLDialogElement) {
    this.setAttribute('open', '')
  }
  proto.close ??= function close(this: HTMLDialogElement) {
    this.removeAttribute('open')
  }
})

const TENANT = {
  tenant_id: 't_1',
  name: '示例租户',
  status: 'active',
  revision: '5',
  settings_version: '3',
  created_at: '2026-12-01T00:00:00+00:00',
  updated_at: '2026-12-10T00:00:00+00:00',
}

let posted: Array<Record<string, unknown>> = []

function stubApi() {
  posted = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init: RequestInit) => {
      if (init.method === 'POST') {
        posted.push(JSON.parse(String(init.body)) as Record<string, unknown>)
        return new Response(
          JSON.stringify({
            operation_id: 'aop_new',
            status: 'pending_approval',
            action_key: 'tenant.suspend',
            target: { resource_type: 'tenant' },
            requester_operator_id: 'op_1',
            approver_operator_id: null,
            approval_required: true,
            request_hash: 'h',
            expires_at: '2026-12-11T09:00:00+00:00',
            approved_at: null,
            executed_at: null,
            revision: '1',
            error_code: null,
            result_summary: null,
            created_at: '2026-12-11T08:00:00+00:00',
            actions: {
              can_approve: false,
              can_reject: false,
              can_execute: false,
              can_refresh_approval: false,
            },
            safe_reasons: [],
          }),
          { status: 201, headers: { 'content-type': 'application/json' } },
        )
      }
      void url
      return new Response(JSON.stringify({ items: [TENANT], next_cursor: null }), {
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
      operatorId: 'op_1',
      displayName: '运营甲',
      roles: ['platform_ops'],
      capabilities: ['session.read', 'tenant.read'],
      permissionVersion: 1,
      csrfToken: 'tok',
      mfaWithinWindow: true,
    },
  })
  stubApi()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

async function mountPage() {
  queryClient.clear()
  const wrapper = mount(TenantsPage, {
    global: { plugins: [pinia, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  await vi.waitFor(() => {
    expect(wrapper.text()).toContain('t_1')
  })
  return wrapper
}

describe('AD-002 租户页', () => {
  it('列表展示服务端返回的 revision（乐观锁来源）', async () => {
    const wrapper = await mountPage()
    expect(wrapper.text()).toContain('修订号')
    expect(wrapper.text()).toContain('5')
    wrapper.unmount()
  })

  it('申请停用：expected_revision 取自列表，target 带可信 tenant_id', async () => {
    const wrapper = await mountPage()

    const suspend = wrapper.findAll('button').filter((b) => b.text() === '申请停用')
    await suspend[0]?.trigger('click')
    await flushPromises()

    await wrapper.find('#f-reason').setValue('CUSTOMER_REQUEST')
    const submit = wrapper.findAll('button').filter((b) => b.text() === '提交申请')
    await submit[0]?.trigger('click')
    await flushPromises()

    expect(posted).toHaveLength(1)
    const body = posted[0] as {
      action_key: string
      target: Record<string, unknown>
      parameters: Record<string, unknown>
    }
    expect(body.action_key).toBe('tenant.suspend')
    expect(body.target).toEqual({
      resource_type: 'tenant',
      resource_id: 't_1',
      tenant_id: 't_1',
    })
    expect(body.parameters).toEqual({
      expected_revision: '5',
      reason_code: 'CUSTOMER_REQUEST',
    })
    wrapper.unmount()
  })

  it('申请开通：不带 tenant_id/resource_id（新 ID 由服务端生成）', async () => {
    const wrapper = await mountPage()

    const openCreate = wrapper.findAll('button').filter((b) => b.text() === '申请开通租户')
    await openCreate[0]?.trigger('click')
    await flushPromises()

    await wrapper.find('#f-name').setValue('新租户')
    await wrapper.find('#f-ws').setValue('默认空间')
    await wrapper.find('#f-reason').setValue('SALES_CONTRACT')

    const submit = wrapper.findAll('button').filter((b) => b.text() === '提交申请')
    await submit[0]?.trigger('click')
    await flushPromises()

    expect(posted).toHaveLength(1)
    const body = posted[0] as {
      action_key: string
      target: Record<string, unknown>
      parameters: Record<string, unknown>
    }
    expect(body.action_key).toBe('tenant.create')
    expect(body.target).toEqual({ resource_type: 'tenant' })
    expect(body.parameters).toEqual({
      name: '新租户',
      initial_workspace_name: '默认空间',
      reason_code: 'SALES_CONTRACT',
    })
    wrapper.unmount()
  })

  it('两个表单里都没有「revision / 新租户标识」手填输入框', async () => {
    const wrapper = await mountPage()

    await wrapper.findAll('button').filter((b) => b.text() === '申请停用')[0]?.trigger('click')
    await flushPromises()
    // 停用：revision 只读展示，不是可编辑输入
    expect(wrapper.find('#f-rev').exists()).toBe(false)
    expect(wrapper.text()).toContain('修订号')
    wrapper.unmount()

    const second = await mountPage()
    await second.findAll('button').filter((b) => b.text() === '申请开通租户')[0]?.trigger('click')
    await flushPromises()
    expect(second.find('#f-tenant-id').exists()).toBe(false)
    expect(second.text()).toContain('新租户 ID 由服务端生成')
    second.unmount()
  })

  it('409 冲突：提示「已被他人变更」并给刷新入口，不引导重试同一份参数', async () => {
    const wrapper = await mountPage()

    // 打开停用表单，把 POST 换成 409 冲突
    await wrapper.findAll('button').filter((b) => b.text() === '申请停用')[0]?.trigger('click')
    await flushPromises()
    await wrapper.find('#f-reason').setValue('CUSTOMER_REQUEST')

    const base = globalThis.fetch as unknown as (url: string, init: RequestInit) => Promise<Response>
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init: RequestInit) => {
        if (init.method === 'POST') {
          return new Response(
            JSON.stringify({
              error: 'E0009',
              message: '数据已变化，请刷新核对',
              trace_id: 'tr-conflict',
              data: { reason: 'REVISION_CONFLICT' },
            }),
            { status: 409, headers: { 'content-type': 'application/json' } },
          )
        }
        return base(url, init)
      }),
    )

    await wrapper.findAll('button').filter((b) => b.text() === '提交申请')[0]?.trigger('click')
    await flushPromises()

    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('已被他人变更')
    })
    expect(wrapper.text()).toContain('tr-conflict')
    const texts = wrapper.findAll('button').map((b) => b.text())
    expect(texts).toContain('刷新列表并关闭')
    wrapper.unmount()
  })

  it('原因码为中文时本地拦下（后端只收 ≤64 可打印 ASCII）', async () => {
    const wrapper = await mountPage()
    await wrapper.findAll('button').filter((b) => b.text() === '申请停用')[0]?.trigger('click')
    await flushPromises()

    const reason = wrapper.find('#f-reason')
    expect(reason.attributes('maxlength')).toBe('64')
    await reason.setValue('客户要求停用')
    await wrapper.findAll('button').filter((b) => b.text() === '提交申请')[0]?.trigger('click')
    await flushPromises()

    expect(posted).toHaveLength(0)
    expect(wrapper.text()).toContain('仅接受可打印 ASCII')
    wrapper.unmount()
  })
})
