<script setup lang="ts">
/**
 * P-001 首页 —— 按原型 `docs/materials/SparkRise(2).html:1229-1242` 重做。
 *
 * 原型结构（顺序不能变）：
 *   首次引导条 → 工作台四卡 → 3 个 tab 分段器 → tab 内容（video/plan/viral）
 *   → 全部工具 7 卡 → V1.0 路线 4 卡
 *
 * ## 哪些是真数据、哪些是「拿不到就显示 —」
 *
 * 原型这四个数字来自页面内存里的假 state。真实实现里**没有工作台聚合接口**
 * （已知缺口 P0-4），所以逐个接口去拉：
 * - 待确认规划：`GET /plan/plans` 里 `status === 'draft'` 的条数
 * - 待发布内容：`GET /distribution/publish-tasks` 的 `summary.by_status`
 *   里 `queued + publishing`（summary 是聚合值，不受单页 limit 影响）
 * - 数据报告：`GET /insight/metric-observations` 有没有数据（有没有 = 1/0）
 * - 生成中任务：`GET /production/generation-tasks` 的 `summary.by_status.generating`
 *   （FE-P04-01 已补聚合；拿不到仍显示 `—`，不显示 0）
 *
 * ## 为什么品牌列表直接写 `api.get` 而不是 import `pages/brands/api`
 *
 * 依赖方向是 app → pages → features → shared（`23` §1），**page 不能 import page**。
 * 品牌读取目前只有一个页内封装，没有 feature 层模块，所以这里按同一路径
 * 直连 `api`，并在下面注明后端契约出处。写入仍只走 `/ai/brands`（本页不写）。
 */
import { computed, reactive, ref, watch } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { useQuery } from '@tanstack/vue-query'

import { api } from '@/app/providers/http'
import { useSessionStore } from '@/app/providers/session'
import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { ApiError } from '@/shared/api/errors'
import { CAPABILITY } from '@/shared/api/types'
import type {
  AssetView,
  BrandView,
  BusinessNodeView,
  ContentItemView,
  MetricObservationList,
  Page,
} from '@/shared/api/types'
import { listContentItems, listPlans } from '@/features/plan-calendar/api'
import { assetDisplayName, contentTypeLabel, itemStatusLabel } from '@/features/plan-calendar/labels'
import { listPublishTasks } from '@/features/schedule-publish'
import { listRecentGenerationTasks } from '@/features/submit-generation/api'
import { errorCodeLabel } from '@/shared/lib/errorLabels'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'
import { RAIL_ICONS } from '@/app/layouts/railIcons'

const router = useRouter()
const session = useSessionStore()
const context = useContextStore()

/**
 * 未登录首页（`/` 的公开形态）用的就是**这一个**组件。
 *
 * 为什么不另写一份 LandingPage：用户要的首页就是这张工作台首页，另写一份
 * 只会分叉（新功能加了一边忘了另一边）。所以 `visitor` 只做三件事：
 * 1. 所有会请求客户数据的查询本来就有 `session.authenticated` 开关 → 保持关闭
 * 2. 所有「进工作台」的动作改成去登录（`returnTo` 带回原目标路径）
 * 3. 页面顶部补一条顶栏：品牌 + 「登录 / 注册」
 */
const props = withDefaults(defineProps<{ visitor?: boolean }>(), { visitor: false })
const isVisitor = computed(() => props.visitor)

// ---------------------------------------------------------------------------
// 原型静态数据（`SparkRise(2).html:441-459`，**逐字抄入，未编造**）
// ---------------------------------------------------------------------------

interface ModuleCard {
  id: string
  no: string
  name: string
  desc: string
  c1: string
  c2: string
  icon: string
}

const MODULES: readonly ModuleCard[] = [
  { id: 'assets', no: '01', name: '品牌素材背景库', desc: '品牌档案、素材上传与 AI 打标、RAG 向量库', c1: '#ff9a5b', c2: '#ff5f6d', icon: 'assets' },
  { id: 'plan', no: '02', name: '营销策略与内容规划', desc: '目标表单、选题矩阵、内容日历与脚本分镜', c1: '#7b61ff', c2: '#6c4cf6', icon: 'plan' },
  { id: 'generate', no: '03', name: '内容生产引擎', desc: '纯 AI 生成、实拍混剪、画幅与配音配置', c1: '#ff6ba8', c2: '#a54dff', icon: 'produce' },
  { id: 'edit', no: '04', name: '内容自定义编辑', desc: '时间轴剪辑、单镜头局部重生成、版本对比', c1: '#3fc1a0', c2: '#2f8fe6', icon: 'edit' },
  { id: 'publish', no: '05', name: '内容分发', desc: '多平台文案适配、定时发布与素材导出', c1: '#ffb34d', c2: '#ff715b', icon: 'publish' },
  { id: 'data', no: '06', name: '数据回流与 AI 分析', desc: '指标看板、素材报告与迭代建议回流', c1: '#4facfe', c2: '#6c4cf6', icon: 'data' },
  { id: 'viral', no: '07', name: '爆款仿写 Agent', desc: '爆款拆解、品牌适配仿写、一键进入生产', c1: '#ff5f6d', c2: '#b337ff', icon: 'viral' },
]

