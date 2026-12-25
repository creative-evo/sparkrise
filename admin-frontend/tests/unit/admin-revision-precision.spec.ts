/**
 * C11（R5-4b）管理端 revision 精度回归：`Revision = string` + BigInt helper。
 *
 * ## 为什么需要这组护栏
 *
 * `26` 中 `revision` / `*_revision` 是 `BIGINT UNSIGNED`（上限 2^64-1），
 * `31:8` §1 要求 JSON 线格式为十进制字符串。浏览器 `JSON.parse` 的 number
 * 只有 IEEE-754 双精度：`9007199254740992` 与 `9007199254740993` 经 number
 * 解析后是同一个值。管理端若 `Number(revision)` 后再提交 `expected_revision`，
 * 相邻版本就无法区分，CAS 会误放行或永远 409。
 *
 * 本文件钉死：
 * 1. helper：`compareRevision` BigInt 判定相邻大整数不等；`normalizeRevision`
 *    原样保留字符串、拒绝已丢精度的不安全 number；`parseRevisionOrNull` 严格校验；
 *    `formatRevision` 原样显示。
 * 2. TenantSummary 修订号（MG-05）：列表展示、申请停用 payload 的
 *    `expected_revision` 原样使用大整数字符串，不转 number。
 * 3. 点数订单/账户修订号（MG-19/MG-21）：确认收款对话框只读预填原样展示，
 *    提交 payload 的 `expected_revision` / `expected_account_revision` 原样发送。
 * 4. 通用申请对话框对修订号字段用 `parseRevisionOrNull` 校验并原样提交。
 * 5. 静态扫描：`types.ts` 不再有 `revision: number`，源码不再 `Number(...revision...)`。
 *
 * ## 变异验证（把修复改回去用例应红）
 *
 * - 把 `compareRevision` 的 BigInt 比较换成 `Number(a)` 比较：相邻大整数比较用例红。
 * - 把 `normalizeRevision` 的 `Number.isSafeInteger` 检查去掉：不安全 number 用例红。
 * - 把 TenantSummary 修订号改为 `Number(revision)` 提交：租户页 payload 用例红。
 */

import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative, sep } from 'node:path'

import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { queryClient } from '@/app/providers/query'
import { useAdminSessionStore } from '@/app/providers/admin-session'
import ApplyOperationDialog from '@/features/apply-operation/ApplyOperationDialog.vue'
import TenantsPage from '@/pages/tenants/TenantsPage.vue'
import PointsPage from '@/pages/points/PointsPage.vue'
import {
  compareRevision,
  formatRevision,
  normalizeRevision,
  parseRevisionOrNull,
} from '@/shared/api/revision'
import type { TenantSummary } from '@/shared/api/types'

/** 2^53：JS Number 能精确表示的最大整数 + 1。 */
const BIG_LOW = '9007199254740992'
/** 2^53 + 1：与 BIG_LOW 在 IEEE-754 双精度下是同一个值。 */
const BIG_HIGH = '9007199254740993'
const UINT64_MAX = '18446744073709551615'

beforeAll(() => {
  const proto = HTMLDialogElement.prototype as unknown as Record<string, unknown>
  proto.showModal ??= function showModal(this: HTMLDialogElement) {
    this.setAttribute('open', '')
  }
  proto.close ??= function close(this: HTMLDialogElement) {
    this.removeAttribute('open')
  }
})

afterEach(() => {
  vi.unstubAllGlobals()
})

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

