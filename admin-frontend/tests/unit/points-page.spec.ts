/**
 * AD-004 点数与资金：三页签只读 + 金额原样 + 无改余额入口 + 申请对话框。
 *
 * 三条红线用断言钉死：
 * 1. 页面里没有任何 `input[type=number]`，也没有「调整余额」按钮（写入口只能是「申请」）；
 * 2. 金额是十进制字符串，`0.30` 渲染成 `0.30`，不出现浮点误差；
 * 3. 申请的 `expected_revision` 来自订单行（只读预填），不手填。
 */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { VueQueryPlugin } from '@tanstack/vue-query'

import PointsPage from '@/pages/points/PointsPage.vue'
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

const BILL = {
  bill_id: 'bill_1',
  points_account_id: 'pa_1',
  operation: 'reserve',
  change_points: -120,
  balance_after: 880,
  owner_service: 'ai',
  refund_kind: null,
  created_at: '2026-12-10T00:00:00+00:00',
}

const ACCOUNT = {
  points_account_id: 'pa_1',
  total_points: 1000,
  reserved_points: 120,
  available_points: 880,
  revision: '11',
}

const ORDER = {
  order_id: 'ord_1',
  tenant_id: 't_1',
  points_account_id: 'pa_1',
  offer_id: 'offer_100',
  pricing_policy_ref: 'pricing.v1',
  points: 1000,
  cash_amount: '0.30',
  currency: 'CNY',
  status: 'paid',
  refund_status: 'none',
  expires_at: '2026-12-20T00:00:00+00:00',
  paid_at: '2026-12-10T00:00:00+00:00',
  revision: '7',
  created_at: '2026-12-09T00:00:00+00:00',
}

const ENTRY = {
  entry_id: 'ce_1',
  order_id: 'ord_1',
  kind: 'receipt',
  amount: '0.30',
  currency: 'CNY',
  occurred_at: '2026-12-10T00:00:00+00:00',
  confirmed_at: '2026-12-10T00:05:00+00:00',
  origin_entry_id: null,
  billing_record_id: null,
  evidence_status: 'registered',
}

let posted: Array<Record<string, unknown>> = []
let postStatus = 201
/** MG-21 的响应状态：用 404 验证「不把它当 0 点账户」。 */
let accountStatus = 200

