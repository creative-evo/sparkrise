<script setup lang="ts">
/**
 * P-008 规划页 —— 按原型 `docs/materials/SparkRise(2).html:1477-1508`（覆盖后的
 * `renderPlan`）整页重做。
 *
 * ## 八个区块，顺序与文案都照原型
 *
 * 1. pageHead：标题 / 副题 / 三个按钮（导出、生成内容日历、生成提示词脚本）
 * 2. 提示条 `.hint.p`：品牌 · 项目 · 营销周期 · 规划是否已确认
 * 3. 左栏「营销目标」：提取栏 → 产品素材 chips → 7 个必填字段 → 3/6 视图
 *    → 价格优惠 → 平台偏好 → 输出说明
 * 4. 右栏「提示词脚本（可编辑）」：可编辑 textarea + 重新生成 / 生成视频和文案
 * 5. 内容日历：7 列「第 N 天」，卡片可拖拽换天
 * 6. 日历底部操作行：新增条目 / 批量导出 / 确认规划并进入生产
 * 7. `grid-2` 只包 3/4，日历独立成 `.panel.mt`（原型末尾多一个 `</div>`，不照抄）
 * 8. 脚本编辑入口：点日历卡片打开右侧抽屉（排期 + 修订 + 确认），
 *    这是上一轮重做时丢掉的入口，本轮恢复
 *
 * ## 三件必须说清楚的事
 *
 * ### 一、哪些按钮真调接口，哪些 disabled 并写明原因
 *
 * | 动作 | 真实接口 | 现状 |
 * | --- | --- | --- |
 * | 保存营销目标 | `PATCH /plan/plans`（If-Match） | 可用 |
 * | 生成内容日历 | `POST /plan/plans/{id}/generation-requests`（202） | 可用 |
 * | 新增条目 / 拖拽换天 | `POST /plan/content-items`、`PATCH /plan/content-items/{id}` | 可用 |
 * | 新增脚本修订 / 确认 | `POST .../script-revisions`、`POST .../confirmations` | 可用 |
 * | 导出 Word / Excel、批量导出 | `POST /plan/plans/{id}/export-requests`（202）→ `GET .../export-requests/{record_id}`（PL-11） | 可用：执行器已登记，提交后轮询产物，`completed` 且带下载地址才显示「导出完成」 |
 * | 商品链接提取 | 无 | **disabled**：asset 域没有 extract 路由 |
 *
 * 导出这条链路上**不做任何假装成功的处理**：202 只说「已受理」，
 * 不显示假文件名；下载按钮只在 `PL-11` 返回 `completed` 且带 `download_url`
 * 时出现。批量导出与单个导出走同一个接口（后端没有独立批量接口），
 * 页面上如实写明「一次导出一个格式」。
 *
 * ### 二、提示词脚本是本地合成的，不是模型输出
 *
 * 后端没有「按计划生成提示词」的接口（`plan/api/routes/` 只有 generation /
 * export 两类写动作），所以「生成提示词脚本」不发请求，按表单里**真实的值**
 * 拼一段文本进 textarea，并就地说明「由页面模板合成，未调用模型」。
 * 它保存到 `plan.custom_fields.prompt_script`（真 PATCH），刷新能读回来。
 *
 * ### 三、原型的 `saveScript` 缺陷不复刻
 *
 * 原型改一条脚本会把**所有**日历条目重置为草稿。这里「保存为新修订」
 * 只写这一条内容项（`POST /content-items/{id}/script-revisions`），别的条目
 * 的 `revision` / 确认状态一个字节都不动；抽屉里也把影响范围写明了。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink, onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api } from '@/app/providers/http'
import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import { CAPABILITY } from '@/shared/api/types'
import type {
  AssetView,
  BrandView,
  BusinessNodeView,
  ContentItemView,
  Page,
  PlanView,
  Revision,
  RunSnapshot,
} from '@/shared/api/types'
import ScriptEditor from '@/features/edit-script/ScriptEditor.vue'
import {
  createContentItem,
  createPlan,
  getContentItem,
  getPlanExport,
  getPlanRun,
  getScriptRevision,
  listContentItems,
  listPlans,
  confirmScript,
  requestPlanExport,
  requestPlanGeneration,
  updateContentItem,
  updatePlan,
} from '@/features/plan-calendar/api'
import type { PlanExportRequest, PlanRunAccepted } from '@/features/plan-calendar/api'
import {
  CONTENT_TYPE_OPTIONS,
  PLATFORM_OPTIONS,
  PRODUCT_STAGE_OPTIONS,
  assetDisplayName,
  contentTypeLabel,
  itemStatusLabel,
  platformLabel,
  platformsLabel,
  productStageLabel,
  runIsTerminal,
  runStatusLabel,
} from '@/features/plan-calendar/labels'
import { errorCodeLabel } from '@/shared/lib/errorLabels'
import {
  checkBannedWords,
  collectPlanCheckText,
  complianceBlockReason,
  hitCount,
} from '@/features/plan-calendar/compliance'
import {
  COMPLIANCE_POLL_TIMEOUT_SECONDS,
  COMPLIANCE_TEXT_MAX,
  getComplianceTask,
  submitComplianceCheck,
} from '@/features/plan-calendar/complianceClient'
import type {
  ComplianceOutcome,
  ComplianceViolation,
  SafetyReviewView,
} from '@/features/plan-calendar/complianceClient'
import {
  composePromptScript,
  dayAtOffset,
  missingFieldsMessage,
  missingRequiredFields,
  resolveCycle,
} from '@/features/plan-calendar/prompt'
import Button from '@/shared/ui/Button/Button.vue'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'
import States from '@/shared/ui/States/States.vue'

const session = useSessionStore()
const context = useContextStore()
const queryClient = useQueryClient()
const router = useRouter()
/**
 * 首页「快速开始」把 6 个输入值放在 query 里带过来（`?from=home&stage=…`）。
 *
 * 单测里页面可以**不带 router** 挂载（`fe03d-plan-rebuild.spec.ts` 就是这样），
 * 那时 `useRoute()` 返回 `undefined`——所以这里显式允许 undefined，所有读取
 * 都走可选链，不因为「没有路由」把整个页面炸掉。
 */
const route = useRoute() as unknown as { query?: Record<string, unknown> } | undefined


const canManage = computed(() => session.hasCapability(CAPABILITY.PLAN_MANAGE))
const canEditContent = computed(() => session.hasCapability(CAPABILITY.CONTENT_EDIT))
const canExport = computed(() => session.hasCapability(CAPABILITY.DATA_VIEW_EXPORT))
const libraryId = computed(() => session.libraryId)

/** 读接口一律要 plan_manage；写计划字段也是。 */
const manageReason = computed(() =>
  canManage.value ? undefined : '当前角色没有计划管理能力',
)
const contentReason = computed(() =>
  canEditContent.value ? undefined : '当前角色没有内容编辑能力',
)

function asError(value: unknown): ApiError | null {
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
}

// ---------------------------------------------------------------------------
// 计划
// ---------------------------------------------------------------------------

const plansQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'plan', 'plans')),
  queryFn: ({ signal }) => listPlans(signal),
  enabled: computed(() => session.authenticated && canManage.value),
})

const plans = computed<PlanView[]>(() => plansQuery.data.value ?? [])
const planId = ref<string | null>(null)

watch(
  plans,
  (list) => {
    // 「自动选第一条」只在没有选择时做一次；用户切到别的计划后不该被拉回
    if (planId.value === null && list.length > 0) {
      planId.value = list[0]?.plan_id ?? null
    }
    if (planId.value !== null && !list.some((item) => item.plan_id === planId.value)) {
      planId.value = list[0]?.plan_id ?? null
    }
  },
  { immediate: true },
)

const plan = computed<PlanView | null>(
  () => plans.value.find((item) => item.plan_id === planId.value) ?? null,
)

const plansError = computed(() => asError(plansQuery.error.value))

// ---------------------------------------------------------------------------
// 品牌 / 项目名（业务节点树）——拿不到就显示真实空态
// ---------------------------------------------------------------------------

/**
 * 列表页大小的字面量上限，与后端 `le` 对齐（不是自己发明的取值）。
 *
 * - `GET /asset/assets`：`assets.py: list_assets` 的 `limit` 上界 `le=200`
 * - `GET /asset/business-nodes`：`hierarchy.py: list_business_nodes` 同为 `le=200`
 *
 * 写成常量而不是内联字面量，是因为 `tests/unit/fe-limit-bounds.spec.ts`
 * 扫的是字面量：把 200 散在调用点上，一旦有人调大就没人复核端点上限。
 */
const LIST_LIMIT = 200

const nodesQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'plan', 'business-nodes', libraryId.value)),
  queryFn: ({ signal }) =>
    api.get<Page<BusinessNodeView>>('/api/v1/asset/business-nodes', {
      query: { library_id: libraryId.value, limit: LIST_LIMIT },
      signal,
    }),
  enabled: computed(() => session.authenticated && Boolean(libraryId.value) && canManage.value),
})

const nodes = computed<BusinessNodeView[]>(() => nodesQuery.data.value?.items ?? [])

/** 品牌节点 = 档案例表里有 brand 行的那张（`profile_kind`，不是按类型码猜）。 */
const brandNode = computed<BusinessNodeView | null>(
  () => nodes.value.find((item) => item.profile_kind === 'brand' && item.display_name) ?? null,
)

const brandName = computed<string | null>(() => brandNode.value?.display_name ?? null)


/** 项目节点 = 非库根的节点。没有就空着，不编一个「默认项目」。 */
const projectName = computed<string | null>(() => {
  const node = nodes.value.find(
    (item) => item.node_type_code !== 'library_root' && Boolean(item.display_name),
  )
  return node?.display_name ?? null
})

// ---------------------------------------------------------------------------
// 品牌档案（禁用词的唯一来源 —— 规划环节的「本地前置提示」）
// ---------------------------------------------------------------------------

/**
 * 品牌档案列表。
 *
 * 契约是 `GET /api/v1/asset/brands`（`asset/api/routes/brands.py:158`，
 * 前缀 `/api/v1/asset`）。`/api/v1/ai/brands` 只注册了 **POST**（upsert），
 * 拿列表必须走 asset 前缀——按实际注册的路径写，不按记忆里的路径写。
 */
const brandsQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'asset', 'brands', 'plan', libraryId.value)),
  queryFn: ({ signal }) =>
    api.get<Page<BrandView>>('/api/v1/asset/brands', {
      query: { library_id: libraryId.value, limit: 50 },
      signal,
    }),
  enabled: computed(() => session.authenticated && Boolean(libraryId.value) && canManage.value),
})

const brandProfiles = computed<BrandView[]>(() => brandsQuery.data.value?.items ?? [])
const brandsError = computed(() => asError(brandsQuery.error.value))


// ---------------------------------------------------------------------------
// 素材（产品素材 chips 的真实来源）
// ---------------------------------------------------------------------------

const assetsQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'plan', 'assets', libraryId.value)),
  queryFn: ({ signal }) =>
    api.get<Page<AssetView>>('/api/v1/asset/assets', {
      query: { library_id: libraryId.value, limit: LIST_LIMIT },
      signal,
    }),
  enabled: computed(() => session.authenticated && Boolean(libraryId.value) && canManage.value),
})

const assets = computed<AssetView[]>(() => assetsQuery.data.value?.items ?? [])

function assetChipLabel(asset: AssetView): string {
  return assetDisplayName(asset)
}

/**
 * 卡片上的平台行。
 *
 * `content_item` **没有**平台字段（`ContentItemView` 里没有 platform），
 * 平台是**计划级**偏好（`plan.platforms`）。所以这里显示计划平台并把来源
 * 写进 `title`，不假装每条内容各有平台。
 */
const planPlatformsLabel = computed(() => platformsLabel(plan.value?.platforms ?? []))

// ---------------------------------------------------------------------------
// 营销周期（第 N 天 ↔ 具体日期）
// ---------------------------------------------------------------------------

const cycle = computed(() =>
  resolveCycle(plan.value?.period_start ?? null, plan.value?.period_end ?? null, plan.value?.plan_period ?? null),
)

const cycleTotalDays = computed(() => cycle.value?.totalDays ?? 0)

/** 7 列窗口所在的周序号（0 起）。原型只画第 1~7 天，这里允许翻到后面的周。 */
const weekIndex = ref(0)

const totalWeeks = computed(() => (cycleTotalDays.value === 0 ? 0 : Math.ceil(cycleTotalDays.value / 7)))

