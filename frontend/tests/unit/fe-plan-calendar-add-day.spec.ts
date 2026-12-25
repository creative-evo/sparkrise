/**
 * 内容日历：**每一天**下面都能加条目（用户反馈 5）。
 *
 * 原型 `SparkRise(2).html:1496-1498` 是 7 列 `[1..7].map(...)`，被抄成了
 * `v-if="slot.no === 6"`——只有第 6 天有「+ 添加」，用户点别的天什么也点不到。
 * 这里钉住三件事：
 *
 * 1. 当前周窗口里**每个** day 都有「+ 添加」入口；
 * 2. 点某天的「+ 添加」→ 对话框的排期日期预填成**那一天**（不是固定第一天/today）；
 * 3. 计划没设营销周期时是空态，不给一个点了就错位的入口。
 */

import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { h } from 'vue'
import { RouterView, createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'
import type { Mock } from 'vitest'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import PlanningPage from '@/pages/planning/PlanningPage.vue'
import type { ContentItemView, PlanView } from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock
const patchMock = api.patch as unknown as Mock

// jsdom 没有实现 <dialog> 的 showModal/close（Dialog.vue 用的是原生元素）
beforeAll(() => {
  const proto = HTMLDialogElement.prototype as unknown as Record<string, unknown>
  if (typeof proto.showModal !== 'function') {
    proto.showModal = function showModal(this: HTMLDialogElement) {
      this.setAttribute('open', '')
    }
    proto.close = function close(this: HTMLDialogElement) {
      this.removeAttribute('close')
      this.dispatchEvent(new Event('close'))
    }
  }
})

/** 7 天周期的计划：`第 1~7 天` 全部落在同一个周窗口里。 */
const PLAN: PlanView = {
  plan_id: 'plan-1',
  product_stage: 'launch',
  audience: '一线城市 25-35 岁通勤白领',
  scenes: ['通勤'],
  selling_points: ['省时'],
  content_style: {},
  platforms: ['douyin'],
  plan_period: '2026-12-01..2026-12-07',
  period_start: '2026-12-01',
  period_end: '2026-12-07',
  status: 'draft',
  budget: null,
  pricing_currency: 'CNY',
  knowledge_ids: [],
  brand_constraints: null,
  custom_fields: {},
  workflow_run_id: null,
  revision: '2',
  confirmed_at: null,
  created_at: '2026-12-01T00:00:00+08:00',
  updated_at: '2026-12-02T00:00:00+08:00',
}

/** 周期解析不出来（`plan_period` 是文本、起止日期为空） */
const PLAN_NO_CYCLE: PlanView = {
  ...PLAN,
  plan_id: 'plan-no-cycle',
  plan_period: '待定',
  period_start: null,
  period_end: null,
}

const ITEM: ContentItemView = {
  content_id: 'c-1',
  plan_id: 'plan-1',
  schedule_date: '2026-12-02',
  content_type: 'video',
  title: '通勤咖啡续命',
  status: 'draft',
  current_script_revision_id: null,
  confirmed_script_revision_id: null,
  requires_reconfirmation: false,
  revision: '5',
  updated_at: '2026-12-02T00:00:00+08:00',
}

function primeApi(plan: PlanView = PLAN, items: ContentItemView[] = []): void {
  getMock.mockImplementation(async (path: string) => {
    // vue-query 的 structuralSharing 对同一个引用判为未变化，每次都给新对象
    if (path === '/api/v1/plan/plans') {
      return { items: [{ ...plan }], next_cursor: null }
    }
    if (path === '/api/v1/plan/content-items') {
      return { items: items.map((item) => ({ ...item })), next_cursor: null }
    }
    // 新增后页面会 `selectContent(新 id)` 打开脚本抽屉，抽屉要读 PL-03 详情
    const detail = /^\/api\/v1\/plan\/content-items\/([^/]+)$/.exec(path)
    if (detail) {
      const found = items.find((item) => item.content_id === detail[1])
      if (found) {
        return { ...found }
      }
    }
    if (path === '/api/v1/asset/business-nodes') {
      return { items: [], next_cursor: null }
    }
    if (path === '/api/v1/asset/assets') {
      return { items: [], next_cursor: null }
    }
    throw new Error(`unexpected GET ${path}`)
  })
}

async function mountPage(capabilities = ['plan_manage', 'content_edit']): Promise<VueWrapper> {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.libraryId = 'lib-1'
  session.capabilities = capabilities

  // 脚本抽屉里有 `RouterLink :to="{ name: 'script' }"`：没有 router 会在
  // setup 阶段抛 resolve 错误，把整页渲染带崩（`fe03a-plan-calendar` 同款处置）。
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'plan', component: PlanningPage },
      { path: '/script', name: 'script', component: { template: '<div />' } },
    ],
  })
  await router.push('/')
  await router.isReady()

  const wrapper = mount(
    { render: () => h(RouterView) },
    {
      global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
      attachTo: document.body,
    },
  )
  await flushPromises()
  await flushPromises()
  return wrapper
}