function stubApi() {
  posted = []
  postStatus = 201
  accountStatus = 200
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init: RequestInit) => {
      if (init.method === 'POST') {
        posted.push(JSON.parse(String(init.body)) as Record<string, unknown>)
        if (postStatus !== 201) {
          return new Response(
            JSON.stringify({
              error: 'E0009',
              message: '数据已变化，请刷新核对',
              trace_id: 'tr-cas',
              data: { reason: 'REVISION_CONFLICT' },
            }),
            { status: postStatus, headers: { 'content-type': 'application/json' } },
          )
        }
        return new Response(
          JSON.stringify({
            operation_id: 'aop_money',
            status: 'pending_approval',
            action_key: 'points.grant',
            target: { resource_type: 'points_account' },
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
      if (url.includes('/points-accounts/')) {
        if (accountStatus !== 200) {
          return new Response(
            JSON.stringify({
              error: 'E0004',
              message: '点数账户不存在',
              trace_id: 'tr-acct-404',
              data: {},
            }),
            { status: accountStatus, headers: { 'content-type': 'application/json' } },
          )
        }
        return new Response(JSON.stringify(ACCOUNT), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      if (url.includes('/points-ledger')) {
        return new Response(JSON.stringify({ items: [BILL], next_cursor: null }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      if (url.includes('/recharge-orders')) {
        return new Response(JSON.stringify({ items: [ORDER], next_cursor: null }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      return new Response(JSON.stringify({ items: [ENTRY], next_cursor: null }), {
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
      operatorId: 'op_fin',
      displayName: '财务甲',
      roles: ['platform_finance'],
      capabilities: ['session.read', 'ledger.read', 'operation.read'],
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
  const wrapper = mount(PointsPage, {
    global: { plugins: [pinia, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  return wrapper
}

describe('AD-004 点数与资金', () => {
  it('点数账必须先给租户+账户：未查询时不发请求，也不展示假数据', async () => {
    const wrapper = await mountPage()
    expect(wrapper.text()).toContain('请输入租户与点数账户 ID 后查询')

    await wrapper.find('#ledger-tenant').setValue('t_1')
    await wrapper.find('#ledger-account').setValue('pa_1')
    await wrapper.findAll('button').find((b) => b.text() === '查询')?.trigger('click')
    await flushPromises()

    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('bill_1')
    })
    expect(wrapper.text()).toContain('-120')
    // MG-21 账户摘要：可用点数与 CAS 版本号都来自服务端
    expect(wrapper.text()).toContain('点数账户摘要（MG-21）')
    expect(wrapper.text()).toContain('880')
    expect(wrapper.text()).toContain('11')
    wrapper.unmount()
  })

  it('页面内没有任何「直接改余额」的数字输入框或按钮', async () => {
    const wrapper = await mountPage()
    expect(wrapper.findAll('input[type="number"]')).toHaveLength(0)

    await wrapper.findAll('button').find((b) => b.text() === '充值订单')?.trigger('click')
    await flushPromises()
    expect(wrapper.findAll('input[type="number"]')).toHaveLength(0)

    await wrapper.findAll('button').find((b) => b.text() === '现金账')?.trigger('click')
    await flushPromises()

    const texts = wrapper.findAll('button').map((b) => b.text())
    expect(texts.some((t) => t.includes('调整余额'))).toBe(false)
    expect(texts.some((t) => t.includes('转账'))).toBe(false)
    // 点数变动只能走申请
    expect(wrapper.text()).toContain('申请')
    wrapper.unmount()
  })

  it('订单页签：金额十进制字符串原样显示（0.30 不变形）', async () => {
    const wrapper = await mountPage()
    await wrapper.findAll('button').find((b) => b.text() === '充值订单')?.trigger('click')
    await flushPromises()

    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('ord_1')
    })
    expect(wrapper.text()).toContain('0.30 CNY')
    expect(wrapper.text()).not.toContain('0.30000000000000004')
    expect(wrapper.text()).not.toContain('0.30000000000001')
    wrapper.unmount()
  })

  it('现金账页签：不可变资金账，金额同为原样字符串', async () => {
    const wrapper = await mountPage()
    await wrapper.findAll('button').find((b) => b.text() === '现金账')?.trigger('click')
    await flushPromises()

    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('ce_1')
    })
    expect(wrapper.text()).toContain('0.30 CNY')
    expect(wrapper.text()).toContain('不可变')
    wrapper.unmount()
  })

  it('申请确认收款：订单 revision 只读预填，金额按字符串提交', async () => {
    const wrapper = await mountPage()
    await wrapper.findAll('button').find((b) => b.text() === '充值订单')?.trigger('click')
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('ord_1')
    })

    await wrapper
      .findAll('button')
      .find((b) => b.text() === '申请确认收款')
      ?.trigger('click')
    await flushPromises()

    const revision = wrapper.find('#apply-expected_revision')
    expect((revision.element as HTMLInputElement).value).toBe('7')
    expect(revision.attributes('readonly')).toBeDefined()

    const accountRevision = wrapper.find('#apply-expected_account_revision')
    expect((accountRevision.element as HTMLInputElement).value).toBe('11')
    expect(accountRevision.attributes('readonly')).toBeDefined()
    await wrapper.find('#apply-merchant_ref').setValue('mch_1')
    await wrapper.find('#apply-external_transaction_id').setValue('bank_1')
    await wrapper.find('#apply-amount').setValue('0.30')
    await wrapper.find('#apply-currency').setValue('CNY')
    await wrapper.find('#apply-occurred_at').setValue('2026-12-10T10:00:00+08:00')
    await wrapper.find('#apply-evidence_ref').setValue('ev_1')
    await wrapper.find('#apply-evidence_hash').setValue('sha256:abc')
    await wrapper.find('#apply-classification').setValue('matched')
    await wrapper.find('#apply-reason_code').setValue('BANK_MATCH')

    await wrapper.findAll('button').find((b) => b.text() === '提交申请')?.trigger('click')
    await flushPromises()

    expect(posted).toHaveLength(1)
    const body = posted[0] as {
      action_key: string
      target: Record<string, unknown>
      parameters: Record<string, unknown>
    }
    expect(body.action_key).toBe('payment.confirm_receipt')
    expect(body.target).toEqual({
      resource_type: 'recharge_order',
      resource_id: 'ord_1',
      tenant_id: 't_1',
    })
    // 金额保持字符串，不做浮点换算
    expect(body.parameters.amount).toBe('0.30')
    expect(body.parameters.expected_revision).toBe('7')
    wrapper.unmount()
  })

  it('409 冲突：提示刷新，不提供「重试同一份参数」', async () => {
    postStatus = 409
    const wrapper = await mountPage()
    await wrapper.findAll('button').find((b) => b.text() === '充值订单')?.trigger('click')
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('ord_1')
    })

    await wrapper
      .findAll('button')
      .find((b) => b.text() === '申请退款授权')
      ?.trigger('click')
    await flushPromises()

    await wrapper.find('#apply-source_entry_id').setValue('ce_1')
    await wrapper.find('#apply-reason_code').setValue('CUSTOMER_REFUND')

    await wrapper.findAll('button').find((b) => b.text() === '提交申请')?.trigger('click')
    await flushPromises()

    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('已被他人变更')
    })
    const texts = wrapper.findAll('button').map((b) => b.text())
    expect(texts).toContain('刷新数据并关闭')
    expect(texts).not.toContain('重试')
    wrapper.unmount()
  })

  it('确认收款：classification 只给 matched/unmatched（契约注册值）', async () => {
    const wrapper = await mountPage()
    await wrapper.findAll('button').find((b) => b.text() === '充值订单')?.trigger('click')
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('ord_1')
    })

    await wrapper.findAll('button').find((b) => b.text() === '申请确认收款')?.trigger('click')
    await flushPromises()

    const options = wrapper
      .find('#apply-classification')
      .findAll('option')
      .map((option) => option.attributes('value'))
    expect(options).toEqual(['matched', 'unmatched'])
    wrapper.unmount()
  })

  it('退款对账 outcome=unknown：只要原因码，不逼填银行流水', async () => {
    const wrapper = await mountPage()
    await wrapper.findAll('button').find((b) => b.text() === '充值订单')?.trigger('click')
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('ord_1')
    })

    await wrapper.findAll('button').find((b) => b.text() === '申请退款对账')?.trigger('click')
    await flushPromises()

    const outcome = wrapper.find('#apply-outcome')
    const outcomeOptions = outcome.findAll('option').map((option) => option.attributes('value'))
    // 注册值：confirmed / unknown / not_sent（不是 succeeded/failed）
    expect(outcomeOptions).toEqual(['confirmed', 'unknown', 'not_sent'])

    await outcome.setValue('unknown')
    await wrapper.find('#apply-source_entry_id').setValue('ce_1')
    await wrapper.find('#apply-reason_code').setValue('BANK_NO_RECORD')

    // unknown 下证据字段不可见
    expect(wrapper.find('#apply-evidence_ref').exists()).toBe(false)

    await wrapper.findAll('button').find((b) => b.text() === '提交申请')?.trigger('click')
    await flushPromises()

    expect(posted).toHaveLength(1)
    const body = posted[0] as { parameters: Record<string, unknown> }
    expect(body.parameters).toEqual({
      expected_revision: '7',
      source_entry_id: 'ce_1',
      outcome: 'unknown',
      reason_code: 'BANK_NO_RECORD',
    })
    wrapper.unmount()
  })

  it('退款对账 outcome=confirmed：缺银行证据时本地就拦下（不发 422）', async () => {
    const wrapper = await mountPage()
    await wrapper.findAll('button').find((b) => b.text() === '充值订单')?.trigger('click')
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('ord_1')
    })

    await wrapper.findAll('button').find((b) => b.text() === '申请退款对账')?.trigger('click')
    await flushPromises()

    await wrapper.find('#apply-outcome').setValue('confirmed')
    await wrapper.find('#apply-source_entry_id').setValue('ce_1')
    await wrapper.find('#apply-reason_code').setValue('REFUND_DONE')
    // confirmed 需要 7 项银行证据
    expect(wrapper.find('#apply-merchant_ref').exists()).toBe(true)

    await wrapper.findAll('button').find((b) => b.text() === '提交申请')?.trigger('click')
    await flushPromises()

    expect(posted).toHaveLength(0)
    expect(wrapper.text()).toContain('必填')
    wrapper.unmount()
  })

  it('赠送点数：expected_revision 由 MG-21 只读预填（不是手填 CAS 值）', async () => {
    const wrapper = await mountPage()
    await wrapper.find('#ledger-tenant').setValue('t_1')
    await wrapper.find('#ledger-account').setValue('pa_1')
    await wrapper.findAll('button').find((b) => b.text() === '查询')?.trigger('click')
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('bill_1')
    })

    await wrapper.findAll('button').find((b) => b.text() === '申请赠送点数')?.trigger('click')
    await flushPromises()

    const revision = wrapper.find('#apply-expected_revision')
    expect((revision.element as HTMLInputElement).value).toBe('11')
    expect(revision.attributes('readonly')).toBeDefined()
    wrapper.unmount()
  })

  it('MG-21 取不到账户版本：对话框照开但提交被禁用并说明原因（不退回手填）', async () => {
    accountStatus = 404
    const wrapper = await mountPage()
    await wrapper.findAll('button').find((b) => b.text() === '充值订单')?.trigger('click')
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('ord_1')
    })

    await wrapper.findAll('button').find((b) => b.text() === '申请退款授权')?.trigger('click')
    await flushPromises()

    // 打开了对话框，但提交被禁用且给出原因
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('未能读取该订单所属点数账户的 revision')
    })
    const submit = wrapper.findAll('button').find((b) => b.text() === '提交申请')
    expect(submit?.attributes('disabled')).toBeDefined()
    // revision 字段仍是只读，不存在可手填的版本号输入
    expect(wrapper.find('#apply-expected_account_revision').attributes('readonly')).toBeDefined()
    wrapper.unmount()
  })

  it('点数账 404：显示账户不存在，不渲染任何余额（不当 0 点账户）', async () => {
    accountStatus = 404
    const wrapper = await mountPage()
    await wrapper.find('#ledger-tenant').setValue('t_1')
    await wrapper.find('#ledger-account').setValue('pa_1')
    await wrapper.findAll('button').find((b) => b.text() === '查询')?.trigger('click')
    await flushPromises()

    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('账户摘要读取失败')
    })
    expect(wrapper.text()).toContain('不是「0 点账户」')
    // 没有账户摘要卡 = 不会把 404 渲染成「0 点账户」
    expect(wrapper.text()).not.toContain('点数账户摘要（MG-21）')
    expect(wrapper.text()).not.toContain('可用点数')
    wrapper.unmount()
  })

  it('reason_code 只收可打印 ASCII：中文在本地拦下（不发 422）', async () => {
    const wrapper = await mountPage()
    await wrapper.findAll('button').find((b) => b.text() === '充值订单')?.trigger('click')
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('ord_1')
    })

    await wrapper.findAll('button').find((b) => b.text() === '申请退款授权')?.trigger('click')
    await flushPromises()

    const reason = wrapper.find('#apply-reason_code')
    // 64 字符上限同时落在输入属性上
    expect(reason.attributes('maxlength')).toBe('64')

    await wrapper.find('#apply-source_entry_id').setValue('ce_1')
    await reason.setValue('客户要求退款')
    await wrapper.findAll('button').find((b) => b.text() === '提交申请')?.trigger('click')
    await flushPromises()

    expect(posted).toHaveLength(0)
    expect(wrapper.text()).toContain('只接受可打印 ASCII')
    wrapper.unmount()
  })
})
