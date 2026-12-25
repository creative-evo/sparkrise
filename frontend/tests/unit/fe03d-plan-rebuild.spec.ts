/**
 * FE-03D：规划页按原型重做后的契约级单测。
 *
 * 只测「错一次后果重」的四件事：
 *
 * 1. **7 个必填留空时必须拦住**：点「生成提示词脚本」要给出缺哪几项，
 *    且**一个请求都不发**（不许静默提交空值）。
 * 2. **提示词脚本是本地确定性合成**：同样输入 → 同样文本（「重新生成」
 *    不会因为看不见的抖动把用户手改的内容覆盖成另一段）。
 * 3. **周期解析不编数据**：`plan_period` 两种写法都能解析，解析不出来
 *    就返回 `null`（页面据此显示「周期未设置」），不默认 30 天。
 * 4. **界面上不出现英文原始枚举**（`draft` / `confirmed` / `pending` …）：
 *    后端把状态当裸 `str` 返回，展示层必须中文化。
 */

import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'
import type { Mock } from 'vitest'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import PlanningPage from '@/pages/planning/PlanningPage.vue'
import {
  composePromptScript,
  dayAtOffset,
  missingFieldsMessage,
  missingRequiredFields,
  resolveCycle,
} from '@/features/plan-calendar/prompt'
import {
  contentTypeLabel,
  itemStatusLabel,
  planStatusLabel,
  platformLabel,
  runStatusLabel,
} from '@/features/plan-calendar/labels'
import type { ContentItemView, PlanView } from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock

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
// 纯函数
// ---------------------------------------------------------------------------

describe('必填校验：7 个字段留空必须逐项说清', () => {
  it('全空时列出全部 7 项，顺序与原型字段顺序一致', () => {
    const missing = missingRequiredFields({
      stage: '',
      audience: '',
      scene: '',
      sceneCustom: '',
      selling: '',
      style: '',
      days: '',
    })
    expect(missing).toEqual([
      '产品阶段',
      '目标人群',
      '消费场景',
      '自定义场景',
      '核心卖点',
      '内容风格',
      '营销周期',
    ])
  })

  it('营销周期必须正整数：0 / 负数 / 非数字都算缺项，且写清原因', () => {
    const base = {
      stage: 'launch',
      audience: 'a',
      scene: 'b',
      sceneCustom: 'c',
      selling: 'd',
      style: 'e',
    }
    expect(missingRequiredFields({ ...base, days: '0' })).toEqual([
      '营销周期（需为正整数天）',
    ])
    expect(missingRequiredFields({ ...base, days: '-3' })).toEqual([
      '营销周期（需为正整数天）',
    ])
    expect(missingRequiredFields({ ...base, days: '三十' })).toEqual([
      '营销周期（需为正整数天）',
    ])
    expect(missingRequiredFields({ ...base, days: '7' })).toEqual([])
  })

  it('缺项提示带上数量与字段名，而不是笼统的「请完善信息」', () => {
    expect(missingFieldsMessage(['目标人群', '内容风格'])).toBe(
      '还有 2 项必填未完成：目标人群、内容风格',
    )
    expect(missingFieldsMessage([])).toBe('')
  })
})

describe('营销周期解析：两种写法都认，认不出就返回 null（不编 30 天）', () => {
  it('period_start/period_end 优先', () => {
    expect(resolveCycle('2026-12-01', '2026-12-07', null)).toEqual({
      start: '2026-12-01',
      end: '2026-12-07',
      totalDays: 7,
    })
  })

  it('plan_period 的 `..` 与 `~` 两种写法都能解析', () => {
    expect(resolveCycle(null, null, '2026-12-01..2026-12-31')?.totalDays).toBe(31)
    expect(resolveCycle(null, null, '2026-12-01 ~ 2026-12-10')?.totalDays).toBe(10)
  })

  it('解析不出来 → null（页面显示「周期未设置」）', () => {
    expect(resolveCycle(null, null, '待定')).toBeNull()
    expect(resolveCycle(null, null, '')).toBeNull()
    expect(resolveCycle(null, null, null)).toBeNull()
  })

  it('第 N 天 → 具体日期：越界返回 null，不滑到下个月', () => {
    const cycle = { start: '2026-12-30', totalDays: 3 }
    expect(dayAtOffset(cycle, 0)).toBe('2026-12-30')
    expect(dayAtOffset(cycle, 2)).toBe('2027-01-01')
    expect(dayAtOffset(cycle, 3)).toBeNull()
    expect(dayAtOffset(cycle, -1)).toBeNull()
  })
})

