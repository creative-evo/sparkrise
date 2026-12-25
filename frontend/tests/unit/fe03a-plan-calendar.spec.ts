/**
 * FE-03A 契约级单测：只测「错一次后果重」的五处。
 *
 * 1. 月历必须渲染出**当月的天数格**（28/29/30/31），且补位不影响计数
 * 2. 点日历卡片 → 右侧展开该条目的排期与脚本
 * 3. 未确认的修订必须标「草稿（未确认）」
 * 4. 确认弹窗必须写清「确认哪一版」：版本号 + 指纹前缀 + 摘要，且提交的
 *    `script_revision_id` 就是弹窗里那一版
 * 5. 脚本草稿未保存时离开路由 → 先确认；拒绝后不跳转
 */

import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { defineComponent, h } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { RouterView, createMemoryHistory, createRouter } from 'vue-router'
import type { Router } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'
import type { Mock } from 'vitest'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import {
  buildMonthCells,
  buildWeekCells,
  daysInMonth,
} from '@/features/plan-calendar/calendar'
import CalendarGrid from '@/features/plan-calendar/CalendarGrid.vue'
import PlanningPage from '@/pages/planning/PlanningPage.vue'
import type { ContentItemView, PlanView, RevisionSummary, ScriptRevisionView } from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock

// ---------------------------------------------------------------------------
// jsdom 没有实现 <dialog> 的 showModal/close（Dialog.vue 用的是原生元素），
// 这里补最小实现：只关心「打开/关闭 + close 事件」，不模拟焦点陷阱。
// ---------------------------------------------------------------------------

beforeAll(() => {
  const proto = HTMLDialogElement.prototype as unknown as Record<string, unknown>
  if (typeof proto.showModal !== 'function') {
    proto.showModal = function showModal(this: HTMLDialogElement) {
      this.setAttribute('open', '')
    }
    proto.close = function close(this: HTMLDialogElement) {
      this.removeAttribute('open')
      this.dispatchEvent(new Event('close'))
    }
  }
})

// ---------------------------------------------------------------------------
// 夹具
// ---------------------------------------------------------------------------

const PLAN: PlanView = {
  plan_id: 'plan-1',
  product_stage: 'launch',
  audience: '一线城市 25-35 岁通勤白领',
  scenes: ['通勤'],
  selling_points: ['省时', '轻量'],
  content_style: {},
  platforms: ['douyin'],
  plan_period: '2026-12 至 2027-01',
  period_start: '2026-12-01',
  period_end: '2027-01-31',
  status: 'draft',
  budget: '10000.00',
  pricing_currency: 'CNY',
  knowledge_ids: [],
  brand_constraints: null,
  custom_fields: {},
  workflow_run_id: null,
  revision: '3',
  confirmed_at: null,
  created_at: '2026-12-01T00:00:00+08:00',
  updated_at: '2026-12-02T00:00:00+08:00',
}

const ITEM: ContentItemView = {
  content_id: 'c-1',
  plan_id: 'plan-1',
  // 必须落在计划的第 1~7 天窗口内（规划页 7 列日历按周期起点切周）
  schedule_date: '2026-12-02',
  content_type: 'video',
  title: '通勤咖啡续命',
  status: 'draft',
  current_script_revision_id: 'rev-2',
  confirmed_script_revision_id: 'rev-1',
  requires_reconfirmation: true,
  revision: '5',
  updated_at: '2026-12-05T00:00:00+08:00',
}

const REVISIONS: RevisionSummary[] = [
  {
    script_revision_id: 'rev-2',
    version_no: 2,
    title: '通勤咖啡续命 v2',
    status: 'draft',
    confirmed_by: null,
    confirmed_at: null,
    created_at: '2026-12-05T00:00:00+08:00',
  },
  {
    script_revision_id: 'rev-1',
    version_no: 1,
    title: '通勤咖啡续命 v1',
    status: 'confirmed',
    confirmed_by: 'acc-1',
    confirmed_at: '2026-12-04T00:00:00+08:00',
    created_at: '2026-12-03T00:00:00+08:00',
  },
]

/** rev-1（历史版本）自己的内容指纹：与 rev-2 故意不同，用于抓「误用 current 的 hash」。 */
const HISTORY_CONTENT_HASH = '1111222233334444555566667777888899990000aaaabbbbccccddddeeeeffff'

