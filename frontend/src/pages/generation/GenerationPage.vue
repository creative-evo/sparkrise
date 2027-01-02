<script setup lang="ts">
/**
 * P-010 生成页 —— 按原型 `docs/materials/SparkRise(2).html:1504`（覆盖后的
 * `renderGenerate`）整页重做。
 *
 * ## 五个区块，顺序与文案照原型
 *
 * 1. pageHead：「内容生产引擎」/ 副题 / 「返回规划」+「提交生成任务」
 * 2. 无条目提示条（前置条件不满足才出现）
 * 3. 左栏「生成配置」：条目 select → 模式 → 混剪素材提示 → 画幅 → 4 项参数
 *    → 点数 chips → 提交 / 查看账单
 * 4. 右栏「成片预览」：状态 chip → 预览块（无产物时空态）→ 标识 / 审核 chips
 *    → 真实进度条 → 重新生成 / 调整参数 / 进入剪辑台
 * 5. 底部「任务队列」6 列表格 + 刷新
 *
 * ## 三件**不照原型**的事（原型是演示脚本，照做就是假数据）
 *
 * | 原型写法 | 本页做法 | 原因 |
 * | --- | --- | --- |
 * | `setInterval` 随机爬到 100%，然后扣 10 点、提示「AI 标识已注入」 | 只显示 `GET {status_url}` / 任务行里的真实 `progress`，跑完就是跑完 | `production.generate` 在当前环境**必然失败**（`llm_*` 三项未配置，端口未注册），任何「生成完成」都是假成功 |
 * | 「本次消耗 10 点数」写死 | 每次选择变化都真调 `POST /account/points-quotes`，显示接口返回的 `cost_points`（60 / 140） | 定价口径是 60/140，写死等于把错误价格摆在用户面前 |
 * | 「AI 生成 · 已标识」「审核通过」静态展示 | 只有 `status=ready` 且有真实 `artifact_id` 时才说「已标识」，审核 chip 读真实 `audit_status` | 没有产物就说已标识 / 已审核，是「假成功文案」硬线 |
 *
 * ## 提交为什么要点两下
 *
 * `AC-12` 要求「先报价、展示点数与定价版本、确认后才建任务」。所以
 * 「提交生成任务」= 取报价 + 打开确认框；确认框里的「确认生成」才真发
 * `PR-01`（带幂等键）。这一步不省：省掉就等于用户没见过价格就扣点。
 *
 * ## 提示词脚本（`?from=script|viral&prompt=`）
 *
 * 原型在脚本驱动模式下**隐藏条目选择**，直接拿脚本首 40 字当条目。但 `PR-01`
 * 强制 `content_id + script_revision_id`（后端 `_validate` 缺一个就 422），
 * 所以这里保留条目选择，只在标题上标「（提示词脚本）」并把脚本首 40 字显示出来。
 * 当前版本没有任何入口传这两个参数，属于「契约先留、入口未接」。
 *
 * ## 参考素材：`?asset_ids=a,b`（首页「+ 参考素材」带进来的）
 *
 * 首页把 12 张以内的参考素材拼成逗号分隔的 `asset_ids` 推进 `/generate`。
 * 本页把它接住：参数解析 → chip 显示（名称取不到就显示 id 前 8 位）→ 可移除
 * （`router.replace` 同步 query，不污染历史）→ 随任务提交到
 * `asset_refs` + `source_snapshot.asset_ids`（后端 `CreateGenerationTaskRequest`
 * 真的有这两个字段，不是「显示一下就算用上了」）。
 *
 * 从 `/plan`、`/viral` 进来没有这个参数：不渲染 chip 区、不发素材请求、不报错。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { useQuery } from '@tanstack/vue-query'

import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { ApiError, toApiError } from '@/shared/api/errors'
import { CAPABILITY } from '@/shared/api/types'
import type {
  AssetView,
  ContentItemView,
  CreateGenerationTaskRequest,
  GenerationTaskSummary,
  PlanView,
  PointsQuoteView,
} from '@/shared/api/types'
import { errorCodeLabel } from '@/shared/lib/errorLabels'
import BatchDialog from './BatchDialog.vue'
import BriefPlanDialog from './BriefPlanDialog.vue'
import StudioDialog from './StudioDialog.vue'
import { getScriptRevision, listContentItems, listPlans } from '@/features/plan-calendar/api'
import {
  GENERATION_ACTION,
  TASK_QUEUE_LIMIT,
  getGenerationTask,
  listBillingRecords,
  listRecentGenerationTasks,
  listLibraryAssets,
  requestPointsQuote,
} from '@/features/generation/api'
import {
  BGM_OPTIONS,
  DURATION_OPTIONS,
  GENERATION_MODE_OPTIONS,
  MATERIAL_PREFERENCE_OPTIONS,
  RATIO_OPTIONS,
  VOICE_OPTIONS,
  apiModeFor,
  apiModeLabel,
  assetChipLabel,
  auditStatusLabel,
  billingOperationLabel,
  buildGenerationRequest,
  confirmedOnly,
  formatTaskTime,
  generationProgress,
  hasRealArtifact,
  pickMixAssets,
  pointsScopeLabel,
  runStageLabel,
  runStatusLabel,
  scriptExcerpt,
  taskStatusLabel,
  type GenerationUiMode,
} from '@/features/generation/rules'
import {
  QuoteConfirmDialog,
  computeInputHash,
  listPointsAccounts,
  useSubmitGeneration,
} from '@/features/submit-generation'
import type { GenerationSelectionSummary, SummaryLine } from '@/features/submit-generation'
import States from '@/shared/ui/States/States.vue'

const route = useRoute()
const router = useRouter()
const session = useSessionStore()
const context = useContextStore()

function firstQuery(value: unknown): string {
  const raw = Array.isArray(value) ? value[0] : value
  return typeof raw === 'string' ? raw.trim() : ''
}

function asApiError(value: unknown): ApiError | null {
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
}

/**
 * 首页「参考素材」的上限（`HomePage.vue` 的 `MAX_REFERENCE_ASSETS` 同一个 12）。
 *
 * 解析时按同一上限截断：手工改 query 塞 500 个 id 不能让本页去选 500 个素材。
 */
const MAX_REFERENCE_ASSETS = 12

/**
 * 解析 `?asset_ids=`（首页用**逗号分隔的单个字符串**传，见
 * `HomePage.vue: createVideo()`）。同时兼容重复 key（`?asset_ids=a&asset_ids=b`），
 * 因为手工拼链接 / 别的入口可能那样写。去重保序，超上限截断。
 */
function parseAssetIds(raw: unknown): string[] {
  const parts = (Array.isArray(raw) ? raw : [raw])
    .filter((value): value is string => typeof value === 'string')
    .flatMap((value) => value.split(','))
    .map((value) => value.trim())
    .filter((value) => value !== '')
  const seen = new Set<string>()
  const ids: string[] = []
  for (const id of parts) {
    if (seen.has(id)) {
      continue
    }
    seen.add(id)
    ids.push(id)
    if (ids.length >= MAX_REFERENCE_ASSETS) {
      break
    }
  }
  return ids
}