interface DaySlot {
  /** 周期内第几天（1 起，与原型「第 N 天」一致） */
  no: number
  /** `YYYY-MM-DD`；周期未设置时为 null */
  date: string | null
}

const weekDays = computed<DaySlot[]>(() => {
  const current = cycle.value
  if (!current) {
    return []
  }
  const startOffset = weekIndex.value * 7
  return Array.from({ length: 7 }, (_, index) => {
    const offset = startOffset + index
    return { no: offset + 1, date: dayAtOffset(current, offset) }
  }).filter((slot) => slot.date !== null)
})

watch(cycleTotalDays, () => {
  // 换计划后周期可能短于当前周，退回到第一周，避免停在空白周
  weekIndex.value = 0
})

// ---------------------------------------------------------------------------
// 日历条目（整个周期一次拿全：卡片计数与「共 N 条」都要用它）
// ---------------------------------------------------------------------------

const itemsRange = computed(() => {
  const current = cycle.value
  if (current) {
    return { from: current.start, to: current.end }
  }
  // 周期拿不到时退化成「今天起 7 天」，只用于展示，不假装有周期
  const today = new Date()
  const pad = (n: number): string => String(n).padStart(2, '0')
  const toKey = (date: Date): string =>
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
  const tail = new Date(today.getFullYear(), today.getMonth(), today.getDate() + 6)
  return { from: toKey(today), to: toKey(tail) }
})

const itemsQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(
      context.scopeKey,
      'plan',
      'items',
      planId.value ?? 'none',
      itemsRange.value.from,
      itemsRange.value.to,
    ),
  ),
  queryFn: ({ signal }) =>
    listContentItems(
      { planId: planId.value as string, from: itemsRange.value.from, to: itemsRange.value.to },
      signal,
    ),
  enabled: computed(() => session.authenticated && Boolean(planId.value) && canManage.value),
})

const items = computed<ContentItemView[]>(() => itemsQuery.data.value ?? [])
const itemsError = computed(() => asError(itemsQuery.error.value))

function itemsOfDay(date: string | null): ContentItemView[] {
  if (!date) {
    return []
  }
  return items.value.filter((item) => item.schedule_date === date)
}

/**
 * 打开页面时落在「有内容的那一周」。
 *
 * 原型只画第 1~7 天，但真实计划的条目可能排在第 3 周——用户一进来看到 7 个
 * 空格子会以为「没排内容」。所以**首次**拿到条目后，如果第 1 周是空的、
 * 而别处有条目，就把窗口挪到最早一条所在周。只自动挪一次：用户之后自己
 * 翻页 / 新增 / 拖拽都不再被拉走。
 */
const autoAnchored = ref(false)

watch(
  () => [plan.value?.plan_id, items.value.length] as const,
  () => {
    if (autoAnchored.value || !plan.value || items.value.length === 0 || !cycle.value) {
      return
    }
    autoAnchored.value = true
    const firstDate = [...items.value].map((item) => item.schedule_date).sort()[0]
    if (!firstDate) {
      return
    }
    const offset = Math.floor(
      (Date.parse(`${firstDate}T00:00:00`) - Date.parse(`${cycle.value.start}T00:00:00`)) / 86_400_000,
    )
    if (Number.isFinite(offset) && offset >= 7) {
      weekIndex.value = Math.floor(offset / 7)
    }
  },
  { immediate: true },
)

watch(
  () => plan.value?.plan_id,
  () => {
    autoAnchored.value = false
  },
)

/** 卡片配色靠它：确认过（且未被改过）的条目才算「已完成」。 */
function isItemConfirmed(item: ContentItemView): boolean {
  return (
    item.current_script_revision_id !== null &&
    item.confirmed_script_revision_id === item.current_script_revision_id
  )
}

const confirmedCount = computed(() => items.value.filter(isItemConfirmed).length)

/** 「规划已确认」= 有条目、且每条都已确认当前版本（后端无计划级确认接口）。 */
const planConfirmed = computed(
  () => items.value.length > 0 && confirmedCount.value === items.value.length,
)

// ---------------------------------------------------------------------------
// 营销目标表单
// ---------------------------------------------------------------------------

const VIEW_OPTIONS = ['3', '6'] as const
type ViewCount = (typeof VIEW_OPTIONS)[number]

const form = reactive({
  stage: '',
  audience: '',
  scene: '',
  sceneCustom: '',
  selling: '',
  style: '',
  days: '',
  price: '',
  views: '3' as ViewCount,
  platforms: [] as string[],
  assetIds: [] as string[],
})

const promptScript = ref('')
/** 配套文案（与成片匹配的多平台标题/简介；本地按营销目标合成，随 prompt_script 一起存在 custom_fields）。 */
interface ScriptCopyCard {
  plat: string
  title: string
  body: string
}
const scriptCopy = ref<ScriptCopyCard[]>([])

/** 商品链接输入框（仅本页草稿：暂无提取能力，不落库、不提交） */
const extractLink = ref('')

// ---------------------------------------------------------------------------
// 品牌禁用词：本地前置提示（不是合规检查，见 `compliance.ts` 文件头）
// ---------------------------------------------------------------------------

/**
 * 当前计划关联的品牌档案。
 *
 * 计划 DTO 没有 `brand_id`，页面已有的「品牌」上下文来自业务树节点
 * （`brandNode`）。而 `brand_id` 按 DDL 原文「就是品牌语义节点的 node_id」，
 * 所以先用 `node_id → brand_id` 精确对上；对不上再退回按名字匹配
 * `logo_rules.name`。两条都不中就明确说「未找到」，**不猜一个品牌**。
 */
const currentBrandProfile = computed<BrandView | null>(() => {
  const list = brandProfiles.value
  if (list.length === 0) {
    return null
  }
  const nodeId = brandNode.value?.node_id
  if (nodeId) {
    const byId = list.find((item) => item.brand_id === nodeId)
    if (byId) {
      return byId
    }
  }
  const name = brandName.value
  if (!name) {
    return null
  }
  return (
    list.find((item) => {
      const declared = item.logo_rules?.name
      return typeof declared === 'string' && declared.trim() === name
    }) ?? null
  )
})

/** `?brand=` 要用真实的 `brand_id`；没有档案时不带参数，避免给一个假 id。 */
const brandArchiveLink = computed(() => ({
  name: 'brands',
  query: currentBrandProfile.value ? { brand: currentBrandProfile.value.brand_id } : {},
}))

const compliance = computed(() =>
  checkBannedWords(collectPlanCheckText({
    selling: form.selling,
    style: form.style,
    scene: form.scene,
    sceneCustom: form.sceneCustom,
    audience: form.audience,
    promptScript: promptScript.value,
  }), {
    zh: currentBrandProfile.value?.banned_words_zh ?? [],
    en: currentBrandProfile.value?.banned_words_en ?? [],
  }),
)

const complianceHits = computed(() => hitCount(compliance.value))

/**
 * 禁用词提示可不可用。
 *
 * 三种状态都要如实说：查不到档案 → 提示不可用（不是「没有违规」）；
 * 查询失败 → 显示错误码人话；加载中 → 明说在加载。
 */
const complianceAvailability = computed<'loading' | 'ready' | 'unavailable' | 'error'>(() => {
  if (brandsQuery.isPending.value) {
    return 'loading'
  }
  if (brandsError.value) {
    return 'error'
  }
  return currentBrandProfile.value ? 'ready' : 'unavailable'
})

/** 空态里「去品牌档案」的跳转（见模板注释：不用 RouterLink 的原因）。 */
function openBrandArchive(): void {
  const target = router as unknown as
    | { push: (to: { name: string; query: Record<string, string> }) => Promise<unknown> }
    | undefined
  if (!target || typeof target.push !== 'function') {
    return
  }
  const brandId = currentBrandProfile.value?.brand_id
  void target.push({ name: 'brands', query: brandId ? { brand: brandId } : {} })
}

/** 「返回修改」：滚到表单并聚焦卖点输入框（第一个可编辑的目标字段）。 */
function focusViolationField(): void {
  const element =
    document.getElementById('plan-selling') ??
    document.querySelector<HTMLElement>('.sr-plan .form-grid input')
  if (!element) {
    return
  }
  if (typeof element.scrollIntoView === 'function') {
    element.scrollIntoView({ block: 'center', behavior: 'smooth' })
  }
  element.focus?.()
}

// ---------------------------------------------------------------------------
// 首页「快速开始」带入的 6 个输入值（只消费一次，不自动提交）
// ---------------------------------------------------------------------------

function readQueryString(key: string): string {
  const raw = route?.query?.[key]
  const value = Array.isArray(raw) ? raw[0] : raw
  return typeof value === 'string' ? value.trim() : ''
}

/** 已消费标记：刷新 / 回退 / 轮询都不能二次覆盖用户改过的值。 */
const homePrefillConsumed = ref(false)

/**
 * 从 `?from=home&…` 预填表单草稿。
 *
 * **只填草稿，不建计划、不提交、不生成**：用户看过一遍再自己点保存。
 * 「产品阶段」在已有计划上是只读的（后端 PATCH 白名单不含 `product_stage`），
 * 所以只在计划本身没有阶段时才填，免得界面显示一个存不进去的值。
 */
function applyHomePrefill(): void {
  const from = readQueryString('from')
  if (from !== 'home') {
    homePrefillConsumed.value = true
    return
  }
  const incoming: Record<string, string> = {
    stage: readQueryString('stage'),
    audience: readQueryString('audience'),
    scene: readQueryString('scene'),
    selling: readQueryString('selling'),
    style: readQueryString('style'),
    days: readQueryString('days'),
  }
  const planStage = plan.value?.product_stage ?? ''
  const applied: string[] = []
  for (const [key, value] of Object.entries(incoming)) {
    if (value === '') {
      continue
    }
    if (key === 'stage') {
      if (planStage !== '') {
        continue
      }
      form.stage = value
      applied.push(key)
      continue
    }
    // `form` 的 6 个字段都是可编辑草稿，键名与 query 键一致
    ;(form as unknown as Record<string, string>)[key] = value
    applied.push(key)
  }
  if (applied.length > 0) {
    formNotice.value =
      '已带入首页填写的内容；确认后保存到计划' +
      (incoming.stage !== '' && planStage !== '' ? '（产品阶段由已有计划决定，未覆盖）' : '')
  }
  void cleanHomeQuery()
}

/** 预填完就把 `from` 等 query 去掉，避免刷新后重复带入 / 留下脏 URL。 */
async function cleanHomeQuery(): Promise<void> {
  const target = router as unknown as
    | { replace: (to: { name: string; query: Record<string, never> }) => Promise<unknown> }
    | undefined
  if (!target || typeof target.replace !== 'function') {
    return
  }
  try {
    await target.replace({ name: 'plan', query: {} })
  } catch {
    // 路由没就绪（单测无 router）时不用处理：query 留着也不影响功能
  }
}

/**
 * 预填的触发点不在这里：它必须排在 `adoptPlan`（把表单刷成服务端值）之后，
 * 见「必填校验 + 提示词脚本」段的 `watch(plansQuery.isPending …)`。
 */

function readString(source: Record<string, unknown>, key: string): string {
  const value = source[key]
  return typeof value === 'string' ? value : ''
}

function readStringArray(source: Record<string, unknown>, key: string): string[] {
  const value = source[key]
  if (!Array.isArray(value)) {
    return []
  }
  return value.filter((item): item is string => typeof item === 'string')
}

/** 计划 → 表单。只在**换计划**或服务端刚回写时调用，避免把正在输入的字冲掉。 */
function adoptPlan(next: PlanView | null): void {
  if (!next) {
    return
  }
  const custom = next.custom_fields
  form.stage = next.product_stage
  form.audience = next.audience
  form.scene = next.scenes[0] ?? ''
  form.sceneCustom = next.scenes[1] ?? ''
  form.selling = next.selling_points.join('、')
  form.style = readString(next.content_style, 'style')
  form.days = cycle.value ? String(cycle.value.totalDays) : ''
  form.price = readString(custom, 'price_note')
  const views = readString(custom, 'views')
  form.views = views === '6' ? '6' : '3'
  form.platforms = [...next.platforms]
  form.assetIds = readStringArray(custom, 'asset_ids')
  promptScript.value = readString(custom, 'prompt_script')
  const rawCopy = custom['script_copy']
  scriptCopy.value = Array.isArray(rawCopy)
    ? rawCopy
        .filter((item): item is Record<string, unknown> => typeof item === 'object' && item !== null)
        .map((item) => ({
          plat: readString(item, 'plat'),
          title: readString(item, 'title'),
          body: readString(item, 'body'),
        }))
        .filter((item) => item.plat !== '' || item.title !== '' || item.body !== '')
    : []
}

