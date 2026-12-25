/**
 * FE-03C：plan 两个列表接口改成分页（`Page{items,next_cursor}`）后的**翻页契约**。
 *
 * 为什么单独测这一层：`31:115` / `31:209` 把 `GET /plan/plans` 与
 * `GET /plan/content-items` 改成 `Page`，前端 `api.ts` 自动跟 `next_cursor`
 * 翻到底再拼成一个数组。这里是**循环 + 终止条件**，写错只有两种后果：
 * 少拿一页数据（页面静默缺项），或者游标不收敛把页面卡死。
 * 所以两个方向都要钉住。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Mock } from 'vitest'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'
import { listContentItems, listPlans } from '@/features/plan-calendar/api'

const getMock = api.get as unknown as Mock

function plan(id: string) {
  return {
    plan_id: id,
    product_stage: 'launch',
    audience: 'a',
    scenes: [],
    selling_points: [],
    content_style: {},
    platforms: [],
    plan_period: 'month',
    period_start: null,
    period_end: null,
    status: 'draft',
    budget: null,
    pricing_currency: 'CNY',
    knowledge_ids: [],
    brand_constraints: null,
    custom_fields: {},
    workflow_run_id: null,
    revision: '1',
    confirmed_at: null,
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
  }
}

beforeEach(() => {
  getMock.mockReset()
})

describe('listPlans：跟 next_cursor 翻到底', () => {
  it('两页拼成一个数组，第二页带上一页的 cursor', async () => {
    getMock
      .mockResolvedValueOnce({ items: [plan('p-1')], next_cursor: 'c-1' })
      .mockResolvedValueOnce({ items: [plan('p-2')], next_cursor: null })

    const plans = await listPlans()

    expect(plans.map((p) => p.plan_id)).toEqual(['p-1', 'p-2'])
    expect(getMock).toHaveBeenCalledTimes(2)
    // 第一页不带 cursor，第二页必须原样回传上一页给的游标
    expect(getMock.mock.calls[0][1].query.cursor).toBeNull()
    expect(getMock.mock.calls[1][1].query.cursor).toBe('c-1')
  })

  it('只有一页时只发一次请求', async () => {
    getMock.mockResolvedValueOnce({ items: [plan('p-1')], next_cursor: null })

    await listPlans()

    expect(getMock).toHaveBeenCalledTimes(1)
  })

  it('游标不收敛时报错，不静默截断', async () => {
    // 永远返回「还有下一页」——正常的后端不可能这样，这里模拟死循环风险
    getMock.mockResolvedValue({ items: [plan('p-x')], next_cursor: 'again' })

    await expect(listPlans()).rejects.toThrow(/页仍未取完/)
  })
})

describe('listContentItems：分页 + 日期区间一起传', () => {
  it('翻页时保留 plan_id / date_from / date_to', async () => {
    getMock
      .mockResolvedValueOnce({ items: [{ content_id: 'c-1' }], next_cursor: 'c-9' })
      .mockResolvedValueOnce({ items: [{ content_id: 'c-2' }], next_cursor: null })

    const items = await listContentItems({ planId: 'p-1', from: '2026-12-01', to: '2026-12-31' })

    expect(items.map((i) => i.content_id)).toEqual(['c-1', 'c-2'])
    const secondQuery = getMock.mock.calls[1][1].query
    expect(secondQuery.plan_id).toBe('p-1')
    expect(secondQuery.date_from).toBe('2026-12-01')
    expect(secondQuery.date_to).toBe('2026-12-31')
    expect(secondQuery.cursor).toBe('c-9')
  })
})