describe('C11 管理端 revision helper', () => {
  it('DTO JSON 中相邻大整数经 JSON.parse 后仍不同，compareRevision 判定 -1/0/1', () => {
    const lowDto = JSON.parse('{"tenant_id":"t_low","revision":"9007199254740992"}') as Pick<
      TenantSummary,
      'revision'
    >
    const highDto = JSON.parse('{"tenant_id":"t_high","revision":"9007199254740993"}') as Pick<
      TenantSummary,
      'revision'
    >

    expect(lowDto.revision).toBe(BIG_LOW)
    expect(highDto.revision).toBe(BIG_HIGH)
    expect(compareRevision(lowDto.revision, highDto.revision)).toBe(-1)
    expect(compareRevision(highDto.revision, lowDto.revision)).toBe(1)
    expect(compareRevision(highDto.revision, highDto.revision)).toBe(0)
    expect(normalizeRevision(lowDto.revision)).toBe(BIG_LOW)
    expect(normalizeRevision(highDto.revision)).toBe(BIG_HIGH)
    expect(normalizeRevision(lowDto.revision)).not.toBe(normalizeRevision(highDto.revision))

    // 反例：JSON number 解析后两个相邻大整数相等（这正是必须字符串化的原因）
    const numLow = JSON.parse('{"revision":9007199254740992}') as { revision: number }
    const numHigh = JSON.parse('{"revision":9007199254740993}') as { revision: number }
    expect(numLow.revision).toBe(numHigh.revision)
  })

  it('normalizeRevision：只兼容安全非负整数 number，拒绝已丢精度的 number', () => {
    expect(normalizeRevision(1)).toBe('1')
    expect(normalizeRevision(9007199254740991)).toBe('9007199254740991')
    expect(normalizeRevision('0')).toBe('0')
    expect(normalizeRevision(UINT64_MAX)).toBe(UINT64_MAX)

    expect(() => normalizeRevision(9007199254740993)).toThrow(RangeError)
    expect(() => normalizeRevision(9007199254740992)).toThrow(RangeError)
    expect(() => normalizeRevision(-1)).toThrow(RangeError)
    expect(() => normalizeRevision('0123')).toThrow(RangeError)
    expect(() => normalizeRevision('18446744073709551616')).toThrow(RangeError)
    expect(() => normalizeRevision(undefined)).toThrow(TypeError)
  })

  it('compareRevision：非法输入/负数抛错', () => {
    expect(compareRevision('1', '2')).toBe(-1)
    expect(compareRevision(1, '2')).toBe(-1)
    expect(() => compareRevision('abc', '1')).toThrow()
    expect(() => compareRevision('-1', '1')).toThrow()
    expect(() => compareRevision(9007199254740993, '1')).toThrow()
    expect(() => compareRevision('1', null)).toThrow()
  })

  it('parseRevisionOrNull：^[1-9][0-9]*$ 且不超过 uint64，非法返回 null', () => {
    expect(parseRevisionOrNull(BIG_HIGH)).toBe(BIG_HIGH)
    expect(parseRevisionOrNull(UINT64_MAX)).toBe(UINT64_MAX)
    expect(parseRevisionOrNull('1')).toBe('1')
    for (const invalid of [
      '',
      '0',
      '01',
      '-1',
      '+1',
      ' 1',
      '1 ',
      '1.0',
      '1e3',
      '18446744073709551616',
      'abc',
      null,
      undefined,
      true,
      9007199254740993,
    ]) {
      expect(parseRevisionOrNull(invalid), `应拒绝 ${String(invalid)}`).toBeNull()
    }
  })

  it('formatRevision：原样显示，不做千分位', () => {
    expect(formatRevision(BIG_HIGH)).toBe('9007199254740993')
    expect(formatRevision(UINT64_MAX)).toBe('18446744073709551615')
    expect(formatRevision(null)).toBe('')
    expect(formatRevision(undefined)).toBe('')
  })
})