function dayCells(wrapper: VueWrapper) {
  return wrapper.findAll('.calendar .day')
}

/** 「+ 添加」入口（对话框里的按钮文案是「创建」/「取消」，不会混进来） */
function addButtons(wrapper: VueWrapper) {
  return wrapper.findAll('.calendar .day button.link')
}

/** 「新增内容条目」对话框（页面上还有脚本抽屉等其它 dialog） */
function addDialog(wrapper: VueWrapper) {
  const found = wrapper
    .findAll('.sr-dialog')
    .find((dialog) => dialog.text().includes('新增内容条目'))
  if (!found) {
    throw new Error('找不到「新增内容条目」对话框')
  }
  return found
}

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  postMock.mockReset()
  patchMock.mockReset()
  vi.restoreAllMocks()
  vi.spyOn(console, 'warn').mockImplementation(() => undefined)
  primeApi()
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('每个「第 N 天」下面都有「+ 添加」', () => {
  it('7 天周期 → 7 个 day 格子，每格一个「+ 添加」（不再只有第 6 天）', async () => {
    const wrapper = await mountPage()

    const days = dayCells(wrapper)
    expect(days.length).toBe(7)
    for (const day of days) {
      expect(day.findAll('button.link').length, `第 ${day.attributes('data-day')} 天缺「+ 添加」`).toBe(1)
    }
    expect(addButtons(wrapper).length).toBe(7)
    // 回归钉：第 1 天和第 7 天以前是没有入口的
    expect(wrapper.find('[data-day="1"]').text()).toContain('+ 添加')
    expect(wrapper.find('[data-day="7"]').text()).toContain('+ 添加')
    wrapper.unmount()
  })

  it('周期 10 天 → 第一周 7 个入口；翻到第二周 → 剩 3 个（不给越界的空天）', async () => {
    primeApi({ ...PLAN, period_start: '2026-12-01', period_end: '2026-12-10', plan_period: '2026-12-01..2026-12-10' })
    const wrapper = await mountPage()
    expect(addButtons(wrapper).length).toBe(7)

    const next = wrapper.find('.week-nav button[title="下一周"]')
    await next.trigger('click')
    await flushPromises()

    expect(dayCells(wrapper).length).toBe(3)
    expect(addButtons(wrapper).length).toBe(3)
    wrapper.unmount()
  })

  it('没有 content_edit 能力时「+ 添加」置灰并说明原因', async () => {
    const wrapper = await mountPage(['plan_manage'])
    const first = wrapper.find('.calendar .day button.link')
    expect(first.attributes('disabled')).toBeDefined()
    expect(first.attributes('title')).toContain('内容编辑')
    wrapper.unmount()
  })
})