/**
 * 提示词卡片区的底色盘：**纯视觉**，不承载任何业务字段。
 * 原型这里是一组写死的 8 条 mock 卡片（含假播放量），用户要求内容读库，
 * 所以卡片数据来自当前计划的日历条目（见 `galleryList`），只有底色由序号决定。
 */
const TILE_ART = [
  'linear-gradient(150deg,#d9b38c,#8b5a3c 55%,#3b2418)',
  'linear-gradient(150deg,#b8d8ff,#5a7fd6 60%,#243b7a)',
  'linear-gradient(150deg,#ffd4b8,#ff7f6e 55%,#a72f4d)',
  'linear-gradient(150deg,#d8d5ff,#8e83e8 60%,#3d357d)',
  'linear-gradient(150deg,#c8f0dd,#5db894 60%,#1c5a48)',
  'linear-gradient(150deg,#2c2c4a,#6c4cf6 55%,#ff6ba8)',
  'linear-gradient(150deg,#ffe9c9,#f3b56b 60%,#9d5c25)',
  'linear-gradient(150deg,#ffc7d9,#e45b8e 60%,#762550)',
] as const

const TABS = [
  { id: 'video', label: '创作视频' },
  { id: 'plan', label: '营销规划' },
  { id: 'viral', label: '爆款仿写' },
] as const

const ROADMAP = [
  { title: '多项目多客户管理', desc: '按项目/客户隔离品牌资产与任务', icon: 'assets' },
  { title: '多席位权限管理', desc: '管理员/策划/剪辑/只读四类角色', icon: 'settings' },
  { title: '爆款视频仿写', desc: '脚本仿写延伸至成片生产', icon: 'viral' },
  { title: '完整在线剪辑台', desc: '素材替换、局部重生成与版本对比', icon: 'edit' },
] as const

const IMPORT_TABS = [
  { id: 'link', label: '爆款链接', hint: '粘贴抖音 / 小红书 / 视频号爆款链接，自动解析结构与文案' },
  { id: 'video', label: '上传视频', hint: '上传爆款视频文件，自动识别画面、字幕与节奏' },
  { id: 'text', label: '粘贴文案', hint: '粘贴爆款口播文案与标题，直接进行结构拆解' },
] as const

const PLAN_FIELDS = [
  { key: 'stage', label: '产品阶段' },
  { key: 'audience', label: '目标人群' },
  { key: 'scene', label: '营销场景' },
  { key: 'selling', label: '核心卖点' },
  { key: 'style', label: '内容风格' },
  { key: 'days', label: '营销周期' },
] as const

const STRUCTURE_ITEMS = [
  { title: '前 3 秒钩子', desc: '反问 + 具体场景' },
  { title: '叙事节奏', desc: '痛点 → 反差 → 解决 → 共鸣' },
  { title: '卖点表达', desc: '后置出现，弱营销痕迹' },
  { title: '镜头逻辑', desc: '6 镜头 / 30 秒' },
] as const

// ---------------------------------------------------------------------------
// 本地交互状态（原型 state.homeTab / genMode / genRatio / category …）
// ---------------------------------------------------------------------------

const homeTab = ref<'video' | 'plan' | 'viral'>('video')
const prompt = ref('')
const genMode = ref<'pure' | 'mix'>('pure')
const genRatio = ref<'9:16' | '3:4' | '16:9' | '1:1'>('9:16')
const genVoice = ref('自然女声')
const genBgm = ref('轻快氛围')
const category = ref<string>('全部')
const viralTab = ref<'link' | 'video' | 'text'>('link')

const RATIOS = ['9:16', '3:4', '16:9', '1:1'] as const
const VOICES = ['自然女声', '沉稳男声', '活力少女', '原声保留'] as const
const BGMS = ['轻快氛围', '科技感', '温暖治愈', '无 BGM'] as const

const planForm = reactive<Record<string, string>>({
  stage: '',
  audience: '',
  scene: '',
  selling: '',
  style: '',
  days: '',
})

// ---------------------------------------------------------------------------
// 参考素材抽屉（原型「+ 参考素材 0 / 12」要能就地选完，不把人踢去 /assets）
// ---------------------------------------------------------------------------

/** 原型「0 / 12」就是上限 12 张参考素材，写常量便于测试与文案共用。 */
const MAX_REFERENCE_ASSETS = 12

const assetDrawerOpen = ref(false)
/** 已选素材 id（顺序 = 用户点选顺序，提交时原样带走）。 */
const selectedAssetIds = ref<string[]>([])

/**
 * 素材列表：`GET /api/v1/asset/assets`（与 `/assets` 页同一条接口与参数口径）。
 *
 * `library_id` 是**必填**（后端缺它就是 400，素材是「库内」实体）。所以
 * 没选库时不发请求，抽屉里如实说「没有素材库」，不是留一片空白。
 */
const referenceAssetsQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'asset', 'assets', 'home-reference', session.libraryId)),
  queryFn: ({ signal }) =>
    api.get<Page<AssetView>>('/api/v1/asset/assets', {
      query: { library_id: session.libraryId ?? undefined, limit: 50 },
      signal,
    }),
  enabled: computed(() => session.authenticated && Boolean(session.libraryId)),
})

