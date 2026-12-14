<script setup lang="ts">
/**
 * P-016 数据页 —— 按原型 `docs/materials/SparkRise(2).html:1624-1643`
 * （`renderData`）整页重做。
 *
 * ## 两个分支、七块内容（顺序与文案照原型）
 *
 * **A. 空态分支**（`branch === 'empty'`，或自动判定「库里没有任何指标」）
 *   1. pageHead：「数据回流与 AI 分析迭代 Agent」/「暂无数据时展示空态引导」/「返回演示数据」
 *   2. `.empty`：「暂无数据，请先完成发布或授权」+「MVP 阶段可手动导入数据后生成分析报告」
 *      +「手动导入数据」「去分发内容」（跳 `/publish`）
 *
 * **B. 有数据分支**
 *   1. pageHead：标题 /「指标看板、单素材报告、批次对比与迭代建议一键回流」
 *      /「空态演示」「手动导入数据」「同步数据」（primary）
 *   2. 提示条：导入受理 / 同步受理（文案改动见下「原型的两个假话」）
 *   3. `.kpis` 5 张卡：播放量 / 互动率 / 完播率 / ROI / 新增粉丝
 *   4. 左栏「素材表现趋势」：7 根柱 + 6 列表格（点击行开单素材报告）
 *   5. 右栏「AI 分析报告」：三段式 + 「完整报告」+「一键应用至下一轮规划」（**禁用**）
 *   6. 右栏「授权与同步」：平台授权 / 同步频率 / 上次同步 + 「重新授权 / 配置频率」
 *
 * ## 数据只从 `IN-04` 来，一个数字都不搬原型
 *
 * 原型 `:1627` 的 `128.4w / 8.7% / 42% / 2.3 / 3,821` 是内存里的演示数据。
 * 本页所有数值都来自 `GET /api/v1/insight/metric-observations`：
 * 计数按同义词表求和（`features/insight/metrics.ts`），比率分母为 0 或缺失
 * 一律显示 `—`（不是 `0%`，也不会算出 `Infinity`）。库里没有指标时
 * 整页走空态分支，**不会**用原型数字把页面填满。
 *
 * ## 原型的两个「假话」，改写而不是照抄
 *
 * | 原型文案 | 真实情况 | 本页写法 |
 * | --- | --- | --- |
 * | 导入后「分析报告已生成」 | `IN-01` 只是 202 收下文件，解析在 worker；本环境 `insight.import` 端口未注册，解析会失败 | 「已导入文件：**文件名** · 批次已受理，解析完成后指标才会更新」+ run 真实状态/错误码 |
 * | 同步后「数据同步完成」 | `IN-03` 只受理，拉数在 worker；`insight.sync` 端口未注册，run 会失败 | 「同步已受理，受理时间：HH:MM」+ run 真实状态/错误码 |
 *
 * 这两条是原型自身的缺陷（把「受理」写成「完成」），照抄会让用户以为
 * 数据已经进来了 —— 所以保留原型的前半句，把后半句换成可核对的事实。
 *
 * ## 「一键应用至下一轮规划」为什么是禁用的
 *
 * `IN-07` 是 P1 已知缺陷：`POST /suggestions/{id}/application-requests`
 * 会返回 202 建 run，但 `destination="plan"` 不可路由、plan 侧也没有执行器，
 * **目标计划实际不会被修改**（台账 `IN-07`）。所以这里 `disabled` +
 * 可见原因，调用后也不会出现「已应用」字样。
 *
 * ## 能力门控
 *
 * - `data_view_export`：能看（没有就整页权限态）
 * - `+ plan_manage`：导入 / 同步 / 生成报告（`IN-01/03/05` 明确要求）
 * - `asset_manage`：文件导入要申请私有直传
 * - `content_edit`：把 `content_id` 换成素材标题（读 `PL-03`）；没有就显示 ID
 * - `publish` 或 `account_manage`：读平台授权（`DS-01`）
 */
import { computed, onBeforeUnmount, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useQuery } from '@tanstack/vue-query'

import { api } from '@/app/providers/http'
import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import { CAPABILITY, REPORT_TYPE } from '@/shared/api/types'
import type {
  ContentItemView,
  InsightReportRequest,
  InsightReportView,
  MetricObservationView,
  MetricSyncRequest,
  RunSnapshot,
} from '@/shared/api/types'
import { isTerminalStatus, statusLabel } from '@/shared/lib/statusLabels'
import { errorCodeLabel } from '@/shared/lib/errorLabels'
import {
  EMPTY_TEXT,
  REPORT_SECTIONS,
  buildBars,
  buildContentRows,
  buildKpiCards,
  completionRate,
  engagementRate,
  extractReportSections,
  formatInteger,
  formatMultiple,
  formatPercent,
  latestRange,
  previousRange,
  roi,
  sparkHeights,
  windowTotals,
  withinRange,
} from '@/features/insight'
import type { ContentRow, Trend } from '@/features/insight'
import {
  createMetricSyncRequest,
  createReportRequest,
  getInsightRun,
  getReport,
  listMetricObservations,
} from '@/features/insight'
import { ImportPanel } from '@/features/import-metrics'
import { authStatusLabel, platformLabel, usePlatformAccounts } from '@/features/connect-platform'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'
import States from '@/shared/ui/States/States.vue'