const DETAIL: ScriptRevisionView = {
  script_revision_id: 'rev-2',
  content_id: 'c-1',
  version_no: 2,
  title: '通勤咖啡续命 v2',
  script: '开场：地铁站口的咖啡车。今天我们不聊效率，聊续命。',
  storyboard: null,
  bgm_suggestion: null,
  cover_suggestion: null,
  input_hash: 'abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890',
  /** 内容指纹：由后端逐行现算（PL-07），前端只搬运。故意用与 input_hash
   *  不同的值，好让「提交的是哪一个」可被区分。 */
  content_hash: '9f8e7d6c5b4a39281706f5e4d3c2b1a09f8e7d6c5b4a39281706f5e4d3c2b1a0',
  source_service: null,
  source_version_id: null,
  status: 'draft',
  confirmed_by: null,
  confirmed_at: null,
  revision: '1',
  created_at: '2026-12-05T00:00:00+08:00',
  updated_at: '2026-12-05T00:00:00+08:00',
}

/**
 * 每次 GET 都返回**新的引用**（`[...]` / `{...}`），不是模块级常量的引用。
 *
 * 为什么必须这样：vue-query 的 `structuralSharing` 对「同一个对象/数组引用」
 * 判为未变化，refetch 后页面**静默不重渲染**——测试会假绿或假红，且很难
 * 归因（真实后端每次返回新 JSON，所以只有 mock 会踩这个坑）。
 * 这条是 `fe-script` 实测踩过后同步过来的。
 */
function primeApi(): void {
  getMock.mockImplementation(async (path: string) => {
    // 列表接口是 `Page{items,next_cursor}`（`31` §1）；前端 api.ts 会跟
    // next_cursor 翻页，所以这里给 `next_cursor: null` 表示「只有一页」。
    if (path === '/api/v1/plan/plans') {
      return { items: [{ ...PLAN }], next_cursor: null }
    }
    if (path === '/api/v1/plan/content-items') {
      return { items: [{ ...ITEM }], next_cursor: null }
    }
    // 规划页新读的两处真实数据：品牌/项目名（业务节点树）与产品素材 chips
    if (path === '/api/v1/asset/business-nodes') {
      return { items: [], next_cursor: null }
    }
    if (path === '/api/v1/asset/assets') {
      return { items: [], next_cursor: null }
    }
    if (path === '/api/v1/plan/content-items/c-1') {
      return { ...ITEM }
    }
    if (path === '/api/v1/plan/content-items/c-1/script-revisions') {
      // `PL-04` 也已是 `Page{items,next_cursor}`（`31:121`），与上面两个列表同构。
      // 漏了这层包裹会让 `fetchAllPages` 读到 undefined.items 而抛错——
      // 4 条用例一起红，但根因只有这一个。
      return { items: REVISIONS.map((row) => ({ ...row })), next_cursor: null }
    }
    if (path === '/api/v1/plan/script-revisions/rev-2') {
      return { ...DETAIL }
    }
    if (path === '/api/v1/plan/script-revisions/rev-1') {
      // 历史版本的 content_hash 是**那一版自己的**（后端逐行现算，不会为 null）
      return {
        ...DETAIL,
        script_revision_id: 'rev-1',
        version_no: 1,
        status: 'confirmed',
        content_hash: HISTORY_CONTENT_HASH,
      }
    }
    throw new Error(`unexpected GET ${path}`)
  })

  postMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/plan/content-items/c-1/confirmations') {
      return {
        content_id: 'c-1',
        script_revision_id: 'rev-2',
        confirmed_hash: 'f'.repeat(64),
        requires_reconfirmation: false,
        status: 'confirmed',
      }
    }
    throw new Error(`unexpected POST ${path}`)
  })
}

interface Harness {
  wrapper: VueWrapper
  router: Router
}

async function mountPage(): Promise<Harness> {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.libraryId = 'lib-1'
  session.capabilities = ['plan_manage', 'content_edit']

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'plan', component: PlanningPage },
      // 规划页有「在脚本页打开」链接（`:to="{ name: 'script' }"`）。
      // 用 `name` 跳转要求目标路由**必须已注册**，否则 RouterLink 解析失败
      // 会把整棵子树渲染崩掉（表现为一堆 ``empty DOMWrapper``）。
      { path: '/script', name: 'script', component: defineComponent({ render: () => h('div', 'script') }) },
      { path: '/other', name: 'other', component: defineComponent({ render: () => h('div', 'other') }) },
    ],
  })
  await router.push('/')

  const Wrapper = defineComponent({ render: () => h(RouterView) })
  const wrapper = mount(Wrapper, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
    attachTo: document.body,
  })
  await flushPromises()
  await flushPromises()
  return { wrapper, router }
}

