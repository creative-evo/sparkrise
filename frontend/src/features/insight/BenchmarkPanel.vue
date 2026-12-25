<script setup lang="ts">
/**
 * 数据页「行业对标」独立区（`62` §3.3 W4 / `31:148`；C5）。
 *
 * 两步式，且**与既有「AI 分析报告」面板完全隔离**（内部状态自持，不写
 * `reportState`/`reportRun`）：
 *
 * 1. 「检查样本」：`useMarketCapabilities('benchmark')` → `MarketFilters`
 *    （`kind=benchmark_cohort`，只渲染能力声明的 `category_id/window/follower_band`）
 *    + `QueryConfirm`（显式确认，0 点报价）→ `IN-09` 受理 → `IN-10` 纯读轮询；
 *    完成后展示 `coverage.items` / `warnings` / `sample_bias` / `total_known=false`。
 *    只有 `status ∈ {succeeded, partial}` 且 `coverage.items > 0` 且未过期才允许步骤②。
 * 2. 「生成对标报告」：`IN-05 industry_benchmark`（`cohort_ref` = ①的 `query_id`，
 *    只带 31:148 新字段）→ 有 `run_id` 时复用页面的既有 run 轮询 → 终态后
 *    `IN-06` 刷新；`insufficient` 无 `run_id` 时不轮询、如实写「样本不足，未调用模型」。
 *
 * R5：发布后观察时长只作为展示型分档随请求下发，**不控制取数窗口**。
 */
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { ApiError } from '@/shared/api/errors'
import { REPORT_TYPE } from '@/shared/api/types'
import type {
  InsightReportView,
  MarketQueryRequest,
  MarketSortKey,
  RunSnapshot,
} from '@/shared/api/types'
import { errorCodeLabel } from '@/shared/lib/errorLabels'
import { isTerminalStatus, statusLabel } from '@/shared/lib/statusLabels'
import {
  BENCHMARK_RUN_KEY,
  INSIGHT_BENCHMARK_MODEL_VERSION_ID,
  OBSERVATION_AGE_VALUES,
  benchmarkIdempotencyKey,
  buildIndustryBenchmarkRequest,
  createReportRequest,
  getInsightRun,
  getReport,
  observationAgeLabel,
} from '@/features/insight'
import type { ContentRow, DateRange } from '@/features/insight'
import { evidenceStatusLabel } from '@/features/inspect-report'
import {
  MarketFilters,
  PlatformSelector,
  QueryConfirm,
  availableQueryKinds,
  buildContinueRequest,
  buildMarketQueryRequest,
  coverageNotes,
  describeCostSummary,
  effectiveFilters,
  effectiveSorts,
  emptyMarketFilterDraft,
  findPlatformCapability,
  isAwaitingConfirmation,
  isPastExpiry,
  marketErrorText,
  marketQuote,
  queryStatusLabel,
  requestSignature,
  resolveSelectedPlatform,
  sessionNotice,
  useMarketCapabilities,
  useMarketQuery,
  validateMarketFilterDraft,
  warningNotices,
} from '@/features/market'
import type { MarketFilterDraft, MarketFilterKey } from '@/features/market'

const TARGET_LIMIT = 20
const INSUFFICIENT_TEXT = '样本不足（<30 条或 <10 位作者），未调用模型'
const DATE_ONLY_RE = /^\d{4}-\d{2}-\d{2}$/

const props = withDefaults(
  defineProps<{
    rows: readonly ContentRow[]
    range: DateRange | null
    caliberVersions?: readonly string[]
    canWrite?: boolean
    writeReason?: string
    libraryId?: string | null
    titleOf?: (contentId: string) => string
    /** 复用页面既有 run 轮询（`InsightPage.pollRun`，`key=BENCHMARK_RUN_KEY`）。 */
    pollRun?: (key: string, runId: string | null | undefined, statusUrl?: string | null) => void
    /** 页面 `runSnapshots[BENCHMARK_RUN_KEY]` 的投影。 */
    runSnapshot?: RunSnapshot | null
    /** 页面 `runErrors[BENCHMARK_RUN_KEY]` 的投影。 */
    runError?: string | null
  }>(),
  {
    caliberVersions: () => [],
    canWrite: false,
    writeReason: undefined,
    libraryId: null,
    titleOf: undefined,
    pollRun: undefined,
    runSnapshot: null,
    runError: null,
  },
)

const router = useRouter()

// ---------------------------------------------------------------------------
// 能力与步骤①（IN-11 → IN-09 → IN-10）
// ---------------------------------------------------------------------------