describe('C11 管理端消费点：TenantSummary / 点数订单只读预填与字符串提交', () => {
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
        roles: ['platform_finance'],
        capabilities: ['session.read', 'tenant.read', 'ledger.read', 'operation.read'],
        permissionVersion: 1,
        csrfToken: 'tok',
        mfaWithinWindow: true,
      },
    })
  })

  it('TenantSummary 大整数修订号：列表展示、只读来源与停用 payload 均原样字符串', async () => {
    const tenants: TenantSummary[] = [
      {
        tenant_id: 't_low',
        name: '低版本租户',
        status: 'active',
        revision: BIG_LOW,
        settings_version: '3',
        created_at: '2026-12-01T00:00:00+00:00',
        updated_at: '2026-12-10T00:00:00+00:00',
      },
      {
        tenant_id: 't_high',
        name: '高版本租户',
        status: 'active',
        revision: BIG_HIGH,
        settings_version: '3',
        created_at: '2026-12-01T00:00:00+00:00',
        updated_at: '2026-12-10T00:00:00+00:00',
      },
    ]
    const posted: Array<Record<string, unknown>> = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_url: string, init: RequestInit) => {
        if (init.method === 'POST') {
          posted.push(JSON.parse(String(init.body)) as Record<string, unknown>)
          return jsonResponse(
            {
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
            },
            201,
          )
        }
        return jsonResponse({ items: tenants, next_cursor: null })
      }),
    )

    queryClient.clear()
    const wrapper = mount(TenantsPage, {
      global: { plugins: [pinia, [VueQueryPlugin, { queryClient }]] },
    })
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('t_high')
    })
    // 列表直接展示两个相邻大整数，没有被格式化成同一个数
    expect(wrapper.text()).toContain('9007199254740992')
    expect(wrapper.text()).toContain('9007199254740993')

    const suspendButtons = () => wrapper.findAll('button').filter((b) => b.text() === '申请停用')
    expect(suspendButtons()).toHaveLength(2)

    // 第二行：修订号 9007199254740993
    await suspendButtons()[1]!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('9007199254740993')
    await wrapper.find('#f-reason').setValue('CUSTOMER_REQUEST')
    await wrapper.findAll('button').filter((b) => b.text() === '提交申请')[0]!.trigger('click')
    await flushPromises()
    expect(posted).toHaveLength(1)
    expect(
      (posted[0] as { parameters: Record<string, unknown> }).parameters.expected_revision,
    ).toBe('9007199254740993')

    // 关闭成功态，再对第一行（修订号 9007199254740992）提交：两者必须仍不同
    await wrapper.findAll('button').filter((b) => b.text() === '关闭')[0]!.trigger('click')
    await flushPromises()
    await suspendButtons()[0]!.trigger('click')
    await flushPromises()
    await wrapper.find('#f-reason').setValue('CUSTOMER_REQUEST')
    await wrapper.findAll('button').filter((b) => b.text() === '提交申请')[0]!.trigger('click')
    await flushPromises()
    expect(posted).toHaveLength(2)
    expect(
      (posted[1] as { parameters: Record<string, unknown> }).parameters.expected_revision,
    ).toBe('9007199254740992')
    expect(
      (posted[0] as { parameters: Record<string, unknown> }).parameters.expected_revision,
    ).not.toBe(
      (posted[1] as { parameters: Record<string, unknown> }).parameters.expected_revision,
    )
    wrapper.unmount()
  })

  it('点数订单/账户大整数修订号：确认收款对话框只读预填原样展示并原样提交 payload', async () => {
    const account = {
      points_account_id: 'pa_1',
      total_points: 1000,
      reserved_points: 120,
      available_points: 880,
      revision: BIG_LOW,
    }
    const order = {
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
      revision: BIG_HIGH,
      created_at: '2026-12-09T00:00:00+00:00',
    }
    const posted: Array<Record<string, unknown>> = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init: RequestInit) => {
        if (init.method === 'POST') {
          posted.push(JSON.parse(String(init.body)) as Record<string, unknown>)
          return jsonResponse(
            {
              operation_id: 'aop_money',
              status: 'pending_approval',
              action_key: 'payment.confirm_receipt',
              target: { resource_type: 'recharge_order' },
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
            },
            201,
          )
        }
        if (url.includes('/points-accounts/')) {
          return jsonResponse(account)
        }
        if (url.includes('/recharge-orders')) {
          return jsonResponse({ items: [order], next_cursor: null })
        }
        return jsonResponse({ items: [], next_cursor: null })
      }),
    )

    queryClient.clear()
    const wrapper = mount(PointsPage, {
      global: { plugins: [pinia, [VueQueryPlugin, { queryClient }]] },
    })
    await flushPromises()
    await wrapper.findAll('button').find((b) => b.text() === '充值订单')!.trigger('click')
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('ord_1')
    })

    await wrapper
      .findAll('button')
      .find((b) => b.text() === '申请确认收款')!
      .trigger('click')
    await flushPromises()

    const orderRevision = wrapper.find('#apply-expected_revision')
    expect((orderRevision.element as HTMLInputElement).value).toBe('9007199254740993')
    expect(orderRevision.attributes('readonly')).toBeDefined()
    expect(orderRevision.attributes('inputmode')).toBe('numeric')
    const accountRevision = wrapper.find('#apply-expected_account_revision')
    expect((accountRevision.element as HTMLInputElement).value).toBe('9007199254740992')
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
    await wrapper.findAll('button').find((b) => b.text() === '提交申请')!.trigger('click')
    await flushPromises()

    expect(posted).toHaveLength(1)
    const parameters = (posted[0] as { parameters: Record<string, unknown> }).parameters
    expect(parameters.expected_revision).toBe('9007199254740993')
    expect(parameters.expected_account_revision).toBe('9007199254740992')
    wrapper.unmount()
  })

  it('通用申请对话框：修订号字段用 parseRevisionOrNull 校验，非法值本地拦下', async () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(ApplyOperationDialog, {
      props: {
        open: true,
        title: '测试申请',
        actionKey: 'tenant.suspend',
        target: { resource_type: 'tenant', resource_id: 't_1' },
        fields: [{ name: 'expected_revision', label: '期望修订号', required: true }],
        initial: { expected_revision: '0' },
      },
    })
    await flushPromises()
    const input = wrapper.find('#apply-expected_revision')
    expect(input.attributes('readonly')).toBeUndefined()
    expect(input.attributes('inputmode')).toBe('numeric')

    await wrapper.findAll('button').find((b) => b.text() === '提交申请')!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('必须是 ≥ 1 的十进制修订号')
    expect(fetchMock).not.toHaveBeenCalled()

    await input.setValue('9007199254740993x')
    await wrapper.findAll('button').find((b) => b.text() === '提交申请')!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('必须是 ≥ 1 的十进制修订号')
    expect(fetchMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})