const session = useSessionStore()
const context = useContextStore()
const router = useRouter()

const canView = computed(() => session.hasCapability(CAPABILITY.DATA_VIEW_EXPORT))
const canWrite = computed(() => canView.value && session.hasCapability(CAPABILITY.PLAN_MANAGE))
const canUpload = computed(() => session.hasCapability(CAPABILITY.ASSET_MANAGE))
const canReadContent = computed(() => session.hasCapability(CAPABILITY.CONTENT_EDIT))

const writeReason = computed(() =>
  canWrite.value ? undefined : '需要 data_view_export + plan_manage（viewer 只读，不能导入/同步/生成报告）',
)

/** 分支控制：`auto` 由「库里有没有数据」决定，两个演示按钮显式切换。 */
const branch = ref<'auto' | 'empty' | 'data'>('auto')

// ---------------------------------------------------------------------------
// IN-04 指标
// ---------------------------------------------------------------------------

const observationsQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'insight', 'data-observations', session.libraryId),
  ),
  queryFn: ({ signal }) => listMetricObservations({ limit: 200 }, signal),
  enabled: computed(() => session.authenticated && canView.value),
})

const observations = computed<MetricObservationView[]>(
  () => observationsQuery.data.value?.items ?? [],
)

const loadError = computed(() => {
  const value = observationsQuery.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})

const isPending = computed(() => observationsQuery.isPending.value)
const hasData = computed(() => observations.value.length > 0)

/** `IN-04` 的 `limit` 上界是 200；取满就提示「可能有更早的数据没显示」。 */
const hitLimit = computed(() => observations.value.length >= 200)

const showEmptyBranch = computed(
  () => branch.value === 'empty' || (branch.value === 'auto' && !isPending.value && !loadError.value && !hasData.value),
)

/** 近 7 天窗口（以数据里最新的一天为准，不用浏览器当前日期去猜）。 */
const range = computed(() => latestRange(observations.value, 7))
const previousBounds = computed(() => (range.value ? previousRange(range.value, 7) : null))

const currentObservations = computed(() =>
  range.value ? withinRange(observations.value, range.value) : [],
)
const previousObservations = computed(() =>
  previousBounds.value ? withinRange(observations.value, previousBounds.value) : [],
)

const totals = computed(() => windowTotals(currentObservations.value))
const previousTotals = computed(() =>
  previousObservations.value.length > 0 ? windowTotals(previousObservations.value) : null,
)

const cards = computed(() => buildKpiCards(totals.value, previousTotals.value))
const bars = computed(() => buildBars(observations.value, 7))
const rows = computed(() => buildContentRows(observations.value, 7))

/** 混口径 / 混币种要如实提示，不能静默合计。 */
const caliberVersions = computed(() => [
  ...new Set(observations.value.map((item) => item.caliber_version)),
])
const currencies = computed(() => totals.value.currencies)

/** 每根柱的最大值（用于 aria-label 里说明这是归一化高度）。 */
const barAxisMax = computed(() => {
  const values = bars.value.map((bar) => bar.value ?? 0)
  return values.length > 0 ? Math.max(...values) : 0
})

function trendClass(trend: Trend | null): string {
  if (!trend) {
    return 'c c--none'
  }
  return `c ${trend.dir === 'up' ? 'up' : trend.dir === 'down' ? 'down' : 'c--flat'}`
}

function trendArrow(trend: Trend | null): string {
  if (!trend) {
    return ''
  }
  return trend.dir === 'up' ? '↑ ' : trend.dir === 'down' ? '↓ ' : ''
}

// ---------------------------------------------------------------------------
// 素材标题（`content_id` → 标题，读 `PL-03`；没权限就用 ID）
// ---------------------------------------------------------------------------

const contentIds = computed(() => rows.value.map((row) => row.contentId))

const titlesQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'insight', 'content-titles', contentIds.value.join('|')),
  ),
  queryFn: async ({ signal }) => {
    const pairs = await Promise.all(
      contentIds.value.map(async (contentId) => {
        try {
          const view = await api.get<ContentItemView>(
            `/api/v1/plan/content-items/${encodeURIComponent(contentId)}`,
            { signal },
          )
          return [contentId, view.title ?? ''] as const
        } catch {
          // 单条读不到（含 403/404）不影响表格：标题位置退回内容 ID
          return [contentId, ''] as const
        }
      }),
    )
    const table: Record<string, string> = {}
    for (const [contentId, title] of pairs) {
      if (title) {
        table[contentId] = title
      }
    }
    return table
  },
  enabled: computed(() => contentIds.value.length > 0 && canReadContent.value),
})

function titleOf(contentId: string): string {
  return titlesQuery.data.value?.[contentId] ?? contentId
}

// ---------------------------------------------------------------------------
// 弹窗：导入 / 单素材报告
// ---------------------------------------------------------------------------