const capabilities = useMarketCapabilities('benchmark')
const capabilityPlatforms = capabilities.platforms
const selectedPlatform = ref<string | null>(null)

watch(
  capabilities.snapshot,
  (snapshot) => {
    selectedPlatform.value = resolveSelectedPlatform(snapshot, selectedPlatform.value)
  },
  { immediate: true },
)

const platformCap = computed(() =>
  findPlatformCapability(capabilities.snapshot.value, selectedPlatform.value),
)
const benchmarkKindAvailable = computed(() =>
  platformCap.value ? availableQueryKinds(platformCap.value).includes('benchmark_cohort') : false,
)
const availableFilters = computed<MarketFilterKey[]>(() =>
  effectiveFilters('benchmark_cohort', false, platformCap.value),
)
const availableSorts = computed<MarketSortKey[]>(() =>
  effectiveSorts('benchmark_cohort', false, platformCap.value),
)

function draftFromRange(range: DateRange | null): MarketFilterDraft {
  const base = emptyMarketFilterDraft()
  if (range) {
    base.windowStart = range.from
    base.windowEnd = range.to
  }
  return base
}

const draft = ref<MarketFilterDraft>(draftFromRange(props.range))

watch(
  () => props.range,
  (next) => {
    if (!next) {
      return
    }
    if (!draft.value.windowStart.trim() && !draft.value.windowEnd.trim()) {
      draft.value = { ...draft.value, windowStart: next.from, windowEnd: next.to }
    }
  },
  { immediate: true },
)

const validation = computed(() =>
  validateMarketFilterDraft(draft.value, {
    kind: 'benchmark_cohort',
    filters: availableFilters.value,
    sorts: availableSorts.value,
  }),
)

const queryRequest = computed<MarketQueryRequest>(() =>
  buildMarketQueryRequest({
    platform: selectedPlatform.value ?? '',
    purpose: 'benchmark',
    kind: 'benchmark_cohort',
    draft: draft.value,
    filters: availableFilters.value,
    sorts: availableSorts.value,
    quote: marketQuote(),
    confirmed: true,
  }),
)

const querySignature = computed(() => requestSignature(queryRequest.value))

const marketQuery = useMarketQuery()
const queryPhase = marketQuery.phase
const querySubmitting = marketQuery.submitting
const queryPolling = marketQuery.polling
const queryErrorText = marketQuery.errorText
const queryAccepted = marketQuery.accepted
const queryPollExhausted = marketQuery.pollExhausted
const queryView = computed(() => marketQuery.view.value)
const queryId = computed(() => marketQuery.queryId.value)
const queryStatus = computed(() => marketQuery.status.value)

/**
 * 暂停（awaiting_confirmation）后的续查确认卡：只有用户点「继续本次查询」才打开，
 * 请求走 `buildContinueRequest`（`session_acknowledge=true`、`confirmed=false`），
 * 仍需勾选确认后由 `onConfirm` 带 `confirmed=true` 提交——绝不自动续发。
 */
const continueConfirmOpen = ref(false)
const continueMode = computed(
  () => queryPhase.value === 'paused' && continueConfirmOpen.value,
)
const confirmRequest = computed<MarketQueryRequest>(() =>
  continueMode.value ? buildContinueRequest(queryRequest.value) : queryRequest.value,
)

const capabilityReason = computed<string | null>(() => {
  if (!props.canWrite) {
    return props.writeReason ?? '需要 data_view_export + plan_manage（viewer 只读，不能发起行业对标）'
  }
  if (props.rows.length === 0) {
    return '先导入或同步自有指标'
  }
  if (capabilities.degraded.value) {
    return capabilities.errorText.value || '市场能力加载未完成，暂不能发起新的市场查询'
  }
  if (capabilities.query.isPending.value) {
    return '正在读取市场能力…'
  }
  if (!capabilities.available.value) {
    return capabilities.unavailableReason.value ?? '当前账号在此用途下暂无可用的市场数据能力'
  }
  if (!selectedPlatform.value) {
    return '请选择数据来源平台'
  }
  if (!platformCap.value) {
    return '当前平台在此用途下没有可用的市场查询能力'
  }
  if (!benchmarkKindAvailable.value) {
    return '当前平台或用途不支持行业对标样本查询（缺 get_ranking 能力）'
  }
  return null
})

const confirmBlockedReason = computed<string | null>(() => {
  if (capabilityReason.value) {
    return capabilityReason.value
  }
  if (!validation.value.ok) {
    return Object.values(validation.value.errors).find((item) => Boolean(item)) ?? '筛选条件不合法'
  }
  if (!queryRequest.value.platform) {
    return '请选择数据来源平台'
  }
  if (querySubmitting.value || queryPolling.value) {
    return '查询中，请等待结果'
  }
  if (queryPhase.value === 'paused' && !continueMode.value) {
    return '样本查询需确认后继续（不会自动续发）'
  }
  return null
})

