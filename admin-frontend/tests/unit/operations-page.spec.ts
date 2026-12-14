/**
 * AD-005 运维操作：**按钮可用性完全由后端 `actions` 决定**。
 *
 * 这条是 `23` §12 对 AD-005 的硬要求（「approve/execute 由当前 operation
 * actions 提示并服务器再验」）。如果前端自己按状态算，MFA 一过窗就会
 * 显示可点然后 403——所以这里直接断言：actions=false 时按钮 disabled。
 */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { VueQueryPlugin } from '@tanstack/vue-query'

import OperationsPage from '@/pages/operations/OperationsPage.vue'
import { queryClient } from '@/app/providers/query'
import { useAdminSessionStore } from '@/app/providers/admin-session'
import type { OperationView } from '@/shared/api/types'

beforeAll(() => {
  const proto = HTMLDialogElement.prototype as unknown as Record<string, unknown>
  proto.showModal ??= function showModal(this: HTMLDialogElement) {
    this.setAttribute('open', '')
  }
  proto.close ??= function close(this: HTMLDialogElement) {
    this.removeAttribute('open')
  }
})

function operation(overrides: Partial<OperationView>): OperationView {
  return {
    operation_id: 'aop_1',
    action_key: 'tenant.suspend',
    target: { resource_type: 'tenant', tenant_id: 't_1', resource_id: 't_1' },
    requester_operator_id: 'op_1',
    approver_operator_id: null,
    status: 'pending_approval',
    approval_required: true,
    request_hash: 'hash-abcdef0123456789',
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
    safe_reasons: ['MFA_REQUIRED'],
    ...overrides,
  }
}

const OP_NO_RIGHTS = operation({ operation_id: 'aop_1' })
const OP_APPROVABLE = operation({
  operation_id: 'aop_2',
  actions: { can_approve: true, can_reject: true, can_execute: false, can_refresh_approval: false },
})
const OP_EXECUTABLE = operation({
  operation_id: 'aop_3',
  status: 'approved',
  actions: { can_approve: false, can_reject: false, can_execute: true, can_refresh_approval: false },
  safe_reasons: ['AWAITING_EXECUTION'],
})

function stubOperationsApi() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      const detailMatch = /\/operations\/(aop_\d+)$/.exec(url)
      if (detailMatch) {
        const id = detailMatch[1]
        const found = [OP_NO_RIGHTS, OP_APPROVABLE, OP_EXECUTABLE].find(
          (op) => op.operation_id === id,
        )
        return new Response(JSON.stringify(found), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      return new Response(
        JSON.stringify({
          items: [OP_NO_RIGHTS, OP_APPROVABLE, OP_EXECUTABLE],
          next_cursor: null,
        }),
        { status: 200, headers: { 'content-type': 'application/json' } },
      )
    }),
  )
}

function signIn(): void {
  const session = useAdminSessionStore()
  session.$patch({
    status: 'authenticated',
    state: {
      authenticated: true,
      operatorId: 'op_2',
      displayName: '审批甲',
      roles: ['platform_admin'],
      capabilities: ['session.read', 'operation.read'],
      permissionVersion: 3,
      csrfToken: 'tok',
      mfaWithinWindow: true,
    },
  })
}

async function mountPage(expectText = 'aop_1') {
  queryClient.clear()
  const wrapper = mount(OperationsPage, {
    // 必须复用测试里 setActivePinia 的同一个实例，否则组件拿到的是空 store
    global: { plugins: [pinia, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  await vi.waitFor(() => {
    expect(wrapper.text()).toContain(expectText)
  })
  return wrapper
}

let pinia: ReturnType<typeof createPinia>

beforeEach(() => {
  pinia = createPinia()
  setActivePinia(pinia)
  signIn()
  stubOperationsApi()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('AD-005 运维操作', () => {
  it('状态原样显示：approved 写成「已批准·待执行」，不是「已完成」', async () => {
    const wrapper = await mountPage()
    expect(wrapper.text()).toContain('已批准·待执行')
    expect(wrapper.text()).not.toContain('已完成')
    wrapper.unmount()
  })

  it('can_execute=false 时「发起执行」是禁用的，并给出禁用原因', async () => {
    const wrapper = await mountPage()
    const execButtons = wrapper
      .findAll('button')
      .filter((button) => button.text() === '发起执行')

    expect(execButtons).toHaveLength(3)
    expect(execButtons[0]?.attributes('disabled')).toBeDefined()
    expect(execButtons[1]?.attributes('disabled')).toBeDefined()
    // aop_3：approved + 原申请人 + MFA 有效 → 可执行
    expect(execButtons[2]?.attributes('disabled')).toBeUndefined()

    // 禁用必须解释原因（23 §6）
    expect(wrapper.text()).toContain('只有原申请人')
    wrapper.unmount()
  })

  it('详情里的「批准」按后端 actions.can_approve 决定可用性', async () => {
    const wrapper = await mountPage()

    // 先打开不可审批的那条
    const openButtons = wrapper.findAll('button').filter((button) => button.text() === '查看')
    expect(openButtons.length).toBeGreaterThan(0)
    await openButtons[0]?.trigger('click')
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('参数预览（已注册字段）')
    })

    const approveButtons = wrapper.findAll('button').filter((button) => button.text() === '批准')
    expect(approveButtons).toHaveLength(1)
    expect(approveButtons[0]?.attributes('disabled')).toBeDefined()

    wrapper.unmount()
  })

  it('unknown 状态明确要求核对，且不提供「重新发起」按钮', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            items: [
              operation({
                operation_id: 'aop_9',
                status: 'unknown',
                safe_reasons: ['EXECUTION_UNKNOWN'],
              }),
            ],
            next_cursor: null,
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        ),
      ),
    )

    const wrapper = await mountPage('aop_9')
    expect(wrapper.text()).toContain('结果未知·需核对')
    const texts = wrapper.findAll('button').map((button) => button.text())
    expect(texts).not.toContain('重新发起')
    wrapper.unmount()
  })
})
