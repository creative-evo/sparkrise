/**
 * 品牌禁用词「本地前置提示」（映射审计唯一 ❌：`go`「去品牌档案」）+ 首页预填。
 *
 * ## 为什么重点测这四件事
 *
 * 1. **匹配规则必须和 `/brands` 表单的说明一致**：中文子串、英文词边界。
 *    英文写成子串会让 `best` 命中 `bestseller`，整批文案被误判违规。
 * 2. **空词表 = 无命中**：不能因为「没维护禁用词」就判违规，也不能反过来
 *    因为「查不到档案」就显示「合规通过」——界面上是「提示不可用」。
 * 3. **命中要真的拦住「确认规划并进入生产」**，且原因文案写明这是本地提示。
 * 4. **首页 6 个输入值只预填一次**（刷新 / 轮询不许覆盖用户已改的值）。
 *
 * 本文件里的断言全部走**真实模块**（`compliance.ts` / `PlanningPage.vue`），
 * 不在测试里重抄实现——重抄会让「测试全绿但生产代码退化」。
 */

import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { Router } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'
import type { Mock } from 'vitest'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import PlanningPage from '@/pages/planning/PlanningPage.vue'
import {
  checkBannedWords,
  collectPlanCheckText,
  complianceBlockReason,
  hitCount,
} from '@/features/plan-calendar/compliance'
import type { BrandView, ContentItemView, PlanView } from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'

const getMock = api.get as unknown as Mock
const patchMock = api.patch as unknown as Mock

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
// 纯模块：匹配规则
// ---------------------------------------------------------------------------

describe('禁用词匹配：规则与 /brands 表单说明一致', () => {
  it('词表为空 → 无命中（不能把「没维护禁用词」当违规）', () => {
    const result = checkBannedWords('任何文本 best 第一品牌', { zh: [], en: [] })
    expect(result).toEqual({ hit: false, zh: [], en: [] })
    expect(hitCount(result)).toBe(0)
  })

  it('中文按子串命中：词出现在句中任意位置都算', () => {
    const result = checkBannedWords('我们的产品是国家级的领先品牌', { zh: ['国家级'], en: [] })
    expect(result.hit).toBe(true)
    expect(result.zh).toEqual(['国家级'])
    expect(result.en).toEqual([])
  })

  it('英文按词边界命中：`best` 命中 `say best`，但不命中 `bestseller`', () => {
    expect(checkBannedWords('say best today', { zh: [], en: ['best'] }).en).toEqual(['best'])
    expect(checkBannedWords('this is a bestseller', { zh: [], en: ['best'] }).hit).toBe(false)
    // 连字符与中文邻接都算边界（`best-seller` / `best咖啡`）
    expect(checkBannedWords('a best-seller', { zh: [], en: ['best'] }).hit).toBe(true)
    expect(checkBannedWords('best咖啡', { zh: [], en: ['best'] }).hit).toBe(true)
    // 下划线在 `\w` 里算词内字符，不能命中
    expect(checkBannedWords('best_seller', { zh: [], en: ['best'] }).hit).toBe(false)
  })

  it('英文大小写不敏感，命中词按档案里的原样回显', () => {
    const result = checkBannedWords('BEST SELLER 全国包邮', { zh: [], en: ['Best'] })
    expect(result.hit).toBe(true)
    // 回显用词表里的写法（用户到品牌档案里能对上），不是文本里的写法
    expect(result.en).toEqual(['Best'])
    // 中文混杂拉丁词时也按小写比，不漏
    expect(checkBannedWords('用 NO.1 形容', { zh: ['no.1'], en: [] }).zh).toEqual(['no.1'])
  })

  it('空词条（只有空白）不参与匹配，不会退化成 includes("") 恒真', () => {
    const result = checkBannedWords('任意文本', { zh: ['  ', ''], en: ['   '] })
    expect(result.hit).toBe(false)
    expect(result.zh).toEqual([])
    expect(result.en).toEqual([])
  })

  it('待检查文本把 6 个来源字段拼成一段（空白字段不进文本）', () => {
    const text = collectPlanCheckText({
      selling: '冷萃咖啡',
      style: '  ',
      scene: '通勤',
      sceneCustom: '',
      audience: '白领',
      promptScript: '前 3 秒钩子',
    })
    expect(text).toBe('冷萃咖啡\n通勤\n白领\n前 3 秒钩子')
  })

  it('禁用原因写清「本地提示 / 不是服务端结论」，不含「已通过」类措辞', () => {
    const reason = complianceBlockReason({ hit: true, zh: ['第一'], en: ['best'] })
    expect(reason).toContain('命中了 2 个品牌禁用词')
    expect(reason).toContain('不是服务端合规结论')
    expect(reason).not.toContain('通过')
  })
})