const showConfirm = computed(
  () =>
    !capabilityReason.value &&
    (queryPhase.value === 'idle' ||
      queryPhase.value === 'submitting' ||
      continueMode.value),
)

async function onConfirm(request: MarketQueryRequest): Promise<void> {
  if (confirmBlockedReason.value) {
    return
  }
  continueConfirmOpen.value = false
  clearBenchmarkReport()
  await marketQuery.submit({ ...request, confirmed: true })
}

/** 暂停态「继续本次查询」：只打开确认卡（不自动 POST），由用户再次勾选确认。 */
function openContinueConfirm(): void {
  if (!queryPaused.value || capabilityReason.value) {
    return
  }
  continueConfirmOpen.value = true
}

function cancelContinueConfirm(): void {
  continueConfirmOpen.value = false
}

async function retryQuery(): Promise<void> {
  if (capabilityReason.value) {
    return
  }
  clearBenchmarkReport()
  await marketQuery.retrySubmit()
}

function refreshQuery(): void {
  void marketQuery.refresh()
}

function onFiltersReset(): void {
  draft.value = draftFromRange(props.range)
  continueConfirmOpen.value = false
  marketQuery.reset()
  clearBenchmarkReport()
}

const coverage = computed<Record<string, unknown>>(() => {
  const raw = queryView.value?.coverage
  return raw && typeof raw === 'object' && !Array.isArray(raw)
    ? (raw as Record<string, unknown>)
    : {}
})

const coverageItemsNumber = computed<number | null>(() => {
  const raw = coverage.value.items
  if (typeof raw === 'number' && Number.isFinite(raw)) {
    return Math.trunc(raw)
  }
  if (typeof raw === 'string' && raw.trim() !== '') {
    const parsed = Number(raw)
    return Number.isFinite(parsed) ? Math.trunc(parsed) : null
  }
  return null
})

const coverageItems = computed<number>(
  () => coverageItemsNumber.value ?? queryView.value?.items?.length ?? 0,
)

const queryExpired = computed(() => isPastExpiry(queryView.value?.expires_at))
const querySucceeded = computed(
  () => queryStatus.value === 'succeeded' || queryStatus.value === 'partial',
)
const queryPaused = computed(
  () => isAwaitingConfirmation(queryStatus.value) || queryPhase.value === 'paused',
)
const queryErrorMessage = computed(() => (queryPhase.value === 'error' ? queryErrorText.value : ''))
const canRefresh = computed(
  () =>
    Boolean(queryId.value) &&
    queryPhase.value !== 'submitting' &&
    queryPhase.value !== 'polling',
)

/** 步骤② 的唯一合法入口：样本查询已完成、有样本、证据未过期。 */
const cohortReady = computed(() =>
  Boolean(
    queryView.value &&
      queryId.value &&
      querySucceeded.value &&
      coverageItems.value > 0 &&
      !queryExpired.value,
  ),
)
const cohortRef = computed<string | null>(() => (cohortReady.value ? queryId.value : null))

const queryNotices = computed(() => warningNotices(queryView.value?.warnings))
const sampleBias = computed(
  () =>
    coverage.value.sample_bias === true ||
    (queryView.value?.warnings ?? []).some((item) => item?.code === 'MARKET_SAMPLE_BIAS'),
)
const otherNotices = computed(() =>
  queryNotices.value.filter((notice) => notice.code !== 'MARKET_SAMPLE_BIAS'),
)
const coverageNoteList = computed(() => coverageNotes(coverage.value))
const queryCostText = computed(() =>
  queryView.value ? describeCostSummary(queryView.value.cost) : '',
)
const sessionText = computed(() => sessionNotice(queryView.value?.session))

watch(querySignature, () => {
  continueConfirmOpen.value = false
  if (queryPhase.value !== 'idle' || queryId.value) {
    marketQuery.reset()
    clearBenchmarkReport()
  }
})

// 离开暂停态（已确认续查 / 重置）后收起续查确认卡，避免残留可点的旧确认
watch(queryPhase, (phase) => {
  if (phase !== 'paused') {
    continueConfirmOpen.value = false
  }
})

watch(queryId, (next, previous) => {
  if (previous && previous !== next) {
    clearBenchmarkReport()
  }
})

// ---------------------------------------------------------------------------
// 步骤②：对标作品 / 时区 / 观察时长 / 口径 / 生成报告
// ---------------------------------------------------------------------------