const referenceAssets = computed<AssetView[]>(() => referenceAssetsQuery.data.value?.items ?? [])

const referenceAssetsError = computed<ApiError | null>(() => {
  const value = referenceAssetsQuery.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})

/** 已选素材的展示信息：列表里找不到（换库 / 未加载）就只显示 id 后缀。 */
const selectedAssets = computed(() =>
  selectedAssetIds.value.map((assetId) => {
    const found = referenceAssets.value.find((asset) => asset.asset_id === assetId)
    return {
      assetId,
      label: found ? assetDisplayName(found) : `素材 ${assetId.slice(0, 8)}`,
    }
  }),
)

const referenceAtLimit = computed(() => selectedAssetIds.value.length >= MAX_REFERENCE_ASSETS)

function openAssetDrawer(): void {
  if (isVisitor.value) {
    go('/generate')
    return
  }
  assetDrawerOpen.value = true
}

function isAssetSelected(assetId: string): boolean {
  return selectedAssetIds.value.includes(assetId)
}

/** 多选：再点一次取消；已到 12 张时不再加（按钮上同时给禁用原因）。 */
function toggleReferenceAsset(assetId: string): void {
  const index = selectedAssetIds.value.indexOf(assetId)
  if (index >= 0) {
    selectedAssetIds.value.splice(index, 1)
    return
  }
  if (referenceAtLimit.value) {
    return
  }
  selectedAssetIds.value.push(assetId)
}

function removeReferenceAsset(assetId: string): void {
  const index = selectedAssetIds.value.indexOf(assetId)
  if (index >= 0) {
    selectedAssetIds.value.splice(index, 1)
  }
}


/** 点画廊卡片 = 把这条内容的标题当提示词（原型 `data-action="usePrompt"`）。 */
function usePrompt(item: ContentItemView): void {
  prompt.value = `${item.title ?? '未命名内容'}，${contentTypeLabel(item.content_type)}，品牌调性一致，竖屏 9:16`
}

/**
 * 「创作 →」当前**只负责把输入带到 `/generate`**。
 * 真正的报价 / 建任务 / 轮询在生成的工单里做，这里不伪造提交结果。
 *
 * `asset_ids` 用逗号分隔传（与 `plan` 域 `custom_fields.asset_ids` 的数组语义
 * 一致，query 只能放字符串）。`/generate` 目前还没有消费这个参数——见
 * `deliverables/07-工作日志.md` 对应 WL 的「遗留」。
 */
function createVideo(): void {
  if (isVisitor.value) {
    go('/generate')
    return
  }
  router.push({
    path: '/generate',
    query: {
      prompt: prompt.value || undefined,
      genMode: genMode.value,
      genRatio: genRatio.value,
      asset_ids: selectedAssetIds.value.length > 0 ? selectedAssetIds.value.join(',') : undefined,
    },
  })
}

/**
 * 「生成内容日历 →」：把首页「快速开始」填的 6 个值带到 `/plan`。
 *
 * 原来这里只 `push('/plan')`，用户填的 6 个字段全丢——主创作路径的第一步
 * 就白填了。空值不进 query（避免给规划页一堆 `key=` 的空串）。
 * 规划页只**预填成草稿**，不自动建计划、不自动提交（见 `PlanningPage.vue`
 * 的 `applyHomePrefill`）。
 */
function generatePlan(): void {
  if (isVisitor.value) {
    go('/plan')
    return
  }
  const query: Record<string, string> = { from: 'home' }
  for (const field of PLAN_FIELDS) {
    const value = (planForm[field.key] ?? '').trim()
    if (value !== '') {
      query[field.key] = value
    }
  }
  router.push({ name: 'plan', query })
}

/** 未登录时任何「进工作台」的动作都先去登录，并把原目标路径带在 returnTo 上。 */
function go(path: string): void {
  if (isVisitor.value) {
    router.push({ path: '/login', query: { returnTo: path } })
    return
  }
  router.push(path)
}

// ---------------------------------------------------------------------------
// 数据：品牌（引导条显隐 + 提示条里的品牌名）
// ---------------------------------------------------------------------------

/** 后端契约：`GET /api/v1/asset/brands`（`asset/api/routes/brands.py`）。 */
const BRANDS_PATH = '/api/v1/asset/brands'

const brandsQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'asset', 'brands', 'home')),
  queryFn: ({ signal }) =>
    api.get<Page<BrandView>>(BRANDS_PATH, {
      query: { library_id: session.libraryId ?? undefined, limit: 50 },
      signal,
    }),
  /**
   * 必须等 `library_id` 就绪再查：后端缺 `library_id` 直接 400
   * （品牌是「库内」实体，没有库就没有品牌列表可读）。
   */
  enabled: computed(() => session.authenticated && Boolean(session.libraryId)),
})

const brands = computed(() => brandsQuery.data.value?.items ?? [])

