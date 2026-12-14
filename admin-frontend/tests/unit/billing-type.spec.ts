/**
 * 类型契约守卫（不是行为测试）。
 *
 * `BillingSummary.account_revision` 曾经被误加为**必填**字段（当时按一个
 * 后来被否决的后端方案写的注释），后果是「声明必填、实际恒缺」——TS 放行、
 * 运行期 undefined。这里用 `@ts-expect-error` 把它钉死：
 * 字段一旦被加回来，`vue-tsc` 会在这里报「未使用的 @ts-expect-error」。
 */
import { describe, expect, it } from 'vitest'

import type { BillingSummary } from '@/shared/api/types'

const BILL: BillingSummary = {
  bill_id: 'bill_1',
  points_account_id: 'pa_1',
  operation: 'reserve',
  change_points: -120,
  balance_after: 880,
  owner_service: 'ai',
  refund_kind: null,
  created_at: '2026-12-10T00:00:00+00:00',
}

describe('MG-08 BillingSummary 形状', () => {
  it('与后端一致：8 个字段，不含 account_revision', () => {
    expect(Object.keys(BILL).sort()).toEqual(
      [
        'balance_after',
        'bill_id',
        'change_points',
        'created_at',
        'operation',
        'owner_service',
        'points_account_id',
        'refund_kind',
      ].sort(),
    )
  })

  it('account_revision 不在类型里（MG-21 才是 CAS 版本来源）', () => {
    // @ts-expect-error 后端 MG-08 不返回该字段；重新加回会在这里暴露
    expect(BILL.account_revision).toBeUndefined()
  })
})