const selectedTargets = ref<string[]>([])
const targetHint = ref<string | null>(null)
const timezone = ref<'Asia/Shanghai' | 'UTC'>('Asia/Shanghai')
const observationAge = ref<string>('all')

const caliberChoices = computed(() =>
  [...props.caliberVersions].map((item) => item.trim()).filter((item) => item.length > 0),
)
const caliberVersion = ref<string>(caliberChoices.value[0] ?? '')

watch(
  caliberChoices,
  (list) => {
    if (!caliberVersion.value || !list.includes(caliberVersion.value)) {
      caliberVersion.value = list[0] ?? ''
    }
  },
  { immediate: true },
)

watch(
  () => props.rows,
  (next) => {
    const available = new Set(next.map((row) => row.contentId))
    const kept = selectedTargets.value.filter((id) => available.has(id))
    if (kept.length !== selectedTargets.value.length) {
      selectedTargets.value = kept
    }
  },
)

function targetTitle(contentId: string): string {
  return props.titleOf?.(contentId) ?? contentId
}

function isTargetSelected(contentId: string): boolean {
  return selectedTargets.value.includes(contentId)
}

function toggleTarget(contentId: string): void {
  targetHint.value = null
  if (selectedTargets.value.includes(contentId)) {
    selectedTargets.value = selectedTargets.value.filter((id) => id !== contentId)
    return
  }
  if (selectedTargets.value.length >= TARGET_LIMIT) {
    targetHint.value = `最多选择 ${TARGET_LIMIT} 个作品`
    return
  }
  selectedTargets.value = [...selectedTargets.value, contentId]
}

function validDateOnly(raw: string): boolean {
  if (!DATE_ONLY_RE.test(raw)) {
    return false
  }
  const parsed = Date.parse(`${raw}T00:00:00Z`)
  return Number.isFinite(parsed) && new Date(parsed).toISOString().slice(0, 10) === raw
}

const reportWindow = computed<{ from: string; to: string } | null>(() => {
  const start = draft.value.windowStart.trim()
  const end = draft.value.windowEnd.trim()
  if (start || end) {
    if (!validDateOnly(start) || !validDateOnly(end)) {
      return null
    }
    if (end < start) {
      return null
    }
    return { from: start, to: end }
  }
  return props.range ? { from: props.range.from, to: props.range.to } : null
})

const benchmarkState = reactive<{
  phase: 'idle' | 'creating' | 'running' | 'done' | 'failed' | 'insufficient'
  reportId: string | null
  runId: string | null
  evidenceStatus: string | null
  note: string | null
  errorCode: string | null
  errorText: string | null
  report: InsightReportView | null
  reportError: string | null
  reportLoading: boolean
}>({
  phase: 'idle',
  reportId: null,
  runId: null,
  evidenceStatus: null,
  note: null,
  errorCode: null,
  errorText: null,
  report: null,
  reportError: null,
  reportLoading: false,
})

const localSnapshot = ref<RunSnapshot | null>(null)
const localRunError = ref<string | null>(null)
let localTimer: ReturnType<typeof setTimeout> | null = null

function clearLocalTimer(): void {
  if (localTimer !== null) {
    clearTimeout(localTimer)
    localTimer = null
  }
}

onBeforeUnmount(() => {
  clearLocalTimer()
})

function clearBenchmarkReport(): void {
  clearLocalTimer()
  localSnapshot.value = null
  localRunError.value = null
  benchmarkState.phase = 'idle'
  benchmarkState.reportId = null
  benchmarkState.runId = null
  benchmarkState.evidenceStatus = null
  benchmarkState.note = null
  benchmarkState.errorCode = null
  benchmarkState.errorText = null
  benchmarkState.report = null
  benchmarkState.reportError = null
  benchmarkState.reportLoading = false
}

const effectiveRunSnapshot = computed<RunSnapshot | null>(
  () => props.runSnapshot ?? localSnapshot.value,
)
const effectiveRunError = computed<string | null>(() => props.runError ?? localRunError.value)
const runStatusText = computed(() =>
  effectiveRunSnapshot.value ? statusLabel(effectiveRunSnapshot.value.status) : '',
)

const reportEvidenceText = computed(() =>
  evidenceStatusLabel(
    benchmarkState.report?.evidence_status ?? benchmarkState.evidenceStatus ?? '',
  ),
)

const runErrorMessage = computed<string>(() => {
  if (benchmarkState.phase !== 'failed') {
    return ''
  }
  const code = benchmarkState.errorCode ?? effectiveRunSnapshot.value?.error_code ?? null
  if (code) {
    return `对标报告生成失败：${errorCodeLabel(code)}`
  }
  return effectiveRunError.value ?? '对标报告生成失败，结论保持为空，不编造效果'
})