const importOpen = ref(false)
const material = ref<ContentRow | null>(null)

const importedFile = ref<{ name: string; importId: string; status: string } | null>(null)
const importRun = ref<{ runId: string | null; statusUrl: string | null } | null>(null)

function onImported(detail: {
  fileName: string
  importId: string
  status: string
  deduplicated: boolean
  runId: string | null
  statusUrl: string | null
}): void {
  importedFile.value = { name: detail.fileName, importId: detail.importId, status: detail.status }
  importRun.value = { runId: detail.runId, statusUrl: detail.statusUrl }
  if (detail.runId) {
    pollRun('import', detail.runId, detail.statusUrl)
  } else {
    runErrors.value = {
      ...runErrors.value,
      import: '接口未返回 run id（IN-01 旧版本响应），读不到这次解析的失败原因',
    }
  }
  void observationsQuery.refetch()
}

// ---------------------------------------------------------------------------
// 同步（IN-03）
// ---------------------------------------------------------------------------

const syncing = ref(false)
const syncError = ref<string | null>(null)
const syncAccepted = ref<{ syncId: string; status: string; at: number } | null>(null)

/** 同步来源用**数据里真实出现**的平台账号，不猜。 */
const syncSource = computed(() => {
  const counts = new Map<string, number>()
  for (const observation of observations.value) {
    const key = `${observation.platform}\u0000${observation.platform_account_ref}`
    counts.set(key, (counts.get(key) ?? 0) + 1)
  }
  const best = [...counts.entries()].sort((left, right) => right[1] - left[1])[0]
  if (!best) {
    return null
  }
  const [platform, accountRef] = best[0].split('\u0000')
  if (!platform || !accountRef) {
    return null
  }
  return { platform, accountRef }
})

const syncDisabledReason = computed(() => {
  if (writeReason.value) {
    return writeReason.value
  }
  if (!syncSource.value) {
    return '数据里没有带平台账号的观察记录，无法确定同步来源（可先手动导入或到分发页完成授权）'
  }
  if (!range.value) {
    return '还没有可用的时间窗口'
  }
  return undefined
})

// run 观测（同步 / 报告共用）
const runSnapshots = ref<Record<string, RunSnapshot>>({})
const runErrors = ref<Record<string, string>>({})
const pollTimers = new Map<string, ReturnType<typeof setTimeout>>()
const pollAttempts = new Map<string, number>()

/** 轮询上限：`retrying` 会持续一段时间，但不该无限占用页面。 */
const MAX_POLL_ATTEMPTS = 40

onBeforeUnmount(() => {
  for (const timer of pollTimers.values()) {
    clearTimeout(timer)
  }
  pollTimers.clear()
})

/**
 * 轮询 `GET /api/v1/insight/runs/{run_id}` 直到终态。
 *
 * 拿不到 `run_id`（旧版后端没返回）时**不轮询也不假装成功**：
 * 页面会显示「接口没有返回 run id，读不到这次失败原因」。
 *
 * 注意 `retrying` 状态**已经带 `error_code`**（端口未注册会先重试再死）。
 * 所以页面不等终态就先显示错误码——「还在重试」不等于「没问题」。
 */
function pollRun(key: string, runId: string | null | undefined, statusUrl?: string | null): void {
  if (!runId) {
    return
  }
  const existing = pollTimers.get(key)
  if (existing) {
    clearTimeout(existing)
  }
  pollAttempts.set(key, 0)
  const tick = async (): Promise<void> => {
    const attempt = (pollAttempts.get(key) ?? 0) + 1
    pollAttempts.set(key, attempt)
    try {
      const snapshot = await getInsightRun(runId, statusUrl)
      runSnapshots.value = { ...runSnapshots.value, [key]: snapshot }
      if (isTerminalStatus(snapshot.status) || snapshot.terminal) {
        pollTimers.delete(key)
        if (key === 'import') {
          void observationsQuery.refetch()
        }
        if (key === 'report') {
          void reportQuery.refetch()
        }
        return
      }
      if (attempt >= MAX_POLL_ATTEMPTS) {
        pollTimers.delete(key)
        runErrors.value = {
          ...runErrors.value,
          [key]: `已轮询 ${MAX_POLL_ATTEMPTS} 次仍未到终态（最后状态：${statusLabel(snapshot.status)}），已停止轮询`,
        }
        return
      }
      pollTimers.set(key, setTimeout(() => void tick(), 3000))
    } catch (error) {
      pollTimers.delete(key)
      runErrors.value = {
        ...runErrors.value,
        [key]: error instanceof ApiError ? error.message : '运行状态读取失败',
      }
    }
  }
  pollTimers.set(key, setTimeout(() => void tick(), 400))
}