watch(() => plan.value?.plan_id, () => adoptPlan(plan.value), { immediate: true })

/** 保存状态：让「已保存 / 保存中 / 失败原因」在面板上可见，不弹 toast。 */
const saveState = ref<'idle' | 'saving' | 'saved' | 'error'>('idle')
const saveError = ref<string | null>(null)
const planRevision = ref<Revision | null>(null)

watch(
  () => plan.value?.revision,
  (revision) => {
    planRevision.value = revision ?? null
  },
  { immediate: true },
)

function applyServerPlan(updated: PlanView): void {
  queryClient.setQueryData<PlanView[]>(
    scopedQueryKey(context.scopeKey, 'plan', 'plans'),
    (current) =>
      (current ?? []).map((item) => (item.plan_id === updated.plan_id ? updated : item)),
  )
  planRevision.value = updated.revision
}

/**
 * 局部保存：**只发变更字段**。
 *
 * PATCH 把没改的字段也带上，会把别人的并发改动一起「确认」掉（`If-Match`
 * 只保证版本一致，不保证字段意图）。空值不写：7 个必填留空时后端会存成
 * 空串，而界面上的空只是「还没填」，落库就成了脏数据。
 */
async function persistForm(): Promise<void> {
  const current = plan.value
  if (!current || !canManage.value || saveState.value === 'saving') {
    return
  }
  const body: Parameters<typeof updatePlan>[0] = { plan_id: current.plan_id }

  const audience = form.audience.trim()
  if (audience !== '' && audience !== current.audience) {
    body.audience = audience
  }

  const scenes = [form.scene.trim(), form.sceneCustom.trim()].filter(Boolean)
  if (scenes.length > 0 && scenes.join('|') !== current.scenes.join('|')) {
    body.scenes = scenes
  }

  const selling = form.selling
    .split(/[、,，\n]/)
    .map((item) => item.trim())
    .filter(Boolean)
  if (selling.length > 0 && selling.join('|') !== current.selling_points.join('|')) {
    body.selling_points = selling
  }

  const style = form.style.trim()
  const styleChanged = style !== '' && style !== readString(current.content_style, 'style')
  const viewsChanged = form.views !== (readString(current.custom_fields, 'views') || '3')
  if (styleChanged) {
    body.content_style = { ...current.content_style, style }
  }

  const price = form.price.trim()
  const priceChanged = price !== readString(current.custom_fields, 'price_note')
  const assetsChanged =
    form.assetIds.join('|') !== readStringArray(current.custom_fields, 'asset_ids').join('|')
  if (viewsChanged || priceChanged || assetsChanged) {
    body.custom_fields = {
      ...current.custom_fields,
      ...(viewsChanged ? { views: form.views } : {}),
      ...(priceChanged ? { price_note: price } : {}),
      ...(assetsChanged ? { asset_ids: [...form.assetIds] } : {}),
    }
  }

  if (form.platforms.join('|') !== current.platforms.join('|')) {
    body.platforms = [...form.platforms]
  }

  // 周期：改了天数就重算起止日期（起算点沿用原周期起点，没有就用今天）
  const days = Number(form.days)
  if (Number.isInteger(days) && days > 0 && days !== cycleTotalDays.value) {
    const start = cycle.value?.start ?? todayKey()
    const end = dayAtOffset({ start, totalDays: days }, days - 1)
    body.plan_period = `${start}..${end}`
    body.period_start = start
    body.period_end = end
  }

  if (Object.keys(body).length <= 1) {
    saveState.value = 'saved'
    return
  }

  saveState.value = 'saving'
  saveError.value = null
  try {
    const updated = await updatePlan(body, current.revision)
    applyServerPlan(updated)
    saveState.value = 'saved'
  } catch (error) {
    const failure = asError(error)
    saveError.value = failure
      ? `${failure.message}${failure.code ? `（${failure.code}）` : ''}`
      : '保存失败'
    saveState.value = 'error'
  }
}

/** 提示词脚本单独保存：只改 `custom_fields.prompt_script`。 */
async function persistPromptScript(): Promise<void> {
  const current = plan.value
  if (!current || !canManage.value) {
    return
  }
  const text = promptScript.value
  if (text === readString(current.custom_fields, 'prompt_script')) {
    return
  }
  saveState.value = 'saving'
  saveError.value = null
  try {
    const updated = await updatePlan(
      {
        plan_id: current.plan_id,
        custom_fields: {
          ...current.custom_fields,
          prompt_script: text,
          ...(scriptCopy.value.length > 0 ? { script_copy: scriptCopy.value } : {}),
        },
      },
      current.revision,
    )
    applyServerPlan(updated)
    saveState.value = 'saved'
  } catch (error) {
    const failure = asError(error)
    saveError.value = failure ? `${failure.message}（${failure.code}）` : '脚本保存失败'
    saveState.value = 'error'
  }
}

function togglePlatform(value: string): void {
  const index = form.platforms.indexOf(value)
  if (index >= 0) {
    form.platforms.splice(index, 1)
  } else {
    form.platforms.push(value)
  }
  void persistForm()
}

function toggleAsset(assetId: string): void {
  const index = form.assetIds.indexOf(assetId)
  if (index >= 0) {
    form.assetIds.splice(index, 1)
  } else {
    form.assetIds.push(assetId)
  }
  void persistForm()
}

function setViews(next: ViewCount): void {
  form.views = next
  void persistForm()
}