const insufficientNote = computed(() => {
  const note = benchmarkState.note?.trim() ?? ''
  return note && note !== INSUFFICIENT_TEXT ? note : ''
})

const generateDisabledReason = computed<string | null>(() => {
  if (!props.canWrite) {
    return props.writeReason ?? '需要 data_view_export + plan_manage'
  }
  if (benchmarkState.phase === 'creating') {
    return '正在提交对标报告申请…'
  }
  if (benchmarkState.phase === 'running') {
    return '对标报告生成中…'
  }
  if (capabilityReason.value) {
    return capabilityReason.value
  }
  if (!cohortRef.value) {
    if (querySubmitting.value || queryPolling.value) {
      return '等待步骤① 样本查询完成'
    }
    if (queryPaused.value) {
      return '样本查询需确认后继续（不会自动续发）'
    }
    if (queryExpired.value) {
      return '样本证据已过期，请重新检查样本'
    }
    if (queryStatus.value && !querySucceeded.value) {
      return `样本查询未完成：${queryStatusLabel(queryStatus.value)}`
    }
    if (querySucceeded.value && coverageItems.value <= 0) {
      return '样本为空，无法生成对标报告'
    }
    return '请先完成步骤① 检查样本'
  }
  if (selectedTargets.value.length === 0) {
    return '请至少选择 1 个自有作品'
  }
  if (selectedTargets.value.length > TARGET_LIMIT) {
    return `最多选择 ${TARGET_LIMIT} 个作品`
  }
  if (!reportWindow.value) {
    return '请先确定合法的时间窗（YYYY-MM-DD）'
  }
  if (!caliberVersion.value) {
    return '缺少口径版本（caliber_version），无法生成对标报告'
  }
  return null
})

function describeReportSubmitError(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return '对标报告申请未提交'
  }
  if (error.reason === 'REPORT_EVIDENCE_MISSING') {
    return '对标样本证据不可用（不存在、非本人、未完成或已过期），未建任务、未扣费；请重新检查样本'
  }
  const text = marketErrorText(error)
  if (text) {
    return text
  }
  return error.message || '对标报告申请未提交'
}

function pollLocally(runId: string, statusUrl?: string | null): void {
  const tick = async (): Promise<void> => {
    try {
      const snapshot = await getInsightRun(runId, statusUrl)
      localSnapshot.value = snapshot
      if (isTerminalStatus(snapshot.status) || snapshot.terminal) {
        return
      }
      localTimer = setTimeout(() => void tick(), 1000)
    } catch (error) {
      localRunError.value = error instanceof ApiError ? error.message : '运行状态读取失败'
    }
  }
  localTimer = setTimeout(() => void tick(), 400)
}

async function refreshBenchmarkReport(): Promise<void> {
  const reportId = benchmarkState.reportId
  if (!reportId) {
    return
  }
  benchmarkState.reportLoading = true
  benchmarkState.reportError = null
  try {
    const view = await getReport(reportId)
    if (benchmarkState.reportId !== reportId) {
      return
    }
    benchmarkState.report = view
    if (view.evidence_status) {
      benchmarkState.evidenceStatus = view.evidence_status
    }
  } catch (error) {
    if (benchmarkState.reportId !== reportId) {
      return
    }
    benchmarkState.reportError = error instanceof ApiError ? error.message : '对标报告读取失败'
  } finally {
    if (benchmarkState.reportId === reportId) {
      benchmarkState.reportLoading = false
    }
  }
}

watch(
  effectiveRunSnapshot,
  (snapshot) => {
    if (!snapshot || !benchmarkState.reportId || !benchmarkState.runId) {
      return
    }
    // 页面 runSnapshots 里可能还留着上一份报告的终态快照：run_id 不匹配不采用
    if (snapshot.run_id && snapshot.run_id !== benchmarkState.runId) {
      return
    }
    if (!isTerminalStatus(snapshot.status) && !snapshot.terminal) {
      if (benchmarkState.phase !== 'failed') {
        benchmarkState.phase = 'running'
      }
      if (snapshot.error_code) {
        benchmarkState.errorCode = snapshot.error_code
        benchmarkState.phase = 'failed'
      }
      return
    }
    const failed =
      Boolean(snapshot.error_code) ||
      snapshot.status === 'failed' ||
      snapshot.status === 'dead' ||
      snapshot.status === 'cancelled' ||
      snapshot.status === 'canceled' ||
      snapshot.status === 'timeout'
    if (failed) {
      benchmarkState.errorCode = snapshot.error_code ?? null
      benchmarkState.phase = 'failed'
    } else if (benchmarkState.phase !== 'failed') {
      benchmarkState.phase = 'done'
    }
    void refreshBenchmarkReport()
  },
  { immediate: true },
)