// ---------------------------------------------------------------------------
// 页面：命中即拦「确认规划并进入生产」 + 首页预填只消费一次
// ---------------------------------------------------------------------------

const PLAN: PlanView = {
  plan_id: 'plan-1',
  product_stage: '',
  audience: '',
  scenes: [],
  selling_points: [],
  content_style: {},
  platforms: [],
  plan_period: '2026-12-01..2026-12-07',
  period_start: '2026-12-01',
  period_end: '2026-12-07',
  status: 'draft',
  budget: null,
  pricing_currency: null,
  knowledge_ids: [],
  brand_constraints: null,
  custom_fields: {},
  workflow_run_id: null,
  revision: '1',
  confirmed_at: null,
  created_at: '2026-12-01T00:00:00+08:00',
  updated_at: '2026-12-01T00:00:00+08:00',
}

const ITEM: ContentItemView = {
  content_id: 'content-1',
  plan_id: 'plan-1',
  schedule_date: '2026-12-02',
  content_type: 'video',
  title: '已写脚本的一条',
  status: 'draft',
  current_script_revision_id: 'rev-1',
  confirmed_script_revision_id: null,
  requires_reconfirmation: false,
  revision: '1',
  updated_at: '2026-12-02T00:00:00+08:00',
}

const BRAND: BrandView = {
  brand_id: 'node-brand-1',
  slogan: null,
  tone_tags: [],
  target_audience: null,
  banned_words_zh: ['最强'],
  banned_words_en: ['Best'],
  brand_colors: [],
  font_spec: null,
  // 品牌名只能从这里对：BrandView 没有独立 `name` 字段
  logo_rules: { name: '星河咖啡' },
  auth_channels: [],
  industry: null,
  revision: '1',
  tree_revision: null,
  created_at: '2026-12-01T00:00:00+08:00',
  updated_at: '2026-12-01T00:00:00+08:00',
}

function primeApis(options: { brands?: BrandView[] } = {}): void {
  getMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/plan/plans') {
      return { items: [{ ...PLAN }], next_cursor: null }
    }
    if (path === '/api/v1/plan/content-items') {
      return { items: [{ ...ITEM }], next_cursor: null }
    }
    if (path === '/api/v1/asset/business-nodes') {
      return {
        items: [
          {
            node_id: 'node-brand-1',
            library_id: 'lib-1',
            parent_node_id: null,
            node_type_code: 'brand',
            display_name: '星河咖啡',
            profile_kind: 'brand',
            attributes: {},
            sort_order: 1,
            revision: '1',
            tree_revision: '1',
          },
        ],
        next_cursor: null,
      }
    }
    if (path === '/api/v1/asset/assets') {
      return { items: [], next_cursor: null }
    }
    if (path === '/api/v1/asset/brands') {
      return { items: options.brands ?? [{ ...BRAND }], next_cursor: null }
    }
    throw new Error(`unexpected GET ${path}`)
  })
}

async function mountPage(query = ''): Promise<{ wrapper: VueWrapper; router: Router }> {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.libraryId = 'lib-1'
  session.capabilities = ['plan_manage', 'content_edit', 'data_view_export']

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/plan', name: 'plan', component: { template: '<div />' } },
      { path: '/brands', name: 'brands', component: { template: '<div />' } },
      { path: '/generate', name: 'generate', component: { template: '<div />' } },
      { path: '/script', name: 'script', component: { template: '<div />' } },
      { path: '/assets', name: 'assets', component: { template: '<div />' } },
    ],
  })
  await router.push(`/plan${query}`)
  await router.isReady()

  const wrapper = mount(PlanningPage, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
    attachTo: document.body,
  })
  await flushPromises()
  await flushPromises()
  await flushPromises()
  return { wrapper, router }
}