function buttonByText(wrapper: VueWrapper, text: string) {
  const found = wrapper.findAll('button').find((button) => button.text().includes(text))
  if (!found) {
    throw new Error(`找不到按钮：${text}`)
  }
  return found
}

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  postMock.mockReset()
  vi.restoreAllMocks()
  vi.spyOn(console, 'warn').mockImplementation(() => undefined)
  primeApi()
})

afterEach(() => {
  document.body.innerHTML = ''
})

// ---------------------------------------------------------------------------
// 1. 月历格子数
// ---------------------------------------------------------------------------

describe('月历：格数必须是当月天数，补位不算', () => {
  it('28/29/30/31 天都渲染出对应数量的本月格', () => {
    const cases: Array<[number, number, number]> = [
      [2026, 2, 28],
      [2028, 2, 29],
      [2026, 4, 30],
      [2026, 1, 31],
      [2026, 12, 31],
    ]
    for (const [year, month, expected] of cases) {
      const wrapper = mount(CalendarGrid, {
        props: {
          cells: buildMonthCells(year, month),
          items: [],
          mode: 'month',
          selectedId: null,
          today: '1999-01-01',
        },
      })
      expect(daysInMonth(year, month)).toBe(expected)
      expect(wrapper.findAll('[data-in-month="true"]').length).toBe(expected)
      // 补齐后的总格数必须是整周
      expect(wrapper.findAll('[data-date]').length % 7).toBe(0)
      wrapper.unmount()
    }
  })

  it('单元格数量随补位变化（2 月不必强行 6 行）', () => {
    // 2026-02-01 是周日 → 前补 6 格，28 天 → 34 → 35 格（5 行）
    expect(buildMonthCells(2026, 2).length).toBe(35)
    expect(buildWeekCells('2026-12-10').length).toBe(7)
  })
})

// ---------------------------------------------------------------------------
// 2. 点卡片右侧展开
// ---------------------------------------------------------------------------