// ---------------------------------------------------------------------------
// 能力门控（能力码来自后端 `common/auth/capabilities.py` 的八项，不猜）
// ---------------------------------------------------------------------------

const canEdit = computed(() => session.hasCapability(CAPABILITY.CONTENT_EDIT))
const canPlan = computed(() => session.hasCapability(CAPABILITY.PLAN_MANAGE))
const canManageAssets = computed(() => session.hasCapability(CAPABILITY.ASSET_MANAGE))
/** 余额 / 账单：后端 `AC-11/13` 要 `data_view_export` + `content_edit|plan_manage`。 */
const canViewBalance = computed(
  () => session.hasCapability(CAPABILITY.DATA_VIEW_EXPORT) && (canEdit.value || canPlan.value),
)
const writeCredentialsMissing = computed(() => session.writeCredentialsMissing)
const libraryId = computed(() => session.libraryId)

// ---------------------------------------------------------------------------
// 已确认内容条目
// ---------------------------------------------------------------------------

/**
 * `GET /plan/content-items` 必须带 `plan_id`（后端单条 Query 约束），没有
 * 「跨计划列已确认条目」的接口。所以先列计划，再逐个取条目——这是**接口
 * 形状决定的**，不是懒得多写一个请求。
 */
const contentItemsQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'generation', 'confirmed-items')),
  queryFn: async ({ signal }) => {
    const plans: PlanView[] = await listPlans(signal)
    const groups = await Promise.all(
      plans.map((plan) => listContentItems({ planId: plan.plan_id, from: '', to: '' }, signal)),
    )
    const flat: ContentItemView[] = groups.flat()
    return confirmedOnly(flat)
  },
  enabled: computed(() => session.authenticated && canPlan.value),
})

const confirmedItems = computed<ContentItemView[]>(() => contentItemsQuery.data.value ?? [])
const itemsError = computed(() => asApiError(contentItemsQuery.error.value))

/**
 * 一条已确认条目都没有。
 *
 * 用户反馈 6：这个状态**不再**单独挂一条黄色提示条——禁用原因已经写在提交
 * 按钮的 `title` 上、下拉框占位也写着「暂无已确认条目」，再压一条黄条只是重复。
 * 同一个条件还用来挡掉下面那条 `submitBlockReason` 兜底提示：只删旧黄条的话，
 * 兜底分支会立刻用措辞略有不同的同一句话把黄条又画回来。
 */
const noConfirmedItems = computed(() => confirmedItems.value.length === 0)

const contentId = ref(firstQuery(route.query.content_id))

// 选中项消失（被回退成草稿 / 换范围）时回落到第一条，避免选中一个不在列表里的 id
watch(confirmedItems, (list) => {
  if (contentId.value && list.some((item) => item.content_id === contentId.value)) {
    return
  }
  contentId.value = list[0]?.content_id ?? ''
})

const selectedItem = computed<ContentItemView | null>(
  () => confirmedItems.value.find((item) => item.content_id === contentId.value) ?? null,
)
const scriptRevisionId = computed(() => selectedItem.value?.confirmed_script_revision_id ?? '')

/**
 * 脚本驱动（提示词脚本 / 爆款改写入口）。见文件头「提示词脚本」一节。
 */
const scriptDriven = computed(() => {
  const from = firstQuery(route.query.from)
  const prompt = firstQuery(route.query.prompt)
  return (from === 'script' || from === 'viral') && prompt.length > 0
})
const scriptPrompt = computed(() => firstQuery(route.query.prompt))
const scriptText = computed(() =>
  scriptExcerpt(scriptPrompt.value || selectedItem.value?.title || '', 40),
)

// ---------------------------------------------------------------------------
// 生成参数
// ---------------------------------------------------------------------------

/**
 * 首页「创作 →」除了 `asset_ids` 还带了 `genMode` / `genRatio`
 * （`HomePage.vue: createVideo()`）。这两个值同样是「用户选过的」，
 * 不读就等于在首页选完模式/画幅，到了生产页又被重置。
 *
 * 只接受白名单值：query 是用户可改的输入，非法值回落到默认而不是当成
 * 后端 `mode` 直接提交（后端 `_validate` 会 422）。
 */
function initialMode(): GenerationUiMode {
  const fromQuery = firstQuery(route.query.genMode)
  return GENERATION_MODE_OPTIONS.some((option) => option.value === fromQuery)
    ? (fromQuery as GenerationUiMode)
    : 'pure'
}

function initialRatio(): string {
  const fromQuery = firstQuery(route.query.genRatio)
  return RATIO_OPTIONS.includes(fromQuery) ? fromQuery : (RATIO_OPTIONS[0] ?? '9:16')
}

const mode = ref<GenerationUiMode>(initialMode())
const ratio = ref<string>(initialRatio())
const voice = ref<string>(VOICE_OPTIONS[0] ?? '自然女声')
const bgm = ref<string>(BGM_OPTIONS[0] ?? '轻快氛围')
const duration = ref<number>(30)
const materialPreference = ref<string>(MATERIAL_PREFERENCE_OPTIONS[0]?.value ?? 'real_first')

const modeHint = computed(
  () => GENERATION_MODE_OPTIONS.find((item) => item.value === mode.value)?.hint ?? '',
)
const apiMode = computed(() => apiModeFor(mode.value))

// 混剪素材：只有 mix 模式才请求（原型「已自动匹配品牌素材库片段」）
const mixAssetsQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'generation', 'mix-assets', libraryId.value)),
  queryFn: ({ signal }) => listLibraryAssets(libraryId.value ?? '', 30, signal),
  enabled: computed(
    () => mode.value === 'mix' && Boolean(libraryId.value) && canManageAssets.value,
  ),
})

const mixAssets = computed(() =>
  pickMixAssets(mixAssetsQuery.data.value?.items ?? []).filter((asset) => asset.status !== 'archived'),
)
const mixAssetIds = computed(() =>
  mode.value === 'mix' ? mixAssets.value.map((asset) => asset.asset_id) : [],
)
const mixAssetsError = computed(() => asApiError(mixAssetsQuery.error.value))

// ---------------------------------------------------------------------------
// 参考素材（首页「+ 参考素材」选的那几张，`?asset_ids=a,b`）
// ---------------------------------------------------------------------------

/**
 * 已选参考素材 id。
 *
 * 首页把 ids 拼进 query，但本页原先**只读 `prompt`/`from`/`content_id`**，
 * 于是「在首页精心选的素材」到生产页静默丢失——选完等于没选。这里把它
 * 接住：显示 chip、允许就地移除，并随任务一起提交（见 `submitAssetIds`）。
 *
 * 从 `/plan`、`/viral` 进来没有这个参数 → 空数组 → 页面上不出现 chip 区，
 * 也不发素材请求（不是「空 chip 区 + 报错」）。
 */