async function submitSync(): Promise<void> {
  if (syncDisabledReason.value) {
    return
  }
  const source = syncSource.value
  const window = range.value
  if (!source || !window) {
    return
  }
  syncing.value = true
  syncError.value = null
  try {
    const body: MetricSyncRequest = {
      platform: source.platform,
      platform_account_ref: source.accountRef,
      sync_type: 'daily',
      window_start: `${window.from}T00:00:00Z`,
      window_end: `${window.to}T23:59:59Z`,
    }
    const view = await createMetricSyncRequest(body)
    syncAccepted.value = { syncId: view.sync_id, status: view.status, at: Date.now() }
    pollRun('sync', view.run_id, view.status_url)
    if (!view.run_id) {
      runErrors.value = {
        ...runErrors.value,
        sync: '接口未返回 run id（IN-03 旧版本响应），读不到这次同步的失败原因',
      }
    }
  } catch (error) {
    syncError.value = error instanceof ApiError ? error.message : '同步请求未提交'
  } finally {
    syncing.value = false
  }
}

const syncRun = computed(() => runSnapshots.value.sync ?? null)

function formatClock(timestamp: number): string {
  const date = new Date(timestamp)
  const pad = (value: number): string => String(value).padStart(2, '0')
  return `${pad(date.getHours())}:${pad(date.getMinutes())}`
}

// ---------------------------------------------------------------------------
// 报告（IN-05 / IN-06）
// ---------------------------------------------------------------------------

const reportState = ref<{ reportId: string; evidenceStatus: string; reportType: string } | null>(null)
const reportCreating = ref(false)
const reportError = ref<string | null>(null)

const reportQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(
      context.scopeKey,
      'insight',
      'data-report',
      reportState.value?.reportId ?? 'none',
    ),
  ),
  queryFn: ({ signal }) => getReport(reportState.value?.reportId ?? '', signal),
  enabled: computed(() => Boolean(reportState.value?.reportId) && canView.value),
})

const report = computed<InsightReportView | null>(() => reportQuery.data.value ?? null)
const reportRun = computed(() => runSnapshots.value.report ?? null)
/**
 * 「这次报告出问题了」的判定：**有 error_code 就算**。
 *
 * 不能只看终态——`retrying` 也会带着 `error_code`（端口未注册时先重试），
 * 只看终态会让用户在重试窗口里看到一片「进行中」，而错误明明已经发生。
 */
const reportRunFailed = computed(() => {
  const snapshot = reportRun.value
  if (!snapshot) {
    return false
  }
  return (
    Boolean(snapshot.error_code) ||
    snapshot.status === 'failed' ||
    snapshot.status === 'dead' ||
    snapshot.status === 'cancelled'
  )
})
const reportSections = computed(() =>
  report.value ? extractReportSections(report.value.evidence) : { highlights: [], doubts: [], suggestions: [] },
)

const reportButtonReason = computed(() => {
  if (writeReason.value) {
    return undefined // 生成报告要 plan_manage，但「完整报告」仍可在已有报告时打开
  }
  if (!range.value) {
    return '还没有可用的证据窗口（先导入或同步一批指标）'
  }
  return undefined
})

async function createReport(target?: { contentId: string }): Promise<void> {
  if (!canWrite.value) {
    return
  }
  const window = range.value
  if (!window) {
    return
  }
  reportCreating.value = true
  reportError.value = null
  try {
    const body: InsightReportRequest = {
      report_type: REPORT_TYPE.CONTENT_PERFORMANCE,
      target_id: target?.contentId ?? (rows.value[0]?.contentId ?? `library:${session.libraryId ?? ''}`),
      content_id: target?.contentId ?? null,
      date_from: window.from,
      date_to: window.to,
      // 口径只有一个时才固定，多口径混在一起会让报告口径不明
      caliber_version: caliberVersions.value.length === 1 ? caliberVersions.value[0] : null,
    }
    const accepted = await createReportRequest(body)
    reportState.value = {
      reportId: accepted.report_id,
      evidenceStatus: accepted.evidence_status,
      reportType: body.report_type,
    }
    pollRun('report', accepted.run_id, accepted.status_url)
    if (!accepted.run_id) {
      runErrors.value = {
        ...runErrors.value,
        report: '接口未返回 run id（IN-05 旧版本响应），读不到这次报告生成失败的原因',
      }
    }
  } catch (error) {
    reportError.value = error instanceof ApiError ? error.message : '报告申请未提交'
  } finally {
    reportCreating.value = false
  }
}

async function onFullReport(): Promise<void> {
  if (!reportState.value) {
    await createReport()
    return
  }
  if (reportRunFailed.value) {
    // 上一份失败：重新申请一份，而不是把一个失败的报告打开给用户看
    reportState.value = null
    await createReport()
    return
  }
  void router.push({
    name: 'report',
    query: { type: reportState.value.reportType, id: reportState.value.reportId },
  })
}

const fullReportLabel = computed(() => {
  if (!reportState.value) {
    return '完整报告'
  }
  if (reportRunFailed.value) {
    return '重新生成报告'
  }
  return '完整报告'
})

async function openMaterialReport(row: ContentRow): Promise<void> {
  material.value = row
}

function closeMaterial(): void {
  material.value = null
}