/** 业务节点（取品牌节点的 display_name 当展示名；BrandView 没有 name 字段）。 */
const nodesQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'asset', 'business-nodes', 'home', session.libraryId)),
  queryFn: ({ signal }) =>
    api.get<Page<BusinessNodeView>>('/api/v1/asset/business-nodes', {
      query: { library_id: session.libraryId ?? undefined, limit: 200 },
      signal,
    }),
  enabled: computed(() => session.authenticated && Boolean(session.libraryId)),
})
const nodes = computed<BusinessNodeView[]>(() => nodesQuery.data.value?.items ?? [])
/**
 * 品牌展示名：档案里没有「名字」字段（`brand_id` 就是业务树节点 id），
 * 与品牌管理页（`BrandsPage.vue:379`）保持同一优先级：
 * `slogan → industry → brand_id`。全都没有时才说「未建立」。
 */
const brandName = computed(() => {
  const brand = brands.value[0]
  if (!brand) return '未建立品牌档案'
  // 品牌展示名 = 业务节点 display_name（与品牌管理页 / 顶栏同源）；档案本身没有 name 列，
  // 不能把 brand_id 当名字让用户看到内部 id。
  const nodeName = nodes.value.find((node) => node.node_id === brand.brand_id)?.display_name?.trim()
  if (nodeName) return nodeName
  const ruleName = brand.logo_rules?.name
  if (typeof ruleName === 'string' && ruleName.trim() !== '') return ruleName.trim()
  return '品牌 1'
})
/** 有品牌就隐藏引导条；查询还没回来 / 失败时也不弹（避免误判「没建档案」）。未登录不弹。 */
const showOnboard = computed(
  () =>
    !isVisitor.value &&
    !brandsQuery.isPending.value &&
    !brandsQuery.error.value &&
    brands.value.length === 0,
)

// ---------------------------------------------------------------------------
// 数据：规划（待确认条数 + 本周预览）
// ---------------------------------------------------------------------------

const canPlan = computed(() => session.hasCapability(CAPABILITY.PLAN_MANAGE))

const plansQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'plan', 'plans', 'home')),
  queryFn: ({ signal }) => listPlans(signal),
  enabled: computed(() => session.authenticated && canPlan.value),
})

const plans = computed(() => plansQuery.data.value ?? [])
const draftPlanCount = computed(() => plans.value.filter((p) => p.status === 'draft').length)
const firstPlan = computed(() => plans.value[0] ?? null)

/**
 * 本周预览窗口：今天起 7 天，取前 4 天渲染（原型是 4 列 `第 1-4 天`）。
 * 日期按本地时区算，不解析服务端时区——`schedule_date` 本身就是日期串。
 */
function isoDate(offsetDays: number): string {
  const d = new Date()
  d.setDate(d.getDate() + offsetDays)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

const previewFrom = computed(() => isoDate(0))
const previewTo = computed(() => isoDate(6))
const previewDays = [1, 2, 3, 4].map((day) => ({ day, date: isoDate(day - 1) }))

const previewQuery = useQuery({
  queryKey: computed(() => [
    ...scopedQueryKey(context.scopeKey, 'plan', 'home-preview'),
    firstPlan.value?.plan_id ?? '-',
    previewFrom.value,
    previewTo.value,
  ]),
  queryFn: ({ signal }) =>
    listContentItems(
      { planId: firstPlan.value!.plan_id, from: previewFrom.value, to: previewTo.value },
      signal,
    ),
  enabled: computed(() => session.authenticated && canPlan.value && Boolean(firstPlan.value)),
})

const previewItems = computed<ContentItemView[]>(() => previewQuery.data.value ?? [])
const previewCount = computed(() => previewItems.value.length)

/**
 * 提示词卡片区 = 当前计划的**真实日历条目**（`PL-09`，就是上面已经取回的
 * `previewItems`，不额外发请求）。原型那 8 张卡片是写死的 mock（含假播放量），
 * 用户要求读库：没有条目就是空的，绝不摆假卡片。
 */
const galleryList = computed(() => {
  const items = previewItems.value
  return category.value === '全部'
    ? items
    : items.filter((item) => contentTypeLabel(item.content_type) === category.value)
})

/** 分类条只列**真实出现过**的内容类型（原型那 6 个分类同样是 mock）。 */
const galleryCategories = computed(() => {
  const labels = previewItems.value.map((item) => contentTypeLabel(item.content_type))
  return ['全部', ...Array.from(new Set(labels))]
})

function itemsOfDay(date: string): ContentItemView[] {
  return previewItems.value.filter((item) => item.schedule_date === date)
}

/** 有榜首个计划就把营销目标带进「快速开始」，用户不用重填。 */
function applyPlanPrefill(): void {
  const plan = firstPlan.value
  if (!plan) return
  planForm.stage = plan.product_stage ?? ''
  planForm.audience = plan.audience ?? ''
  planForm.scene = (plan.scenes ?? []).join(' / ')
  planForm.selling = (plan.selling_points ?? []).join(' / ')
  planForm.style = String((plan.content_style ?? {}).tone ?? '')
  planForm.days = plan.plan_period ?? ''
}

// ---------------------------------------------------------------------------
// 数据：发布（待发布内容数）
// ---------------------------------------------------------------------------

const canPublish = computed(() => session.hasCapability(CAPABILITY.PUBLISH))

const publishQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'distribution', 'publish-tasks', 'home')),
  queryFn: ({ signal }) => listPublishTasks({ limit: 50 }, signal),
  enabled: computed(() => session.authenticated && canPublish.value),
})