const referenceAssetIds = ref<string[]>(parseAssetIds(route.query.asset_ids))

/**
 * 素材详情（要名称，也要提交时的许可快照：`commercial`/`channels`/`sha256_hex`）。
 *
 * `library_id` 是必填（后端缺它就是 400），所以没选库时不发请求；拿不到
 * 详情就退回 `素材 <id 前 8 位>`，不留空白 chip。
 */
const referenceAssetsQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'generation', 'reference-assets', libraryId.value)),
  queryFn: ({ signal }) => listLibraryAssets(libraryId.value ?? '', 50, signal),
  enabled: computed(() => referenceAssetIds.value.length > 0 && Boolean(libraryId.value)),
})

const referenceAssetPool = computed<AssetView[]>(() => referenceAssetsQuery.data.value?.items ?? [])
const referenceAssetsError = computed(() => asApiError(referenceAssetsQuery.error.value))

const referenceAssetChips = computed(() =>
  referenceAssetIds.value.map((assetId) => {
    const found = referenceAssetPool.value.find((asset) => asset.asset_id === assetId)
    return {
      assetId,
      label: found ? assetChipLabel(found) : `素材 ${assetId.slice(0, 8)}`,
    }
  }),
)

/** 找到详情的那些（提交时才能带上许可快照）。 */
const resolvedReferenceAssets = computed(() =>
  referenceAssetPool.value.filter((asset) => referenceAssetIds.value.includes(asset.asset_id)),
)

/**
 * 提交用的素材 id：参考素材在前、混剪素材在后，去重保序。
 *
 * 两者都要进 `asset_refs` + `source_snapshot.asset_ids`——后端
 * `CreateGenerationTaskRequest.asset_refs` 是 `list[dict]`，不接收就是
 * 「用户看到的素材」和「任务记录的素材」对不上。
 */
const submitAssetIds = computed<string[]>(() => {
  const seen = new Set<string>()
  const ids: string[] = []
  for (const id of [...referenceAssetIds.value, ...mixAssetIds.value]) {
    if (!seen.has(id)) {
      seen.add(id)
      ids.push(id)
    }
  }
  return ids
})

const submitAssets = computed<AssetView[]>(() => {
  const byId = new Map<string, AssetView>()
  for (const asset of [...resolvedReferenceAssets.value, ...mixAssets.value]) {
    byId.set(asset.asset_id, asset)
  }
  return [...byId.values()]
})

/** 移除后同步 query：`replace` 不新增历史，避免「后退」回到刚移掉的状态。 */
function syncReferenceAssetsQuery(): void {
  const query = { ...route.query }
  if (referenceAssetIds.value.length > 0) {
    query.asset_ids = referenceAssetIds.value.join(',')
  } else {
    delete query.asset_ids
  }
  void router.replace({ query })
}

function removeReferenceAsset(assetId: string): void {
  const next = referenceAssetIds.value.filter((id) => id !== assetId)
  if (next.length === referenceAssetIds.value.length) {
    return
  }
  referenceAssetIds.value = next
  syncReferenceAssetsQuery()
}

/** 同一路由换 query（例如从另一个入口再进本页）时不重新挂载，靠这里跟上。 */
watch(
  () => route.query.asset_ids,
  (next) => {
    const parsed = parseAssetIds(next)
    if (parsed.join(',') === referenceAssetIds.value.join(',')) {
      return
    }
    referenceAssetIds.value = parsed
  },
)

function goAssets(): void {
  void router.push({ name: 'assets' })
}

// ---------------------------------------------------------------------------
// 积分：余额（AC-11）+ 实时报价（AC-12）
// ---------------------------------------------------------------------------

const pointsQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'generation', 'points')),
  queryFn: ({ signal }) => listPointsAccounts(signal),
  enabled: computed(() => session.authenticated && canViewBalance.value),
})

// `listPointsAccounts` 返回 `Page`：账户在 `.items`（旧后端裸数组已由解析器包成单页）
const pointsAccounts = computed(() => pointsQuery.data.value?.items ?? [])
const tenantAccount = computed(
  () => pointsAccounts.value.find((account) => account.scope_kind === 'tenant') ?? null,
)
const balanceText = computed(() => {
  if (!canViewBalance.value) {
    return '余额不可用（需要 data_view_export + content_edit）'
  }
  if (pointsQuery.isPending.value) {
    return '余额加载中…'
  }
  if (asApiError(pointsQuery.error.value)) {
    return `余额读取失败（${asApiError(pointsQuery.error.value)?.code ?? '未知错误'}）`
  }
  if (!tenantAccount.value) {
    return '当前范围没有积分账户'
  }
  return `余额 ${tenantAccount.value.available_points} 点（冻结 ${tenantAccount.value.reserved_points}）`
})

const liveQuote = ref<PointsQuoteView | null>(null)
const liveQuoteLoading = ref(false)
const liveQuoteError = ref<ApiError | null>(null)
let quoteAbort: AbortController | null = null
let quoteTimer: ReturnType<typeof setTimeout> | null = null

const selectionSummary = computed<GenerationSelectionSummary>(() => ({
  contentTitle: selectedItem.value?.title ?? null,
  contentId: contentId.value,
  scriptRevisionId: scriptRevisionId.value,
  mode: apiMode.value,
  ratio: ratio.value,
  targetDuration: duration.value,
  materialPreference: materialPreference.value,
  assetIds: submitAssetIds.value,
  avatarId: null,
  knowledgeIds: [],
  modelVersionId: null,
}))

const inputHash = computed(() => computeInputHash(selectionSummary.value))

const costText = computed(() => {
  if (!selectedItem.value) {
    return '本次消耗 — 点数'
  }
  // 已有上一份报价时先沿用它的数字：换画幅这类操作会重报价，
  // 但把「60 点数」闪成「计算中」只会让用户以为价格丢了。
  if (liveQuoteLoading.value && !liveQuote.value) {
    return '点数计算中…'
  }
  if (liveQuoteError.value) {
    return liveQuoteError.value.code === 'E0011'
      ? '该动作暂未开放（定价未配置）'
      : `点数暂不可用（${liveQuoteError.value.code}）`
  }
  if (!liveQuote.value) {
    return '本次消耗 — 点数'
  }
  return `本次消耗 ${liveQuote.value.cost_points} 点数`
})

/**
 * 报价是只读、无副作用的（`points_quotes.py` 只签发凭据），所以选什么就
 * 立刻问一次价，让「本次消耗 N 点数」是接口给的真值，而不是前端单价表。
 */