async function generateMaterialReport(): Promise<void> {
  const row = material.value
  if (!row) {
    return
  }
  await createReport({ contentId: row.contentId })
  material.value = null
  if (reportState.value) {
    // 生成即打开完整报告页（报告页自己会显示「数据不足 / 无结论」）
    void router.push({
      name: 'report',
      query: { type: reportState.value.reportType, id: reportState.value.reportId },
    })
  }
}

const materialRows = computed(() => material.value)

const materialTotals = computed(() => {
  const row = material.value
  if (!row) {
    return null
  }
  const window = range.value
  const scoped = window
    ? observations.value.filter(
        (item) => item.content_id === row.contentId && item.metric_date >= window.from,
      )
    : []
  return windowTotals(scoped)
})

const materialRoi = computed(() =>
  materialTotals.value ? formatMultiple(roi(materialTotals.value)) : EMPTY_TEXT,
)
const materialCompletion = computed(() =>
  materialTotals.value ? formatPercent(completionRate(materialTotals.value)) : EMPTY_TEXT,
)
const materialEngagement = computed(() =>
  materialTotals.value ? formatPercent(engagementRate(materialTotals.value)) : EMPTY_TEXT,
)

// ---------------------------------------------------------------------------
// 授权与同步（DS-01）
// ---------------------------------------------------------------------------

const accounts = usePlatformAccounts()

const accountsError = computed(() => {
  const value = accounts.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})

const firstAccount = computed(() => accounts.accounts.value[0] ?? null)

const SYNC_FREQUENCY_LABELS: Record<string, string> = {
  daily: '每日',
  hourly: '每小时',
  weekly: '每周',
  realtime: '实时',
  manual: '手动',
}

const syncFrequencyText = computed(() => {
  const account = firstAccount.value
  if (!account) {
    return EMPTY_TEXT
  }
  const frequency = SYNC_FREQUENCY_LABELS[account.sync_frequency] ?? '未识别频率'
  return account.sync_time_of_day ? `${frequency} ${account.sync_time_of_day}` : frequency
})

/** 上次同步：`DS-01` 没有「上次同步时间」字段——只能报**本页**真实触发的那一次。 */
const lastSyncText = computed(() => {
  if (!syncAccepted.value) {
    return '未记录（接口不提供上次同步时间）'
  }
  const status = syncRun.value ? statusLabel(syncRun.value.status) : statusLabel(syncAccepted.value.status)
  return `${formatClock(syncAccepted.value.at)} · ${status}`
})

function authChipClass(status: string): string {
  if (status === 'authorized') {
    return 'chip g'
  }
  if (status === 'expired' || status === 'revoked') {
    return 'chip r'
  }
  return 'chip y'
}

// ---------------------------------------------------------------------------
// 演示切换
// ---------------------------------------------------------------------------

function showEmptyDemo(): void {
  branch.value = 'empty'
}

function showDataDemo(): void {
  branch.value = 'data'
  if (!hasData.value) {
    void observationsQuery.refetch()
  }
}

function goPublish(): void {
  void router.push('/publish')
}

function goAuth(): void {
  void router.push('/auth')
}

/** 口径/币种混用提示（合计仍然只在同口径内做）。 */
const mixNote = computed(() => {
  const notes: string[] = []
  if (caliberVersions.value.length > 1) {
    notes.push(`当前数据包含 ${caliberVersions.value.length} 个口径版本`)
  }
  if (currencies.value.length > 1) {
    notes.push(`包含 ${currencies.value.join('、')} 多种币种，金额不做合计`)
  }
  return notes.join('；')
})

const reportConclusionText = computed(() => report.value?.conclusion ?? '')
</script>