const pendingPublishCount = computed(() => {
  const byStatus = publishQuery.data.value?.summary.by_status
  if (!byStatus) return null
  return (byStatus.queued ?? 0) + (byStatus.publishing ?? 0)
})

// ---------------------------------------------------------------------------
// 数据：数据报告（IN-04 观测有没有数据）
// ---------------------------------------------------------------------------

const canViewData = computed(() => session.hasCapability(CAPABILITY.DATA_VIEW_EXPORT))

const observationsQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'insight', 'home-observations')),
  queryFn: ({ signal }) =>
    api.get<MetricObservationList>('/api/v1/insight/metric-observations', {
      query: { limit: 1 },
      signal,
    }),
  enabled: computed(() => session.authenticated && canViewData.value),
})

const hasReport = computed(() => (observationsQuery.data.value?.items?.length ?? 0) > 0)

// ---------------------------------------------------------------------------
// 生成任务聚合（FE-P04-01：首页工作台「生成中任务」计数）
// ---------------------------------------------------------------------------

const canEdit = computed(() => session.hasCapability(CAPABILITY.CONTENT_EDIT))

const generationTasksQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'production', 'home-generating-tasks')),
  queryFn: ({ signal }) => listRecentGenerationTasks({ limit: 50 }, signal),
  enabled: computed(() => session.authenticated && canEdit.value),
})

const generatingCount = computed(() => generationTasksQuery.data.value?.summary?.by_status?.generating ?? null)

// ---------------------------------------------------------------------------
// 工作台四卡
// ---------------------------------------------------------------------------

interface WorkbenchCard {
  label: string
  value: string
  action: string
  to: string
  hint?: string
}

/** 数字格式化：拿不到就 `—`，绝不拿 0 冒充「确实是 0」。 */
function fmt(value: number | null): string {
  return value === null ? '—' : String(value)
}

/** 未登录时四张卡的数字一律 `—`（拿不到真实数据，不拿 0 冒充）。 */
const visitorHint = computed(() => (isVisitor.value ? '登录后可查看' : undefined))

const workbench = computed<WorkbenchCard[]>(() => [
  {
    label: '待确认规划',
    value: canPlan.value ? fmt(plansQuery.isPending.value ? null : draftPlanCount.value) : '—',
    action: '继续规划',
    to: '/plan',
    hint: visitorHint.value ?? (canPlan.value ? undefined : '当前角色没有规划权限'),
  },
  {
    label: '生成中任务',
    value: canEdit.value ? fmt(generationTasksQuery.isPending.value ? null : generatingCount.value) : '—',
    action: '查看任务',
    to: '/generate',
    hint: visitorHint.value ?? (canEdit.value ? undefined : '当前角色没有生成权限'),
  },
  {
    label: '待发布内容',
    value: canPublish.value ? fmt(publishQuery.isPending.value ? null : pendingPublishCount.value) : '—',
    action: '去分发',
    to: '/publish',
    hint: visitorHint.value ?? (canPublish.value ? undefined : '当前角色没有分发权限'),
  },
  {
    label: '数据报告',
    value: canViewData.value ? fmt(observationsQuery.isPending.value ? null : hasReport.value ? 1 : 0) : '—',
    action: '看数据',
    to: '/data',
    hint: visitorHint.value ?? (canViewData.value ? undefined : '当前角色没有数据查看权限'),
  },
])

/**
 * 首个计划到达后**只预填一次**，且只在用户还没输入时填——
 * 否则轮询/切范围把用户正在改的表单冲掉。
 */
let prefilled = false
watch(firstPlan, (plan) => {
  if (!plan || prefilled) return
  if (!Object.values(planForm).every((value) => value === '')) return
  prefilled = true
  applyPlanPrefill()
})
</script>