async function refreshLiveQuote(): Promise<void> {
  if (!session.authenticated || !selectedItem.value) {
    liveQuote.value = null
    liveQuoteError.value = null
    liveQuoteLoading.value = false
    return
  }
  quoteAbort?.abort()
  const controller = new AbortController()
  quoteAbort = controller
  liveQuoteLoading.value = true
  try {
    const quote = await requestPointsQuote(
      {
        action: GENERATION_ACTION,
        mode: apiMode.value,
        input_hash: inputHash.value,
        model_version_id: null,
      },
      controller.signal,
    )
    liveQuote.value = quote
    liveQuoteError.value = null
  } catch (cause) {
    const error = toApiError(cause)
    if (error.kind === 'abort') {
      return
    }
    liveQuote.value = null
    liveQuoteError.value = error
  } finally {
    if (quoteAbort === controller) {
      quoteAbort = null
      liveQuoteLoading.value = false
    }
  }
}

function scheduleLiveQuote(): void {
  if (quoteTimer !== null) {
    clearTimeout(quoteTimer)
  }
  quoteTimer = setTimeout(() => {
    quoteTimer = null
    void refreshLiveQuote()
  }, 350)
}

watch(
  () => [selectedItem.value?.content_id, scriptRevisionId.value, mode.value, ratio.value, duration.value, materialPreference.value],
  () => scheduleLiveQuote(),
)

// ---------------------------------------------------------------------------
// 提交（报价 → 确认 → 幂等提交，状态机在 useSubmitGeneration）
// ---------------------------------------------------------------------------

const dialogSummary = ref<SummaryLine[]>([])

const summaryLines = computed<SummaryLine[]>(() => {
  const item = selectedItem.value
  const lines: SummaryLine[] = [
    { label: '内容条目', value: item?.title ?? (contentId.value || '未选择') },
    { label: '脚本版本', value: scriptRevisionId.value || '无已确认版本' },
    { label: '生成模式', value: apiModeLabel(apiMode.value) },
    { label: '画幅', value: ratio.value },
    { label: '配音音色', value: voice.value },
    { label: '背景音乐', value: bgm.value },
    { label: '目标时长', value: `${duration.value} 秒` },
    {
      label: '素材偏好',
      value: MATERIAL_PREFERENCE_OPTIONS.find((option) => option.value === materialPreference.value)?.label ?? materialPreference.value,
    },
    { label: '混剪素材', value: mixAssetIds.value.length > 0 ? `${mixAssetIds.value.length} 个` : '无（纯 AI 生成）' },
    {
      label: '参考素材',
      value:
        referenceAssetIds.value.length > 0
          ? `${referenceAssetIds.value.length} 个（随任务提交 asset_refs 与 source_snapshot.asset_ids）`
          : '无',
    },
  ]
  if (scriptDriven.value) {
    lines.push({ label: '提示词脚本', value: scriptText.value || '（空）' })
  }
  return lines
})

function buildRequest(quote: PointsQuoteView): CreateGenerationTaskRequest {
  return buildGenerationRequest(
    {
      contentId: contentId.value,
      scriptRevisionId: scriptRevisionId.value,
      uiMode: mode.value,
      ratio: ratio.value,
      voice: voice.value,
      bgm: bgm.value,
      targetDuration: duration.value,
      materialPreference: materialPreference.value,
      assetIds: submitAssetIds.value,
      assets: submitAssets.value,
    },
    {
      pricing_policy_id: quote.pricing_policy_id,
      quoted_points: quote.cost_points,
      quote_id: quote.quote_id,
    },
  )
}

const {
  quote,
  quotePending,
  quoteError,
  quoteFailure,
  dialogOpen,
  phase,
  accepted,
  reconciledTask,
  submitError,
  submitFailure,
  canRetry,
  canClose,
  runSnapshot,
  runError,
  requestQuote,
  submit,
  retry,
  recheck,
  closeDialog,
  setContentId,
} = useSubmitGeneration({ buildRequest })

// 超时查单要按「当前内容项」缩小范围（换条目时同步给状态机）
watch(contentId, (next) => setContentId(next), { immediate: true })

const submitting = computed(() => phase.value === 'submitting' || phase.value === 'reconciling')

/** 提交前置条件：不成立就 disabled 并把原因写在按钮上（不弹 toast）。 */
const submitBlockReason = computed<string | null>(() => {
  if (!session.authenticated) {
    return '需要先登录'
  }
  if (!canEdit.value) {
    return '当前角色没有生成能力'
  }
  if (!canPlan.value) {
    return '当前角色没有规划能力，无法读取已确认条目'
  }
  if (writeCredentialsMissing.value) {
    return '当前登录状态已过期，请重新登录后再试'
  }
  if (!selectedItem.value) {
    return '没有已确认的内容条目：请先在规划工作台确认规划（FR-018）'
  }
  if (selectedItem.value.requires_reconfirmation) {
    return '该条目的脚本在确认后又被改动，请先到脚本页重新确认'
  }
  if (!scriptRevisionId.value) {
    return '该条目没有已确认的脚本版本，确认后才能生成'
  }
  if (contentItemsQuery.isFetching.value) {
    return '正在读取已确认条目…'
  }
  return null
})

const submitDisabled = computed(() => Boolean(submitBlockReason.value) || submitting.value || quotePending.value)

function onSubmitGeneration(): void {
  if (submitBlockReason.value) {
    return
  }
  dialogSummary.value = summaryLines.value
  void requestQuote({
    action: GENERATION_ACTION,
    mode: apiMode.value,
    input_hash: inputHash.value,
    model_version_id: null,
  })
}

function onDialogClose(): void {
  if (!closeDialog()) {
    return
  }
  dialogSummary.value = []
}

watch(phase, (next) => {
  if (next === 'accepted') {
    void tasksQuery.refetch()
    void pointsQuery.refetch()
  }
})

// ---------------------------------------------------------------------------
// 任务队列 + 真实进度
// ---------------------------------------------------------------------------

const tasksQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'generation', 'tasks')),
  queryFn: ({ signal }) => listRecentGenerationTasks({ limit: TASK_QUEUE_LIMIT }, signal),
  enabled: computed(() => session.authenticated && canEdit.value),
})

const tasks = computed<GenerationTaskSummary[]>(() => tasksQuery.data.value?.items ?? [])
const tasksError = computed(() => asApiError(tasksQuery.error.value))
const latestTask = computed<GenerationTaskSummary | null>(() => tasks.value[0] ?? null)

const taskTitleById = computed(() => {
  const map = new Map<string, string>()
  for (const item of confirmedItems.value) {
    map.set(item.content_id, item.title ?? '未命名内容')
  }
  return map
})

function taskTitle(task: GenerationTaskSummary): string {
  return taskTitleById.value.get(task.content_id) ?? `内容 ${task.content_id.slice(-6)}`
}

/** 任务详情（`PR-03`）：补审核状态 / 账单状态 / 真实 error_code。 */
const taskDetailQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'generation', 'task-detail', latestTask.value?.task_id ?? '')),
  queryFn: ({ signal }) => getGenerationTask(latestTask.value?.task_id ?? '', signal),
  enabled: computed(() => Boolean(latestTask.value) && canEdit.value),
})