async function generateBenchmarkReport(): Promise<void> {
  if (generateDisabledReason.value) {
    return
  }
  const cohort = cohortRef.value
  const window = reportWindow.value
  if (!cohort || !window || !caliberVersion.value) {
    return
  }
  const request = buildIndustryBenchmarkRequest({
    targetIds: selectedTargets.value,
    window,
    caliberVersion: caliberVersion.value,
    cohortRef: cohort,
    timezone: timezone.value,
    observationAge: observationAge.value,
    modelVersionId: INSIGHT_BENCHMARK_MODEL_VERSION_ID,
    commandId: benchmarkIdempotencyKey(cohort, selectedTargets.value, window),
  })
  clearBenchmarkReport()
  benchmarkState.phase = 'creating'
  try {
    const accepted = await createReportRequest(request)
    benchmarkState.reportId = accepted.report_id
    benchmarkState.evidenceStatus = accepted.evidence_status
    benchmarkState.note = accepted.note
    if (accepted.run_id) {
      benchmarkState.runId = accepted.run_id
      benchmarkState.phase = 'running'
      if (props.pollRun) {
        props.pollRun(BENCHMARK_RUN_KEY, accepted.run_id, accepted.status_url)
      } else {
        pollLocally(accepted.run_id, accepted.status_url)
      }
    } else if (
      accepted.evidence_status === 'insufficient' ||
      accepted.status === 'insufficient'
    ) {
      benchmarkState.phase = 'insufficient'
      benchmarkState.note = accepted.note || INSUFFICIENT_TEXT
    } else {
      benchmarkState.phase = 'done'
      benchmarkState.note = accepted.note || '已受理；接口未返回 run id，无法跟踪后台进度'
    }
  } catch (error) {
    benchmarkState.phase = 'idle'
    benchmarkState.errorText = describeReportSubmitError(error)
  }
}

function openReport(): void {
  const reportId = benchmarkState.reportId
  if (!reportId) {
    return
  }
  void router.push({
    name: 'report',
    query: { type: REPORT_TYPE.INDUSTRY_BENCHMARK, id: reportId },
  })
}
</script>