<template>
  <div class="sr-home">
    <!-- 未登录首页顶栏：访问 IP / 域名看到的就是这张首页，右上角给登录与注册入口 -->
    <header v-if="isVisitor" class="sr-home-topbar">
      <span class="sr-shell__brand">SparkRise</span>
      <span class="spacer"></span>
      <RouterLink :to="{ name: 'login' }" class="btn-ghost btn-sm" data-testid="home-visitor-login">
        登录
      </RouterLink>
      <RouterLink :to="{ name: 'register' }" class="btn-primary btn-sm" data-testid="home-visitor-register">
        注册
      </RouterLink>
    </header>

    <!-- 区块 1：首次引导条（品牌档案已建则隐藏） -->
    <div v-if="showOnboard" class="onboard">
      <b>首次使用？</b>
      <span>先建立品牌档案与素材库，后续规划、生成、仿写都会自动调用。</span>
      <span class="spacer"></span>
      <button type="button" class="btn-primary btn-sm" @click="go('/assets')">建立品牌档案</button>
    </div>

    <!-- 区块 2：工作台四卡 -->
    <section class="panel workbench" aria-label="工作台">
      <div v-for="card in workbench" :key="card.label" class="wb-item">
        <div class="l">{{ card.label }}</div>
        <div class="n" :title="card.hint">{{ card.value }}</div>
        <button type="button" class="link" @click="go(card.to)">{{ card.action }} →</button>
      </div>
    </section>

    <!-- 区块 3：3 个 tab 分段器 -->
    <div class="segment" role="tablist" aria-label="首页分区">
      <button
        v-for="tab in TABS"
        :key="tab.id"
        type="button"
        role="tab"
        :class="{ active: homeTab === tab.id }"
        :aria-selected="homeTab === tab.id"
        @click="homeTab = tab.id"
      >
        {{ tab.label }}
      </button>
    </div>

    <!-- 区块 4A：创作视频 -->
    <template v-if="homeTab === 'video'">
      <div class="hero">
        <h1>一句话，生成一支品牌大片</h1>
        <h1><em>让灵感跃然成片</em></h1>
        <p>绑定品牌档案与素材库，从脚本到成片，一次完成。</p>
      </div>

      <div class="composer">
        <div class="composer-top">
          <button
            type="button"
            class="ref-tile"
            data-testid="home-reference-tile"
            aria-label="添加参考素材"
            @click="openAssetDrawer"
          >
            <span class="plus">+</span>
            <span>参考素材</span>
            <small data-testid="home-reference-count">{{ selectedAssetIds.length }} / {{ MAX_REFERENCE_ASSETS }}</small>
          </button>

          <div class="prompt-wrap">
            <label class="sr-visually-hidden" for="home-prompt">视频内容描述</label>
            <textarea
              id="home-prompt"
              v-model="prompt"
              placeholder="描述您的营销视频内容，例如：夏日新品冷萃咖啡上市，晨间通勤场景，暖色调，真人出镜，15 秒..."
            ></textarea>
            <div class="prompt-tip">
              <template v-if="isVisitor">登录后自动绑定品牌档案 · 自动校验禁用词 · 自动调用品牌 RAG 素材</template>
              <template v-else>
                已绑定品牌档案：<b>{{ brandName }}</b> · 自动校验禁用词 · 自动调用品牌 RAG 素材
              </template>
            </div>
          </div>
        </div>

        <!-- 已选参考素材：就地可见、可就地移除，不用回素材库找 -->
        <div v-if="selectedAssets.length > 0" class="ref-chips" data-testid="home-reference-chips">
          <span v-for="asset in selectedAssets" :key="asset.assetId" class="ref-chip">
            {{ asset.label }}
            <button
              type="button"
              class="ref-chip__remove"
              :aria-label="`移除参考素材 ${asset.label}`"
              @click="removeReferenceAsset(asset.assetId)"
            >
              ×
            </button>
          </span>
        </div>

        <div class="composer-bottom">
          <div class="field-inline">
            <span>生成模式</span>
            <span class="mini-seg">
              <button type="button" :class="{ active: genMode === 'pure' }" @click="genMode = 'pure'">
                纯 AI 生成
              </button>
              <button type="button" :class="{ active: genMode === 'mix' }" @click="genMode = 'mix'">
                实拍混剪
              </button>
            </span>
          </div>

          <div class="field-inline">
            <span>画幅</span>
            <span class="mini-seg">
              <button
                v-for="ratio in RATIOS"
                :key="ratio"
                type="button"
                :class="{ active: genRatio === ratio }"
                @click="genRatio = ratio"
              >
                {{ ratio }}
              </button>
            </span>
          </div>

          <select v-model="genVoice" class="sel" aria-label="音色">
            <option v-for="voice in VOICES" :key="voice">{{ voice }}</option>
          </select>
          <select v-model="genBgm" class="sel" aria-label="BGM">
            <option v-for="bgm in BGMS" :key="bgm">{{ bgm }}</option>
          </select>

          <span class="spacer"></span>
          <button type="button" class="btn-primary" @click="createVideo">创作 →</button>
        </div>
      </div>

      <div v-if="galleryCategories.length > 1" class="cat-row">
        <button
          v-for="cat in galleryCategories"
          :key="cat"
          type="button"
          class="cat"
          :class="{ active: category === cat }"
          @click="category = cat"
        >
          {{ cat }}
        </button>
      </div>

      <!-- 卡片内容读库（当前计划的日历条目）：空就空态，不摆写死的示例模板 -->
      <div v-if="galleryList.length > 0" class="gallery" data-testid="home-gallery">
        <button
          v-for="(item, index) in galleryList"
          :key="item.content_id"
          type="button"
          class="tile"
          :aria-label="`${item.title ?? '未命名内容'} · ${contentTypeLabel(item.content_type)}`"
          @click="usePrompt(item)"
        >
          <span class="art" :style="{ background: TILE_ART[index % TILE_ART.length] }"></span>
          <span class="play">{{ itemStatusLabel(item.status) }}</span>
          <span class="label">
            {{ item.title ?? '未命名内容' }}<small>{{ contentTypeLabel(item.content_type) }} · {{ item.schedule_date }}</small>
          </span>
        </button>
      </div>
      <p v-else class="small muted" data-testid="home-gallery-empty">
        {{ isVisitor ? '登录后即可看到当前计划的提示词卡片。' : !canPlan ? '当前角色没有规划能力，读不到日历条目。' : firstPlan ? '当前计划的日历条目为空：在规划工作台排期后，这里会出现可点选的提示词卡片。' : '还没有营销计划：在「营销规划」里生成内容日历后，这里会出现可点选的提示词卡片。' }}
      </p>
    </template>

    <!-- 区块 4B：营销规划 -->
    <template v-else-if="homeTab === 'plan'">
      <div class="teaser-hero">
        <h1>把营销目标交给 Agent，<em>拿到整套内容日历</em></h1>
        <p>填写一次目标，自动生成选题矩阵、脚本分镜与分阶段排期。</p>
      </div>

      <div class="teaser-grid">
        <section class="panel">
          <div class="panel-head">
            <div>
              <h3>快速开始</h3>
              <div class="sub">系统已带入品牌档案，可随时修改</div>
            </div>
          </div>
          <div class="form-grid">
            <div v-for="field in PLAN_FIELDS" :key="field.key" class="field">
              <label :for="`plan-${field.key}`">{{ field.label }}</label>
              <input :id="`plan-${field.key}`" v-model="planForm[field.key]" />
            </div>
          </div>
          <div class="row">
            <button type="button" class="btn-ghost" @click="go('/brands')">管理品牌档案</button>
            <button type="button" class="btn-primary" data-testid="home-generate-plan" @click="generatePlan">
              生成内容日历 →
            </button>
          </div>
        </section>

        <section class="panel">
          <div class="panel-head">
            <div>
              <h3>本周规划预览</h3>
              <div class="sub">
                {{ previewQuery.isPending.value ? '正在读取排期…' : '数据来自当前计划的日历条目' }}
              </div>
            </div>
            <span class="chip p">{{ previewDays.length }} 天 · {{ previewCount }} 条内容</span>
          </div>

          <p v-if="!firstPlan" class="small muted">
            还没有营销计划。先在左侧生成内容日历，这里会显示未来 4 天的排期。
          </p>
          <div v-else class="calendar">
            <div v-for="day in previewDays" :key="day.day" class="day">
              <b>第 {{ day.day }} 天</b>
              <div v-for="item in itemsOfDay(day.date)" :key="item.content_id" class="cal-card">
                {{ item.title || '未命名内容' }}
                <small>{{ item.content_type }} · {{ item.status }}</small>
              </div>
              <p v-if="itemsOfDay(day.date).length === 0" class="small muted">{{ day.date }} 空档</p>
            </div>
          </div>

          <div class="divider"></div>
          <button type="button" class="link" @click="go('/plan')">打开规划工作台 →</button>
        </section>
      </div>
    </template>

    <!-- 区块 4C：爆款仿写 -->
    <template v-else>
      <div class="teaser-hero">
        <h1>把爆款逻辑，<em>仿写成自己的品牌语言</em></h1>
        <p>导入链接 / 视频 / 文案，拆解钩子与节奏，结合自有品牌素材生成多版本脚本。</p>
      </div>

      <div class="teaser-grid">
        <section class="panel">
          <div class="import-tabs">
            <button
              v-for="tab in IMPORT_TABS"
              :key="tab.id"
              type="button"
              class="chip-btn"
              :class="{ active: viralTab === tab.id }"
              @click="viralTab = tab.id"
            >
              {{ tab.label }}
            </button>
          </div>
          <div class="import-box">
            {{ IMPORT_TABS.find((tab) => tab.id === viralTab)?.hint }}
          </div>
          <div class="divider"></div>
          <div class="notice">
            合规声明：爆款内容仅用于内部策划参考，禁止直接搬运原画面、口播、音乐与人设。
          </div>
          <div class="row" style="margin-top: 14px">
            <button type="button" class="btn-primary" @click="go('/viral')">进入爆款工坊 →</button>
          </div>
        </section>

        <section class="panel">
          <div class="panel-head">
            <div>
              <h3>拆解结果示例</h3>
              <div class="sub">结构要素可读可追踪</div>
            </div>
            <span class="chip p">可生产</span>
          </div>
          <div class="structure">
            <div v-for="item in STRUCTURE_ITEMS" :key="item.title" class="struct-item">
              <b>{{ item.title }}</b>
              <p>{{ item.desc }}</p>
            </div>
          </div>
          <div class="divider"></div>
          <p class="small muted">
            已生成 <b style="color: #6c4cf6">3 个</b> 适配 {{ brandName }} 的仿写版本。
          </p>
        </section>
      </div>
    </template>

    <!-- 区块 5：全部工具 7 卡 -->
    <section class="section">
      <div class="section-head">
        <h2>全部工具</h2>
        <span>从品牌资产到数据回流，覆盖营销内容全流程</span>
      </div>
      <div class="tool-grid">
        <button
          v-for="mod in MODULES"
          :key="mod.id"
          type="button"
          class="tool-card"
          @click="go(`/${mod.id}`)"
        >
          <span class="tool-icon" :style="{ background: `linear-gradient(135deg,${mod.c1},${mod.c2})` }">
            <span class="tool-icon__svg" v-html="RAIL_ICONS[mod.icon]"></span>
          </span>
          <h3>{{ mod.name }}</h3>
          <p>{{ mod.desc }}</p>
          <span class="go">立即体验 →</span>
        </button>
      </div>
    </section>

    <!-- 区块 6：V1.0 路线 4 卡 -->
    <section class="section">
      <div class="section-head">
        <h2>V1.0 路线预览</h2>
        <span>新版功能清单已定义，当前原型仅标注规划入口</span>
      </div>
      <div class="tool-grid">
        <div v-for="item in ROADMAP" :key="item.title" class="tool-card">
          <span class="tool-icon" :style="{ background: 'linear-gradient(135deg,#9aa0ff,#6c4cf6)' }">
            <span class="tool-icon__svg" v-html="RAIL_ICONS[item.icon]"></span>
          </span>
          <h3>{{ item.title }}</h3>
          <p>{{ item.desc }}</p>
          <span class="chip v10">V1.0 规划中</span>
        </div>
      </div>
    </section>

    <!-- 参考素材抽屉：就地选完就回填，不再把用户踢去 /assets -->
    <Dialog v-model:open="assetDrawerOpen" title="选择参考素材">
      <div class="ref-drawer">
        <p class="ref-drawer__hint">
          已选 <b>{{ selectedAssetIds.length }}</b> / {{ MAX_REFERENCE_ASSETS }} 张。
          素材来自当前素材库，选完会随「创作 →」一起带到生产页。
        </p>

        <p v-if="!session.libraryId" class="ref-drawer__empty" data-testid="home-reference-no-library">
          还没有选择素材库，读不到素材。请先用顶部范围面板选一个素材库，或去
          <button type="button" class="link" @click="go('/assets')">素材库</button>
          新建。
        </p>

        <p v-else-if="referenceAssetsQuery.isPending.value" class="ref-drawer__empty">素材加载中…</p>

        <p
          v-else-if="referenceAssetsError"
          class="ref-drawer__empty ref-drawer__empty--error"
          data-testid="home-reference-error"
          :title="referenceAssetsError.code"
        >
          读取素材失败：{{ referenceAssetsError.message }}（{{ errorCodeLabel(referenceAssetsError.code) }}）。
          <button type="button" class="link" @click="referenceAssetsQuery.refetch()">重试</button>
        </p>

        <p v-else-if="referenceAssets.length === 0" class="ref-drawer__empty">
          当前素材库还没有素材，可先去
          <button type="button" class="link" @click="go('/assets')">素材库</button>
          上传。
        </p>

        <div v-else class="ref-drawer__grid">
          <button
            v-for="asset in referenceAssets"
            :key="asset.asset_id"
            type="button"
            class="ref-option"
            :class="{ active: isAssetSelected(asset.asset_id) }"
            :aria-pressed="isAssetSelected(asset.asset_id)"
            :disabled="referenceAtLimit && !isAssetSelected(asset.asset_id)"
            :title="referenceAtLimit && !isAssetSelected(asset.asset_id) ? '最多 12 张参考素材，先移除一张再加' : undefined"
            @click="toggleReferenceAsset(asset.asset_id)"
          >
            {{ assetDisplayName(asset) }}
            <small v-if="isAssetSelected(asset.asset_id)">已选</small>
          </button>
        </div>
      </div>

      <template #footer>
        <div class="ref-drawer__footer">
          <button type="button" class="btn-ghost" @click="go('/assets')">去素材库管理</button>
          <span class="spacer"></span>
          <button type="button" class="btn-primary" @click="assetDrawerOpen = false">完成</button>
        </div>
      </template>
    </Dialog>
  </div>