/**
 * 配套文案（原型 `renderCopySection`）：标题 + 口播文案来自选定条目的已确认
 * 脚本修订（`PL-07` 只读）。原型里这是 `state.scriptCopy` 的写死演示数组，
 * 这里换成真实修订，没有已确认修订就如实说没有。
 */
const scriptRevisionQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'generation', 'script-revision', scriptRevisionId.value || 'none'),
  ),
  queryFn: ({ signal }) => getScriptRevision(scriptRevisionId.value, signal),
  enabled: computed(() => Boolean(scriptRevisionId.value) && canEdit.value),
})

const scriptRevision = computed(() => scriptRevisionQuery.data.value ?? null)
const scriptRevisionError = computed(() => asApiError(scriptRevisionQuery.error.value))

const latestTaskDetail = computed(() => taskDetailQuery.data.value ?? null)

const progress = computed(() =>
  generationProgress(
    runSnapshot.value,
    latestTask.value?.progress ?? 0,
    latestTask.value?.status ?? null,
  ),
)

/**
 * 受理横幅里的「服务端状态」。
 *
 * 202 那一刻的状态是 `generating`（受理语义），但几秒后任务可能已经 failed。
 * 横幅若一直念受理时的旧值，会和右栏「生成失败」自相矛盾——所以只要任务队列
 * 里已经有**同一个任务**的更新状态，就以它为准。
 */
const acceptedStatusLabel = computed(() => {
  const task = latestTask.value
  if (accepted.value && task && task.task_id === accepted.value.task_id) {
    return taskStatusLabel(task.status)
  }
  return taskStatusLabel(accepted.value?.status ?? null)
})

const activeRunStatus = computed(() => {
  if (accepted.value) {
    return runSnapshot.value?.status ?? accepted.value.status
  }
  return latestTask.value?.status ?? null
})

const activeErrorCode = computed<string | null>(() => {
  const fromRun = runSnapshot.value?.error_code ?? null
  if (fromRun) {
    return fromRun
  }
  return latestTaskDetail.value?.error_code ?? latestTask.value?.error_code ?? null
})

const activeStage = computed(() => runStageLabel(runSnapshot.value?.stage ?? latestTaskDetail.value?.stage ?? null))

const readyArtifact = computed(() => (hasRealArtifact(latestTaskDetail.value) ? latestTaskDetail.value : null))

const statusChip = computed<{ label: string; tone: 'g' | 'y' }>(() => {
  // 「生成完成」只在真有产物时说；失败优先于「等待生成」，别把失败显示成还没开始
  if (progress.value.stageIndex === 4 && latestTask.value?.status === 'ready') {
    return { label: '生成完成', tone: 'g' }
  }
  if (activeRunStatus.value === 'failed' || latestTask.value?.status === 'failed') {
    return { label: '生成失败', tone: 'y' }
  }
  if (
    activeRunStatus.value === 'generating' ||
    runSnapshot.value?.status === 'running' ||
    runSnapshot.value?.status === 'queued'
  ) {
    return { label: '生成中', tone: 'y' }
  }
  return { label: '等待生成', tone: 'y' }
})

const auditChip = computed(() => {
  const audit = latestTaskDetail.value?.audit_status ?? null
  return audit ? auditStatusLabel(audit) : '尚未审核'
})

/** 三个阶段：只做「图例 + 当前阶段高亮」，百分比永远用服务端 progress。 */
const STAGES = ['排队中', '模型生成', '字幕 / BGM 合成'] as const

function stageOn(index: number): boolean {
  const current = progress.value.stageIndex
  // 终态（完成/失败）不再高亮任一阶段：把三个阶段全点亮会让人以为「都跑过了」
  if (current >= 4) {
    return false
  }
  return current === index + 1
}

let taskTimer: ReturnType<typeof setInterval> | null = null
function startTaskPolling(): void {
  stopTaskPolling()
  taskTimer = setInterval(() => {
    if (latestTask.value?.status === 'generating') {
      void tasksQuery.refetch()
      void taskDetailQuery.refetch()
    }
  }, 5000)
}
function stopTaskPolling(): void {
  if (taskTimer !== null) {
    clearInterval(taskTimer)
    taskTimer = null
  }
}

function refreshAll(): void {
  void contentItemsQuery.refetch()
  void tasksQuery.refetch()
  void taskDetailQuery.refetch()
  void pointsQuery.refetch()
  void refreshLiveQuote()
}

// ---------------------------------------------------------------------------
// 账单（AC-13，真实流水）
// ---------------------------------------------------------------------------

const billingOpen = ref(false)
const canOpenBilling = computed(() => canViewBalance.value && Boolean(tenantAccount.value))
const billingBlockReason = computed(() => {
  if (!canViewBalance.value) {
    return '账单需要 data_view_export 与 content_edit / plan_manage 能力'
  }
  if (!tenantAccount.value) {
    return '当前范围没有积分账户，无账单可查'
  }
  return null
})

const billingQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'generation', 'billing', tenantAccount.value?.points_account_id ?? '')),
  queryFn: ({ signal }) => listBillingRecords(tenantAccount.value?.points_account_id ?? '', 50, signal),
  enabled: computed(() => billingOpen.value && canOpenBilling.value),
})

const billingRecords = computed(() => billingQuery.data.value?.items ?? [])
const billingError = computed(() => asApiError(billingQuery.error.value))

function openBilling(): void {
  if (!canOpenBilling.value) {
    return
  }
  billingOpen.value = true
  void billingQuery.refetch()
}

// ---------------------------------------------------------------------------
// 其他按钮
// ---------------------------------------------------------------------------

const paramsRef = ref<HTMLElement | null>(null)
const contentSelectRef = ref<HTMLSelectElement | null>(null)