describe('点某天的「+ 添加」→ 对话框日期预填为该天', () => {
  it.each([
    ['第 1 天', '1', '2026-12-01'],
    ['第 6 天', '6', '2026-12-06'],
    ['第 7 天', '7', '2026-12-07'],
  ])('%s → 排期日期 = %s', async (_label, dayNo, expected) => {
    const wrapper = await mountPage()

    await wrapper.find(`[data-day="${dayNo}"] button.link`).trigger('click')
    await flushPromises()

    const dialog = addDialog(wrapper)
    expect(dialog.attributes('open')).toBeDefined()
    const dateInput = dialog.find('input[type="date"]')
    expect((dateInput.element as HTMLInputElement).value).toBe(expected)
    wrapper.unmount()
  })

  it('预填的日期会原样提交给 PL-09 POST（schedule_date 就是那一天）', async () => {
    postMock.mockImplementation(async () => ({
      ...ITEM,
      content_id: 'c-new',
      schedule_date: '2026-12-04',
      title: '周四的那一条',
    }))
    const wrapper = await mountPage()

    await wrapper.find('[data-day="4"] button.link').trigger('click')
    await flushPromises()

    const dialog = addDialog(wrapper)
    await dialog.find('input[type="text"]').setValue('周四的那一条')
    await dialog.findAll('button').find((b) => b.text().trim() === '创建')!.trigger('click')
    await flushPromises()

    expect(postMock).toHaveBeenCalledTimes(1)
    const [path, body] = postMock.mock.calls[0]
    expect(path).toBe('/api/v1/plan/content-items')
    expect(body.plan_id).toBe('plan-1')
    expect(body.schedule_date).toBe('2026-12-04')
    expect(body.title).toBe('周四的那一条')
    wrapper.unmount()
  })

  it('新增后条目落在该天格子里（创建 → 显示）', async () => {
    const created: ContentItemView = {
      ...ITEM,
      content_id: 'c-new',
      schedule_date: '2026-12-04',
      title: '周四的那一条',
    }
    postMock.mockImplementation(async () => ({ ...created }))
    const wrapper = await mountPage()

    await wrapper.find('[data-day="4"] button.link').trigger('click')
    await flushPromises()
    primeApi(PLAN, [created])
    const dialog = addDialog(wrapper)
    await dialog.find('input[type="text"]').setValue('周四的那一条')
    await dialog.findAll('button').find((b) => b.text().trim() === '创建')!.trigger('click')
    await flushPromises()
    await flushPromises()

    expect(wrapper.find('[data-day="4"] [data-content-id="c-new"]').exists()).toBe(true)
    expect(wrapper.find('[data-day="3"] [data-content-id="c-new"]').exists()).toBe(false)
    wrapper.unmount()
  })
})

describe('拖拽换天仍然可用（PL-03 PATCH）', () => {
  it('把第 2 天的卡片拖到第 5 天 → PATCH schedule_date=2026-12-05', async () => {
    primeApi(PLAN, [ITEM])
    patchMock.mockImplementation(async () => ({ ...ITEM, schedule_date: '2026-12-05' }))
    const wrapper = await mountPage()

    const card = wrapper.find('[data-day="2"] [data-content-id="c-1"]')
    expect(card.exists()).toBe(true)
    await card.trigger('dragstart')
    await wrapper.find('[data-day="5"]').trigger('drop')
    await flushPromises()

    expect(patchMock).toHaveBeenCalledTimes(1)
    const [path, body, options] = patchMock.mock.calls[0]
    expect(path).toBe('/api/v1/plan/content-items/c-1')
    expect(body.schedule_date).toBe('2026-12-05')
    // 改排期是 CAS 写：必须带 If-Match（缺失会被后端 428 拒）
    expect(options.headers['If-Match']).toBe('5')
    wrapper.unmount()
  })
})

describe('营销周期未设置：空态，不摆假入口', () => {
  it('显示空态说明，且不渲染任何 day 格子 / 「+ 添加」', async () => {
    primeApi(PLAN_NO_CYCLE, [])
    const wrapper = await mountPage()

    expect(wrapper.text()).toContain('计划的营销周期还没设置')
    expect(wrapper.text()).toContain('营销周期')
    expect(dayCells(wrapper).length).toBe(0)
    expect(addButtons(wrapper).length).toBe(0)
    wrapper.unmount()
  })
})