function todayKey(): string {
  const now = new Date()
  const pad = (n: number): string => String(n).padStart(2, '0')
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`
}

function switchPlan(next: string): void {
  if (next === planId.value) {
    return
  }
  closeDrawer()
  planId.value = next
  weekIndex.value = 0
}

// ---------------------------------------------------------------------------
// 必填校验 + 提示词脚本
// ---------------------------------------------------------------------------

const requiredValues = computed(() => ({
  stage: form.stage,
  audience: form.audience,
  scene: form.scene,
  sceneCustom: form.sceneCustom,
  selling: form.selling,
  style: form.style,
  days: form.days,
}))

const missingFields = computed(() => missingRequiredFields(requiredValues.value))

/** 表单提示（紫色 hint）：必填缺项、脚本合成说明都走这里。 */
const formNotice = ref<string | null>(null)
/** 错误提示（黄色 hint）：接口失败原因。 */
const actionError = ref<string | null>(null)

/** 首页预填的触发点（见 `applyHomePrefill`；必须在 `formNotice` 之后）。 */
watch(
  () => [plansQuery.isPending.value, planId.value] as const,
  () => {
    if (homePrefillConsumed.value || plansQuery.isPending.value) {
      return
    }
    // 有计划但还没选中时先等一等：`adoptPlan` 会在选中时把表单刷成服务端值，
    // 抢在它前面预填等于白填。
    if (plans.value.length > 0 && !plan.value) {
      return
    }
    applyHomePrefill()
  },
  { immediate: true },
)

const scriptGenerated = computed(() => promptScript.value.trim() !== '')

function generatePromptScript(): void {
  const missing = missingFields.value
  if (missing.length > 0) {
    // 留空必须**拦住**，不静默提交空值
    formNotice.value = missingFieldsMessage(missing)
    return
  }
  promptScript.value = composePromptScript({
    brandName: brandName.value,
    stageLabel: productStageLabel(form.stage),
    audience: form.audience,
    scene: form.scene,
    sceneCustom: form.sceneCustom,
    selling: form.selling,
    style: form.style,
    days: form.days,
    price: form.price,
    platforms: form.platforms.map(platformLabel),
    assetNames: assets.value
      .filter((asset) => form.assetIds.includes(asset.asset_id))
      .map(assetDisplayName),
    views: form.views,
  })
  scriptCopy.value = composeCopyFromForm()
  formNotice.value = '提示词脚本已按当前营销目标整理好了，可直接修改；修改后会自动保存到当前计划。'
  void persistPromptScript()
}

/** 与原型 `buildScriptCopy` 同口径的配套文案（每平台一条标题+简介，本地合成）。 */
function composeCopyFromForm(): ScriptCopyCard[] {
  const brand = brandName.value?.trim() || '未命名品牌'
  const plats = form.platforms.length > 0 ? form.platforms.map(platformLabel) : ['抖音']
  const selling = form.selling.trim()
  const firstSelling = selling.split(/[、,，]/)[0]?.trim() || brand
  const scene = form.scene.trim() || '日常'
  const price = form.price.trim() ? `限时 ${form.price.trim()}。` : ''
  return plats.map((plat) => ({
    plat,
    title: `${plat}｜${firstSelling}也能这样选`,
    body: `基于「${scene}」场景：${selling || '按品牌真实卖点填写'}。${price}点击了解 ${brand}。`,
  }))
}

// ---------------------------------------------------------------------------
// 生成内容日历（PL-02，202 —— 只表示受理）
// ---------------------------------------------------------------------------

interface GenerationRunState {
  runId: string
  statusUrl: string | null
  status: string
  /** 后端 `run.error_code`：执行器报错时**原样**显示给用户（不是我们自己编的原因）。 */
  errorCode: string | null
  stalled: boolean
}

const generationRun = ref<GenerationRunState | null>(null)
const generating = ref(false)
let pollTimer: number | null = null

/**
 * 计划当前 run 的**持久**观测。
 *
 * `generationRun` 只是「本次点击的即时反馈」，刷新就没了——而计划一旦被
 * 打到 `generating`，后端不会再接受新的生成请求。用户刷新后如果看不到原因，
 * 只会看到「日历是空的、按钮点不动」，那是最难自救的状态。所以这里按
 * `plan.workflow_run_id` 真查一次 run 状态，让「为什么没有条目」一直可见。
 */
const planRunQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'plan', 'run', plan.value?.workflow_run_id ?? 'none'),
  ),
  queryFn: ({ signal }) => getPlanRun(plan.value?.workflow_run_id ?? '', null, signal),
  enabled: computed(
    () => Boolean(plan.value?.workflow_run_id) && plan.value?.status === 'generating',
  ),
  refetchInterval: 8000,
})

/** 优先显示本次点击的即时状态，其次显示计划当前 run 的真实状态。 */
const generationNotice = computed<GenerationRunState | null>(() => {
  if (generationRun.value) {
    return generationRun.value
  }
  const snapshot = planRunQuery.data.value
  if (!snapshot) {
    return null
  }
  return {
    runId: snapshot.run_id,
    statusUrl: null,
    status: snapshot.status,
    errorCode: snapshot.error_code,
    stalled: false,
  }
})

const generationDisabledReason = computed<string | undefined>(() => {
  if (!canManage.value) {
    return '当前角色没有计划管理能力'
  }
  if (missingFields.value.length > 0) {
    return `还有 ${missingFields.value.length} 项必填未完成：${missingFields.value.join('、')}`
  }
  if (plan.value?.status === 'generating') {
    // D-3：计划被锁在 generating 但当前 run 已终态（failed/dead/cancelled）
    // 或查不到时，不再永久禁用按钮——后端已放行重新生成；否则用户无自救入口。
    const snap = planRunQuery.data.value
    const runUnable =
      planRunQuery.isSuccess.value &&
      (snap === undefined || {
        failed: true,
        dead: true,
        cancelled: true,
      }[snap.status as string])
    if (runUnable) {
      // 按钮可用才是修复本意：只是 title 提示用户「上一轮没跑完，可重试」，
      // 不能再返回字符串——那会把按钮再次禁掉。
      return undefined
    }
    return '计划正在生成中，请等这一轮结束再试'
  }
  return undefined
})

function stopPolling(): void {
  if (pollTimer !== null) {
    window.clearInterval(pollTimer)
    pollTimer = null
  }
}

async function refreshRun(runId: string, statusUrl: string | null): Promise<void> {
  try {
    const snapshot: RunSnapshot = await getPlanRun(runId, statusUrl)
    if (generationRun.value && generationRun.value.runId === runId) {
      generationRun.value = {
        ...generationRun.value,
        status: snapshot.status,
        errorCode: snapshot.error_code,
        stalled: runIsTerminal(snapshot.status) ? false : generationRun.value.stalled,
      }
    }
    if (runIsTerminal(snapshot.status)) {
      stopPolling()
      await itemsQuery.refetch()
    }
  } catch (error) {
    const failure = asError(error)
    if (failure) {
      stopPolling()
      actionError.value = `读生成任务状态失败：${failure.message}（${failure.code}）`
    }
  }
}

async function generateCalendar(): Promise<void> {
  const current = plan.value
  if (!current) {
    return
  }
  if (missingFields.value.length > 0) {
    formNotice.value = missingFieldsMessage(missingFields.value)
    return
  }
  generating.value = true
  actionError.value = null
  formNotice.value = null
  try {
    const accepted: PlanRunAccepted = await requestPlanGeneration(current.plan_id, {
      input_snapshot: {
        audience: form.audience.trim(),
        scenes: [form.scene.trim(), form.sceneCustom.trim()].filter(Boolean),
        selling_points: form.selling
          .split(/[、,，\n]/)
          .map((item) => item.trim())
          .filter(Boolean),
        plan_days: Number(form.days),
        platforms: [...form.platforms],
        asset_ids: [...form.assetIds],
      },
    })
    generationRun.value = {
      runId: accepted.run_id,
      statusUrl: accepted.status_url ?? null,
      status: accepted.status,
      errorCode: null,
      stalled: false,
    }
    stopPolling()
    let ticks = 0
    pollTimer = window.setInterval(() => {
      ticks += 1
      void refreshRun(accepted.run_id, accepted.status_url ?? null)
      // 15 次（约 30 秒）仍非终态：说明执行器没消费，界面直说，不假装在生成
      if (ticks >= 15 && generationRun.value && !runIsTerminal(generationRun.value.status)) {
        stopPolling()
        generationRun.value = { ...generationRun.value, stalled: true }
      }
    }, 2000)
    await plansQuery.refetch()
    await refreshRun(accepted.run_id, accepted.status_url ?? null)
  } catch (error) {
    const failure = asError(error)
    actionError.value = failure
      ? `提交生成任务失败：${failure.message}（${failure.code}）`
      : '提交生成任务失败'
  } finally {
    generating.value = false
  }
}

onBeforeUnmount(() => {
  stopPolling()
  stopExportPolling()
})

// ---------------------------------------------------------------------------
// 新增条目（PL-09 POST，真实写库）
// ---------------------------------------------------------------------------

const addDialogOpen = ref(false)
const addDraft = reactive({
  date: '',
  type: 'video',
  title: '',
})
const addSaving = ref(false)
const addError = ref<string | null>(null)

function openAddDialog(date?: string): void {
  if (!canEditContent.value) {
    return
  }
  addDraft.date = date ?? weekDays.value[0]?.date ?? todayKey()
  addDraft.type = 'video'
  addDraft.title = ''
  addError.value = null
  addDialogOpen.value = true
}

async function submitAdd(): Promise<void> {
  if (!planId.value) {
    addError.value = '还没有营销计划：请先新建计划，再往日历里添加条目'
    return
  }
  if (!addDraft.date) {
    addError.value = '请选择排期日期'
    return
  }
  addSaving.value = true
  addError.value = null
  try {
    const created = await createContentItem({
      plan_id: planId.value,
      schedule_date: addDraft.date,
      content_type: addDraft.type,
      title: addDraft.title.trim() || null,
    })
    addDialogOpen.value = false
    await itemsQuery.refetch()
    // 新增后把条目插进当前列表立即可见（不等 refetch 回来），再打开脚本抽屉
    if (created && created.content_id) {
      const current = itemsQuery.data.value
      if (Array.isArray(current) && !current.some((row) => row.content_id === created.content_id)) {
        itemsQuery.data.value = [...current, created]
      }
      selectContent(created.content_id)
    }
  } catch (error) {
    const failure = asError(error)
    addError.value = failure ? `${failure.message}${failure.code ? `（${failure.code}）` : ''}` : '新增条目失败，请稍后重试'
  } finally {
    addSaving.value = false
  }
}

// ---------------------------------------------------------------------------
// 拖拽换天（PL-03 PATCH，单条 If-Match）
// ---------------------------------------------------------------------------

const draggingId = ref<string | null>(null)
const dropTargetDate = ref<string | null>(null)
const dndBusy = ref(false)

const dndDisabledReason = computed<string | undefined>(() => {
  if (!canManage.value) {
    return '当前角色没有计划管理能力：改排期要求 plan_manage'
  }
  return undefined
})

function onDragStart(event: DragEvent, item: ContentItemView): void {
  if (dndDisabledReason.value) {
    event.preventDefault()
    return
  }
  draggingId.value = item.content_id
  event.dataTransfer?.setData('text/plain', item.content_id)
  if (event.dataTransfer) {
    event.dataTransfer.effectAllowed = 'move'
  }
}

function onDragEnd(): void {
  draggingId.value = null
  dropTargetDate.value = null
}

async function onDrop(date: string): Promise<void> {
  dropTargetDate.value = null
  const id = draggingId.value
  draggingId.value = null
  if (!id || dndDisabledReason.value || dndBusy.value) {
    return
  }
  const item = items.value.find((row) => row.content_id === id)
  if (!item || item.schedule_date === date) {
    return
  }
  dndBusy.value = true
  actionError.value = null
  try {
    await updateContentItem(id, { schedule_date: date }, item.revision)
    await itemsQuery.refetch()
  } catch (error) {
    const failure = asError(error)
    actionError.value = failure
      ? `改排期失败：${failure.message}（${failure.code}）`
      : '改排期失败'
  } finally {
    dndBusy.value = false
  }
}

// ---------------------------------------------------------------------------
// 选中条目 + 抽屉（脚本编辑入口）
// ---------------------------------------------------------------------------

const selectedId = ref<string | null>(null)
const drawerOpen = ref(false)

const contentDetailQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'plan', 'content', selectedId.value ?? 'none')),
  queryFn: ({ signal }) => getContentItem(selectedId.value as string, signal),
  enabled: computed(() => Boolean(selectedId.value)),
})

const selectedContent = computed<ContentItemView | null>(() => {
  if (!selectedId.value) {
    return null
  }
  return (
    contentDetailQuery.data.value ??
    items.value.find((item) => item.content_id === selectedId.value) ??
    null
  )
})

const scheduleForm = reactive({ date: '', type: 'video', title: '' })
const savingSchedule = ref(false)
const scheduleError = ref<string | null>(null)
const scriptDirty = ref(false)

const scheduleDirty = computed(() => {
  const current = selectedContent.value
  if (!current) {
    return false
  }
  return (
    scheduleForm.date !== current.schedule_date ||
    scheduleForm.type !== current.content_type ||
    scheduleForm.title !== (current.title ?? '')
  )
})

const isDirty = computed(() => scheduleDirty.value || scriptDirty.value)

watch(
  () => selectedContent.value?.content_id,
  () => {
    const current = selectedContent.value
    scheduleForm.date = current?.schedule_date ?? ''
    scheduleForm.type = current?.content_type ?? 'video'
    scheduleForm.title = current?.title ?? ''
    scheduleError.value = null
  },
  { immediate: true },
)

const DIRTY_MESSAGE = '当前有未保存的脚本草稿或排期修改，关闭后会丢弃。继续吗？'

function selectContent(contentId: string): void {
  if (contentId !== selectedId.value && !guardDirty()) {
    return
  }
  scriptDirty.value = false
  selectedId.value = contentId
  drawerOpen.value = true
}

function closeDrawer(): void {
  if (!drawerOpen.value) {
    return
  }
  if (!guardDirty()) {
    return
  }
  drawerOpen.value = false
  scriptDirty.value = false
  selectedId.value = null
}

function guardDirty(): boolean {
  return !isDirty.value || window.confirm(DIRTY_MESSAGE)
}

async function saveSchedule(): Promise<void> {
  const current = selectedContent.value
  if (!current) {
    return
  }
  savingSchedule.value = true
  scheduleError.value = null
  try {
    const body: { schedule_date?: string; content_type?: string; title?: string | null } = {}
    if (scheduleForm.date !== current.schedule_date) {
      body.schedule_date = scheduleForm.date
    }
    if (scheduleForm.type !== current.content_type) {
      body.content_type = scheduleForm.type
    }
    if (scheduleForm.title !== (current.title ?? '')) {
      body.title = scheduleForm.title
    }
    if (Object.keys(body).length === 0) {
      return
    }
    const updated = await updateContentItem(current.content_id, body, current.revision)
    queryClient.setQueryData(
      scopedQueryKey(context.scopeKey, 'plan', 'content', updated.content_id),
      updated,
    )
    await itemsQuery.refetch()
  } catch (error) {
    const failure = asError(error)
    scheduleError.value = failure ? `${failure.message}（${failure.code}）` : '保存排期失败'
  } finally {
    savingSchedule.value = false
  }
}

/** 脚本面板改了内容项（新修订 / 确认 / 回退）→ 重取列表与详情。 */
async function onContentChanged(): Promise<void> {
  await Promise.all([itemsQuery.refetch(), contentDetailQuery.refetch()])
}

// ---------------------------------------------------------------------------
// 确认规划并进入生产（逐条 PL-05，真实确认；不做计划级伪造）
// ---------------------------------------------------------------------------

const confirming = ref(false)
const confirmProgress = ref<string | null>(null)

// ---------------------------------------------------------------------------
// 服务端合规检查（AI-06：202 受理 → 轮询判定，判定才是结论）
// ---------------------------------------------------------------------------
//
// 本地禁用词提示（`compliance.ts`）是即时反馈，**不是**合规判定；
// 这里的 `SafetyReviewView.decision` 才是。两件事分开呈现，不合并成一句
// 「已通过」。
//
// 现状：后端 `SERVER_ACTION_POINTS` 为空（合规动作没有服务端定价），受理在
// 建 run 之前就 503 `E0011`，所以 `not_enabled` 是**当前唯一会走到的分支**。
// 它必须如实上屏——降级成本地通过、或者静默跳过，都是在替服务端撒谎。

type ServerComplianceState =
  | { phase: 'idle' }
  | { phase: 'checking' }
  | { phase: 'decided'; review: SafetyReviewView }
  | { phase: 'not_enabled'; message: string }
  | { phase: 'timeout' }
  | { phase: 'error'; message: string }

const serverCompliance = ref<ServerComplianceState>({ phase: 'idle' })

/** 离开页面时中断在途轮询：没有人看的 40 秒轮询只是在烧后端。 */
let complianceAbort: AbortController | null = null

onBeforeUnmount(() => {
  complianceAbort?.abort()
})

const serverComplianceTitle = computed<string>(() => {
  const state = serverCompliance.value
  switch (state.phase) {
    case 'checking':
      return '正在做服务端合规检查…'
    case 'decided':
      if (state.review.decision === 'allow') {
        return '服务端合规检查通过'
      }
      return state.review.decision === 'reject' ? '服务端合规检查未通过' : '服务端合规检查：需要人工复核'
    case 'not_enabled':
      return '服务端合规检查未开通'
    case 'timeout':
      return '服务端合规检查超时'
    case 'error':
      return '服务端合规检查未完成'
    default:
      return ''
  }
})

const serverComplianceNote = computed<string>(() => {
  const state = serverCompliance.value
  switch (state.phase) {
    case 'checking':
      return '已提交，等待服务端判定。受理不等于通过。'
    case 'decided':
      if (state.review.decision === 'allow') {
        // 措辞必须写死用途：这一次只检查了这段输入文本
        return '仅代表这段输入文本通过了服务端已配置的规则检查，不是发布批准。'
      }
      return state.review.decision === 'reject'
        ? '请按下列规则逐条修改后重新提交（已拦住确认，不会进入生产）。'
        : '服务端判定为需要人工复核（needs_review），这不等于通过；请在发布前人工确认。'
    case 'not_enabled':
      return state.message
    case 'timeout':
      return `约 ${COMPLIANCE_POLL_TIMEOUT_SECONDS} 秒内没拿到服务端判定，结果未知——不代表通过。可稍后重新点击确认再试。`
    case 'error':
      return state.message
    default:
      return ''
  }
})

/** 判定里带的违规条目（`reject` / `needs_review` 都可能带），逐条给规则与建议。 */
const serverComplianceViolations = computed<ComplianceViolation[]>(() => {
  const state = serverCompliance.value
  return state.phase === 'decided' ? state.review.violations : []
})

const serverComplianceTone = computed<string>(() => {
  const state = serverCompliance.value
  if (state.phase === 'decided') {
    return state.review.decision === 'allow' ? 'hint--ok' : 'hint--error'
  }
  return state.phase === 'checking' ? '' : 'hint--error'
})

const serverComplianceRejected = computed<boolean>(
  () => serverCompliance.value.phase === 'decided' && serverCompliance.value.review.decision === 'reject',
)

/**
 * 排查用的原码括注（`errorLabels.ts` 的原则：正文给人话，原码留在 `title`）。
 * 未开通的分支正文只放结论句，码值映射进 tooltip，避免一句里出现两次「未配置」。
 */
const serverComplianceTooltip = computed<string | undefined>(() =>
  serverCompliance.value.phase === 'not_enabled' ? errorCodeLabel('E0011') : undefined,
)

function complianceStateOf(outcome: ComplianceOutcome): ServerComplianceState {
  if (outcome.kind === 'decided') {
    return { phase: 'decided', review: outcome.review }
  }
  if (outcome.kind === 'timeout') {
    return { phase: 'timeout' }
  }
  // 任务终结但没有判定（runner 失败 / 结果未投影）：既不是通过，也不是「已受理」
  return {
    phase: 'error',
    message: `服务端任务已结束，但没有给出合规判定（${errorCodeLabel(outcome.task.error_code)}）。这不代表通过。`,
  }
}

/**
 * 提交一次服务端合规检查并等到判定。
 *
 * 拦不拦后续确认只看 `decision === 'reject'`：那是服务端明确的否定结论。
 * 未开通 / 超时 / 未完成一律如实上屏后**放行**——它们不是「不通过」，
 * 把它们当不通过会让用户在能力未部署时完全无法确认规划。
 */
async function runServerComplianceCheck(): Promise<ServerComplianceState> {
  const text = collectPlanCheckText({
    selling: form.selling,
    style: form.style,
    scene: form.scene,
    sceneCustom: form.sceneCustom,
    audience: form.audience,
    promptScript: promptScript.value,
  })
  if (text === '') {
    serverCompliance.value = {
      phase: 'error',
      message: '当前表单没有可提交检查的文本（卖点/风格/场景/人群都为空），未提交合规检查。',
    }
    return serverCompliance.value
  }
  if (text.length > COMPLIANCE_TEXT_MAX) {
    // 截断后送检等于检查了另一段文本，宁可不上送
    serverCompliance.value = {
      phase: 'error',
      message: `待检查文本 ${text.length} 字，超过服务端 ${COMPLIANCE_TEXT_MAX} 字上限，未提交合规检查。`,
    }
    return serverCompliance.value
  }

  complianceAbort?.abort()
  const controller = new AbortController()
  complianceAbort = controller
  serverCompliance.value = { phase: 'checking' }
  try {
    const accepted = await submitComplianceCheck({
      target: { kind: 'text', text },
      brand_id: currentBrandProfile.value?.brand_id ?? null,
    })
    const outcome = await getComplianceTask(accepted.task_id, {
      resultUrl: accepted.result_url,
      signal: controller.signal,
    })
    serverCompliance.value = complianceStateOf(outcome)
  } catch (error) {
    const failure = asError(error)
    if (!failure) {
      // 主动中止（离开页面/重新检查），保留当前状态即可
      return serverCompliance.value
    }
    if (failure.code === 'E0011') {
      serverCompliance.value = {
        phase: 'not_enabled',
        message:
          '该能力尚未开通（定价未配置），请联系管理员（E0011）。本地禁用词提示照旧生效，但它不是合规判定。',
      }
    } else {
      serverCompliance.value = {
        phase: 'error',
        message: `${failure.message}（${errorCodeLabel(failure.code)}）`,
      }
    }
  } finally {
    if (complianceAbort === controller) {
      complianceAbort = null
    }
  }
  return serverCompliance.value
}

const confirmDisabledReason = computed<string | undefined>(() => {
  if (!canManage.value) {
    return '当前角色没有计划管理能力'
  }
  if (items.value.length === 0) {
    return '日历里还没有内容条目，先新增条目并写好脚本'
  }
  /**
   * 品牌禁用词命中 → 先不许进入生产。
   *
   * 这只是**前端本地提示**（品牌档案里用户自己维护的词表）。服务端 `AI-06`
   * 合规检查是另一条链路：`POST /api/v1/ai/compliance/check` 异步受理（202）后
   * 轮询 `GET /api/v1/ai/tasks/{task_id}` 取判定，结果看 `serverCompliance`。
   *
   * 两边都不能互相替身：本地命中不等于「服务端已判定违规」，本地没命中更不等于
   * 「合规通过」。当前部署还缺服务端定价，所以服务端那条恒 503 `E0011`。
   */
  if (compliance.value.hit) {
    return complianceBlockReason(compliance.value)
  }
  if (planConfirmed.value) {
    return '本条规划的条目都已确认，无需重复确认'
  }
  return undefined
})

const firstConfirmedContentId = computed<string | null>(() => {
  const found = items.value.find(isItemConfirmed)
  return found?.content_id ?? null
})

/**
 * 「生成视频和文案 →」始终可点：
 * - 有已确认条目 → 带 `content_id` 进生产页（正常路径）
 * - 还没有 → 带 `from=script&prompt=<脚本>` 进生产页（生产页支持脚本驱动模式），
 *   提交仍以「已确认条目」为准，生成页会说明缺什么
 */
function goGenerate(): void {
  const confirmedId = firstConfirmedContentId.value
  if (confirmedId) {
    void router.push({ name: 'generate', query: { content_id: confirmedId } })
    return
  }
  const prompt = promptScript.value.trim()
  void router.push({
    name: 'generate',
    query: prompt === '' ? {} : { from: 'script', prompt },
  })
}

async function confirmPlanAndProduce(): Promise<void> {
  if (confirmDisabledReason.value) {
    return
  }
  confirming.value = true
  actionError.value = null
  confirmProgress.value = null
  try {
    // 服务端判定在前：`reject` 必须拦住后续逐条确认，否则「不通过」的输入已经进生产了
    const check = await runServerComplianceCheck()
    if (check.phase === 'decided' && check.review.decision === 'reject') {
      return
    }
    const pending = items.value.filter(
      (item) =>
        item.current_script_revision_id !== null && item.confirmed_script_revision_id !== item.current_script_revision_id,
    )
    const noScript = items.value.filter((item) => item.current_script_revision_id === null)

    for (const [index, item] of pending.entries()) {
      confirmProgress.value = `正在确认第 ${index + 1}/${pending.length} 条：${item.title ?? '未命名内容'}`
      const revisionId = item.current_script_revision_id as string
      // 内容指纹必须来自后端逐行现算（PL-07），前端只搬运
      const revision = await getScriptRevision(revisionId)
      await confirmScript(
        item.content_id,
        { script_revision_id: revisionId, input_hash: revision.content_hash },
        item.revision,
      )
    }

    await Promise.all([itemsQuery.refetch(), plansQuery.refetch()])

    if (noScript.length > 0) {
      confirmProgress.value = `已确认 ${pending.length} 条；另有 ${noScript.length} 条还没有脚本（${noScript
        .map((item) => item.title ?? '未命名内容')
        .join('、')}），无法确认`
      return
    }

    if (pending.length === 0) {
      confirmProgress.value = '所有条目已是确认状态'
    } else {
      confirmProgress.value = `已确认 ${pending.length} 条，可以进入生产`
    }
    const target = firstConfirmedContentId.value
    if (target) {
      await router.push({ name: 'generate', query: { content_id: target } })
    }
  } catch (error) {
    const failure = asError(error)
    actionError.value = failure
      ? `确认失败：${failure.message}（${failure.code}）`
      : '确认失败'
  } finally {
    confirming.value = false
  }
}

// ---------------------------------------------------------------------------
// 新建计划（没有计划时唯一入口）
// ---------------------------------------------------------------------------

const planDialogOpen = ref(false)
const planDraft = reactive({ product_stage: 'launch', audience: '', selling_points: '', plan_period: '' })
const planSaving = ref(false)
const planError = ref<string | null>(null)

const planDraftValid = computed(
  () =>
    planDraft.product_stage.trim() !== '' &&
    planDraft.audience.trim() !== '' &&
    planDraft.selling_points.trim() !== '' &&
    planDraft.plan_period.trim() !== '',
)

async function submitPlan(): Promise<void> {
  if (!planDraftValid.value) {
    return
  }
  planSaving.value = true
  planError.value = null
  try {
    const created = await createPlan({
      product_stage: planDraft.product_stage,
      audience: planDraft.audience.trim(),
      selling_points: planDraft.selling_points
        .split(/[\n,，、]/)
        .map((item) => item.trim())
        .filter(Boolean),
      plan_period: planDraft.plan_period.trim(),
    })
    await plansQuery.refetch()
    planId.value = created.plan_id
    planDialogOpen.value = false
    planDraft.audience = ''
    planDraft.selling_points = ''
    planDraft.plan_period = ''
  } catch (error) {
    const failure = asError(error)
    planError.value = failure ? `${failure.message}（${failure.code}）` : '创建计划失败'
  } finally {
    planSaving.value = false
  }
}

/**
 * 「产品阶段」是计划的**固定属性**：后端 `UpdatePlanRequest` 是
 * `extra="forbid"` 且不含 `product_stage`，PATCH 带上它只会 422。
 * 所以不做「改了却存不进去」的假编辑——用户选了别的阶段时，按新阶段
 * 预填「+ 新建计划」，把真实可行的路径给他。
 */
function onStageChange(): void {
  const saved = plan.value?.product_stage ?? ''
  const picked = form.stage
  if (picked === '' || picked === saved) {
    return
  }
  // 不把下拉框悄悄弹回旧值（用户会以为 dropdown「没反应」）：保留所选值让选择可见，
  // 同时说明该字段是计划固定属性，并打开按新阶段预填的「新建计划」。
  planDraft.product_stage = picked
  if (!plan.value) {
    planDialogOpen.value = planDraftValid.value
    return
  }
  planDraft.audience = plan.value.audience || planDraft.audience
  planDraft.selling_points = plan.value.selling_points.join('、')
  planDraft.plan_period = plan.value.plan_period ?? planDraft.plan_period
  planDraft.audience = planDraft.audience || form.audience
  planDraft.selling_points = planDraft.selling_points || form.selling
  formNotice.value =
    `产品阶段不能就地修改（当前为「${saved === '' ? '未设置' : productStageLabel(saved)}」）：` +
    `已按「${productStageLabel(picked)}」预填新建计划，确认后创建即可。`
  planDialogOpen.value = true
}

// ---------------------------------------------------------------------------
// 导出（PL-08 提交 + PL-11 轮询产物，不伪造成功）
// ---------------------------------------------------------------------------
//
// 后端执行器已登记（`runtime/task_handlers.py: RUN_EXECUTOR` 的
// `("plan", "plan.export")` → `execute_export_run`），真链路是
// `queued → running → succeeded` + 对象存储写出产物。所以这里**不再**
// 因为「没有执行器」而禁用，只判能力；能不能下载完全交给 `PL-11` 的真实状态。

/** 只有这两个格式有渲染器（后端 pattern `^(docx|xlsx)$`，其余 422）。 */
type ExportFormat = 'docx' | 'xlsx'

/**
 * 格式的**用户可见文案**。
 *
 * 硬线：页面上不许出现 `docx` / `xlsx` 这类格式码，所以 `label` 是中文，
 * `value` 只进请求体与 `option` 的 `value` 属性（渲染成文本的只有 `label`）。
 */
const EXPORT_FORMATS: readonly { value: ExportFormat; label: string }[] = [
  { value: 'docx', label: 'Word 文档' },
  { value: 'xlsx', label: 'Excel 表格' },
]

function exportFormatLabel(raw: string): string {
  const found = EXPORT_FORMATS.find((option) => option.value === raw)
  return found ? found.label : '文档'
}

/**
 * 导出记录状态（`PL-11` 的 `PlanExportView.status`）的中文化。
 *
 * 这三个值来自 asset 域（`pending/completed/failed`），与 run 状态不是一套
 * 枚举——直接复用 `runStatusLabel` 会把 `pending` 显示成「排队中」，
 * 把「文件已产出」和「还在跑」混为一谈。
 */
const EXPORT_RECORD_STATUS: Record<string, string> = {
  pending: '导出中',
  completed: '已完成',
  failed: '失败',
}

function exportRecordStatusLabel(raw: string | null): string {
  if (raw === null) {
    return '已受理'
  }
  return EXPORT_RECORD_STATUS[raw] ?? '未识别状态'
}

interface ExportJobState {
  planId: string
  /** `PL-08` 202 回填的导出记录 ID；后端没给就为空串（此时查不了产物）。 */
  recordId: string
  runId: string
  statusUrl: string | null
  /** run 的原始状态串，展示前一律经 `runStatusLabel` 中文化。 */
  runStatus: string
  /** `PL-11` 的记录状态；`null` = 还没查到。 */
  recordStatus: string | null
  format: ExportFormat
  batch: boolean
  sizeBytes: number | null
  downloadUrl: string | null
  /** 执行器报错码（来自 run 快照），只在失败时补充展示。 */
  errorCode: string | null
  /** 轮询超时仍非终态：界面直说，不假装已完成。 */
  stalled: boolean
}

const exportJob = ref<ExportJobState | null>(null)
const exportDialogOpen = ref(false)
const exportBatch = ref(false)
const exportFormatChoice = ref<ExportFormat>('docx')
const exportSubmitting = ref(false)
let exportPollTimer: number | null = null

/** 只在没有 `data_view_export` 或 `plan_manage` 时禁用——不再有「链路未就绪」。 */
const exportDisabledReason = computed<string | undefined>(() => {
  if (!canManage.value) {
    return '当前角色没有计划管理能力'
  }
  if (!canExport.value) {
    return '当前角色没有导出能力'
  }
  return undefined
})

/** 「导出完成」成立的条件：记录 `completed` **且**真有现签下载地址。 */
const exportCompleted = computed(
  () => exportJob.value?.recordStatus === 'completed' && Boolean(exportJob.value?.downloadUrl),
)

const exportFailed = computed(() => exportJob.value?.recordStatus === 'failed')

const exportDialogNote = computed(() =>
  exportBatch.value
    ? '批量导出使用与单个导出相同的接口，一次导出一个格式；导出的范围是当前计划的整个营销周期。'
    : `将把当前计划的整个营销周期导出为一个${exportFormatLabel(exportFormatChoice.value)}。`,
)

function openExportDialog(batch: boolean): void {
  if (exportDisabledReason.value) {
    return
  }
  exportBatch.value = batch
  exportDialogOpen.value = true
}

function stopExportPolling(): void {
  if (exportPollTimer !== null) {
    window.clearInterval(exportPollTimer)
    exportPollTimer = null
  }
}

/** 失败时补一次 run 快照，把执行器的真实 `error_code` 显示出来（不是我们编的原因）。 */
async function refreshExportRunError(runId: string, statusUrl: string | null): Promise<void> {
  try {
    const snapshot: RunSnapshot = await getPlanRun(runId, statusUrl)
    if (exportJob.value && exportJob.value.runId === runId) {
      exportJob.value = { ...exportJob.value, errorCode: snapshot.error_code }
    }
  } catch {
    // 失败原因只是补充信息：查不到不影响「失败」这个结论本身
  }
}

/**
 * 轮询 `PL-11` 直到 `completed` / `failed`。
 *
 * **只有 `completed` 且带 `download_url` 才算「导出完成」**——
 * `pending`/`failed` 的响应里根本没有下载地址，拿它们说「已导出」是伪造。
 */
async function refreshExportJob(): Promise<void> {
  const job = exportJob.value
  if (!job || job.recordId === '') {
    return
  }
  try {
    const view = await getPlanExport(job.planId, job.recordId)
    const latest = exportJob.value
    // 期间又提交了一次：旧记录的响应不能覆盖新任务
    if (!latest || latest.recordId !== job.recordId) {
      return
    }
    exportJob.value = {
      ...latest,
      recordStatus: view.status,
      sizeBytes: view.size_bytes,
      downloadUrl: view.download_url,
      stalled: false,
    }
    if (view.status === 'completed' || view.status === 'failed') {
      stopExportPolling()
      if (view.status === 'failed' && latest.runId !== '') {
        void refreshExportRunError(latest.runId, latest.statusUrl)
      }
    }
  } catch (error) {
    const failure = asError(error)
    if (failure) {
      stopExportPolling()
      actionError.value = `查询导出状态失败：${failure.message}（${failure.code}）`
    }
  }
}

async function submitExport(format: ExportFormat, batch: boolean): Promise<void> {
  const current = plan.value
  if (!current || exportDisabledReason.value) {
    return
  }
  exportSubmitting.value = true
  actionError.value = null
  exportDialogOpen.value = false
  stopExportPolling()
  try {
    const body: PlanExportRequest = { export_format: format }
    const accepted: PlanRunAccepted = await requestPlanExport(current.plan_id, body)
    const recordId = accepted.record_id ?? ''
    exportJob.value = {
      planId: current.plan_id,
      recordId,
      runId: accepted.run_id,
      statusUrl: accepted.status_url ?? null,
      runStatus: accepted.status,
      recordStatus: null,
      format,
      batch,
      sizeBytes: null,
      downloadUrl: null,
      errorCode: null,
      stalled: false,
    }
    if (recordId === '') {
      // 拿不到记录 ID 就查不了产物：如实说，不显示「已导出」
      return
    }
    let ticks = 0
    exportPollTimer = window.setInterval(() => {
      ticks += 1
      void refreshExportJob()
      // 30 次（约 60 秒）仍非终态：执行器可能没消费，界面直说，不假装完成
      const job = exportJob.value
      if (ticks >= 30 && job && job.recordStatus !== 'completed' && job.recordStatus !== 'failed') {
        stopExportPolling()
        exportJob.value = { ...job, stalled: true }
      }
    }, 2000)
    // 立刻查一次：受理后往往很快就有 pending 状态，不必等第一个 2 秒
    await refreshExportJob()
  } catch (error) {
    const failure = asError(error)
    actionError.value = failure
      ? `提交导出失败：${failure.message}（${failure.code}）`
      : '提交导出失败'
  } finally {
    exportSubmitting.value = false
  }
}

function retryExport(): void {
  const job = exportJob.value
  if (!job) {
    return
  }
  void submitExport(job.format, job.batch)
}

// ---------------------------------------------------------------------------
// 脏草稿登记 + 离开路由
// ---------------------------------------------------------------------------

const DIRTY_KEY = '规划页脚本草稿'

onMounted(() => {
  context.registerDirty(DIRTY_KEY, () => isDirty.value)
  window.addEventListener('beforeunload', onBeforeUnload)
})

onBeforeUnmount(() => {
  context.unregisterDirty(DIRTY_KEY)
  window.removeEventListener('beforeunload', onBeforeUnload)
})

onBeforeRouteLeave(() => {
  if (!isDirty.value) {
    return true
  }
  return window.confirm(DIRTY_MESSAGE)
})

function onBeforeUnload(event: BeforeUnloadEvent): void {
  if (!isDirty.value) {
    return
  }
  event.preventDefault()
}

/** 视图切换后的一行状态字：真实反映保存结果，不用 toast。 */
const saveStateLabel = computed(() => {
  if (saveState.value === 'saving') {
    return '保存中…'
  }
  if (saveState.value === 'error') {
    return `保存失败：${saveError.value ?? '未知原因'}`
  }
  if (saveState.value === 'saved') {
    return `已保存 · 计划版本 rev ${planRevision.value ?? '—'}`
  }
  return ''
})
</script>

<template>
  <div class="sr-plan">
    <!-- 1. pageHead -->
    <header class="page-head">
      <div>
        <h1 class="page-title">营销策略与内容规划 Agent</h1>
        <div class="page-sub">选定素材 → 确定营销目标 → 生成可编辑提示词脚本 → 一键产出视频与文案</div>
      </div>
      <div class="page-actions">
        <button
          type="button"
          class="btn-ghost"
          data-testid="plan-export"
          :disabled="Boolean(exportDisabledReason) || exportSubmitting"
          :title="exportDisabledReason"
          @click="openExportDialog(false)"
        >
          导出 Word / Excel
        </button>
        <button
          type="button"
          class="btn-ghost"
          :disabled="Boolean(generationDisabledReason) || generating"
          :title="generationDisabledReason"
          @click="generateCalendar"
        >
          {{ generating ? '提交中…' : '生成内容日历' }}
        </button>
        <button type="button" class="btn-primary" @click="generatePromptScript">生成提示词脚本</button>
      </div>
    </header>

    <States
      v-if="!session.authenticated"
      kind="permission"
      title="需要先登录"
      description="规划页读取的是服务端核验过的范围，登录后才会加载。"
    />

    <States
      v-else-if="!canManage"
      kind="permission"
      title="没有计划管理能力"
      description="当前角色未被授予 plan_manage，规划与脚本不可读。"
    />

    <States v-else-if="plansQuery.isPending.value" kind="loading" />

    <States
      v-else-if="plansError"
      kind="error"
      :title="plansError.message"
      :trace-id="plansError.traceId"
      retryable
      @retry="plansQuery.refetch()"
    />

    <template v-else>
      <!-- 空库：不整页留白。原型 `renderPlan`（`SparkRise(2).html:1477-1499`）无论有没有
           数据都摆出营销目标 / 提示词脚本 / 内容日历三块，只在素材为空时给「暂无素材」
           的兜底文案。所以这里只多一条提示 + 新建入口，三块照常渲染。 -->
      <div v-if="plans.length === 0" class="hint p" data-testid="plan-empty-hint">
        还没有营销计划。先
        <button type="button" class="link" @click="planDialogOpen = true">新建一个计划</button>
        ，下面的营销目标与内容日历才会存进草稿（现在填写的内容不会被保存）。
      </div>

      <!-- 2. 提示条 -->
      <div class="hint p">
        当前品牌：<b>{{ brandName ?? '未命名品牌' }}</b> · 项目：<b>{{ projectName ?? '未命名项目' }}</b> ·
        营销周期 {{ cycleTotalDays > 0 ? `${cycleTotalDays} 天` : '未设置' }} ·
        {{ planConfirmed ? '规划已确认' : '规划未确认' }}
      </div>

      <!-- 真状态行：保存结果 / 必填缺项 / 接口失败，全部就地可见 -->
      <div
        v-if="saveStateLabel"
        class="hint"
        :class="saveState === 'error' ? 'hint--error' : 'hint--ok'"
      >
        {{ saveStateLabel }}
      </div>
      <div v-if="formNotice" class="hint p">{{ formNotice }}</div>
      <div v-if="actionError" class="hint hint--error">{{ actionError }}</div>
      <div
        v-if="generationNotice"
        class="hint"
        :class="{ 'hint--error': Boolean(generationNotice.errorCode) }"
      >
        计划的生成任务 · 状态：{{ runStatusLabel(generationNotice.status) }}
        <template v-if="generationNotice.errorCode">
          ·
          <span :title="`原始错误码：${generationNotice.errorCode} · 任务 ${generationNotice.runId}`">
            {{ errorCodeLabel(generationNotice.errorCode) }}
          </span>
          。本次生成没有产出日历条目——请用「新增条目」手动排期；提示词脚本已保存在计划草稿里，可继续使用。
        </template>
        <template v-else-if="generationNotice.stalled">
          · 30 秒内未跑完。内容条目由本次生成产出，完成前日历不会出现新条目；可稍后刷新本页。
        </template>
        <template v-else>
          · 条目由本次生成产出；跑完会自动刷新日历。
        </template>
      </div>
      <div v-if="confirmProgress" class="hint p">{{ confirmProgress }}</div>

      <!-- 导出真状态：受理 / 导出中 / 完成+下载 / 失败+重试，全部按接口真实状态 -->
      <div
        v-if="exportJob"
        class="hint"
        :class="{ 'hint--error': exportFailed, 'hint--ok': exportCompleted }"
      >
        <template v-if="exportCompleted">
          导出完成 · {{ exportJob.sizeBytes ?? 0 }} 字节（{{ exportFormatLabel(exportJob.format) }}）
          <a
            class="link"
            data-testid="plan-export-download"
            :href="exportJob.downloadUrl ?? undefined"
            target="_blank"
            rel="noopener noreferrer"
          >下载</a>
        </template>
        <template v-else-if="exportJob.recordStatus === 'completed'">
          导出任务已完成，但服务端没有返回下载地址（签名链接可能已过期）。请点「重试」重新生成。
        </template>
        <template v-else-if="exportFailed">
          导出失败：文件没有产出{{ exportJob.errorCode ? `（${errorCodeLabel(exportJob.errorCode)}）` : '' }}。
          <button type="button" class="link" @click="retryExport">重试</button>
        </template>
        <template v-else-if="exportJob.recordId === ''">
          导出已受理（任务状态：{{ exportJob.runStatus === '' ? '已受理' : runStatusLabel(exportJob.runStatus) }}），
          但服务端没有返回导出记录编号，暂时无法查询产物。可稍后重试。
        </template>
        <template v-else-if="exportJob.stalled">
          导出已受理，60 秒内仍未产出文件（当前状态：{{ exportRecordStatusLabel(exportJob.recordStatus) }}）。
          任务可能仍在服务端排队，可稍后刷新或
          <button type="button" class="link" @click="retryExport">重试</button>。
        </template>
        <template v-else>
          导出已受理 · 任务状态：{{ exportJob.runStatus === '' ? '已受理' : runStatusLabel(exportJob.runStatus) }} ·
          产物状态：{{ exportRecordStatusLabel(exportJob.recordStatus) }}
          <template v-if="exportJob.recordStatus === null">，正在查询产物…</template>
          <template v-else-if="exportJob.recordStatus === 'pending'">，文件生成后这里会出现下载链接</template>
        </template>
      </div>

      <!-- 3 / 4：grid-2 只包这两栏 -->
      <div class="grid-2">
        <!-- 左栏：营销目标 -->
        <section class="panel">
          <div class="panel-head">
            <div>
              <h3>营销目标</h3>
              <div class="sub">先选定产品素材，再补充目标要素；必填项留空会提示</div>
            </div>
            <label class="plan-switch">
              <span>当前计划</span>
              <select :value="planId ?? ''" @change="switchPlan(($event.target as HTMLSelectElement).value)">
                <option v-if="plans.length === 0" value="">还没有计划</option>
                <option v-for="item in plans" :key="item.plan_id" :value="item.plan_id">
                  {{ `${item.plan_period} · ${item.audience.slice(0, 14)}` }}
                </option>
              </select>
            </label>
            <button type="button" class="link" @click="planDialogOpen = true">+ 新建计划</button>
          </div>

          <!-- 提取栏：输入框可填（方便先把手上的链接记下来），
               「一键提取」暂无后端能力，按钮禁用并说明原因——不做一个点了没反应的按钮 -->
          <div class="field">
            <label for="plan-extract-link">商品链接提取</label>
            <div class="extract">
              <input
                id="plan-extract-link"
                v-model="extractLink"
                type="text"
                placeholder="粘贴淘宝 / 京东 / 抖音小店商品链接，一键提取主图、360°展示与价格规格"
              />
              <button
                type="button"
                class="btn-ghost btn-sm"
                disabled
                title="链接提取暂未开放"
              >
                填入示例
              </button>
              <button
                type="button"
                class="btn-primary btn-sm"
                disabled
                title="链接提取暂未开放，可先到素材库手动上传素材"
              >
                一键提取
              </button>
            </div>
            <p class="field-note">
              链接提取暂未开放：可以先到素材库手动上传素材与商品图。
            </p>
          </div>

          <!-- 产品素材（多选，来源 GET /asset/assets） -->
          <div class="field">
            <label>产品素材（可多选，与素材库同步）</label>
            <div v-if="assetsQuery.isPending.value" class="muted small">素材加载中…</div>
            <div v-else-if="assets.length === 0" class="muted small">暂无素材，请先在素材库上传</div>
            <div v-else class="chips">
              <button
                v-for="asset in assets"
                :key="asset.asset_id"
                type="button"
                class="chip-btn"
                :class="{ active: form.assetIds.includes(asset.asset_id) }"
                :aria-pressed="form.assetIds.includes(asset.asset_id)"
                @click="toggleAsset(asset.asset_id)"
              >
                {{ assetChipLabel(asset) }}
              </button>
            </div>
            <button type="button" class="link" @click="router.push({ name: 'assets' })">
              去素材库选择 / 上传 →
            </button>
          </div>

          <!-- 7 个必填字段（id 供「返回修改」定位与单测直接取值，label 用 for 关联） -->
          <div class="form-grid">
            <div class="field">
              <label for="plan-stage">产品阶段 <span class="req">*</span></label>
              <select
                id="plan-stage"
                v-model="form.stage"
                class="field-select"
                @change="onStageChange"
              >
                <option value="">未设置</option>
                <option v-for="stage in PRODUCT_STAGE_OPTIONS" :key="stage.value" :value="stage.value">
                  {{ stage.label }}
                </option>
              </select>
              <p class="field-note">产品阶段属于计划的固定属性，改它等于「新建一份计划」。</p>
            </div>
            <div class="field">
              <label for="plan-audience">目标人群 <span class="req">*</span></label>
              <input id="plan-audience" v-model="form.audience" type="text" maxlength="512" @blur="persistForm" />
            </div>
            <div class="field">
              <label for="plan-scene">消费场景 <span class="req">*</span></label>
              <input id="plan-scene" v-model="form.scene" type="text" maxlength="255" @blur="persistForm" />
            </div>
            <div class="field">
              <label for="plan-scene-custom">自定义场景 <span class="req">*</span></label>
              <input id="plan-scene-custom" v-model="form.sceneCustom" type="text" maxlength="255" @blur="persistForm" />
            </div>
            <div class="field">
              <label for="plan-selling">核心卖点 <span class="req">*</span></label>
              <input id="plan-selling" v-model="form.selling" type="text" maxlength="512" placeholder="多个卖点用「、」分隔" @blur="persistForm" />
            </div>
            <div class="field">
              <label for="plan-style">内容风格 <span class="req">*</span></label>
              <input id="plan-style" v-model="form.style" type="text" maxlength="255" @blur="persistForm" />
            </div>
            <div class="field">
              <label for="plan-days">营销周期 <span class="req">*</span></label>
              <input id="plan-days" v-model="form.days" type="number" min="1" max="365" @blur="persistForm" />
            </div>
          </div>

          <!-- 产品图片视图 -->
          <div class="field">
            <label>产品图片视图</label>
            <div class="mini-seg">
              <button
                v-for="option in VIEW_OPTIONS"
                :key="option"
                type="button"
                :class="{ active: form.views === option }"
                @click="setViews(option)"
              >
                {{ option }} 视图
              </button>
            </div>
          </div>

          <!-- 产品价格 / 优惠信息 -->
          <div class="field">
            <label>产品价格 / 优惠信息</label>
            <input
              v-model="form.price"
              type="text"
              maxlength="255"
              placeholder="例如：¥29.9 起 · 第二件半价 · 满 99 减 20"
              @blur="persistForm"
            />
          </div>

          <!-- 平台偏好 -->
          <div class="field">
            <label>平台偏好</label>
            <div class="chips">
              <button
                v-for="platform in PLATFORM_OPTIONS"
                :key="platform.value"
                type="button"
                class="chip-btn"
                :class="{ active: form.platforms.includes(platform.value) }"
                :aria-pressed="form.platforms.includes(platform.value)"
                @click="togglePlatform(platform.value)"
              >
                {{ platform.label }}
              </button>
            </div>
          </div>

          <div class="divider" />
          <div class="small muted">输出包含：可编辑提示词脚本 · 短视频分镜 · 多平台标题与口播文案</div>
        </section>

        <!-- 右栏：提示词脚本 -->
        <section class="panel">
          <div class="panel-head">
            <div>
              <h3>提示词脚本（可编辑）</h3>
              <div class="sub">基于营销目标与所选素材自动生成，可手动微调</div>
            </div>
            <span class="chip" :class="scriptGenerated ? 'g' : 'y'">
              {{ scriptGenerated ? '已生成' : '未生成' }}
            </span>
          </div>

          <div class="script-box">
            <textarea
              v-model="promptScript"
              placeholder="点击「生成提示词脚本」自动生成，或直接在此编辑"
              @blur="persistPromptScript"
            />
            <div class="row">
              <button type="button" class="btn-ghost" @click="generatePromptScript">重新生成</button>
              <span class="spacer" />
              <button
                type="button"
                class="btn-primary"
                data-testid="plan-go-generate"
                :title="
                  firstConfirmedContentId === null
                    ? '还没有已确认的内容条目：将带着当前提示词脚本进入生产页（脚本为空时只打开生产页），需在生产页选定条目后提交'
                    : '带着已确认的内容条目进入生产页'
                "
                @click="goGenerate"
              >
                生成视频和文案 →
              </button>
            </div>
          </div>

          <p class="field-note">
            脚本按上面的营销目标自动整理，可直接修改；修改后会保存到当前计划。
          </p>

          <!-- 配套文案（原型 renderCopySection / buildScriptCopy）：与成片匹配的多平台标题 / 简介 -->
          <div v-if="scriptCopy.length > 0" class="copy-section" data-testid="plan-copy-section">
            <div class="divider"></div>
            <div class="small muted" style="margin-bottom: 8px">配套文案</div>
            <div v-for="copy in scriptCopy" :key="copy.plat" class="copy-card">
              <b>{{ copy.plat }} · {{ copy.title }}</b>
              <p>{{ copy.body }}</p>
            </div>
          </div>
        </section>
      </div>

      <!-- 5 / 6：内容日历（独立 panel，不在 grid-2 里） -->
      <section class="panel mt">
        <div class="panel-head">
          <div>
            <h3>内容日历</h3>
            <div class="sub">
              共 {{ items.length }} 条 · 覆盖 {{ cycleTotalDays > 0 ? cycleTotalDays : 0 }} 天 · 拖拽可调整排期
            </div>
          </div>
          <div class="row">
            <span class="chip" :class="planConfirmed ? 'g' : 'y'">
              {{ planConfirmed ? '已确认' : '草稿' }}
            </span>
            <div class="week-nav">
              <button
                type="button"
                class="btn-ghost btn-sm"
                :disabled="weekIndex === 0"
                title="上一周"
                @click="weekIndex = Math.max(0, weekIndex - 1)"
              >
                ‹
              </button>
              <span class="small muted">
                {{ cycleTotalDays > 0 ? `第 ${weekIndex * 7 + 1}-${Math.min(cycleTotalDays, weekIndex * 7 + 7)} 天` : '周期未设置' }}
              </span>
              <button
                type="button"
                class="btn-ghost btn-sm"
                :disabled="weekIndex + 1 >= totalWeeks"
                title="下一周"
                @click="weekIndex = Math.min(totalWeeks - 1, weekIndex + 1)"
              >
                ›
              </button>
            </div>
          </div>
        </div>

        <States v-if="itemsQuery.isPending.value" kind="loading" />

        <States
          v-else-if="itemsError"
          kind="error"
          :title="itemsError.message"
          :trace-id="itemsError.traceId"
          retryable
          @retry="itemsQuery.refetch()"
        />

        <div v-else-if="weekDays.length === 0" class="muted small">
          计划的营销周期还没设置，无法按天排布日历。
          可在「营销周期」里补一个天数后保存。
        </div>

        <div v-else class="calendar">
          <div
            v-for="slot in weekDays"
            :key="slot.no"
            class="day"
            :class="{ over: dropTargetDate === slot.date }"
            :data-day="slot.no"
            @dragover.prevent="dropTargetDate = slot.date"
            @dragleave="dropTargetDate = null"
            @drop.prevent="slot.date && onDrop(slot.date)"
          >
            <b>第 {{ slot.no }} 天</b>
            <div
              v-for="item in itemsOfDay(slot.date)"
              :key="item.content_id"
              class="cal-card"
              :class="{ done: isItemConfirmed(item) }"
              :draggable="!dndDisabledReason"
              :data-content-id="item.content_id"
              :title="dndDisabledReason"
              @click="selectContent(item.content_id)"
              @dragstart="onDragStart($event, item)"
              @dragend="onDragEnd"
            >
              {{ item.title ?? '未命名内容' }}
              <small>{{ contentTypeLabel(item.content_type) }} · {{ itemStatusLabel(item.status) }}</small>
              <small :title="'平台跟随计划里选择的平台偏好'">{{ planPlatformsLabel }}</small>
            </div>
            <!-- 每一天下面都能加条目（原型 `SparkRise(2).html:1497`），不只是第 6 天 -->
            <button
              v-if="slot.date"
              type="button"
              class="link"
              :disabled="!canEditContent"
              :title="contentReason"
              :aria-label="`在第 ${slot.no} 天（${slot.date}）新增条目`"
              @click="openAddDialog(slot.date)"
            >
              + 添加
            </button>
          </div>
        </div>

        <!-- 品牌禁用词：本地前置提示（不是服务端合规结论） -->
        <div
          v-if="compliance.hit"
          class="hint hint--error plan-compliance"
          role="alert"
          data-testid="plan-compliance-alert"
        >
          <strong>违规内容：命中 {{ complianceHits }} 个品牌禁用词</strong>
          <ul class="plan-compliance__list">
            <li v-for="word in compliance.zh" :key="`zh-${word}`">中文禁用词「{{ word }}」（子串命中）</li>
            <li v-for="word in compliance.en" :key="`en-${word}`">英文禁用词「{{ word }}」（词边界命中）</li>
          </ul>
          <p class="plan-compliance__note">
            这里只做本地禁用词提示，不是服务端合规结论。服务端合规检查走
            AI-06 异步受理，当前缺服务端定价，提交会返回 503 E0011。
          </p>
          <div class="row">
            <button type="button" class="btn-ghost btn-sm" data-testid="plan-compliance-back" @click="focusViolationField">
              返回修改
            </button>
            <RouterLink
              class="btn-ghost btn-sm"
              data-testid="plan-compliance-brands"
              :to="brandArchiveLink"
            >
              去品牌档案
            </RouterLink>
          </div>
        </div>
        <p v-else-if="complianceAvailability === 'unavailable'" class="field-note" data-testid="plan-compliance-unavailable">
          未找到当前品牌档案，禁用词提示不可用（这不代表内容合规；服务端合规检查是另一条链路）。
          可在
          <!--
            这里用按钮 + 受控跳转，不用 `<RouterLink>`：本页在单测里可以
            **不带 router** 挂载（`fe03d-plan-rebuild.spec.ts`），而 `RouterLink`
            在无 router 时会在 setup 阶段抛 `Cannot read properties of undefined
            (reading 'resolve')`，把整页渲染带崩。空态提示不值得冒这个风险。
          -->
          <button type="button" class="link" @click="openBrandArchive">品牌档案</button>
          里先建立档案并维护禁用词。
        </p>
        <p v-else-if="complianceAvailability === 'error'" class="field-note field-note--error" :title="brandsError?.code ?? undefined">
          禁用词提示读取失败：{{ brandsError?.message ?? errorCodeLabel(null) }}。这只是本地提示读不到，不影响生成与确认本身。
        </p>
        <p v-else-if="complianceAvailability === 'loading'" class="field-note">
          正在读取品牌禁用词…
        </p>

        <!-- 服务端合规判定（AI-06）：只有这里的 decision 才是结论 -->
        <div
          v-if="serverCompliance.phase !== 'idle'"
          class="hint plan-compliance"
          :class="serverComplianceTone"
          :role="serverComplianceRejected ? 'alert' : 'status'"
          :title="serverComplianceTooltip"
          data-testid="plan-server-compliance"
          :data-phase="serverCompliance.phase"
        >
          <strong>{{ serverComplianceTitle }}</strong>
          <ul v-if="serverComplianceViolations.length" class="plan-compliance__list">
            <li
              v-for="violation in serverComplianceViolations"
              :key="violation.violation_id"
              :data-rule-id="violation.rule_id"
            >
              规则 {{ violation.rule_id }}：{{ violation.safe_message }}
              <template v-if="violation.remediation">（建议：{{ violation.remediation }}）</template>
            </li>
          </ul>
          <p class="plan-compliance__note">{{ serverComplianceNote }}</p>
        </div>

        <div class="board-actions">
          <button
            type="button"
            class="btn-ghost btn-sm"
            :disabled="!canEditContent"
            :title="contentReason"
            @click="openAddDialog()"
          >
            新增条目
          </button>
          <button
            type="button"
            class="btn-ghost btn-sm"
            data-testid="plan-export-batch"
            :disabled="Boolean(exportDisabledReason) || exportSubmitting"
            :title="exportDisabledReason"
            @click="openExportDialog(true)"
          >
            批量导出
          </button>
          <span class="spacer" />
          <button
            type="button"
            class="btn-primary btn-sm"
            :disabled="Boolean(confirmDisabledReason) || confirming"
            :title="confirmDisabledReason"
            @click="confirmPlanAndProduce"
          >
            {{ confirming ? '确认中…' : '确认规划并进入生产' }}
          </button>
        </div>

        <p v-if="exportDisabledReason" class="field-note">{{ exportDisabledReason }}</p>
        <p v-else class="field-note">
          导出由服务端生成文件：提交后先显示「已受理」，任务跑完才出现下载按钮。
          批量导出与单个导出方式一致，一次导出一个格式。
        </p>
      </section>
    </template>

    <!-- 脚本编辑抽屉：点日历卡片打开（恢复上一轮丢掉的编辑入口） -->
    <Dialog v-model:open="drawerOpen" class="plan-drawer" :title="`编辑脚本 · ${selectedContent?.title ?? '未命名内容'}`">
      <div v-if="selectedContent" class="drawer">
        <p class="field-note">
          改动只影响这一条内容项：新增修订不会重排其它日历条目（原型会把全部条目重置为草稿，这里不复刻）。
        </p>

        <section class="drawer-schedule">
          <h4>排期与类型</h4>
          <div class="drawer-grid">
            <label class="sr-field">
              <span class="sr-field__label">日期</span>
              <input v-model="scheduleForm.date" class="sr-input" type="date" />
            </label>
            <label class="sr-field">
              <span class="sr-field__label">类型</span>
              <select v-model="scheduleForm.type" class="sr-input">
                <option v-for="type in CONTENT_TYPE_OPTIONS" :key="type.value" :value="type.value">
                  {{ type.label }}
                </option>
              </select>
            </label>
            <label class="sr-field drawer-grid__wide">
              <span class="sr-field__label">标题</span>
              <input v-model="scheduleForm.title" class="sr-input" type="text" maxlength="255" />
            </label>
          </div>
          <p v-if="scheduleError" class="field-note field-note--error">{{ scheduleError }}</p>
          <div class="row">
            <Button
              :loading="savingSchedule"
              :disabled="!canManage || !scheduleDirty"
              :disabled-reason="!canManage ? manageReason : !scheduleDirty ? '排期没有改动' : undefined"
              @click="saveSchedule"
            >
              保存排期
            </Button>
          </div>
        </section>

        <!--
          `/script` 独立页（`ScriptPage.vue`，856 行）功能最全：完整分镜 + 修订历史 +
          确认/回退。但它需要 `?content_id=`，而**全仓原本没有任何链接指向它**，
          只能手输 URL —— 一个做完的页面用户到不了。这里补上唯一入口。
        -->
        <p v-if="selectedContent" class="small muted" style="margin-top: 10px">
          需要完整分镜与修订历史？
          <RouterLink class="link" :to="{ name: 'script', query: { content_id: selectedContent.content_id } }">
            在脚本页打开
          </RouterLink>
        </p>

        <ScriptEditor
          :content="selectedContent"
          :can-edit="canManage"
          @changed="onContentChanged"
          @dirty-change="(value: boolean) => (scriptDirty = value)"
        />
      </div>

      <template #footer>
        <div class="row">
          <span class="spacer" />
          <button type="button" class="btn-ghost" @click="closeDrawer">关闭</button>
        </div>
      </template>
    </Dialog>

    <!-- 新增条目 -->
    <Dialog v-model:open="addDialogOpen" title="新增内容条目">
      <div class="drawer">
        <p class="field-note">
          新增的是草稿条目：不伪造确认、也不会触发生成。脚本以修订形式单独创建。
        </p>
        <label class="sr-field">
          <span class="sr-field__label">排期日期</span>
          <input v-model="addDraft.date" class="sr-input" type="date" />
        </label>
        <label class="sr-field">
          <span class="sr-field__label">类型</span>
          <select v-model="addDraft.type" class="sr-input">
            <option v-for="type in CONTENT_TYPE_OPTIONS" :key="type.value" :value="type.value">
              {{ type.label }}
            </option>
          </select>
        </label>
        <label class="sr-field">
          <span class="sr-field__label">标题（可空）</span>
          <input v-model="addDraft.title" class="sr-input" type="text" maxlength="255" />
        </label>
        <p v-if="addError" class="field-note field-note--error">{{ addError }}</p>
      </div>

      <template #footer>
        <div class="row">
          <Button
            variant="primary"
            :loading="addSaving"
            :disabled="!addDraft.date"
            :disabled-reason="addDraft.date ? undefined : '必须选一个排期日期'"
            @click="submitAdd"
          >
            创建
          </Button>
          <button type="button" class="btn-ghost" @click="addDialogOpen = false">取消</button>
        </div>
      </template>
    </Dialog>

    <!-- 导出：先选格式（只有两种有渲染器），提交后只显示「已受理」 -->
    <Dialog v-model:open="exportDialogOpen" title="导出计划">
      <div class="drawer">
        <p class="field-note">
          提交后返回的只是「已受理」：文件由服务端生成，跑完才会出现下载按钮。
        </p>
        <label class="sr-field">
          <span class="sr-field__label">文件格式</span>
          <select
            class="sr-input"
            data-testid="plan-export-format"
            :value="exportFormatChoice"
            @change="exportFormatChoice = ($event.target as HTMLSelectElement).value as ExportFormat"
          >
            <option v-for="option in EXPORT_FORMATS" :key="option.value" :value="option.value">
              {{ option.label }}
            </option>
          </select>
        </label>
        <p class="field-note">{{ exportDialogNote }}</p>
        <p class="field-note">当前计划：{{ plan?.plan_period || '未设置周期' }} · {{ plan?.audience || '未填写受众' }}</p>
      </div>

      <template #footer>
        <div class="row">
          <Button
            variant="primary"
            :loading="exportSubmitting"
            :disabled="exportSubmitting"
            data-testid="plan-export-submit"
            @click="submitExport(exportFormatChoice, exportBatch)"
          >
            开始导出
          </Button>
          <button type="button" class="btn-ghost" @click="exportDialogOpen = false">取消</button>
        </div>
      </template>
    </Dialog>

    <!-- 新建计划 -->
    <Dialog v-model:open="planDialogOpen" title="新建营销计划">
      <div class="drawer">
        <label class="sr-field">
          <span class="sr-field__label">产品阶段</span>
          <select v-model="planDraft.product_stage" class="sr-input">
            <option v-for="stage in PRODUCT_STAGE_OPTIONS" :key="stage.value" :value="stage.value">
              {{ stage.label }}
            </option>
          </select>
        </label>
        <label class="sr-field">
          <span class="sr-field__label">受众</span>
          <input v-model="planDraft.audience" class="sr-input" type="text" maxlength="512" />
        </label>
        <label class="sr-field">
          <span class="sr-field__label">卖点（换行或逗号分隔）</span>
          <textarea v-model="planDraft.selling_points" class="sr-input" rows="3" />
        </label>
        <label class="sr-field">
          <span class="sr-field__label">计划周期</span>
          <input
            v-model="planDraft.plan_period"
            class="sr-input"
            type="text"
            maxlength="512"
            placeholder="如 2026-12-01..2026-12-31"
          />
        </label>
        <p v-if="planError" class="field-note field-note--error">{{ planError }}</p>
      </div>

      <template #footer>
        <div class="row">
          <Button
            variant="primary"
            :loading="planSaving"
            :disabled="!planDraftValid"
            :disabled-reason="planDraftValid ? undefined : '阶段/受众/卖点/周期都是必填'"
            @click="submitPlan"
          >
            创建
          </Button>
          <button type="button" class="btn-ghost" @click="planDialogOpen = false">取消</button>
        </div>
      </template>
    </Dialog>
  </div>
</template>

<style scoped>
/*
 * 品牌禁用词告警块（本地提示）。
 *
 * 只补三个内部元素：清单、说明句、按钮行。配色全部走语义令牌
 * （`--sr-color-danger` / `--sr-color-text-muted`），不写任何硬编码色值——
 * 与 `.sr-plan .hint--error` 同色族，避免「同一个警告两种红」。
 */
.plan-compliance {
  margin-top: 14px;
}

.plan-compliance__list {
  margin: 6px 0 0;
  padding-left: 18px;
  font-size: 11.5px;
  line-height: 1.7;
}

.plan-compliance__note {
  margin: 6px 0 8px;
  font-size: 11px;
  color: var(--sr-color-text-muted);
}

.plan-compliance .row {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

/* `.link` 没有全局 disabled 样式，只读角色下 cursor:pointer 会让人以为点得动 */
.day .link:disabled {
  color: var(--sr-color-text-muted);
  cursor: not-allowed;
  text-decoration: none;
}
</style>