/** 原型 `adjustParam` 只把视线拉回参数区；这里也真的聚焦到第一个控件。 */
function adjustParams(): void {
  contentSelectRef.value?.focus()
  paramsRef.value?.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

/**
 * 进剪辑台必须带 `task_id`：编辑版本 / 时间轴都按任务寻址，没任务时跳过去只会
 * 落到「选一个任务」的空台子。这里直接禁用并说明原因，不让用户白跳一次。
 */
const editTaskId = computed(() => latestTask.value?.task_id ?? accepted.value?.task_id ?? '')

function goEdit(): void {
  if (!editTaskId.value) {
    return
  }
  void router.push({
    name: 'edit',
    query: {
      content_id: contentId.value || undefined,
      task_id: editTaskId.value,
    },
  })
}

function goProducts(): void {
  void router.push({ name: 'products' })
}

function goPlan(): void {
  void router.push({ name: 'plan' })
}

const quoteBlockReason = computed(() => {
  if (quoteFailure.value === 'policy_missing') {
    return '该动作暂未开放（定价未配置）'
  }
  if (quoteError.value) {
    return `报价失败：${quoteError.value.message}（${quoteError.value.code}）`
  }
  return null
})

onMounted(() => {
  void refreshLiveQuote()
  startTaskPolling()
})

onBeforeUnmount(() => {
  stopTaskPolling()
  quoteAbort?.abort()
  if (quoteTimer !== null) {
    clearTimeout(quoteTimer)
    quoteTimer = null
  }
})

onBeforeRouteLeave(() => {
  if (phase.value === 'unknown' || phase.value === 'reconciling' || phase.value === 'submitting') {
    return window.confirm('本次提交结果还没核对完，离开页面后可能重复提交。确定离开吗？')
  }
  return true
})
</script>

<template>
  <div class="sr-generate">
    <!-- 1. pageHead -->
    <header class="page-head">
      <div>
        <h1 class="page-title">内容生产引擎</h1>
        <div class="page-sub">基于确认脚本，一键生成短视频；支持纯 AI 生成与实拍混剪</div>
      </div>
      <div class="page-actions">
        <button type="button" class="btn-ghost" @click="goPlan">返回规划</button>
        <button
          type="button"
          class="btn-primary"
          :disabled="submitDisabled"
          :title="submitBlockReason ?? undefined"
          @click="onSubmitGeneration"
        >
          {{ quotePending ? '获取报价中…' : submitting ? '提交中…' : '提交生成任务' }}
        </button>
        <BatchDialog />
        <BriefPlanDialog />
        <StudioDialog />
      </div>
    </header>

    <States
      v-if="!session.authenticated"
      kind="permission"
      title="需要先登录"
      description="生成页读取的是服务端核验过的范围，登录后才会加载。"
    />

    <template v-else>
      <!-- 2. 前置条件提示条 -->
      <div v-if="!canPlan" class="hint">
        当前角色没有规划能力，读不到已确认的内容条目，因此不能生成。
      </div>
      <div v-else-if="contentItemsQuery.isPending.value" class="hint p">正在读取已确认的内容条目…</div>
      <div
        v-else-if="itemsError"
        class="hint hint--error"
      >
        读取内容条目失败：{{ itemsError.message }}
      </div>
      <div v-else-if="submitBlockReason && phase === 'idle' && !noConfirmedItems" class="hint">
        {{ submitBlockReason }}
      </div>

      <!-- 提交链路的真实反馈（202 只代表已受理，不代表成片） -->
      <div v-if="accepted" class="hint p" role="status" aria-live="polite">
        已受理：任务 <b>#{{ accepted.task_id }}</b> · 冻结 {{ accepted.cost_points }} 点 ·
        服务端状态「{{ acceptedStatusLabel }}」。
        202 只表示已排队，成片要等 run 走到终态。
      </div>
      <div v-else-if="reconciledTask" class="hint p">
        超时查单命中：任务 <b>#{{ reconciledTask.task_id }}</b> · 状态「{{ taskStatusLabel(reconciledTask.status) }}」。
      </div>
      <div
        v-if="submitError && !dialogOpen"
        class="hint hint--error"
      >
        上次提交未完成：{{ submitError.message }}
      </div>
      <div v-if="quoteBlockReason && !dialogOpen" class="hint hint--error">{{ quoteBlockReason }}</div>

      <!-- 3 / 4：两栏 -->
      <div class="grid-2">
        <!-- 左栏：生成配置 -->
        <section ref="paramsRef" class="panel">
          <div class="panel-head">
            <div>
              <h3>生成配置</h3>
              <div class="sub">参数将与成片保持一致</div>
            </div>
          </div>

          <div class="field">
            <label :for="'gen-content'">
              选择内容条目{{ scriptDriven ? '（提示词脚本）' : '（仅已确认）' }}
            </label>
            <select
              id="gen-content"
              ref="contentSelectRef"
              :value="contentId"
              :disabled="noConfirmedItems"
              @change="contentId = ($event.target as HTMLSelectElement).value"
            >
              <option v-if="noConfirmedItems" value="">暂无已确认条目</option>
              <option v-for="item in confirmedItems" :key="item.content_id" :value="item.content_id">
                {{ item.title ?? '未命名内容' }} · {{ item.schedule_date }}
              </option>
            </select>
            <p v-if="scriptDriven" class="field-note">
              提示词脚本首 40 字：{{ scriptText || '（空）' }} —— 提交仍必须绑定上面这条已确认条目
              （服务端要求同时提供内容条目与已确认脚本版本）。
            </p>
            <p v-else-if="selectedItem" class="field-note">
              已确认脚本版本：<code>{{ scriptRevisionId || '无' }}</code>
              <template v-if="selectedItem.requires_reconfirmation"> · 脚本已改动，需重新确认</template>
            </p>
            <!-- 一行小字指路，替代原来那条黄色提示条（用 button 而不是 RouterLink：
                 本页单测可无 `plan` 路由挂载，RouterLink 在 setup 阶段就会抛） -->
            <p v-if="noConfirmedItems" class="field-note" data-testid="gen-no-confirmed-note">
              还没有已确认的内容条目，选不出条目就无法提交。
              <button type="button" class="btn-ghost btn-sm" data-testid="gen-go-plan" @click="goPlan">
                去规划页确认
              </button>
            </p>
          </div>

          <!-- 参考素材：首页「+ 参考素材」选的那几张（`?asset_ids=a,b`）。
               没有这个参数（从 /plan、/viral 进来）就整块不渲染。 -->
          <div v-if="referenceAssetChips.length > 0" class="field" data-testid="gen-reference-assets">
            <label>参考素材（{{ referenceAssetChips.length }} 个，来自首页选择）</label>
            <div class="ref-chips" data-testid="gen-reference-chips">
              <span
                v-for="chip in referenceAssetChips"
                :key="chip.assetId"
                class="ref-chip"
                :data-asset-id="chip.assetId"
              >
                <span class="ref-chip__name" :title="chip.assetId">{{ chip.label }}</span>
                <button
                  type="button"
                  class="ref-chip__x"
                  :aria-label="`移除参考素材 ${chip.label}`"
                  :data-testid="`gen-reference-remove-${chip.assetId}`"
                  @click="removeReferenceAsset(chip.assetId)"
                >
                  ×
                </button>
              </span>
            </div>
            <p class="field-note">
              这些素材会随任务一起提交（<code>asset_refs</code> + <code>source_snapshot.asset_ids</code>），
              移除后不再提交；该操作只改本次输入，不动素材库。
            </p>
            <p v-if="!libraryId" class="field-note">当前范围没有选定素材库，只能显示 id 前 8 位。</p>
            <p v-else-if="referenceAssetsError" class="field-note">
              素材名称读取失败：{{ referenceAssetsError.message }}
              <span :title="referenceAssetsError.code">（{{ errorCodeLabel(referenceAssetsError.code) }}）</span>
            </p>
            <p v-else-if="referenceAssetsQuery.isPending.value" class="field-note">素材名称加载中…</p>
          </div>

          <div class="field">
            <label>生成模式</label>
            <div class="mini-seg">
              <button
                v-for="option in GENERATION_MODE_OPTIONS"
                :key="option.value"
                type="button"
                :class="{ active: mode === option.value }"
                :aria-pressed="mode === option.value"
                @click="mode = option.value"
              >
                {{ option.label }}
              </button>
            </div>
            <p class="field-note">{{ modeHint }}</p>
          </div>

          <!-- mix 才出现的素材提示条（原型 :1504 的 src-list） -->
          <div v-if="mode === 'mix'" class="hint p">
            已自动匹配品牌素材库片段，混剪成片可追溯来源：
            <div v-if="!libraryId" class="src-list">
              <span class="small muted">当前范围没有选定素材库，无法匹配片段。</span>
            </div>
            <div v-else-if="mixAssetsQuery.isPending.value" class="src-list">
              <span class="small muted">匹配中…</span>
            </div>
            <div v-else-if="mixAssetsError" class="src-list">
              <span
                class="small muted"
              >
                素材匹配失败：{{ mixAssetsError.message }}
              </span>
            </div>
            <div v-else-if="mixAssets.length === 0" class="src-list">
              <span class="small muted">素材库里暂无图片 / 视频片段，混剪将没有实拍素材可用。</span>
            </div>
            <div v-else class="src-list">
              <button v-for="asset in mixAssets" :key="asset.asset_id" type="button" class="src" @click="goAssets">
                {{ assetChipLabel(asset) }}
              </button>
            </div>
          </div>

          <div class="field">
            <label>画幅</label>
            <div class="chips">
              <button
                v-for="option in RATIO_OPTIONS"
                :key="option"
                type="button"
                class="chip-btn"
                :class="{ active: ratio === option }"
                :aria-pressed="ratio === option"
                @click="ratio = option"
              >
                {{ option }}
              </button>
            </div>
          </div>

          <div class="form-grid">
            <div class="field">
              <label for="gen-voice">配音音色</label>
              <select id="gen-voice" v-model="voice">
                <option v-for="option in VOICE_OPTIONS" :key="option" :value="option">{{ option }}</option>
              </select>
            </div>
            <div class="field">
              <label for="gen-bgm">背景音乐</label>
              <select id="gen-bgm" v-model="bgm">
                <option v-for="option in BGM_OPTIONS" :key="option" :value="option">{{ option }}</option>
              </select>
            </div>
            <div class="field">
              <label for="gen-duration">目标时长</label>
              <select id="gen-duration" :value="String(duration)" @change="duration = Number(($event.target as HTMLSelectElement).value)">
                <option v-for="option in DURATION_OPTIONS" :key="option.value" :value="String(option.value)">
                  {{ option.label }}
                </option>
              </select>
            </div>
            <div class="field">
              <label for="gen-material">素材偏好</label>
              <select id="gen-material" v-model="materialPreference">
                <option v-for="option in MATERIAL_PREFERENCE_OPTIONS" :key="option.value" :value="option.value">
                  {{ option.label }}
                </option>
              </select>
            </div>
          </div>
          <p class="field-note">
            音色 / 音乐以中文标识提交：服务端按自由文本记录，具体音色映射由执行器决定，页面不编造供应商音色编号。
          </p>

          <div class="divider" />
          <div class="row">
            <span class="chip p" :title="liveQuote ? `定价版本 ${liveQuote.pricing_policy_id}` : undefined">
              {{ costText }}
            </span>
            <span class="chip g">内容审核已接入</span>
            <span class="chip p">AI 生成内容标识</span>
            <span class="small muted">{{ balanceText }} · 失败不扣点</span>
          </div>

          <div class="row actions">
            <button
              type="button"
              class="btn-primary"
              :disabled="submitDisabled"
              :title="submitBlockReason ?? undefined"
              @click="onSubmitGeneration"
            >
              {{ quotePending ? '获取报价中…' : submitting ? '提交中…' : '提交生成任务' }}
            </button>
            <button
              type="button"
              class="btn-ghost"
              :disabled="!canOpenBilling"
              :title="billingBlockReason ?? undefined"
              @click="openBilling"
            >
              查看账单
            </button>
          </div>
        </section>

        <!-- 右栏：成片预览 -->
        <section class="panel">
          <div class="panel-head">
            <div>
              <h3>成片预览</h3>
              <div class="sub">生成完成后可预览、调整参数或进入剪辑台</div>
            </div>
            <span class="chip" :class="statusChip.tone">{{ statusChip.label }}</span>
          </div>

          <!-- 没有真实产物就不画假视频：空态说明 + 真实状态 -->
          <div class="video-preview">
            <div v-if="!readyArtifact" class="vp-empty">
              <p class="vp-empty__title">尚未生成成片</p>
              <p class="small muted">
                这里只展示真实产物；没有产物时不会播放演示视频。
                <template v-if="latestTask">
                  最近任务 #{{ latestTask.task_id }} · {{ taskStatusLabel(latestTask.status) }}
                  <template v-if="activeErrorCode"> · 错误码 {{ activeErrorCode }}</template>
                </template>
                <template v-else>当前还没有生成任务。</template>
              </p>
            </div>
            <div v-else class="vp-ready">
              <p class="vp-empty__title">成片已就绪</p>
              <p class="small muted">
                产物已登记：<code>{{ readyArtifact?.artifact_id }}</code>。播放与下载由成品页提供
                （不在页面里拼私有永久 URL，这是观测层与产物层的分工）。
              </p>
              <button type="button" class="btn-ghost btn-sm" @click="goProducts">到成品页查看</button>
            </div>
          </div>

          <div class="row">
            <span class="chip p">{{ readyArtifact ? 'AI 生成 · 已标识' : 'AI 生成 · 待产物' }}</span>
            <span class="chip" :class="auditChip === '审核通过' ? 'g' : ''">{{ auditChip }}</span>
          </div>

          <div
            class="progress"
            role="progressbar"
            :aria-valuenow="progress.percent"
            aria-valuemin="0"
            aria-valuemax="100"
            :aria-label="`生成进度：${progress.label}`"
          >
            <div class="progress-track">
              <div class="progress-fill" :style="{ width: `${progress.percent}%` }" />
            </div>
            <div class="progress-meta">
              <span>{{ progress.label }}</span>
              <span>{{ progress.percent }}%</span>
            </div>
            <div class="stages">
              <span v-for="(stage, index) in STAGES" :key="stage" class="stage" :class="{ on: stageOn(index) }">
                {{ stage }}
              </span>
            </div>
            <p class="small muted">
              进度来自服务端
              <template v-if="accepted">（轮询 <code>{{ accepted.status_url }}</code>）</template>
              <template v-else-if="latestTask">（任务行 progress）</template>
              ：只显示真实值，不按时间估算。
              <template v-if="activeStage"> 当前阶段：{{ activeStage }}。</template>
            </p>
            <p v-if="runError" class="small muted">轮询暂不可用：{{ runError }}（不代表任务失败）</p>
            <p v-if="runSnapshot?.terminal" class="small muted">
              run 已到终态：{{ runStatusLabel(runSnapshot.status) }}
              <template v-if="activeErrorCode"> · 错误码 {{ activeErrorCode }}</template>
            </p>
          </div>

          <div class="row actions">
            <button
              type="button"
              class="btn-ghost btn-sm"
              :disabled="submitDisabled"
              :title="submitBlockReason ?? undefined"
              @click="onSubmitGeneration"
            >
              重新生成
            </button>
            <button type="button" class="btn-ghost btn-sm" @click="adjustParams">调整参数</button>
            <button
              type="button"
              class="btn-primary btn-sm"
              data-testid="gen-go-edit"
              :disabled="!canEdit || !editTaskId"
              :title="editTaskId ? undefined : '还没有生成任务：剪辑台绑定在任务上，先提交一次生成'"
              @click="goEdit"
            >
              进入剪辑台
            </button>
          </div>
        </section>
      </div>

      <!-- 5. 任务队列 -->
      <section class="panel mt">
        <div class="panel-head">
          <div>
            <h3>任务队列</h3>
            <div class="sub">长任务可离开页面后台完成并通知；超时自动重试 1 次</div>
          </div>
          <button type="button" class="btn-ghost btn-sm" :disabled="tasksQuery.isFetching.value" @click="refreshAll">
            {{ tasksQuery.isFetching.value ? '刷新中…' : '刷新' }}
          </button>
        </div>

        <States v-if="tasksQuery.isPending.value" kind="loading" />
        <States
          v-else-if="tasksError"
          kind="error"
          :title="tasksError.message"
          :trace-id="tasksError.traceId"
          retryable
          @retry="tasksQuery.refetch()"
        />
        <p v-else-if="tasks.length === 0" class="small muted">还没有生成任务。</p>

        <table v-else>
          <thead>
            <tr>
              <th>任务</th>
              <th>模式</th>
              <th>画幅</th>
              <th>状态</th>
              <th>消耗</th>
              <th>时间</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="task in tasks" :key="task.task_id">
              <td>
                <span class="tname">{{ taskTitle(task) }}</span>
                <span class="tmeta">#{{ task.task_id }}</span>
              </td>
              <td>{{ apiModeLabel(task.mode) }}</td>
              <td>{{ task.ratio }}</td>
              <td>
                <span class="chip" :class="task.status === 'ready' ? 'g' : task.status === 'failed' ? 'y' : ''">
                  {{ taskStatusLabel(task.status) }}
                </span>
                <span
                  v-if="task.error_code"
                  class="tmeta"
                >失败原因 {{ errorCodeLabel(task.error_code) }}</span>
              </td>
              <td>{{ task.cost_points }} 点</td>
              <td>{{ formatTaskTime(task.created_at) }}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <!-- 6. 配套文案（原型 `renderCopySection`，`SparkRise(2).html:1471-1474`）：
           文案取自选定条目的**已确认脚本修订**（`PL-07` 只读），不是演示数据 -->
      <section class="panel mt" data-testid="gen-copy-section">
        <div class="panel-head">
          <div>
            <h3>配套文案</h3>
            <div class="sub">与成片匹配的多平台标题 / 简介</div>
          </div>
        </div>

        <!-- 没有已确认版本时查询是「关掉的」，vue-query v5 里被 enabled 关掉的查询
             `isPending` 恒为 true —— 不加这个判断会永远停在「加载中」 -->
        <States v-if="Boolean(scriptRevisionId) && scriptRevisionQuery.isPending.value" kind="loading" />
        <States
          v-else-if="scriptRevisionError"
          kind="error"
          :title="scriptRevisionError.message"
          :trace-id="scriptRevisionError.traceId"
          retryable
          @retry="scriptRevisionQuery.refetch()"
        />
        <p v-else-if="!scriptRevision" class="small muted">
          这条内容还没有已确认的脚本修订：先在规划工作台确认脚本，这里会显示与成片匹配的多平台标题 / 简介。
        </p>
        <div v-else class="structure">
          <div class="struct-item">
            <b>{{ scriptRevision.title || '未命名脚本' }}</b>
            <p>{{ scriptRevision.script }}</p>
            <p class="small muted">
              脚本版本 v{{ scriptRevision.version_no }}
              <template v-if="scriptRevision.cover_suggestion"> · 封面建议：{{ scriptRevision.cover_suggestion }}</template>
            </p>
          </div>
        </div>
      </section>
    </template>

    <!-- 报价确认（AC-12 → PR-01 之间不可省的一步） -->
    <QuoteConfirmDialog
      :open="dialogOpen"
      :quote="quote"
      :summary="dialogSummary"
      :phase="phase"
      :failure="submitFailure"
      :error-message="submitError?.message ?? null"
      :error-code="submitError?.code ?? null"
      :trace-id="submitError?.traceId || null"
      :reconciled-task="reconciledTask"
      :can-retry="canRetry"
      :can-close="canClose"
      @close="onDialogClose"
      @confirm="submit"
      @retry="retry"
      @recheck="recheck"
    />

    <!-- 账单：真实流水（AC-13），不是演示数字。
         用自绘遮罩而不是共享 <Dialog>（原生 <dialog>）：本页的账单只是只读列表，
         不需要原生 modal 的焦点陷阱，且 jsdom 里 HTMLDialogElement 不完整。 -->
    <div v-if="billingOpen" class="modal-mask" @click.self="billingOpen = false">
      <div class="modal" role="dialog" aria-modal="true" aria-labelledby="gen-billing-title">
        <header class="modal-head">
          <h2 id="gen-billing-title">点数账单</h2>
          <button type="button" class="modal-close" aria-label="关闭账单" @click="billingOpen = false">×</button>
        </header>
        <div class="billing">
          <p class="small muted">
            {{ tenantAccount ? `${pointsScopeLabel(tenantAccount.scope_kind)}账户 ${tenantAccount.scope_key}` : '' }}
            · 可用 {{ tenantAccount?.available_points ?? 0 }} 点 · 冻结 {{ tenantAccount?.reserved_points ?? 0 }} 点
          </p>
          <States v-if="billingQuery.isPending.value" kind="loading" />
          <States
            v-else-if="billingError"
            kind="error"
            :title="billingError.message"
            :trace-id="billingError.traceId"
            retryable
            @retry="billingQuery.refetch()"
          />
          <p v-else-if="billingRecords.length === 0" class="small muted">还没有流水记录。</p>
          <table v-else>
            <thead>
              <tr>
                <th>时间</th>
                <th>类型</th>
                <th>变动</th>
                <th>余额</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="record in billingRecords" :key="record.bill_id">
                <td>{{ formatTaskTime(record.created_at) }}</td>
                <td>{{ billingOperationLabel(record.operation) }}</td>
                <td>{{ record.change_points > 0 ? `+${record.change_points}` : record.change_points }}</td>
                <td>{{ record.balance_after }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <footer class="modal-foot">
          <button type="button" class="btn-ghost btn-sm" @click="billingOpen = false">关闭</button>
        </footer>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 页面级样式全部走 components.css 的 .sr-generate 作用域；这里不留任何全局覆盖 */
</style>