</template>

<style scoped>
/*
 * 参考素材：已选 chip 行 + 抽屉内的多选网格。
 *
 * 首页其余样式在 `app/styles/components.css` 的 `.sr-home` 段里（原型逐条对照），
 * 这里只补本轮新增的两个组件的内部结构，颜色一律走语义令牌。
 */
.sr-home-topbar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 12px 0 4px;
}

.sr-home-topbar .spacer {
  flex: 1;
}

.sr-home .ref-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 12px;
}

.sr-home .ref-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 8px 4px 10px;
  border-radius: var(--sr-radius-pill, 999px);
  background: var(--sr-color-primary-weak);
  color: var(--sr-color-primary);
  font-size: 11.5px;
  max-width: 100%;
}

.sr-home .ref-chip__remove {
  border: 0;
  background: transparent;
  color: inherit;
  font-size: 13px;
  line-height: 1;
  cursor: pointer;
  padding: 0 2px;
}

.ref-drawer {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.ref-drawer__hint {
  margin: 0;
  font-size: 11.5px;
  color: var(--sr-color-text-muted);
  line-height: 1.6;
}

.ref-drawer__empty {
  margin: 0;
  font-size: 12px;
  line-height: 1.7;
  color: var(--sr-color-text-muted);
}

.ref-drawer__empty--error {
  color: var(--sr-color-danger);
}

.ref-drawer__grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
  gap: 8px;
  max-height: 320px;
  overflow: auto;
}

.ref-option {
  display: flex;
  flex-direction: column;
  gap: 2px;
  align-items: flex-start;
  text-align: left;
  padding: 8px 10px;
  border: 1px solid var(--sr-color-border);
  border-radius: 10px;
  background: var(--sr-color-surface);
  color: var(--sr-color-text);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}

.ref-option small {
  font-size: 10.5px;
  color: var(--sr-color-primary);
}

.ref-option.active {
  border-color: var(--sr-color-primary);
  background: var(--sr-color-primary-weak);
  color: var(--sr-color-primary);
}

.ref-option:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.ref-drawer__footer {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
}

.ref-drawer__footer .spacer {
  flex: 1;
}
</style>