function confirmButton(wrapper: VueWrapper) {
  const found = wrapper.findAll('button').find((button) => button.text().includes('确认规划并进入生产'))
  if (!found) {
    throw new Error('找不到按钮：确认规划并进入生产')
  }
  return found
}

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  patchMock.mockReset()
  vi.restoreAllMocks()
  vi.spyOn(console, 'warn').mockImplementation(() => undefined)
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('/plan：命中品牌禁用词时拦住确认，并给两个出口', () => {
  it('卖点命中中文禁用词 → 告警块出现、确认按钮禁用且原因写明是本地提示', async () => {
    primeApis()
    const { wrapper } = await mountPage()

    // 卖点里写「最强」（品牌档案的 zh 禁用词）
    await wrapper.find('#plan-selling').setValue('全网最强的冷萃咖啡')
    await flushPromises()

    const alert = wrapper.find('[data-testid="plan-compliance-alert"]')
    expect(alert.exists()).toBe(true)
    expect(alert.attributes('role')).toBe('alert')
    expect(alert.text()).toContain('最强')
    // 诚实用语：必须写明这不是服务端结论
    expect(alert.text()).toContain('不是服务端合规结论')

    const button = confirmButton(wrapper)
    expect(button.attributes('disabled')).toBeDefined()
    expect(button.attributes('title')).toContain('命中了 1 个品牌禁用词')
    expect(button.attributes('title')).toContain('不是服务端合规结论')

    // 两个出口都在：返回修改（按钮）/ 去品牌档案（带 brand_id 的链接）
    expect(wrapper.find('[data-testid="plan-compliance-back"]').exists()).toBe(true)
    const link = wrapper.find('[data-testid="plan-compliance-brands"]')
    expect(link.attributes('href')).toBe('/brands?brand=node-brand-1')

    wrapper.unmount()
  })

  it('没有命中时不出告警块，确认按钮的禁用原因与禁用词无关', async () => {
    primeApis()
    const { wrapper } = await mountPage()

    await wrapper.find('#plan-selling').setValue('冷萃咖啡 · 晨间通勤')
    await flushPromises()

    expect(wrapper.find('[data-testid="plan-compliance-alert"]').exists()).toBe(false)
    const button = confirmButton(wrapper)
    // 条目还没确认 → 仍然禁用，但原因不是禁用词
    expect(button.attributes('title') ?? '').not.toContain('禁用词')

    wrapper.unmount()
  })

  it('找不到品牌档案 → 明说「禁用词提示不可用」，不假装通过', async () => {
    primeApis({ brands: [] })
    const { wrapper } = await mountPage()

    const note = wrapper.find('[data-testid="plan-compliance-unavailable"]')
    expect(note.exists()).toBe(true)
    expect(note.text()).toContain('未找到当前品牌档案')
    expect(note.text()).toContain('这不代表内容合规')
    wrapper.unmount()
  })
})

describe('/plan：首页「快速开始」的 6 个值只预填一次', () => {
  const QUERY =
    '?from=home&stage=launch&audience=都市白领&scene=晨间通勤&selling=冷萃咖啡&style=轻快&days=7'

  it('6 个字段被预填进草稿，并给出「已带入」提示（不自动提交）', async () => {
    primeApis()
    const { wrapper } = await mountPage(QUERY)

    expect((wrapper.find('#plan-audience').element as HTMLInputElement).value).toBe('都市白领')
    expect((wrapper.find('#plan-scene').element as HTMLInputElement).value).toBe('晨间通勤')
    expect((wrapper.find('#plan-selling').element as HTMLInputElement).value).toBe('冷萃咖啡')
    expect((wrapper.find('#plan-style').element as HTMLInputElement).value).toBe('轻快')
    expect((wrapper.find('#plan-days').element as HTMLInputElement).value).toBe('7')
    expect((wrapper.find('#plan-stage').element as HTMLSelectElement).value).toBe('launch')

    expect(wrapper.text()).toContain('已带入首页填写的内容')
    // 不自动建计划：plan 列表还是 1 条，且没有任何写请求
    expect(patchMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('预填后 query 被清掉，用户再改的值不会被二次覆盖', async () => {
    primeApis()
    const { wrapper, router } = await mountPage(QUERY)
    expect(router.currentRoute.value.query.from).toBeUndefined()

    await wrapper.find('#plan-audience').setValue('我改过的受众')
    await flushPromises()
    await flushPromises()

    expect((wrapper.find('#plan-audience').element as HTMLInputElement).value).toBe('我改过的受众')
    wrapper.unmount()
  })
})