describe('中文化映射：英文枚举不上屏', () => {
  it('已知值翻成中文', () => {
    expect(planStatusLabel('draft')).toBe('草稿')
    expect(planStatusLabel('generating')).toBe('生成中')
    expect(itemStatusLabel('confirmed')).toBe('已确认')
    expect(contentTypeLabel('video')).toBe('短视频')
    expect(platformLabel('xiaohongshu')).toBe('小红书')
    expect(runStatusLabel('retrying')).toBe('重试中')
  })

  it('未知值不原样回显英文', () => {
    expect(planStatusLabel('brand_new_state')).toBe('未识别状态')
    expect(itemStatusLabel('queued_by_someone')).toBe('未识别状态')
    expect(platformLabel('tiktok')).toBe('未识别状态')
  })
})

// ---------------------------------------------------------------------------
// 页面：必填留空时要拦住，且不发请求
// ---------------------------------------------------------------------------

const EMPTY_PLAN: PlanView = {
  plan_id: 'plan-empty',
  product_stage: '',
  audience: '',
  scenes: [],
  selling_points: [],
  content_style: {},
  platforms: [],
  // 周期也拿不到：days 必填项同样为空
  plan_period: '待定',
  period_start: null,
  period_end: null,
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

const DRAFT_ITEM: ContentItemView = {
  content_id: 'c-9',
  plan_id: 'plan-empty',
  schedule_date: '2026-12-02',
  content_type: 'video',
  title: '待写脚本的一条',
  status: 'draft',
  current_script_revision_id: null,
  confirmed_script_revision_id: null,
  requires_reconfirmation: false,
  revision: '1',
  updated_at: '2026-12-02T00:00:00+08:00',
}

function primeEmpty(): void {
  getMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/plan/plans') {
      return { items: [{ ...EMPTY_PLAN }], next_cursor: null }
    }
    if (path === '/api/v1/plan/content-items') {
      return { items: [{ ...DRAFT_ITEM }], next_cursor: null }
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

async function mountPage(): Promise<VueWrapper> {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.libraryId = 'lib-1'
  session.capabilities = ['plan_manage', 'content_edit', 'data_view_export']

  const wrapper = mount(PlanningPage, {
    global: { plugins: [pinia, [VueQueryPlugin, { queryClient }]] },
    attachTo: document.body,
  })
  await flushPromises()
  await flushPromises()
  return wrapper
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
  primeEmpty()
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('生成提示词脚本：必填留空时拦住，且一个请求都不发', () => {
  it('7 项全空 → 提示逐项列出，POST 次数为 0', async () => {
    const wrapper = await mountPage()

    await buttonByText(wrapper, '生成提示词脚本').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('还有 7 项必填未完成')
    expect(wrapper.text()).toContain('目标人群')
    expect(wrapper.text()).toContain('营销周期')
    // 不静默提交空值：脚本区仍是「未生成」，也没有任何写请求
    expect(wrapper.text()).toContain('未生成')
    expect(postMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('页面上不出现英文原始枚举（草稿 / 已确认 / 短视频 才是对的）', async () => {
    const wrapper = await mountPage()
    const text = wrapper.text()

    expect(text).toContain('草稿')
    expect(text).toContain('短视频')
    expect(/\b(draft|confirmed|pending|ready|failed)\b/i.test(text)).toBe(false)
    wrapper.unmount()
  })
})

/**
 * 空库（还没有任何计划）时**不整页留白**。
 *
 * 原型 `renderPlan`（`SparkRise(2).html:1477-1499`）无论有没有数据都摆出
 * 「营销目标 / 提示词脚本 / 内容日历」三块，只在素材为空时给「暂无素材」兜底。
 * 此前空库只剩一个空态块，整页看起来是空的。
 */
describe('空库：三块照常渲染，只多一条提示', () => {
  function primeNoPlan(): void {
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/plan/plans') {
        return { items: [], next_cursor: null }
      }
      if (path === '/api/v1/plan/content-items') {
        return { items: [], next_cursor: null }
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

  it('页面仍有营销目标 / 提示词脚本 / 内容日历，并给出新建入口', async () => {
    primeNoPlan()
    const wrapper = await mountPage()
    const text = wrapper.text()

    expect(wrapper.find('[data-testid="plan-empty-hint"]').exists()).toBe(true)
    expect(text).toContain('还没有营销计划')
    expect(text).toContain('新建一个计划')
    // 原型三块都在
    expect(text).toContain('营销目标')
    expect(text).toContain('先选定产品素材，再补充目标要素；必填项留空会提示')
    expect(text).toContain('提示词脚本（可编辑）')
    expect(text).toContain('内容日历')
    // 素材兜底文案（原型同款）
    expect(text).toContain('暂无素材，请先在素材库上传')
    wrapper.unmount()
  })
})

/**
 * 提示词脚本对齐原型 `buildPromptScript`（`SparkRise(2).html:1448-1461`）。
 *
 * 用户的原话：「提示词出现专业术语，用户不理解，可以参考原型提示词」。
 * 所以脚本里只留原型那几行，**不出现**任何模型侧行话（钩子 / 绝对化用语 /
 * 内容规划）或内部字段名（custom_fields / run / PATCH …）。
 */
const PROMPT_TERMS_NOT_ALLOWED = [
  '钩子',
  '绝对化用语',
  '内容规划',
  'custom_fields',
  'run',
  'PATCH',
  '白名单',
  'AS-16',
  'sha256',
  'object_key',
]

describe('提示词脚本：对齐原型、去专业术语', () => {
  const form = {
    brandName: '星野咖啡',
    stageLabel: '新品上市',
    audience: '通勤白领',
    scene: '通勤',
    sceneCustom: '办公室下午茶',
    selling: '0 糖冷萃、冷热双饮',
    style: '轻松种草',
    days: '7',
    price: '¥19.9 起',
    platforms: ['抖音', '小红书'],
    assetNames: ['主视觉图', '冷萃瓶身'],
    views: '6' as const,
  }

  it('输出就是原型那几行，且同样输入永远得到同样文本', () => {
    const script = composePromptScript(form)

    expect(script).toContain('【品牌】星野咖啡')
    expect(script).toContain('【目标】新品上市 · 面向 通勤白领 · 风格 轻松种草')
    expect(script).toContain('【产品素材】主视觉图、冷萃瓶身 · 6 视图')
    expect(script).toContain('【价格/优惠】¥19.9 起')
    expect(script).toContain('【消费场景】通勤 / 办公室下午茶')
    expect(script).toContain('【核心卖点】0 糖冷萃、冷热双饮')
    expect(script).toContain('【投放平台】抖音 / 小红书')
    expect(script).toContain('【营销周期】7 天')
    expect(script).toContain('【输出要求】30 秒竖屏 9:16 短视频分镜脚本 + 各平台标题与口播文案。')
    // 确定性：重新生成不会把用户手改过的版本换成另一段
    expect(composePromptScript(form)).toBe(script)

    for (const term of PROMPT_TERMS_NOT_ALLOWED) {
      expect(script, `提示词脚本不该出现「${term}」`).not.toContain(term)
    }
  })

  it('空值有兜底（未命名品牌 / 待补充 / 抖音），不出现 null', () => {
    const script = composePromptScript({
      ...form,
      brandName: null,
      assetNames: [],
      price: '',
      platforms: [],
      scene: '',
      sceneCustom: '',
      views: '3',
    })

    expect(script).toContain('【品牌】未命名品牌')
    expect(script).toContain('【产品素材】品牌主视觉 / 产品图 · 3 视图')
    expect(script).toContain('【价格/优惠】待补充')
    expect(script).toContain('【消费场景】通勤 / 日常')
    expect(script).toContain('【投放平台】抖音')
    expect(script).not.toContain('null')
    for (const term of PROMPT_TERMS_NOT_ALLOWED) {
      expect(script, `提示词脚本不该出现「${term}」`).not.toContain(term)
    }
  })

  it('页面上（含 title / placeholder）不出现内部技术术语', async () => {
    const wrapper = await mountPage()
    // html() 会把模板注释也序列化出来：先剔掉注释，只扫用户能看到 / 悬停能看到的内容
    const html = wrapper.html().replace(/<!--[\s\S]*?-->/g, '')
    const forbidden: [string, RegExp][] = [
      ['custom_fields', /custom_fields/],
      ['PATCH', /\bPATCH\b/],
      ['白名单', /白名单/],
      ['AS-16', /AS-16/],
      ['sha256', /sha256/],
      ['object_key', /object_key/],
      ['钩子', /钩子/],
      ['绝对化用语', /绝对化用语/],
      ['未调用模型', /未调用模型/],
      ['run', /\brun\b/],
      ['后端', /后端/],
      ['路由', /路由/],
    ]
    for (const [label, pattern] of forbidden) {
      expect(pattern.test(html), `页面上不该出现「${label}」`).toBe(false)
    }
    // 原型文案还在（脚本说明 / 输出包含）
    expect(wrapper.text()).toContain('脚本按上面的营销目标自动整理')
    expect(wrapper.text()).toContain('输出包含：可编辑提示词脚本 · 短视频分镜 · 多平台标题与口播文案')
    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 三个「不可用控件」修复：商品链接提取输入框 / 产品阶段 / 生成视频和文案
// ---------------------------------------------------------------------------

describe('页面控件不再是灰着的死控件', () => {
  it('商品链接提取：输入框可输入，说明是一行普通中文（按钮暂不开放）', async () => {
    const wrapper = await mountPage()

    const input = wrapper.find('#plan-extract-link')
    expect(input.exists()).toBe(true)
    expect(input.attributes('disabled')).toBeUndefined()
    await input.setValue('https://item.taobao.com/item.htm?id=1')
    expect((input.element as HTMLInputElement).value).toBe('https://item.taobao.com/item.htm?id=1')

    expect(wrapper.text()).toContain('链接提取暂未开放：可以先到素材库手动上传素材与商品图。')
    expect(wrapper.text()).not.toContain('asset 域')
    wrapper.unmount()
  })

  it('产品阶段：select 不再 disabled；改了会按新阶段预填「新建计划」而不是假保存', async () => {
    const wrapper = await mountPage()

    const select = wrapper.find('#plan-stage')
    expect(select.exists()).toBe(true)
    expect(select.attributes('disabled')).toBeUndefined()

    await select.setValue('launch')
    await flushPromises()
    // 不写库：PATCH 一次都不发
    expect(postMock).not.toHaveBeenCalled()
    // 选择必须留在下拉框上（不能悄悄弹回旧值，用户会以为「没反应」）
    expect((select.element as HTMLSelectElement).value).toBe('launch')
    expect(wrapper.text()).toContain('产品阶段不能就地修改')
    // 并打开按新阶段预填的新建计划弹窗
    const dialogs = wrapper.findAll('dialog')
    const newPlan = dialogs.find((d) => d.text().includes('新建营销计划'))
    expect(newPlan?.attributes('open')).toBeDefined()
    wrapper.unmount()
  })

  it('生成视频和文案：始终可点；有已确认条目带 content_id，没有则带脚本进生产页', async () => {
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/plan/plans') return { items: [{ ...EMPTY_PLAN }], next_cursor: null }
      if (path === '/api/v1/plan/content-items') {
        // 待确认条目没有已确认脚本（`DRAFT_ITEM.status = 'draft'`）
        return { items: [{ ...DRAFT_ITEM }], next_cursor: null }
      }
      if (path === '/api/v1/asset/business-nodes') return { items: [], next_cursor: null }
      if (path === '/api/v1/asset/assets') return { items: [], next_cursor: null }
      throw new Error(`unexpected GET ${path}`)
    })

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
        { path: '/plan', name: 'plan', component: PlanningPage },
        { path: '/generate', name: 'generate', component: { template: '<div />' } },
      ],
    })
    await router.push('/plan')
    await router.isReady()

    const wrapper = mount(
      { template: '<router-view />' },
      {
        global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
        attachTo: document.body,
      },
    )
    await flushPromises()
    await flushPromises()

    // 先把提示词脚本写进去：脚本驱动模式要求 prompt 非空
    await wrapper.find('.script-box textarea').setValue('夏日新品冷萃咖啡上市，晨间通勤场景')
    await flushPromises()

    const button = wrapper.find('[data-testid="plan-go-generate"]')
    expect(button.exists()).toBe(true)
    expect(button.attributes('disabled')).toBeUndefined()

    await button.trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/generate')
    // 没有已确认条目 → 脚本驱动模式（不带 content_id）
    expect(router.currentRoute.value.query.content_id).toBeUndefined()
    expect(router.currentRoute.value.query.from).toBe('script')
    wrapper.unmount()
  })
})