<template>
  <div class="benchmark">
    <p class="small muted benchmark__intro">
      两步式：① 先检查行业对标样本（热门榜单样本，仅作参考）；② 用样本生成对标报告
      （本人值 / 样本中位数 / 差异；不做行业分位或排名）。
    </p>
    <p class="small muted benchmark__quote" data-testid="benchmark-quote">
      报价：{{ marketQuote().cost_points }} 点（试点期不扣客户点数；若触发供应商调用，其积分由平台硬预算承担/另记）
    </p>

    <p v-if="rows.length === 0" class="hint" data-testid="benchmark-no-own-data">
      先导入或同步自有指标
    </p>

    <template v-else>
      <!-- 步骤①：检查样本（IN-09 / IN-10，0 点） -->
      <section class="benchmark__step" data-testid="benchmark-step-cohort">
        <h4 class="benchmark__title">步骤① 检查样本</h4>

        <p
          v-if="capabilityReason"
          class="small muted benchmark__reason"
          data-testid="benchmark-capability-reason"
          role="status"
        >
          {{ capabilityReason }}
        </p>

        <template v-else>
          <PlatformSelector
            :platforms="capabilityPlatforms"
            :model-value="selectedPlatform"
            @update:model-value="selectedPlatform = $event"
          />

          <MarketFilters
            :filters="availableFilters"
            :sorts="availableSorts"
            :model-value="draft"
            :errors="validation.errors"
            @update:model-value="draft = $event"
            @reset="onFiltersReset"
          />

          <QueryConfirm
            v-if="showConfirm"
            :request="confirmRequest"
            :estimated-cost="queryAccepted?.estimated_cost ?? null"
            :session="queryView?.session ?? null"
            :disabled-reason="confirmBlockedReason"
            :loading="querySubmitting"
            @confirm="onConfirm"
            @cancel="cancelContinueConfirm"
          />
        </template>

        <p v-if="queryErrorMessage" class="hint hint--error" data-testid="benchmark-query-error">
          {{ queryErrorMessage }}
        </p>
        <div v-if="queryPhase === 'error'" class="row benchmark__actions">
          <button
            class="btn-ghost btn-sm"
            type="button"
            :disabled="Boolean(capabilityReason)"
            :title="capabilityReason ?? '重试会沿用同一请求标识，不会重复发起查询'"
            @click="retryQuery"
          >
            重试提交
          </button>
        </div>

        <div v-if="queryView" class="benchmark__coverage" data-testid="benchmark-cohort-summary">
          <p class="small muted">
            样本查询 <code>{{ queryView.query_id }}</code> · 状态：{{ queryStatusLabel(queryStatus) }}
            <template v-if="queryExpired"> · 已过期</template>
          </p>
          <p data-testid="benchmark-coverage-items">
            样本条数：{{
              coverageItemsNumber !== null
                ? `${coverageItemsNumber} 条`
                : `已取得 ${queryView.items?.length ?? 0} 条（覆盖条数未提供）`
            }}
          </p>
          <p
            v-if="queryExpired"
            class="hint hint--error"
            data-testid="benchmark-cohort-expired"
          >
            证据已过期：结果不再作为报告样本，请重新检查样本。
          </p>
          <p v-if="sampleBias" class="hint" data-testid="benchmark-sample-bias">
            热门样本参考（非行业全量），不可推断行业分位
          </p>
          <p v-if="coverage.total_known === false" class="small muted">
            总量未知：数据来源不提供结果总量，无法判断是否已取全。
          </p>
          <p
            v-for="notice in otherNotices"
            :key="notice.code"
            class="small muted"
          >
            {{ notice.label }}：{{ notice.detail }}
          </p>
          <ul v-if="coverageNoteList.length > 0" class="small muted benchmark__notes">
            <li v-for="note in coverageNoteList" :key="note.code">
              {{ note.label }}：{{ note.detail }}
            </li>
          </ul>
          <p v-if="queryCostText" class="small muted">{{ queryCostText }}</p>
          <p v-if="sessionText" data-testid="benchmark-session-notice">{{ sessionText }}</p>
          <p v-if="queryPaused" class="hint" data-testid="benchmark-paused">
            数据来源要求确认后继续：已有结果已保留，不会自动续发；如需继续请点击「继续本次查询」并再次确认。
          </p>
          <div v-if="queryPaused && !continueConfirmOpen" class="row benchmark__actions">
            <button
              class="btn-primary btn-sm"
              type="button"
              data-testid="benchmark-continue"
              :disabled="Boolean(capabilityReason)"
              :title="capabilityReason ?? '需再次确认后沿原会话继续，不会自动续发'"
              @click="openContinueConfirm"
            >
              继续本次查询
            </button>
          </div>
          <p v-if="queryPollExhausted" class="hint" data-testid="benchmark-poll-exhausted">
            已连续轮询达上限，已停止自动轮询；可手动刷新状态。
          </p>
          <div v-if="canRefresh" class="row benchmark__actions">
            <button
              class="btn-ghost btn-sm"
              type="button"
              data-testid="benchmark-refresh"
              @click="refreshQuery"
            >
              刷新状态
            </button>
          </div>
        </div>
      </section>

      <!-- 步骤②：生成对标报告（IN-05 industry_benchmark） -->
      <section class="benchmark__step" data-testid="benchmark-step-report">
        <h4 class="benchmark__title">步骤② 生成对标报告</h4>
        <p class="small muted">
          样本引用：
          <code v-if="cohortRef">{{ cohortRef }}</code>
          <span v-else>尚未取得可用样本</span>
        </p>

        <fieldset class="benchmark__targets" data-testid="benchmark-targets">
          <legend>对标作品（target_ids，1~20）</legend>
          <label
            v-for="row in rows"
            :key="row.contentId"
            class="benchmark__target"
          >
            <input
              type="checkbox"
              :value="row.contentId"
              :checked="isTargetSelected(row.contentId)"
              @change="toggleTarget(row.contentId)"
            />
            <span>{{ targetTitle(row.contentId) }}</span>
            <code class="small muted">{{ row.contentId }}</code>
          </label>
          <p v-if="targetHint" class="hint hint--error" role="alert">{{ targetHint }}</p>
          <p class="small muted">
            已选 {{ selectedTargets.length }} / {{ TARGET_LIMIT }}（首项作为主对标作品）
          </p>
        </fieldset>

        <div class="benchmark__fields">
          <label class="benchmark__field">
            <span>时区</span>
            <select v-model="timezone" data-testid="benchmark-timezone">
              <option value="Asia/Shanghai">Asia/Shanghai（默认）</option>
              <option value="UTC">UTC</option>
            </select>
          </label>

          <label class="benchmark__field">
            <span>发布后观察时长</span>
            <select v-model="observationAge" data-testid="benchmark-observation-age">
              <option v-for="age in OBSERVATION_AGE_VALUES" :key="age" :value="age">
                {{ observationAgeLabel(age) }}
              </option>
            </select>
          </label>

          <label v-if="caliberChoices.length > 1" class="benchmark__field">
            <span>口径版本（caliber_version）</span>
            <select v-model="caliberVersion" data-testid="benchmark-caliber">
              <option v-for="item in caliberChoices" :key="item" :value="item">{{ item }}</option>
            </select>
          </label>
          <p v-else-if="caliberVersion" class="small muted">
            口径版本：<code>{{ caliberVersion }}</code>
          </p>
          <p v-else class="small muted">口径版本：未提供（缺少 caliber_version，暂不能生成对标报告）</p>
        </div>

        <p class="small muted benchmark__age-note" data-testid="benchmark-observation-age-note">
          样本为快照数据，观察时长按数据截至时间与发布时间推导分档，不控制取数窗口。
        </p>

        <div class="row benchmark__actions">
          <button
            class="btn-primary btn-sm"
            type="button"
            data-testid="benchmark-generate"
            :disabled="Boolean(generateDisabledReason)"
            :aria-busy="benchmarkState.phase === 'creating' || undefined"
            :title="generateDisabledReason ?? '生成对标报告（0 点；需已完成步骤①）'"
            @click="generateBenchmarkReport"
          >
            {{ benchmarkState.phase === 'creating' ? '申请中…' : '生成对标报告' }}
          </button>
        </div>
        <p
          v-if="generateDisabledReason"
          class="small muted benchmark__generate-reason"
          data-testid="benchmark-generate-reason"
        >
          {{ generateDisabledReason }}
        </p>

        <p v-if="benchmarkState.errorText" class="hint hint--error" data-testid="benchmark-report-error">
          {{ benchmarkState.errorText }}
        </p>
        <p v-if="benchmarkState.reportError" class="hint hint--error">
          {{ benchmarkState.reportError }}
        </p>

        <div v-if="benchmarkState.reportId" class="benchmark__report-state" data-testid="benchmark-report-state">
          <p class="small muted">
            报告 <code>{{ benchmarkState.reportId }}</code> · 证据：{{ reportEvidenceText }}
          </p>
          <p v-if="benchmarkState.phase === 'creating'" class="small muted">正在提交对标报告申请…</p>
          <p v-else-if="benchmarkState.phase === 'running'" class="hint" data-testid="benchmark-report-running">
            对标报告生成中（run {{ runStatusText || '排队中' }}）…
          </p>
          <p v-if="runErrorMessage" class="hint hint--error" data-testid="benchmark-run-error">
            {{ runErrorMessage }}
          </p>
          <p
            v-if="effectiveRunError && benchmarkState.phase !== 'failed'"
            class="hint hint--error"
          >
            {{ effectiveRunError }}
          </p>
          <p v-if="benchmarkState.phase === 'insufficient'" class="hint" data-testid="benchmark-insufficient">
            {{ INSUFFICIENT_TEXT }}
            <template v-if="insufficientNote"> · {{ insufficientNote }}</template>
          </p>
          <p v-else-if="benchmarkState.phase === 'done'" class="hint" data-testid="benchmark-done">
            已生成报告（{{ reportEvidenceText }}）
            <template v-if="benchmarkState.note && benchmarkState.note !== INSUFFICIENT_TEXT">
              · {{ benchmarkState.note }}
            </template>
          </p>
          <p v-if="benchmarkState.reportLoading" class="small muted">正在读取报告…</p>
          <div class="row benchmark__actions">
            <button
              class="btn-ghost btn-sm"
              type="button"
              data-testid="benchmark-open-report"
              @click="openReport"
            >
              查看报告
            </button>
          </div>
        </div>
      </section>
    </template>
  </div>
</template>

<style scoped>
.benchmark {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3, 12px);
}

.benchmark__step {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-2, 8px);
  padding: var(--sr-space-3, 12px);
  border: 1px solid var(--sr-color-border, #e4e4ef);
  border-radius: var(--sr-radius-md, 8px);
}

.benchmark__title {
  margin: 0;
  font-size: 14px;
}

.benchmark__targets {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin: 0;
  padding: var(--sr-space-2, 8px) var(--sr-space-3, 12px);
  border: 1px solid var(--sr-color-border, #e4e4ef);
  border-radius: var(--sr-radius-sm, 6px);
}

.benchmark__target {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}

.benchmark__fields {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sr-space-2, 8px);
}

.benchmark__field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 13px;
}

.benchmark__actions {
  gap: 8px;
}

.benchmark__notes {
  margin: 0;
  padding-left: 18px;
}
</style>