describe('日历同页：点卡片，右侧展开该条目', () => {
  it('未选中卡片时不打开脚本抽屉（页面上没有修订面板）', async () => {
    const { wrapper } = await mountPage()
    expect(wrapper.text()).not.toContain('排期与类型')
    expect(wrapper.findAll('[data-revision-id]').length).toBe(0)
    wrapper.unmount()
  })

  it('点卡片后右侧出现排期表单与脚本修订', async () => {
    const { wrapper } = await mountPage()
    await wrapper.find('[data-content-id="c-1"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('排期与类型')
    expect(wrapper.text()).toContain('通勤咖啡续命')
    expect(wrapper.text()).toContain('脚本修订')
    // 脚本正文来自 PL-07，而不是内容项里（内容项没有正文字段）
    expect(wrapper.text()).toContain('地铁站口的咖啡车')
    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 3. 草稿标记
// ---------------------------------------------------------------------------

describe('修订列表：未确认必须显式标记', () => {
  it('draft 版本显示「草稿（未确认）」，已确认版本显示「已确认」', async () => {
    const { wrapper } = await mountPage()
    await wrapper.find('[data-content-id="c-1"]').trigger('click')
    await flushPromises()

    const rows = wrapper.findAll('[data-revision-id]')
    expect(rows.length).toBe(2)
    const draftRow = rows.find((row) => row.attributes('data-revision-id') === 'rev-2')
    const confirmedRow = rows.find((row) => row.attributes('data-revision-id') === 'rev-1')
    expect(draftRow?.text()).toContain('草稿（未确认）')
    expect(confirmedRow?.text()).toContain('已确认')
    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 4. 确认锁版本
// ---------------------------------------------------------------------------

describe('确认：必须说清并锁住「确认的是哪一版」', () => {
  it('弹窗显示版本号 + 指纹前缀 + 摘要，提交的 revision_id 就是那一版', async () => {
    const { wrapper } = await mountPage()
    await wrapper.find('[data-content-id="c-1"]').trigger('click')
    await flushPromises()

    await buttonByText(wrapper, '确认这一版').trigger('click')
    await flushPromises()
    await flushPromises()

    const dialogText = wrapper.text()
    expect(dialogText).toContain('正在确认')
    expect(dialogText).toContain('v2')
    // 弹窗里的「内容指纹」是后端给这一版的 content_hash（rev-2 → 9f8e7d6c…）
    expect(dialogText).toContain('9f8e7d6c')
    // 不能是**别的版本**的 hash（rev-1 是 11112222…）
    expect(dialogText).not.toContain('11112222')
    // 生成输入指纹（PL-07 的 input_hash）只作参考展示，且与提交值不同
    expect(dialogText).toContain('abcdef12')
    expect(dialogText).toContain('摘要：')
    expect(dialogText).toContain('地铁站口的咖啡车')

    await buttonByText(wrapper, '确认 v2').trigger('click')
    await flushPromises()

    expect(postMock).toHaveBeenCalledTimes(1)
    const [path, body, options] = postMock.mock.calls[0]
    expect(path).toBe('/api/v1/plan/content-items/c-1/confirmations')
    expect(body.script_revision_id).toBe('rev-2')

    /*
     * 指纹必须是**正在查看的那一版**由后端算出的 `content_hash`，原样回传：
     * - `toBe` 防「又回去自算」或「抄错了字段」；
     * - `not.toBe` 防「用了别的版本的 hash」——这条才是关键，
     *   因为「读 current 而不是 viewing」这个 bug 在单版本场景下测不出来
     *   （viewing === current 时两者本来就相同）。这里 rev-1 与 rev-2 的
     *   hash 故意不同，任何一次误取都会落到 not.toBe 上。
     */
    expect(body.input_hash).toBe(DETAIL.content_hash)
    expect(body.input_hash).not.toBe(HISTORY_CONTENT_HASH)
    // 与「生成输入指纹」是两回事，不能混用
    expect(body.input_hash).not.toBe(DETAIL.input_hash)
    // If-Match 用的是内容项的 revision（CAS），不是修订版本号
    expect(options.headers['If-Match']).toBe('5')
    wrapper.unmount()
  })

  /**
   * 「只能确认当前版本」这条闸门必须有测试盯着。
   *
   * 用户可以在修订列表里翻看任一历史版本；如果那时「确认」还能点，
   * 就会确认一个**生产根本不会读**的版本（生产读 `current_script_revision_id`），
   * 用户以为批准了 v1，实际生产跑的仍是 v2 —— 静默的错误批准。
   *
   * 这个用例在「单版本」场景下测不出来（viewing === current 时按钮本就可用），
   * 所以必须显式切到历史版本再断言。
   */
  it('翻看历史版本时确认被禁用，并说明原因', async () => {
    const { wrapper } = await mountPage()
    await wrapper.find('[data-content-id="c-1"]').trigger('click')
    await flushPromises()

    // 切到 v1（historical，current 是 v2）
    const historyRow = wrapper
      .findAll('[data-revision-id]')
      .find((row) => row.attributes('data-revision-id') === 'rev-1')
    expect(historyRow).toBeTruthy()
    await historyRow!.trigger('click')
    await flushPromises()

    const confirmButton = buttonByText(wrapper, '确认这一版')
    expect(confirmButton.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('只能确认当前版本（生产读的是它）')

    // 切回当前版本后恢复可用
    const currentRow = wrapper
      .findAll('[data-revision-id]')
      .find((row) => row.attributes('data-revision-id') === 'rev-2')
    await currentRow!.trigger('click')
    await flushPromises()
    expect(buttonByText(wrapper, '确认这一版').attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 5. 脏守卫
// ---------------------------------------------------------------------------

describe('脏守卫：草稿未保存时离开先确认', () => {
  it('拒绝后就留在原路由', async () => {
    const confirmSpy = vi.fn(() => false)
    vi.stubGlobal('confirm', confirmSpy)

    const { wrapper, router } = await mountPage()
    await wrapper.find('[data-content-id="c-1"]').trigger('click')
    await flushPromises()

    await buttonByText(wrapper, '编辑（新增修订）').trigger('click')
    await flushPromises()

    // 抽屉里的脚本文本域（页面上还有一个「提示词脚本」文本域，不能用 find('textarea')）
    const textarea = wrapper.find('.sr-dialog textarea')
    await textarea.setValue('改了一半的正文，还没来得及保存')

    await router.push('/other')
    await flushPromises()

    expect(confirmSpy).toHaveBeenCalled()
    expect(router.currentRoute.value.path).toBe('/')
    wrapper.unmount()
  })

  it('没有草稿时直接离开，不打扰用户', async () => {
    const confirmSpy = vi.fn(() => true)
    vi.stubGlobal('confirm', confirmSpy)

    const { wrapper, router } = await mountPage()
    await router.push('/other')
    await flushPromises()

    expect(confirmSpy).not.toHaveBeenCalled()
    expect(router.currentRoute.value.path).toBe('/other')
    wrapper.unmount()
  })
})