describe('C11 管理端静态护栏', () => {
  const SRC = join(__dirname, '..', '..', 'src')

  function walk(dir: string): string[] {
    const out: string[] = []
    for (const name of readdirSync(dir)) {
      const full = join(dir, name)
      if (statSync(full).isDirectory()) {
        out.push(...walk(full))
      } else if (name.endsWith('.ts') || name.endsWith('.vue')) {
        out.push(full)
      }
    }
    return out
  }

  it('types.ts 的 TenantSummary.revision 为 Revision，且不再有 number revision 声明', () => {
    const typesSource = readFileSync(join(SRC, 'shared', 'api', 'types.ts'), 'utf8')
    expect(typesSource).toMatch(/export type Revision = string/)
    expect(typesSource).toMatch(/interface TenantSummary \{[\s\S]*?revision: Revision/)
    const numberRevisionDecls = typesSource.match(/^\s*[a-z_]*revision\??:\s*number\b/gim)
    expect(numberRevisionDecls, `不应再有 number revision 声明：${String(numberRevisionDecls)}`).toBeNull()
    const anyNumber = typesSource.match(/^\s*[a-z_]*revision\??:[^;\n]*\bnumber\b/gim)
    expect(anyNumber, `revision 字段不应允许 number：${String(anyNumber)}`).toBeNull()
  })

  it('源码不再 Number()/parseInt() 修订号（防精度丢失回归）', () => {
    const offenders: string[] = []
    for (const file of walk(SRC)) {
      const text = readFileSync(file, 'utf8')
      text.split('\n').forEach((line, index) => {
        const trimmed = line.trim()
        if (trimmed.startsWith('*') || trimmed.startsWith('//')) return
        if (/\b(?:Number|parseInt|parseFloat)\s*\(\s*[^)\n]*revision[^)\n]*\)/i.test(line)) {
          offenders.push(`${relative(SRC, file).split(sep).join('/')}:${index + 1}: ${trimmed}`)
        }
      })
    }
    expect(offenders).toEqual([])
  })
})
