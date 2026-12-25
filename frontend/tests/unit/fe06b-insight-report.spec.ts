/**
 * FE-06B 的契约级单测：只测「错一次后果重」的五处（`23` §7 FE-06）。
 *
 * 1. `/report` 缺 `type`/`id` → 可恢复错误，**一个请求都不发**
 * 2. `type` 非法 → 拒绝（同样零请求）
 * 3. 导入失败行可展开、可翻页（`IN-02` 游标；不是一句「导入失败」）
 * 4. 0 分母显示「—」，不出现 NaN / Infinity
 * 5. 重复窗口先提示、未确认不提交
 *
 * 另外钉住两件后端事实：
 * - `evidence_status=insufficient` 且 `conclusion=null` 时页面显示「数据不足」
 * - 建议只能来自证据里带 `suggestion_id` 的条目（没有列表接口，不虚构）
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import ReportPage from '@/pages/report/ReportPage.vue'
import InsightPage from '@/pages/insight/InsightPage.vue'
import RowErrors from '@/features/import-metrics/RowErrors.vue'
import ObservationTable from '@/features/import-metrics/ObservationTable.vue'
import ImportPanel from '@/features/import-metrics/ImportPanel.vue'
import { formatRatio, ratioOf } from '@/features/import-metrics/metricRules'
import { extractSuggestions, parseReportQuery } from '@/features/inspect-report/reportRules'
import type {
  InsightReportView,
  MetricObservationView,
  MetricRowErrorList,
} from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock

// ---------------------------------------------------------------------------
// 造数据（字段对齐后端白名单）
// ---------------------------------------------------------------------------

function makeObservation(overrides: Partial<MetricObservationView> = {}): MetricObservationView {
  return {
    observation_id: 'obs-1',
    content_id: 'cnt-1',
    platform: 'douyin',
    platform_account_ref: 'acc-1',
    data_source: 'import',
    metric_date: '2026-12-10',
    window_start: '2026-12-10T00:00:00Z',
    window_end: '2026-12-10T23:59:59Z',
    caliber_version: 'v1',
    counts: { impressions: 1000, clicks: 25 },
    spend: null,
    revenue: null,
    currency: null,
    public_metrics: null,
    ...overrides,
  }
}

function makeReport(overrides: Partial<InsightReportView> = {}): InsightReportView {
  return {
    report_id: 'rep-1',
    report_type: 'content_performance',
    target_id: 'cnt-1',
    conclusion: '这条内容在曝光稳定的情况下点击率偏低。',
    evidence_status: 'sufficient',
    evidence: [],
    data_hash: 'abc123',
    model_version_id: null,
    prompt_version_id: null,
    result_schema_version: 'v1',
    revision: '2',
    created_at: '2026-12-11T00:00:00Z',
    ...overrides,
  }
}

function primeSession(capabilities: string[]): void {
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.workspaceId = 'ws-1'
  session.libraryId = 'lib-1'
  session.capabilities = capabilities
}

async function mountReport(query: Record<string, string>) {
  const pinia = createPinia()
  setActivePinia(pinia)
  primeSession(['data_view_export', 'plan_manage'])

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'home', component: { template: '<div />' } },
      { path: '/data', name: 'data', component: { template: '<div />' } },
      { path: '/report', name: 'report', component: ReportPage },
    ],
  })
  await router.push({ path: '/report', query })

  const wrapper = mount(ReportPage, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  await flushPromises()
  return wrapper
}

async function mountPlain(component: unknown, props: Record<string, unknown>) {
  const pinia = createPinia()
  setActivePinia(pinia)
  primeSession(['data_view_export', 'plan_manage', 'asset_manage'])
  const wrapper = mount(component as never, {
    props: props as never,
    global: { plugins: [pinia, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  postMock.mockReset()
})

// ---------------------------------------------------------------------------
// 1/2. /report 的参数校验：缺参、非法 type 都零请求
// ---------------------------------------------------------------------------

describe('/report 参数校验：可恢复错误，不猜', () => {
  it('没有 type → 可恢复错误 + 返回入口，且一个请求都不发', async () => {
    const wrapper = await mountReport({})
    expect(wrapper.text()).toContain('缺少 type 参数')
    expect(wrapper.text()).toContain('返回数据页')
    expect(getMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('只有 type 没有 id → 可恢复错误，零请求', async () => {
    const wrapper = await mountReport({ type: 'content_performance' })
    expect(wrapper.text()).toContain('缺少 id 参数')
    expect(getMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('type 不在后端枚举里 → 拒绝并列出合法值，零请求', async () => {
    const wrapper = await mountReport({ type: 'bogus_type', id: 'rep-1' })
    expect(wrapper.text()).toContain('type 不合法')
    expect(wrapper.text()).toContain('content_performance')
    expect(getMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('parseReportQuery 直接钉住三种失败', () => {
    expect(parseReportQuery({}).ok).toBe(false)
    expect(parseReportQuery({ type: 'custom' }).ok).toBe(false)
    const bad = parseReportQuery({ type: 'x', id: 'rep-1' })
    expect(bad.ok).toBe(false)
    if (!bad.ok) {
      expect(bad.problem.code).toBe('invalid-type')
    }
    const good = parseReportQuery({ type: 'custom', id: 'rep-1' })
    expect(good.ok && good.id).toBe('rep-1')
  })
})

// ---------------------------------------------------------------------------
// 报告正文：结论 / 数据不足 / 建议
// ---------------------------------------------------------------------------

describe('报告正文', () => {
  it('合法参数 → 读报告并渲染结论与证据', async () => {
    getMock.mockResolvedValue(
      makeReport({
        evidence: [
          { title: '曝光趋势', metric: 'impressions', value: 1000, caliber_version: 'v1' },
        ],
      }),
    )
    const wrapper = await mountReport({ type: 'content_performance', id: 'rep-1' })
    expect(getMock).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('这条内容在曝光稳定的情况下点击率偏低。')
    expect(wrapper.text()).toContain('曝光趋势')
    expect(wrapper.text()).toContain('1000')
    wrapper.unmount()
  })

  it('conclusion=null（证据不足）→ 明说「数据不足」，不给假结论', async () => {
    getMock.mockResolvedValue(
      makeReport({ conclusion: null, evidence_status: 'insufficient', evidence: [] }),
    )
    const wrapper = await mountReport({ type: 'content_performance', id: 'rep-1' })
    expect(wrapper.text()).toContain('数据不足')
    expect(wrapper.text()).not.toContain('曝光稳定的情况下点击率偏低')
    wrapper.unmount()
  })

  it('建议只从证据里的 suggestion_id 认，不虚构列表', async () => {
    getMock.mockResolvedValue(
      makeReport({
        evidence: [
          { suggestion_id: 'sug-1', suggestion: '把前 3 秒的口播换成直给卖点', status: 'ready' },
        ],
      }),
    )
    const wrapper = await mountReport({ type: 'content_performance', id: 'rep-1' })
    expect(wrapper.text()).toContain('把前 3 秒的口播换成直给卖点')
    expect(wrapper.findAll('button').some((b) => b.text() === '采纳')).toBe(true)
    wrapper.unmount()

    expect(extractSuggestions([{ foo: 1 }, { suggestion_id: 'sug-2', text: '加大投放' }])).toEqual([
      { suggestionId: 'sug-2', text: '加大投放', status: null, applied: false },
    ])
  })
})

// ---------------------------------------------------------------------------
// 3. 导入失败行：可展开 + 游标翻页
// ---------------------------------------------------------------------------

describe('导入失败行（IN-02）', () => {
  it('展开后按游标翻页，逐行显示行号/列名/说明', async () => {
    const page1: MetricRowErrorList = {
      items: [
        {
          row_error_id: 're-1',
          row_no: 2,
          column_name: 'impressions',
          error_code: 'INVALID_NUMBER',
          safe_detail: '不是合法整数',
          status: 'open',
          created_at: '2026-12-11T00:00:00Z',
        },
        {
          row_error_id: 're-2',
          row_no: 3,
          column_name: 'metric_date',
          error_code: 'INVALID_DATE',
          safe_detail: '日期格式不合法',
          status: 'open',
          created_at: '2026-12-11T00:00:00Z',
        },
      ],
      next_cursor: 3,
    }
    const page2: MetricRowErrorList = {
      items: [
        {
          row_error_id: 're-3',
          row_no: 9,
          column_name: 'platform',
          error_code: 'UNKNOWN_PLATFORM',
          safe_detail: '平台不在白名单',
          status: 'open',
          created_at: '2026-12-11T00:00:00Z',
        },
      ],
      next_cursor: null,
    }
    getMock.mockImplementation(async (_path: string, options: { query?: { cursor?: number } }) =>
      options?.query?.cursor ? page2 : page1,
    )

    const wrapper = await mountPlain(RowErrors, { importId: 'imp-1', open: true })
    expect(wrapper.text()).toContain('INVALID_NUMBER')
    expect(wrapper.text()).toContain('不是合法整数')
    expect(wrapper.text()).toContain('已加载')
    expect(wrapper.text()).toContain('2')

    const more = wrapper.findAll('button').find((b) => b.text().includes('加载更多失败行'))
    expect(more).toBeTruthy()
    await more!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('UNKNOWN_PLATFORM')
    // 第二页 next_cursor=null：不再画「加载更多」
    expect(wrapper.findAll('button').some((b) => b.text().includes('加载更多失败行'))).toBe(false)

    // 第二次请求带了第一页的 next_cursor（游标，不是页码）
    expect(getMock).toHaveBeenLastCalledWith(
      '/api/v1/insight/metric-imports/imp-1/row-errors',
      expect.objectContaining({ query: expect.objectContaining({ cursor: 3 }) }),
    )
    wrapper.unmount()
  })

  it('收起状态零请求', async () => {
    const wrapper = await mountPlain(RowErrors, { importId: 'imp-1', open: false })
    expect(getMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 4. 0 分母
// ---------------------------------------------------------------------------

describe('0 分母显示「—」', () => {
  it('ratioOf 区分 0 分母与缺失，formatRatio 不给 NaN/Infinity', () => {
    expect(formatRatio(0, 0)).toBe('—')
    expect(formatRatio(25, 0)).toBe('—')
    expect(formatRatio(25, null)).toBe('—')
    expect(formatRatio(25, 1000)).toBe('0.025')
    const zero = ratioOf(3, 0)
    expect(zero.ok).toBe(false)
    if (!zero.ok) {
      expect(zero.reason).toBe('zero-denominator')
    }
    expect(formatRatio(1, 0)).not.toBe('Infinity')
    expect(formatRatio(0, 0)).not.toBe('NaN')
  })

  it('页面：播放 0 次的那一行比率是「—」，不是 0 也不是 NaN', async () => {
    const wrapper = await mountPlain(ObservationTable, {
      observations: [
        makeObservation({ observation_id: 'obs-0', counts: { impressions: 0, clicks: 0 } }),
        makeObservation({
          observation_id: 'obs-1',
          counts: { impressions: 1000, clicks: 25 },
          metric_date: '2026-12-11',
        }),
      ],
    })
    const text = wrapper.text()
    expect(text).not.toContain('NaN')
    expect(text).not.toContain('Infinity')
    const cells = wrapper.findAll('.observations__ratio-cell')
    expect(cells).toHaveLength(2)
    expect(cells[0]!.text()).toBe('—')
    expect(cells[1]!.text()).toBe('0.025')
    expect(cells[0]!.attributes('title')).toContain('分母为 0')
    wrapper.unmount()
  })

  it('混币种只提示，不合计', async () => {
    const wrapper = await mountPlain(ObservationTable, {
      observations: [
        makeObservation({ observation_id: 'a', currency: 'CNY', spend: '10.00' }),
        makeObservation({ observation_id: 'b', currency: 'USD', spend: '3.00' }),
      ],
    })
    expect(wrapper.text()).toContain('多种币种')
    expect(wrapper.text()).toContain('不做跨币种合计')
    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 5. 重复窗口
// ---------------------------------------------------------------------------

describe('重复窗口：不静默覆盖', () => {
  it('该窗口已有数据 → 先提示，未勾选确认不提交', async () => {
    const wrapper = await mountPlain(ImportPanel, {
      observations: [
        makeObservation({
          platform: 'douyin',
          window_start: '2026-12-10T00:00:00Z',
          window_end: '2026-12-10T23:59:59Z',
        }),
      ],
      canImport: true,
      canUpload: true,
      libraryId: 'lib-1',
    })

    const inputs = wrapper.findAll('input')
    const platform = inputs.find((i) => i.attributes('placeholder') === '如 douyin')
    await platform!.setValue('douyin')

    const datetimeInputs = wrapper.findAll('input[type="datetime-local"]')
    await datetimeInputs[0]!.setValue('2026-12-10T08:00')
    await datetimeInputs[1]!.setValue('2026-12-10T20:00')
    await flushPromises()

    expect(wrapper.text()).toContain('该窗口已有')
    expect(wrapper.text()).toContain('确认覆盖')

    // 选一个文件、点导入：被重复窗口守卫拦住，不发任何请求
    const fileInput = wrapper.find('input[type="file"]')
    const file = new File(['a,b'], 'metrics.csv', { type: 'text/csv' })
    Object.defineProperty(fileInput.element, 'files', { value: [file], configurable: true })
    await fileInput.trigger('change')

    const importButton = wrapper.findAll('button').find((b) => b.text() === '导入文件')
    expect(importButton).toBeTruthy()
    await importButton!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('需先确认覆盖')
    expect(postMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('没有窗口交集时不提示覆盖', async () => {
    const wrapper = await mountPlain(ImportPanel, {
      observations: [
        makeObservation({
          platform: 'douyin',
          window_start: '2026-12-01T00:00:00Z',
          window_end: '2026-12-01T23:59:59Z',
        }),
      ],
      canImport: true,
      canUpload: true,
      libraryId: 'lib-1',
    })
    const platform = wrapper.findAll('input').find((i) => i.attributes('placeholder') === '如 douyin')
    await platform!.setValue('douyin')
    const datetimeInputs = wrapper.findAll('input[type="datetime-local"]')
    await datetimeInputs[0]!.setValue('2026-12-10T08:00')
    await datetimeInputs[1]!.setValue('2026-12-10T20:00')
    await flushPromises()
    expect(wrapper.text()).not.toContain('该窗口已有')
    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// /data 页面：三层空态
// ---------------------------------------------------------------------------

describe('/data 无数据（按原型 renderData 重做后；不再有演示开关）', () => {
  it('没有指标 → 页面结构照旧，KPI 给 — 并给「导入 / 去分发」的下一步', async () => {
    getMock.mockResolvedValue({ items: [], caliber_version: null })

    const pinia = createPinia()
    setActivePinia(pinia)
    primeSession(['data_view_export', 'plan_manage'])

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', name: 'home', component: { template: '<div />' } },
        { path: '/data', name: 'data', component: InsightPage },
      ],
    })
    await router.push('/data')

    const wrapper = mount(InsightPage, {
      global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
    })
    await flushPromises()
    await flushPromises()

    const text = wrapper.text()
    // 页头与结构照原型在（无数据时整页不塌）
    expect(text).toContain('数据回流与 AI 分析迭代 Agent')
    expect(text).toContain('指标看板、单素材报告、批次对比与迭代建议一键回流')
    // 没有数据：KPI 是 —，并给一条可操作的引导（含去分发入口）
    expect(wrapper.find('[data-testid="insight-empty-hint"]').exists()).toBe(true)
    expect(text).toContain('去分发内容')
    expect(text).toContain('播放量—')
    // 原型的「空态演示 / 返回演示数据」两个演示按钮已按用户要求删除
    expect(text).not.toContain('空态演示')
    expect(text).not.toContain('返回演示数据')
    // **不许**出现原型里的演示 KPI 数字
    expect(text).not.toContain('128.4')
    expect(text).not.toContain('8.7%')
    wrapper.unmount()
  })

  it('读取失败 → 错误态带 trace_id', async () => {
    const { ApiError } = await import('@/shared/api/errors')
    getMock.mockRejectedValue(
      new ApiError({
        kind: 'http',
        httpStatus: 400,
        code: 'E0001',
        message: '指标服务不可用',
        traceId: 'trace-xyz',
      }),
    )

    const pinia = createPinia()
    setActivePinia(pinia)
    primeSession(['data_view_export', 'plan_manage'])

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', name: 'home', component: { template: '<div />' } },
        { path: '/data', name: 'data', component: InsightPage },
      ],
    })
    await router.push('/data')

    const wrapper = mount(InsightPage, {
      global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
    })
    await flushPromises()
    await flushPromises()

    expect(wrapper.text()).toContain('指标读取失败')
    // 追踪编号不上屏（内部标识），只留 data-trace-id 供排查
    expect(wrapper.text()).not.toContain('trace-xyz')
    wrapper.unmount()
  })
})
