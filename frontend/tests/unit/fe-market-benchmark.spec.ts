/**
 * W4/C5 行业对标前端验收（`fe-market-benchmark`）：
 *
 * - 纯规则：证据行解析 / 差异格式化 / 样本摘要 / 限制汇总 / 31:148 请求构造 / 状态标签；
 * - BenchmarkPanel UI-1：能力为空给原因且 0 市场请求、缺 `follower_band` 不渲染粉丝档、
 *   无对标能力按钮禁用、无自有数据只给导入提示；
 * - 两步流：未确认不 POST；确认后 IN-09 body（purpose=benchmark/quote 0 点）；
 *   完成后 IN-05 body（cohort_ref=①的 query_id、target_ids、window、observation_age 缺省 all）；
 *   insufficient 无 run_id → 样本不足、不轮询；有 run_id → 复用页面 pollRun 一次；
 * - ReportPage：热门样本警示、指标表、零中位数备注、invalid 作废且不渲染模型文字；
 * - 固定失败预判移除（不再出现「本环境未注册 insight.report 端口」）；
 * - 隔离（UI-3）：不发 IN-01/03/04 写请求；无对标能力时 KPI 照常；对标 run 失败不影响 reportState。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { errorCodeLabel } from '@/shared/lib/errorLabels'
import type {
  BenchmarkSampleSummary,
  InsightReportView,
  MetricObservationView,
  RunSnapshot,
} from '@/shared/api/types'
import BenchmarkPanel from '@/features/insight/BenchmarkPanel.vue'
import InsightPage from '@/pages/insight/InsightPage.vue'
import ReportPage from '@/pages/report/ReportPage.vue'
import ReportRequestForm from '@/features/inspect-report/ReportRequestForm.vue'
import { evidenceStatusLabel } from '@/features/inspect-report'
import {
  BENCHMARK_QUOTE_ACTION,
  INSIGHT_BENCHMARK_MODEL_VERSION_ID,
  benchmarkIdempotencyKey,
  benchmarkQuote,
  buildIndustryBenchmarkRequest,
} from '@/features/insight/api'
import {
  benchmarkLimitations,
  formatBenchmarkDiff,
  formatSampleSummary,
  parseBenchmarkRows,
} from '@/features/insight/metrics'
import type { ContentRow, DateRange } from '@/features/insight'
import {
  makeAccepted,
  makeCapPlatform,
  makeCapabilities,
  makeContent,
  makeEvidence,
  makeSession,
  makeView,
} from './market-fixtures'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock

const POLL_WAIT = 2250

function primeSession(capabilities: string[] = ['data_view_export', 'plan_manage']): void {
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.accountId = 'acc-1'
  session.tenantId = 'tenant-1'
  session.workspaceId = 'ws-1'
  session.libraryId = 'lib-1'
  session.capabilities = capabilities
}

async function settle(): Promise<void> {
  await flushPromises()
  await flushPromises()
  await flushPromises()
}

async function waitFor(ms: number): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, ms))
  await settle()
}

function makeRow(contentId: string): ContentRow {
  return {
    contentId,
    platforms: ['douyin'],
    plays: 100,
    engagement: 0.1,
    completion: null,
    series: [1, 2, 3],
    observations: 2,
  }
}

function makeObservation(overrides: Partial<MetricObservationView> = {}): MetricObservationView {
  return {
    observation_id: 'obs-1',
    content_id: 'cnt-1',
    platform: 'douyin',
    platform_account_ref: 'acc-1',
    data_source: 'import',
    metric_date: '2026-12-07',
    window_start: '2026-12-07T00:00:00Z',
    window_end: '2026-12-07T23:59:59Z',
    caliber_version: 'v1',
    counts: { views: 100, likes: 10, comments: 4, shares: 2 },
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

function makeSummary(overrides: Partial<BenchmarkSampleSummary> = {}): BenchmarkSampleSummary {
  return {
    n_works: 35,
    n_authors: 12,
    n_works_raw: 40,
    window: { start: '2026-12-01', end: '2026-12-07', timezone: 'Asia/Shanghai' },
    source_label: '热门样本参考（非行业全量）',
    sample_bias: true,
    algorithm_version: 'benchmark-median-iqr-v1',
    limitations: ['热门样本不可推断行业分位/排名'],
    ...overrides,
  }
}

const BENCHMARK_EVIDENCE: unknown[] = [
  {
    metric: 'likes',
    self_value: '10',
    median: '5',
    q1: '3',
    q3: '7',
    abs_diff: '5',
    rel_change: '1',
    n_works: 40,
    n_authors: 12,
    exclusions: { missing_value: 3, estimated: 1 },
    algorithm_version: 'benchmark-median-iqr-v1',
  },
  {
    metric: 'comments',
    self_value: '4',
    median: '0',
    q1: '0',
    q3: '1',
    abs_diff: '4',
    rel_change: null,
    n_works: 38,
    n_authors: 11,
    exclusions: { missing_value: 2 },
    algorithm_version: 'benchmark-median-iqr-v1',
  },
  {
    metric: 'shares',
    self_value: '2',
    median: '3',
    q1: '2',
    q3: '4',
    abs_diff: '-1',
    rel_change: '-0.3333',
    n_works: 36,
    n_authors: 10,
    exclusions: {},
    algorithm_version: 'benchmark-median-iqr-v1',
  },
  { metric: 'sample', n_works: 35, n_authors: 12 },
]

function makeBenchmarkReport(overrides: Partial<InsightReportView> = {}): InsightReportView {
  return makeReport({
    report_type: 'industry_benchmark',
    target_id: 'cnt-1',
    conclusion: '本人点赞高于样本中位数。',
    evidence_status: 'partial',
    sample_summary: makeSummary(),
    evidence: BENCHMARK_EVIDENCE,
    evidence_refs: [
      makeEvidence({
        evidence_id: 'mev-1',
        query_ref: 'mkt-cohort-1',
        call_ref: 'mcall-secret-1',
        observed_at: '2026-12-07T01:00:00Z',
      }),
      makeEvidence({
        evidence_id: 'mev-2',
        query_ref: 'mkt-cohort-1',
        call_ref: 'mcall-secret-2',
        observed_at: '2026-12-07T03:00:00Z',
      }),
    ],
    cohort_ref: 'mkt-cohort-1',
    ...overrides,
  })
}

function makeRun(overrides: Partial<RunSnapshot> = {}): RunSnapshot {
  return {
    owner_service: 'insight',
    run_id: 'run-bmk-1',
    status: 'succeeded',
    run_type: 'insight_report',
    stage: null,
    progress: 100,
    last_event_seq: 1,
    revision: '1',
    error_code: null,
    terminal: true,
    created_at: '2026-12-22T00:00:00Z',
    updated_at: '2026-12-22T00:00:00Z',
    ...overrides,
  }
}

function benchmarkCaps(overrides: Parameters<typeof makeCapabilities>[0] = {}) {
  return makeCapabilities({
    purpose: 'benchmark',
    expires_at: '2099-01-01T00:00:00Z',
    platforms: [
      makeCapPlatform({
        capabilities: ['search_content', 'get_ranking'],
        filters: ['category_id', 'window', 'follower_band'],
        sorts: [],
        metrics: ['likes', 'comments', 'shares'],
        limitations: ['热门样本参考（非行业全量）', '仅展示样本参考，不出行业分位'],
      }),
    ],
    ...overrides,
  })
}

function benchmarkView(overrides: Parameters<typeof makeView>[0] = {}) {
  return makeView({
    query_id: 'mkt-cohort-1',
    capability: 'get_ranking',
    status: 'succeeded',
    items: [makeContent()],
    coverage: {
      items: 35,
      calls: 1,
      page: 1,
      duplicates_dropped: 0,
      provider_order: 'provider_default',
      total_known: false,
      sample_bias: true,
      groups: [],
      groups_excluded: 0,
    },
    warnings: [{ code: 'MARKET_SAMPLE_BIAS', message: '供应商原文不应上屏' }],
    expires_at: '2099-01-01T00:00:00Z',
    ...overrides,
  })
}

function benchmarkAccepted(queryId = 'mkt-cohort-1') {
  return makeAccepted({
    query_id: queryId,
    status: 'accepted',
    expires_at: '2099-01-01T00:00:00Z',
  })
}

type GetHandler = unknown | ((path: string, options?: unknown) => unknown)
type PostHandler = (body: unknown) => unknown

function mockGets(routes: Record<string, GetHandler>, fallback: GetHandler = { items: [] }): void {
  getMock.mockImplementation(async (path: string, options?: unknown) => {
    if (path in routes) {
      const value = routes[path]
      return typeof value === 'function'
        ? (value as (p: string, o?: unknown) => unknown)(path, options)
        : value
    }
    return typeof fallback === 'function'
      ? (fallback as (p: string, o?: unknown) => unknown)(path, options)
      : fallback
  })
}

function mockPosts(routes: Record<string, PostHandler>): void {
  postMock.mockImplementation(async (path: string, body: unknown) => {
    const handler = routes[path]
    if (!handler) {
      throw new Error(`unexpected POST ${path}`)
    }
    return handler(body)
  })
}

async function mountPanel(options: {
  rows?: ContentRow[]
  range?: DateRange | null
  canWrite?: boolean
  pollRun?: Mock
  runSnapshot?: RunSnapshot | null
} = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  primeSession()
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'home', component: { template: '<div />' } },
      { path: '/data', name: 'data', component: { template: '<div />' } },
      { path: '/report', name: 'report', component: { template: '<div />' } },
    ],
  })
  await router.push('/data')
  const wrapper = mount(BenchmarkPanel, {
    props: {
      rows: options.rows ?? [makeRow('cnt-1'), makeRow('cnt-2')],
      range:
        options.range === undefined ? { from: '2026-12-01', to: '2026-12-07' } : options.range,
      caliberVersions: ['v1'],
      canWrite: options.canWrite ?? true,
      writeReason: options.canWrite === false ? '需要 data_view_export + plan_manage' : undefined,
      titleOf: (id: string) => (id === 'cnt-1' ? '我的作品一' : id),
      pollRun: options.pollRun,
      runSnapshot: options.runSnapshot ?? null,
    } as never,
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
  })
  await settle()
  return { wrapper, router }
}

async function confirmCohort(root: ReturnType<typeof mount>): Promise<void> {
  const ack = root.find('.query-confirm input[type="checkbox"]')
  expect(ack.exists()).toBe(true)
  await ack.setValue(true)
  await flushPromises()
  const button = root
    .findAll('.query-confirm button')
    .find((item) => item.text().includes('确认并发起查询'))
  expect(button).toBeTruthy()
  await button!.trigger('click')
  await settle()
  await waitFor(POLL_WAIT)
}

async function pickTargetsAndGenerate(root: ReturnType<typeof mount>): Promise<void> {
  const count = root.findAll('[data-testid="benchmark-targets"] input[type="checkbox"]').length
  expect(count).toBeGreaterThan(0)
  for (let index = 0; index < count; index += 1) {
    const boxes = root.findAll('[data-testid="benchmark-targets"] input[type="checkbox"]')
    await boxes[index]!.setValue(true)
    await flushPromises()
  }
  const generate = root.find('[data-testid="benchmark-generate"]')
  expect((generate.element as HTMLButtonElement).disabled).toBe(false)
  await generate.trigger('click')
  await settle()
}

async function mountReport(query: Record<string, string>) {
  const pinia = createPinia()
  setActivePinia(pinia)
  primeSession()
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
  await settle()
  return wrapper
}

async function mountInsight() {
  const pinia = createPinia()
  setActivePinia(pinia)
  primeSession()
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'home', component: { template: '<div />' } },
      { path: '/data', name: 'data', component: InsightPage },
      { path: '/report', name: 'report', component: { template: '<div />' } },
      { path: '/publish', name: 'publish', component: { template: '<div />' } },
      { path: '/auth', name: 'auth', component: { template: '<div />' } },
    ],
  })
  await router.push('/data')
  const wrapper = mount(InsightPage, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
  })
  await settle()
  return { wrapper, router }
}

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  postMock.mockReset()
})

afterEach(() => {
  queryClient.clear()
})

// ---------------------------------------------------------------------------
// 1. 纯规则
// ---------------------------------------------------------------------------

describe('行业对标纯规则', () => {
  it('parseBenchmarkRows 只认指标行，中文标签 likes/comments/shares', () => {
    const rows = parseBenchmarkRows(BENCHMARK_EVIDENCE)
    expect(rows).toHaveLength(3)
    expect(rows.map((row) => row.metricLabel)).toEqual(['点赞', '评论', '分享'])
    expect(rows[0]!.selfValue).toBe('10')
    expect(rows[0]!.median).toBe('5')
    expect(rows[0]!.exclusions).toEqual({ missing_value: 3, estimated: 1 })
    expect(rows[1]!.relChange).toBeNull()
    expect(rows[2]!.relChange).toBe('-0.3333')
    // 防御式：非对象/缺字段/样本行全部忽略，不抛
    expect(parseBenchmarkRows([null, 1, 'x', { metric: 'sample', n_works: 1 }, { metric: 'likes' }])).toEqual([])
  })

  it('formatBenchmarkDiff：+100.0% / -12.5% / 零中位数备注（不丢精度、不除零）', () => {
    expect(formatBenchmarkDiff({ relChange: '1', absDiff: '5', median: '5' })).toEqual({
      relative: '+100.0%',
      absolute: '+5',
      note: null,
    })
    expect(formatBenchmarkDiff({ relChange: '-0.125', absDiff: '-1', median: '8' }).relative).toBe(
      '-12.5%',
    )
    expect(formatBenchmarkDiff({ relChange: '0.3333', absDiff: '1', median: '3' }).relative).toBe(
      '+33.3%',
    )
    const zero = formatBenchmarkDiff({ relChange: null, absDiff: '2', median: '0' })
    expect(zero.relative).toBe('—')
    expect(zero.absolute).toBe('+2')
    expect(zero.note).toBe('样本中位数为 0，仅显示绝对差')
    // 大数相对差不经 Number：精度保持十进制字符串
    expect(formatBenchmarkDiff({ relChange: '0.0001', absDiff: '1', median: '10000' }).relative).toBe(
      '0.0%',
    )
  })

  it('formatSampleSummary：样本量/窗口/来源，偏样本加标记', () => {
    expect(formatSampleSummary(makeSummary())).toBe(
      '有效作品 35 条 / 作者 12 位 · 窗口 2026-12-01~2026-12-07（Asia/Shanghai）· 来源：热门样本参考（非行业全量） · 偏样本',
    )
    const clean = formatSampleSummary(
      makeSummary({ n_works: 8, n_authors: 3, sample_bias: false, source_label: '样本参考（非行业全量）' }),
    )
    expect(clean).toContain('有效作品 8 条 / 作者 3 位')
    expect(clean).not.toContain('偏样本')
    expect(formatSampleSummary(null)).toBe('')
  })

  it('benchmarkLimitations：limitations + insufficient 汇总各指标 exclusions 成可读行', () => {
    const rows = parseBenchmarkRows(BENCHMARK_EVIDENCE.slice(0, 1))
    const lines = benchmarkLimitations(makeSummary(), 'insufficient', rows)
    expect(lines).toContain('热门样本不可推断行业分位/排名')
    expect(lines.some((line) => line.includes('样本不足'))).toBe(true)
    expect(lines.some((line) => line.includes('点赞：缺失 3 / 估算 1'))).toBe(true)
    const invalid = benchmarkLimitations(makeSummary(), 'invalid', [])
    expect(invalid.some((line) => line.includes('数字校验未通过'))).toBe(true)
  })

  it('buildIndustryBenchmarkRequest 只产出 31:148 字段（绝不含 target_id/date_from/date_to）', () => {
    const request = buildIndustryBenchmarkRequest({
      targetIds: ['cnt-1', 'cnt-2', 'cnt-1'],
      window: { from: '2026-12-01', to: '2026-12-07' },
      caliberVersion: 'v1',
      cohortRef: 'mkt-1',
      commandId: 'cmd-1',
    })
    expect(request.report_type).toBe('industry_benchmark')
    expect(request.target_ids).toEqual(['cnt-1', 'cnt-2'])
    expect(request.window_start).toBe('2026-12-01')
    expect(request.window_end).toBe('2026-12-07')
    expect(request.caliber_version).toBe('v1')
    expect(request.cohort_ref).toBe('mkt-1')
    expect(request.observation_age).toBe('all')
    expect(request.timezone).toBe('Asia/Shanghai')
    expect(request.quote).toEqual({
      quote_id: BENCHMARK_QUOTE_ACTION,
      action: BENCHMARK_QUOTE_ACTION,
      cost_points: 0,
    })
    expect(request.model_version_id).toBe(INSIGHT_BENCHMARK_MODEL_VERSION_ID)
    expect(request.command_id).toBe('cmd-1')
    expect('target_id' in request).toBe(false)
    expect('date_from' in request).toBe(false)
    expect('date_to' in request).toBe(false)

    const custom = buildIndustryBenchmarkRequest({
      targetIds: ['cnt-1'],
      window: { from: '2026-12-01', to: '2026-12-07' },
      caliberVersion: 'v1',
      cohortRef: 'mkt-1',
      observationAge: '8-14d',
      timezone: 'UTC',
      modelVersionId: null,
    })
    expect(custom.observation_age).toBe('8-14d')
    expect(custom.timezone).toBe('UTC')
    expect('model_version_id' in custom).toBe(false)
  })

  it('benchmarkQuote / benchmarkIdempotencyKey：0 点且稳定，条件变化换键', () => {
    expect(benchmarkQuote()).toEqual({
      quote_id: 'insight.industry_benchmark',
      action: 'insight.industry_benchmark',
      cost_points: 0,
    })
    const first = benchmarkIdempotencyKey('mkt-1', ['cnt-1', 'cnt-2'], {
      from: '2026-12-01',
      to: '2026-12-07',
    })
    const same = benchmarkIdempotencyKey('mkt-1', ['cnt-1', 'cnt-2'], {
      from: '2026-12-01',
      to: '2026-12-07',
    })
    const reordered = benchmarkIdempotencyKey('mkt-1', ['cnt-2', 'cnt-1'], {
      from: '2026-12-01',
      to: '2026-12-07',
    })
    const otherWindow = benchmarkIdempotencyKey('mkt-1', ['cnt-1', 'cnt-2'], {
      from: '2026-12-01',
      to: '2026-12-08',
    })
    expect(first).toBe(same)
    expect(reordered).not.toBe(first)
    expect(otherWindow).not.toBe(first)
    expect(first.length).toBeLessThanOrEqual(150)
  })

  it('evidenceStatusLabel 补 partial / invalid，未知值回原串不抛', () => {
    expect(evidenceStatusLabel('partial')).toBe('部分可比')
    expect(evidenceStatusLabel('invalid')).toBe('证据无效（数字校验未通过）')
    expect(evidenceStatusLabel('sufficient')).toBe('证据充分')
    expect(evidenceStatusLabel('insufficient')).toBe('数据不足')
    expect(evidenceStatusLabel('weird_status')).toBe('weird_status')
    expect(evidenceStatusLabel('')).toBe('未知')
  })

  it('旧通用报告表单下拉过滤掉 industry_benchmark（只留旧 6 类）', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    primeSession()
    const wrapper = mount(ReportRequestForm, {
      props: { canCreate: true, defaultCaliber: 'v1' },
      global: { plugins: [pinia] },
    })
    const options = wrapper.findAll('option').map((item) => item.text())
    expect(options).toHaveLength(6)
    expect(options.some((text) => text.includes('industry_benchmark') || text.includes('行业对标'))).toBe(false)
    expect(options.some((text) => text.includes('content_performance'))).toBe(true)
    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 2. ReportPage：对标证据区
// ---------------------------------------------------------------------------

describe('ReportPage 对标证据（industry_benchmark）', () => {
  it('热门样本警示 + 指标表（本人值/中位数/四分位/差异/样本量/剔除原因）+ 零中位数备注 + 证据引用', async () => {
    getMock.mockResolvedValue(makeBenchmarkReport())
    const wrapper = await mountReport({ type: 'industry_benchmark', id: 'rep-1' })
    expect(wrapper.find('[data-testid="report-benchmark"]').exists()).toBe(true)
    const text = wrapper.text()
    expect(text).toContain('对标证据')
    expect(text).toContain('有效作品 35 条 / 作者 12 位')
    expect(text).toContain('部分可比')

    const bias = wrapper.find('[data-testid="report-benchmark-bias"]')
    expect(bias.exists()).toBe(true)
    expect(bias.text()).toContain('热门样本参考')
    expect(bias.text()).toContain('不能推断行业分位或排名')

    const table = wrapper.find('[data-testid="report-benchmark-table"]')
    expect(table.exists()).toBe(true)
    const rows = table.findAll('tbody tr')
    expect(rows).toHaveLength(3)

    const first = rows[0]!.findAll('td').map((cell) => cell.text())
    expect(first[0]).toBe('点赞')
    expect(first[1]).toBe('10')
    expect(first[2]).toBe('5')
    expect(first[3]).toBe('3~7')
    expect(first[4]).toContain('+100.0%')
    expect(first[5]).toBe('40')
    expect(first[6]).toBe('12')
    expect(first[7]).toContain('缺失 3')

    const second = rows[1]!.findAll('td').map((cell) => cell.text())
    expect(second[1]).toBe('4')
    expect(second[2]).toBe('0')
    expect(second[4]).toContain('—')
    expect(second[4]).toContain('样本中位数为 0，仅显示绝对差')
    expect(rows[2]!.text()).toContain('-33.3%')

    expect(wrapper.find('[data-testid="report-benchmark-limitations"]').text()).toContain(
      '热门样本不可推断行业分位/排名',
    )
    const refs = wrapper.find('[data-testid="report-benchmark-refs"]')
    expect(refs.text()).toContain('证据引用 2 条')
    expect(refs.text()).toContain('mev-1')
    expect(refs.text()).toContain('mkt-cohort-1')
    expect(refs.text()).not.toContain('mcall-secret')
    // 已走结构化对标证据表，不再走通用 EvidenceList（不展示原始英文键/嵌套 JSON）
    expect(text).not.toContain('证据与数字来源')
    expect(text).not.toContain('self_value')
    expect(text).not.toContain('algorithm_version')
    expect(text).not.toContain('missing_value')
    wrapper.unmount()
  })

  it('evidence_status=invalid → 报告作废空态，不渲染任何 conclusion 文字', async () => {
    getMock.mockResolvedValue(
      makeBenchmarkReport({
        evidence_status: 'invalid',
        conclusion: '模型捏造的结论：点赞是行业第一',
      }),
    )
    const wrapper = await mountReport({ type: 'industry_benchmark', id: 'rep-1' })
    const text = wrapper.text()
    expect(text).toContain('数字校验未通过，报告作废')
    expect(text).toContain('证据无效（数字校验未通过）')
    expect(wrapper.find('[data-testid="report-benchmark-invalid"]').exists()).toBe(true)
    expect(text).not.toContain('模型捏造的结论')
    expect(text).not.toContain('行业第一')
    wrapper.unmount()
  })

  it('benchmark insufficient + conclusion 空 → 样本不足空态', async () => {
    getMock.mockResolvedValue(
      makeBenchmarkReport({ evidence_status: 'insufficient', conclusion: null }),
    )
    const wrapper = await mountReport({ type: 'industry_benchmark', id: 'rep-1' })
    expect(wrapper.text()).toContain('样本不足，无结论')
    expect(wrapper.find('[data-testid="report-benchmark-insufficient"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('旧类型报告不渲染对标区，渲染与原来一致', async () => {
    getMock.mockResolvedValue(
      makeReport({
        report_type: 'content_performance',
        conclusion: '旧类型的结论照常展示。',
        evidence: [{ title: '曝光趋势', metric: 'impressions', value: 1000 }],
      }),
    )
    const wrapper = await mountReport({ type: 'content_performance', id: 'rep-1' })
    expect(wrapper.find('[data-testid="report-benchmark"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('旧类型的结论照常展示。')
    expect(wrapper.text()).toContain('曝光趋势')
    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 3. BenchmarkPanel UI-1：能力门控 / 缺字段不渲染 / 无自有数据
// ---------------------------------------------------------------------------

describe('BenchmarkPanel UI-1：能力与字段门控', () => {
  it('purpose=benchmark 能力为空 → 显示原因、不渲染筛选/确认、不发市场 POST', async () => {
    mockGets({
      '/api/v1/insight/market-capabilities': makeCapabilities({
        purpose: 'benchmark',
        platforms: [],
        expires_at: '2099-01-01T00:00:00Z',
      }),
    })
    const { wrapper } = await mountPanel()
    expect(getMock).toHaveBeenCalledWith(
      '/api/v1/insight/market-capabilities',
      expect.objectContaining({ query: { purpose: 'benchmark' } }),
    )
    expect(getMock).toHaveBeenCalledTimes(1)
    expect(wrapper.find('[data-testid="benchmark-capability-reason"]').text()).toContain(
      '暂无可用的市场数据能力',
    )
    expect(wrapper.find('.market-filters').exists()).toBe(false)
    expect(wrapper.find('.query-confirm').exists()).toBe(false)
    const generate = wrapper.find('[data-testid="benchmark-generate"]')
    expect((generate.element as HTMLButtonElement).disabled).toBe(true)
    expect(wrapper.find('[data-testid="benchmark-generate-reason"]').text()).toContain(
      '暂无可用的市场数据能力',
    )
    expect(postMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('缺 follower_band filter 时粉丝档控件不渲染（类目/时间窗照常）', async () => {
    mockGets({
      '/api/v1/insight/market-capabilities': benchmarkCaps({
        platforms: [
          makeCapPlatform({
            capabilities: ['get_ranking'],
            filters: ['category_id', 'window'],
            sorts: [],
          }),
        ],
      }),
    })
    const { wrapper } = await mountPanel()
    const filters = wrapper.find('.market-filters')
    expect(filters.exists()).toBe(true)
    expect(filters.text()).toContain('类目')
    expect(filters.text()).toContain('开始日期')
    expect(filters.text()).not.toContain('粉丝档')
    expect(filters.find('select').exists()).toBe(false)
    expect(postMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('能力缺 get_ranking（无行业对标样本能力）→ 生成按钮禁用并给出原因', async () => {
    mockGets({
      '/api/v1/insight/market-capabilities': benchmarkCaps({
        platforms: [
          makeCapPlatform({
            capabilities: ['search_content'],
            filters: ['category_id', 'window'],
            sorts: [],
          }),
        ],
      }),
    })
    const { wrapper } = await mountPanel()
    expect(wrapper.find('[data-testid="benchmark-capability-reason"]').text()).toContain(
      '不支持行业对标样本查询',
    )
    expect(wrapper.find('.market-filters').exists()).toBe(false)
    const generate = wrapper.find('[data-testid="benchmark-generate"]')
    expect((generate.element as HTMLButtonElement).disabled).toBe(true)
    expect(wrapper.find('[data-testid="benchmark-generate-reason"]').text()).toContain(
      '不支持行业对标样本查询',
    )
    expect(postMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('无自有数据 → 只提示「先导入或同步自有指标」，不渲染表单、不发市场请求', async () => {
    mockGets({ '/api/v1/insight/market-capabilities': benchmarkCaps() })
    const { wrapper } = await mountPanel({ rows: [] })
    expect(wrapper.text()).toContain('先导入或同步自有指标')
    expect(wrapper.find('[data-testid="benchmark-step-report"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="benchmark-targets"]').exists()).toBe(false)
    expect(wrapper.findAll('input[type="checkbox"]')).toHaveLength(0)
    expect(postMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 4. 两步流：IN-09 → IN-10 → IN-05
// ---------------------------------------------------------------------------

describe('BenchmarkPanel 两步流', () => {
  it('未确认不 POST；确认后 IN-09 body 合规；样本完成后 IN-05 body 合规；insufficient 不轮询可跳转', async () => {
    const postCalls: { path: string; body: unknown }[] = []
    mockGets({
      '/api/v1/insight/market-capabilities': benchmarkCaps(),
      '/api/v1/insight/market-queries/mkt-cohort-1': benchmarkView(),
    })
    mockPosts({
      '/api/v1/insight/market-queries': (body) => {
        postCalls.push({ path: '/api/v1/insight/market-queries', body })
        return benchmarkAccepted('mkt-cohort-1')
      },
      '/api/v1/insight/report-requests': (body) => {
        postCalls.push({ path: '/api/v1/insight/report-requests', body })
        return {
          report_id: 'rep-bmk-1',
          status: 'insufficient',
          evidence_status: 'insufficient',
          data_hash: 'hash-1',
          note: '样本不足（<30 条或 <10 位作者），未调用模型',
        }
      },
    })
    const pollRun = vi.fn()
    const { wrapper, router } = await mountPanel({ pollRun })

    // 未勾选确认：按钮禁用、零 POST
    const confirmButton = wrapper
      .findAll('.query-confirm button')
      .find((item) => item.text().includes('确认并发起查询'))!
    expect((confirmButton.element as HTMLButtonElement).disabled).toBe(true)
    expect(postMock).not.toHaveBeenCalled()

    // 填类目 + 粉丝档（中文显示，发送编码）
    const categoryInput = wrapper.find('.market-filters input[type="text"]')
    await categoryInput.setValue('美妆')
    const followerSelect = wrapper.find('.market-filters select')
    expect(followerSelect.text()).toContain('1 千–5 千')
    await followerSelect.setValue('1k-5k')
    await flushPromises()

    await confirmCohort(wrapper)

    expect(postCalls).toHaveLength(1)
    expect(postCalls[0]!.path).toBe('/api/v1/insight/market-queries')
    const queryBody = postCalls[0]!.body as Record<string, unknown>
    expect(queryBody).toMatchObject({
      platform: 'douyin',
      purpose: 'benchmark',
      kind: 'benchmark_cohort',
      confirmed: true,
      category_id: '美妆',
      follower_band: '1k-5k',
      window: { start: '2026-12-01', end: '2026-12-07' },
    })
    expect(queryBody.quote).toMatchObject({ cost_points: 0 })
    expect(queryBody.sort).toBeUndefined()

    // 样本概况：coverage.items / warnings(sample bias) / total_known=false
    expect(wrapper.find('[data-testid="benchmark-coverage-items"]').text()).toContain('35')
    expect(wrapper.find('[data-testid="benchmark-sample-bias"]').text()).toContain(
      '热门样本参考（非行业全量），不可推断行业分位',
    )
    expect(wrapper.text()).toContain('总量未知')
    expect(wrapper.text()).not.toContain('供应商原文不应上屏')

    await pickTargetsAndGenerate(wrapper)

    expect(postCalls).toHaveLength(2)
    expect(postCalls[1]!.path).toBe('/api/v1/insight/report-requests')
    const reportBody = postCalls[1]!.body as Record<string, unknown>
    expect(reportBody.report_type).toBe('industry_benchmark')
    expect(reportBody.cohort_ref).toBe('mkt-cohort-1')
    expect(reportBody.target_ids).toEqual(['cnt-1', 'cnt-2'])
    expect(reportBody.window_start).toBe('2026-12-01')
    expect(reportBody.window_end).toBe('2026-12-07')
    expect(reportBody.caliber_version).toBe('v1')
    expect(reportBody.observation_age).toBe('all')
    expect(reportBody.timezone).toBe('Asia/Shanghai')
    expect(reportBody.quote).toMatchObject({ cost_points: 0 })
    expect(reportBody.target_id).toBeUndefined()
    expect(reportBody.date_from).toBeUndefined()
    expect(reportBody.date_to).toBeUndefined()
    // 稳定幂等键同时作为 command_id 与 Idempotency-Key
    expect(typeof reportBody.command_id).toBe('string')
    const postOptions = postMock.mock.calls[1]?.[2] as { idempotencyKey?: string }
    expect(postOptions.idempotencyKey).toBe(reportBody.command_id)

    // insufficient + 无 run_id：显示「样本不足，未调用模型」，不轮询 run
    expect(wrapper.find('[data-testid="benchmark-insufficient"]').text()).toContain(
      '样本不足（<30 条或 <10 位作者），未调用模型',
    )
    expect(pollRun).not.toHaveBeenCalled()
    expect(getMock.mock.calls.some(([path]) => String(path).includes('/runs/'))).toBe(false)

    // 仍可打开报告页（查看剔除原因）
    const open = wrapper.find('[data-testid="benchmark-open-report"]')
    expect(open.exists()).toBe(true)
    await open.trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.name).toBe('report')
    expect(router.currentRoute.value.query).toEqual({ type: 'industry_benchmark', id: 'rep-bmk-1' })
    wrapper.unmount()
  }, 15000)

  it('IN-05 返回 run_id → 复用页面 pollRun 一次（key=benchmark-report）', async () => {
    mockGets({
      '/api/v1/insight/market-capabilities': benchmarkCaps(),
      '/api/v1/insight/market-queries/mkt-cohort-1': benchmarkView(),
    })
    mockPosts({
      '/api/v1/insight/market-queries': () => benchmarkAccepted('mkt-cohort-1'),
      '/api/v1/insight/report-requests': () => ({
        report_id: 'rep-run-1',
        status: 'queued',
        evidence_status: 'partial',
        data_hash: 'hash-1',
        note: '已受理，分析与结论在后台生成',
        owner_service: 'insight',
        run_id: 'run-bmk-1',
        status_url: '/api/v1/insight/runs/run-bmk-1',
        events_url: null,
      }),
    })
    const pollRun = vi.fn()
    const { wrapper } = await mountPanel({ pollRun })

    await confirmCohort(wrapper)
    await pickTargetsAndGenerate(wrapper)

    expect(pollRun).toHaveBeenCalledTimes(1)
    expect(pollRun).toHaveBeenCalledWith(
      'benchmark-report',
      'run-bmk-1',
      '/api/v1/insight/runs/run-bmk-1',
    )
    expect(wrapper.find('[data-testid="benchmark-report-running"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="benchmark-open-report"]').exists()).toBe(true)
    wrapper.unmount()
  }, 15000)

  it('观察时长/时区随请求下发；409 REPORT_EVIDENCE_MISSING 给出安全原因', async () => {
    mockGets({
      '/api/v1/insight/market-capabilities': benchmarkCaps(),
      '/api/v1/insight/market-queries/mkt-cohort-1': benchmarkView(),
    })
    const reportBodies: Record<string, unknown>[] = []
    postMock.mockImplementation(async (path: string, body: unknown) => {
      if (path === '/api/v1/insight/market-queries') {
        return benchmarkAccepted('mkt-cohort-1')
      }
      if (path === '/api/v1/insight/report-requests') {
        reportBodies.push(body as Record<string, unknown>)
        const { ApiError } = await import('@/shared/api/errors')
        throw new ApiError({
          kind: 'http',
          httpStatus: 409,
          code: 'E0005',
          message: '对标样本证据不可用',
          data: { reason: 'REPORT_EVIDENCE_MISSING' },
        })
      }
      throw new Error(`unexpected POST ${path}`)
    })
    const { wrapper } = await mountPanel()
    await confirmCohort(wrapper)
    await wrapper.find('[data-testid="benchmark-observation-age"]').setValue('8-14d')
    await wrapper.find('[data-testid="benchmark-timezone"]').setValue('UTC')
    await flushPromises()
    await pickTargetsAndGenerate(wrapper)

    expect(reportBodies[0]!.observation_age).toBe('8-14d')
    expect(reportBodies[0]!.timezone).toBe('UTC')
    expect(wrapper.find('[data-testid="benchmark-report-error"]').text()).toContain(
      '对标样本证据不可用',
    )
    expect(wrapper.find('[data-testid="benchmark-report-error"]').text()).toContain('未建任务、未扣费')
    wrapper.unmount()
  }, 15000)

  it('awaiting_confirmation：显示继续按钮、点击前不自动 POST；点击后经确认卡再 POST（session_acknowledge + confirmed）', async () => {
    const postBodies: Record<string, unknown>[] = []
    mockGets({
      '/api/v1/insight/market-capabilities': benchmarkCaps(),
      '/api/v1/insight/market-queries/mkt-cohort-1': benchmarkView({
        query_id: 'mkt-cohort-1',
        status: 'awaiting_confirmation',
        revision: '2',
        session: makeSession({
          notify: true,
          call_count: 18,
          count_known: true,
          reminder_text: '请确认后继续',
        }),
      }),
      '/api/v1/insight/market-queries/mkt-cohort-2': benchmarkView({ query_id: 'mkt-cohort-2' }),
    })
    mockPosts({
      '/api/v1/insight/market-queries': (body) => {
        postBodies.push(body as Record<string, unknown>)
        return postBodies.length === 1
          ? benchmarkAccepted('mkt-cohort-1')
          : benchmarkAccepted('mkt-cohort-2')
      },
    })
    const { wrapper } = await mountPanel()
    await confirmCohort(wrapper)

    // 已停轮询并进入暂停态：显示 sessionNotice + 继续按钮
    expect(postBodies).toHaveLength(1)
    expect(wrapper.find('[data-testid="benchmark-paused"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="benchmark-session-notice"]').text()).toContain('不会自动续发')
    const continueButton = wrapper.find('[data-testid="benchmark-continue"]')
    expect(continueButton.exists()).toBe(true)
    expect(continueButton.text()).toContain('继续本次查询')

    // 未点击前：不自动续发 POST，也不自动弹确认卡
    await waitFor(2500)
    expect(postBodies).toHaveLength(1)
    expect(wrapper.find('.query-confirm').exists()).toBe(false)

    // 点击「继续本次查询」：只打开确认卡（仍无第二次 POST）
    await continueButton.trigger('click')
    await settle()
    expect(postBodies).toHaveLength(1)
    const confirm = wrapper.find('.query-confirm')
    expect(confirm.exists()).toBe(true)
    expect(confirm.text()).toContain('确认并继续查询（沿原会话）')

    await confirm.find('input[type="checkbox"]').setValue(true)
    await settle()
    const confirmButton = confirm
      .findAll('button')
      .find((item) => item.text().includes('确认并继续查询（沿原会话）'))!
    expect((confirmButton.element as HTMLButtonElement).disabled).toBe(false)
    await confirmButton.trigger('click')
    await settle()
    await waitFor(POLL_WAIT)

    expect(postBodies).toHaveLength(2)
    expect(postBodies[1]).toMatchObject({ session_acknowledge: true, confirmed: true })
    expect(wrapper.find('[data-testid="benchmark-paused"]').exists()).toBe(false)
    wrapper.unmount()
  }, 15000)
})

// ---------------------------------------------------------------------------
// 5. 固定失败预判移除 + 隔离（UI-3）
// ---------------------------------------------------------------------------

describe('InsightPage：固定失败预判移除 / 隔离（UI-3）', () => {
  it('PortNotConfiguredError 不再写「本环境未注册 insight.report 端口」，只显示安全文案 + 错误码标签', async () => {
    const oldAccepted = {
      report_id: 'rep-old',
      status: 'queued',
      evidence_status: 'sufficient',
      data_hash: 'hash-old',
      note: '已受理，分析与结论在后台生成',
      owner_service: 'insight',
      run_id: 'run-old',
      status_url: '/api/v1/insight/runs/run-old',
      events_url: null,
    }
    mockGets({
      '/api/v1/insight/metric-observations': { items: [makeObservation()], caliber_version: 'v1' },
      '/api/v1/insight/market-capabilities': makeCapabilities({
        purpose: 'benchmark',
        platforms: [],
        expires_at: '2099-01-01T00:00:00Z',
      }),
      '/api/v1/insight/runs/run-old': makeRun({
        run_id: 'run-old',
        status: 'failed',
        error_code: 'PortNotConfiguredError',
        terminal: true,
      }),
      '/api/v1/insight/reports/rep-old': makeReport({
        report_id: 'rep-old',
        conclusion: null,
        evidence_status: 'insufficient',
      }),
    })
    mockPosts({
      '/api/v1/insight/report-requests': () => oldAccepted,
    })
    const { wrapper } = await mountInsight()

    const fullButton = wrapper.findAll('button').find((item) => item.text() === '完整报告')
    expect(fullButton).toBeTruthy()
    await fullButton!.trigger('click')
    await settle()
    await waitFor(550)

    const text = wrapper.text()
    expect(text).toContain(errorCodeLabel('PortNotConfiguredError'))
    expect(text).toContain('结论保持为空，不编造效果')
    expect(text).not.toContain('本环境未注册 insight.report 端口')
    expect(text).not.toContain('insight.report')

    // 单素材报告弹层里同样不再写静态环境断言（jsdom 未实现 dialog.showModal，补一个空实现）
    const dialogProto = window.HTMLDialogElement?.prototype as
      | { showModal?: () => void }
      | undefined
    const originalShowModal = dialogProto?.showModal
    if (dialogProto && typeof dialogProto.showModal !== 'function') {
      dialogProto.showModal = () => undefined
    }
    try {
      const row = wrapper.find('.report-row')
      expect(row.exists()).toBe(true)
      await row.trigger('click')
      await flushPromises()
      expect(wrapper.text()).not.toContain('insight.report')
      expect(wrapper.text()).not.toContain('端口未注册')
    } finally {
      if (dialogProto) {
        if (originalShowModal) {
          dialogProto.showModal = originalShowModal
        } else {
          delete dialogProto.showModal
        }
      }
    }
    wrapper.unmount()
  }, 15000)

  it('无对标能力时：自有 KPI 看板照常渲染，不发任何 IN-01/03/04/05 写请求', async () => {
    mockGets({
      '/api/v1/insight/metric-observations': { items: [makeObservation()], caliber_version: 'v1' },
      '/api/v1/insight/market-capabilities': makeCapabilities({
        purpose: 'benchmark',
        platforms: [],
        expires_at: '2099-01-01T00:00:00Z',
      }),
    })
    const { wrapper } = await mountInsight()
    expect(wrapper.findAll('.kpi')).toHaveLength(5)
    expect(wrapper.text()).toContain('播放量')
    expect(wrapper.text()).toContain('互动率')
    const benchmark = wrapper.find('[data-testid="insight-benchmark"]')
    expect(benchmark.exists()).toBe(true)
    expect(benchmark.text()).toContain('暂无可用的市场数据能力')
    expect(postMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('对标 run 终态后刷新报告并可跳转；失败不影响既有 reportState/AI 分析报告面板', async () => {
    const reportAccepted = {
      report_id: 'rep-run-1',
      status: 'queued',
      evidence_status: 'partial',
      data_hash: 'hash-run',
      note: '已受理，分析与结论在后台生成',
      owner_service: 'insight',
      run_id: 'run-bmk-1',
      status_url: '/api/v1/insight/runs/run-bmk-1',
      events_url: null,
    }
    mockGets({
      '/api/v1/insight/metric-observations': { items: [makeObservation()], caliber_version: 'v1' },
      '/api/v1/insight/market-capabilities': benchmarkCaps(),
      '/api/v1/insight/market-queries/mkt-cohort-1': benchmarkView(),
      '/api/v1/insight/runs/run-bmk-1': makeRun({ run_id: 'run-bmk-1', status: 'succeeded' }),
      '/api/v1/insight/reports/rep-run-1': makeBenchmarkReport({ report_id: 'rep-run-1' }),
      '/api/v1/distribution/platform-accounts': { items: [] },
    })
    mockPosts({
      '/api/v1/insight/market-queries': () => benchmarkAccepted('mkt-cohort-1'),
      '/api/v1/insight/report-requests': () => reportAccepted,
    })
    const { wrapper, router } = await mountInsight()
    const bench = () => wrapper.find('[data-testid="insight-benchmark"]')

    await confirmCohort(bench() as never)
    await pickTargetsAndGenerate(bench() as never)
    await waitFor(650)

    expect(getMock.mock.calls.some(([path]) => path === '/api/v1/insight/runs/run-bmk-1')).toBe(true)
    expect(getMock.mock.calls.some(([path]) => path === '/api/v1/insight/reports/rep-run-1')).toBe(true)
    const done = bench().find('[data-testid="benchmark-done"]')
    expect(done.exists()).toBe(true)
    expect(done.text()).toContain('部分可比')

    // 既有 AI 分析报告面板未被写入（reportState/reportRun 不受影响）
    const aiPanel = wrapper.find('.panel.report')
    expect(aiPanel.text()).toContain('还没有分析报告')
    expect(aiPanel.text()).not.toContain('rep-run-1')
    expect(aiPanel.text()).not.toContain('报告生成失败')

    const open = bench().find('[data-testid="benchmark-open-report"]')
    await open.trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.name).toBe('report')
    expect(router.currentRoute.value.query).toEqual({ type: 'industry_benchmark', id: 'rep-run-1' })
    wrapper.unmount()
  }, 15000)

  it('对标 run 失败 → 显示 errorCodeLabel，既有 AI 报告状态不变（仍为未生成）', async () => {
    const reportAccepted = {
      report_id: 'rep-run-fail',
      status: 'queued',
      evidence_status: 'partial',
      data_hash: 'hash-fail',
      note: '已受理，分析与结论在后台生成',
      owner_service: 'insight',
      run_id: 'run-bmk-fail',
      status_url: '/api/v1/insight/runs/run-bmk-fail',
      events_url: null,
    }
    mockGets({
      '/api/v1/insight/metric-observations': { items: [makeObservation()], caliber_version: 'v1' },
      '/api/v1/insight/market-capabilities': benchmarkCaps(),
      '/api/v1/insight/market-queries/mkt-cohort-1': benchmarkView(),
      '/api/v1/insight/runs/run-bmk-fail': makeRun({
        run_id: 'run-bmk-fail',
        status: 'failed',
        error_code: 'PortNotConfiguredError',
        terminal: true,
      }),
      '/api/v1/insight/reports/rep-run-fail': makeBenchmarkReport({
        report_id: 'rep-run-fail',
        evidence_status: 'invalid',
        conclusion: null,
      }),
      '/api/v1/distribution/platform-accounts': { items: [] },
    })
    mockPosts({
      '/api/v1/insight/market-queries': () => benchmarkAccepted('mkt-cohort-1'),
      '/api/v1/insight/report-requests': () => reportAccepted,
    })
    const { wrapper } = await mountInsight()
    const bench = () => wrapper.find('[data-testid="insight-benchmark"]')

    await confirmCohort(bench() as never)
    await pickTargetsAndGenerate(bench() as never)
    await waitFor(650)

    const runError = bench().find('[data-testid="benchmark-run-error"]')
    expect(runError.exists()).toBe(true)
    expect(runError.text()).toContain(errorCodeLabel('PortNotConfiguredError'))

    const aiPanel = wrapper.find('.panel.report')
    expect(aiPanel.text()).toContain('还没有分析报告')
    expect(aiPanel.text()).not.toContain('报告生成失败')
    // 只有一条 report-requests（对标），没有旧类型报告请求
    const reportPosts = postMock.mock.calls.filter(
      ([path]) => path === '/api/v1/insight/report-requests',
    )
    expect(reportPosts).toHaveLength(1)
    expect((reportPosts[0]?.[1] as Record<string, unknown>).report_type).toBe('industry_benchmark')
    wrapper.unmount()
  }, 15000)
})