<template>
  <div class="sr-data">
    <!-- ================= A. 空态分支（原型 :1625-1626） ================= -->
    <template v-if="showEmptyBranch">
      <div class="page-head">
        <div>
          <h1 class="page-title">数据回流与 AI 分析迭代 Agent</h1>
          <p class="page-sub">暂无数据时展示空态引导</p>
        </div>
        <div class="page-actions">
          <button class="btn-primary" type="button" @click="showDataDemo">返回演示数据</button>
        </div>
      </div>

      <section class="panel">
        <div class="empty">
          <b>暂无数据，请先完成发布或授权</b>
          <p>MVP 阶段可手动导入数据后生成分析报告</p>
          <div class="row" style="justify-content: center; margin-top: 18px">
            <button
              class="btn-ghost"
              type="button"
              :disabled="!canWrite || !canUpload"
              :title="writeReason ?? (canUpload ? undefined : '文件导入需要 asset_manage（上传走素材对象存储）')"
              @click="importOpen = true"
            >
              手动导入数据
            </button>
            <button class="btn-primary btn-sm" type="button" @click="goPublish">去分发内容</button>
          </div>
          <p v-if="!canWrite || !canUpload" class="small muted empty__reason">
            {{ writeReason ?? '文件导入还需 asset_manage 能力；没有该能力时可到分发页完成平台授权后同步' }}
          </p>
        </div>
      </section>
    </template>

    <!-- ================= B. 有数据分支（原型 :1628-1642） ================= -->
    <template v-else>
      <div class="page-head">
        <div>
          <h1 class="page-title">数据回流与 AI 分析迭代 Agent</h1>
          <p class="page-sub">指标看板、单素材报告、批次对比与迭代建议一键回流</p>
        </div>
        <div class="page-actions">
          <button class="btn-ghost" type="button" @click="showEmptyDemo">空态演示</button>
          <button
            class="btn-ghost"
            type="button"
            :disabled="!canWrite || !canUpload"
            :title="writeReason ?? (canUpload ? undefined : '文件导入需要 asset_manage')"
            @click="importOpen = true"
          >
            手动导入数据
          </button>
          <button
            class="btn-primary"
            type="button"
            :disabled="syncing || Boolean(syncDisabledReason)"
            :title="syncDisabledReason"
            :aria-busy="syncing || undefined"
            @click="submitSync"
          >
            {{ syncing ? '同步中…' : '同步数据' }}
          </button>
        </div>
      </div>

      <p v-if="syncDisabledReason" class="small muted sync-reason">{{ syncDisabledReason }}</p>

      <!-- 提示条：受理 ≠ 完成，文案见文件头「原型的两个假话」 -->
      <div v-if="importedFile" class="hint p">
        已导入文件：<b>{{ importedFile.name }}</b> · 批次已受理（{{ statusLabel(importedFile.status) }}），
        解析完成后指标才会更新
        <template v-if="importRun && runSnapshots.import">
          · run {{ statusLabel(runSnapshots.import.status) }}
          <template v-if="runSnapshots.import.error_code">
            · 失败原因（排查用）
            <code :title="'原码 ' + runSnapshots.import.error_code">
              {{ errorCodeLabel(runSnapshots.import.error_code) }}
            </code>
          </template>
        </template>
        <template v-else-if="runErrors.import"> · {{ runErrors.import }}</template>
      </div>

      <div v-if="syncAccepted" class="hint">
        同步已受理，受理时间：{{ formatClock(syncAccepted.at) }}
        <template v-if="syncRun">
          · 状态 {{ statusLabel(syncRun.status) }}
          <template v-if="syncRun.error_code">
            · 失败原因（排查用）
            <code :title="'原码 ' + syncRun.error_code">{{ errorCodeLabel(syncRun.error_code) }}</code>
          </template>
        </template>
        <template v-else-if="runErrors.sync"> · {{ runErrors.sync }}</template>
      </div>

      <p v-if="syncError" class="hint hint--error">{{ syncError }}</p>

      <p v-if="mixNote" class="hint">{{ mixNote }}；趋势与合计按同口径相加，仅作参考。</p>
      <p v-if="hitLimit" class="hint">
        已取满 IN-04 的 200 条上限，更早的数据可能没有显示（接口无游标）。
      </p>

      <States
        v-if="isPending"
        kind="loading"
        title="正在读取指标…"
      />
      <States
        v-else-if="loadError"
        kind="error"
        title="指标读取失败"
        :description="loadError.message"
        :trace-id="loadError.traceId || undefined"
        retryable
        @retry="observationsQuery.refetch()"
      />

      <!-- 3. 5 张 KPI 卡（原型 .kpis） -->
      <div class="kpis">
        <div v-for="card in cards" :key="card.key" class="kpi" :title="card.formula">
          <div class="l">{{ card.label }}</div>
          <div class="v">{{ card.value }}</div>
          <div :class="trendClass(card.trend)">
            <template v-if="card.trend">{{ trendArrow(card.trend) }}{{ card.trend.text }}</template>
            <template v-else>无对照</template>
          </div>
        </div>
      </div>
      <p v-if="!hasData" class="small muted kpi-empty">
        暂无指标数据：上方数值为 {{ EMPTY_TEXT }} 是因为库里没有观察记录，不是 0。
      </p>

      <div class="grid-7-5">
        <!-- 4. 左栏：素材表现趋势 -->
        <section class="panel">
          <div class="panel-head">
            <div>
              <h3>素材表现趋势</h3>
              <div class="sub">近 7 天 · 点击素材查看单素材报告</div>
            </div>
            <span class="chip p">自然流量 + 广告</span>
          </div>

          <div class="bars" :aria-label="`近 7 天播放量，最高 ${formatInteger(barAxisMax)}`">
            <div
              v-for="bar in bars"
              :key="bar.date"
              class="b"
              :class="{ 'b--empty': !bar.hasData }"
              :style="{ height: `${bar.height}%` }"
              :title="bar.hasData ? `${bar.date}：${formatInteger(bar.value)}` : `${bar.date}：该日无数据`"
            >
              <i>{{ bar.label }}</i>
            </div>
          </div>
          <p v-if="bars.length === 0" class="small muted">暂无按日数据</p>
          <p v-else class="small muted bars__note">
            柱高按窗口内最高播放量归一；虚线槽为「该日无数据」，不是 0 播放。
          </p>

          <div class="divider" />

          <table v-if="rows.length > 0">
            <thead>
              <tr>
                <th>#</th>
                <th>素材</th>
                <th>播放</th>
                <th>互动率</th>
                <th>完播率</th>
                <th>趋势</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="(row, index) in rows"
                :key="row.contentId"
                class="report-row"
                tabindex="0"
                role="button"
                @click="openMaterialReport(row)"
                @keydown.enter.prevent="openMaterialReport(row)"
                @keydown.space.prevent="openMaterialReport(row)"
              >
                <td><span class="chip" :class="index === 0 ? 'p' : ''">{{ index + 1 }}</span></td>
                <td>
                  <span class="tname">{{ titleOf(row.contentId) }}</span>
                  <span class="tmeta">{{ row.platforms.map(platformLabel).join(' / ') }}</span>
                </td>
                <td>{{ formatInteger(row.plays) }}</td>
                <td>{{ formatPercent(row.engagement) }}</td>
                <td>{{ formatPercent(row.completion) }}</td>
                <td>
                  <span class="spark" aria-hidden="true">
                    <i
                      v-for="(height, sparkIndex) in sparkHeights(row.series)"
                      :key="sparkIndex"
                      :style="{ height: `${height}px` }"
                    />
                  </span>
                </td>
              </tr>
            </tbody>
          </table>
          <States
            v-else
            kind="empty"
            title="暂无指标数据"
            description="导入文件或发起平台同步后，这里会按内容列出播放、互动率与完播率。"
          />
        </section>

        <aside class="stack">
          <!-- 5. 右栏：AI 分析报告 -->
          <section class="panel report">
            <div class="panel-head">
              <div>
                <h3>AI 分析报告</h3>
                <div class="sub">结论基于批次对照，相关性不等于因果</div>
              </div>
              <button
                class="btn-ghost btn-sm"
                type="button"
                :disabled="reportCreating || (!reportState && !canWrite)"
                :title="!reportState && !canWrite ? writeReason : reportButtonReason"
                @click="onFullReport"
              >
                {{ reportCreating ? '申请中…' : fullReportLabel }}
              </button>
            </div>

            <p v-if="reportError" class="hint hint--error">{{ reportError }}</p>

            <template v-if="reportState">
              <p class="small muted report__meta">
                报告 <code>{{ reportState.reportId }}</code> · 证据
                {{ statusLabel(report?.evidence_status ?? reportState.evidenceStatus) }}
                <template v-if="report"> · 结论版本 {{ report.revision }}</template>
                <template v-if="reportRun"> · run {{ statusLabel(reportRun.status) }}</template>
              </p>

              <p v-if="reportRunFailed" class="hint hint--error">
                报告生成失败<template v-if="reportRun?.error_code">：<code :title="'原码 ' + reportRun.error_code">{{ errorCodeLabel(reportRun.error_code) }}</code></template>
                <template v-if="reportRun">（run {{ statusLabel(reportRun.status) }}）</template>。
                <template v-if="reportRun?.error_code === 'PortNotConfiguredError'">
                  本环境未注册 insight.report 端口（未接入模型），结论不会被回填。
                </template>
                结论保持为空，不编造效果。
              </p>
              <p v-else-if="!report" class="small muted">正在读取报告…</p>
              <p v-else-if="!reportConclusionText" class="hint">
                报告已受理但结论尚未回填（证据状态：{{ statusLabel(report.evidence_status) }}）。
                数据不足时后端会留空结论——这里如实显示，不套模板生成结论。
              </p>

              <p v-if="reportConclusionText" class="report__conclusion">{{ reportConclusionText }}</p>

              <div class="report__sections">
                <p v-for="section in REPORT_SECTIONS" :key="section.key">
                  <b>{{ section.title }}：</b>
                  <template v-if="reportSections[section.key].length > 0">
                    {{ reportSections[section.key].join('；') }}
                  </template>
                  <template v-else-if="reportConclusionText">
                    后端只返回整段结论（IN-06 的 conclusion），未提供「{{ section.title }}」这一维度的结构化证据
                  </template>
                  <template v-else>尚未生成结论</template>
                </p>
              </div>
            </template>

            <p v-else class="small muted">
              还没有分析报告。点右上「完整报告」会向 IN-05 申请一份（固定当前证据窗口的数据快照），
              再打开报告页；证据不足时报告页显示「数据不足」。
            </p>

            <div class="divider" />
            <button
              class="btn-primary btn-sm"
              type="button"
              disabled
              title="P1 已知缺陷 IN-07：命令会被受理（202），但目标计划不会被修改（destination=plan 不可路由 + 无执行器），真跑通前不提供"
            >
              一键应用至下一轮规划
            </button>
            <p class="small muted apply-note">
              IN-07 目前只受理命令、不改计划（destination=plan 不可路由 + 无执行器），
              所以此按钮禁用：不给你一个「已应用到规划」的假回执。
            </p>
          </section>

          <!-- 6. 右栏：授权与同步 -->
          <section class="panel">
            <div class="panel-head">
              <div>
                <h3>授权与同步</h3>
                <div class="sub">Token 加密存储、权限隔离</div>
              </div>
            </div>

            <p v-if="accountsError" class="small muted">
              无权读取平台授权（需 publish 或 account_manage）：{{ accountsError.message }}
            </p>
            <p v-else-if="accounts.query.isPending.value" class="small muted">正在读取授权状态…</p>
            <template v-else>
              <p v-if="accounts.accounts.value.length === 0" class="small muted">
                还没有接入任何平台账号。
              </p>
              <div
                v-for="account in accounts.accounts.value"
                :key="account.pa_id"
                class="kv"
              >
                <span>{{ platformLabel(account.platform) }}数据授权</span>
                <span>
                  <span :class="authChipClass(account.auth_status)">
                    {{ authStatusLabel(account.auth_status) }}
                  </span>
                </span>
              </div>
              <div class="kv"><span>同步频率</span><span>{{ syncFrequencyText }}</span></div>
              <div class="kv"><span>上次同步</span><span>{{ lastSyncText }}</span></div>
            </template>

            <div class="divider" />
            <button class="btn-ghost btn-sm" type="button" @click="goAuth">
              重新授权 / 配置频率
            </button>
          </section>
        </aside>
      </div>
    </template>

    <!-- 导入弹层：复用既有 ImportPanel（含 IN-02 失败行、重复窗口确认） -->
    <Dialog v-model:open="importOpen" title="手动导入数据">
      <ImportPanel
        :observations="observations"
        :can-import="canWrite"
        :can-upload="canUpload"
        :library-id="session.libraryId"
        @imported="onImported"
      />
    </Dialog>

    <!-- 单素材报告（点击表格行） -->
    <Dialog :open="Boolean(materialRows)" title="单素材报告" @update:open="closeMaterial">
      <div v-if="materialRows" class="material">
        <p class="material__title">{{ titleOf(materialRows.contentId) }}</p>
        <p class="small muted">
          内容 ID <code>{{ materialRows.contentId }}</code> ·
          {{ materialRows.platforms.map(platformLabel).join(' / ') }} ·
          窗口 {{ range?.from ?? EMPTY_TEXT }} ~ {{ range?.to ?? EMPTY_TEXT }} ·
          {{ materialRows.observations }} 条观察
        </p>

        <div class="kpis kpis--mini">
          <div class="kpi">
            <div class="l">播放量</div>
            <div class="v">{{ formatInteger(materialRows.plays) }}</div>
            <div class="c c--none">本窗口合计</div>
          </div>
          <div class="kpi">
            <div class="l">互动率</div>
            <div class="v">{{ formatPercent(materialRows.engagement) }}</div>
            <div class="c c--none">分母为 0 显示 —</div>
          </div>
          <div class="kpi">
            <div class="l">完播率</div>
            <div class="v">{{ formatPercent(materialRows.completion) }}</div>
            <div class="c c--none">无完播计数显示 —</div>
          </div>
          <div class="kpi">
            <div class="l">花费</div>
            <div class="v">{{ formatInteger(materialTotals?.spend ?? null) }}</div>
            <div class="c c--none">{{ materialTotals?.currencies.join('、') || '无币种' }}</div>
          </div>
          <div class="kpi">
            <div class="l">ROI</div>
            <div class="v">{{ materialRoi }}</div>
            <div class="c c--none">收入 ÷ 花费</div>
          </div>
        </div>

        <p class="small muted">
          互动率口径：（点赞 + 评论 + 转发）÷ 播放；完播率：完播数 ÷ 播放。
          这一维度没有单独的分析接口，数值直接来自 IN-04 的同窗口观察。
        </p>

        <div class="row material__actions">
          <button
            class="btn-primary btn-sm"
            type="button"
            :disabled="!canWrite || reportCreating"
            :title="writeReason ?? '生成单素材报告会向 IN-05 申请一份报告（固定当前窗口快照）'"
            @click="generateMaterialReport"
          >
            生成单素材 AI 报告
          </button>
          <button class="btn-ghost btn-sm" type="button" @click="closeMaterial">关闭</button>
        </div>
        <p class="small muted">
          单素材的「AI 结论」来自 IN-05/IN-06；本环境 insight.report 端口未注册，
          报告会停在失败态并显示真实错误码，不会被写成「已生成」。
        </p>
        <p class="small muted">
          该素材本窗口合计：{{ formatInteger(materialTotals?.plays ?? null) }} 播放 ·
          {{ formatInteger(materialTotals?.completes ?? null) }} 完播（{{ materialCompletion }}）·
          互动率 {{ materialEngagement }} · 新增粉丝
          {{ formatInteger(materialTotals?.follows ?? null) }} ·
          {{ formatInteger(materialTotals?.observations ?? null) }} 条观察
        </p>
      </div>
    </Dialog>
  </div>
</template>

<style scoped>
/* 只有「本页独有的组合」放这里；面板/表格/KPI 等原型样式在
 * `app/styles/components.css` 的 `.sr-data` 作用域里（只追加，不改既有令牌）。 */
.sr-data {
  display: block;
}

.material {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.material__title {
  margin: 0;
  font-size: 15px;
  font-weight: 800;
}

.material__actions {
  gap: 8px;
}
</style>
